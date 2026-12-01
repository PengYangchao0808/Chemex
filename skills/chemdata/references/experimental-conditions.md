# Experimental conditions — units, qualifiers, and scope

**Load when** any reported temperature, time, solvent, concentration, loading, pressure, yield, `dr`,
or `ee` must become a contract `measure`, or when a reported number carries a qualifier, a range, a
basis, or a step scope.

**Load when not** the field is plain text such as a solvent name or an atmosphere; copy it verbatim
and move on.

## The measure object

Every reported quantity becomes `{"raw": <verbatim>, "value": number|null, "operator": ..., "unit": ...}`
plus `range` for a range. Rules that never bend:

- `raw` is the reported string, byte-identical, including full-width characters and typos.
- `value` is a number or null. It is never a midpoint of a range and never a qualifier.
- `operator` distinguishes `=`, `<`, `>`, `<=`, `>=`, `~`, `range`, `not_reported`.
- Canonical units only in parsed form: `°C`, `h`, `min`, `mol/L`, `%`, `equiv`, `atm`.
- A normalised measure is produced by `normalize.py`, never by mental arithmetic.

## Annotation peeling before normalisation

`normalize.py` is deliberately strict: an annotation glued to the number makes it
`unsupported_unit`, not a silent approximation. Always pass the whole cell first, and only split when
the tool rejects it:

- `10% (2 steps)` parses as-is: value 10, operator `=`, plus `scopeHint {scope: "sequence", steps: 2}`.
  Use the hint; do not re-derive the scope yourself.
- `78% isolated` parses as-is: plus `basisHint: "isolated"` and `unparsedText: "isolated"`. The basis
  is a reported fact; take it from the hint.
- `54%（2 steps）` is rejected (`unsupported_unit`) because of the full-width parentheses. Split it:
  quantity `54%`, annotation `（2 steps）`. Store the full cell in `outcome.yield.raw`, the quantity
  measure from `normalize.py yield "54%"`, and set `scope: sequence` from the annotation.
- `150 (microwave)` is rejected for the same reason. Quantity `150`, annotation `microwave`: normalise
  the number with the column header's unit (`温度（℃）` gives °C) and put `heatingMode: microwave` in
  `conditions.other`.
- Never rewrite the reported unit to make a cell parse. Peeling is recorded, not hidden: keep the full
  string in the outer `raw`, and flag the annotation (`SCOPE_ANNOTATION_PEELED`, `BASIS_ANNOTATION`,
  or `HEATING_MODE`) so a reviewer can see the split.

## Temperature

- Numeric with unit: `145 °C`, `-78 °C`, `120 ℃`. Unit variants are converted to canonical °C;
  K and °F conversions carry a warning.
- No unit but a column header names °C: acceptable, with normalisation warning `unit_assumed_celsius`;
  anchor the header as evidence for the unit.
- `rt`, `room temperature`, `ambient`: `normalize.py` applies the 25 °C convention with operator `~`
  and a `convention_room_temperature_25c` warning. Keep the verbatim token in `raw`; the convention
  must stay visible, and the paper did not measure 25 °C.
- `reflux`: no numeric value; operator `~`, value null, warning `solvent_dependent_temperature`. Do not
  substitute the solvent's boiling point unless the paper states it.
- Ranges `0-25`: operator `range`, min 0, max 25, value null. Never average to 12.5.
- `150 (microwave)`: peel the mode, then normalise the number; record the mode.
- Screening versus adopted conditions: an optimal condition stated in the text is not automatically
  the condition of every table entry. Anchor each entry to its own cell.

## Time

- `30 min`, `1.5 h`, `12 h`: canonical `min` or `h`; `d` converts to hours with a warning.
- `overnight`, `o.n.`: `normalize.py` applies the 16 h convention with operator `~` and a
  `convention_overnight_16h` warning. The reported text stays in `raw`; a duration the authors never
  specified must not look exact.
- `5 d` converts to 120 h with a warning; keep the reported `d` in `raw`.
- `until completion`, `monitored by TLC`: no value; keep `raw`, value null, and flag `TIME_UNQUANTIFIED`.

## Solvent, atmosphere, scale

- One solvent name is one string; a mixture stays one string (`THF/H2O (3:1)`) with the ratio in its
  own field. Never split a mixture into components and never invent a ratio.
