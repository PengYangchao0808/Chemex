# Third-Party Notices — ChemData V0.1.0

Verified 2026-11-30T12:34:51Z. Every URL, commit, license and file path below was checked against the
live source on that date. Machine-readable pins live in [`upstream.lock.json`](upstream.lock.json).
Nothing here is inferred: where a fact could not be verified it is marked **UNVERIFIED**.

Scope: ChemData reuses **domain knowledge** from the sources below. Code reuse is permitted for
ReactionSeek only; for RxnMiner the operative rule is knowledge-only.

---

## 1. ReactionSeek — code reuse PERMITTED (MIT)

- Repository: <https://github.com/DeepSynthesis/ReactionSeek>
- Pinned revision: `v1.0.1-nc` → commit `6d42c4a1c5e47e1a5544b67a5b3ce9b00dbf8f6a`
  (this commit is also the current HEAD of `main`; the only two tags are `v1.0-nc` and `v1.0.1-nc`).
- Release archive: Zenodo record `18523416`, DOI <https://doi.org/10.5281/zenodo.18523416>,
  version `v1.0.1-nc`, open access, file `DeepSynthesis/ReactionSeek-v1.0.1-nc.zip`,
  117,928,373 bytes, `md5:020544ecb175ddd9302b3fc6b4d13357` (not downloaded).
- Paper: *ReactionSeek: LLM-powered literature data mining and knowledge discovery in organic synthesis*,
  Nat. Commun. **17**, 3356 (2026), DOI <https://doi.org/10.1038/s41467-026-70180-1>, PMID 41771908,
  PMCID PMC13066619.
