# ChemData for DeepSeek Harness — V0.1.0

> **ChemEx 2.0** — this repository is the refactored successor of the original ChemEx v1 Python
> extraction pipeline. The v1 tree and its full history are archived, unchanged, on branch
> `legacy/v1` and tag `archive-v1`; `main` carries only this DSH-native implementation.

A chemistry data agent for DSH: **one bundle** that turns literature chemistry into a frozen,
reviewable data contract, lets a chemist verify it at keyboard speed, and measures itself honestly.

It is not a ReactionSeek clone and not a RxnMiner runtime. DSH owns the agent loop; ChemData supplies
domain knowledge, deterministic chemistry tools, a human review surface and an evaluation harness.


```
literature (PDF / SI / figure / workbook)
   → DSH agent + chemdata Skill + 11 Host Tools
      → ReviewPackage  (contracts/review-package.schema.json)
         → Review Workbench  (human confirmation, ReviewEvents)
            → export (JSONL / CSV / xlsx / RPH-ready) + feedback → candidate Skill/Tool patches
```

## Status at a glance

| Area | State |
|---|---|
| Bundle install + activation | **Live** in profile `desktop` (DSH `0.2.2-rc.5`), host errors 0, restart-safe |
| `chemdata` Skill | **Live** in the session skill catalog, 180-line SKILL.md + 7 references + 3 lessons |
| Host Tools | **Live**: 11 `chemdata_*` tools, real RDKit/Python execution |
| Review Workbench | **Live**: panel `chemdata-review` registered in slot `main`, occupant active |
| Data | Public: anonymised paper index + **6-entry `p05` demo**; full 47-experiment corpus is local-only (git-ignored) |
| Benchmark | Harness **complete and tested**; model-scored runs **blocked** (no API key in headless profile, gated dataset) |
| Tests | ~250 automated tests (JS contracts/review/UI + Python chemistry/skill/regression) |
| Licenses | ReactionSeek MIT (pin verified); RxnMiner **unlicensed** → knowledge-only; ChemRxn-Bench gated |

Read `docs/VERIFICATION.md` for the independent audit, `docs/BENCHMARK.md` for the measurement contract,
and `TRACKER.md` for the per-item V0.0.0→V0.1.0 checklist.

## Install

```powershell
# from this checkout (absolute path; a directory install links the checkout)
& '<dsh-install>\resources\runtime\cli\bin\dsh.cmd' `
  plugin --profile desktop add '<checkout>'
