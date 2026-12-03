# BENCHMARK — ChemData V0.1.0

Owner: the benchmark harness (`benchmark/`, `tests/regression/`, this file). It is deliberately
independent of `src/`, `skills/` and `client/`: it consumes only the frozen contracts and run artefacts.

**Nothing in this file is a model result.** No live model run has produced a ReviewPackage in this
environment, so all eleven scorecard metrics are `blocked` in `benchmark/reports/capability-report.json`.
The only numbers produced locally come from a **synthetic pipeline fixture** (see §7).

## 1. Datasets and responsibilities

| Dataset | Status here | What we may do | What we must never do |
|---|---|---|---|
| nitrone-3plus2 (`benchmark/fixtures/nitrone-3plus2/`, 15 papers / 47 experiments, `status: candidate_gold`, `sourceVerified: false`) — **the full corpus is local-only and not published**; the public repo ships the anonymised `papers.json` index plus a **6-entry `p05` demo package** | local corpus on disk; public demo shipped | score field-level extraction against candidate gold (local); demo the workbench/import loop on the public 6-entry package | call it verified gold; use release-split papers for development; publish the corpus rows |
| ChemRxn-Bench (`UniParser/RxnMiner-Benchmark`) | **gated, 212 MB, CC BY-NC-SA-4.0, official scorer inside the gated archive** | declare it, keep metrics blocked, document enable steps | ship an item, a gold reaction, or a score derived from it |
| RxnMiner (code) | **unlicensed** (`/license` 404, `LICENSING.md` grants none) | re-implement the published *protocol* and say so | copy any RxnMiner code or prompt text |

No local paper PDFs or SI files exist: `papers.json.sourceAvailable` is `false` for all 15 papers, so a
live agent's honest answer today is "source absent". That limitation applies to every tier.

## 2. The tiers (the counts for dev/release were measured on the local corpus)

| Tier | Manifest | Tasks | Experiments | Papers | Published? | Purpose |
|---|---|---:|---:|---|---|---|
| smoke (public) | `smoke.json` | 1 | 6 | p05 | **yes** (manifest + demo package) | runnable six-entry demo; exercises the full pipeline on public data |
| dev (local) | `dev.json` | 5 | 18 | p03, p05, p08, p10, p15 | no — local-only | tool/prompt/skill iteration (split seed 20261130) |
| release (local) | `release.json` | 10 | 29 | p01, p02, p04, p06, p07, p09, p11, p12, p13, p14 | no — local-only | generalisation only; never used for development |

A clean clone therefore contains `smoke.json` and the declared ChemRxn-Bench manifests only; the
dev/release files (and `gold-seed.json`, `task-inputs/`, `recorded/`) are git-ignored. Every `tasks[]`
entry is a contract-valid `TaskSpec` (`contracts/task-spec.schema.json`); gold-derived counts and entry
labels live in the manifest's `taskMeta`, **not** in the model-facing TaskSpec. The public smoke task
declares its input as the published demo package itself (there is no source document to attach).
`chemrxn-bench.smoke.json` and `chemrxn-bench._dev.json` are declared-but-unavailable: `status:
"blocked"`, `blockedBy: "gated HuggingFace access"`, **zero tasks**, plus the exact enable steps
(accept licence → download pinned revision → verify size/sha256 → generate tasks from the dataset
index → enable `B06`). Never ship fake items.

The earlier smoke tier (3 tasks / 21 experiments, including p04) was a local-only wiring check: the
local corpus is the only place p04's `<10%` upper-bound yield exists, so it was used for *scorer*
validation only, never for extraction development. That tier was **measured on the local corpus** and
is not part of the public data; the shipped smoke tier is the p05 demo.

## 3. Two reporting lines

1. **Official full-benchmark line (blocked).** ChemRxn-Bench per-figure strict reaction Macro-F1 with
   stereochemistry, comparable to the published Table 2 numbers. Unavailable: gated data + official
   scorer. Published values are kept strictly separate under `referenceOnly` in the capability report
   (DeepSeek V4.1 Flash 16.0 / 54.6 / 64.0; Qwen3.8-Flash-Next 21.0 / 59.6 / 71.0) and are **never**
   presented as ours.
2. **Held-out nitrone line (field-level).** dev vs release on candidate gold: condition/yield/evidence
   accuracy plus a *local* strict/connectivity reaction F1 whose references are derived from gold
   substrate/product SMILES. This line is not official-compatible (§5) and is blocked for model runs
   until a model route and source documents exist.

## 4. Commands

```powershell
# local-only corpus tools (require gold-seed.json + task-inputs/ + recorded/; absent from a clean clone)
<python> benchmark\tools\generate_manifests.py
<python> benchmark\tools\generate_recorded_fixtures.py

# run the pipeline with no model (synthetic replay); also: B00, B01, B02-S, B02, B03, B04, B05
<python> benchmark\run.py --config benchmark\configs\smoke-fixture.json
<python> benchmark\run.py --config benchmark\configs\B02.json --resume --dsh-cli <path>
<python> benchmark\score.py --run smoke-fixture
<python> benchmark\compare.py --runs B00 B01 B02 B02-S B03 B04 B05
<python> benchmark\report.py --kind all
<python> -m pytest tests\regression -q --junitxml=benchmark\reports\pytest-junit.xml
```

