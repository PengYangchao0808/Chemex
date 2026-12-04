# Corpus extraction — full papers, dense scope figures, and cross-page identity

**Load when** one task covers a whole paper or a multi-panel/dense figure and the answer must list
many reactions with evidence, rather than one clean scheme.

**Load when not** the input is a single simple scheme with one arrow; then
`references/visual-extraction.md` is enough.

## Whole-paper PDF (page-level corpus task)

You do not know in advance which pages hold schemes, so build the index once and query it. Do not
re-read the PDF for each question.

1. `document.py index-build --pdf paper.pdf --out index.json` (or the equivalent host command).
   Record the PDF `sha256` and keep the index beside the run.
2. Ask the index where things are: `index-lookup --index index.json --label 3a`,
   `index-coverage --index index.json --package package.json`, and `index-section` for a page's
   section text. The answer is a bounded pointer, never the whole document.
3. Read only the pointer the index returns: `document.py text --pdf paper.pdf --page N` for the
   text layer, `render-page --dpi 150` plus `crop` for a drawing you must see. A scheme is only
   readable as an image; the text layer loses bonds.
4. Record each extracted reaction with `sourcePage` and an `evidenceQuote` copied verbatim from that
   page (a caption, table heading, or experimental sentence — at least ~20 characters).
5. Before the final answer run `evidence.py verify --pdf paper.pdf --page N --quote "..."` for
   every pair; replace an unsupported quote with the real sentence or drop the reaction.

If no index can be built, fall back to `document.py inspect`/`search` to find candidate pages, but
still render and crop only the pages that matter. Never guess a page number.

## Cross-page compound identity (chemical entity registry)

The same compound appears on several pages (`3a` in a scheme, a table row, an SI procedure). Use
`registry.py` so identity is decided once and reused:

- `registry.py add-compound --path registry.json --label 3a --smiles "<SMILES>" --page 4 --evidence "..."`
  returns `status: new|duplicate|conflict` and a stable `structureKey`.
- `registry.py lookup --path registry.json --label 3a` before re-reading a compound you already have.
- A `conflict` (same label, different structure) is a finding: re-read both drawings, keep the one the
  clearer source supports, and record the conflict. Never average two structures.
- For a named compound that is not drawn, `name2structure.py resolve --name "<chemical name>"` gives a
  candidate; compare it with any drawn structure (`name2structure.py compare`) and prefer the drawing,
  reporting the disagreement instead of silently choosing.

## Dense scope figures (many enumerated examples)

A scope figure is not one reaction; it is a template plus N concrete examples. Work panel by panel:

1. Read the template panel and label its dummies `[*:1]`, `[*:2]` by the printed R-label positions.
2. For each example crop, read the substrate and product, then that entry's conditions/yield row.
3. Assemble every concrete structure with one `reconstruct.py assemble-batch` call from the template
   and the substituent fragments; use `"H"` for positions the example leaves as hydrogen. Use the
   tool output as the final SMILES — hand-written assembly drifts.
4. Check each assembled product against the drawing: if the connection point or substituent differs,
   the labelling is wrong, not the drawing.

## Hard stops for corpus tasks

- A scheme that cannot be resolved at 150 dpi: try one closer crop; if it is still unreadable, omit
  the reaction and say so in `notes` — never guess the structure.
- An `evidence.py verify` failure you cannot fix from the page text: drop that reaction.
- A product only shown in a Markush template: keep dummies or mark the entry unresolved; never invent
  a concrete substituent.
