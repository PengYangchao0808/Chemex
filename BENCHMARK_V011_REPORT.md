# ChemEx V0.1.1 — External Benchmark & Agent Validation

Generated **2026-12-03T07:49:20Z** by `benchmark/report_v011.py` from the run artefacts on disk. Every number below is derived from a named run directory; nothing is typed by hand.

## 1. What this report is, and what it is not

| Claim class | Present here | How to read it |
|---|---|---|
| **Real model results** | the live runs in §4 | one real model call chain per task on real patent text with human annotations |
| **Synthetic pipeline tests** | excluded from every capability claim | fixture runs only prove the scorers execute; they are marked `notAModelResult` in their own artefacts |
| **External reference numbers** | §6 only, under `referenceOnly` | published RxnMiner/ChemRxn-Bench leaderboard values; never aggregated with ours |
| **Blocked items** | §7 | each carries a verbatim reason and, where relevant, the enable path |

## 2. Acceptance criteria for V0.1.1

| Criterion | Status | Evidence |
|---|---|---|
| Credible real evaluation result obtained | met | live arms on real annotated text; structure-F1 line blocked without structures |
| Repeatable error -> Skill/Tool revision loop | met | REV-001..REV-004 in REGRESSION_REPORT.json, each traceable to tickets in ERROR_ANALYSIS.jsonl and to a test |
| Runtime preflight constrains capability claims | met | benchmark/preflight.py + run.py gate |
| Dataset integration with provenance, hashes, licences, access status | met | DATASET_REGISTRY.json: reactionseek-chemu-chemU=available, chemrxn-bench-rxnminer=blocked, rxnminer-silver-dataset=streaming, rph-3plus2-local=available; blocked/gated entries carry verbatim evidence and enable steps |
| Official scorer and local strict scorer reported independently | met | benchmark/scorers/official_protocol.py + benchmark/score_official.py; scores.json and scores-official.json are separate |
| No synthetic fixture presented as agent capability | met | fixture runs excluded by notAModelResult in errors.py and in every capability aggregate |

## 3. Wave 0 — what was actually unblocked

| Blocker (V0.1.0 state) | V0.1.1 fact | Evidence |
|---|---|---|
| headless profile had no model credential (MISSING_CREDENTIAL on every call) | profile patch re-enables the managed credential store and mounts the same opencode-go route the desktop profile uses | benchmark/reports/runtime-preflight.json -> profileComposition.rows.credentials.disabled=false, modelRouteReady=true; one real 'PONG' call |
| headless profile did not load the ChemData bundle, so no chemdata_* tool existed | dsh-plugin-chemdata linked into the headless profile and pinned to an RDKit-capable Python | runtime-preflight.chemdataBundleMounted=true; 10/10 tools answered their own JSON envelope |
| B02 declared the fixed tool set but omitted chemdata_rgroup | B02 capabilities.toolsAllowed now lists all ten tools; preflight unconfirmedTools is empty | benchmark/configs/B02.json + runtime-preflight capabilityGates[B02].unconfirmedTools=[] |
| no runtime constraint tied a config's capability claims to the environment | benchmark/preflight.py measures every declared capability and benchmark/run.py refuses a live run whose gate is unsatisfied | run.py 'preflight gate: satisfied=True'; blocked arms B04/B05 stay non-runnable by construction |
| the DSH runner's default CLI path was a placeholder (<dsh-install>) | resolve_dsh_cli now probes the real install layouts and $DSH_CLI | benchmark/runners.py DSH_CLI_DEFAULTS; B02 run reached the CLI on the first attempt after the fix |
| no real extraction task with real raw input had ever run | ChEMU dev tier built from the locked ReactionSeek tag; B00/B01/B02 ran real tasks | benchmark/runs/B00-chemu-dev-r3, B02-chemu-dev; scores.json per run |

## 4. Real benchmark results

Dataset line: **ChEMU patent-example corpus** shipped in the locked ReactionSeek tag `v1.0.1-nc` (real paragraph text + human entity annotations). Dev tier: 8 documents. Predictions are scored after the documented deterministic contract projection, with the raw contract-valid rate reported alongside so the two facts are never conflated.

