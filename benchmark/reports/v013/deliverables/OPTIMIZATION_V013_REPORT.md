# ChemEx V0.1.3 — Benchmark-Guided Agent Optimization

Generated **2026-12-03T15:04:01Z** by `benchmark/v013/report_v013.py` from measured fragments. Baseline freeze: `a3dd5805044134f51d3eb9bc9b7ab3456234ed9405fd2903823f9c60292d52c6` over 47 files.

> Negative results are reported as negative. A target with no measurement is OPEN, not met. No Gold answer was read to develop an optimisation.

## 1. Acceptance scorecard

| Metric | V0.1.2 baseline | V0.1.3 target | Achieved | Status |
|---|---|---|---|---|
| 文本条件准确率 | 0.5312 (corrected 0.5625) | 0.7500 | 0.5312 | not_met |
| 文本产率准确率 | 0.8333 | 0.9500 | 0.7500 | not_met |
| 分子连通性精确匹配 | 0.9130 | 0.9300 | 0.9130 | not_met |
| 立体感知精确匹配 | 0.7935 | 0.8800 | 0.8152 | not_met |
| 任务完成率 | — | 0.9800 | 1.0000 | met |
| 投影语义污染回归失败数 | — | 0.0000 | 0 | met |
| 非法 SMILES 率 | 0.0150 | 0.0050 | 0.0150 | not_met |
| 正式评测 Gold 泄漏 | — | 0.0000 | 0 | met |

Met **3**, not met **5**, open **0**.

## 2. Optimisation experiments

