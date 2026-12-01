# Upstream Map — ChemData V0.1.0

Verified 2026-11-30T12:34:51Z against live GitHub / Hugging Face / Zenodo / Europe PMC APIs.
Legend: **V** = verified against the source, **U** = unverified, **N/A** = not accessible.
Pinned revisions are machine-readable in [`upstream.lock.json`](../upstream.lock.json).

## Revisions in force

| Upstream | Revision in force | How verified |
|---|---|---|
| ReactionSeek | tag `v1.0.1-nc` → `6d42c4a1c5e47e1a5544b67a5b3ce9b00dbf8f6a` (= HEAD of `main`) | V, `/tags` + `/commits` |
| RxnMiner | `f2459e0d1a783698757a7866bf5accd8e5ad8ddc` (branch `main`; repo has **no tags**) | V |
| ChemRxn-Bench | `a05c367a1c1545b8a01efb495ab36cda316f0459` | V, HF API |
| RxnMiner-Dataset | `7ae6716ee4770ca5095afbc5b5ecbef8f5bfd05b` | V, HF API |
| DeepSeek Harness | `0.2.2-rc.5` (no source revision available) | V, local `package.json` |

## Sourcing table — ReactionSeek (MIT, code reuse permitted)

| Upstream module (path at tag `v1.0.1-nc`) | ChemData takes | ChemData target | License | Notice entry |
|---|---|---|---|---|
| `ReactionSeek/reaction_extract/extract_gpt.py` | idea/algorithm (LLM JSON extraction loop, per-volume batching) | `skills/chemdata/scripts/extract_text.py` | MIT | required |
| `ReactionSeek/reaction_extract/structurelize.py` | algorithm (raw CSV → structured reaction table) | `skills/chemdata/schemas/reaction.schema.json` | MIT | required |
| `ReactionSeek/standardize/name_to_smiles.py` | code (name→SMILES with tool fallback + LLM fallback) | `skills/chemdata/scripts/name_to_smiles.py` | MIT | required |
| `ReactionSeek/standardize/time_standardlize.py` | algorithm (free-text time normalization via LLM) | `skills/chemdata/scripts/normalize_time.py` | MIT | required |
| `examples/OrganicSyntheses/` (`OrgS_cite.csv` 348,239 B; `data_analysis/`; `reaction_extract/`; `standardize/`) | data layout / golden examples only | `benchmark/fixtures/reactionseek_orgsyn/` (small hand-made fixtures only) | MIT, **except** bundled publisher content | required |
| `examples/OrganicSyntheses/reaction_extract/evaluate_raw.json` (205,131 B, sha `538e9c80…`) | knowledge (per-backbone score structure) — not copied wholesale | `benchmark/configs/reactionseek_baseline.json` | MIT | required |
| `examples/OrganicSyntheses/reaction_extract/evaluation_*.log` (deepseek-v3, glm4, gpt4, llama-70b, mixtral-8*7b, qwen-72b) | nothing (reference for expected score shape) | — | MIT | required (if quoted) |
| `examples/ChEMU/` (`test_data/`, `evaluation_results_*.csv`, `evaluate_code/`) | **nothing** — third-party ChEMU journal content | — | third-party, not ours | explicit "not reused" |
| `Source_Data/Source Data.xlsx` (22,177,841 B) | nothing | — | publisher material | explicit "not reused" |

Note: the brief's `strcuturelize.py` **(sic)** is not a real filename at this tag. The module is
`structurelize.py` (both `ReactionSeek/reaction_extract/structurelize.py` and
`examples/ChEMU/structurelize.py`). Verified by directory listing at `v1.0.1-nc`.

## Sourcing table — RxnMiner (UNLICENSED, knowledge-only)

The brief's items are **MCP tool names** in `RxnMiner/figure_skills/tools/chem_mcp.py`, not source files —
verified from that file's `TOOLS` registry.

