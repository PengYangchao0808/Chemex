# Chemical document index — locate evidence before loading the paper

**Load when** a paper must be searched for "where is compound 3a", "which scheme reports these conditions", "what is
the caption of Figure 2" or "which page mentions 78%", or when the same PDF would otherwise be read more than once.

**Load when not** the source is a workbook or short text (there is no PDF index for it), the task needs a structure
drawing (use the render/OCSR tools instead), or the question can be answered from a page you are already reading.

## What it is

The deterministic index builder turns one PDF into one `document_index.json`: page texts, section ranges,
scheme/figure/table captions, compound labels with occurrences, experimental procedure paragraphs and citation
markers. It reads the PDF text layer only — no model call, no OCR, no network — and rebuilding the same PDF is byte-identical.

Build it once per PDF and reuse it. Cached indices live under `_data/v016/cache/doc/<pdf sha256>/` and the cache is
keyed on the PDF hash plus the parser's source digest, so a changed parser cannot serve a stale index. `CHEMDATA_CACHE` overrides the cache root.

## Commands, through the existing tools

| need | invocation |
| --- | --- |
| build the index | `index-build --pdf paper.pdf --out index.json` |
| find a compound label | `index-lookup --index index.json --label 3a` |
| list schemes or figures | `index-lookup --index index.json --kind scheme` |
| read one caption | `index-lookup --index index.json --scheme "Scheme 1"` |
| locate printed text | `index-lookup --index index.json --text "78%" --max-hits 10` |
| read one page | `index-section --index index.json --page 7 --max-chars 6000` |
| check package coverage | `index-coverage --index index.json --package package.json` |
| per-paper registry | `registry.py build --index index.json --out compound_registry.json` |
| audit one claim | `evidence.py semantic-audit --index index.json --page 5 --quote "..."` |

A `lookup` answer is at most ten hits, each snippet at most 300 characters, and every hit carries an `evidenceId`
and a page; `--text` is separately capped at ten hits. `index-section` returns at most `--max-chars` characters
(6000 by default) and never loads the whole document.

The registry build lists each printed label with its occurrences, candidate printed names, and OPSIN-resolved
structures where the local name parser resolves a name; it flags structure conflicts and labels reused across
schemes. The semantic audit re-checks a quote against the indexed page and reports only mechanically observable context — it never claims that a quote entails a claim.

## Pointer discipline

A lookup hit is a **pointer**, not evidence. The snippet may cut a sentence; it proves only that the page mentions
the token. Re-read the cited text with `index-section` or the document tool's search/text commands before quoting
it, and only then verify the quote against the PDF with the evidence tool.

The index is heuristic and must be treated as leads to verify. A caption-looking line can be an in-text mention; a
section heading can be missed on papers without explicit headings; a vector scheme bounding box can cover a
neighbouring graphic. `bboxSource` says whether a box came from a raster image, an approximate vector union, or
only the caption block. Empty `figures`/`tables` lists are honest absences, not failures.

## Coverage manifest

`index-coverage` maps a ReviewPackage's evidence and experiment page anchors onto every indexed candidate source
and labels each `covered`, `partial` or `unprocessed`. `candidateInstances` is null because the text layer cannot
count the reaction instances inside a scheme or table; the index never invents a count.

## Cost

Building is a one-off local operation (well under a second per paper in the measured archive) and costs zero
tokens. The measured median lookup response is about 2-3% of the paper's character count.