- **License verified: MIT.** Source: <https://github.com/DeepSynthesis/ReactionSeek/blob/v1.0.1-nc/LICENSE>
  — unmodified MIT text, `Copyright (c) 2025 DeepSynthesis`. Corroborated by the README ("This project is
  licensed under the MIT License") and by the Zenodo record's declared `mit-license`.
- Note on the `-nc` tag suffix: neither `LICENSE` nor `README.md` contains a non-commercial clause, so the
  suffix is **not** a license restriction on the code. The **paper** is separately licensed
  **CC BY-NC-ND 4.0** (Crossref `vor`/`tdm` URLs; Europe PMC reports `license: cc by-nc-nd`).

What ChemData reuses: **code** (extraction / standardization scripts, faithfully ported or adapted) plus
**knowledge** (prompt strategy, schema for reactants/products/solvents/temperature/time/yield).

Obligations:
- Attribution: retain the MIT copyright line and permission notice in any distribution containing
  ReactionSeek-derived code, and cite the paper and the Zenodo DOI.
- Copyleft: none (MIT is permissive).
- Redistribution of data: allowed for the repository's own code and data under MIT, **except** files that
  are third-party journal content — `examples/ChEMU/test_data/` (annotations from the ChEMU 2020/2022
  shared task) and the bundled `Source_Data/Source Data.xlsx` figures must be treated as
  third-party/publisher material. Do not redistribute them.
- Do **not** copy text, figures or tables from the paper (CC BY-NC-ND: no derivatives, no commercial use).

## 2. RxnMiner — LICENSE UNVERIFIED — DEFAULT: knowledge-only reuse, no code copied

This default is the **operative rule** for ChemData V0.1.0.

- Repository: <https://github.com/rxnminer/RxnMiner> (public, 6 stars, 1 fork, created 2026-09-26).
- Pinned revision: commit `f2459e0d1a783698757a7866bf5accd8e5ad8ddc` (branch `main`, 2026-11-13).
  The repository has **no tags** (`/tags` returns `[]`), so there is no release revision to pin.
- Paper: *RxnMiner: A Multimodal Agent for Structured Reaction Data Extraction from Chemistry Figures*,
  arXiv:2611.02826 (v1 2 Nov 2026, v2 27 Nov 2026), CC BY 4.0 for the preprint text.
- **License: UNVERIFIED / none granted.** `https://api.github.com/repos/rxnminer/RxnMiner/license` → **404**,
  the repository root contains no `LICENSE` file, and GitHub reports `"license": null`. The project's own
  <https://github.com/rxnminer/RxnMiner/blob/main/docs/LICENSING.md> states verbatim:
  *"This notice does not grant a new license for RxnMiner's own source code. Add the project's chosen root
  license before publishing a public source distribution."* Absent a written grant, default copyright
  applies: **no right to copy, modify or redistribute the source**.
- Bundled third-party code — their terms bind us too and RxnMiner cannot relicense them:
  - `RxnMiner/figure_skills/third_party/molecular_assembly{,_v2}/` and
    `RxnMiner/harness/third_party/molecular_assembly/` — the R-group peel/fill/reverse-assemble library,
    per `figure_skills/ATTRIBUTION.md` included *"with permission under the original upstream terms"*.
    The upstream project and its license are **not named** in
    `third_party/molecular_assembly/PROVENANCE.txt` ("Source: upstream distribution; redistributed under
    the accompanying license") → **UNVERIFIED**.
  - `RxnMiner/harness/_external/MarkushMapMulti/LICENSE` — MIT, `Copyright (c) 2025 Shuwen Yang`.
  - UniParser-Tools, pinned upstream at commit `2ba65f71b3c9bdf62c7db413f87686211ad5fdeb`
    (per `docs/THIRD_PARTY_NOTICES.md`; not fetched).
  - Ketcher, RDKit, MolParser utilities — notices kept alongside vendored sources.
- Also relevant: the visual demo redistributes Scheme 3 from Das, Dorn & Brown, *Angew. Chem. Int. Ed.*
  65 (2026) e23140, DOI <https://doi.org/10.1002/anie.202523140>, under CC BY 4.0.

What ChemData reuses: **knowledge only** — the figure-reading workflow, the idea of separating
read → verify → reverse-assemble → assemble → render, the fail-closed verification stance, and the
lessons recorded in `SKILL.md` / `LESSONS.md` re-expressed in our own words and our own code.
**No RxnMiner source, prompts or markdown text is copied.** If V0.1.0 needs any RxnMiner code, that is a
blocker: obtain written permission first (see `docs/UPSTREAM_MAP.md` blocked table).

## 3. ChemRxn-Bench (`UniParser/RxnMiner-Benchmark`) — data reuse REQUIRES AUTHORIZATION

- Dataset: <https://huggingface.co/datasets/UniParser/RxnMiner-Benchmark>, revision
  `a05c367a1c1545b8a01efb495ab36cda316f0459` (last modified 2026-11-03).
- **License verified: `cc-by-nc-sa-4.0`** (dataset card metadata).
- **Gated: `gated="manual"`.** Access requires a request naming full name, affiliation, institutional
  email, intended use, acceptance of the CC BY-NC-SA non-commercial terms and agreement to cite the
  RxnMiner paper. Cards state the figures come from published articles and **remain the property of their
  publishers**.
- Contents (not downloaded): 4 parquet test shards, `SHA256SUMS`, `stats.json`, and
  `scorer/score_reaction_strict.py`; `usedStorage` 212,512,479 bytes.
- Obligations: attribution + citation; **non-commercial only**; **ShareAlike** on any redistribution of
  the data or derivatives; do not redistribute if the publisher rights are not cleared.
- Status at V0.1.0: **do not download or ship**. Any local scoring uses our own small fixture set.

## 4. RxnMiner-Dataset (`UniParser/RxnMiner-Dataset`) — data reuse REQUIRES AUTHORIZATION

- Dataset: <https://huggingface.co/datasets/UniParser/RxnMiner-Dataset>, revision
  `7ae6716ee4770ca5095afbc5b5ecbef8f5bfd05b` (last modified 2026-11-03).
- **License verified: `cc-by-nc-sa-4.0`**; `gated=false` (open download), but the license terms still bind.
- Size: `usedStorage` 33,845,268,736 bytes (~33.8 GB), 15 data shards + 60 trajectory shards.
  **Not downloaded** — no dataset is pulled at V0.1.0.
- Nature: machine-extracted "silver" data, explicitly **not human-reviewed**; built from the
  RxnCaption-15k training split.
- Obligations: attribution + citation; non-commercial; ShareAlike; treat every record as unverified.

## 5. DeepSeek Harness — runtime host, not reused content

- Installed desktop build: `<dsh-install>\resources\app.asar\dsh\package.json`
  declares `"name": "@deepseek-ai/dsh-desktop-runtime"`, `"version": "0.2.2-rc.5"`.
- Source revision: **null** — the desktop install ships no git metadata locally, so no commit can be
  asserted. ChemData runs *on* DSH; it does not embed DSH code.

---

## Explicit "not reused" list

ChemData V0.1.0 does **not** copy, embed or redistribute:

- Any RxnMiner source file, `SKILL.md`, `LESSONS.md`, prompt text, or `tools/chem_mcp.py` implementation.
- The bundled molecular-assembly / MarkushMapMulti libraries, or RxnMiner's vendored UniParser-Tools.
- Either Hugging Face dataset (`RxnMiner-Benchmark`, `RxnMiner-Dataset`) — not downloaded, not shipped.
- ReactionSeek's `examples/ChEMU/test_data/`, `examples/ChEMU/evaluation_results_*.csv`, or any other
  third-party journal content living in that repository.
- ReactionSeek paper text, figures, or tables (CC BY-NC-ND 4.0).
- Any DeepSeek Harness source.

## Summary table

| Source | What we take | License | Status |
|---|---|---|---|
| ReactionSeek | code + knowledge | MIT (verified) | permitted |
| RxnMiner | knowledge only | UNVERIFIED — no license | authorization_required |
| ChemRxn-Bench | nothing yet | CC BY-NC-SA-4.0, gated | authorization_required |
| RxnMiner-Dataset | nothing yet | CC BY-NC-SA-4.0 | authorization_required |
| DeepSeek Harness | nothing (host) | n/a | n/a |