```

Or from the agent: `plugin_manager { action: "install_bundle", target: "<absolute dir>" }`.
Restart / refresh the Harness page, then open **ChemData Review** in the sidebar.
Remove with `plugin_manager { action: "remove_bundle", target: "dsh-plugin-chemdata" }`.

Requirements: DSH `>=0.2.2-rc.5 <0.3.0-0`, a Python with RDKit (default `<python>`,
configurable as `pythonPath`), zero npm dependencies, no build step.

## First five minutes

1. Open **ChemData Review** → the bundled public demo paper `p05` (6 experiments, 6 seed-row evidence
   anchors; the local-only full corpus has 14 p05 entries / 47 experiments).
2. `A` confirm + advance · `E` edit · `R` reject · `D` defer · `N` next · `S` add missed · `?` shortcuts.
3. Every action writes an immutable `ReviewEvent`; progress and VRPH update only after the Host acks.
4. Export: `chemdata_export { format: "ml-dataset", paperId: "p05" }` → JSONL + CSV with a sha256 manifest.

## What the agent gets

**Skill** `chemdata` (`skills/chemdata/`): a branchable extraction procedure, image-vs-text routing,
R-group reconstruction, condition grammar, evidence anchoring, nitrone [3+2] domain notes, and lessons
learned. It may only load progressive references when relevant.

**Tools** (all deterministic, `{"ok":true|false,…}` envelopes):

| Tool | Purpose |
|---|---|
| `chemdata_chem` | RDKit validate/canonicalize/formula/stereo/reaction-check/MCS |
| `chemdata_normalize` | temperature · time · yield · pressure · concentration · equivalents · amount, qualifier-preserving (`<10%` ≠ 10, `54%（2 steps）` → 54 % + sequence scope) |
| `chemdata_rgroup` | template expand · reverse-assemble · reverse-rgroup · dummy detection |
| `chemdata_render` | theme-neutral SVG molecule/reaction rendering, atom maps, unmapped atoms flagged |
| `chemdata_document` | PDF pages/text/search/sha256/inspect/crop (honest `provider_not_configured` without a rasterizer) |
| `chemdata_ocsr` | structure recognition adapter; never invents structures without a provider |
| `chemdata_import` | validate + store a ReviewPackage as the immutable machine baseline |
| `chemdata_review` | read packages/stats, append agent **notes** only — agents can never confirm or edit |
| `chemdata_export` | review-package / experiments / ml-dataset / rph / xlsx + manifest |
| `chemdata_task` | build a contract-valid TaskSpec from files or a folder |
| `chemdata_feedback` | classify review errors, propose candidates, training-set export (gated by regression) |

## Contracts (frozen)

`TaskSpec` → agent, `ReviewPackage` → reviewer, `ReviewEvent` → learning loop. Schemas in `contracts/`,
one canonical copy is embedded in the skill. Six invariants (see `contracts/README.md`): stable ids,
evidence-or-explicit-`not_reported`, no mechanism inference over literature facts, machine can never
confirm, immutable machine baseline, revision-traceable exports.

## Data reality

The full research corpus (15 papers / 47 curated experiments, the source workbook, the recorded
model outputs and the dev/release manifests) is **local-only and git-ignored**: it is your unpublished
curation and is not published here. What ships publicly is an **anonymised 6-entry `p05` demo package**
plus an anonymised paper index — enough to exercise the workbench, the import/review/export loop and the
smoke benchmark.

Because no source PDFs/SI are published, anchors in the demo are honest **seed-row anchors**
(`sheet` + `row` + verbatim cell); the workbench says "source not attached" instead of inventing page
numbers. Attach the PDFs locally and re-import to get page + quote anchors.

To restore the full local corpus for experiments, keep `benchmark/fixtures/nitrone-3plus2/gold-seed.json`,
`benchmark/fixtures/task-inputs/`, `benchmark/fixtures/recorded/` and `benchmark/manifests/{dev,release}.json`
in place — they are ignored, never deleted.


## Benchmark

```powershell
python benchmark/run.py   --config benchmark/configs/smoke-fixture.json   # pipeline validation, no model
python benchmark/score.py --run <runId>
python benchmark/compare.py --runs B00 B01 B02 B03 B04 B05
```

Measured today: synthetic-fixture pipeline validation only (`benchmark/reports/pipeline-validation.json`)
— the scorers detect the four injected error classes with isolated impact. **No model score exists yet**:
`B00–B05` are `blocked` with verbatim reasons (missing `DEEPSEEK_API_KEY` in the headless profile, the
bundle absent from that profile, ChemRxn-Bench gated on HuggingFace). External paper numbers are listed
as `referenceOnly` and never aggregated with ours.

## Reuse and licenses

- **ReactionSeek** — MIT, tag `v1.0.1-nc` = `6d42c4a1…`; text-extraction ideas and evaluation口径 reused,
  paper text (CC BY-NC-ND) and bundled ChEMU data not redistributed.
- **RxnMiner** — **no license granted** (`/license` 404, `docs/LICENSING.md` disclaims its own source):
  workflows re-implemented from published method descriptions, **no code copied**.
- **ChemRxn-Bench / RxnMiner-Dataset** — CC BY-NC-SA-4.0; benchmark gated, nothing downloaded or shipped.
- **DeepSeek Harness** `0.2.2-rc.5` — host API, no vendored code.

Details: `upstream.lock.json`, `THIRD_PARTY_NOTICES.md`, `docs/UPSTREAM_MAP.md`.

## Layout

```
index.js  cordis.patch.yml  package.json      # bundle entry (ESM host half)
src/                                          # host: tools, store, review, rpc, feedback, export, python
client/client.js                              # workbench (classic script, React via module table)
skills/chemdata/{SKILL.md,references,lessons,scripts,schemas}
contracts/                                    # the three frozen contracts
benchmark/{manifests,adapters,scorers,configs,run.py,score.py,compare.py,reports}
tests/{contracts,chemistry,review,regression,skill,ui}
docs/{DSH_API_BRIEF,WORKBENCH_UX,BENCHMARK,DATA_NOTES,UPSTREAM_MAP,DETAIL,VERIFICATION}.md
```

## Develop

```powershell
node --test tests/contracts tests/review
node --test "tests/ui/*.test.mjs"
<python> -m pytest tests/chemistry tests/skill tests/regression -q
```

## Limits (by design, v0.1.0)

No self-hosted OCSR model, no OCR, no RxnMiner/ReactionSeek runtime, no fixed extraction pipeline, no
multi-user server, no RL, no knowledge graph. ChemData stores literature facts and their evidence only;
activated species, competing pathways and mechanism graphs belong to the downstream RPH modules.