| Arm | Tasks | Raw contract valid | After projection | Condition acc. | Yield acc. | Qualifier preserved | Evidence quote grounded | Avg tokens | s/task |
|---|---:|---|---|---|---|---|---|---:|---:|
| B00 | 8 | 0/8 | 8/8 | 0.1739 | 0.3750 | 0.3750 | 1.0000 | 5312.1250 | 36.2617 |
| B01 | 8 | 8/8 | 8/8 | 0.6522 | 1.0000 | 1.0000 | 1.0000 | 30260.2500 | 163.6061 |
| B02 | 8 | 8/8 | 8/8 | 0.6087 | 1.0000 | 1.0000 | 1.0000 | 33852.1250 | 103.2787 |

Every blocked metric below is blocked for a stated structural reason, not hidden:

- **B00**: `connectivityF1` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `failedReactionRecall` — no gold experiment in this corpus has a failed/not-reported yield (total 0), so the recall denominator is zero; `reactionRecall` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `strictReactionF1` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `vrph` — no human review events supplied: VRPH needs the Workbench review loop
- **B01**: `connectivityF1` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `failedReactionRecall` — no gold experiment in this corpus has a failed/not-reported yield (total 0), so the recall denominator is zero; `reactionRecall` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `strictReactionF1` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `vrph` — no human review events supplied: VRPH needs the Workbench review loop
- **B02**: `connectivityF1` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `failedReactionRecall` — no gold experiment in this corpus has a failed/not-reported yield (total 0), so the recall denominator is zero; `reactionRecall` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `strictReactionF1` — 8 of 8 task(s) skipped: no reference reaction set (status skipped_no_reference; micro true positives 0) — the corpus annotates compound names, not structures; `vrph` — no human review events supplied: VRPH needs the Workbench review loop

Reading the numbers honestly:

- The **strict reaction F1 / molecule F1 line is blocked on this corpus**: ChEMU annotations carry compound names, not structures, so reference reaction SMILES cannot be derived without inventing them. Structure metrics are measured only on the local nitrone corpus (candidate gold) and on the independent protocol scorer for runs that have structures; the gated ChemRxn-Bench line stays blocked.
- The **condition/yield numbers are real but small-n** (8 documents, 23 gold condition fields, 8 gold yield observations). They are a first measurement, not a leaderboard entry.
- `evidenceAccuracy` (anchor resolvability) saturates at 1.0 on text tasks; the stricter `evidenceQuoteRate` above is the metric to read, and it is computed by checking the quote as a verbatim whitespace-normalised substring of the declared source file.

**Key finding (computed from the deltas, not asserted by hand):** giving a model tools improved condition accuracy by +0.4783 (B00 0.1739 -> B01 0.6522) and fixed raw contract validity (0/8 -> 8/8); mounting the ChemData skill + fixed tools on top of general tools added nothing measurable (B01 0.6522 -> B02 0.6087, delta -0.0435). On this corpus the product's fixed tools did not beat a general agent with file access and Python, which is exactly the kind of negative result the benchmark exists to surface; the dev tier is too small for a significance claim.

## 5. Ablation