- Atmosphere (`under N2`, `under argon`, `air`) is a condition string, not a reagent.
- Scale and amounts (`1.0 mmol`, `250 mg`, `5 mL`) use the `amount` command; mass and volume keep the
  reported unit because no conversion is implied.

## Concentration and loading

- `0.0025M`, `0.1 M`, `10 mM`: canonical `mol/L`, with conversions where the unit is unambiguous.
- `1.2 equiv`, `2.0 eq.`: canonical `equiv`. A per-species equivalent requires an unambiguous
  species amount pair. `BHT/DIPEA 2.0 eq.` is a mixture with one combined figure: keep the cell
  verbatim in `conditions.other.reagentsRaw` and omit parsed equivalents.
- `10 mol%` is a catalyst loading, not an equivalent. Do not put it in `equivalents`.
- A cell that mixes a reagent name and an amount with `/` or commas is parsed only when every token is
  unambiguous; otherwise keep it verbatim and flag `REAGENTS_UNPARSED`.

## Yield: qualifiers, basis, scope

- `92%` → value 92, operator `=`. `78-81%` → operator `range`, min/max, value null.
  `<10%` → value 10, operator `<`. `>95%` → operator `>`. `~80%` → operator `~`.
- `quant.`/`quantitative` → 100 with operator `~` and a convention warning; `trace` → value null,
  operator `~`, warning `trace`. These are conventions, keep them flagged.
- `n.r.` → operator `not_reported`, value null. It means the value was not reported.
- `n.d.` is a different token and `normalize.py` does not claim it: it returns `parsed: false` with an
  `unparsed` warning. Record `raw: "n.d."` with no value, and flag `OUTCOME_NOT_DETERMINED`. Never
  turn `n.d.` into 0, and never turn either token into "no reaction" unless the text says so.
- An empty yield cell is absence, not zero: no measure, `MISSING_YIELD` flag.
- Basis: `isolated`, `NMR`, `crude`, `LC-MS` when the phrase or the column footnote says so; otherwise
  `not_reported`. A basis is never inferred from a work-up description.
- Scope: `single_step` only when the text states a one-step process; `sequence` for `(2 steps)` or a
  multi-step total; `not_reported` when silent. Scope is never inferred from the size of the number.

## `dr`, `ee`, and ratios in v0.1.0

The frozen contract has no dedicated stereo-ratio field. Store a reported ratio verbatim in
`conditions.other` (`dr`, `ee`, `productRatio`) as a string and flag it. A ratio is not a yield:
never convert `dr 3:1` into percentages, never split a yield between two products using a ratio, and
never derive a single stereoisomer's structure from a ratio.

## Do / don't

| Do | Don't |
|---|---|
| Normalise with `normalize.py`, paste its `measure` | Hand-write `value` and `unit` |
| Keep the full reported cell in the outer `raw` | Overwrite `raw` with a cleaned string |
| Peel `(2 steps)` and set `sequence` | Report a sequence total as a single-step yield |
| Keep `n.r.` and `n.d.` distinct | Map both to 0 or to each other |
| Keep conventions (`rt`, `overnight`, `quant.`) flagged | Present a convention as a measured value |
| Leave an unambiguous mixture verbatim | Invent a per-species equivalent split |

## Worked micro-examples

- A cell reads `145` under a column headed `温度（℃）`: `normalize.py temperature "145"` gives value 145,
  unit °C, warning `unit_assumed_celsius`. Anchor the header as the unit's source.
- A cell reads `0-25`: operator `range`, min 0, max 25, value null. The entry was run over a range;
  do not report 12.5.
- A yield cell reads `54%（2 steps）`: reject-and-peel, measure `54%`, `scope: sequence`, full string in
  `yield.raw`.
- A reagents cell reads `BHT/DIPEA 2.0 eq.`: keep it in `conditions.other.reagentsRaw`, no parsed
  equivalents, flag `REAGENTS_UNPARSED`.
- A temperature cell reads `reflux`: value null, operator `~`, warning `solvent_dependent_temperature`.

## Escalate

`normalize.py` exits 1 (`unsupported_unit`, `missing_input`) when the reported text is outside the
grammar. Do not "fix" it by editing the string. Capture the raw text, add a `NORMALIZATION_FAILED`
flag with the tool's message, and leave the field absent for review.
