"""RegWatch review workspace.

A scan runs the agents on the real regulator excerpts. Every relevant item
pauses at the human gate (LangGraph interrupt) and waits in the review queue.
The compliance officer approves, edits or marks it not applicable in the
browser; the decision resumes the same graph run, which creates the tasks and
writes the audit trail.

    python run_ui.py            # http://127.0.0.1:8765
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import tempfile
import threading
from calendar import monthrange
from contextlib import nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal, Optional

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from langgraph.types import Command
from langsmith import tracing_context
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from regwatch.agents import MonitoringLead, load_sources
from regwatch.agents.action import shorten
from regwatch.config import DATA_DIR, FirmProfile, Settings, Thresholds
from regwatch.governance import redact_pii
from regwatch.llm import MockReasoner
from regwatch.observability import trace
from regwatch.orchestrator import Pipeline, build_context

from .demo import DemoMiddleware, DemoSessions

STATIC_DIR = Path(__file__).resolve().parent / "static"
REAL_SOURCES = DATA_DIR / "real" / "sources.json"
REAL_FEEDS = DATA_DIR / "real" / "sources"
DEMO_MODE = os.environ.get("REGWATCH_DEMO") == "1"
DEMO_REVIEWER = "John Johnson"
REVIEWER = os.environ.get("REGWATCH_REVIEWER", DEMO_REVIEWER)
# Local reset is independent of the anonymous demo, which never uses REGWATCH_OUT.
RESET_ON_SCAN = os.environ.get("REGWATCH_RESET_ON_SCAN") == "1"
DEMO_SCANS = threading.BoundedSemaphore(3)
SAMPLE_FEEDS = tuple(REAL_FEEDS / f"{name}.json"
                     for name in ("esma", "eba", "bafin", "afm", "cnmv", "amf"))

# Dates on which an EU regime started to apply. Used only when a publication
# states no date of its own, and always shown as "regime application date".
REGIME_APPLICATION = {"DORA": date(2025, 1, 17), "MiCA": date(2024, 12, 30)}
WEAK_MATCH = Thresholds().task_owner_min_score   # below this a match is "weak" (same rule as the Task agent)
DUE_SOON_DAYS = 90

# Order of the review queue: most urgent first.
URGENCY = {"overdue": 0, "disputed": 1, "unknown": 2, "upcoming": 3, "new": 4,
           "inforce": 5, "proposed_na": 6, "approved": 7, "rejected": 8, "archived": 9}


# ---------------------------------------------------------------------------
# Building one queue item from the graph state
# ---------------------------------------------------------------------------

def load_real_meta(demo: bool = False) -> dict[str, dict[str, Any]]:
    """Date notes for the real regulator excerpts, used to show honest dates."""
    meta: dict[str, dict[str, Any]] = {}
    for path in SAMPLE_FEEDS if demo else REAL_FEEDS.glob("*.json"):
        if demo and path.resolve() != path:
            raise ValueError("Demo feeds must be bundled files.")
        for item in json.loads(path.read_text(encoding="utf-8")).get("items", []):
            if item.get("doc_id"):
                meta[item["doc_id"]] = {"date_note": item.get("date_note") or ""}
    return meta


def _d(value: Any) -> Optional[date]:
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _add_months(d: date, months: int) -> date:
    m = d.month - 1 + months
    y, m = d.year + m // 12, m % 12 + 1
    return date(y, m, min(d.day, monthrange(y, m)[1]))


def _dates(doc: dict[str, Any], note: str, regimes: list[str]) -> dict[str, Any]:
    """Published / applies-from with an honest note on where each came from."""
    retrieved = "retrieval date used" in note.lower()
    published = None if retrieved else _d(doc.get("published"))
    pub_note = (f"not on the page · retrieved {_d(doc.get('published')):%d %b %Y}"
                if retrieved else ("day not checked" if "day not checked" in note.lower()
                                   else "as published"))
    applies, applies_note, estimated = _d(doc.get("effective_date")), "stated in the text", False
    if not applies:
        m = re.search(r"apply (\d+) months? after publication", note, re.I)
        if m and published:
            applies = _add_months(published, int(m.group(1)))
            applies_note, estimated = f"estimated: {m.group(1)} months after publication", True
    if not applies:
        for r in regimes:
            reg_date = REGIME_APPLICATION.get(r)
            # A text published after the regime started cannot apply before it was
            # published, so the regime date is only a fallback for undated pages.
            if reg_date and (published is None or reg_date >= published):
                applies, applies_note = reg_date, f"{r} application date"
                break
    if not applies:
        applies_note = "not stated — check the source"
    return {"published": published, "published_note": pub_note,
            "applies": applies, "applies_note": applies_note, "estimated": estimated}


def _uncovered(mapping: dict[str, Any] | None, obligations: list[dict[str, Any]]) -> list[str]:
    """Obligations with no policy match of at least WEAK_MATCH: treated as gaps."""
    hits = (mapping or {}).get("hits", [])
    return [o["obl_id"] for o in obligations
            if not any(h["obl_id"] == o["obl_id"] and h["score"] >= WEAK_MATCH for h in hits)]


def _impact(mapping: dict[str, Any] | None, obligations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not mapping:
        return []
    out, seen = [], set()
    for h in sorted(mapping.get("hits", []), key=lambda x: -x["score"]):
        if h["policy_id"] in seen:
            continue
        seen.add(h["policy_id"])
        weak = h["score"] < WEAK_MATCH
        out.append({"kind": "weak" if weak else "match", "name": h["title"],
                    "owner": h["owner"], "fit": round(h["score"], 2), "policy_id": h["policy_id"],
                    "note": (f"Needs human review · Check with {h['owner']} whether this covers the "
                             f"requirement. Match score: {h['score']:.2f}."
                             if weak else f"Covered by internal policies · owner {h['owner']} · score {h['score']:.2f}")})
    summaries = {o["obl_id"]: o["summary_en"] for o in obligations}
    for g in _uncovered(mapping, obligations):
        out.insert(0, {"kind": "gap", "name": "Confirmed regulatory gap: no clear match for this requirement",
                       "requirement": summaries.get(g, g), "obl_id": g,
                       "note": f"For: {shorten(summaries.get(g, g), 110)} · owner needed"})
    return out


def _weak_policy_hits(mapping: dict[str, Any] | None) -> list[dict[str, Any]]:
    """Unique weak policy hits — firm policies to implement even if they don't close the gap."""
    hits = (mapping or {}).get("hits", [])
    out, seen = [], set()
    for h in sorted(hits, key=lambda x: -x["score"]):
        if h["score"] >= WEAK_MATCH or h["policy_id"] in seen:
            continue
        seen.add(h["policy_id"])
        out.append(h)
    return out