| Cell | Status | Meaning |
|---|---|---|
| B00: direct model call, no tools, no skill (baseline) | measured | run `B00-chemu-dev-r3`: condition 0.1739, yield 0.3750, raw contract 0/8 |
| B01: DSH agent with general tools, no ChemData skill | measured | run `B01-chemu-dev`: condition 0.6522, yield 1.0000, raw contract 8/8 |
| B02: DSH agent with the ChemData skill + fixed Host tools | measured | run `B02-chemu-dev`: condition 0.6087, yield 1.0000, raw contract 8/8 |
| B02-S: skill without tools (ablation) — not expressible in this runtime | blocked | The ChemData Host tools are registered as one plugin bundle (`ctx.tools.register` over createToolDefinitions in src/index.js); this DSH build has no per-tool enable/allowlist config (verified: plugin Config exposes only pythonPath/chemdataRoot/workspaceRoot/projectId/ocsr*Env/maxConcurrency/timeoutMs/feedbackThreshold, and the installed @deepseek-ai/dsh-tool-* set has no tool-filter plugin). Disabling one row in the profile disables the skill and every tool together. Running this cell would require adding a tool-gating feature, which V0.1.1 explicitly excludes. The achieved ablation is the partial 2x2: B00 (no tools, no skill), B01 (general tools, no skill), B02 (skill + ChemData tools). |
| B03: skill + tools + generated helpers — declared runnable, not run in V0.1.1 | blocked | no live run for this arm in the V0.1.1 run set |
| B04: validated tool reuse — blocked: no validated tool registry | blocked | The validated tool registry is empty: benchmark/tool-registry/validated.json can only be populated by a B03 run whose generated tools then pass the regression suite, and no such run exists (B03 is runnable but not executed in V0.1.1). |
| B05: human-feedback-evolved skill — blocked: no human-reviewed corpus | blocked | No human-reviewed ReviewEvent corpus exists yet: the ChemData Workbench review loop has not been exercised on a real run (no imported package has human_confirmed records), so the feedback compiler has no input. V0.1.1 records the VRPH metric definition and the blocked status instead of fabricating an evolved skill. |

The achievable V0.1.1 comparison is B00 (direct) vs B01 (general agent tools) vs B02 (ChemData skill + fixed tools). The skill-without-tools cell (B02-S) is not expressible in this runtime: the ChemData tools are registered as one bundle and no per-tool allowlist exists, so a real ablation would require a new tool-gating feature, which V0.1.1 excludes. Any delta between arms is a small-n dev-tier observation, not a significance claim.

## 6. External reference numbers (never ours)

| Method | Benchmark | Reaction F1 | Molecule F1 | Source |
|---|---|---:|---:|---|
| RxnMiner · DeepSeek V4.1 Flash 1017 | chemrxn-bench-rxnminer (public snapshot, 603 figures) | 73.4747 | 91.31 | https://huggingface.co/datasets/UniParser/RxnMiner-Benchmark |

These are the published ChemRxn-Bench public-snapshot values for the same model family. Our harness was **not** run on ChemRxn-Bench (gated), so they are context only, excluded from every aggregate.

## 7. Datasets

