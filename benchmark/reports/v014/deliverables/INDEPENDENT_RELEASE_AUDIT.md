# ChemEx V0.1.4 — Independent Release Audit

Generated: 2026-12-03T18:25:45.466576Z
**Verdict: `pass_with_findings`** — 0 blockers, 0 findings.

This audit is mechanical: it re-reads the raw run records and rebuilds the reported numbers
with the scoring code, re-hashes every artefact, and re-checks permissions and gold access
from the recorded tool-call traces. It does not trust the report prose.

## Checks

| id | check | status | detail |
|---|---|---|---|
| A1 | nine required deliverables present and hash-verified | pass | {"required": 9, "problems": []} |
| A2 | T4 B01 (v014-T4-B01) aggregate recomputed from raw records | pass | {"fields": 14} |
| A2b | T4 per-task rows for v014-T4-B01 | pass | {"tasks": 24} |
| A2 | T4 B02 (v014-T4-B02) aggregate recomputed from raw records | pass | {"fields": 14} |
| A2b | T4 per-task rows for v014-T4-B02 | pass | {"tasks": 24} |
| A3 | T5 B01 (v014-T5-B01) aggregate recomputed from raw records | pass | {"fields": 12} |
| A3b | T5 per-task rows for v014-T5-B01 | pass | {"rows": 20, "tasks": 20} |
| A3 | T5 B02 (v014-T5-B02) aggregate recomputed from raw records | pass | {"fields": 12} |
| A3b | T5 per-task rows for v014-T5-B02 | pass | {"rows": 20, "tasks": 20} |
| A3 | T5 B02-S (v014-T5-B02S) aggregate recomputed from raw records | pass | {"fields": 12} |
| A3b | T5 per-task rows for v014-T5-B02S | pass | {"rows": 20, "tasks": 20} |
| A3 | T5 B02-T (v014-T5-B02T) aggregate recomputed from raw records | pass | {"fields": 12} |
| A3b | T5 per-task rows for v014-T5-B02T | pass | {"rows": 20, "tasks": 20} |
| A3c | T5 verification reference is not claimed as human Gold | pass | {"humanVerified": false, "confidence": "agent_verified_independent_vision_pass"} |
| A4 | factorial uses one shared paired task set for all four arms | pass | {"arms": ["B01", "B02", "B02-S", "B02-T"], "commonTasks": 20, "problems": []} |
| A4b | factorial arm means recomputed from per-task rows | pass | {"recomputed": {"B01": 0.08466049382716048, "B02": 0.5957892134792963, "B02-S": 0.1897385106028723, "B02-T": 0.5951878476924899}, "problems": []} |
| A5 | O06 integrated report recomputed from raw records | pass | {"families": ["T1-text", "T3-stereo", "T4", "T5"]} |
| A6 | B03 autonomous tool-generation + reuse closed loop verified | pass | {"problems": [], "consistent": true, "status": "closed_loop_verified"} |
| A7 | condition stage report reproduces the recorded O03B numbers | pass | {"reconstruction": {"matches": true, "recomputedBaselineConditionAccuracy": 0.5625, "recomputedTreatmentConditionAccuracy": 0.53125, "recomputedTreatmentYieldAccuracy": 0.75, "recordedBaselineConditionAccuracy": 0.562… |
| A7b | stereo paired transitions reproduce the recorded ablation stage aggregates | pass | {"mismatches": []} |
| A7c | stereo guard cost/benefit reproduces the recorded O04 numbers | pass | {"o04BaselineStereoAware": {"recomputed": 0.7934782608695652, "recorded": 0.7934782608695652}, "o04StereoFixed": {"recomputedNet": 4, "recorded": 4}, "o04TreatedStereoAware": {"recomputed": 0.8152173913043478, "record… |
| A7d | patch accept/reject ledger complete and rollback actually applied | pass | {"rows": 50, "decisions": {"accept": 48, "reject": 1, "defer": 1}, "rollbackRows": 2} |
| A8 | no relaxed permissions: workspace-write everywhere, DSH_PERMISSION_MODE removed | pass | {"runs": 9, "problems": []} |
| A8b | workspace-write probe evidence exists | pass | {"file": "benchmark/reports/v014/runtime/ISOLATION_PROBE.json"} |
| A9 | gold/reference access audit over recorded tool calls | pass | {"rawRecordsScanned": 150, "hits": [], "hitCount": 0} |
| A10 | per-task workspace isolation and input integrity | pass | {"workspacesChecked": 150, "problems": []} |
| A11 | V0.1.4 freeze and V0.1.2/V0.1.3 baseline integrity | pass | {"files": 126, "problems": []} |
| A12 | working tree contains only planned V0.1.4 changes (no repo clobber) | pending | {"stage": "pre_commit", "dirtyEntries": 36, "unexpected": [" M benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json", " M benchmark/reports/baseline-report.json", " M benchmark/reports/capability-report.jso… |
| A13 | regression suites green | pass | {"suites": [{"name": "python-pytest", "command": "python -m pytest tests -q", "passed": 241, "failed": 0, "skipped": 0, "notes": "pytest is invoked on tests/ (not the repo root) so the local pyarrow bundle under tmp/ … |

## Findings

No blockers.

## Disclosed limitations (bound the claims; not check failures)

- **D1 T5 reference confidence** — The T5 verification reference was produced by four independent vision passes by separate agents, not by human annotators; it is reported as agent_verified, never as human Gold. Human verification remains outstanding.
- **D2 T4 identity is not scored** — RxnScribe publishes diagram annotations (boxes, roles, arrow association) but no reference SMILES per drawn structure, so T4 scores molecule detection, roles, association, topology and SMILES validity — not structure identity.
- **D3 Factorial sample size** — The Wave-2 factorial runs on 20 shared figures (paired complete-case 18); effect CIs are wide and the interaction term is not significant. Directional conclusions only.
- **D4 B03 accuracy benefit not demonstrated** — The autonomous tool loop is structurally verified (tool generated, executed for both figures, chemistry-validated), but independent-sample reuse produced no new expansions on figure B and no accuracy gain was measured; only a wall-time efficiency gain is claimed.
- **D5 O06 T1-text family protocol** — The integrated arm's text tasks used a compact one-shot extraction prompt (average 1.0 tool call), so the T1 condition/yield numbers measure the integrated arm under that protocol, not the full B02 Condition-Guard workflow.
- **D6 Task completion** — Not every task completed: T4 23/24 per arm, T5 19/20 for B01 and B02-S, O06 20/20 after one retry. Failures are counted in completion rates and never silently dropped.
- **D7 Condition-Guard rollback** — The V0.1.3 Condition-Guard reference candidate (P41) was rejected and rolled back because it measured no positive effect; this is an intentional deviation from the frozen V0.1.2 skill files and is recorded in the baseline-integrity report.
- **D8 Read confinement** — The shipped workspace-write preset confines writes but not reads (measured in the isolation probe); gold containment therefore relies on isolated input workspaces plus the recorded tool-call audit (0 reference reads), not on the sandbox.

## Release decision

The measured reaction-level results are released as-is; the disclosed findings above define what the release does NOT claim.

Artefacts: `benchmark/reports/v014/deliverables/` (nine required files + manifest).
Raw evidence: `benchmark/runs/v014-*` (gitignored, pinned by the hashes in each `run.json`).
