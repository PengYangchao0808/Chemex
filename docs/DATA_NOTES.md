# DATA_NOTES — nitrone-3plus2 real-data fixtures (V0.1.0)

Status: **candidate seed, not verified gold.** Every value is copied from the user's real workbooks; nothing is invented. Verification against paper PDF/SI is still outstanding (§6).

**Publication boundary (2026-12-01).** This file describes the **local-only** research corpus: 15
papers / 47 numbered experiments. `gold-seed.json`, `task-inputs/`, `recorded/`, `dev.json` and
`release.json` are git-ignored and absent from a clean clone. What the public repository ships is the
**anonymised `papers.json` index** (labels only, no DOI/title) and a **6-entry public demo** subset in
`paper-p05.review-package.json` (6 experiments / 6 outcomes / 6 seed-row evidence anchors). Unless a
sentence says "public demo", every count/measurement below was **measured on the local corpus** and is
not a claim about the published subset.

## 1. Sources (read-only; hashes frozen here)

| Role | File | SHA-256 | Size |
|---|---|---|---|
| Main dataset | `[3+2]dataset-20261130.xlsx` | `ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf` | 14,966 B |
| Collection/index | `[3+2]数据收集.xlsx` | `d06c210ef760d9651cb1c16561ec7d7da0dda06a3d6dea219641765e44dda4b1` | 8,901 B |

- Main workbook: one sheet `Sheet1`; row 1 blank, **header row 2**, data **rows 3–52** (50 rows), columns A–K.
- Index workbook: `Sheet1`, header row 1, **only 1 data row** (substrate SMILES only; no DOI, label, conditions or yield). It is a **stub**, so the "~15 papers" index it was meant to hold is unusable as-is. Papers were therefore reconstructed from the main workbook's DOI column (A): 15 distinct non-empty DOI strings → p01–p15 by first appearance.
- The workspace Stage-1 plan quotes the same main-workbook hash and the same audit counts (50 rows / 47 numbered / 15 DOIs / 17 substrate strings / 19 pairs), independently confirming this import.
- Grouping is strict: column A is expanded only inside Excel-declared merged regions; a blank A cell never inherits a DOI by proximity. Excel row 52 has no DOI and stays unassigned.

## 2. Inventory (matches the user's own Stage-1 audit)

| Item | Count | Note |
|---|---:|---|
| Data rows | 50 | rows 3–52 |
| Numbered experiments (`反应编号`) | 47 | entries 1–47 |
| Product/reaction rows | 49 | #2 and #31 each have two product rows (rows 5, 35) |
| Unnumbered rows | 1 | row 52: own substrate/product/conditions, **no number, no DOI, no yield** |
| Distinct DOIs → papers | 15 | p01–p15 |
| Unique substrate SMILES strings | 17 | incl. row 52 |
| Unique substrate–product pairs / fragments | 19 / 19 | fragments split on `.` |

## 3. Column → field mapping (main workbook)

| Col | Header (verbatim) | Fixture field | Contract field |
|---|---|---|---|
| A | `文章来源 (DOI，原始文献)` | `doiRaw`, normalized `doi` | paper identity (`meta.doi`); `papers.json` |
| B | `反应编号` | `entryLabel` | `experiment.entryLabel` |
| C | `底物结构SMILES` | `substrateSmiles` | **none** in v0.1.0 → fixture only |
| D | `产物SMILES` | `productRows[].productSmiles` | `outcome.product.smiles` only if a product name existed (`species.name` is required, so `product` is omitted) |
| E | `温度（℃）` | `conditions.temperature` | `conditions.temperature` |
| F | `溶剂` | `conditions.solvent[].name` | `conditions.solvent` |
| G | `浓度` | `conditions.concentration` (unit `mol/L`) | `conditions.concentration` |
| H | `试剂/当量` | `conditions.equivalents` + `conditions.other.reagentsRaw/atmosphereRaw` | `conditions.equivalents` / `conditions.other`; catalyst-additive-base roles are **not** assigned |
| I | `反应时间` | `conditions.time` | `conditions.time` |
| J | `产率` | `productRows[].yield` | `outcome.yield.raw + measure` |
| K | `dr` | `dr` | **none** in v0.1.0 → fixture only |

Index-workbook headers (`文章来源`, `反应编号`, `底物结构SMILES`, `产物SMILES 1`, `反应条件（温度/溶剂/试剂/当量）`, `产率`, `dr`) were not used for extraction: its only data row is empty except the substrate/product SMILES. Parsing rules are machine-readable in `gold-seed.json.parseRules`: numeric `产率` cells carry Excel format `0%` (stored 0.41 → displayed `41%`; `raw` is the displayed string, `value` is percent, `storedValue` keeps the sheet number); `<10%` → value 10 with operator `<`; `n.r.`/`n.d.` keep no value; `54%（2 steps）` → scope `sequence`; `5 d`/`3 d` → hours (flagged); `o.n.` kept verbatim and unparsed; solvent mixtures (`THF/H2O (3:1)`) stay one verbatim name string; equivalents are parsed only when every `/`-separated token is unambiguous, else the cell is kept verbatim (`conditions.other.reagentsRaw`) and flagged.

## 4. Coverage (47 numbered experiments — local corpus)

| Field | Filled | % |
|---|---:|---:|
| Temperature / Time / Solvent | 47 / 47 / 47 | 100.0 |
| Concentration | 38 | 80.9 |
| 试剂/当量 cell (parsed or raw) | 33 | 70.2 |
| — of which fully parsed equivalents | 30 | 63.8 |
| Yield cell present / parseable value | 45 / 41 | 95.7 / 87.2 |
| dr | 4 | 8.5 (entries 25–28 only) |

