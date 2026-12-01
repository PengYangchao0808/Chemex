# Lesson: condition inheritance

Observed failure classes for conditions that belong to a row, a template, or a procedure. Each entry
states the failure, its detection, the deterministic fix, and the regression check. The matching
reference is `references/reaction-association.md` and `references/textual-extraction.md`.

## 1. Blank cell filled from the row above
**Observed.** A table leaves a cell empty because the condition was not varied, and the extractor
copies the value from the previous row. The resulting package states a condition the row never
reports, and neighbour rows look artificially identical.

**Detection.** For every blank cell, search the source for a merged region, a "same as" statement, or
a footnote that actually authorises inheritance. Blank plus no statement means absent.

**Deterministic fix.** Leave the field absent with a flag (`CONDITION_NOT_REPORTED`). Only fill from a
template when the paper states one.

**Regression check.** Count how many entries share an identical value for a field. Two adjacent rows
with the same value are plausible; a block of identical values across a screen that varies one
parameter is suspicious and must be re-read.

## 2. Merged-cell spans collapsed by proximity
**Observed.** In an imported workbook, a merged DOI or condition region covers several rows. A reader
that expands merges correctly keeps the value on the owning rows; a reader that fills the nearest
non-empty cell above assigns conditions to rows that do not have them.

**Detection.** Compare the expanded value to the source's declared merge regions (`docs/DATA_NOTES.md`
documents that the corpus requires this). A value appearing on a row that is outside its declared
span is a bleed.

**Deterministic fix.** Expand only inside declared merged regions; treat a blank as blank elsewhere.
Record the span in the evidence anchor's `row`/`cell`.

**Regression check.** The number of rows carrying an inherited value must equal the number of rows in
the declared span. Any extra row fails.

## 3. General-procedure override missed
**Observed.** The SI says "General procedure A was followed, except the reaction was run at 80 °C".
The extractor applies procedure A's temperature and drops the override, so the entry contradicts the
sentence that defines it.

**Detection.** For every entry that cites a general procedure, read the entry's own sentence for
`except`, `with the following modifications`, `instead of`, or an explicit value that differs from the
procedure.

**Deterministic fix.** Inherit the procedure, then apply each stated override field by field. Anchor
the override to the entry's sentence and the inherited values to the procedure.

**Regression check.** No field inherited from a general procedure may differ from the procedure's
value unless that field has its own anchor in the entry's sentence.

## 4. Header or footnote inheritance lost
**Observed.** The unit lives in a column header (`温度（℃）`, `产率`) and the basis in a column
footnote ("isolated yields"). Dropping either makes a number unitless or a basis guessed, and
`normalize.py` is then fed a string that cannot represent what the table actually says.

**Detection.** Every parsed number must name where its unit came from: the cell, the header, or the
footnote. A parsed value with `unit_assumed_*` warnings and no header anchor is unsupported.

**Deterministic fix.** Anchor the header or footnote as evidence for the unit or basis, and keep the
`unit_assumed_*` warning visible in the package's notes or flags.

**Regression check.** For each column-level unit or basis, the package must contain at least one
anchor to the header/footnote text, and no value may carry a unit that the source never states.

## 5. Screening conditions adopted as the entry's conditions
**Observed.** A paper screens many additives and then names one set as optimal. An extractor applies
the optimal conditions to the whole series, overwriting the per-row screen.

**Detection.** If the table's rows vary a parameter, every row is its own experiment. A single
"optimal" sentence in the text is a separate reported statement, not a blanket override.

**Deterministic fix.** Keep each row's conditions as reported; record the optimum as a flagged note or
a separate template-level statement with its own anchor.

**Regression check.** In a screen, at least two rows must differ in the screened field. If every row is
identical, the extractor overwrote the screen and the table must be re-read.

## 6. Template conditions applied over an entry's own conditions
**Observed.** A template's `sharedConditions` carries a solvent and temperature. An entry reports its
own solvent. The extractor keeps the template's value because the template object was written last.

**Detection.** Field-by-field comparison of each entry against its template. Any entry value that
differs must have its own anchor.

**Deterministic fix.** Entry conditions override template conditions. The template holds only what is
stated once for the series.

**Regression check.** Resolve every experiment's conditions as template-then-entry; the resolved value
must equal the entry's reported value wherever the entry reports one.