| Upstream item (real location) | ChemData takes | ChemData target | License | Notice entry |
|---|---|---|---|---|
| `figure_skills/skills/reaction-extract/SKILL.md` (23,316 B) | idea only (read → audit → assemble workflow), rewritten | `skills/chemdata/SKILL.md` | **UNLICENSED** | required |
| `figure_skills/skills/reaction-extract/LESSONS.md` (7,970 B) | idea only (failure taxonomy), rewritten | `skills/chemdata/lessons/` | **UNLICENSED** | required |
| tool `detect` / `ocsr_detect` (`tools/chem_mcp.py`, `tools/ocsr_client.py`) | idea (cache-first OCSR + visual audit gate) | `skills/chemdata/scripts/ocsr.py` | **UNLICENSED** | required |
| tool `reverse_rgroup` (→ `engine/markush.py: reverse_r`) | idea (Markush peel) | `skills/chemdata/scripts/rgroup.py` | **UNLICENSED** | required |
| tool `fill_rgroup` (→ `engine/markush.py: forward_fill`) | idea (template + R-map → concrete) | `skills/chemdata/scripts/rgroup.py` | **UNLICENSED** | required |
| tool `reverse_assemble` (→ `engine/markush.py: reverse_assemble_reactants`) | idea (derive undrawn reactants in one call) | `skills/chemdata/scripts/reverse_assemble.py` | **UNLICENSED** | required |
| tool `verify_smiles` (`tool_verify_smiles`: RDKit valid/canonical/CIP/E-Z, fail-closed) | idea (fail-closed verification), reimplemented on RDKit | `skills/chemdata/scripts/verify_smiles.py` | **UNLICENSED** | required |
| tool `assemble` (`engine/v2.py: assemble_and_validate`) | idea (plan → strict V2 with provenance) | `skills/chemdata/schemas/chemdata_v2.schema.json` | **UNLICENSED** | required |
| tool `render_reactions` (`scripts/render_v2.py`) | idea (render for human review) | `skills/chemdata/scripts/render.py` | **UNLICENSED** | required |
| `figure_skills/third_party/molecular_assembly{,_v2}/`, `harness/_external/MarkushMapMulti/` | **nothing** | — | upstream terms not named / MIT (Shuwen Yang) | required if ever used |

## Sourcing table — datasets & host

| Upstream | ChemData takes | Target | License | Notice entry |
|---|---|---|---|---|
| ChemRxn-Bench (gated) | nothing at V0.1.0 | `benchmark/adapters/` (interface only, no data) | CC BY-NC-SA-4.0 | required |
| RxnMiner-Dataset | nothing at V0.1.0 | — | CC BY-NC-SA-4.0 | required |
| DeepSeek Harness `0.2.2-rc.5` | nothing (runtime host) | — | n/a | no |

## Blocked — actions the user must take

| # | Blocker | Why it blocks | Exact user action |
|---|---|---|---|
| B1 | **RxnMiner has no license** (`/license` → 404; `docs/LICENSING.md` grants none) | Any code, SKILL.md/LESSONS.md text or prompt copied from it is copyright infringement | Email the RxnMiner authors (repo owner `rxnminer`) requesting a written license (ideally MIT/Apache-2.0) **or** written permission covering ChemData; until then keep knowledge-only |
| B2 | **ChemRxn-Bench is gated** (`gated="manual"`, CC BY-NC-SA-4.0) | We cannot download, score against, or ship it | Submit the HF access request at <https://huggingface.co/datasets/UniParser/RxnMiner-Benchmark> with name, affiliation, institutional email, intended use; accept non-commercial + citation terms; then record the grant in `THIRD_PARTY_NOTICES.md` |
| B3 | RxnMiner's bundled molecular-assembly license is unnamed | Their `PROVENANCE.txt` says only "upstream distribution" | Ask RxnMiner owners to name the upstream project + license; do not vendor that code meanwhile |
| B4 | ReactionSeek `-nc` tag vs MIT LICENSE | Legal ambiguity: tag says "nc", LICENSE/README/Zenodo say MIT | Confirm with the authors (contact in README: `lijiawei24@mails.tsinghua.edu.cn`) that release `v1.0.1-nc` code is MIT with no non-commercial field-of-use restriction; get it in writing |
| B5 | Paper text is CC BY-NC-ND 4.0 | No derivatives / no commercial reuse of text, figures, tables | Cite only; never copy figures or table text into ChemData docs |
| B6 | DeepSeek Harness source revision | Desktop install has no git metadata | Nothing needed for V0.1.0; if provenance is required, ask the DSH vendor for a build identifier for `0.2.2-rc.5` |

