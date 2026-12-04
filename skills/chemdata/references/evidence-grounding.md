# Evidence grounding — anchors, quotes, conflicts

**Load when** a field must be proven to a human reviewer, an anchor has to be built from a PDF page,
a table cell, or a spreadsheet row, or two sources disagree about the same fact.

**Load when not** the field is explicitly absent and no source claims otherwise; then record absence
and move on.

## What an anchor is for

An anchor answers one question: "where exactly can a reviewer go and read this?" It is not a summary
of the paper and not a confidence score. Two anchor shapes are valid in v0.1.0:

1. **Page anchor** (preferred when a PDF exists): `anchor.page` (1-based page index as reported by
   `document.py pages`) plus optional `anchor.bbox`, and a `quote` copied verbatim from that page.
2. **Structured locator** (only when the source is a spreadsheet, a flat text file, or an unpaginated
   SI dump): `sourcePath` plus `sheet`/`row`/`cell` or `entry`. Such an anchor is provenance, not
   page-level proof, and the package must carry a `SEED_ROW_ANCHOR` flag saying so.

Never mix the two: a page number without a real PDF, or a spreadsheet row pretending to be a page, is
a fabricated anchor. When no anchor can be built, the field is `not_reported` with a flag.

## Quote minimality

- Quote the smallest fragment that still proves the field: usually one sentence or one table cell,
  not the whole paragraph.
- Keep it verbatim in the source language, including Chinese column headers and typos. A quote is
  evidence, not a translation exercise.
- Include just enough context to be unambiguous (`entry 5`, the compound number, the condition that
  distinguishes two adjacent rows). A quote that could belong to three rows proves nothing.
- Never paraphrase, never join two non-adjacent sentences with ellipses to manufacture a claim, and
  never quote from memory. If you cannot copy it from the source, you cannot cite it.
- One anchor may serve several fields when the same minimal fragment contains them all; otherwise
  split, so each field points at the sentence that actually supports it.

## Bounding boxes

- `bbox` is `[x0, y0, x1, y1]` normalised to 0..1 of the page width and height, origin top-left.
- Derive it from a real page raster or from a real text-extraction box. Never estimate it from a
  remembered layout.
- A bbox crops the quote plus a margin. It must not cut through atoms or labels.
- If the page has been rotated, rasterise with rotation applied before computing coordinates.
- When in doubt, omit the bbox and keep the page and quote: a missing bbox costs nothing, a wrong one
  misleads every reviewer who looks at it.

## Table-cell and seed-row anchors

- For a spreadsheet cell, use `anchor.sheet` + `anchor.row` (+ `anchor.cell`) and put the verbatim
  cell dump in `evidence.text` (for example `F13="1,2-Dichlorobenzene" | J13=0.4`).
- Put the source file's SHA-256 in `evidence.checksum`, exactly as `document.py sha256` returns it.
  The hash is what makes a row anchor auditable after the file moves.
- The row number is the file's row number, and the entry label is the paper's label. They are
  different identifiers and must never substitute for each other.
- A seed-row anchor supports conditions that the row records and nothing else. It cannot support a
  page, a quote, a figure, a stereo assignment, a yield basis, or the SI. Those become flags.

## Conflict resolution

- Two sources, same fact, different value (table says 78%, SI says 81%; figure says `dr 3:1`, text
  says `dr 4:1`): create both anchors, keep both values, raise `SOURCE_CONFLICT` with the field and
  both strings, and set the affected record to `needs_review`. Do not average, do not choose.
- Text versus figure for a structure: record the structures that are actually drawn or written. If
  they differ, keep the drawing as the structure anchor and flag the discrepancy; the missing
  structure stays absent rather than guessed.
- Same source, different sections (abstract versus experimental): the experimental section is the more
  precise record, but the conflict is still reported. Never silently prefer the abstract's rounded
  number.
- A contradiction that the paper itself explains ("the yield was later corrected") is not a conflict:
  cite the corrected statement and note the earlier one in `notes`.

## The audit trail

Leave enough structure that a second agent can re-check without the PDFs:

- Every `experiment` and `outcome` has at least one resolving `evidenceRefs` id.
- `evidence` ids are unique (`ev_*`) and are reused only for the same locator and the same text.
- `coverage` names every source processed, skipped, or failed. A skipped PDF is a recorded fact, not
  an omission.
- Flags carry a `target` so the reviewer knows which record they concern.
- `provenance` records the model, this skill's version, tool versions, and the generated tool outputs
  used, so the extraction is reproducible rather than remembered.

## Worked micro-examples

- Seed-row anchor: `{"sourcePath": "...[3+2]dataset-20261130.xlsx", "sheet": "Sheet1", "row": 22,
  "entry": "19"}`, `text` = the verbatim row dump, `checksum` = the workbook SHA-256, plus a package
  `SEED_ROW_ANCHOR` flag. This is provenance; it does not prove page 7 of the paper says anything.
- Page anchor: `page: 4`, `bbox: [0.42, 0.18, 0.91, 0.26]`, `quote: "stirred at 150 °C for 10 h"`.
  The bbox covers the sentence, and the quote is copied character for character.
- Conflicting yield: table anchor with `"78%"` and SI anchor with `"81%"`, both kept, one
  `SOURCE_CONFLICT` flag on the outcome, status `needs_review`.

## Do / don't

| Do | Don't |
|---|---|
| Copy the quote character for character | Reconstruct a sentence from memory |
| Use the PDF page index `document.py` reports | Invent a page number from a citation |
| Omit an uncertain bbox | Estimate a bbox from the text layout |
| Hash imported files with `document.py sha256` | Trust a path after the file changes |
| Keep both values when sources conflict | Pick the one that looks more precise |
| Flag seed-row anchors as provenance | Present a workbook row as page-level proof |

## Escalate

If a key field has no source at all, if a quote cannot be located again on the cited page, or if a
conflict changes the interpretation of the entry: raise the flag, set `needs_review`, and leave the
value absent. An honest gap is reviewable; a confident invention is not.

## Mechanical quote verification (V0.1.5)

For a document/corpus task, verify each page+quote pair with `evidence.py verify --pdf <paper.pdf> --page N --quote "..."` before emitting. `supported: false` means the quote is not on that page: replace it with the real sentence, or drop the reaction. A `partial` match (ratio >= 0.85) still needs a human-visible flag; never store a paraphrased quote as verbatim evidence.
