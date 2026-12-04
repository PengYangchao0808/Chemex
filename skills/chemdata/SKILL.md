---
name: chemdata
description: Use when the job is to turn a chemistry paper, supporting information, scheme, figure, table, or an imported spreadsheet into one schema-valid ChemData ReviewPackage, or to audit, repair, or review such a package. That means locating the reported reaction conditions and yields, associating entries across schemes/tables/SI, validating and canonicalising structures and units with the local RDKit-backed tools, and grounding every key field in an evidence anchor. Also use for substrate/R-group template reconstruction, yield-qualifier and step-scope disambiguation, and evidence-gap triage. Do NOT use for mechanism, activated-species, transition-state, kinetic, or reaction-pathway inference (that belongs to the RPH layer); do NOT use for retrosynthesis planning, catalyst design, or predicting unreported results; do NOT use for writing or styling the paper itself; and do NOT use when the task is only to read a DOI, a title, or a bibliography entry.
version: 0.1.3
whenToUse: A paper, SI, figure set, table, or spreadsheet must become a ReviewPackage (or an existing package must be reviewed or repaired) under the frozen v0.1.0 contract.
allowed-tools: read, grep, glob, write, edit, pwsh
---

# ChemData extraction skill (v0.1.0)

## Mission

Convert one paper's reported chemistry into exactly one `ReviewPackage` that validates against
`schemas/review-package.schema.json`. Store literature facts only: what the authors wrote, measured,
drew, or tabulated. Never add mechanism, an activated species, a catalytic cycle, or a rationalisation.
If a field was not reported, record absence with a flag; do not fill the gap.

Success has two halves and both are mandatory: (a) the package is complete and schema-valid,
(b) every confirmed key field is traceable to an anchor a human reviewer can open and re-read.

## Decision procedure

Work through these steps in order, but branch at 2, 4, 7 and 9 rather than forcing one pipeline.
Do not skip step 10. If step 9 finds a hard stop, stop extracting and emit the flag.

1. **Inventory sources.** Hash every input with `document.py sha256`. Classify as pdf, si, figure,
   table, or text. Record a `coverage` entry for each source immediately, including `skipped`.
2. **Choose the dominant path.** Run `document.py inspect` and `document.py text` on any PDF.
   `inspect` reports per-page character counts and likely-scanned pages: that is the signal for this
   branch. If a usable text layer exists, the text path dominates for prose and tables, and figures
   are cross-checks. If there is no text layer, or the source is an image-only scan, the visual path
   dominates and every structure needs a rendered self-check. If the input is an imported workbook,
   the seed-row path dominates: the workbook rows are provenance, never page-level proof.
   Mixed sources: extract prose and tables from text, structures from figures, then reconcile at 9.
3. **Build the entry map.** One `experiment` per reported reaction, keyed to its entry label
   (`Table 1 entry 5`, `3a`, `compound 7`). Decide the shared scaffold or `template`, and record
   which entries inherit and which override conditions. See `references/reaction-association.md`.
4. **Extract structures.** From schemes and figures per `references/visual-extraction.md`, or from
   compound names/prose per `references/textual-extraction.md`. Every structure must pass
   `chemistry.py validate`, then `chemistry.py canonicalize`, before it is accepted. If the structure
   cannot be read without inventing atoms, stop and flag it. When a compound is named but not
   drawn, resolve the name with `name2structure.py` and keep the drawing when the two disagree.
5. **Extract conditions and yields.** Normalise with `normalize.py`
   (`temperature`, `time`, `yield`, `pressure`, `concentration`, `equivalents`, `amount`). Pass the
   whole cell first: if it parses, its `scopeHint` and `basisHint` are reported facts to use. Keep the
   reported string in `raw`; never hand-convert a unit or a qualifier. If a passage reports several
   temperatures or durations, keep every candidate as its own reported field or flag it — none may
   disappear silently.