## Measured numbers (V) vs claimed/spec (U)

Verified directly from abstracts and repository metadata:

| Metric | Verified value | Source |
|---|---|---|
| ReactionSeek extraction quality | "over 95% precision and recall for key reaction parameters" on Organic Syntheses vols 1–100 (1921–2021) | Europe PMC abstract, PMC13066619 |
| ReactionSeek ChEMU-2022 baseline | F1 = 0.968 for state-of-the-art ChEMU-2022 models on that dataset | paper text (search snippets of nature.com article) — **V with caveat**: read from article text via search snippets, not the table itself |
| ReactionSeek recent-article test | F1 > 0.97 across all metrics on 29 newly published 2025 Org. Synth. articles | article text snippets — same caveat |
| ReactionSeek backbone used for the archive run | `gpt-3.5-turbo-16k` | README + article text |
| RxnMiner benchmark size | 603 reaction figures | arXiv 2611.02826 abstract + README |
| RxnMiner gold records | 8,547 annotated/reviewed records (abstract) vs **8,510** "normalized reference reactions" (README) → **inconsistent** | arXiv abstract; README |
| RxnMiner macro-F1 (stereochem-aware) | 21.0% direct prediction → **71.0%**; strongest existing system 25.0%; +9.4 to +25.5 pts over 5 backbones | arXiv abstract (71.0 also on HF dataset card) |
| RxnMiner silver corpus | 88,202 source-linked records from 10,107 figures (abstract) vs dataset card's 129,778 reactions / 15,950 templates / 15,000 figures → **inconsistent** | arXiv abstract; HF card |
| RxnMiner-Dataset size | 33,845,268,736 B (~33.8 GB), 15 + 60 parquet shards | HF API |
| ChemRxn-Bench size | 212,512,479 B, 4 test shards | HF API |
| ReactionSeek Zenodo archive | 117,928,373 B, md5 `020544ecb175ddd9302b3fc6b4d13357` | Zenodo API 18523416 |

## Project-brief claims audit

**Verified (19):** repo exists & public; DOI resolves; Zenodo record exists; MIT license; tag `v1.0.1-nc`;
`extract_gpt.py`; `name_to_smiles.py`; `time_standardlize.py`; `examples/OrganicSyntheses/`;
`evaluate_raw.json`; RxnMiner repo exists & public; arXiv paper exists; ChemRxn-Bench exists; RxnMiner-Dataset
exists; RxnMiner has no reuse license; `SKILL.md`; `LESSONS.md`; all seven RxnMiner tool names; DSH installed
version.

**Corrected (1):** `strcuturelize.py` **(sic)** — no file of that name exists; correct name is
`structurelize.py`. Fix the brief before any code is ported.

**Stale / imprecise (2):** the arXiv link `…/html/2611.02826v1` resolves but **v2** (27 Nov 2026) is current —
pin v2. The seven RxnMiner "modules" are MCP **tool names** inside `figure_skills/tools/chem_mcp.py`, not
standalone files; cite the tool + file path together.

**Not verifiable from the brief (0 claims carried as fact):** the brief states no dataset sizes or scores, so
nothing had to be rejected there. Both upstreams' headline numbers are recorded above, with the two internal
inconsistencies in RxnMiner's own numbers flagged rather than resolved.