| Dataset | Access | Tiers | Reference confidence | Role in V0.1.1 |
|---|---|---|---|---|
| reactionseek-chemu-chemU | available | dev, release | human_annotated | Reference answers are the human .ann annotations |
| chemrxn-bench-rxnminer | blocked | (no tier) | human_annotated | Public reference numbers only; they are NOT counted in any ChemEx aggregate because the underlying figures and reference reactions were never inspecte |
| rxnminer-silver-dataset | streaming | (no tier) | machine_extracted | Machine-extracted silver corpus (129,778 reactions / 15,950 templates from 15,000 figures, no human review) |
| rph-3plus2-local | available | dev, release, smoke | candidate_gold | 15 papers / 47 experiments imported from the user workbook; status candidate_gold and sourceVerified=false because independent PDF/SI verification (pa |

## 8. Error -> Skill/Tool loop

`ERROR_ANALYSIS.jsonl` holds **161** tickets from the real runs (161 still open). Attribution: infrastructure 2, model 78, reference 38, skill 43.

| Revision | Kind | Target | Trigger | Status | Evidence |
|---|---|---|---|---|---|
| REV-001 | prompt | `benchmark/runners.py#CONTRACT_SKELETON` | 6/8 tasks failed the frozen contract on shape in run B00-chemu-dev | superseded | B00-chemu-dev-r2: raw contract-valid 0/8 (same classes persisted); prompt text alone did not fix it |
| REV-002 | harness | `benchmark/contract_repair.py` | REV-001 showed the failure is a one-shot model's JSON typing, not missing information | adopted | B00-chemu-dev-r3: raw contract-valid 0/8 -> repaired 8/8 with 25 recorded actions; no chemistry value touched |
| REV-003 | skill | `skills/chemdata/references/package-skeleton.md + skills/chemdata/lessons/contract-shape.md` | the same five shape traps, documented with the exact JSON pointers that failed | adopted | tests/regression/test_skill_contract_guidance.py asserts the reference states the traps the projection repairs |
| REV-004 | skill | `skills/chemdata/lessons/entry-labels.md` | after REV-002, label alignment was the largest remaining field-level error class (5/8 documents) | adopted | tests/regression/test_skill_contract_guidance.py asserts the label rule; the re-run on the release tier is the open validation |

What closed and what did not:

- **Closed loop 1 (contract shape)**: observed 0/8 raw-valid -> prompt revision (insufficient) -> deterministic projection + skill reference -> 8/8 scoreable with the raw-valid rate still reported. A regression test pins the projection and the skill text together.
- **Open loop (label alignment)**: 5/8 documents lost a correct extraction to a label mismatch; the lesson is written and the release-tier re-run is the validation. This is deliberately left open rather than claimed fixed.

## 9. Regression

`python -m pytest tests/regression -q` -> **128 passed, 0 skipped, 0 failed, 0 errors** (128 collected, 2.977 s).

## 10. Reproducible commands

```powershell
# 1. compose the benchmark profile (idempotent; needs a machine with the DSH desktop app)
powershell -NoProfile -ExecutionPolicy Bypass -File scripts/benchmark/apply-headless-profile.ps1 -Force
dsh plugin --profile headless add 'link:<repo>'   # one-time: link the ChemData bundle
# 2. prove the capabilities before claiming them
python benchmark/preflight.py
# 3. build the real corpus from the locked public tag (local-only artefacts, gitignored)
python benchmark/datasets/chemu.py --source <extracted ReactionSeek v1.0.1-nc test_data> --out benchmark/fixtures/chemu
python benchmark/datasets/registry.py
# 4. run the real arms
python benchmark/run.py --config benchmark/configs/B00.json --run-id B00-chemu-dev-r4
python benchmark/run.py --config benchmark/configs/B01.json --run-id B01-chemu-dev
python benchmark/run.py --config benchmark/configs/B02.json --run-id B02-chemu-dev
# 5. score both lines independently
python benchmark/score.py --run B02-chemu-dev
python benchmark/score_official.py --run B02-chemu-dev
# 6. close the loop
python benchmark/errors.py --out ERROR_ANALYSIS.jsonl
python -m pytest tests/regression -q --junitxml=benchmark/reports/pytest-junit.xml
python benchmark/report_v011.py
```

## 11. Known limitations and what V0.1.2 must not skip

- ChEMU dev tier is 8 documents / 23 condition fields / 8 yields: directional evidence, not a ranking.
- Structure metrics are blocked on this corpus (annotations carry names, not structures); do not read the empty reaction-F1 row as a zero.
- B01 was measured with a DSH agent that has general tools; its per-task wall time is environment-bound and not comparable to B00's single call on cost.
- ChemRxn-Bench stays gated: no sample, no score, no official-scorer run. The public leaderboard numbers are context only.
- RxnMiner code is unlicensed; the official scorer is not vendored. The independent protocol scorer is our reimplementation and is labelled `official: false`.
- The release tier (16 documents) was reserved and only executed after the configuration freeze; a release-tier number that exists is reported as generalisation, never used for iteration.
- Contract projection is reported next to raw validity everywhere; a reader must not compare projected scores across arms without the raw-validity column.
- Deeper Workbench items (benchmark failure viewer, VRPH) are specified in docs/WORKBENCH_BENCHMARK.md but not implemented in V0.1.1; VRPH remains blocked with no human review events.

---

Artefact index:

| File | Contents |
|---|---|
| `BENCHMARK_V011_REPORT.md` | this report |
| `DATASET_REGISTRY.json` | every dataset source with origin, revision, hashes, licence, access status |
| `CAPABILITY_REPORT.json` | per-arm measured capability, tool probe facts, blocked claims |
| `ABLATION_REPORT.json` | achieved comparison cells, deltas, blocked cells |
| `ERROR_ANALYSIS.jsonl` | one ErrorTicket per evidenced discrepancy, with attribution and target |
| `REGRESSION_REPORT.json` | test outcomes and ticket->revision->test closure |
| `benchmark/reports/runtime-preflight.json` | measured runtime capability facts |
| `benchmark/runs/<runId>/` | raw packages, predictions, run.json, scores.json |