`smoke-fixture.json` replays the local-only recorded fixture set. On a clean clone the public smoke
manifest can still be exercised end-to-end by pointing a fixture runner at the demo package itself;
`tests/regression/test_run_pipeline.py` does exactly that (`replayFrom` a temp dir holding the public
`paper-p05.review-package.json` under `task_nitrone-3plus2-p05`). Tests that need the local corpus skip
with `reason="full corpus is local-only and not published"`.

Configs are JSON, not YAML: the project interpreter has no PyYAML and the harness refuses to take a
dependency for configuration. `run.py` exit codes: `0` ok, `2` partial failure, `3` blocked, `1` config
error. `--resume` reuses finished `raw/<taskId>.json`; `--max-tasks` takes a deterministic prefix.

## 5. Scoring definitions (and what is NOT official-compatible)

- **Strict Reaction F1** — per-item precision/recall/F1 with **one-to-one** prediction↔reference
  matching (each prediction matches at most one reference; never deduped by product — the full reaction,
  reactants *and* products, must match), isomeric canonical-SMILES equality, macro over items.
  **Connectivity F1** is the same with stereo removed (ours, not an official metric).
- Fail-closed: an unparseable SMILES/reaction equals nothing; an item with gold and no valid prediction
  scores 0 (a failure counts as 0 for that figure); an item with no gold is skipped, never scored 1.
- **Condition Accuracy** — over gold experiments, fraction of temperature/time/solvent matched
  qualifier-aware (`<10` ≠ `10`, range ≠ point value, `reflux` ≠ invented number) and unit-normalised
  (30 min = 0.5 h; unknown units fail closed). Concentration is reported separately.
- **Yield Accuracy** — value **and** operator exactness, one-to-one over gold yield observations
  (multi-product entries keep every product row). **Qualifier Preserved Rate** — of all gold yields,
  the fraction whose `(operator, scope)` appears at all, isolating qualifier loss from numeric error
  (unstated scope counts as `single_step`; only explicit `sequence`/`global` differ).
- **Failed Reaction Recall** — of gold experiments with no numeric yield (`n.r.`/`n.d.`/missing/
  rejected), the fraction the prediction also reports as failed/excluded. Inventing a number is a miss.
- **Evidence Accuracy** — of the key fields the prediction reports, the fraction whose experiment/
  outcome evidence ref resolves to an anchor (`page`, or a `SEED_ROW_ANCHOR` locator:
  sourcePath/sheet/row/entry/cell). **Valid JSON Rate**, **Average Tokens**, **Time per Figure**,
  **VRPH** (human confirmations ÷ review hours from ReviewEvents) come from `scorers/run_health.py`.

