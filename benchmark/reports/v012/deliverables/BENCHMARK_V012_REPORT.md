# ChemEx V0.1.2 — Full Capability Benchmark

Generated **2026-12-03T12:50:32Z** by `benchmark/report_v012.py` from track fragments and run artefacts. Numbers are not hand-entered.

> Synthetic fixtures are excluded. RxnMiner Silver is machine-extracted consistency/stress data, never human Gold. A missing measurement is OPEN/BLOCKED, not zero and not success.

## 1. Track coverage

| Track | Target | Completed | Scored | Status | Evidence | Owner |
|---|---|---|---|---|---|---|
| T1 | 100 | 84 | 84 | partial | benchmark/reports/v012/text/TRACK_REPORT.json | a1-text |
| T2 | 100 | 0 | 0 | blocked | benchmark/reports/v012/text-t2/TRACK_REPORT.json | a1-text |
| T3 | 200 | 200 | 184 | completed | benchmark/reports/v012/molecule/TRACK_REPORT.json | a2-molecule |
| T4 | 100 | 0 | 0 | open | benchmark/reports/v012/diagram/TRACK_REPORT.json | a3-diagram |
| T5 | 100 | 76 | 0 | blocked | benchmark/reports/v012/autonomous/TRACK_REPORT.json | a4-autonomous |
| T6 | 15 | 0 | 0 | blocked | benchmark/reports/v012/rph/TRACK_REPORT.json | a5-rph-audit |
| T7 | 603 | 0 | 0 | blocked | benchmark/reports/v012/access/TRACK_REPORT.json | lead |

## 2. Headline measurements (computed from track reports)

- **T1 B00 / dev**: condition accuracy 0.0196 (1/51), yield 0.0500, raw contract 0/20 on 20 scored docs.
- **T1 B00-C / dev**: condition accuracy 0.0196 (1/51), yield 0.0500, raw contract 0/20 on 20 scored docs.
- **T1 B01 / dev**: condition accuracy 0.4444 (8/18), yield 0.8333, raw contract 6/12 on 6 scored docs.
- **T1 B02 / dev**: condition accuracy 0.5312 (17/32), yield 0.8333, raw contract 12/12 on 12 scored docs.
- **T1 B00 / holdout**: condition accuracy 0.0606 (12/198), yield 0.1023, raw contract 0/100 on 84 scored docs.
  - paired B00→B00-C (dev): Δcondition 0.0000 95% CI [0.0000, 0.0000] over 18 docs.
  - paired B00→B01 (dev): Δcondition 0.4248 95% CI [0.1667, 0.6111] over 6 docs.
  - paired B00→B02 (dev): Δcondition 0.5116 95% CI [0.3030, 0.6875] over 11 docs.
  - paired B00-C→B01 (dev): Δcondition 0.4248 95% CI [0.1667, 0.6111] over 6 docs.
  - paired B00-C→B02 (dev): Δcondition 0.5116 95% CI [0.3030, 0.6875] over 11 docs.
  - paired B01→B02 (dev): Δcondition 0.0868 95% CI [-0.1667, 0.3333] over 6 docs.
- **T2** (blocked): 0 completed, 0 scored of target 100 (50 Organic Syntheses papers + 50 SI reactions with verifiable references).
- **T3** (completed): connectivityExactMatch=0.9130, goldUnparseableReferences=16, invalidSmilesRate=0.0150, stereoAwareExactMatch=0.7935, transportFailures=1 on 184 scored of 200 completed (molecular images).
- **T4** (open): 0 completed, 0 scored of target 100 (reaction diagrams).
- **T5** (blocked): 76 completed, 0 scored of target 100 (complex scope / R-group figures).
- **T6** (blocked): 0 completed, 0 scored of target 15 (papers with recovered PDF/SI).
- **T7** (blocked): 0 completed, 0 scored of target 603 (ChemRxn-Bench figures).

## 3. Real model/configured baseline runs

