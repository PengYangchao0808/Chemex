## Completeness and accuracy gate (V0.1.5 recursion 1, from measured dev errors)

Two measured failure modes from the first optimised dev round drive this gate; both are cheap to
avoid and expensive to miss.

### Missing reactants that are consumed into the product

A reagent written above the arrow can still be a *reactant*: cyanamide (`N#CN`), hydrazine, CO,
isocyanides, boronic acids and similar molecules contribute atoms to the product. The reference
records them as reactants, and a reaction missing one cannot match.

- Before assembling with `reconstruct.py`, check that the template contains **every molecule whose
  atoms end up in the product**, not just the drawn substrate. If a named reagent is consumed and
  its structure is easy and unambiguous, put the structure in `reactants` (resolve the printed name
  with `name2structure.py` when it is written only in the procedure).
- Leaving it only as condition text ("2.5 equiv of cyanamide") is not equivalent: the reaction then
  has one reactant fewer than the paper's transformation.
- If the structure of a consumed reagent is genuinely ambiguous, keep the reaction but record the
  missing reactant as a note — do not silently drop it from the reactant list.

### Verifying transcriptions before the final answer

The first optimised round was faster but read some dense scope figures with fewer crops and
mis-transcribed a substituent (for example an aldehyde chain read as an acrylate). Speed is not the
objective; structural correctness is.

- Count first: arrows, table rows and enumerated example labels on the figure. Every counted
  transformation must appear as one entry; do not answer with fewer entries than drawn arrows.
- Read each structure from a crop, not from the full-figure view. For every product that you
  assembled or transcribed, render it (`render.py molecule --smiles ...`) and compare the drawing
  with the rendered skeleton: substitution pattern, chain length, and heteroatom count.
- If two readings of the same crop disagree, re-crop tighter rather than guessing; an unreadable
  structure is recorded as unreadable, never filled with a plausible look-alike.
- Spend the last calls on this gate, not on more discovery: a verified answer beats a longer
  unverified one.