**Not official-compatible yet** (all recorded in the adapter's `limitations`): scoring unit is the
**paper**, not the reaction figure (no figure id in `review-package/0.1.0`); reference reactions come
from candidate gold, not the gated set; the emitted "official" prediction format
(`rxnminer-declared-1`) is **declared, not verified**, because the official scorer ships only inside the
gated archive; RDKit here is 2026.03.3, the paper used 2022.9.5; candidate gold is not source-verified.

## 6. Artefacts and reproducibility contract

`benchmark/runs/<runId>/` holds `manifest.json` (resolved config, manifest sha256s, effective TaskSpecs),
`run.json` (per-task status/error/tokens/wall time in deterministic order), `raw/<taskId>.json`
(replayable run output, plus `.stderr.txt` when the runner produced stderr), `predictions/<taskId>.json`
(declared official format) and `scores.json`. `benchmark/runs/*` is **gitignored** (execution artefact);
reports are regenerated from it — `report.py` is idempotent apart from `generatedAt`.

The committed `benchmark/reports/*.json` files were regenerated against the local runs that exist on
the authoring checkout (`fixture-clean` + the four injected-error variants + B00–B05). Those run
artefacts are **local-only** and absent from a clean clone, so the committed reports contain aggregates
and identifiers only (no raw package text, no corpus rows); `test_committed_reports_match_a_fresh_generation`
runs only where the runs exist and skips honestly elsewhere.

Reproducibility contract: splits and seed (20261130) are frozen in `split.json`; the local dev/release
manifests are generated, never hand-edited (the public `smoke.json` and the 6-entry demo package are
frozen public artefacts regenerated by the publication-demo build, not by the corpus generator);
scorers are pinned by `scores.json.scorer` (incl. RDKit version); failures/timeouts
count as 0 for the affected item and are counted in run health; raw outputs are always kept, so any score
can be re-derived with `FixtureRunner`; ordering is deterministic everywhere; one task failure never
aborts a batch (thread pool, per-task isolation); the synthetic fixture set is generated by one script
from gold-seed.json, so every injected error is auditable.

## 7. Synthetic pipeline fixture (the only locally produced numbers; local-only data)

`benchmark/fixtures/recorded/{clean,qualifier-loss,stereo-swap,dropped-experiment,missing-evidence}/`
are **local-only** (git-ignored) ReviewPackages **generated from candidate gold** by
`benchmark/tools/generate_recorded_fixtures.py` with one documented injection each (p04 `<10%`→`10%`;
p05 entry 10 stereocentre inverted; p05 entry 13 dropped; p05 entry 20 evidence refs removed). They are
**not model output and not gold**; every package carries `SYNTHETIC_FIXTURE` +
`SYNTHETIC_INJECTED_ERROR` flags and evidence anchors point at a synthetic locator.
`benchmark/reports/pipeline-validation.json` (`mode: "synthetic-fixture"`, `notAModelResult: true`)
records, per case, the intended metric drop, the untouched control metrics, and the confusion detail;
`tests/regression/test_scorers.py` asserts the same sensitivity on the local corpus. Clean replay
scores 1.0 on every field metric — that proves the scorers run, nothing about any model.

Report honesty invariants (enforced in code, not by hand): a `mode: "synthetic-fixture"` report always
carries `notAModelResult: true`; a `status: "blocked"` run contributes no score (`hasScores: false`,
`measuredMetrics: []`, `scoreStatus: "blocked_no_scores"`) even when its `scores.json` exists for
traceability; every blocked claim has `value: null` plus a verbatim `blockingReason`; and `referenceOnly`
numbers (`referenceOnlyCountedInAggregates: false`) are never used in any aggregate.

## 8. Live-run blockers (verified 2026-11-30) — all resolved in V0.1.1 (2026-12-03)

The headless CLI is real and its surface was verified, not guessed:
`<install>\resources\runtime\cli\bin\dsh.cmd headless --json --approval-policy never -` (TaskSpec prompt
on stdin, NDJSON `session`/`status`/`final` events on stdout; `-` reads stdin). `DshRunner` implements it
with timeout/retry and keeps stderr + events as artefacts. It was blocked at the **model route**, verbatim:
`MISSING_CREDENTIAL: llm-deepseek: no API key for provider route "deepseek-official"`. Second blocker:
the `headless` profile loads only `@deepseek-ai/dsh-base` + `@deepseek-ai/dsh-headless`, so the
`chemdata_*` Host tools and the skill are not loaded there. Third: no source documents, so even with
credentials a run could only report "source absent".

**V0.1.1 resolution (measured, see `benchmark/reports/runtime-preflight.json`):**

1. The shipped headless bundle deliberately disables the managed credential store ("one-shot jobs use
   launch-time credentials"). `benchmark/runtime/headless-benchmark.patch.yml` re-enables it and mounts
   the same `opencode-go` route the desktop profile uses. `scripts/benchmark/apply-headless-profile.ps1`
   applies it idempotently and pins a RDKit-capable Python for the ChemData tools.
2. `dsh plugin --profile headless add link:<repo>` links the ChemData bundle into that profile.
3. `benchmark/preflight.py` proves each capability with one real model call per tool and writes the
   report `benchmark/run.py` gates live runs on. Current state: 10/10 tools answer, model route ready,
   B00/B01/B02/B03 runnable, B02-S/B04/B05 blocked with verbatim structural reasons.
4. Real raw input now exists: the **ChEMU patent-example corpus** from the locked public ReactionSeek
   tag `v1.0.1-nc` (see `DATASET_REGISTRY.json`), built by `benchmark/datasets/chemu.py` into
   `benchmark/fixtures/chemu/` (local-only, gitignored) with `benchmark/manifests/chemu-{dev,release}.json`.

## 9. V0.1.1 additions

| Component | Purpose |
|---|---|
| `benchmark/preflight.py` | runtime capability proof; `run.py` refuses a live run whose declared capabilities are unconfirmed |
| `benchmark/contract_repair.py` | arm-agnostic deterministic contract projection; raw vs repaired validity reported separately, every action pointer recorded |
| `benchmark/errors.py` | ErrorTicket extraction with the brief's attribution axis (infrastructure/tool/reference/skill/model) and a concrete revision target |
| `benchmark/scorers/official_protocol.py` + `benchmark/score_official.py` | independent reimplementation of the published RxnMiner protocol, reported apart from `scores.json` |
| `benchmark/scorers/evidence_quote.py` | strict evidence metric: the quote must be a verbatim substring of the declared source |
| `benchmark/datasets/` + `DATASET_REGISTRY.json` | dataset adapters and the provenance/licence/access registry |
| `benchmark/report_v011.py` | composes `BENCHMARK_V011_REPORT.md`, `CAPABILITY_REPORT.json`, `ABLATION_REPORT.json`, `REGRESSION_REPORT.json` from artefacts only |

The V0.1.1 numbers live in `BENCHMARK_V011_REPORT.md`. Nothing in this file is a model result.
