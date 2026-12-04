# Visual extraction — schemes, figures, drawn tables

**Load when** a structure or a reaction has to be read from a scheme, figure, drawn table cell, or
scanned page, or when an OCSR result must be judged before it is accepted.

**Load when not** every structure is named in prose or listed as SMILES in a table; then use
`textual-extraction.md` and `evidence-grounding.md` instead, and treat figures as cross-checks only.

## Read the page before the structure

1. `document.py inspect` and `document.py pages` first: page count, text-layer presence, rotation.
2. Establish the block hierarchy: page → scheme/figure (caption) → panel (a, b) → compound label
   (`1a`, `3`, `7b`). Write the hierarchy down before reading any bond.
3. Read the caption before the drawing. The caption carries the reaction class, the entry-numbering
   convention, and often the yield source ("isolated yields", "dr determined by 1H NMR").
4. Crop first, read second. `document.py crop` one compound per crop, with margin, never through a
   bond or an atom label. Keep the compound letter inside the crop: a structure without its label is
   an orphan that cannot be associated later.

## What a reaction scheme encodes

- Material to the left of the arrow is what the authors combine; material above the arrow is a
  reagent, catalyst, or additive; below the arrow sits solvent, temperature, time.
- The `+` sign groups partners of one transformation. A second row of partners below a second arrow
  is a second step, not a second experiment, unless the scheme says otherwise.
- A crossed arrow (`×` across the arrow) means the attempt failed or was not productive. Record it
  as an excluded/reported-failed outcome only if a yield or a statement supports it; otherwise do not
  turn a crossed arrow into an experiment.
- A bracket around several structures with `n = 1–3`, `R = Me, Et`, or `Ar` is a series, not one
  compound. Each member needs its own concrete structure before it can become an outcome.

## Substrate versus reagent versus catalyst

Classify by position and by stoichiometry, and only then by chemical role:

- Drawn as a partner left of the arrow, with a defined atom count: substrate or dipolarophile.
- Above the arrow with a loading (`10 mol%`, `1.2 equiv`): reagent, catalyst, or additive according
  to the loading text; never guess which from the drawing alone.
- Below the arrow as a liquid name (`THF`, `1,2-dichlorobenzene`) with no amount: solvent.
- If the drawing and the loading disagree, the text wins and the disagreement becomes a flag.

## Stereo notation

- Solid wedge: substituent toward the viewer. Hashed wedge: away. Plain line: unspecified.
- Wavy bond or a crossed wedge: deliberately undefined or a mixture. Record unspecified stereo and
  say why; do not pick an enantiomer.
- Relative stereochemistry in a cycloaddition product (for example a cis/trans ring fusion) is often
  drawn once and described in the text as `dr`. The drawing gives the relative arrangement; `dr`
  gives the ratio. Neither one licenses an absolute configuration, and neither one licenses inventing
  the other.
- If a stereo bond is introduced at a newly formed ring bond and the drawing is ambiguous, stop:
  flag `STEREO_UNRESOLVED` and leave the SMILES without that stereo feature.

## R-group dummies, Markush, and generic labels

- `[R1]`, `[1*]`, `[*:1]` are query atoms, not elements. They are legal in a template, never in a
  concrete product. Expand them with `rgroup.py expand` or peel them with `rgroup.py reverse-rgroup`.
- `R = H, Me, Bn` beside a scaffold defines a list of concrete values; one drawn scaffold becomes one
  template plus several concrete structures. Keep the value order as printed.
- A generic `Ar` or `Het` without a definition is underdetermined: record it as a template only, and
  flag `STRUCTURE_UNDERDETERMINED` if a concrete product is needed.
- Superscript labels in a table (`3a`, `3b`) are entry labels, not compound names. Keep them verbatim
  in `entryLabel`.

## Atom-map pitfalls

- Atom-map numbers appear beside atoms only when the authors map a mechanism or a rearrangement. They
  are not part of the structure and must not survive into an accepted SMILES.
- A mapped number reused across two structures is a hint that they are the same skeleton; it is not
  evidence of a yield or a role.
- If the drawing shows map numbers but the text never explains them, treat them as decoration.

## What OCSR cannot see, and what follows

`ocsr.py` returns whatever a recognition provider returns. Before accepting any of it:

- It frequently misses stereochemistry. If the drawing shows a wedge and the returned SMILES is flat,
  the SMILES is incomplete, not the drawing.
- It cannot read chemical text labels (`R1`, `Ar`, `Bn`), charges, isotopes, or atom maps reliably.
- Overlapping rings, crossing bonds, and resolution below roughly a bond width lose bonds silently.
- It usually returns one fragment. Multi-component schemes need one crop per component.
- Always run `chemistry.py validate` then `canonicalize` on the returned SMILES, then `render.py
  molecule` and compare the SVG against the crop. If they differ, the drawing wins and the SMILES is
  rejected.

## Worked micro-examples

- A scheme draws one nitrone and one alkene, one arrow, and a product ring. Read: two partners, one
  experiment, one desired outcome. If the table then lists several entries under that scheme, each
  table row is a separate experiment that inherits the drawn scaffold; see
  `reaction-association.md`.
- A table row shows `3a` and a product cell containing two structures with separate yields. Read: one
  experiment, two outcomes (`desired` plus `competing` or `side`), each with its own yield.
- A figure shows a product with a dashed bond at the ring junction but the caption says `dr 3:1`.
  Read: relative stereo drawn, ratio reported, absolute configuration not reported. Store the ratio;
  leave absolute configuration absent.

## Do / don't

| Do | Don't |
|---|---|
| Keep the compound label inside every crop | Crop a bond or an atom label in half |
| Read the caption before the drawing | Infer yield basis from a scheme arrow |
| Record an ambiguous stereo bond as unresolved | Choose the enantiomer that "looks right" |
| Validate and render every OCSR result | Paste an OCSR SMILES straight into the package |
| Treat `[R1]` as a template query atom | Ship a concrete product containing `[R1]` |
| Note crossed arrows as reported failures | Invent an experiment from a crossed arrow |

## Escalate

Unreadable figure, missing panel, cropped bond, or contradictory caption: stop that entry, create the
flag from the hard-stop list in `SKILL.md`, and continue with the entries that are readable. A partial
package with honest gaps beats a complete package with invented bonds.

## Answer gate for dense figures (V0.1.5 recursion 1)

Measured on the real-literature dev set: the fastest runs were not the most correct ones. A dense
scope figure read with fewer crops produced look-alike structures (for example a `CH2CHO` side chain
read as `C(=O)OEt`), and those errors cost every reaction in that panel. Before emitting:

- Count first: arrows, table rows, and enumerated example labels. Your answer must have one entry per
  counted transformation; if the count does not match, re-read the figure before writing anything.
- Transcribe each structure from its own crop. Then `render.py molecule` the SMILES you are about to
  report and compare the rendered skeleton with the crop: substitution pattern, chain length,
  heteroatom count, and ring size. The drawing wins over a plausible-looking SMILES.
- A reagent written above the arrow can still be a reactant when its atoms end up in the product
  (cyanamide, hydrazine, CO, isocyanides). Put such a consumed reagent in `reactants` — never only in
  the condition text — when its structure is unambiguous.
- If a structure remains unreadable after one tighter crop, record it as unreadable rather than
  guessing. A missing reaction is a disclosed gap; a wrong structure is silent corruption.