def _proposed_tasks(obligations, mapping, applies: Optional[date], urgent: bool,
                    today: date) -> list[dict[str, Any]]:
    hits = (mapping or {}).get("hits", [])
    due = (applies - timedelta(days=14)) if applies and applies > today else today + timedelta(days=30)
    prio = "P1" if urgent else "P2"
    out = []
    for o in obligations:
        owners = sorted({h["owner"] for h in hits if h["obl_id"] == o["obl_id"] and h["score"] >= WEAK_MATCH})
        out.append({"task": f"[{o['citation']['article']}] {shorten(o['summary_en'], 110)}",
                    "owner": ", ".join(owners) or "Unassigned (gap)",
                    "due": due.isoformat(), "priority": prio, "source": "obligation",
                    "key": o["obl_id"]})
    # A weak link still warrants verification of the institution's own policy.
    for h in _weak_policy_hits(mapping):
        out.append({"task": f"Implement / verify: {h['title']}",
                    "owner": h["owner"], "due": due.isoformat(), "priority": prio,
                    "source": "policy", "policy_id": h["policy_id"], "key": h["policy_id"]})
    return out


def build_item(tid: str, state: dict[str, Any], phase: str, meta: dict[str, Any],
               audit: list[dict[str, Any]], today: date, *, demo: bool = False) -> dict[str, Any]:
    """Turn one graph state into a review-queue item: status, dates, requirements, impact, tasks, trail."""
    doc = state.get("doc") or {}
    cls = state.get("classification") or {}
    ver = state.get("verification") or {}
    mapping = state.get("mapping")
    obligations = (state.get("analysis") or {}).get("obligations", [])
    regimes = cls.get("regimes") or []
    note = meta.get(doc.get("doc_id"), {}).get("date_note", "")
    dates = _dates(doc, note, regimes)
    if demo and "press release date was not checked" in note.lower():
        dates["published"], dates["published_note"] = None, "release date not checked"
    elif demo and "search index" in note.lower():
        dates["published_note"] = "from the search index · not independently checked"
    applies = dates["applies"]
    gaps = len(_uncovered(mapping, obligations))
    disputed = any(c.get("resolution") == "escalated" and c.get("kind") == "relevance"
                   for c in state.get("conflicts", []))
    decision = (state.get("decision") or {}).get("action")

    if phase == "archived":
        key, label, deadline, dnote = "archived", "Archived · not relevant", "None", "archived by agents · kept for audit"
    elif decision in ("approve", "edit"):
        key, label, deadline, dnote = "approved", "Approved · tasks created", f"{len(state.get('tasks', []))} tasks", "see task owners"
    elif decision == "reject":
        key, label, deadline, dnote = "rejected", "Not applicable", "None", (state.get("decision") or {}).get("comment", "")
    elif disputed:
        key, label, deadline, dnote = "disputed", "Disputed relevance", "Decide relevance", "classifier and critic disagreed"
    elif (ver.get("confidence") or 1) < 0.6 and not obligations:
        key, label, deadline, dnote = "proposed_na", "Proposed: not applicable", "Confirm not applicable", "reason required"
    elif applies and applies <= today:
        if gaps:
            key, label, deadline, dnote = "overdue", "In force · gap", "Overdue", f"in force since {applies:%d %b %Y}, no clear policy match"
        else:
            key, label, deadline, dnote = "inforce", "Applies now", "Confirm compliance", f"in force since {applies:%d %b %Y}"
    elif applies and (applies - today).days <= DUE_SOON_DAYS:
        key, label, deadline, dnote = "upcoming", "Upcoming", f"{applies:%d %b %Y}", f"in {(applies - today).days} days"
    elif applies:
        key, label, deadline, dnote = "new", "New", f"{applies:%d %b %Y}", f"in {(applies - today).days} days"
    elif dates["published"] and (today - dates["published"]).days > 365:
        key, label, deadline, dnote = ("inforce", "Likely in force · confirm", "Confirm compliance",
                                       f"published {dates['published']:%b %Y}; no application date stated")
    else:
        key, label, deadline, dnote = "unknown", "New · deadline unknown", "Unknown", "set a date on review"

    if demo and key in ("overdue", "inforce") and not doc.get("effective_date"):
        # The offline sample can suggest review priority, not a legal deadline.
        label = "Check applicability" + (" · gap" if gaps else "")
        deadline = "Review now"
        dnote = f"{dates['applies_note']} · confirm against source"
        queue_due = f"Review now · {dates['applies_note']}"
    elif key == "overdue":
        queue_due = f"Overdue since {applies:%d %b %Y}" + (" (est.)" if dates["estimated"] else "")
    elif key == "inforce":
        queue_due = (f"In force since {applies:%d %b %Y}" if applies
                     else f"Published {dates['published']:%b %Y} · confirm compliance")
    elif key in ("upcoming", "new"):
        queue_due = f"Applies {applies:%d %b %Y}"
    elif key == "unknown":
        queue_due = "Deadline unknown — needs review"
    else:
        queue_due = deadline if key != "approved" else dnote

    citations_checked = (bool(ver) and ver.get("citations_ok") == len(obligations)
                         and ver.get("citations_failed") == 0)
    reqs = [{"ref": o["citation"]["article"], "text": o["summary_en"],
             "quote": o["citation"]["quote_src"] if doc.get("language") != "en" else "",
             "verified": citations_checked} for o in obligations]
    urgent = key in ("overdue", "upcoming")
    tasks = state.get("tasks") or []
    trail = [{"ts": r["ts"][11:16] + " UTC", "date": r["ts"][:10], "actor": r["actor"], "action": r["action"].replace("_", " ")}
             for r in audit if r["doc_id"] == doc.get("doc_id")]
    return {
        "id": tid, "doc_id": doc.get("doc_id"), "version": doc.get("version", 1),
        "phase": phase, "status_key": key, "status": label,
        "regulator": doc.get("source"), "country": doc.get("country"),
        "level": {"eu": "EU", "home": "Home", "host": "Host"}.get(doc.get("level"), doc.get("level")),
        "regimes": regimes or ["—"], "title": doc.get("title"), "url": doc.get("url"),
        "business_lines": cls.get("business_lines", []),
        "language": doc.get("language"),
        "published": dates["published"].isoformat() if dates["published"] else None,
        "published_note": dates["published_note"],
        "applies": applies.isoformat() if applies else None, "applies_note": dates["applies_note"],
        "deadline": deadline, "deadline_note": dnote, "queue_due": queue_due,
        "confidence": ver.get("confidence") if ver else cls.get("confidence"),
        "lane": ver.get("lane"), "lane_reason": state.get("lane_reason"),
        "requirements": reqs, "impact": _impact(mapping, obligations),
        "gaps": gaps,
        "proposed_tasks": _proposed_tasks(obligations, mapping, applies, urgent, today)
        if not tasks else [],
        "tasks": [{"task": t["title"], "owner": t["owner"], "due": t["due"], "priority": t["priority"],
                   "id": t["task_id"], "key": t.get("obl_id")} for t in tasks],
        "findings": [f["detail"] for f in ver.get("findings", [])] if ver else [],
        "conflicts": [f"{c['kind']}: {c['outcome']}" for c in state.get("conflicts", [])],
        "decision": state.get("decision"),
        "trail": trail,
        "sort": (URGENCY[key], applies.isoformat() if applies else "9999"),
    }


