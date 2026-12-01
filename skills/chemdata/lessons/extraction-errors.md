# Lesson: extraction errors

Observed failure classes for reported values, taken from the nitrone-3plus2 corpus. Each entry gives
what fails, how to detect it, the deterministic fix, and the regression check. The matching reference
is `references/experimental-conditions.md`.

## 1. Qualifier loss: `<10%` becomes `10%`
**Failure.** Entry 8 reports `<10%`; capturing the number alone publishes an exact 10%, turning an
upper bound into a measurement.
**Detect.** The reported string has `<`, `>`, `<=`, `>=`, `~`, `ca.`, or a range dash, while the parsed
`operator` is `=` or missing.
**Fix.** Re-run `normalize.py yield "<10%"`: value 10, operator `<`, verbatim `raw`. A bound is never
an exact value.
**Check.** `raw` contains a comparison symbol ⇒ `operator` is that symbol and `value` is the bound.

## 2. Step-scope loss: `54%（2 steps）` becomes a single-step 54%
**Failure.** Entry 1 reports a two-step total; peeling the annotation and forgetting it attributes the
sequence yield to the cycloaddition step.
**Detect.** A parenthetical step count (`(2 steps)`, `（2 steps）`) or an SI sequence while `scope` is
`single_step` or absent.
**Fix.** Keep the full cell in `outcome.yield.raw`, normalise the numeric part, set `scope: sequence`,
and flag `SCOPE_ANNOTATION_PEELED`.
**Check.** Every annotated total is `scope: sequence`; no single-step outcome's `raw` holds a step count.

## 3. `n.r.`, `n.d.`, "no reaction", and an empty cell collapsed together
**Failure.** The corpus uses `n.r.` (not reported), `n.d.` (not determined), and empty cells; mapping
them all to zero or to each other invents a yield.
**Detect.** An outcome with `value: 0`, or a `not_reported` operator whose `raw` no longer matches the
reported token.
**Fix.** `n.r.` → `not_reported`, value null. `n.d.` is outside the grammar: `raw: "n.d."`, no value,
flag `OUTCOME_NOT_DETERMINED`. Empty cell → no measure, `MISSING_YIELD`. "No reaction" needs its own
sentence.
**Check.** No value 0 unless `0%` is reported; the token set in the package equals the source's.

## 4. Convention presented as a measurement
**Failure.** `o.n.` becomes exactly 16 h, `rt` exactly 25 °C, `quant.` exactly 100%, with the
convention warning discarded.
**Detect.** A measure whose `raw` is a convention word but whose operator is `=` and whose warnings are
gone.
**Fix.** Keep the tool's operator `~` and warnings (`convention_overnight_16h`,
`convention_room_temperature_25c`, `convention_quantitative_as_100`), and keep the word in `raw`.
**Check.** A non-numeric `raw` never carries `operator: "="`; convention tokens keep their warning.

## 5. `reflux` given an invented temperature
**Failure.** `reflux` is replaced by a solvent boiling point or a round number, so a solvent-dependent
condition looks measured.
**Detect.** Temperature `raw` is `reflux` but `value` is a number.
**Fix.** `normalize.py temperature "reflux"` gives value null, operator `~`, warning
`solvent_dependent_temperature`; store that and record the solvent separately.
**Check.** Wherever `raw` is `reflux`, `value` is null.

## 6. Mixture split into per-species equivalents
**Failure.** `BHT/DIPEA 2.0 eq.` becomes two species at 2.0 equivalents each, tripling the reported
amount and inventing a composition.
**Detect.** More parsed `equivalents` entries than the cell names species, or a combined figure copied
to each.
**Fix.** Keep the cell verbatim in `conditions.other.reagentsRaw`, omit parsed equivalents, flag
`REAGENTS_UNPARSED`.
**Check.** Parsed equivalents never exceed the written figures, and a `reagentsRaw` cell has no parsed
amount.

## 7. Spreadsheet display value mistaken for the stored number
**Failure.** A `产率` cell stores 0.41 with a `0%` format and displays `41%`; reading the stored number
publishes 0.41%.
**Detect.** A yield below 1 in a percentage-formatted column, or a display/stored mismatch.
**Fix.** Publish the displayed string as `raw`, the percent as `value`, and keep the stored fraction in
the evidence text only.
**Check.** `value` equals the displayed percentage; the stored fraction appears nowhere as a yield.

## 8. Typos "corrected" during transcription
**Failure.** `NaCO3` and `Na2s2O4` are silently rewritten as `Na2CO3` and `Na2S2O4`.
**Detect.** A package string differs from the source cell with no recorded correction.
**Fix.** Keep the reported spelling in `raw` and `species.name`; if the ambiguity matters, flag
`REPORTED_SPELLING` with the interpretation. Never edit source text.
**Check.** Round-trip every `raw` against its source cell; a mismatch requires a flag.

## 9. Unnumbered row discarded
**Failure.** A row has substrate, product, and conditions but no entry number and no DOI; an extractor
drops it and the corpus silently loses an experiment.
**Detect.** Source data rows represented by no record and listed nowhere as skipped.
**Fix.** Do not invent an entry label or a paperId. Record it as unassigned with `NO_ENTRY_LABEL` and a
`coverage` note, for a reviewer to place.
**Check.** Every source data row is either represented or listed in `coverage` with a reason.
