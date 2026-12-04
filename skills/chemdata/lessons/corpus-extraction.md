# Corpus extraction — full papers, dense scope figures, and cross-page identity

**Load when** one task covers a whole paper or a multi-panel/dense figure and the answer must list
many reactions with evidence, rather than one clean scheme.

**Load when not** the input is a single simple scheme with one arrow; then `references/visual-extraction.md`
is enough.

## Whole-paper PDF (page-level corpus task)

You do not know in advance which pages hold schemes. Locate them first, then read the reaction pages
at high resolution. A workable order for a 5–15 page article:

1. `document.py inspect --pdf paper.pdf` → page count, per-page text length, likely scanned pages.
2. `document.py search --pdf paper.pdf --query "Scheme"` and again for `"Table"`, `"General procedure"`,
   `"Experimental section"`. The match list gives candidate pages; a page number is evidence, a guess is not.
3. For each candidate page, `document.py render-page --pdf paper.pdf --page N --dpi 150 --out pN.png`
   and read that image. A scheme is only readable as an image; the text layer loses bonds.
4. Crop the drawing region before reading it (`document.py crop --image pN.png --bbox ...`). One crop per
   scheme panel; a whole-page view is not enough to transcribe a full scope table.
5. Record each extracted reaction with `sourcePage` and an `evidenceQuote` copied verbatim from that page
   (a scheme caption, a table heading, or one experimental sentence — at least ~20 characters).
6. Before the final answer, run `evidence.py verify --pdf paper.pdf --page N --quote "..."` for every
   recorded pair. Replace any unsupported quote with the real sentence; drop the reaction if you cannot
   find one. Do not leave a fabricated or paraphrased quote in the answer.

The final answer needs every reaction the paper reports that you could actually read. It is a recall
task before it is a precision task, but never invent a product to raise recall: an unread scheme may be
reported as a note, an unread structure must not be reported as a structure.

## Cross-page compound identity (chemical entity registry)

The same compound appears on several pages (`3a` in a scheme, a table row, an SI-style procedure). Use
`registry.py` so identity is decided once and reused:

- `registry.py add-compound --path registry.json --label 3a --smiles "<SMILES>" --page 4 --evidence "..."`
  returns `status: new|duplicate|conflict` and a stable `structureKey`.
- `registry.py lookup --path registry.json --label 3a` before re-reading a compound you already have.
- A `conflict` (same label, different structure) is a real finding: re-read both drawings, then keep the
  one supported by the clearer scheme/table and record the conflict. Never average two structures.
- For a named compound that is not drawn, `name2structure.py resolve --name "<chemical name>"` gives a
  candidate structure. Compare it with any drawn structure (`name2structure.py compare`) and prefer the
  drawing when they disagree; report the conflict instead of silently choosing.

## Dense scope figures (many enumerated examples)

A scope figure is not one reaction; it is a template plus N concrete examples. Do not transcribe it from
one screen-sized view; work panel by panel:

1. Read the template panel (the general scheme) and label its dummies `[*:1]`, `[*:2]` by the printed
   R-label positions. The tool cannot recover an unlabelled multi-dummy template correctly.
2. For each example crop, read the substrate and product, then the entry's conditions/yield row.
3. Assemble concrete structures deterministically with `reconstruct.py assemble-batch` from the template
   and the substituent fragments (one tool call for all examples). Use `"H"` for positions the example
   leaves as hydrogen. Use the tool's output as the final SMILES; hand-written assembly drifts.
4. Check the assembled product against the drawing: if the drawn connection point or substituent differs,
   the labelling is wrong, not the drawing.

## Budget strategy (the task has a hard tool-call budget)

- Locate before rendering: text search is cheap, page renders are expensive.
- Render only candidate pages, at 150 dpi; crop before reading.
- Batch deterministic work: one `reconstruct.py assemble-batch`, one `registry.py export`, one
  `evidence.py audit` instead of one call per item.
- Do not re-read an image you already read; put the extracted structure in the registry instead.
- Keep the last ~15 calls for assembly, evidence verification and the final JSON.

## Hard stops for corpus tasks

- A scheme that cannot be resolved at 150 dpi: try one closer crop; if still unreadable, omit the
  reaction and say so in `notes` — never guess the structure.
- An `evidence.py verify` failure that you cannot fix from the page text: drop that reaction.
- A product only shown in a Markush template: keep dummies or mark the entry unresolved; do not invent
  a concrete substituent.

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