# ---------------------------------------------------------------------------
# Session
# ---------------------------------------------------------------------------

def load_owners() -> list[str]:
    """People/roles a task can be assigned to: every policy owner in the policy
    index plus the compliance triage queue. Reviewers may also type a new name."""
    try:
        pol = json.loads((DATA_DIR / "policies.json").read_text(encoding="utf-8"))
        names = {p["owner"] for p in pol if p.get("owner")}
    except Exception:
        names = set()
    return sorted(names | {"Head of Compliance", "Compliance Officer DE"})


UNASSIGNED = "compliance-triage"


def _reviewer(name: Any) -> str:
    """Name typed by the person deciding; falls back to REGWATCH_REVIEWER."""
    name = " ".join(str(name or "").split())[:60]
    return name or REVIEWER


def _clean_owner(v: Any) -> str:
    v = str(v or "").strip()[:80]
    return UNASSIGNED if not v or v.lower().startswith("unassigned") else v


def _check_demo_owners(owners: list[str]) -> None:
    allowed = {DEMO_REVIEWER, UNASSIGNED, *load_owners()}
    if any(_clean_owner(owner) not in allowed for owner in owners):
        raise HTTPException(400, "Select a fictional owner from the demo list.")


class Workspace:
    """In-process session behind the web workspace: scans, paused graph runs, decisions, read model."""
    def __init__(self, *, demo: bool = False) -> None:
        self.demo = demo
        self._sandbox: tempfile.TemporaryDirectory | None = None
        self._worker: threading.Thread | None = None
        self._reassignments = 0
        self.lock = threading.RLock()
        self.status, self.message, self.error = "idle", "Ready to scan.", None
        self.seq = 0
        self.ctx = None
        self.pipe = None
        self.states: dict[str, dict[str, Any]] = {}       # thread id -> latest graph state
        self.phases: dict[str, str] = {}                  # pending | decided | archived
        self.sources: dict[str, str] = {}
        self.scanned_at: Optional[str] = None
        self.skipped = 0
        self.meta = load_real_meta(demo)

    def close(self) -> None:
        """Called only after the session stops accepting requests."""
        if self._worker:
            self._worker.join()
        if self._sandbox:
            self._sandbox.cleanup()

    def _bump(self) -> None:
        self.seq += 1

    # --- scan -------------------------------------------------------------
    def start_scan(self) -> None:
        """Start a scan in a background thread."""
        with self.lock:
            if self.status == "running":
                raise HTTPException(409, "A scan is already running.")
            if self.demo and not DEMO_SCANS.acquire(blocking=False):
                raise HTTPException(429, "All demo scans are busy. Try again shortly.")
            self.status, self.message, self.error = "running", "Scanning regulators…", None
            if self.demo:
                self.message = "Scanning sample publications…"
            self._bump()
            self._worker = threading.Thread(target=self._scan, daemon=True)
            try:
                self._worker.start()
            except RuntimeError:
                self._worker = None
                self.status = "error"
                if self.demo:
                    DEMO_SCANS.release()
                raise HTTPException(503, "Cannot start scan. Try again later.") from None

    def _scan(self) -> None:
        sandbox = None
        try:
            sources = load_sources(REAL_SOURCES)
            if self.demo:
                if (any(s.kind != "file" for s in sources)
                        or [Path(s.path) for s in sources] != list(SAMPLE_FEEDS)):
                    raise ValueError("Only bundled sample feeds can be scanned.")
                # Create a new directory on every run. Never pass a path from
                # environment settings to the reset or persistence machinery.
                sandbox = tempfile.TemporaryDirectory(prefix="regwatch-demo-")
                settings = Settings(out_dir=Path(sandbox.name), model_version=MockReasoner.name)
                settings.reliability.watcher_workers = 2
                ctx = build_context(settings, today=date.today(), reasoner=MockReasoner(),
                                    echo=False, fresh=False)
            else:
                ctx = build_context(faults={}, echo=False, fresh=RESET_ON_SCAN)
            pipe = Pipeline(ctx, sources=sources)
            mon = MonitoringLead(ctx, pipe.sources).run()
            ledger = self._ledger(ctx)
            states, phases, skipped = {}, {}, 0
            for doc in mon["documents"]:
                # Human decisions persist; automatic exclusions depend on the classifier's scope.
                archived = f"archive:{ctx.settings.prompt_versions['classifier']}:{doc.content_hash}"
                if ledger.get(doc.doc_id) in (f"decided:{doc.content_hash}", archived):
                    skipped += 1
                    continue
                tid = f"{doc.doc_id}-v{doc.version}"
                cfg = {"configurable": {"thread_id": tid}}
                with trace(tid), (tracing_context(enabled=False) if self.demo else nullcontext()):
                    out = pipe.graph.invoke({"doc": doc.model_dump(mode="json"), "path": []}, cfg)
                    states[tid] = dict(pipe.graph.get_state(cfg).values)
                phases[tid] = "pending" if "__interrupt__" in out else "archived"
                if phases[tid] == "archived":
                    ledger[doc.doc_id] = archived
            self._save_ledger(ctx, ledger)
            with self.lock:
                self._sandbox, sandbox = sandbox, self._sandbox
                self._reassignments = 0
                self.ctx, self.pipe, self.states, self.phases = ctx, pipe, states, phases
                self.sources = mon["sources"]
                self.scanned_at = datetime.now().strftime("%d %b %H:%M")
                self.status = "done"
                pending = sum(1 for p in phases.values() if p == "pending")
                self.message = (f"{len(states)} new publications · {pending} awaiting review"
                                + (f" · {skipped} already handled" if skipped else ""))
                self.skipped = skipped
                self._bump()
        except Exception as exc:  # noqa: BLE001
            with self.lock:
                self.status, self.message = "error", "Scan failed."
                self.error = "Sample scan unavailable. Please retry." if self.demo else str(exc)
                self._bump()
        finally:
            if self.demo:
                DEMO_SCANS.release()
            if sandbox:
                sandbox.cleanup()

    # --- processed-version ledger (out/processed.json) ------------------------
    @staticmethod
    def _ledger(ctx: Any) -> dict[str, str]:
        path = ctx.settings.out_dir / "processed.json"
        try:
            ledger = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        except (OSError, ValueError):
            return {}
        # Legacy entries were bare hashes for both decisions and automatic archives.
        # Reassess only confirmed archives; never undo a human decision on missing history.
        legacy = {key for key, value in ledger.items() if ":" not in value}
        if legacy:
            last = {r["doc_id"]: r["action"] for r in ctx.audit.records()
                    if r["action"] == "archived_not_relevant" or r["action"].startswith("decision_")}
            for key in legacy:
                if last.get(key) == "archived_not_relevant":
                    del ledger[key]
                else:
                    ledger[key] = f"decided:{ledger[key]}"
        return ledger

    @staticmethod
    def _save_ledger(ctx: Any, ledger: dict[str, str]) -> None:
        path = ctx.settings.out_dir / "processed.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(ledger, indent=2, sort_keys=True), encoding="utf-8")

    # --- human decision -----------------------------------------------------
    def decide(self, tid: str, action: str, comment: str,
               owners: Optional[dict[str, str]] = None, reviewer: str = "") -> dict[str, Any]:
        """Record a human decision on a pending item and create its tasks (400 without a required note, 409 if decided or scanning)."""
        who = DEMO_REVIEWER if self.demo else _reviewer(reviewer)
        if self.demo:
            if len(comment) > 2000 or len(owners or {}) > 32:
                raise HTTPException(400, "Use at most 2,000 characters and 32 owners.")
            comment = redact_pii(comment)
            _check_demo_owners(list((owners or {}).values()))
        with self.lock:
            # A scan replaces the audit log and task file; a decision written by the
            # previous run during a scan would break the hash chain. Wait for the scan.
            if self.status == "running":
                raise HTTPException(409, "A scan is running. Decide once it has finished.")
            if tid not in self.phases:
                raise HTTPException(404, "Unknown item.")
            if self.phases[tid] != "pending":
                raise HTTPException(409, "This item has already been decided.")
            if action in ("reject", "edit") and not comment.strip():
                raise HTTPException(400, "A decision note is required for this action.")
            cfg = {"configurable": {"thread_id": tid}}
            # The due date and priority the reviewer saw in "Proposed tasks" are
            # confirmed with the decision, so the tasks created match the screen.
            item = build_item(tid, self.states[tid], "live", self.meta, [], date.today(), demo=self.demo)
            proposed = item["proposed_tasks"]
            plan = (proposed or [{}])[0]
            if not proposed:          # no obligation: manual task
                plan = {"due": (date.today() + timedelta(days=30)).isoformat(),
                        "priority": "P1" if item["status_key"] in ("overdue", "upcoming") else "P2"}
            resume = {"action": action, "reviewer": who, "comment": comment.strip(),
                      "due": plan.get("due"), "priority": plan.get("priority")}
            with trace(tid), (tracing_context(enabled=False) if self.demo else nullcontext()):
                self.pipe.graph.invoke(Command(resume=resume), cfg)
                self.states[tid] = dict(self.pipe.graph.get_state(cfg).values)
            if action in ("approve", "edit"):
                self._add_policy_implement_tasks(tid, item, proposed)
                if owners:
                    self._apply_owner_choices(tid, owners, who)
            self.phases[tid] = "decided"
            doc = self.states[tid].get("doc") or {}
            ledger = self._ledger(self.ctx)
            ledger[doc["doc_id"]] = f"decided:{doc['content_hash']}"
            self._save_ledger(self.ctx, ledger)
            self.ctx.telemetry.dump()
            self._bump()
            return self.snapshot()

    # --- task ownership -----------------------------------------------------
    def _write_tasks(self, tid: str, tasks: list[dict[str, Any]]) -> None:
        """Persist this item's tasks to the tracker file and the item state."""
        jira = json.loads(self.ctx.jira_path.read_text()) if self.ctx.jira_path.exists() else []
        mine = {t["task_id"] for t in tasks}
        doc_id = (self.states[tid].get("doc") or {}).get("doc_id")
        jira = [t for t in jira if not (t.get("doc_id") == doc_id and t["task_id"] not in mine)]
        by_id = {t["task_id"]: t for t in tasks}
        jira = [by_id.get(t["task_id"], t) for t in jira]
        self.ctx.jira_path.write_text(json.dumps(jira, indent=2, ensure_ascii=False))
        self.states[tid]["tasks"] = tasks

    def _apply_owner_choices(self, tid: str, owners: dict[str, str], who: str) -> None:
        """Owners the reviewer picked on the review screen, keyed by requirement or
        policy. Every change from the agents' proposal is audit-logged."""
        doc_id = (self.states[tid].get("doc") or {}).get("doc_id")
        tasks = [dict(t) for t in (self.states[tid].get("tasks") or [])]
        out, seen = [], set()
        for t in tasks:
            key = t.get("obl_id")
            if key in owners:
                new = _clean_owner(owners[key])
                if new != t["owner"]:
                    self.ctx.audit.append(f"human:{who}", "task_assigned", doc_id,
                                          {"task": t["task_id"], "from": t["owner"], "to": new,
                                           "reviewer": who})
                    t["owner"] = new
            sig = (key, t["owner"])              # one owner chosen for a multi-owner row
            if sig in seen:
                continue
            seen.add(sig)
            out.append(t)
        self._write_tasks(tid, out)

    def assign(self, task_id: str, owner: str, reviewer: str = "") -> dict[str, Any]:
        """Reassign an existing task (review detail or My tasks)."""
        who = DEMO_REVIEWER if self.demo else _reviewer(reviewer)
        if self.demo:
            _check_demo_owners([owner])
        with self.lock:
            if self.status == "running":
                raise HTTPException(409, "A scan is running. Reassign once it has finished.")
            for tid, st in self.states.items():
                tasks = [dict(t) for t in (st.get("tasks") or [])]
                hit = next((t for t in tasks if t["task_id"] == task_id), None)
                if not hit:
                    continue
                new = _clean_owner(owner)
                if new != hit["owner"]:
                    if self.demo and self._reassignments >= 100:
                        raise HTTPException(429, "Demo change limit reached. Start a new sample scan.")
                    self.ctx.audit.append(f"human:{who}", "task_reassigned",
                                          (st.get("doc") or {}).get("doc_id"),
                                          {"task": task_id, "from": hit["owner"], "to": new,
                                           "reviewer": who})
                    hit["owner"] = new
                    self._write_tasks(tid, tasks)
                    self._reassignments += 1
                    self._bump()
                return self.snapshot()
            raise HTTPException(404, "Unknown task.")

    def _add_policy_implement_tasks(self, tid: str, item: dict[str, Any],
                                    proposed: list[dict[str, Any]]) -> None:
        """Create owned tasks for weakly matched internal policies shown on the review screen."""
        extras = [t for t in proposed if t.get("source") == "policy"]
        if not extras or not self.ctx or not self.ctx.jira_path:
            return
        doc = (self.states[tid].get("doc") or {})
        existing = json.loads(self.ctx.jira_path.read_text()) if self.ctx.jira_path.exists() else []
        known = {x["task_id"] for x in existing}
        created = list(self.states[tid].get("tasks") or [])
        for i, t in enumerate(extras, start=1):
            task_id = f"REG-POL-{i:03d}-{t.get('policy_id') or tid}"
            if self.demo:
                task_id = f"{task_id}-{tid}"  # different publications can reference the same policy
            if task_id in known:
                continue
            row = {
                "task_id": task_id, "doc_id": doc.get("doc_id"), "obl_id": t.get("policy_id") or "policy",
                "title": t["task"], "owner": t["owner"], "due": t.get("due"),
                "priority": t.get("priority") or "P2", "source_url": doc.get("url") or "",
                "status": "open",
            }
            existing.append(row)
            created.append(row)
            known.add(task_id)
        self.ctx.jira_path.write_text(json.dumps(existing, indent=2, ensure_ascii=False))
        self.states[tid]["tasks"] = created
        self.ctx.telemetry.metrics.inc("tasks_created", len(extras))
        self.ctx.audit.append("agent:task_agent", "policy_tasks_created", doc.get("doc_id"),
                              {"tasks": [t.get("policy_id") for t in extras]})

    # --- read model -----------------------------------------------------------
    def snapshot(self) -> dict[str, Any]:
        """Build the read model sent to the page."""
        with self.lock:
            today = date.today()
            audit = self.ctx.audit.records() if self.ctx else []
            items = [build_item(tid, st, "archived" if self.phases[tid] == "archived" else "live",
                                self.meta, audit, today, demo=self.demo) for tid, st in self.states.items()]
            items.sort(key=lambda i: i["sort"])
            open_items = [i for i in items if i["status_key"] not in ("archived", "rejected")]
            jira = []
            if self.ctx and self.ctx.jira_path and self.ctx.jira_path.exists():
                jira = json.loads(self.ctx.jira_path.read_text())
            pending = [i for i in items if self.phases.get(i["id"]) == "pending"]
            kpis = {
                "overdue": sum(1 for i in items if i["status_key"] == "overdue"),
                "due_soon": sum(1 for i in items if i["status_key"] == "upcoming"),
                "next_due": next((i["title"] for i in items if i["status_key"] == "upcoming"), None),
                "awaiting": len(pending),
                "awaiting_low": sum(1 for i in pending if i["lane"] == "low"),
                "open_tasks": len(jira),
                "unassigned_tasks": sum(1 for t in jira if t["owner"] == "compliance-triage"),
                "gaps": sum(i["gaps"] for i in open_items),
            }
            down = {k: v for k, v in self.sources.items() if v != "ok"}
            tasks = _task_rows(jira, items, today)
            gaps_list = _gap_rows(items)
            sources_list = _source_rows(self.pipe.sources if self.pipe else [], self.sources, items)
            chain_ok, n_audit = self.ctx.audit.verify() if self.ctx else (True, 0)
            audit_rows = _audit_rows(audit, items)
            profile = self.ctx.settings.firm if self.ctx else FirmProfile()
            return {"status": self.status, "message": self.message, "error": self.error,
                    "institution": profile.name,
                    "seq": self.seq, "scanned_at": self.scanned_at,
                    "sources_total": len(self.sources), "sources_down": down,
                    "kpis": kpis, "items": items, "tasks": tasks, "gaps_list": gaps_list,
                    "sources_list": sources_list, "owners": load_owners(),
                    "audit": {"ok": chain_ok, "count": n_audit, "rows": audit_rows},
                    "demo_mode": self.demo,
                    "reviewer": DEMO_REVIEWER if self.demo else REVIEWER,
                    "out_dir": str(self.ctx.settings.out_dir) if self.ctx and not self.demo else None}


