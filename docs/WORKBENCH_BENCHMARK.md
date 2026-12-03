# Workbench: benchmark review additions (V0.1.1 specification, not implemented)

Status: **specified only.** V0.1.1's acceptance criterion is a credible real evaluation plus a repeatable
error→revision loop, so the Workbench work is scoped here rather than half-built. Each item names the
existing seam it extends; none requires a new pipeline.

## 1. Benchmark failure viewer

**Goal.** Open a benchmark run inside the existing Review Workbench and see, per task, what the agent
produced versus the reference, with the failing field highlighted.

**Seam.** `chemdata_review` already exposes stored run packages (`command=get`), and
`benchmark/runs/<runId>/` already holds `run.json`, `raw/<taskId>.json`, `predictions/`, `scores.json`.
The viewer needs one read-only RPC: `benchmark/errors.py` tickets are already keyed by
`(runId, taskId, entryLabel, subcategory)`.

**Minimum viable panel.** Three columns: source text/PDF, prediction, reference; the field rows that
differ are tinted with the ticket subcategory; clicking a row shows the evidence quote and the
`contractProjection` actions for that task.

**Acceptance.** Opening `B02-chemu-dev` shows 8 tasks, the 5 label-alignment tickets, and the
condition/yield mismatch rows without loading any file by hand.

## 2. Original-evidence comparison

**Goal.** For every mismatched field, show the exact source span the reference used and the span the
agent quoted, side by side.

**Seam.** `evidence[].anchor` already carries `sourcePath`/`entry`/`quote`; the reference side carries
`evidenceSpan` in the gold file. `benchmark/scorers/evidence_quote.py` already implements the verbatim
substring check this panel visualises.

**Acceptance.** An ungrounded quote is visually obvious (highlighted as absent from the source), and the
panel never shows a "match" it did not verify as a substring.

## 3. Human revision statistics

**Goal.** Count what humans actually change per review session: fields corrected, entries added/dropped,
structures re-drawn, and time spent.

**Seam.** ReviewEvents are append-only and already carry before/after; the Workbench's `verify/flag/
reject/undo` actions are the record. Aggregate per paper and per field, not per session, so a
correction trend is visible across runs.

**Acceptance.** For the p05 demo package, a full review produces one row per field with
`{before, after, kind, reviewerMinutes}`; a second review of the same package reports zero changes.

## 4. VRPH (verified reviews per hour)

**Goal.** The capability report's `vrph` metric is currently blocked with reason "no human review events
supplied". V0.1.1 keeps it blocked rather than inventing a denominator.

**Definition.** `VRPH = (# human_confirmed records) / (sum of review session hours)`, where a session
hour is the wall time between the first and last ReviewEvent of a session with an active reviewer.
Records rejected or still `machine` do not count in the numerator.

**Seam.** `scorers/run_health.py` computes the metric from ReviewEvents; it reports `null` plus a reason
when no events exist, which is the current honest state.

**Acceptance.** A real reviewed run yields a non-null VRPH with the event ids and session ids recorded
next to it, so the number can be recomputed by hand.

## 5. What V0.1.1 does *not* claim here

Nothing in this document is implemented, and no report claims a Workbench benchmark view, a VRPH value,
or human revision statistics. The specification exists so the next increment does not redesign the
data model: all four items read artefacts that V0.1.1 already produces.