| Track | Arm | Run | Attempted | Completed | Scored | Status | Metrics | Artefacts |
|---|---|---|---|---|---|---|---|---|
| T1 | B00 | v012-B00-dev20 | 20 | 20 | 20 | ok | conditionAccuracy=0.0196; yieldAccuracy=0.0500; validJsonRate=1.0000 | benchmark/runs/v012-B00-dev20 |
| T1 | B00 | v012-B00-holdout100 | 100 | 78 | 84 | partial | conditionAccuracy=0.0606; yieldAccuracy=0.1023; validJsonRate=1.0000 | benchmark/runs/v012-B00-holdout100 |
| T1 | B00-C | v012-B00C-dev20 | 20 | 17 | 20 | partial | conditionAccuracy=0.0196; yieldAccuracy=0.0500; validJsonRate=1.0000 | benchmark/runs/v012-B00C-dev20 |
| T1 | B01 | v012-B01-dfa-dev20 | 12 | 6 | 6 | partial | conditionAccuracy=0.4444; yieldAccuracy=0.8333; validJsonRate=1.0000 | benchmark/runs/v012-B01-dfa-dev20 |
| T1 | B02 | v012-B02-dfa-dev20 | 12 | 12 | 12 | ok | conditionAccuracy=0.5312; yieldAccuracy=0.8333; validJsonRate=1.0000 | benchmark/runs/v012-B02-dfa-dev20 |
| T3 | vision-direct:gemini-4-argon | v012-molecule-vision-200 | 200 | 199 | 184 | completed | stereoAwareExactMatch=0.7935 | benchmark/runs/v012-molecule-vision-200 |

## 4. Paired ablations

| Track | Pair | Run A | Run B | Same model metadata | Metric deltas (B−A) |
|---|---|---|---|---|---|
| T1 | B00→B00-C | v012-B00-dev20 | v012-B00C-dev20 | yes | {"averageTokens": -1174.6000000000004, "conditionAccuracy": 0.0, "evidenceAccuracy": 0.0, "timePerFigureSeconds": -9.385652, "validJsonRate": 0.0, "yieldAccuracy": 0.0} |
| T1 | B00→B01 | v012-B00-dev20 | v012-B01-dfa-dev20 | yes | {"averageTokens": 11399.566666666668, "conditionAccuracy": 0.42483660130718953, "evidenceAccuracy": 0.0, "timePerFigureSeconds": 150.64846999999997, "validJsonRate": 0.0, "yieldAccuracy": 0.7833333333333333} |
| T1 | B00-C→B01 | v012-B00C-dev20 | v012-B01-dfa-dev20 | yes | {"averageTokens": 12574.166666666668, "conditionAccuracy": 0.42483660130718953, "evidenceAccuracy": 0.0, "timePerFigureSeconds": 160.034122, "validJsonRate": 0.0, "yieldAccuracy": 0.7833333333333333} |
| T1 | B01→B02 | v012-B01-dfa-dev20 | v012-B02-dfa-dev20 | yes | {"averageTokens": 13087.583333333332, "conditionAccuracy": 0.08680555555555558, "evidenceAccuracy": 0.0, "timePerFigureSeconds": -79.33637599999997, "validJsonRate": 0.0, "yieldAccuracy": 0.0} |

Arms without measured V0.1.2 runs: **B02-S, B02-T, B03, B04, B05**. A config-only or prompt-only cell is not a completed ablation.

## 5. Capability matrix