def _task_rows(jira: list[dict[str, Any]], items: list[dict[str, Any]],
               today: date) -> list[dict[str, Any]]:
    """All tasks in the tracker (out/jira_tasks.json), linked back to their item,
    sorted by due date then priority. Powers the "My tasks" view."""
    by_doc = {i["doc_id"]: i for i in items}
    rows = []
    for t in jira:
        item = by_doc.get(t.get("doc_id"))
        title = t.get("title") or ""
        regulator = item["regulator"] if item else (title[1:title.index("]")] if title.startswith("[") and "]" in title else "—")
        due = _d(t.get("due"))
        days = (due - today).days if due else None
        rows.append({
            "task_id": t.get("task_id"), "title": title, "owner": t.get("owner"),
            "unassigned": t.get("owner") == "compliance-triage",
            "due": due.isoformat() if due else None, "days_left": days,
            "priority": t.get("priority") or "P2", "status": t.get("status", "open"),
            "regulator": regulator, "item_id": item["id"] if item else None,
            "item_title": item["title"] if item else None, "source_url": t.get("source_url") or "",
        })
    rows.sort(key=lambda r: (r["due"] or "9999-12-31", r["priority"], r["title"]))
    return rows


def _gap_rows(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Every requirement with no internal policy (gap) or only a weak agent match,
    across all items still in play. Powers the "Gaps" view."""
    rows = []
    for i in items:
        if i["status_key"] in ("archived", "rejected", "proposed_na"):
            continue
        for m in i["impact"]:
            if m["kind"] not in ("gap", "weak"):
                continue
            rows.append({
                "kind": m["kind"], "item_id": i["id"], "regulator": i["regulator"],
                "item_title": i["title"], "regimes": i["regimes"], "status": i["status"],
                "status_key": i["status_key"], "deadline": i["deadline"],
                "what": m.get("requirement") if m["kind"] == "gap" else m["name"],
                "owner": None if m["kind"] == "gap" else m.get("owner"),
                "fit": m.get("fit"),
                "decided": bool(i["decision"]),
            })
    order = {"overdue": 0, "upcoming": 1, "unknown": 2, "new": 3, "inforce": 4, "approved": 5}
    rows.sort(key=lambda r: (order.get(r["status_key"], 9), r["kind"] != "gap", r["regulator"]))
    return rows


def _source_rows(configs: list[Any], status: dict[str, str],
                 items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Monitored regulators with their health from the last scan. Powers "Sources"."""
    rows = []
    for c in configs:
        st = status.get(c.source_id) or status.get(c.name) or "not scanned"
        mine = [i for i in items if i["regulator"] == c.name]
        pubs = sorted((i["published"] for i in mine if i["published"]), reverse=True)
        rows.append({
            "name": c.name, "country": c.country, "level": c.level.capitalize() if c.level != "eu" else "EU",
            "kind": "Live web (Tavily)" if c.kind == "tavily" else "Feed file",
            "where": c.domain or Path(c.path).name, "status": st, "ok": st == "ok",
            "publications": len(mine),
            "awaiting": sum(1 for i in mine if i["phase"] == "live" and not i["decision"]),
            "latest": pubs[0] if pubs else None,
        })
    return rows


def _audit_rows(audit: list[dict[str, Any]], items: list[dict[str, Any]],
                limit: int = 500) -> list[dict[str, Any]]:
    """Newest-first view of the hash-chained audit log. Powers "Audit trail"."""
    reg = {i["doc_id"]: (i["regulator"], i["id"]) for i in items}
    rows = []
    for r in reversed(audit[-limit:]):
        payload = r.get("payload") or {}
        detail = ", ".join(f"{k}: {v}" for k, v in payload.items()
                           if k in ("action", "reviewer", "comment", "count", "lane", "reason",
                                    "confidence", "gaps", "source", "version", "tasks",
                                    "task", "from", "to"))
        rows.append({
            "ts": r["ts"][:16].replace("T", " ") + " UTC", "actor": r["actor"],
            "action": r["action"].replace("_", " "), "doc_id": r.get("doc_id"),
            "regulator": reg.get(r.get("doc_id"), ("—", None))[0],
            "item_id": reg.get(r.get("doc_id"), (None, None))[1],
            "detail": detail[:220], "hash": (r.get("hash") or "")[:12],
        })
    return rows


class Decision(BaseModel):
    """Request body for POST /api/decision."""
    thread_id: str
    action: Literal["approve", "edit", "reject"]
    comment: str = ""
    owners: dict[str, str] = {}      # requirement/policy key -> owner chosen by reviewer
    reviewer: str = ""               # name typed by the person deciding


class Assignment(BaseModel):
    """Request body for POST /api/task/assign."""
    task_id: str
    owner: str
    reviewer: str = ""


ws = None if DEMO_MODE else Workspace()
sessions = DemoSessions(lambda: Workspace(demo=True)) if DEMO_MODE else None
app = FastAPI(title="RegWatch review workspace API", version="1.0.0",
              lifespan=sessions.lifespan if sessions else None,
              openapi_url=None if DEMO_MODE else "/openapi.json",
              description="REST + server-sent events API behind the RegWatch web workspace. "
                          "Agents propose; a named person decides. Interactive docs at /docs.")

if sessions:
    app.add_middleware(DemoMiddleware, sessions=sessions)

    @app.exception_handler(RequestValidationError)
    async def invalid_input(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Do not echo submitted values (potentially personal data) into errors.
        return JSONResponse({"detail": "Invalid demo request."}, status_code=422)

    @app.get("/static/{asset}")
    def public_asset(asset: str) -> FileResponse:
        if asset not in {"index.html", "app.js", "styles.css"}:
            raise HTTPException(404, "Unknown asset.")
        return FileResponse(STATIC_DIR / asset)
else:
    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")


def _workspace(request: Request) -> Workspace:
    if DEMO_MODE:
        return request.state.visitor.workspace
    assert ws is not None
    return ws


@app.get("/")
def index() -> FileResponse:
    """Serve the review workspace page."""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/state")
def get_state(request: Request) -> dict[str, Any]:
    """Full read model: queue items, KPIs, tasks, gaps, sources and audit trail."""
    return _workspace(request).snapshot()


@app.get("/api/health")
def health(request: Request) -> dict[str, Any]:
    """Liveness and integrity probe for load balancers and monitoring."""
    if DEMO_MODE and request.state.visitor is None:
        return {"status": "ok", "scan": "idle", "last_scan": None, "audit_chain_ok": True,
                "audit_events": 0, "sources_down": [], "reset_on_scan": True, "demo_mode": True}
    workspace = _workspace(request)
    with workspace.lock:
        chain_ok, events = workspace.ctx.audit.verify() if workspace.ctx else (True, 0)
        return {"status": "ok" if chain_ok and workspace.status != "error" else "degraded",
                "scan": workspace.status, "last_scan": workspace.scanned_at,
                "audit_chain_ok": chain_ok, "audit_events": events,
                "sources_down": sorted(k for k, v in workspace.sources.items() if v != "ok"),
                "reset_on_scan": DEMO_MODE or RESET_ON_SCAN, "demo_mode": DEMO_MODE}


@app.post("/api/run")
def run_scan(request: Request) -> dict[str, Any]:
    """Start a monitoring scan in the background (409 if one is running)."""
    workspace = _workspace(request)
    workspace.start_scan()
    return workspace.snapshot()


@app.post("/api/decision")
def decide(request: Request, d: Decision) -> dict[str, Any]:
    """Record a human decision on a pending item and create its tasks (400 without a required note, 409 if decided or scanning)."""
    return _workspace(request).decide(d.thread_id, d.action, d.comment, d.owners, d.reviewer)


@app.post("/api/task/assign")
def assign(request: Request, a: Assignment) -> dict[str, Any]:
    """Reassign an existing task; logged as task_reassigned with the reviewer's name."""
    return _workspace(request).assign(a.task_id, a.owner, a.reviewer)


@app.get("/api/stream")
def stream(request: Request, after: int = 0) -> StreamingResponse:
    """Server-sent events: the full state each time it changes."""
    workspace = _workspace(request)
    visitor = request.state.visitor if DEMO_MODE else None

    async def gen():
        last = after - 1
        while not visitor or not visitor.expired():
            if workspace.seq != last:
                snapshot = await run_in_threadpool(workspace.snapshot)
                last = snapshot["seq"]
                yield f"data: {json.dumps(snapshot, default=str)}\n\n"
            else:
                yield ": keep-alive\n\n"
            await asyncio.sleep(0.4)
    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
