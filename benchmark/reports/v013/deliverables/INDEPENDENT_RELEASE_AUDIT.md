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