6. **Associate outcomes.** Attach every product row to its experiment; mark `desired`, `competing`,
   `side`, or `unassigned`. Two product rows for one entry is normal; two experiments is not.
7. **Reconstruct or expand templates.** If the paper draws a Markush or R-group scheme, peel the
   scaffold with `rgroup.py reverse-rgroup` and build concrete structures with `rgroup.py expand`.
   Never use `rgroup.py reverse-assemble` to recover a ring-forming cycloaddition: it only cuts
   acyclic single bonds and will return nothing for the [3+2] case. For a scope figure with many
   enumerated examples, assemble every concrete structure in one `reconstruct.py assemble-batch`
   call and use the tool output verbatim. See `references/rgroup-reconstruction.md`.
8. **Normalise deterministically.** Populate `measure` objects solely from tool output. Keep
   `operator` and `range`; `<10%` is value 10 with operator `<`, never 10. `n.r.` is `not_reported`,
   `n.d.` is an unparsed token: neither is 0 and neither is the other. If the tool rejects a cell
   because an annotation is glued to it (`（2 steps）` in full-width parentheses, `150 (microwave)`),
   peel the annotation, normalise the numeric part, keep the full cell in the outer `raw`, and flag
   the peel. Set `yield.basis` and `yield.scope` only from the reported text; see
   `references/experimental-conditions.md`.
9. **Ground every key field.** Give each experiment and outcome an `evidenceRefs` list of anchors
   built per `references/evidence-grounding.md`. For a corpus task, run `evidence.py verify` on each
   cited page/quote before emitting; an unverifiable quote must be fixed or the reaction dropped.
10. **Self-check.** Run the checklist in this file. Render each reaction with `render.py reaction`
    and read the SVG: a rendered structure is the only accepted visual self-check.
11. **Emit one JSON object.** No prose around it when the contract is requested. Fill `provenance`.
    Before emitting, walk the shape checklist in `references/package-skeleton.md`; a package that fails
    the frozen contract is not a result.

## Which reference to load when

| Situation | Load |
|---|---|
| Reading schemes, figures, wedges/dashes, Markush, OCSR | `references/visual-extraction.md` |
| Reading SI prose, names, equivalents, "general procedure" | `references/textual-extraction.md` |
| Linking entry ↔ scheme ↔ table ↔ SI, condition inheritance | `references/reaction-association.md` |
| Shared scaffold, R-group peel/fill, template assembly | `references/rgroup-reconstruction.md` |
| Whole-paper corpus, dense scope figure, cross-page compound identity | `lessons/corpus-extraction.md` |
| Wedges, dashes, E/Z, molblock conversion, R-group expansion stereo | `references/stereo-audit.md` |
| Units, qualifiers, ranges, yield basis, step scope, `n.r.`/`n.d.` | `references/experimental-conditions.md` |
| Building anchors, quote minimality, bbox, conflicts | `references/evidence-grounding.md` |
| Domain expectations for nitrone 1,3-dipolar cycloadditions | `references/nitrone-3plus2.md` |
| **Before emitting**: the minimal valid package shape and the seven shape traps that failed real runs | `references/package-skeleton.md` |
| Observed stereo, inheritance, qualifier failures | `lessons/stereochemistry.md`, `lessons/condition-inheritance.md`, `lessons/extraction-errors.md` |
| First live run: JSON shape/transport failures before chemistry | `lessons/contract-shape.md` |
| Entry label alignment (`Example 194` vs `194`) | `lessons/entry-labels.md` |

## Tool policy

The ten deterministic tools live in `scripts/` under this skill's base directory, and
`scripts/README.md` is their CLI contract. Run them from `scripts/` with the environment's Python; each
prints one JSON object (`{"ok":true,"tool","command","data"}`) on stdout and one JSON error object on
stderr, with exit 1 for a typed failure and 2 for a bug.
The closed error-code set is `invalid_smiles`, `cannot_map`, `provider_not_configured`,
`unsupported_unit`, `missing_input`, `internal_error`.