| Track | Capability | Status | Metrics | Evidence |
|---|---|---|---|---|
| T1 | text_conditions_B00_dev | measured | {"conditionAccuracy": 0.0196078431372549, "conditionMatched": 1, "conditionTotal": 51, "yieldAccuracy": 0.05, "yieldMatched": 1, "yieldTotal": 20, "qualifierPreservedRate": 0.05, "evidenceQuoteGrounding": 1.0, "rawContractValid": 0, "repairedContractValid": 20, "scoredTasks": 20, "scoredWithInvalidRepairedPackage": 0, "documentBootstrap95CI": [0.0, 0.06], "averageTokens": 10204.6, "documentSeconds": 67.27443485} | benchmark/runs/v012-B00-dev20/scores.json, benchmark/runs/v012-B00-dev20/run.json |
| T1 | text_conditions_B00-C_dev | measured | {"conditionAccuracy": 0.0196078431372549, "conditionMatched": 1, "conditionTotal": 51, "yieldAccuracy": 0.05, "yieldMatched": 1, "yieldTotal": 20, "qualifierPreservedRate": 0.05, "evidenceQuoteGrounding": 1.0, "rawContractValid": 0, "repairedContractValid": 17, "scoredTasks": 20, "scoredWithInvalidRepairedPackage": 3, "documentBootstrap95CI": [0.0, 0.06], "averageTokens": 9030.0, "documentSeconds": 57.8887829} | benchmark/runs/v012-B00C-dev20/scores.json, benchmark/runs/v012-B00C-dev20/run.json |
| T1 | text_conditions_B01_dev | measured | {"conditionAccuracy": 0.4444444444444444, "conditionMatched": 8, "conditionTotal": 18, "yieldAccuracy": 0.8333333333333334, "yieldMatched": 5, "yieldTotal": 6, "qualifierPreservedRate": 0.8333333333333334, "evidenceQuoteGrounding": 1.0, "rawContractValid": 6, "repairedContractValid": 6, "scoredTasks": 6, "scoredWithInvalidRepairedPackage": 0, "documentBootstrap95CI": [0.2222222222222222, 0.6111111111111112], "averageTokens": 21604.166666666668, "documentSeconds": 108.96145274999999} | benchmark/runs/v012-B01-dfa-dev20/scores.json, benchmark/runs/v012-B01-dfa-dev20/run.json |
| T1 | text_conditions_B02_dev | measured | {"conditionAccuracy": 0.53125, "conditionMatched": 17, "conditionTotal": 32, "yieldAccuracy": 0.8333333333333334, "yieldMatched": 10, "yieldTotal": 12, "qualifierPreservedRate": 0.8333333333333334, "evidenceQuoteGrounding": 1.0, "rawContractValid": 12, "repairedContractValid": 12, "scoredTasks": 12, "scoredWithInvalidRepairedPackage": 0, "documentBootstrap95CI": [0.36363636363636365, 0.7], "averageTokens": 34691.75, "documentSeconds": 138.586529} | benchmark/runs/v012-B02-dfa-dev20/scores.json, benchmark/runs/v012-B02-dfa-dev20/run.json |
| T1 | text_conditions_B00_holdout | measured | {"conditionAccuracy": 0.06060606060606061, "conditionMatched": 12, "conditionTotal": 198, "yieldAccuracy": 0.10227272727272728, "yieldMatched": 9, "yieldTotal": 88, "qualifierPreservedRate": 0.10227272727272728, "evidenceQuoteGrounding": 1.0, "rawContractValid": 0, "repairedContractValid": 78, "scoredTasks": 84, "scoredWithInvalidRepairedPackage": 6, "documentBootstrap95CI": [0.02, 0.1076923076923077], "averageTokens": 10008.376470588235, "documentSeconds": 83.23523564999999} | benchmark/runs/v012-B00-holdout100/scores.json, benchmark/runs/v012-B00-holdout100/run.json |
| T2 | organic_synthesis_procedure_extraction | blocked | {} | benchmark/reports/v012/access/reactionseek-zenodo.json |
| T3 | molecular_connectivity | measured | {"connectivityExactMatch": 0.9130434782608695, "matched": 168, "matchable": 184, "invalidSmilesRate": 0.015000000000000013} | benchmark/runs/v012-molecule-vision-200/scores.json |
| T3 | stereo | measured | {"stereoAwareExactMatch": 0.7934782608695652, "matched": 146, "matchable": 184, "connectivityCorrectButStereoWrong": 22} | benchmark/runs/v012-molecule-vision-200/scores.json |
| T4 | reaction_topology | open | {} | benchmark/reports/v012/access/vision-datasets.json |
| T5 | rgroup_reconstruction | open | {} | benchmark/fixtures/rxnminer-silver-v012/manifest.json |
| T5 | autonomous_tool_generation | blocked | {} | benchmark/runs/v012-autonomous-b03-smoke/raw/task_chemu-0000.json |
| T5 | validated_tool_reuse | blocked | {} | benchmark/tool-registry/v012 |
| T6 | bibliographic_recovery | measured | {"papers": 15, "doiResolved": 15, "crossrefResolved": 15, "openAccessStatusCounts": {"closed": 12, "green": 2, "hybrid": 1}, "candidateExperiments": 47} | benchmark/fixtures/rph-v012/recovered/papers.json |
| T6 | rph_ready | blocked | {} | benchmark/reports/v012/rph/pdf-recovery.json, benchmark/reports/v012/rph/europepmc.json |
| T7 | chemrxn_bench_official_score | blocked | {} | benchmark/reports/v012/access/chemrxn-bench.json |

