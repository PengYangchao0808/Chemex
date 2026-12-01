# Textual extraction — SI prose, names, condition phrases

**Load when** the experiment lives in running text, a general procedure, an experimental section, a
table cell, or a spreadsheet column, and the reported string has to be captured verbatim and then
interpreted.

**Load when not** the only source is a drawing or a scanned page; use `visual-extraction.md` for the
structure and return here only to read the caption text.

## The experimental paragraph is a template

Most SI paragraphs follow one shape. Read it as slots rather than as prose:

- **Charge**: `To a solution of <substrate> (1.0 mmol, 1.0 equiv) in <solvent> (5 mL) at <T>`.
- **Addition**: `<reagent> (1.2 equiv)` or `<catalyst> (5 mol%)` was added, optionally `portions`.
- **Stirring**: `the mixture was stirred at <T> for <time>`, `under <atmosphere>`.
- **Work-up**: quench, extraction, drying. Work-up is not a reaction condition; keep it in `notes`.
- **Isolation**: `purified by column chromatography` or `recrystallisation`, then
  `<product> in <yield>`.

A condition that appears in the template and is not overridden by the entry inherits. A condition
that appears in neither is absent, and must not be borrowed from an adjacent entry.

## Compound names to structures

- A systematic name is a hypothesis about a graph. Reconstruct the graph from the name, then check it
  with `chemistry.py canonicalize`, `chemistry.py formula`, and `chemistry.py mass`.
- Only accept the reconstructed structure when an independent reported value corroborates it: a
  molecular formula, an HRMS value, a characteristic NMR description, or the drawn structure. If no
  such check exists, the structure is provisional: attach `NAME_DERIVED_STRUCTURE` and set the entry
  for review.
- A trivial or shorthand name (`adduct 5`, `the nitrone`) carries no graph. Never expand it from
  chemical intuition; look for the drawn structure or the SI heading that defines it.
- Homolog series written as `3a–3f` with one description: each member needs its own structure from
  the scheme or the name list, not a guess from the neighbour.

## The condition phrase grammar

Capture the whole phrase first, then split it. `normalize.py <kind> "<phrase>"` owns the split.

- Temperature: `rt`, `room temperature`, `ambient`, `reflux` (no number), `0 °C`, `-78 °C`,
  `0-25 °C` (a range, not a midpoint), `120 °C`, `150 (microwave)` (a number plus a mode).
  `reflux` has no value: keep `raw` and operator `not_reported` unless the paper states a temperature.
- Time: `30 min`, `1.5 h`, `12 h`, `overnight`, `o.n.`, `5 d`. `overnight`/`o.n.` is not a number;
  `normalize.py` keeps it as reported and flags `time_convention`, so do not convert it silently.
  `d` converts to hours with a warning; keep the conversion visible.
- Amount: `1.2 equiv`, `2.0 eq.`, `10 mol%`, `1.05 equivalents`. `mol%` describes a catalyst loading,
  not an equivalent; do not merge the two fields.
- Concentration: `0.1 M`, `0.0025M`, `10 mM`. The parsed unit is canonical `mol/L`.
- Solvent: a single name stays one string, mixtures stay one string (`THF/H2O (3:1)`), and the ratio
  is a separate field. Do not invent component ratios.
- Atmosphere: `under N2`, `under argon`, `air`. This is a condition, not a reagent.
- Pressure: `1 atm`, `50 psi`, `2 bar`. Keep the reported unit in `raw`; normalisation converts.

## Yield phrases and their traps

- `78%`, `78-81%`, `<10%`, `>95%`, `~80%`, `quant.`, `trace`: each has a distinct `operator`.
  `<10%` is value 10 with operator `<`; a range is a `range` with min/max, never a midpoint.
- `in 54% (2 steps)` or `54%（2 steps）`: the value is a multi-step total. The scope is `sequence`,
  and the per-step attributions are unknown. Never assign that total to one step.
- `n.r.` and `n.d.` are both absent values, but they are not synonyms: `n.r.` means the value was not
  reported, `n.d.` means it was not determined. Keep the reported string; use `not_reported` with the
  original token, and disambiguate "not reported" versus "no reaction" only when the text says so.
- `isolated yield`, `crude yield`, `NMR yield`, `LC-MS yield`: the basis is a reported fact. Set
  `yield.basis` from the phrase; if the phrase is silent, `basis` is `not_reported`.
- A yield written as `0.41` in a spreadsheet cell with a `0%` display format is `41%`. The displayed
  string is `raw`; the stored number is provenance, not a value to publish.

## General procedures and inheritance

- `A general procedure A was followed` inherits procedure A's conditions. `General procedure A with
  the following modifications` inherits everything except the listed overrides.
- A table with a shared header row and a "conditions" footnote inherits the footnote, not the row above.
- A second entry that repeats a solvent name because the column was merged in the source is still
  inherited, not copied: recover merge spans from the source file, never by proximity (`docs/DATA_NOTES.md`).
- When in doubt, record the condition on the experiment where it is written and add a
  `SHARED_CONDITIONS_FROM_TEMPLATE` note rather than silently duplicating it.

## Worked micro-examples

- `The reaction was stirred at 150 °C for 10 h.` gives temperature `150` `=`, time `10` `h`, and no
  solvent: solvent is absent, not "the previous entry's".
- `yield: 54%（2 steps）` gives measure value 54, operator `=`, unit `%`, `scope: sequence`, and the
  verbatim string `54%（2 steps）` in both `raw` and the yield annotation.
- `yield: <10%` gives value 10, operator `<`; the qualifier is the whole point of the entry.
- `yield: n.r.` gives `operator: not_reported`, `value: null`, and a flag on that outcome.
- `o.n.` in a time cell is kept verbatim with a warning; it is not `0 h` and not `overnight`.
- `NaCO3` and `Na2s2O4` are kept exactly as written in the workbook: transcribed typos are evidence,
  not something to correct silently.

## Do / don't

| Do | Don't |
|---|---|
| Keep the full reported phrase in `raw` | Rewrite `rt` as `25 °C` |
| Parse every quantity with `normalize.py` | Convert `overnight` into a number |
| Keep a merged-cell condition on its owner | Fill a blank cell from the row above |
| Note a name-derived structure as provisional | Trust a reconstructed name without a check |
| Split a total from its `(n steps)` annotation | Attribute a sequence yield to one step |
| Preserve `n.r.` versus `n.d.` versus "no reaction" | Treat all three as the same absence |

## Escalate

Missing SI, a procedure referenced but absent, or a condition that contradicts the table: create the
flag, set the affected experiment to `needs_review`, and keep the text you do have. Never complete a
sentence from chemical plausibility.