Yield qualifiers (all 50 data rows: 49 numbered product rows + row 52): numeric 41 (`41%`, `92%`); upper bound 1 (`<10%`, entry 8); two-step total 1 (`54%（2 steps）`, entry 1); not reported 3 (`n.r.`, entries 10, 24, 40); not determined 1 (`n.d.`, entry 39); missing cell 3 (entries 32, 34, row 52). Temperature non-numeric: `reflux` ×6 (entries 25, 29, 30, 42, 43, 44); `0-25` range ×2 (entries 39, 40); `100/120/150 (microwave)` (entries 5–9, 20–23). Time `o.n.` ×1 (entry 1). Averages are deliberately not computed.

## 5. Files in `benchmark/fixtures/nitrone-3plus2/`

| File | Content | Published? |
|---|---|---|
| `papers.json` | anonymised public index: 15 papers p01–p15 with labels, entry labels, source rows, `sourceAvailable: false`; no DOI/title/journal/year | **yes** |
| `gold-seed.json` | 47 experiments, `status: candidate_gold`, `sourceVerified: false`; conditions, per-product yields with qualifiers, dr where present, unnumbered row 52, column mapping, parse rules, missing-field list, coverage | no — local-only |
| `split.json` | 5 dev / 10 release by paper, seed `20261130` | **yes** (split only; the tier manifests are local-only) |
| `paper-p05.review-package.json` | **public demo**: the first 6 of p05's curated entries — **6 experiments, 6 outcomes, 6 seed-row evidence anchors** (entries 10–15, rows 13–18), statuses `imported`/`machine`. The full p05 package had 14 entries / 14 anchors (measured on the local corpus). | **yes** |

## 6. What is real vs missing — read this before trusting evidence

Real: every condition, yield string, SMILES, DOI string and entry label above is copied verbatim, including typos (`NaCO3`, `Na2s2O4`).

Missing locally: **no paper PDFs and no SI files exist in the Phobol workspace.** A recursive search finds exactly one PDF (`Phobol研究和行文思路.pdf`, the research-ideas document, not a cited paper) and one `.docx` of the same name. Therefore page numbers, verbatim quotes, SI tables, yield basis (isolated/NMR/crude), compound names, paper titles/journals/years and stereochemistry assignments are **absent** and recorded as `null` / `missingFields` — never guessed. `papers.json.sourceAvailable` is `false` for all 15 papers.

The **public demo** `paper-p05.review-package.json` therefore carries **6 `table` evidence entries, one
per published experiment row**, with real seed-row anchors: `anchor = {sourcePath, sheet:"Sheet1", row,
entry}` (rows 13–18, entries 10–15, each cross-checked cell-by-cell against the workbook), `text` = the
verbatim cell dump of that row, and `checksum` = the workbook SHA-256. `experiment.evidenceRefs` and
`outcome.evidenceRefs` point at them. The package carries a package-target `SEED_ROW_ANCHOR` flag
(severity `warning`) plus `MISSING_EVIDENCE` only for fields the row genuinely does not record
(page-level anchor/quote, `dr`, yield basis, SI). Coverage states that 6 of 14 curated entries are
published. The full local-corpus p05 package had 14 evidence entries (rows 13–26, entries 10–23;
measured on the local corpus). The workbench must label these anchors **"seed row"** (provenance
evidence), not page-level proof, until the 15 PDFs/SIs are attached.

The earlier `anchor.page`-required conflict is **resolved in the updated contract**: `page` is optional, `sheet`/`row`/`cell` locators were added, and `anyOf` accepts `page`/`sourcePath`/`entry`/`sheet`, with `README.md` requiring page-less anchors to carry `SEED_ROW_ANCHOR`.

## 7. Split rationale (seed `20261130`)

p05 is reserved to dev because it is the workbench demo package; the remaining 14 papers are ranked by `sha256("<seed>:<paperId>")` and the 4 lowest join p05 in dev. Dev (5): p03, p05, p08, p10, p15 — 18 experiments. Release (10): p01, p02, p04, p06, p07, p09, p11, p12, p13, p14 — 29 experiments. Release papers must never be used for tool/prompt/skill generation or for debugging extraction logic; they exist only to measure generalisation.

## 8. Validation

Run from the repo root (`<python>` has jsonschema; pandas is broken there, openpyxl works):

```powershell
<python> -c "import json,jsonschema,pathlib; r=pathlib.Path('.'); pkg=json.loads((r/'benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json').read_text(encoding='utf-8')); sch=json.loads((r/'contracts/review-package.schema.json').read_text(encoding='utf-8')); jsonschema.validate(pkg,sch); print('review-package valid:',len(pkg['experiments']),'experiments /',len(pkg['outcomes']),'outcomes /',len(pkg['evidence']),'evidence')"
```

Result on the **published demo**: `review-package valid: 6 experiments / 6 outcomes / 6 evidence`
(draft 2020-12, jsonschema 4.x); a follow-up check confirmed the 6 anchors' rows 13–18 / entries 10–15
match the workbook cells and that all `evidenceRefs` resolve. On the **local corpus** the same check
measured `14 experiments / 14 outcomes / 14 evidence` (rows 13–26, entries 10–23); that full package is
not published. `papers.json` (public, 15 anonymised entries) and `split.json` (public) pass the
fixture's light JSON Schemas; `gold-seed.json` (local-only) passes with the 47-entry count, label
sequence 1–47, 15 papers, disjoint 5/10 split and seed constant, and package conditions/yields were
cross-checked against it row-for-row (14/14 on the local corpus). Fixtures were produced by reading the
two workbooks with `openpyxl` (merged regions expanded, `0%` formats preserved); the generator is not
committed (outside this agent's write scope), and the Stage-1 plan appendix audit script reproduces the
§2 counts.