## 6. Datasets and reference confidence

| Dataset | Track | Access | Reference | Samples | Evidence |
|---|---|---|---|---|---|
| chemrxn-bench-rxnminer | T7 | blocked | human_annotated | 0 | benchmark/reports/v012/access/TRACK_REPORT.json |
| ocsr-benchmarks-keylab | T3 | available | human_annotated | 200 | benchmark/reports/v012/molecule/TRACK_REPORT.json |
| reactionseek-chemu-chemU | T1 | available | human_annotated | — | benchmark/reports/v012/text/TRACK_REPORT.json |
| reactionseek-organic-syntheses-subset | T1 | blocked | unavailable | 0 | benchmark/reports/v012/text/TRACK_REPORT.json |
| reactionseek-organic-syntheses-subset | T2 | blocked | unavailable | 0 | benchmark/reports/v012/text-t2/TRACK_REPORT.json |
| rph-3plus2-local | T6 | available | candidate_gold | 15 | benchmark/reports/v012/rph/TRACK_REPORT.json |
| rxnminer-silver-complex-scope-v012 | T5 | available | machine_extracted | 76 | benchmark/reports/v012/autonomous/TRACK_REPORT.json |
| rxnscribe-github | T4 | available | human_annotated | — | benchmark/reports/v012/diagram/TRACK_REPORT.json |
| u-rxndiagram-15k | T4 | available | human_annotated | — | benchmark/reports/v012/diagram/TRACK_REPORT.json |

## 7. Error patterns and root causes

| Statistic | Value |
|---|---|
| rawErrorTickets | 1031 |
| uniqueErrorPatterns | 17 |
| suspectedRootCauseGroups | 17 |
| fixedRootCauses | 0 |
| affectedSamples | 128 |

Root-cause groups are deterministic suspected-cause clusters, not claims of independently proven fixes; recovered/generalization/regression stay null without paired evidence.

## 8. Resources

| Runs | Ledger tasks | Model calls/attempts | Cumulative task seconds | Total reported tokens | Tasks with token usage |
|---|---|---|---|---|---|
| 13 | 232 | 232 | 24243.4693 | 2261158 | 159 |

RUN_LEDGER.jsonl contains **232** task rows. Currency cost is not inferred without provider prices; custom local-model resource facts remain in track reports.

## 9. Independent audit and acceptance

Independent audit status: **reported**; source: `benchmark/reports/v012/independent-audit/INDEPENDENT_AUDIT.md`. See `INDEPENDENT_AUDIT.md`.

V0.1.2 is complete only for Track rows that meet the frozen target with auditable scores. Partial/low/negative results remain valid measurements; smoke tests, unit tests, configs and design documents never substitute for real capability runs.

## 10. Reproduction

```powershell
python benchmark/report_v012.py
python -m pytest tests/regression -q
```

The run directories and raw external datasets are local-only under `.gitignore`; paths and SHA-256 values in the ledger/inventory bind every aggregate to its evidence.
