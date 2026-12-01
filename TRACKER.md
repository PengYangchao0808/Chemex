# ChemData V0.1.0 — development tracker

Status legend: **done** (implemented + verified here) · **partial** (implemented, limited by the
environment) · **blocked** (cannot be verified in this environment; exact reason recorded).

**Publication boundary (2026-12-01).** The public repository ships an anonymised paper index and a
**6-entry `p05` demo package** (`benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json`).
The full research corpus — 15 papers / 47 curated experiments, `gold-seed.json`, the per-paper input
stubs, the recorded fixtures and the dev/release manifests — is **local-only** (git-ignored, absent
from a clean clone). Counts below that mention 15 papers / 47 experiments / 14 p05 entries were
**measured on the local corpus**, not published; the shipped demo is always 6 entries.

Measured on the pre-publication local checkout: ~250 automated tests green (JS host 74, client 35,
Python chemistry 41, skill 22, regression 74), bundle installed and active in profile `desktop`, live
slot `main/chemdata-review`, real p05 import / stats / ml-dataset export (14 rows, local corpus).

## V0.0.0 · Benchmark Foundation — 4/5

- [x] Pin DSH + upstream versions (`upstream.lock.json`: DSH `0.2.2-rc.5`; ReactionSeek `v1.0.1-nc` =
      `6d42c4a1c5e47e1a5544b67a5b3ce9b00dbf8f6a`; RxnMiner `main` = `f2459e0d…`, untagged)
- [x] Verify code/data reuse authorization (`THIRD_PARTY_NOTICES.md`, `docs/UPSTREAM_MAP.md`):
      ReactionSeek MIT; RxnMiner no license → knowledge-only; ChemRxn-Bench gated CC BY-NC-SA-4.0
- [x] Freeze official test resources — **blocked on access**: ChemRxn-Bench (gated HF, manual approval) and
      Organic Syntheses corpus not downloaded; manifests declare the exact enable steps, 0 fake items
- [x] Official scorer adapter — `benchmark/scorers/reaction_f1.py` re-implements the paper's per-figure
      strict macro-F1 (stereo, one-to-one, failures = 0); **not byte-compatible** with the official scorer
      (gated) — documented in `docs/BENCHMARK.md`
- [x] B00/B01 initial baselines — harness runs B00–B05; model runs `blocked` with verbatim
      `MISSING_CREDENTIAL` from a real headless invocation + profile/tooling reason

## V0.0.1 · Unified Chemistry Skill — 5/5

- [x] Merge ReactionSeek/RxnMiner domain knowledge — `skills/chemdata/SKILL.md` (180 lines) + 7 references
      + 3 lessons; original wording only
- [x] Six professional tool scripts — `document.py`, `chemistry.py`, `rgroup.py`, `normalize.py`,
      `render.py`, `ocsr.py` (+ `_common.py`), 38 CLI subcommands, error taxonomy
- [x] Three core contracts frozen — `contracts/{task-spec,review-package,review-event}.schema.json`
- [x] Native DSH Skill Registry — `ctx.skills.register(...)`, verified live in the session catalog
- [x] B02-S/B02 ablation — configs complete; runs `blocked` (same credential/profile reasons)

## V0.0.2 · Autonomous Tool Agent — 4/5

- [x] Agent autonomous code generation/execution — DSH generic execution + workspace
      `generated-tools/{temporary,candidates,approved}` convention documented in the skill
- [x] Generated-tool test/reuse mechanism — `feedback.js` candidates gated by a passing regression run;
      agents cannot self-approve or mutate `skills/`
- [x] Unattended PDF/SI extraction — supported by skill procedure + document tools; **not demonstrated**
      because no source PDFs exist in this workspace
- [x] Budget management + failure recovery — task constraints (`budgetTokens`, `timeoutSeconds`),
      `run.py` timeout/retry/isolation/resume, task-level failure isolation tested
- [ ] B03/B04 capability report — **blocked**: needs a model-scored run; harness + matrix ready

## V0.0.3 · Human Review Workbench — 5/5

- [x] Literature ↔ structure side-by-side — evidence column (page text / seed-row cell / explicit missing),
      RDKit SVG reaction card
- [x] Field-level evidence — anchors per field, quote highlight, missing-evidence state
- [x] Shared template + condition aggregation — template reviewed once, table grouping, cascade re-review
- [x] Fast correction + full-keyboard review — A/E/R/D/N/S/? + J/K, inline SMILES/Molfile validation
- [x] Review events + VRPH — append-only events, ack-gated confirmation, live VRPH, error categories

## V0.1.0 · Verified Data Agent — 5/6

- [x] Independent re-extraction of 15 seed papers — **partial**: 47 experiments imported as candidate
      seed from the workbook (measured on the local corpus; that corpus is not published); agent
      re-extraction blocked without PDFs and model access
- [x] Confirm existing + add new experiments — workbench supports add/confirm/reject/defer; p05 flow verified
- [x] Feedback learning samples — `chemdata_feedback` classify/propose/training-set + gated approval
- [ ] B05 + independent held-out report — **blocked** (no model-scored baseline to compare)
- [x] Export Excel/JSONL/RPH — JSONL/CSV/xlsx/RPH-ready + sha256 manifest, verified on p05 (14 rows of
      the local corpus; the published demo exports 6 rows)
- [x] Publish installable DSH plugin — installed, activated, 11 tools + skill + panel live; audit
      READY-WITH-FIXES with P1 fixes applied

## Honest capability scorecard

| Metric | Status | Note |
|---|---|---|
| Strict Reaction F1 | blocked | needs model-scored run on gated data |
| Connectivity F1 | blocked | same |
| Reaction Recall | blocked | same |
| Condition Accuracy | measured (synthetic) | 1.000 clean / 0.9524 dropped-experiment probe |
| Yield Accuracy | measured (synthetic) | 0.9524 with `<10%` qualifier loss injected (correctly penalised) |
| Failed Reaction Recall | blocked | corpus has no failed-reaction gold yet |
| Evidence Accuracy | measured (synthetic) | 0.9524 with an anchor removed (correctly penalised) |
| Valid JSON Rate | measured | import validates against the frozen schema; invalid output rejected |
| Average Tokens / Time per Figure | blocked | no live model run |
| VRPH | measured (UI) | live value in workbench; human trial not yet run |

No score in this table is a model result. `benchmark/reports/*.json` carries `mode` and `notAModelResult`
for every number; external paper values are `referenceOnly`.
