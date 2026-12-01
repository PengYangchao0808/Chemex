# ChemData chemistry tools (v0.1.0)
Deterministic CLI tools the DSH agent calls: plain Python 3.12 + RDKit; pypdf/PIL are
optional and capability-detected. Each CLI is a thin wrapper over the Python import API.

## Files
`_common.py` (envelope/errors/JSON), `chemistry.py` (RDKit), `normalize.py` (text -> contract
`measure`), `rgroup.py` (R-groups), `render.py` (SVG), `document.py` (PDF), `ocsr.py` (OCSR).

## CLI contract
Success: exactly one JSON object on stdout, exit `0`:

    {"ok":true,"tool":"normalize","command":"yield","data":{...}}

Failure: exactly one JSON object on stderr, non-zero exit, no stdout:

    {"ok":false,"tool":"...","command":"...","error":{"code":"...","message":"...","hint":"..."}}

Output is deterministic: sorted keys, UTF-8 bytes, no NaN, no timestamps. `--json` is
accepted everywhere (output is always JSON).

## Error codes (closed set)
| code | meaning | exit |
|---|---|---|
| `invalid_smiles` | RDKit cannot parse the structure/molblock | 1 |
| `cannot_map` | inputs valid but cannot be related (missing R group, core not in product) | 1 |
| `provider_not_configured` | optional backend missing (pypdf, PDF rasterizer, OCSR endpoint) | 1 |
| `unsupported_unit` | unit not supported; never silently converted | 1 |
| `missing_input` | absent or invalid CLI argument / unreadable file | 1 |
| `internal_error` | unexpected failure (bug) | 2 |

## Python import API
    import sys; sys.path.insert(0, "skills/chemdata/scripts")
    from chemistry import canonicalize, validate, reaction_check, same_structure, mcs
    from normalize import parse_temperature, parse_time, parse_yield
    from rgroup import expand, reverse_assemble, reverse_rgroup, detect_dummies
    from render import render_molecule, render_reaction
    from document import pages, text, search, inspect, crop
    from ocsr import detect, detect_batch, resolve_config

Functions raise `ChemDataError(code, message, hint)`; the CLI turns it into the envelope.

## Measures (`contracts/review-package.schema.json`)
`raw` is verbatim; `value`/`operator`/`unit`/`range` are the parsed form. Never collapse
qualifiers, never invent numbers. Extra context (`warnings`, `hint`, `scopeHint`,
`unparsedText`, `basisHint`) lives on `data`, never inside the contract measure.

| reported text | parsed measure |
|---|---|
| `120 °C` / `-78 °C` | value 120 / -78, operator `=`, unit `°C` |
| `rt`, `room temperature`, `ambient` | value 25, operator `~`, unit `°C` + convention warning |
| `reflux` | value null, operator `~`, unit `°C` + hint (solvent-dependent) |
| `12 h`, `30 min`, `1.5 h` | value + unit as written (h/min) |
| `overnight` | value 16, operator `~`, unit `h` + convention warning |
| `92%` | value 92, operator `=`, unit `%` |
| `78-81%` / `78–81%` | value null, operator `range`, range `{min:78,max:81}` |
| `<10%` / `>95%` | value 10 / 95, operator `<` / `>` |
| `10% (2 steps)`, `54%（2 steps）`, `54%（两步）`, bare `2 steps` suffix | value + `scopeHint {scope:"sequence", steps:2}`; full-width/Chinese/word forms accepted |
| `NR`, `not reported`, `—` | value null, operator `not_reported`, unit null |
| `n.d.` | documented unparsed token: `measure {"raw"}` + warnings `["not_determined","unparsed"]` |
| `quant.` | value 100, operator `~`, unit `%` |
| `trace` | value null, operator `~`, unit `%`, warnings `["trace"]` |
| `1.2 equiv`, `0.05 M`, `1 atm`, `3 mmol`, `1.0 g` | kept/canonicalised per subcommand |

Unit rules: K and °F convert to °C with a warning; h<->min only with `--to-unit`; M, mM,
uM, nM -> `mol/L`; mass/volume units are kept as reported. A trailing annotation is peeled
into `unparsedText` (`150 (microwave)`), and species-prefixed equivalents cells
(`Triethylamine 1.1 eq.`) return `species` + an equiv measure. Unparsed text returns
`measure {"raw": ...}` + `warnings:["unparsed"]`, so nothing is silently swallowed.

## Environment
- `CHEMDATA_OCSR_ENDPOINT` - full URL of the UniParser recognition endpoint.
- `CHEMDATA_OCSR_KEY` - API key (name override: `--api-key-env NAME`).
- Optional: `pypdf` (PDF text), `pymupdf`/`pdf2image`+poppler (`render-page`), Pillow (`crop`).
  Missing optional backends give `provider_not_configured`.

## Examples (run from `skills/chemdata/scripts`)
    python chemistry.py canonicalize --smiles "CCO" --json
    python normalize.py yield "78-81%" --json
    python rgroup.py reverse-assemble --product "CCOC(C)=O" --core "CC(=O)O" --reagent "CCO" --json
    python render.py molecule --smiles "CCO" -o out.svg --json
    python document.py pages --pdf paper.pdf --json
    python ocsr.py detect --image scheme.png --dry-run --json

## Honest limits
- `rgroup.expand` replaces dummies by explicit atom-index graph substitution (not
  `Chem.ReplaceSubstructs`); group atom 0 is the attachment point unless the group carries
  a dummy marker. `reverse-assemble` only cuts acyclic single bonds, capping cut carbonyls
  with OH (hydrolysis-style) and all other atoms with H. Ring-forming reactions such as the
  [3+2] nitrone/alkene cycloaddition return **no candidates** plus warnings - never a
  confident wrong answer. `reverse-rgroup` matches the template core and reports each R
  label, including `isHydrogen:true` for unsubstituted positions.
- `render` emits SVG only (no `svg-to-png`: PIL cannot rasterise SVG). Every document has a
  `viewBox`, themeable `currentColor` strokes, atom-map notes (unmapped atoms flagged with
  `?` plus a highlight), a sanitiser (no scripts/foreignObject/handlers/hrefs) and identical
  bytes for identical input.
- `document` extracts text with pypdf only and never claims OCR; `render-page` fails with
  `provider_not_configured` when no rasterizer exists. `inspect` reports per-page character
  counts and likely-scanned pages so the agent knows when text is not embedded.
- `ocsr` performs no network I/O unless endpoint and key are configured; `--dry-run` prints
  the marshalled request offline; responses without a SMILES field yield no structures.