- `document.py` — `pages`, `text`, `search`, `render-page`, `crop`, `sha256`, `inspect`. Capability is
  detected, never assumed: missing `pypdf` gives `provider_not_configured`. It never claims OCR.
- `chemistry.py` — `validate`, `canonicalize`, `reaction-check`, `same-structure`, `substructure`,
  `mcs`, `formula`, `mass`, `inchi`, `reaction-canonicalize`, molblock conversions.
- `normalize.py` — the unit and qualifier grammar. Subcommands: `temperature`, `time`, `yield`,
  `pressure`, `concentration`, `equivalents`, `amount`, plus `scan-text`/`batch` in the tool registry.
- `render.py` — `molecule`, `reaction`: deterministic SVG for the visual self-check. Atom-map notes
  are drawn, and unmapped atoms are marked with `?`, so a mismatch between the two sides of a
  reaction is visible in the rendered image.
- `ocsr.py` — `detect`, `detect-batch`, `crop-region`. Network recognition only when an endpoint is
  configured; `--dry-run` shows the request it would send. Without a provider it fails, and that
  failure must become a flag, never a guessed structure.
- `rgroup.py` — `expand`, `reverse-rgroup`, `detect-dummies`, `reverse-assemble` (acyclic bonds only).
- `reconstruct.py` / `registry.py` / `name2structure.py` / `evidence.py` — the corpus tools:
  `assemble(-batch)`/`check`/`derive` template→concrete assembly with explicit `"H"` positions;
  per-paper `add-compound`/`lookup`/`conflicts` registry; OPSIN `resolve`/`compare` (no Java →
  `provider_not_configured`); and `verify`/`record`/`audit` page-text quote verification.

Policy: use a tool whenever a deterministic answer exists. Write a throwaway script only for
mechanical work the tools do not cover, such as paginating a table, joining cells to rows, or
regenerating a report; such a script must not decide chemistry. Never substitute a model estimate
for `normalize.py`, `chemistry.py validate`, or `rgroup.py`.

## Evidence rules

- Every confirmed key field needs an anchor: a `page` (with optional normalised `bbox`) plus a
  minimal verbatim `quote`, or a structured locator (`sourcePath` + `sheet`/`row`/`cell` or `entry`).
- XLSX and SI-row locators are `SEED_ROW_ANCHOR` provenance, not page-level proof. A package built
  from them carries that flag and a `MISSING_EVIDENCE` flag for anything the row does not record.
- Never invent a page number, a DOI, a title, a journal, a year, a bbox, or a quote. Absence is
  recorded (`coverage: skipped`, nullable `meta` fields, explicit `not_reported`), never implied.
- One anchor may serve several fields only when the same minimal quote contains them all; otherwise
  split the anchors so a reviewer can see which sentence supports which field.

## Hard stops — emit the flag, set `needs_review`, do not guess

1. Figure or scheme unreadable or cropped through a bond: `EXTRACTION_UNREADABLE`.
2. Text and figure contradict each other (yield, regioisomer, stereo): record both, flag
   `SOURCE_CONFLICT`, choose nothing silently.
3. Stereo cannot be parsed or is drawn ambiguously: `STEREO_UNRESOLVED`.
4. Yield scope ambiguous: `<10%` in a one-step table versus a multi-step sequence, or a total for
   `（2 steps）`: `SCOPE_AMBIGUOUS`, with the exact reported text.
5. SI or methods section missing while the main text cites it: `SOURCE_MISSING`, coverage `skipped`.
6. A structure can only be completed by inferring unstated atoms or reagents: `STRUCTURE_UNDERDETERMINED`.
7. Scope ambiguity between reported and adopted protocol (screening versus optimal conditions):
   `CONDITION_SCOPE_AMBIGUOUS`.
8. Any doubt that the task exceeds extraction (mechanism, selectivity origin, catalyst design):
   stop and say so; that work is out of scope here.

