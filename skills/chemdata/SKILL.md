---
name: chemdata
description: Use when the job is to turn a chemistry paper, supporting information, scheme, figure, table, or an imported spreadsheet into one schema-valid ChemData ReviewPackage, or to audit, repair, or review such a package. That means locating the reported reaction conditions and yields, associating entries across schemes/tables/SI, validating and canonicalising structures and units with the local RDKit-backed tools, and grounding every key field in an evidence anchor. Also use for substrate/R-group template reconstruction, yield-qualifier and step-scope disambiguation, and evidence-gap triage. Do NOT use for mechanism, activated-species, transition-state, kinetic, or reaction-pathway inference (that belongs to the RPH layer); do NOT use for retrosynthesis planning, catalyst design, or predicting unreported results; do NOT use for writing or styling the paper itself; and do NOT use when the task is only to read a DOI, a title, or a bibliography entry.
version: 0.1.6
whenToUse: A paper, SI, figure set, table, or spreadsheet must become a ReviewPackage (or an existing package must be reviewed or repaired) under the frozen v0.1.0 contract.
allowed-tools: read, grep, glob, write, edit, pwsh
---

# ChemData extraction skill (v0.1.6)

## Mission

Convert one paper's reported chemistry into exactly one `ReviewPackage` that validates against
`schemas/review-package.schema.json`. Store literature facts only: what the authors wrote, measured,
drew, or tabulated. Never add mechanism, an activated species, a catalytic cycle, or a rationalisation;
if a field was not reported, record absence with a flag instead of filling the gap.

The contract is frozen at `schemaVersion` `0.1.0`. Human confirmation, rejection and editing happen
ONLY in the Review Workbench; the agent emits machine/imported records and never confirms, rejects or
approves. Success has two halves and both are required: the package is schema-valid, and every
confirmed key field is traceable to an anchor a human reviewer can open and re-read.

## Five principles: Discover, Retrieve, Resolve, Reconstruct, Verify

1. **Discover.** Hash and classify every source (`document.py sha256`, `document.py inspect`). For
   each PDF, build the Chemical Document Index ONCE (`document.py index-build`) and keep it beside
   the run. From then on, every "where is compound 3a / which scheme / which page" question is a
   bounded lookup (`index-lookup`, `index-section`, `index-coverage`), not another whole-PDF read.
   One index per source hash; rebuild only when the source changes.
2. **Retrieve.** Ask the index for the few pages, captions, tables and procedure paragraphs you
   need, then read only those: `document.py text` for the text layer, `render-page` at 150 dpi plus
   `crop` for a drawing. Capture `sourcePage` and a minimal verbatim quote while reading; a pointer
   you did not read is not evidence. Batch deterministic lookups instead of one call per item.
3. **Resolve.** Every structure comes from a deterministic tool: `chemistry.py validate` then
   `chemistry.py canonicalize`; names through `name2structure.py`; R-groups through `rgroup.py`;
   template expansion through `reconstruct.py`; OCSR through `ocsr.py` only when a provider is
   configured; `render.py` for the visual self-check. Transcribe by hand only when no tool can
   produce the structure, and flag that. Rules: `references/visual-extraction.md`,
   `references/textual-extraction.md`.
4. **Reconstruct.** One template per Markush or scope scheme; label dummies exactly as printed;
   assemble every concrete example in one `reconstruct.py assemble-batch` call and use the tool
   output verbatim. Check that every consumed molecule whose atoms reach the product is in
   `reactants`, not only in condition text. See `references/rgroup-reconstruction.md`.
5. **Verify.** Run `evidence.py verify` for every cited page/quote, count drawn arrows and table rows
   against emitted entries, render each product and compare it with the drawing, and normalize every
   measure through `normalize.py` before emitting. This is also the completeness gate: count every
   drawn transformation and every consumed reagent, because a verified answer beats a longer
   unverified one. Spend extra model effort ONLY on missing evidence, a source conflict, or an
   ambiguity the tools cannot resolve; otherwise the deterministic path is the answer.

## Typical strategy per paper type

