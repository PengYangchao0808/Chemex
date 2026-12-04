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
