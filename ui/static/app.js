(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const fmt = (iso) => {
    if (!iso) return "Unknown";
    const d = new Date(`${String(iso).slice(0, 10)}T00:00:00Z`);
    return Number.isNaN(d.getTime()) ? esc(iso) : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  };
  const DONE = new Set(["approved", "rejected", "archived"]);
  const TIER = {
    gap: "Confirmed regulatory gap",
    weak: "Gap requiring human review",
    match: "Matched / covered",
  };

  let state = null;
  let selected = null;
  let needsAction = true;
  const drafts = new Map();
  const draft = () => {
    if (!drafts.has(selected)) drafts.set(selected, { action: "", note: "" });
    return drafts.get(selected);
  };
  const CASE_ID = "BAFIN-IKT-RM";
  const DEMO_REVIEWER = "John Johnson";
  const reviewerKey = "regwatch.local.reviewer";
  let me = null;
  let starting = false;
  let saving = false;
  const saveMe = (v) => {
    if (state.demo_mode) return;
    me = v.trim();
    try { localStorage.setItem(reviewerKey, me); } catch (_) { /* storage blocked */ }
  };
  function errorMessage(err, fallback) {
    if (state?.demo_mode === false) return String(err.message || fallback);
    if (err.status === 409 || err.status === 404) return "Session expired or item changed. Reload to check the current state. Restarting the demo clears previous work.";
    if (err.status === 429 || err.status === 503) return "Demo busy. Wait a moment and try again.";
    return fallback;
  }
  async function requestState(url, body) {
    const response = await fetch(url, body === undefined ? { cache: "no-store" } : {
      method: "POST",
      ...(body && { headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }),
    });
    const data = await response.json();
    if (!response.ok) throw Object.assign(new Error(data.detail), { status: response.status });
    return data;
  }
  const isMine = (owner) => !!me && String(owner || "").trim().toLowerCase() === me.toLowerCase();
  let onlyMine = false;
  let draftOwners = {};           // requirement/policy key -> owner typed by the reviewer
  const UNASSIGNED = "compliance-triage";
  const ownerInput = (attrs, owner, proposed) => {
    const v = owner === UNASSIGNED || /^unassigned/i.test(owner || "") ? "" : owner;
    const changed = proposed !== undefined && v !== proposed;
    const cls = `owner-in${v ? "" : " unassigned"}${changed ? " changed" : ""}`;
    if (state.demo_mode) {
      const options = new Set([DEMO_REVIEWER, ...(state.owners || [])]);
      // A proposed row can represent several roles. Leaving it untouched keeps
      // that proposal; choosing an owner must send one listed role only.
      const multiple = v && !options.has(v);
      const roles = multiple && v.split(", ").every(role => options.has(role)) ? v : "Multiple proposed roles";
      return `<select class="${cls}" ${attrs} data-orig="${esc(v)}" aria-label="Fictional task owner">
        ${multiple ? `<option disabled selected value="multiple">${esc(roles)}</option>` : ""}
        <option value="">Unassigned</option>${[...options].map((o) => `<option${o === v ? " selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
    }
    return `<input class="${cls}" list="owner-list" ${attrs}
      value="${esc(v)}" title="${esc(v)}" placeholder="Unassigned · pick or type an owner" aria-label="Task owner" autocomplete="off" />`;
  };
  const VIEWS = ["research", "work", "sources", "audit"];
  const PAGE = {
    research: "research", how: "research", workspace: "research", overview: "research",
    inbox: "work", scan: "work", review: "work", work: "work", detail: "work",
    tasks: "work", gaps: "work",
    sources: "sources",
    audit: "audit",
  };
  const HASH = { research: "research", work: "inbox", sources: "sources", audit: "audit" };
  const route = () => PAGE[location.hash.slice(1)] || "research";
  let view = route();
  let step = "queue";
  let onlyUnassigned = false;
  let onlySoon = false;
  const current = () => state?.items?.find((i) => i.id === selected);
  const hasResults = () => !!(state?.scanned_at || state?.items?.length || state?.audit?.count || state?.tasks?.length);
  const pending = () => (state?.items || []).filter((i) => !DONE.has(i.status_key));
  function jump(id) {
    const target = $(id);
    if (!target) return;
    target.focus({ preventScroll: true });
    target.scrollIntoView({ block: "start" });
  }

  // Keep the original six deep links, with an entry for each review step.
  // Only the item ID and step go in browser history, never reviewer inputs.
  function showViews(v) {
    VIEWS.forEach((x) => ($(`view-${x}`).hidden = x !== v));
  }
  function setView(v, item = null, stage = "queue", navigation = "push") {
    const same = view === v;
    view = v;
    selected = item;
    step = stage;
    showViews(v);
    if (navigation !== "restore") {
      const hash = v === "work" && item ? "detail" : HASH[v];
      history[`${navigation}State`]({ item, stage }, "", `#${hash}`);
    }
    render();
    if (!same) {
      $("content").focus({ preventScroll: true });
      window.scrollTo(0, 0);
    }
  }

  function restore() {
    const hash = location.hash.slice(1);
    setView(route(), history.state?.item, history.state?.stage, "restore");
    if (hash && hash !== HASH[view] && $(hash)) jump(hash);
  }
  window.addEventListener("popstate", restore);
  window.addEventListener("hashchange", () => {
    if (route() !== view) restore();
    else render();
  });

  const showPublication = (i, navigation) => {
    setView("work", i.id, "evidence", navigation);
    jump("detail");
  };
  const busy = () => starting || state.status === "running";
  function notice(text) {
    $("notice").hidden = !text;
    $("notice").textContent = text;
  }

  const TITLES = {
    research: "Problem & Solution",
    work: "New regulations need review",
    sources: "Sources",
    audit: "Audit trail",
  };
  function renderHeader(s) {
    const k = s.kpis || {};
    document.title = `${TITLES[view] || "RegWatch"} · RegWatch`;
    document.querySelectorAll("#proto-nav [data-page]").forEach((a) => {
      if (a.dataset.page === view) a.setAttribute("aria-current", "page");
      else a.removeAttribute("aria-current");
    });
    const tasksN = k.open_tasks || 0;
    const gapsN = k.gaps || 0;
    const pendingN = k.awaiting || 0;
    $("nav-tasks-count").hidden = !tasksN;
    $("nav-tasks-count").textContent = tasksN;
    $("nav-gaps-count").hidden = !gapsN;
    $("nav-gaps-count").textContent = gapsN;
    $("jump-queue-count").hidden = !pendingN;
    $("jump-queue-count").textContent = pendingN;
    $("mode").textContent = s.demo_mode
      ? "This offline demo uses fixed rules, not a hosted AI model. You review as John Johnson. Use fictional details only. Your session expires after 30 minutes of inactivity."
      : "Local workspace. The scan reads selected publications, not live regulator websites.";
    $("run-btn").hidden = !hasResults();
    $("run-btn").disabled = busy() || saving;
    $("run-btn").textContent = s.demo_mode ? "Restart demo" : "Scan again";
    const startLabel = busy() ? "Scanning…" : hasResults() ? "Continue review" : "Start sample scan";
    document.querySelectorAll(".js-start").forEach((btn) => {
      btn.disabled = busy() || saving;
      btn.textContent = startLabel;
    });
    const down = Object.keys(s.sources_down || {});
    $("source-banner").hidden = !down.length || view === "research";
    $("work-jump").hidden = view !== "work" || !!current() || busy() || !hasResults();
    $("source-banner").textContent = `${down.join(", ")} unavailable. Sample coverage is incomplete.`;
  }

  // ---------- rendering ----------
  function fillSelect(id, values, label) {
    const sel = $(id);
    const keep = sel.value;
    sel.innerHTML = `<option value="">${label}</option>` + [...new Set(values)].sort().map((v) => `<option>${esc(v)}</option>`).join("");
    sel.value = values.includes(keep) ? keep : "";
  }

  function visibleItems() {
    const q = $("search").value.trim().toLowerCase();
    const reg = $("f-reg").value, regime = $("f-regime").value, level = $("f-level").value;
    return (state?.items || []).filter((i) =>
      (!needsAction || !DONE.has(i.status_key)) &&
      (!reg || i.regulator === reg) &&
      (!regime || i.regimes.includes(regime)) &&
      (!level || i.level === level) &&
      (!q || [i.title, i.regulator, ...(i.requirements || []).map((r) => `${r.ref} ${r.text}`)].join(" ").toLowerCase().includes(q)));
  }

  function renderQueue() {
    const items = visibleItems();
    const k = state.kpis || {};
    $("institution").textContent = `${state.institution} · Reviewer: ${me || "not set"}`;
    $("scan-meta").textContent = `Last scan: ${state.scanned_at || "unknown"} · ${state.sources_total - Object.keys(state.sources_down || {}).length}/${state.sources_total} sources read`;
    $("kpis").innerHTML = `${k.awaiting ?? 0} pending (${k.awaiting_low ?? 0} low confidence) · ${k.overdue ?? 0} ${state.demo_mode ? "to review now" : "overdue"} · ${k.due_soon ?? 0} due in 90 days${k.next_due ? ` (next: ${esc(k.next_due)})` : ""}<br>
      <a href="#tasks">${k.open_tasks ?? 0} open tasks</a> (${k.unassigned_tasks ?? 0} unassigned) · <a href="#gaps">${k.gaps ?? 0} policy gaps</a>`;
    $("f-action").textContent = needsAction ? "Show all publications" : "Show pending only";
    $("queue-count").textContent = `${items.length} ${needsAction ? "pending" : "shown"}`;
    $("queue-filters").hidden = !state.items.length;
    $("f-action").hidden = !state.items.length;
    const empty = !state.items.length ? "No new publications in this scan." :
      needsAction && !pending().length ? "No pending reviews. Show all publications to revisit decisions and automatic archives." : "Nothing matches these filters.";
    const spotlight = caseItem();
    $("queue-intro").hidden = !spotlight;
    $("queue-intro").innerHTML = spotlight ? `<p class="eyebrow">One publication from this scan</p>
      <p>The list below is the full sample. Open the BaFin ICT item and compare excerpt 2 with what the agents found.</p>
      <button type="button" class="btn primary" data-item="${esc(spotlight.id)}">Open the BaFin publication</button>` : "";
    $("queue").innerHTML = items.map((i) => `<li>
      <button type="button" class="qbtn" data-item="${esc(i.id)}">
        <span class="small">${esc(i.regulator)} · ${esc(i.status)}${isCase(i) && !DONE.has(i.status_key) ? " · Start here" : ""}</span>
        <strong>${esc(i.title)}</strong>
        ${!DONE.has(i.status_key) ? `<span class="small muted">${esc(i.queue_due)}</span>` : ""}
      </button></li>`).join("") || `<li class="empty">${empty}</li>`;
  }

  const fold = (title, body) => `<details class="fold"><summary>${title}</summary>${body}</details>`;
  const isCase = (i) => i.doc_id === CASE_ID;
  const sourceLink = (i) => /^https?:\/\//i.test(i.url)
    ? `<a href="${esc(i.url)}" target="_blank" rel="noopener noreferrer">Open source ↗</a>` : "";
  const publication = (i) => `<p class="publication">${esc(i.regulator)} · <span class="title" lang="${esc(i.language)}">${esc(i.title)}</span></p>`;

  function evidence(i) {
    const flags = [...i.conflicts.map(c => `Agent disagreement: ${c}`),
      ...(i.lane === "low" && i.lane_reason ? [`Low confidence: ${i.lane_reason}`] : [])];
    const reqs = i.requirements.map(r => `<li>${esc(r.text)}
      <div class="small ${r.verified ? "muted" : "err"}">${esc(r.ref)} · ${r.verified ? "Quote matched to excerpt" : "Citation not verified"}</div>
      ${r.quote ? `<details class="original"><summary>Original wording</summary><blockquote class="quote" lang="${esc(i.language)}">${esc(r.quote)}</blockquote></details>` : ""}
      </li>`).join("");
    const dates = `<p>${esc([i.level, i.country, ...i.regimes, ...(i.business_lines || [])].filter(Boolean).join(" · "))}</p>
      <p>Published: ${fmt(i.published)} · ${esc(i.published_note)}<br>
      Applies from: ${fmt(i.applies)} · ${esc(i.applies_note)}<br>
      ${!DONE.has(i.status_key) ? `Our deadline: ${esc(i.deadline)} · ${esc(i.deadline_note)}` : ""}</p>
      ${i.confidence != null ? `<p>Confidence: ${Number(i.confidence).toFixed(2)}. This score routes reviews; it is not a probability of correctness.</p>` : ""}
      ${(i.findings || []).map(f => `<p>${esc(f)}</p>`).join("")}`;
    const impact = `<p class="small muted">Keyword matches to fictional policies do not establish compliance.</p>
      <ul class="tiers">${i.impact.map(m => `<li>
        <span class="kind-${esc(m.kind)}">${esc(TIER[m.kind] || m.kind)}</span>
        <strong>${esc(m.name)}</strong>
        <span class="sub">${esc(m.note)}</span>
      </li>`).join("")}</ul>
      <a href="#gaps">Open gaps with internal policies</a>`;
    return `<div class="toolbar">${publication(i)}${sourceLink(i)}</div>
      ${flags.map(f => `<p class="warning">${esc(f)}</p>`).join("")}
      ${isCase(i) ? `<aside class="prompt">
        <p class="eyebrow">Compare excerpt 2 with what the agents found</p>
        <p><strong>Did the agents catch the register duty?</strong></p>
        <p class="small muted">BaFin · Excerpt 2 · Translation</p>
        <blockquote>“You record your ICT contractual arrangements in a register of information.”</blockquote>
        <details class="original"><summary>Original German</summary><blockquote lang="de">Ihre IKT-Vertragsbeziehungen erfassen Sie in einem Informationsregister.</blockquote></details>
      </aside>` : ""}
      <h2>What the agents found</h2>
      ${reqs ? `<ol class="requirements">${reqs}</ol><p class="small muted">A matching quote confirms the wording, not the interpretation.</p>` : "<p>No obligation extracted.</p>"}
      ${i.impact.length ? `<h2>Coverage</h2>${impact}` : ""}
      ${fold("Dates, scope &amp; agent checks", dates)}
      ${fold("Publication history", `<ol>${i.trail.map(a => `<li>${fmt(a.date)} ${esc(a.ts)} · ${esc(a.actor)}: ${esc(a.action)}</li>`).join("") || "<li>No events yet.</li>"}</ol>
        <button type="button" class="linkbtn" data-trace>Open audit trail</button>`)}`;
  }

  function taskPlan(i, canPropose) {
    const scanningNow = starting || state.status === "running";
    let ownerCell;
    if (i.tasks.length) {
      ownerCell = (t) => scanningNow ? esc(t.owner === UNASSIGNED ? "Unassigned (gap)" : t.owner)
        : ownerInput(`data-task="${esc(t.id)}"`, t.owner);
    } else if (canPropose) {
      ownerCell = (t) => {
        const proposed = /^unassigned/i.test(t.owner) ? "" : t.owner;
        const k = `${i.id}|${t.key}`;
        return ownerInput(`data-key="${esc(t.key)}"`, k in draftOwners ? draftOwners[k] : proposed, proposed);
      };
    } else {
      ownerCell = (t) => esc(t.owner);
    }
    const rows = i.tasks.length ? i.tasks : i.proposed_tasks;
    if (!rows.length) return canPropose ? "<p>Approval creates one manual assessment task.</p>" : "";
    const hint = i.tasks.length ? `<p>Changing an owner saves immediately and records the reviewer label in the audit trail.</p>`
      : canPropose ? `<details class="original"><summary>Assign in bulk</summary>
          <button type="button" class="linkbtn" data-me="gaps">Assign unassigned to me</button>
          <button type="button" class="linkbtn" data-me="all">Assign all to me</button></details>` : "";
    return `${hint}<ul class="plan">${rows.map((t) => `<li>
      <div>${esc(t.task)}<span class="sub">Due ${t.due ? fmt(t.due) : "—"} · ${esc(t.priority)}</span></div>
      <label>Owner${ownerCell(t)}</label></li>`).join("")}</ul>
      ${canPropose ? `<p class="small muted">Unassigned tasks go to compliance triage.</p>` : ""}`;
  }

  function decisionForm(i) {
    const { action, note } = draft();
    const choices = [["approve", "Approve", "Create tasks with the owners above."],
      ["edit", "Approve with edits", "Create tasks and explain your changes."],
      ["reject", "Not applicable", "Close without creating tasks."]];
    return `<div class="toolbar">
        <button type="button" class="linkbtn" data-item="${esc(i.id)}">← Back to evidence</button>
        <a href="#inbox">New regulations need review</a>
      </div>
      <h1>Review &amp; decide</h1>${publication(i)}
      <h2 id="plan" tabindex="-1">Proposed tasks</h2>${taskPlan(i, true)}
      <fieldset><legend>Your decision</legend>
        ${choices.map(([value, label, help]) => `<label class="choice">
          <input type="radio" name="action" value="${value}" ${action === value ? "checked" : ""}>
          <span><strong>${label}</strong> ${help}</span></label>`).join("")}
      </fieldset>
      ${state.demo_mode ? `<p id="profile">Fictional reviewer: <strong>${DEMO_REVIEWER}</strong></p>`
        : `<label for="me">Reviewer name (recorded label, not verified)</label>
          <input id="me" type="text" value="${esc(me)}" placeholder="Enter reviewer name" autocomplete="off" maxlength="60">`}
      <label for="note">Decision note <span id="required"></span></label>
      <p class="small muted" id="note-help">${state.demo_mode ? "Fictional details only. No personal or confidential information. " : ""}The audit trail records your note. It won’t add or rewrite tasks.</p>
      <textarea id="note" rows="3" aria-describedby="note-help note-err" autocomplete="off" ${state.demo_mode ? 'maxlength="2000"' : ""}>${esc(note)}</textarea>
      <div class="err" id="note-err" role="alert"></div>
      <div class="actions"><button type="button" class="btn primary" id="save">Save decision</button>
      <button type="button" class="linkbtn" data-item="${esc(i.id)}">Back to evidence</button></div>`;
  }

  function updateChoice() {
    const { action } = draft();
    $("note").required = action === "edit" || action === "reject";
    $("required").textContent = $("note").required ? "(required)" : action ? "(optional)" : "(required for edits or not applicable)";
    $("save").disabled = !action || saving;
    $("save").textContent = saving ? "Saving…" : "Save decision";
  }

  function renderDetail(i) {
    const box = $("detail");
    const back = `<a href="#inbox">← New regulations need review</a>`;
    if (i.decision) {
      const d = i.decision;
      box.innerHTML = `${back}<section id="receipt" tabindex="-1">
        <h1>${d.action === "reject" ? "Marked not applicable" : d.action === "edit" ? "Approved with edits" : "Approved"}</h1>
        ${publication(i)}<p>Reviewed by ${esc(d.reviewer)}${d.comment ? ` · “${esc(d.comment)}”` : ""}</p>
        <p>${i.tasks.length ? `${i.tasks.length} task${i.tasks.length === 1 ? "" : "s"} created. <a href="#tasks">Open My tasks</a>` : "No tasks created."}</p>
        <div class="actions"><button type="button" class="btn primary forward" data-trace>View decision in audit trail</button>
        ${pending().length ? `<button type="button" class="linkbtn" data-next>Next pending review</button>` : ""}</div></section>
        ${i.tasks.length ? fold("Tasks created", taskPlan(i, false)) : i.proposed_tasks.length ? fold("Original proposal", taskPlan(i, false)) : ""}
        ${fold("Review evidence", evidence(i))}`;
    } else if (i.phase === "archived") {
      box.innerHTML = `${back}<h1>Archived without human review</h1>
        <p>Agents excluded this publication. Check the source for missed duties.</p>
        ${evidence(i)}<button type="button" class="btn primary forward" data-trace>View audit trail</button>`;
    } else if (step === "decision") {
      box.innerHTML = decisionForm(i);
      updateChoice();
    } else {
      box.innerHTML = `${back}<p class="eyebrow">Publication from this scan</p>
        <h1>Check the evidence</h1>
        ${evidence(i)}
        <div class="actions"><button type="button" class="btn primary forward" id="guide-decision">Review &amp; decide</button></div>`;
    }
  }

  function renderReview() {
    const item = current();
    const scanning = busy();
    const lists = hasResults() && !scanning && !item;
    $("scan").hidden = !scanning;
    $("inbox").hidden = !lists;
    $("view-tasks").hidden = !lists;
    $("view-gaps").hidden = !lists;
    $("detail").hidden = scanning || !item;
    $("work-jump").hidden = !lists;
    $("work-head").hidden = !!item && !scanning;
    if ($("detail").hidden) $("detail").replaceChildren();
    if (scanning) {
      $("scan-title").textContent = "Scanning the sample…";
      $("scan-text").textContent = "Checking publications for duties and possible policy matches.";
      $("guide-scan").hidden = true;
    } else if (item) renderDetail(item);
    else if (lists) {
      renderQueue();
      renderTasks();
      renderGaps();
    }
  }

  function visibleTasks() {
    const q = $("t-search").value.trim().toLowerCase();
    const owner = $("t-owner").value, reg = $("t-reg").value, prio = $("t-prio").value;
    return (state?.tasks || []).filter((t) =>
      (!onlyUnassigned || t.unassigned) &&
      (!onlyMine || isMine(t.owner)) &&
      (!onlySoon || (t.days_left != null && t.days_left <= 30)) &&
      (!owner || t.owner === owner) &&
      (!reg || t.regulator === reg) &&
      (!prio || t.priority === prio) &&
      (!q || [t.title, t.regulator, t.owner, t.item_title].join(" ").toLowerCase().includes(q)));
  }

  function dueCell(t) {
    if (!t.due) return "—";
    const d = t.days_left;
    const cls = d < 0 ? "due-red" : d <= 30 ? "due-amber" : "";
    const rel = d < 0 ? `${-d} day${d === -1 ? "" : "s"} overdue` : d === 0 ? "due today" : `in ${d} day${d === 1 ? "" : "s"}`;
    return `<span class="${cls}">${fmt(t.due)}</span><span class="sub">${rel}</span>`;
  }

  function renderTasks() {
    const all = state?.tasks || [];
    fillSelect("t-owner", all.map((t) => t.owner), "All owners");
    fillSelect("t-reg", all.map((t) => t.regulator), "All regulators");
    const rows = visibleTasks();
    const unassigned = all.filter((t) => t.unassigned).length;
    const overdue = all.filter((t) => t.days_left != null && t.days_left < 0).length;
    $("tasks-filters").hidden = !all.length;
    $("tasks-summary").textContent = all.length ? `${all.length} open · ${unassigned} unassigned · ${overdue} overdue. Owner changes save immediately as ${me || state.reviewer}.` : "";
    if (!all.length) {
      $("tasks-body").innerHTML = `<p class="empty">No tasks yet. Approve an item under New regulations need review and its tasks appear here.</p>`;
      return;
    }
    if (!rows.length) {
      $("tasks-body").innerHTML = `<p class="empty">No tasks match these filters.</p>`;
      return;
    }
    $("tasks-body").innerHTML = `<ul class="ref-list">${rows.map((t) => {
      const owner = busy() || !t.item_id
        ? `<p>${t.unassigned ? "Unassigned" : esc(t.owner)}</p>`
        : `<label>Owner${ownerInput(`data-task="${esc(t.task_id)}"`, t.owner)}</label>`;
      const source = /^https?:\/\//i.test(t.source_url)
        ? `<span class="sub"><a href="${esc(t.source_url)}" target="_blank" rel="noopener noreferrer">Source ↗</a></span>` : "";
      const reg = t.item_id
        ? `<button type="button" class="linkbtn" data-item="${esc(t.item_id)}">${esc(t.regulator)} · ${esc((t.item_title || "").slice(0, 60))}${(t.item_title || "").length > 60 ? "…" : ""}</button>`
        : esc(t.regulator);
      return `<li>
        <p><strong>${esc(t.title)}</strong><span class="sub">${esc(t.task_id)} · ${esc(t.priority)} · ${esc(t.status)}</span></p>
        ${owner}
        <p class="small muted">${dueCell(t)}</p>
        <p>${reg}${source}</p>
      </li>`;
    }).join("")}</ul>`;
  }

  // ---------- Gaps ----------
  const itemLink = (id, regulator, title) => id
    ? `<button type="button" class="linkbtn" data-item="${esc(id)}">${esc(regulator)} · ${esc((title || "").slice(0, 70))}${(title || "").length > 70 ? "…" : ""}</button>`
    : esc(regulator);

  function coverageRows() {
    const skip = new Set(["archived", "rejected", "proposed_na"]);
    const rows = [];
    for (const i of state?.items || []) {
      if (skip.has(i.status_key)) continue;
      for (const m of i.impact || []) {
        if (!TIER[m.kind]) continue;
        rows.push({
          kind: m.kind, item_id: i.id, regulator: i.regulator, item_title: i.title,
          regimes: i.regimes, status: i.status, deadline: i.deadline,
          what: m.kind === "gap" ? (m.requirement || m.name) : m.name,
          owner: m.kind === "gap" ? null : m.owner,
        });
      }
    }
    const order = { gap: 0, weak: 1, match: 2 };
    rows.sort((a, b) => (order[a.kind] - order[b.kind]) || String(a.regulator).localeCompare(b.regulator));
    return rows;
  }

  function renderGaps() {
    const all = coverageRows();
    fillSelect("g-reg", all.map((g) => g.regulator), "All regulators");
    const q = $("g-search").value.trim().toLowerCase(), kind = $("g-kind").value, reg = $("g-reg").value;
    const rows = all.filter((g) => (!kind || g.kind === kind) && (!reg || g.regulator === reg) &&
      (!q || [g.what, g.regulator, g.item_title, g.owner].join(" ").toLowerCase().includes(q)));
    const nGap = all.filter((g) => g.kind === "gap").length;
    const nWeak = all.filter((g) => g.kind === "weak").length;
    const nMatch = all.filter((g) => g.kind === "match").length;
    $("gaps-filters").hidden = !all.length;
    $("gaps-summary").textContent = all.length
      ? `${nGap} confirmed · ${nWeak} need review · ${nMatch} matched / covered`
      : "";
    if (!all.length) { $("gaps-body").innerHTML = `<p class="empty">${hasResults() ? "No coverage rows yet. This does not establish compliance." : "Run a scan first."}</p>`; return; }
    if (!rows.length) { $("gaps-body").innerHTML = `<p class="empty">No rows match these filters.</p>`; return; }
    $("gaps-body").innerHTML = `<ul class="ref-list">${rows.map((g) => `<li>
      <p><span class="kind-${esc(g.kind)}">${esc(TIER[g.kind])}</span></p>
      <p>${esc(g.what)}</p>
      <p class="small muted">${g.owner ? esc(g.owner) : `<span class="owner-gap">Owner needed</span>`} · ${esc(g.deadline)} · ${esc(g.status)}</p>
      <p>${itemLink(g.item_id, g.regulator, g.item_title)}<span class="sub">${esc((g.regimes || []).join(", "))}</span></p>
    </li>`).join("")}</ul>`;
  }

  // ---------- Sources ----------
  function renderSources() {
    const all = state?.sources_list || [];
    const down = all.filter((x) => !x.ok && x.status !== "not scanned").length;
    $("sources-summary").textContent = all.length ? `${all.length} regulators · ${down} down${state.scanned_at ? ` · last scan ${state.scanned_at}` : ""}` : "";
    if (!all.length) { $("sources-body").innerHTML = `<p class="empty">Run a scan to see the monitored regulators.</p>`; return; }
    $("sources-body").innerHTML = `<ul class="ref-list">${all.map((x) => {
      const status = x.ok ? "Available" : state.demo_mode && x.status !== "not scanned" ? "Unavailable" : esc(x.status);
      return `<li>
        <p><strong>${esc(x.name)}</strong> · <span class="${x.ok ? "st-ok" : "st-down"}">${status}</span></p>
        <p class="small muted">${x.publications} publication${x.publications === 1 ? "" : "s"} · ${x.awaiting} awaiting review</p>
        <details class="original"><summary>Source details</summary>
          <p>${esc(x.level)} · ${esc(x.country)} · ${esc(x.kind)}<br>
          Latest published: ${x.latest ? fmt(x.latest) : "Unknown"}
          ${state.demo_mode ? "" : `<br><span class="mono">${esc(x.where)}</span>`}</p>
        </details>
      </li>`;
    }).join("")}</ul>`;
  }

  function renderAudit() {
    const a = state.audit || { ok: true, count: 0, rows: [] };
    const item = current();
    const events = item ? a.rows.filter(r => r.doc_id === item.doc_id) : a.rows;
    $("audit-scope").hidden = !item;
    $("audit-scope").textContent = item ? `${item.regulator} · ${item.title}` : "";
    $("audit-back").textContent = item ? "← Back to publication" : "← New regulations need review";
    $("audit-filters").hidden = !events.length;
    $("integrity").hidden = !a.count && a.ok;
    $("chain").textContent = a.ok ? "Hash chain verified" : "Hash chain check failed";
    $("chain").classList.toggle("err", !a.ok);
    fillSelect("a-actor", events.map(r => r.actor), "All actors");
    fillSelect("a-reg", events.map(r => r.regulator).filter(r => r && r !== "—"), "All regulators");
    $("a-reg").hidden = !!item;
    const q = $("a-search").value.trim().toLowerCase(), actor = $("a-actor").value, reg = $("a-reg").value;
    const rows = events.filter(r => (!actor || r.actor === actor) && (!reg || r.regulator === reg) &&
      (!q || [r.action, r.doc_id, r.detail, r.actor, r.regulator].join(" ").toLowerCase().includes(q)));
    $("audit-clear").hidden = !(item || q || actor || reg);
    $("audit-summary").textContent = a.count ? `${rows.length} of ${a.count} events · Newest first` : "";
    if (!rows.length) {
      $("audit-body").innerHTML = `<p class="empty">${!a.count ? "No events yet. Run a scan first." : "No matching events in the available history."}</p>`;
      return;
    }
    $("audit-body").innerHTML = `<ol class="events">${rows.map(r => {
      const human = r.actor.startsWith("human:");
      const who = r.actor.replace(/^human:/, "Reviewer: ").replace(/^agent:/, "Agent: ").replaceAll("_", " ");
      return `<li><details class="${human ? "human-event" : ""}">
        <summary><span><strong>${esc(r.action)}</strong><span class="sub">${esc(who)}${item || !r.regulator || r.regulator === "—" ? "" : ` · ${esc(r.regulator)}`}</span></span>
          <span class="small muted">${esc(r.ts)}</span></summary>
        ${r.detail ? `<p>${esc(r.detail)}</p>` : ""}
        <p class="small mono">${esc(r.actor)} · ${esc(r.doc_id)} · Hash prefix: ${esc(r.hash)}</p>
        ${r.item_id ? `<button type="button" class="linkbtn" data-item="${esc(r.item_id)}">Open publication</button>` : ""}
      </details></li>`;
    }).join("")}</ol>`;
  }

  function drawPage() {
    if (view === "work") renderReview();
    if (view === "sources") renderSources();
    if (view === "audit") renderAudit();
  }
  function render() {
    if (!state) return;
    if (state.demo_mode) me = DEMO_REVIEWER;
    else if (me === null) {
      try { me = localStorage.getItem(reviewerKey); } catch (_) { /* storage blocked */ }
      me ||= state.reviewer || DEMO_REVIEWER;
    }
    renderHeader(state);
    $("owner-list").innerHTML = state.demo_mode ? "" : (state.owners || []).map((o) => `<option value="${esc(o)}"></option>`).join("");
    fillSelect("f-reg", (state.items || []).map((i) => i.regulator), "All regulators");
    fillSelect("f-regime", (state.items || []).flatMap((i) => i.regimes).filter((r) => r !== "—"), "All regimes");
    if (view !== "work") $("detail").replaceChildren();
    drawPage();
    document.title = `${TITLES[view] || "RegWatch"} · RegWatch`;
  }

  // ---------- navigation and filters ----------
  document.addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    if (e.target.closest(".js-start")) {
      if (e.target.closest(".js-start").disabled) return;
      hasResults() ? showWorkQueue() : startScan();
      return;
    }
    const link = e.target.closest('a[href^="#"]');
    if (link) {
      e.preventDefault();
      const dest = link.hash.slice(1);
      if (dest === "content") return jump("content");
      if (dest === "how" || dest === "workspace" || dest === "overview") {
        if (view !== "research") setView("research");
        jump(dest);
        return;
      }
      if (link.id === "audit-back" && current()) return showPublication(current());
      if (dest === "audit") clearFilters("audit-filters");
      if (PAGE[dest]) {
        const next = PAGE[dest];
        if (next !== "audit" && dest !== "detail") {
          selected = null;
          step = "queue";
        }
        view = next;
        showViews(next);
        history.pushState({ item: selected, stage: step }, "", `#${dest}`);
        render();
        if (dest !== HASH[next] && $(dest)) jump(dest);
        else window.scrollTo(0, 0);
        return;
      }
      if (link.id === "about") {
        $("limitations").open = true;
        $("limitations").querySelector("summary").focus();
      }
    }
    const itemId = e.target.closest("[data-item]")?.dataset.item;
    const item = itemId && state?.items.find(i => i.id === itemId);
    if (item) showPublication(item);
    if (e.target.closest("[data-next]") && pending().length) showPublication(pending()[0]);
    if (e.target.closest("#guide-decision")) {
      step = "decision";
      render();
      jump("plan");
    }
    if (e.target.closest("[data-trace]")) {
      clearFilters("audit-filters");
      step = "trace";
      view = "audit";
      showViews("audit");
      history.pushState({ item: selected, stage: step }, "", "#audit");
      render();
      jump("audit");
    }
  });

  function clearFilters(id) {
    const box = $(id);
    if (!box) return;
    box.querySelectorAll("input,select").forEach(el => { el.value = ""; });
    box.querySelectorAll(".chip").forEach(el => el.setAttribute("aria-pressed", "false"));
    if (id === "tasks-filters") onlyMine = onlyUnassigned = onlySoon = false;
    const clear = box.querySelector(".filters .linkbtn");
    if (clear) clear.hidden = true;
    const summary = box.querySelector("summary");
    if (summary) summary.textContent = "Search & filters";
  }
  for (const id of ["queue-filters", "tasks-filters", "gaps-filters", "audit-filters"]) {
    const box = $(id);
    const clear = document.createElement("button");
    clear.type = "button";
    clear.className = "linkbtn";
    clear.textContent = "Clear filters";
    clear.hidden = true;
    box.querySelector(".filters").append(clear);
    const refresh = () => {
      drawPage();
      const active = [...box.querySelectorAll("input,select")].some(el => el.value) || box.querySelector('[aria-pressed="true"]');
      clear.hidden = !active;
      box.querySelector("summary").textContent = `Search & filters${active ? " · Filtered" : ""}`;
    };
    clear.addEventListener("click", () => { clearFilters(id); refresh(); box.querySelector("summary").focus(); });
    box.addEventListener("input", refresh);
    box.querySelectorAll(".chip").forEach(button => button.addEventListener("click", () => {
      const on = button.getAttribute("aria-pressed") !== "true";
      button.setAttribute("aria-pressed", String(on));
      if (button.id === "t-mine") onlyMine = on;
      if (button.id === "t-unassigned") onlyUnassigned = on;
      if (button.id === "t-soon") onlySoon = on;
      refresh();
    }));
  }
  $("f-action").addEventListener("click", () => {
    needsAction = !needsAction;
    renderQueue();
  });
  $("audit-clear").addEventListener("click", () => {
    clearFilters("audit-filters");
    selected = null;
    step = "queue";
    render();
    jump("audit");
  });

  function ownersFor(id) {
    const out = {};
    Object.entries(draftOwners).forEach(([k, v]) => { const [tid, key] = k.split("|"); if (tid === id) out[key] = v; });
    return out;
  }

  $("detail").addEventListener("input", (e) => {
    if (e.target.id !== "me") return;
    saveMe(e.target.value);
    e.target.removeAttribute("aria-invalid");
    renderHeader(state);
  });

  $("detail").addEventListener("click", (e) => {
    const b = e.target.closest("[data-me]");
    if (!b) return;
    if (!me) {
      $("me").setAttribute("aria-invalid", "true");
      $("note-err").textContent = "Type your name first, then assign tasks to yourself.";
      $("me").focus();
      return;
    }
    document.querySelectorAll("#detail .owner-in[data-key]").forEach((inp) => {
      if (b.dataset.me === "all" || !inp.value.trim()) {
        inp.value = me;
        inp.dispatchEvent(new Event("input", { bubbles: true }));
      }
    });
  });

  // Draft owner on a proposed task (sent with the decision).
  $("detail").addEventListener("input", (e) => {
    const inp = e.target.closest(".owner-in[data-key]");
    if (!inp) return;
    draftOwners[`${selected}|${inp.dataset.key}`] = inp.value.trim();
    inp.classList.toggle("unassigned", !inp.value.trim());
    inp.classList.add("changed");
  });

  // Reassign an existing task: saved when the field loses focus or Enter is pressed.
  async function reassign(inp) {
    const owner = inp.value.trim();
    if (starting || saving || inp.dataset.saving || owner === (inp.dataset.orig ?? inp.defaultValue)) return;
    inp.dataset.saving = "1";
    try {
      const data = await requestState("/api/task/assign", { task_id: inp.dataset.task, owner, reviewer: me });
      if (data.seq < state.seq) return;
      const parent = inp.closest("main");
      if (!parent) { state = data; render(); return; }
      const focus = document.activeElement === inp;
      const open = inp.closest("details[open]");
      state = data;
      render();
      const updated = [...parent.querySelectorAll("[data-task]")].find(x => x.dataset.task === inp.dataset.task);
      if (open && updated?.closest("details")) updated.closest("details").open = true;
      if (focus) updated?.focus({ preventScroll: true });
    } catch (err) {
      if (state.demo_mode) inp.value = inp.dataset.orig;
      const error = document.createElement("div");
      error.setAttribute("role", "alert");
      error.className = "err";
      error.textContent = errorMessage(err, "Could not save the owner. Refresh to check your session.");
      inp.parentElement?.querySelector(".err")?.remove();
      inp.after(error);
      delete inp.dataset.saving;
    }
  }
  ["detail", "tasks-body"].forEach((id) => {
    $(id).addEventListener("change", (e) => { const inp = e.target.closest(".owner-in[data-task]"); if (inp) reassign(inp); });
    $(id).addEventListener("keydown", (e) => {
      const inp = e.target.closest(".owner-in[data-task]");
      if (inp && inp.tagName === "INPUT" && e.key === "Enter") { e.preventDefault(); inp.blur(); }
    });
  });

  function onDecisionField(e) {
    if (e.target.name === "action") {
      draft().action = e.target.value;
      updateChoice();
      $("note").removeAttribute("aria-invalid");
      $("note-err").textContent = "";
    }
    if (e.target.id === "note") {
      draft().note = e.target.value;
      e.target.removeAttribute("aria-invalid");
      $("note-err").textContent = "";
    }
  }
  $("detail").addEventListener("input", onDecisionField);
  $("detail").addEventListener("change", onDecisionField);

  $("detail").addEventListener("click", async (e) => {
    if (!e.target.closest("#save") || saving || busy() || !draft().action) return;
    const { action } = draft();
    const id = selected;
    const note = $("note");
    const meIn = $("me");
    if (meIn && !meIn.value.trim()) {
      meIn.setAttribute("aria-invalid", "true");
      $("note-err").textContent = "Enter a reviewer label for the audit trail.";
      meIn.focus();
      return;
    }
    if (meIn) saveMe(meIn.value);
    if (action !== "approve" && !note.value.trim()) {
      note.setAttribute("aria-invalid", "true");
      $("note-err").textContent = action === "reject" ? "Say why this is not applicable before closing it." : "Describe what you changed.";
      note.focus();
      return;
    }
    saving = true;
    renderHeader(state);
    updateChoice();
    try {
      const data = await requestState("/api/decision", {
        thread_id: id, action, comment: note.value, owners: ownersFor(id), reviewer: me,
      });
      drafts.delete(id);
      for (const key of Object.keys(draftOwners)) if (key.startsWith(`${id}|`)) delete draftOwners[key];
      if (!(data.seq < state.seq)) state = data;
      render();
      if (view === "work" && selected === id) jump("receipt");
    } catch (err) {
      const message = errorMessage(err, "Could not save the decision. Reload to check the audit trail.");
      const target = selected === id && $("note-err");
      if (target) target.textContent = message;
      else notice(message);
    } finally {
      saving = false;
      renderHeader(state);
      if ($("save")) updateChoice();
    }
  });

  let guidedScan = false;
  function showWorkQueue(navigation = "push") {
    view = "work";
    selected = null;
    step = "queue";
    showViews("work");
    if (navigation !== "restore") history[`${navigation}State`]({ item: null, stage: "queue" }, "", "#inbox");
    render();
    jump(caseItem() ? "queue-intro" : "inbox");
  }
  function caseItem() {
    return (state?.items || []).find((i) => isCase(i) && !DONE.has(i.status_key));
  }

  function resetDrafts() {
    draftOwners = {};
    drafts.clear();
    needsAction = true;
    ["queue", "tasks", "gaps", "audit"].forEach(k => clearFilters(`${k}-filters`));
  }

  function applySnapshot(next) {
    const expired = state?.demo_mode && next.status === "idle" && hasResults();
    state = next;
    if (expired) resetDrafts();
    if (state.status === "error") notice(state.demo_mode ? "Scan failed. Please try again." : `Scan failed: ${state.error}`);
    if (guidedScan && state.status !== "running") {
      guidedScan = false;
      if (state.status === "done" && view === "work") {
        showWorkQueue("replace");
        return;
      }
    }
    render();
    if (expired) notice("Demo session expired. Start a new sample scan.");
  }

  async function startScan() {
    if (!state || starting || saving || state.status === "running") return;
    if (state.demo_mode && hasResults() && !window.confirm("Restart demo? This clears all decisions, notes, tasks and audit events in this session and runs a fresh sample scan.")) return;
    starting = true;
    notice("");
    guidedScan = true;
    view = "work";
    selected = null;
    step = "queue";
    showViews("work");
    history.pushState({ item: null, stage: "queue" }, "", "#inbox");
    render();
    const previous = state;
    try {
      const data = await requestState("/api/run", null);
      starting = false;
      resetDrafts();
      // A fast stream can deliver completion before the POST response.
      applySnapshot(state !== previous && state.seq > data.seq ? state : data);
      if (state.status === "running") scheduleRefresh();
    } catch (err) {
      starting = guidedScan = false;
      render();
      const message = errorMessage(err, "Could not start the scan. Please retry.");
      notice(message);
    }
  }
  $("guide-scan").addEventListener("click", startScan);
  $("run-btn").addEventListener("click", startScan);

  // A scan must still finish visibly when a proxy buffers server-sent events.
  let refreshTimer;
  function scheduleRefresh() {
    clearTimeout(refreshTimer);
    refreshTimer = setTimeout(async () => {
      if (state.status !== "running") return;
      const previous = state;
      try {
        const next = await requestState("/api/state");
        if (state === previous) applySnapshot(next);
        if (state.status === "running") scheduleRefresh();
      } catch {
        $("connection").hidden = false;
      }
    }, 2000);
  }

  let stream;
  async function connect() {
    $("retry").disabled = true;
    stream?.close();
    try {
      // Establish the visitor cookie before opening the stream or enabling writes.
      applySnapshot(await requestState("/api/state"));
      $("connection").hidden = true;
      if (state.status === "running") scheduleRefresh();
      if (!window.EventSource) return;
      stream = new EventSource("/api/stream");
      stream.onmessage = (m) => {
        try {
          const next = JSON.parse(m.data);
          if (next.seq === state.seq && next.seq != null) return;
          if (next.seq < state.seq && next.status !== "idle") return;
          if (starting) state = next;
          else if (!saving) applySnapshot(next);
        } catch {
          $("connection").hidden = false;
        }
      };
    } catch {
      $("connection").hidden = false;
      $("scan-meta").textContent = "Connection failed";
    } finally {
      $("retry").disabled = false;
    }
  }
  $("retry").addEventListener("click", connect);
  restore();
  connect();
})();
