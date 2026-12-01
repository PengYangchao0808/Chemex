# Reaction association — entry ↔ scheme ↔ table ↔ SI

**Load when** the paper reports more than one reaction, the same reaction appears in a scheme, a
table, and the SI, or you must decide which conditions and which product belong to which entry.

**Load when not** the source is a single row with all fields in one place; then normalise and ground
it directly with `experimental-conditions.md` and `evidence-grounding.md`.

## What counts as one experiment

One `experiment` is one reported transformation under one reported set of conditions, with one entry
label. Consequences:

- One scheme panel may hold several table entries: the panel's drawing supplies the scaffold, the
  table rows supply the experiments.
- One table row may report two products: that is one experiment with two `outcome` rows, not two
  experiments.
- A sequence with different conditions per step is several experiments linked by their products; a
  sequence reported only as a total yield has one experiment and one outcome with `scope: sequence`.
- An optimisation table is a set of experiments, each a real reported attempt, even when the authors
  later call one row "optimal". Never keep only the optimal row.

## Establish linkage in this order

1. **Explicit label match.** `Table 1, entry 5`, `compound 5a`, `5a` in both SI heading and scheme.
   A shared token is the strongest link; record the label verbatim in `entryLabel`.
2. **Compound-number match.** A product number (`7a`) appearing in scheme, table, and SI heading.
   Check that the numbers are not reused for different compounds in different schemes.
3. **Declared order match.** Only when no label exists. Add `ASSOCIATION_BY_ORDER` (info) so the
   reviewer knows the link is positional. Never let order-based links override a label.
4. **Structural match.** When labels are absent and order is broken, match by validated structure:
   `chemistry.py same-structure` after canonicalisation. Apply only to already-parsed structures.

## `Table 1 entry 5` semantics, precisely

- The **entry** column is the experiment identity. The table's **row index** is not the entry label:
  a header row, a spanning title row, or a footnote row shifts them apart.
- A shared conditions cell (merged in the source, or a single conditions header with footnotes)
  belongs to every entry in the span. Recover the span from the source file, never by assuming the
  nearest non-empty cell (`docs/DATA_NOTES.md` documents this for the user's workbook).
- Footnote markers (`a`, `b`, `c`) are part of the condition text. Resolve each marker to its note
  before normalising; a missing footnote is `SOURCE_MISSING`, not "no condition".
- A column titled `yield` may mix bases. Read the column footnote; if it states one basis for the
  whole column, apply it to every cell that reports a number and leave the silent cells as
  `not_reported`.

## Condition inheritance and overrides

- A template's `sharedConditions` holds conditions stated once for the whole table, for example a
  solvent or a temperature screen header. Per-entry conditions override the template, field by field.
- "Standard conditions A unless otherwise noted" means inherit A, then apply the row's deltas.
- "Same as entry 4, with ..." inherits entry 4; the inherited values must still carry an anchor to the
  entry-4 sentence or to the template statement, not a fabricated copy.
- Do not fill a blank cell from the row above or the row below. Adjacent-row borrowing is the single
  most common condition-bleed error; see `lessons/condition-inheritance.md`.
- When a condition is inherited, keep the anchor where the condition is written. Do not duplicate
  the quote into every experiment that inherits it.

## Competing products and ratios

- A product column containing two structures with two yields: two outcomes, each with its own
  yield. Roles: the paper's stated target is `desired`; the other is `competing` (same transformation)
  or `side` (different transformation). The role is only assigned when the text or the scheme
  supports it; otherwise `unassigned`.
- `1:1 mixture of regioisomers`, `dr 3:1`, `>20:1`: these are ratios, not yields. v0.1.0 has no
  dedicated ratio field, so keep the verbatim ratio in `conditions.other` (for example `dr` or
  `productRatio`) and flag it; never convert a ratio into a percentage yield and never split one
  reported yield across two products.
- A product drawn but with no yield and no statement: one outcome, `role: desired` if it is the
  stated target, yield `n.r.`. Absence of a number is information.

## Failed and excluded reactions

- A crossed arrow, "did not afford", "no reaction", "decomposition": these are reported failures.
  Record them only when the paper states them; the yield is `not_reported` and a flag carries the
  wording. Do not delete them from the package: their absence is a fact about the corpus.
- `n.r.` in a yield column is ambiguous between "not reported" and "no reaction" unless the text or
  the table's own convention disambiguates it. Keep the token, keep `not_reported`, and add a
  `YIELD_TOKEN_AMBIGUOUS` flag pointing at the entry; do not pick one meaning silently.
- Entries the authors exclude from discussion are still reported experiments and stay in the package
  with their original status. A human reviewer rejects them; the extractor does not.

## Worked micro-examples

- A paper draws the nitrone scaffold once and tabulates 14 additive/solvent screens. Result: one
  `template` with the raw scaffold, 14 experiments sharing `templateRef`, each with its own entry
  label and its own evidence anchor. This is exactly the shape of the p05 demo package.
- A table's entry column runs 10–23 while the sheet rows run 13–26. The package stores the entry
  label in `entryLabel` and the row in the evidence anchor; the two numbers never replace each other.
- A row states `DIPEA 2.0 eq.` and the next row states `BHT/DIPEA 2.0 eq.`. The second is not the
  first plus BHT: the slash expresses a mixture whose per-species amounts are one combined figure.
  Keep the cell verbatim in `conditions.other.reagentsRaw` and omit parsed equivalents.
- Two product rows exist for one entry label. Result: two outcomes under one experiment; attach the
  same evidence anchor to both only if the row's quote contains both products.

## Do / don't

| Do | Don't |
|---|---|
| Link by explicit label first | Link by visual proximity in the scan |
| Keep the entry label and the row number separate | Reuse the row number as the entry label |
| Recover merged-cell spans from the source | Copy the cell above a blank |
| Make one experiment per condition set | Split one entry into two because two products exist |
| Keep reported failures and surprises | Drop rows the authors call "unsuccessful" |
| Flag order-based links | Present an inferred link as explicit |

## Escalate

If the same label points at two different reactions, if the SI numbering and the scheme numbering
disagree, or if a table row cannot be resolved to one entry: stop associating that row, raise
`ASSOCIATION_CONFLICT`, and leave the affected entries `needs_review`. Do not break the tie by
chemical plausibility.
