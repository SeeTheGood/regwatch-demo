# Where human oversight begins

[Try the walkthrough](../README.md) · [Run or host the demo](DEPLOYMENT.md)

**Research question:** Who is accountable when AI decides what gets reviewed?
RegWatch separates three decisions that a single “human in the loop” label can hide.

## 1. Which publications reach a reviewer?

The institution profile defines the countries, activities and exclusions that
shape screening. A classifier scores a publication; a second check rereads the
excerpt using different rules but shares the profile and vocabulary. Agreement
is not independent evidence that the rules are adequate.

The [arbiter](../regwatch/governance.py) can settle a disagreement using an
explicit exclusion or a confidence-weighted vote. A near tie goes to review.
If the final result is *not relevant*, the [graph](../regwatch/graph.py)
records `archived_not_relevant` and stops **without a reviewer decision**.
This is different from a reviewer selecting *Not applicable*. An archived
item has no approval step; making it visible afterwards does not make it reviewed.
With the current bundled sample, all eight publications reach review. The
archive route exists in the graph but is not triggered by this sample.

An institution would need an accountable owner for scope changes, a way to
challenge and reopen exclusions, and independent sampling of archived documents.
Sampling high-confidence items already in the queue cannot detect false negatives
outside it.

## 2. Which duties survive extraction?

Even if a publication reaches review, the agent may omit a duty. Compare the
second German passage in [BaFin's ICT sample](../data/real/sources/bafin.json)
with the extracted requirements. The offline extractor returns passages 1
and 3 but misses passage 2. It describes a register in the indicative mood,
without any of the [obligation markers](../regwatch/config.py) the extractor
looks for. Both returned quotes can pass verification while a duty is missing.

The [critic](../regwatch/agents/critic.py) looks for a cited passage and a
verbatim quote in the stored text. A failed check can trigger one retry; still
unsupported obligations are removed and the case escalates. This checks textual
support, not whether the summary preserves meaning, the source is binding or
all obligations were found. A policy similarity score measures word overlap.
A gap might mean incomplete indexing, not a missing control.

## 3. Who authorises follow-up?

Relevant cases pause at a LangGraph interrupt, including high-confidence cases.
Degraded analysis also routes to review. The web reviewer can:

- **Approve** or **approve with edits** to authorise proposed follow-up.
  The latter requires a note. The note documents the change; it does not
  automatically add a task for a missed duty or rewrite the extracted text.
  An approved case with no usable obligations may need a manual assessment task.
- Select **Not applicable** with a reason. That records a decision without
  creating tasks for that item.

Tasks are local simulations. An owner assignment is not evidence that someone
accepted or completed the work. The audit view distinguishes automated actions
from the simulated reviewer. Its [hash chain](../regwatch/memory.py) checks
consistency of recorded events, not completeness, identity or legal correctness.
There is no independently retained record. The demo does not test whether a
human actually read the evidence.

## How to test the hypothesis

One hypothesis is that reviewers shown the underlying passages and a sample of
excluded items will detect more missed duties than reviewers shown only the
proposals. Test it on **unseen** publications labelled independently by
multilingual specialists, with disagreements adjudicated before comparison.
Randomise the review interface and compare missed obligations, incorrect
acceptances, justified overrides and review time. Report false exclusions
separately by language and regulator, using all screened documents as the
sampling frame. More approvals alone would not demonstrate better oversight.

This is a proposed study, not a result. The eight excerpts informed development.
Their illustrative labels, supplied translations and dates are not an
independently validated benchmark. Verify context and applicable dates against
authoritative material before drawing any legal conclusion.