| Paper type | Dominant strategy | Start with | Extra model work only when |
|---|---|---|---|
| Single-step synthesis, one clean scheme | Read the scheme once, transcribe drawn structures, conditions beside the arrow | index-build → scheme section/caption → crop → `chemistry.py validate` | a drawing is ambiguous or a reagent is written only as a name |
| Large substrate scope / scope table | One template, enumerate every row, assemble in batch | index-lookup for the table page → `reconstruct.py assemble-batch` → per-row anchors | an R-group is unreadable or two rows conflict |
| Multi-step natural product / total synthesis | Build the step graph first, then extract per step; inherit only a stated general procedure | index-section for the scheme sequence → map steps → extract in reading order | step order is implicit, or a cited procedure is absent (`SOURCE_MISSING`) |
| Condition-screening tables | Extract the table as measured facts; never adopt a screening optimum as the reported protocol | index-lookup for the table page → `normalize.py` on each cell → keep every candidate | the table mixes screening and optimal conditions (`CONDITION_SCOPE_AMBIGUOUS`) |
| Complex stereochemical cycloaddition | Read the drawing carefully once, then verify stereo deterministically | crop the scheme → `chemistry.py stereo-audit` → `render.py molecule` | stereo cannot be parsed or is drawn ambiguously (`STEREO_UNRESOLVED`) |

## On-demand references (load only when the situation matches)

| Situation | Load |
|---|---|
| Locating evidence in a long PDF, or the same PDF would be read twice | `references/document-index.md` |
| Reading schemes, figures, wedges/dashes, Markush, OCSR | `references/visual-extraction.md` |
| Reading SI prose, compound names, equivalents, general procedures | `references/textual-extraction.md` |
| Linking entry ↔ scheme ↔ table ↔ SI, condition inheritance | `references/reaction-association.md` |
| Shared scaffold, R-group peel/fill, template assembly | `references/rgroup-reconstruction.md` |
| Whole-paper corpus, dense scope figure, cross-page compound identity | `lessons/corpus-extraction.md` |
| Wedges, dashes, E/Z, molblock conversion, R-group expansion stereo | `references/stereo-audit.md` |
| Units, qualifiers, ranges, yield basis, step scope, `n.r.`/`n.d.` | `references/experimental-conditions.md` |
| Building anchors, quote minimality, bbox, conflicts | `references/evidence-grounding.md` |
| Domain expectations for nitrone 1,3-dipolar cycloadditions | `references/nitrone-3plus2.md` |
| Before emitting: minimal valid package shape and the seven shape traps | `references/package-skeleton.md` |
| Observed stereo, inheritance, qualifier failures | `lessons/stereochemistry.md`, `lessons/condition-inheritance.md`, `lessons/extraction-errors.md` |
| First live run: JSON shape/transport failures before chemistry | `lessons/contract-shape.md` |
| Entry-label alignment (`Example 194` vs `194`) | `lessons/entry-labels.md` |

## Deterministic tools (use a tool whenever a deterministic answer exists)

The tools live in `scripts/`; `scripts/README.md` is their CLI contract. Each prints one JSON object
and uses the closed error set `invalid_smiles`, `cannot_map`, `provider_not_configured`,
`unsupported_unit`, `missing_input`, `internal_error`. Expensive deterministic results are
content-addressed and reused automatically; `cache.py` only exposes statistics and cleanup.