## Self-check — 14 binary checks, all must pass before emit

1. `schemaVersion` is `0.1.0` and the object validates against the schema copy in this skill.
2. Ids are unique and stable (`tpl_*`, `exp_*`, `out_*`, `ev_*`, `flag_*`) and never reused.
3. Every experiment and outcome has at least one `evidenceRefs` id that resolves into `evidence`.
4. Every confirmed key field is anchored, or is explicitly `not_reported` with a flag.
5. No page number appears without a page in the source; no bbox without a real page.
6. Every seed-row anchor is covered by a `SEED_ROW_ANCHOR` package flag.
7. Every SMILES passed `chemistry.py validate` and is stored canonical.
8. Every measure came from `normalize.py`, and `raw` is byte-identical to the reported string.
9. Qualifiers survived: `<`, `>`, `<=`, `>=`, `~`, `range` are distinct; `n.r.` is not 0.
10. `yield.scope` is set only from text, and every `（N steps）` total is `sequence`.
11. `dr`/`ee` exist only where reported; no stereo is inferred from a dr value alone.
12. `chemistry.py reaction-check` balanced the reaction, or a flag records why it cannot.
13. `coverage` names every source, including skipped and failed ones.
14. `provenance` has `modelId`, `skillVersion` `0.1.0`, `toolVersions`, `generatedToolRefs`,
    `trajectoryRef` where available, and `createdAt`.

## Common failure modes

| Failure | Detection | Fix | Lesson |
|---|---|---|---|
| `<10%` becomes `10%` | operator is `=` with value 10 | re-run `normalize.py yield`, keep operator `<` | `lessons/extraction-errors.md` |
| `54%（2 steps）` loses scope | `scope` empty or `single_step` | set `sequence`, keep the annotation in `raw` | `lessons/extraction-errors.md` |
| `n.r.` parsed as 0 | `value: 0` on a not-reported cell | `operator: not_reported`, value null | `lessons/extraction-errors.md` |
| Conditions bleed between rows | identical solvent/time in adjacent entries | re-read each row; inheritance needs a stated `general procedure` | `lessons/condition-inheritance.md` |
| Stereo lost on dr-only entries | flat product SMILES but a dr value | keep dr, leave stereo unspecified, flag | `lessons/stereochemistry.md` |
| Shared scaffold mis-assigned | one template with wrong substituent positions | peel with `reverse-rgroup`, check the substituted atom index | `lessons/stereochemistry.md` |
| Hand-written assembled structures drift | final SMILES differs from `reconstruct.py check` output | re-run `assemble-batch`, use the tool output | `lessons/corpus-extraction.md` |
| Paraphrased/fabricated evidence quote | `evidence.py verify` returns `supported:false` | replace with the real sentence or drop the reaction | `lessons/corpus-extraction.md` |

## Output discipline

Emit exactly one JSON object and nothing else when the contract is requested. Field order does not
matter; ids do. Attach flags with `target` set to the package, experiment, outcome, or evidence they
concern. Put human-facing uncertainty in `flags[].message`, not in `notes`, and never let a flag
replace an anchor.

## Degraded environments

This skill must work with no internet and no OCR provider. If `document.py` reports
`provider_not_configured`, say which capability is missing, downgrade `coverage` to `skipped`, and
continue with whatever sources are readable. If `ocsr.py` has no endpoint, do not call the network:
record `OCSR_UNAVAILABLE`, leave the structure absent, and flag the entry for review. If a PDF cannot
be rasterised, rely on the text layer and the rendered SVGs from `render.py`, which run fully offline.
Always state which capabilities were unavailable rather than silently producing a thinner package.

## Upstream methods

The workflow discipline in this skill is original prose written for ChemData. Where it follows an idea
from another project, the method is described by RxnMiner (no license: idea only, no text or code) or
by ReactionSeek (MIT: algorithm only). No upstream source text, prompt, or code is reproduced here.
