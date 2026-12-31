# RegWatch · AI governance and human accountability

**Who is accountable when AI decides what gets reviewed?**

At a fictional European financial institution, a reviewer must approve every
new compliance task. But the software can miss a duty or archive an entire
publication before it reaches review. Try spotting one omission yourself.

## A reviewer's walkthrough

1. **Start sample scan** (or **Continue review**) opens the BaFin evidence.
   Compare translated excerpt 2 with **What the agents found**. Did they
   catch the duty to record ICT contracts in a register? Expand the source
   wording, dates or policy matches for context.
2. Select **Review & decide**. Check the proposed tasks and owners. Use
   **Back to evidence** if you need another look.
3. In the separate decision form, nothing is preselected. Choose **Approve**,
   **Approve with edits** or **Not applicable**. Give a reason for the last
   two, then select **Save decision**. A note about a missing duty does not
   create a task for it.
4. On the receipt, select **View decision in audit trail**. Only that
   publication's events appear. Expand an event for details and its hash.
   **Show all events** clears the filter.

Choose **Next pending review** to continue or **Review queue** to browse
pending cases. **Show all publications** includes decisions and any automatic
archives. Expand **Scan summary** for totals or **How it works & limitations**
on the landing page for background.

**Menu** contains My tasks, Gaps, Sources, Audit trail and Restart demo.
Use fictional details only. Each browser session uses the fictional reviewer
John Johnson, without a login. Restarting the demo clears your work. Sessions
expire after 30 idle minutes or sooner if the service restarts.

## What the prototype demonstrates

The [workflow](regwatch/graph.py) uses LangGraph, Pydantic and FastAPI.
Specialised agents screen for relevance, extract cited requirements, compare
them with fictional policies and check quotes. A final *not relevant* result
is automatically archived. Cases sent for review pause for a decision:
only approval or approval with edits authorises simulated tasks.

The demo uses deterministic rules on eight bundled excerpts from ESMA, EBA,
BaFin, AFM, CNMV and AMF. It does not poll live sites, call a hosted model
or send tasks to real people. This small multilingual sample informed
development; it cannot establish accuracy on unseen material or prove that
human review prevents errors. A consistent audit trail cannot authenticate
the reviewer or establish legal correctness.

[Oversight boundaries and proposed evaluation](docs/README.md) ·
[Safe export and Render hosting](docs/DEPLOYMENT.md)

## Run locally

From the demo root with Python 3.12, in a clean environment without API keys:

```sh
python3.12 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-demo.txt
REGWATCH_DEMO=1 REGWATCH_USE_LLM=0 python -m uvicorn ui.server:app \
  --host 127.0.0.1 --port 10000 --workers 1 --no-access-log
```

Open [RegWatch](http://127.0.0.1:10000/). No credentials or external
services are required for the scan. Following a regulator link opens an
external site.

Independent research prototype. No institutional or regulatory affiliation.
Not legal advice or a compliance assessment.