- `document.py` — `pages`, `text`, `search`, `sha256`, `inspect`, `render-page`, `crop`, `index-build`, `index-lookup`, `index-section`, `index-coverage`. Capability is detected, never assumed; it never claims OCR.
- `chemistry.py` — `validate`, `canonicalize`, `formula`, `mass`, `inchi`, `reaction-canonicalize`, `reaction-check`, `same-structure`, `substructure`, `mcs`, `molblock-to-smiles`, `smiles-to-molblock`, `stereo-audit`, `stereo-diff`.
- `normalize.py` — `temperature`, `time`, `yield`, `pressure`, `concentration`, `equivalents`, `amount`, `scan-text`, `batch`. Pass the whole reported cell first, keep the raw string verbatim, and never hand-convert a unit or qualifier.
- `render.py` — `molecule`, `reaction`: deterministic SVG self-check; unmapped reaction atoms are marked, so a mismatch is visible.
- `ocsr.py` — `detect`, `detect-batch`, `crop-region`; network recognition only when an endpoint is configured, otherwise fail and flag, never guess.
- `rgroup.py` — `expand`, `reverse-rgroup`, `detect-dummies`, `reverse-assemble` (acyclic bonds only), plus assemble/decompose helpers.
- `reconstruct.py` — `assemble`, `assemble-batch`, `check`, `derive`, `stats`.
- `name2structure.py` — `resolve`, `batch`, `compare` (OPSIN; no Java gives the provider-not-configured error).
- `registry.py` — `add-compound`, `lookup`, `add-reaction`, `conflicts`, `stats`, `export`, `build`: one chemical-entity registry per paper.
- `evidence.py` — `verify`, `record`, `list`, `audit`, `semantic-audit`: page-text quote verification.
- `docindex.py` — `build`, `lookup`, `section`, `coverage`: the index itself, usually reached through document.py index-*.

Write a throwaway script only for mechanical work the tools do not cover, and such a script must not
decide chemistry. Never substitute a model estimate for `normalize.py`, `chemistry.py validate`, or
`rgroup.py`.

## Frozen contract, evidence and human review

- Emit exactly one JSON object that validates against the frozen contract copy
  `schemas/review-package.schema.json`; no prose around it when the contract is requested. Walk the
  shape in `references/package-skeleton.md` before emitting.
- The Review Workbench is the only place a human confirms, rejects or edits. The agent writes
  machine/imported records and flags; it never confirms, rejects or approves anything.
- Every confirmed key field needs an anchor: a `page` (with optional normalised `bbox`) plus a
  minimal verbatim `quote`, or a structured locator (`sourcePath` + `sheet`/`row`/`cell`/`entry`).
  Workbook and SI-row locators are `SEED_ROW_ANCHOR` provenance, not page-level proof. Never invent a page,
  DOI, title, year, bbox or quote; absence is recorded as `coverage: skipped`, a nullable field or an
  explicit `not_reported`, never implied.
- One anchor may serve several fields only when the same minimal quote contains them all. Ids are
  unique and stable (`tpl_*`, `exp_*`, `out_*`, `ev_*`, `flag_*`). Put human-facing uncertainty in
  `flags[].message` with the flag's `target`, and never let a flag replace an anchor.
- `provenance` records `modelId`, `skillVersion`, `toolVersions`, `generatedToolRefs` and
  `createdAt`; `schemaVersion` stays `0.1.0`.

## Stop and flag (no guessing)

Set `needs_review` and emit the flag code instead of inventing a value:

| Code | When |
|---|---|
| `EXTRACTION_UNREADABLE` | figure or scheme unreadable, or cropped through a bond |
| `SOURCE_CONFLICT` | text and figure disagree; record both and choose nothing silently |
| `STEREO_UNRESOLVED` | stereo cannot be parsed or is drawn ambiguously |
| `SCOPE_AMBIGUOUS` | yield or step scope is ambiguous; keep the exact reported text |
| `SOURCE_MISSING` | a cited SI or methods section is absent from the source set |
| `STRUCTURE_UNDERDETERMINED` | a structure could only be completed by inventing atoms or reagents |
| `CONDITION_SCOPE_AMBIGUOUS` | screening versus adopted protocol cannot be separated |

If the task asks for mechanism, selectivity origin, catalyst design or other out-of-scope inference,
say so and stop: that work belongs to the RPH layer, not to extraction.

## Degraded environments

This skill must work with no internet and no OCR provider. If a capability reports
`provider_not_configured`, name the missing capability, downgrade `coverage` to `skipped`, and
continue with what is readable. With no OCSR endpoint, leave the structure absent and flag the entry.
A PDF that cannot be rasterised still has its text layer and `render.py` SVGs, which run offline.
State unavailable capabilities explicitly instead of silently producing a thinner package.

## Upstream methods

The workflow discipline here is original prose written for ChemData. Where it follows an idea from
another project, the method is described by RxnMiner (no license: idea only, no text or code) or by
ReactionSeek (MIT: algorithm only). No upstream source text, prompt, or code is reproduced here.