| Experiment | Configuration | Status | Measured metrics | Evidence |
|---|---|---|---|---|
| O00 | V0.1.2 frozen | measured | {"conditionAccuracy": 0.53125, "yieldAccuracy": 0.8333333333333334, "connectivityExactMatch": 0.9130434782608695, "stereoAwareExactMatch": 0.7934782608695652, "taskCompletionRate": 1.0} | benchmark/reports/v012/text/TRACK_REPORT.json; benchmark/reports/v012/molecule/TRACK_REPORT.json |
| O01 | Runtime fix | measured | {"taskCompletionRate": 1.0, "aclFailuresAfterFix": 0} | benchmark/reports/v013/runtime/RUNTIME_RELIABILITY_REPORT.json |
| O02 | Semantic projection | measured | {"runsReplayed": 5, "runsRequested": 5, "tasksReplayed": 142, "semanticChangesDetected": 0, "unexplainedChangedFields": 0, "changedFields": 2, "equivalentChangedFields": 2, "projectionSemanticRegressions": 0, "conditionA | benchmark/reports/v013/projection/SEMANTIC_PROJECTION_AUDIT.json |
| O03 | Condition Guard | measured | {"conditionAccuracy": 0.53125, "yieldAccuracy": 0.75, "conditionBaseline": 0.5625, "pairedDelta": -0.03125, "pairedCi95": [-0.1875, 0.08695652173913038], "pairedDocs": 12} | benchmark/reports/v013/condition/O03B_PAIRED.json |
| O04 | Stereo Guard | measured | {"connectivityExactMatch": 0.9130434782608695, "stereoAwareExactMatch": 0.8152173913043478, "invalidSmilesRate": 0.015, "baselineConnectivityExactMatch": 0.9130434782608695, "baselineStereoAwareExactMatch": 0.79347826086 | benchmark/reports/v013/stereo/STEREO_ABLATION.json |
| O05 | Skill vs tool ablation (B02-S / B02-T) | measured | {"B00": {"conditionAccuracy": 0.0196078431372549, "scored": 20, "attempted": 20}, "B01": {"conditionAccuracy": 0.4444444444444444, "scored": 6, "attempted": 12}, "B02": {"conditionAccuracy": 0.5625, "scored": 12, "attemp | benchmark/reports/v013/condition/O05_ABLATION.json; benchmark/reports/v013/runtime/B02S_B02T_ISOLATION.json |
| O06 | Integrated frozen release (composed evaluation) | measured_composite | {"conditionAccuracy": 0.53125, "yieldAccuracy": 0.75, "connectivityExactMatch": 0.9130434782608695, "stereoAwareExactMatch": 0.8152173913043478, "taskCompletionRate": 1.0, "projectionSemanticRegressions": 0, "goldLeakage | benchmark/reports/v013/deliverables/PAIRED_EVALUATION.json + OPTIMIZATION_V013_REPORT.md |

## 3. Track and diagnostic fragments

| Fragment | Status | Samples | Key metrics | Evidence |
|---|---|---|---|---|
| T1 condition (O03) | measured | —/— | {"o03Metrics": {"conditionAccuracy": 0.53125, "yieldAccuracy": 0.75, "conditionBaseline": 0.5625, "pairedDelta": -0.03125, "pairedCi95": [-0.1875, 0.08695652173913038], "pairedDocs | see fragment |
| T3 stereo (O04) | measured | —/— | {"o04Metrics": {"connectivityExactMatch": 0.9130434782608695, "stereoAwareExactMatch": 0.8152173913043478, "invalidSmilesRate": 0.015, "baselineConnectivityExactMatch": 0.913043478 | see fragment |
| T4 reaction diagrams | open | 0/20 | {} | see fragment |
| T5 R-group scope | blocked | 0/76 | {} | see fragment |
| O05 skill-vs-tool | measured | 2/2 arms | {"B00": 0.0196078431372549, "B01": 0.4444444444444444, "B02": 0.5625, "B02-S": 0.4117647058823529, "B02-T": 0.35294117647058826} | benchmark/reports/v013/condition/O05_ABLATION.json |

## 4. Patch ledger

50 patch(es) recorded in `PATCH_LEDGER.jsonl`; each row names the file, before/after hash, root cause, regression test and whether a paired evaluation passed.

## 5. Independent audit

Source: `benchmark/reports/v013/independent/INDEPENDENT_RELEASE_AUDIT.md` (sha256 `a847655c0fabe038e976bac74cecdce529b6a6cbfa07c5a4760e1298dffa87ef`).

# ChemEx V0.1.3 — Independent Release Audit

**Verdict: PASS WITH FINDINGS — the release claims re-derive, but findings above must be accepted or fixed.**

Auditor: `benchmark/v013/audit_v013.py` v0.1.0 (did not build the plugin or the optimisation tracks). Generated **2026-12-03T15:03:05Z** in 10.97 s. Final audit: **yes**.

Baseline freeze aggregate `705fb934a5a102ae4763a62539d5d10e5f39aaf3dccdc3338c8f2d7c7326ffe9` over 47 files; 5 file(s) changed after the freeze for V0.1.3. v0.1.3 runs audited: **6**; frozen baseline runs replayed: **7**.

## 1. Checks

| Check | Status | Severity | Result |
|---|---|---|---|
| C1-freeze | pass | info | freeze aggregate re-derived over 47 files; 5 file(s) changed after the freeze for V0.1.3 |
| C2-projection | pass | info | 155 raw package(s) replayed over 7 run(s): 2 semantically equivalent change(s), 0 semantic change, 0 unexplained |
| C2-scoring | pass | info | 1 metric delta(s) measured; none regressed |
| C3-isolation | pass | info | dev=20 holdout=100 papers; 0 id overlap, 0 byte-identical source overlap, 0 holdout ids in model-facing files |
| C4-gold | pass | info | 13 run(s): every task read only its declared source input; 0 gold references in model-facing files, raw outputs or effective specs |
| C5-denominators | pass | info | 7 denominator claim(s) re-derived from gold/samples/run artefacts; 0 mismatch |
| C6-ledger | pass | info | 50 entries: every recorded after-hash matches the real file and covers all 5 changed frozen file(s) |
| C7-feedback | pass | info | 6 benchmark-sourced candidate patch(es), 6 backlog item(s): source=benchmark, 0 human-review events, 0 human_confirmed statuses, 0 holdout tickets |
| C8-tests | pass | info | 3 suite(s) passed with the audit's own invocation |

## 2. Findings

| Id | Severity | Check | Finding |
|---|---|---|---|
| F-01 | major | C2-projection | projection/scoring files changed after the freeze: benchmark/contract_repair.py, benchmark/scorers/fields.py; replay equivalence is checked but a paired evaluation is still required |

## 3. Projection semantics (O02)

| Statistic | Value |
|---|---|
| projection version | contract-projection/0.2.0 |
| runs replayed | 7 |
| raw packages replayed | 155 |
| changed fields | 2 |
| semantically equivalent changes | 2 |
| semantic changes | 0 |
| unexplained changes | 0 |
| original run dirs untouched | yes |
| changed projection/scoring files | benchmark/contract_repair.py, benchmark/scorers/fields.py |

Changed package fields in the replay:

| Run | Task | Field | Recorded | Replayed | Classification | Rule |
|---|---|---|---|---|---|---|
| v012-B00-holdout100 | task_chemu-0312 | /outcomes/0/yield/measure/operator | not_reported | ~ | equivalent | enum_alias |
| v012-B00-holdout100 | task_chemu-0314 | /experiments/0/conditions/time/operator | not_reported | ~ | equivalent | enum_alias |

## 4. Dev/holdout isolation

| Property | Value |
|---|---|
| dev papers | 20 |
| holdout papers | 100 |
| paper-id overlap | 0 |
| byte-identical source overlap | 0 |
| mixed-tier runs | 0 |
| holdout ids in model-facing files | 0 |
| v0.1.3 dev runs | v013-B02S-dev6, v013-B02S-dev6r2, v013-B02T-dev6, v013-B02T-dev6r2, v013-O03-B02-dev12, v013-O03b-B02-dev12 |
| v0.1.3 holdout runs | none |

## 5. Gold-answer isolation

| Statistic | Value |
|---|---|
| runs checked | 13 |
| task-input violations | 0 |
| copied gold files | 0 |
| gold references in model-facing files | 0 |
| gold references in effective specs | 0 |
| goldLeakageCount (scorecard input) | 0 |

## 6. Track denominators (re-derived)

| Run | Papers | Condition total (recomputed) | Condition total (claimed) | Yield total (recomputed) | Yield total (claimed) | Condition matches | Yield matches |
|---|---|---|---|---|---|---|---|
| v012-B00-dev20 | 20 | 51 | 51 | 20 | 20 | yes | yes |
| v012-B00C-dev20 | 20 | 51 | 51 | 20 | 20 | yes | yes |
| v012-B01-dfa-dev20 | 6 | 18 | 18 | 6 | 6 | yes | yes |
| v012-B02-dfa-dev20 | 12 | 32 | 32 | 12 | 12 | yes | yes |

| T3 molecule | Value |
|---|---|
| samples | 200 |
| scoreable (recomputed) | 184 |
| scoreable (claimed) | 184 |
| connectivity matched (recomputed) | 168 |
| connectivity matched (claimed) | — |
| stereo matched (recomputed) | 146 |
| stereo matched (claimed) | — |

Condition-error report field universe re-derived: **32** (claim: 32, matches: **yes**).

| v0.1.3 report | Track | Requested | Completed | Scored | Order OK |
|---|---|---|---|---|---|
| association/T4_REPORT.json | T4 | 20 | 0 | 0 | yes |
| association/T5_REPORT.json | T5 | 76 | 0 | 0 | yes |

## 7. Patch ledger

| Statistic | Value |
|---|---|
| entries | 50 |
| verified entries | 50 |
| meta sha256 matches | yes |
| entry failures | 0 |
| unrecorded frozen changes | 0 |
| behaviour-affecting entries | 2 |
| paired evaluation not measured | 0 |

## 8. Benchmark feedback purity

| Statistic | Value |
|---|---|
| tickets read (dev only) | 310 |
| benchmark-sourced candidate patches | 6 |
| backlog items | 6 |
| backlog statuses | {"proposed": 5, "rejected": 1} |
| purity failures | 0 |

## 9. Test suites

| Suite | Return code | Seconds |
|---|---|---|
| node-contracts-review | 0 | 3.7600 |
| node-feedback-gate | 0 | 0.1600 |
| pytest-regression | 0 | 4.3200 |

## 10. Open requirements

- none

## 11. Reproduction

```powershell
python benchmark/v013/audit_v013.py --final --run-tests
python benchmark/v013/feedback/build_benchmark_feedback.py
python benchmark/v013/feedback/build_benchmark_feedback.py --backlog-only
python benchmark/v013/feedback/build_patch_ledger.py
```

The auditor reads frozen artefacts and writes only `benchmark/reports/v013/independent/`; run replay happens on temporary copies under `tmp/v013-feedback/audit-replay/` and original run directories are hash-verified untouched.


## 6. Reproduction

```powershell
python benchmark/v013/freeze_baseline.py
python benchmark/v013/report_v013.py
python -m pytest tests/chemistry tests/regression -q
```

Optimisation runs, raw model output and external data stay local-only; the ledger and fragment files bind every aggregate to a path and hash.
