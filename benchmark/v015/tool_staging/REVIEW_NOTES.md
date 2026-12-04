# ChemEx V0.1.5 tool review notes

Four new deterministic ChemData CLI tools for the real-literature benchmark. Every example below was executed on this machine against the real fixtures; the JSON is the captured response, pretty-printed for readability (the CLI itself prints exactly one compact JSON object).

Fixtures used for the captures:

- PDF: `_data/v015/chemeagle/extracted/PDF_groundtruth/acs.joc.2c00176.pdf` (1314880 bytes, 11 pages)
- OpenChemIE: `_data/v015/openchemie/r_group_resolution_data.json`, entry 1 (`acs.joc.2c00176 example 1.png`), example `a`
- OPSIN: `_data/v015/opsin/opsin-cli.jar` with `java` on PATH

The examples use workspace-relative paths (`registry.json`, `evidence.json`, `paper.pdf`); in a benchmark task workspace the paper is copied in as `paper.pdf`.

## Envelope contract

Success: one JSON object on stdout, exit 0:

```json
{"ok":true,"tool":"<tool>","command":"<cmd>","data":{...}}
```

Expected failure: one JSON object on stderr, empty stdout, exit 1:

```json
{"ok":false,"tool":"<tool>","command":"<cmd>","error":{"code":"invalid_smiles","message":"...","hint":"..."}}
```

Closed error-code set: `invalid_smiles`, `cannot_map`, `provider_not_configured`, `unsupported_unit`, `missing_input`, `internal_error`.

**Shell note (Windows PowerShell 5.1).** The tools take JSON as a single argument. In bash use single quotes: `--template '{"reactants":["CCO"],"products":["CC=O"]}'`. In Windows PowerShell 5.1 the embedded double quotes are stripped, so escape them: `--template '{\"reactants\":[\"CCO\"],\"products\":[\"CC=O\"]}'`. When the host tool gateway is used, arguments are passed as an argv array and no shell quoting is involved.

---

## registry.py -- paper-level chemical entity registry

State is one JSON file at `--path` (created on first write). Commands are idempotent: re-adding the same structure returns `duplicate`, and a label reused for a different structure returns `conflict` while keeping both entries.

### `add-compound`

```bash
python -X utf8 registry.py add-compound --path registry.json --label 2a \
    --smiles "COc1ccc(C=O)cc1" --name "4-methoxybenzaldehyde" \
    --page 1 --source figure --evidence "2a" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "add-compound",
  "data": {
    "compoundCount": 1,
    "compoundId": "C1",
    "conflicts": [],
    "label": "2a",
    "status": "new",
    "structureKey": "COc1ccc(C=O)cc1"
  },
  "ok": true,
  "tool": "registry"
}
```

Limitation: one `--name` per entry; a duplicate add only appends new page/evidence (never rewrites the structure), and `structureKey` is RDKit canonical SMILES (stereo-aware), so different drawings of one structure dedupe. Optional `--page`, `--bbox` (`x0,y0,x1,y1`), `--source` and `--evidence` are stored as evidence items; a repeated page+quote is not duplicated.

```bash
python -X utf8 registry.py add-compound --path registry.json --label 2a \
    --smiles "O=Cc1ccc(OC)cc1" --page 3 --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "add-compound",
  "data": {
    "compoundCount": 1,
    "compoundId": "C1",
    "conflicts": [],
    "label": "2a",
    "status": "duplicate",
    "structureKey": "COc1ccc(C=O)cc1"
  },
  "ok": true,
  "tool": "registry"
}
```

Same label + same canonical structure -> `duplicate`; page 3 is appended to the existing record, so `compoundCount` stays 1.

```bash
python -X utf8 registry.py add-compound --path registry.json --label 2a \
    --smiles "CC(=O)O" --page 4 --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "add-compound",
  "data": {
    "compoundCount": 2,
    "compoundId": "C2",
    "conflicts": [
      {
        "existingStructureKey": "COc1ccc(C=O)cc1",
        "label": "2a",
        "newStructureKey": "CC(=O)O",
        "pages": [
          1,
          3,
          4
        ]
      }
    ],
    "label": "2a",
    "status": "conflict",
    "structureKey": "CC(=O)O"
  },
  "ok": true,
  "tool": "registry"
}
```

Same label + different structure -> `conflict`: both entries are kept, a conflict object records the two structure keys and the union of pages. The tool never overwrites the earlier structure.

### `lookup`

```bash
python -X utf8 registry.py lookup --path registry.json --label 2a --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "lookup",
  "data": {
    "count": 2,
    "entries": [
      {
        "compoundId": "C1",
        "conflictCount": 1,
        "evidenceCount": 2,
        "label": "2a",
        "name": "4-methoxybenzaldehyde",
        "pages": [
          1,
          3
        ],
        "smiles": "COc1ccc(C=O)cc1",
        "sources": [
          "figure"
        ],
        "structureKey": "COc1ccc(C=O)cc1"
      },
      {
        "compoundId": "C2",
        "conflictCount": 1,
        "evidenceCount": 1,
        "label": "2a",
        "name": null,
        "pages": [
          4
        ],
        "smiles": "CC(=O)O",
        "sources": [],
        "structureKey": "CC(=O)O"
      }
    ],
    "found": true
  },
  "ok": true,
  "tool": "registry"
}
```

`--label` and/or `--smiles` filter the registry; `--smiles` is canonicalised first, so any equivalent SMILES matches. `conflictCount` counts recorded conflicts touching that entry. Limitation: `--name` matching is not supported (look up by label or structure).

### `add-reaction`

```bash
python -X utf8 registry.py add-reaction --path registry.json \
    --reactants '[{"smiles": "*C(=O)NN=CC(F)(F)F", "label": "1"}, {"smiles": "N#CN"}]' \
    --products '[{"smiles": "*C(=O)N1NC(C(F)(F)F)N=C1N"}]' \
    --page 2 --evidence "1a" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "add-reaction",
  "data": {
    "reactionCount": 1,
    "reactionId": "R1",
    "status": "new"
  },
  "ok": true,
  "tool": "registry"
}
```

Every side is canonicalised and deduped on (sorted reactants, sorted products), so reactant order does not matter; `--conditions` is stored verbatim as a JSON list and `--reaction-id` sets an explicit id (an id already used by a different reaction is rejected). Limitation: there is no atom mapping, so stoichiometry/regiochemistry are not verified against the products.

### `conflicts`

```bash
python -X utf8 registry.py conflicts --path registry.json --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "conflicts",
  "data": {
    "conflictCount": 1,
    "conflicts": [
      {
        "existingStructureKey": "COc1ccc(C=O)cc1",
        "label": "2a",
        "newStructureKey": "CC(=O)O",
        "pages": [
          1,
          3,
          4
        ]
      }
    ],
    "labelConflicts": 1,
    "structureConflicts": []
  },
  "ok": true,
  "tool": "registry"
}
```

`labelConflicts` is the number of label conflicts; `structureConflicts` is the informational list of one structure appearing under different labels (here empty). Limitation: conflicts are only detected for compounds added through this registry, not for structures that were never recorded.

### `stats`

```bash
python -X utf8 registry.py stats --path registry.json --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "stats",
  "data": {
    "compoundCount": 2,
    "conflictCount": 1,
    "labelCount": 1,
    "pages": [
      1,
      2,
      3,
      4
    ],
    "reactionCount": 1
  },
  "ok": true,
  "tool": "registry"
}
```

`pages` is the sorted union of recorded 1-based page numbers. Limitation: counts are of registry entries, not of distinct chemical entities (a conflicting label contributes two compounds).

### `export`

```bash
python -X utf8 registry.py export --path registry.json --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "export",
  "data": {
    "compounds": [
      {
        "compoundId": "C1",
        "evidence": [
          {
            "page": 1,
            "quote": "2a",
            "source": "figure"
          },
          {
            "page": 3
          }
        ],
        "label": "2a",
        "name": "4-methoxybenzaldehyde",
        "pages": [
          1,
          3
        ],
        "smiles": "COc1ccc(C=O)cc1",
        "sources": [
          "figure"
        ],
        "structureKey": "COc1ccc(C=O)cc1"
      },
      {
        "compoundId": "C2",
        "evidence": [
          {
            "page": 4
          }
        ],
        "label": "2a",
        "name": null,
        "pages": [
          4
        ],
        "smiles": "CC(=O)O",
        "sources": [],
        "structureKey": "CC(=O)O"
      }
    ],
    "conflicts": [
      {
        "existingStructureKey": "COc1ccc(C=O)cc1",
        "label": "2a",
        "newStructureKey": "CC(=O)O",
        "pages": [
          1,
          3,
          4
        ]
      }
    ],
    "createdAt": "2026-12-04T04:26:45+00:00",
    "reactions": [
      {
        "conditions": [],
        "evidence": [
          {
            "page": 2,
            "quote": "1a"
          }
        ],
        "pages": [
          2
        ],
        "products": [
          {
            "label": null,
            "smiles": "*C(=O)N1NC(C(F)(F)F)N=C1N"
          }
        ],
        "reactants": [
          {
            "label": "1",
            "smiles": "*C(=O)NN=CC(F)(F)F"
          },
          {
            "label": null,
            "smiles": "N#CN"
          }
        ],
        "reactionId": "R1",
        "reactionSmiles": "*C(=O)NN=CC(F)(F)F.N#CN>>*C(=O)N1NC(C(F)(F)F)N=C1N",
        "sources": []
      }
    ],
    "schema": "chemdata.registry/1",
    "updatedAt": "2026-12-04T04:26:46+00:00"
  },
  "ok": true,
  "tool": "registry"
}
```

Returns the whole registry document (`schema`, `createdAt`/`updatedAt` bookkeeping, `compounds`, `reactions`, `conflicts`). Limitation: `createdAt`/`updatedAt` are wall-clock timestamps, so two byte-identical runs differ there only; the scientific payload is deterministic and sorted.

---

## name2structure.py -- OPSIN name -> structure

The jar is found through `CHEMEX_OPSIN_JAR` first, else `<repo>/_data/v015/opsin/opsin-cli.jar`; missing java or jar is `provider_not_configured`. One JVM start serves a whole `batch` call (~0.6 s), and parsed names are cached within the process.

### `resolve`

```bash
python -X utf8 name2structure.py resolve --name "4-methoxybenzaldehyde" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "resolve",
  "data": {
    "canonicalSmiles": "COc1ccc(C=O)cc1",
    "error": null,
    "formula": "C8H8O2",
    "inchiKey": "ZRSNZINYAWTAHE-UHFFFAOYSA-N",
    "name": "4-methoxybenzaldehyde",
    "smiles": "COC1=CC=C(C=O)C=C1",
    "status": "ok"
  },
  "ok": true,
  "tool": "name2structure"
}
```

`smiles` is OPSIN's output verbatim; `canonicalSmiles`, `formula` and `inchiKey` come from RDKit. `inchiKey` is `null` when RDKit cannot produce an InChI. Limitation: OPSIN parses systematic names; trivial names it does not know come back `unparsed` with the OPSIN stderr reason, never guessed.

```bash
python -X utf8 name2structure.py resolve --name "not a chemical name xyz" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "resolve",
  "data": {
    "canonicalSmiles": null,
    "error": "not a chemical name xyz is unparsable due to the following being uninterpretable: not a chemical name xyz The following was not parseable: not a chemical name xyz",
    "formula": null,
    "inchiKey": null,
    "name": "not a chemical name xyz",
    "smiles": null,
    "status": "unparsed"
  },
  "ok": true,
  "tool": "name2structure"
}
```

Unparsable names are a successful call (`status: "unparsed"`, exit 0) so a batch never dies on one bad name; `error` carries the OPSIN reason.

### `batch`

```bash
python -X utf8 name2structure.py batch --names '[{"id": "1", "name": "benzoic acid"}, {"id": "2", "name": "not a chemical name xyz"}, {"id": "3", "name": "ethanol (64-17-5)"}]' --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "batch",
  "data": {
    "okCount": 2,
    "results": [
      {
        "canonicalSmiles": "O=C(O)c1ccccc1",
        "error": null,
        "formula": "C7H6O2",
        "id": "1",
        "inchiKey": "WPYMKLBDIGXBTP-UHFFFAOYSA-N",
        "name": "benzoic acid",
        "smiles": "C(C1=CC=CC=C1)(=O)O",
        "status": "ok"
      },
      {
        "canonicalSmiles": null,
        "error": "not a chemical name xyz is unparsable due to the following being uninterpretable: not a chemical name xyz The following was not parseable: not a chemical name xyz",
        "formula": null,
        "id": "2",
        "inchiKey": null,
        "name": "not a chemical name xyz",
        "smiles": null,
        "status": "unparsed"
      },
      {
        "canonicalSmiles": "CCO",
        "error": null,
        "formula": "C2H6O",
        "id": "3",
        "inchiKey": "LFQSCWFLJHTTHZ-UHFFFAOYSA-N",
        "name": "ethanol (64-17-5)",
        "smiles": "C(C)O",
        "status": "ok"
      }
    ],
    "unparsedCount": 1
  },
  "ok": true,
  "tool": "name2structure"
}
```

Input order and `id`s are preserved; one java call resolves the whole list. The trailing CAS number on `ethanol (64-17-5)` is stripped by default (`--keep-cas` disables that). Limitation: names are one-per-item; a name with an unpaired bracket or an unsupported nomenclature style stays `unparsed`.

### `compare`

```bash
python -X utf8 name2structure.py compare --name "(E)-stilbene" \
    --smiles "c1ccc(/C=C/c2ccccc2)cc1" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "compare",
  "data": {
    "givenCanonical": "C(=C\\c1ccccc1)/c1ccccc1",
    "givenSmiles": "c1ccc(/C=C/c2ccccc2)cc1",
    "inchiKeyGiven": "PJANXHGTPQOBST-VAWYXSNFSA-N",
    "inchiKeyName": "PJANXHGTPQOBST-VAWYXSNFSA-N",
    "name": "(E)-stilbene",
    "nameSmiles": "C1(=CC=CC=C1)\\C=C\\C1=CC=CC=C1",
    "sameConnectivity": true,
    "sameStructure": true,
    "status": "ok",
    "stereoDifference": false
  },
  "ok": true,
  "tool": "name2structure"
}
```

`sameStructure` is isomeric canonical equality; `sameConnectivity` compares after `Chem.RemoveStereochemistry`; `stereoDifference` is `sameConnectivity && !sameStructure`. Limitation: the name is resolved by OPSIN only, so an unparsable name yields `status: "unparsed"` with null comparison fields even when the given SMILES is valid.

---

## reconstruct.py -- deterministic reaction reconstruction

Wraps `rgroup.py`: template JSON is either `{"reactants":["SMILES"],"products":["SMILES"]}` or objects with `{"smiles","label"}`. Substituent keys `"1"`, `"R1"`, `"r1"`, `"[*:1]"` and `"[1*]"` are all label 1; a single unlabelled dummy may also be addressed as `"R"`. A bare `"H"` substituent is accepted and means the hydrogen atom `"[H]"`. `assemble-batch` is the efficient path: one process assembles every enumerated example.

### `stats`

```bash
python -X utf8 reconstruct.py stats --template '{"reactants": ["*C(=O)NN=CC(F)(F)F", "N#CN"], "products": ["*C(=O)N1NC(C(F)(F)F)N=C1N"]}' --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "stats",
  "data": {
    "ambiguous": false,
    "dummyCount": 2,
    "hint": "pass --substituents keyed by label, e.g. 1",
    "labels": [
      "1"
    ],
    "unlabeledDummyCount": 2
  },
  "ok": true,
  "tool": "reconstruct"
}
```

Counts dummies across both sides; `labels` are the keys to pass to `--substituents`. Limitation: `dummyCount` is per template molecule, so the same R group drawn on the reactant and the product side counts twice.

### `assemble`

```bash
python -X utf8 reconstruct.py assemble \
    --template '{"reactants": ["*C(=O)NN=CC(F)(F)F", "N#CN"], "products": ["*C(=O)N1NC(C(F)(F)F)N=C1N"]}' \
    --substituents '{"1":"c1ccccc1"}' --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "assemble",
  "data": {
    "dummiesReplaced": 2,
    "method": "chemdata_reconstruct/1",
    "problems": [],
    "products": [
      "NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1"
    ],
    "reactants": [
      "O=C(NN=CC(F)(F)F)c1ccccc1",
      "N#CN"
    ],
    "reactionSmiles": "O=C(NN=CC(F)(F)F)c1ccccc1.N#CN>>NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1",
    "substituents": {
      "1": "c1ccccc1"
    },
    "template": {
      "products": [
        "*C(=O)N1NC(C(F)(F)F)N=C1N"
      ],
      "reactants": [
        "*C(=O)NN=CC(F)(F)F",
        "N#CN"
      ]
    },
    "valid": true
  },
  "ok": true,
  "tool": "reconstruct"
}
```

Substitution is explicit graph manipulation in `rgroup.py` (group attaches through its atom 0), then every product is RDKit-sanitised and canonicalised. This reproduces the real OpenChemIE example: product `NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1`. Limitation: only dummy replacement is modelled - no reagents/catalysts are added, and a substituent SMILES is attached at its first atom (put the attachment dummy on the atom you want, e.g. `CC[*]` attaches through the second carbon).

```bash
python -X utf8 reconstruct.py assemble \
    --template '{"reactants": ["[1*]C([2*])=O"], "products": ["[1*]C(=O)[2*]"]}' \
    --substituents '{"1":"c1ccccc1","2":"CC"}' --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "assemble",
  "data": {
    "dummiesReplaced": 4,
    "method": "chemdata_reconstruct/1",
    "problems": [],
    "products": [
      "CCC(=O)c1ccccc1"
    ],
    "reactants": [
      "CCC(=O)c1ccccc1"
    ],
    "reactionSmiles": "CCC(=O)c1ccccc1>>CCC(=O)c1ccccc1",
    "substituents": {
      "1": "c1ccccc1",
      "2": "CC"
    },
    "template": {
      "products": [
        "[1*]C(=O)[2*]"
      ],
      "reactants": [
        "[1*]C([2*])=O"
      ]
    },
    "valid": true
  },
  "ok": true,
  "tool": "reconstruct"
}
```

Multi-dummy ChemEAGLE-style template. Note the chemistry: groups attach through their atom 0, so `"2":"CC"` is an *ethyl* group and the product is propiophenone `CCC(=O)c1ccccc1`; use `"2":"C"` to get the acetophenone `CC(=O)c1ccccc1`. Limitation: the tool reports the computed structure and never special-cases an R group as an acyl/methyl abbreviation.

### `assemble-batch`

```bash
python -X utf8 reconstruct.py assemble-batch --cases '[{"id": "a", "template": {"reactants": ["*C(=O)NN=CC(F)(F)F", "N#CN"], "products": ["*C(=O)N1NC(C(F)(F)F)N=C1N"]}, "substituents": {"1": "c1ccccc1"}}, {"id": "b", "template": {"reactants": ["*C(=O)NN=CC(F)(F)F", "N#CN"], "products": ["*C(=O)N1NC(C(F)(F)F)N=C1N"]}, "substituents": {"1": "Cc1ccccc1"}}, {"id": "broken", "template": {"reactants": ["notasmiles"], "products": ["C"]}, "substituents": {}}]' --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "assemble-batch",
  "data": {
    "failedCount": 1,
    "okCount": 2,
    "results": [
      {
        "id": "a",
        "problems": [],
        "products": [
          "NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1"
        ],
        "reactants": [
          "O=C(NN=CC(F)(F)F)c1ccccc1",
          "N#CN"
        ],
        "reactionSmiles": "O=C(NN=CC(F)(F)F)c1ccccc1.N#CN>>NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1",
        "valid": true
      },
      {
        "id": "b",
        "problems": [],
        "products": [
          "NC1=NC(C(F)(F)F)NN1C(=O)Cc1ccccc1"
        ],
        "reactants": [
          "O=C(Cc1ccccc1)NN=CC(F)(F)F",
          "N#CN"
        ],
        "reactionSmiles": "O=C(Cc1ccccc1)NN=CC(F)(F)F.N#CN>>NC1=NC(C(F)(F)F)NN1C(=O)Cc1ccccc1",
        "valid": true
      },
      {
        "error": {
          "code": "invalid_smiles",
          "hint": "check valence, ring closures and element symbols",
          "message": "RDKit cannot parse template reactants[0] SMILES 'notasmiles'"
        },
        "id": "broken",
        "problems": [
          {
            "index": 2,
            "message": "RDKit cannot parse template reactants[0] SMILES 'notasmiles'",
            "side": "case"
          }
        ],
        "products": [],
        "reactants": [],
        "reactionSmiles": null,
        "valid": false
      }
    ]
  },
  "ok": true,
  "tool": "reconstruct"
}
```

One call assembles every case; a bad case is reported in place with `valid: false` and an `error` object instead of failing the whole batch. Limitation: `okCount` counts cases whose assembly is RDKit-valid, not cases chemically verified against the figure.

### `check`

```bash
python -X utf8 reconstruct.py check \
    --template '{"reactants": ["*C(=O)NN=CC(F)(F)F", "N#CN"], "products": ["*C(=O)N1NC(C(F)(F)F)N=C1N"]}' \
    --substituents '{"1":"c1ccccc1"}' \
    --concrete '{"reactants": ["O=C(NN=CC(F)(F)F)c1ccccc1", "N#CN"], "products": ["NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1"]}' --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "check",
  "data": {
    "assembled": {
      "products": [
        "NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1"
      ],
      "reactants": [
        "N#CN",
        "O=C(NN=CC(F)(F)F)c1ccccc1"
      ]
    },
    "concrete": {
      "products": [
        "NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1"
      ],
      "reactants": [
        "N#CN",
        "O=C(NN=CC(F)(F)F)c1ccccc1"
      ]
    },
    "consistent": true,
    "differences": []
  },
  "ok": true,
  "tool": "reconstruct"
}
```

`consistent` compares the assembled canonical sides with the concrete reaction; `differences` entries are `{side, expected (concrete), actual (assembled)}`. Limitation: comparison is a multiset of canonical SMILES, so it verifies structures only - conditions, yields and labels are not checked.

### `derive`

```bash
python -X utf8 reconstruct.py derive \
    --template '{"reactants": ["*C(=O)NN=CC(F)(F)F", "N#CN"], "products": ["*C(=O)N1NC(C(F)(F)F)N=C1N"]}' \
    --concrete '{"reactants": ["O=C(NN=CC(F)(F)F)c1ccccc1", "N#CN"], "products": ["NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1"]}' --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "derive",
  "data": {
    "matches": [
      {
        "concreteIndex": 0,
        "isHydrogen": false,
        "label": "1",
        "side": "reactants",
        "substituentSmiles": "c1ccccc1",
        "templateIndex": 0
      },
      {
        "concreteIndex": 0,
        "isHydrogen": false,
        "label": "1",
        "side": "products",
        "substituentSmiles": "c1ccccc1",
        "templateIndex": 0
      }
    ],
    "substituents": {
      "1": "c1ccccc1"
    },
    "warnings": []
  },
  "ok": true,
  "tool": "reconstruct"
}
```

Reverse-assigns each template dummy from the concrete reaction using `rgroup.reverse_rgroup` template-core matching; the returned `substituents` can be fed straight back into `assemble`. Limitation: it needs a concrete molecule containing the dummy-free template core; hydrogen substituents come back as `"[H]"` (and both `"[H]"` and `"H"` are accepted on input).

---

## evidence.py -- verbatim quote verification and bookkeeping

`verify` normalises whitespace and checks whether the quote is a substring of the pypdf-extracted page text; otherwise a word-sequence difflib ratio over candidate windows decides `partial` (ratio >= 0.85) and returns the closest page fragment.

### `verify`

```bash
python -X utf8 evidence.py verify --pdf paper.pdf --page 1 \
    --quote "a broad substrate scope, good product yields, and atom economy" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "verify",
  "data": {
    "bestSnippet": "a broad substrate scope, good product yields, and atom economy",
    "pageNumber": 1,
    "partial": false,
    "quoteLength": 62,
    "ratio": 1.0,
    "reason": "verbatim_match",
    "supported": true
  },
  "ok": true,
  "tool": "evidence"
}
```

Verbatim match: `supported: true`, `ratio: 1.0`, and `bestSnippet` is the matched page text. Limitation: PDF ligatures (e.g. `triﬂuoromethyl`) and soft hyphens survive extraction, so a quote copied from a rendered PDF may be `partial` instead of `supported`.

```bash
python -X utf8 evidence.py verify --pdf paper.pdf --page 1 \
    --quote "a broad substrate scope, good product yields, and atom conservation" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "verify",
  "data": {
    "bestSnippet": "a broad substrate scope, good product yields, and atom economy.",
    "pageNumber": 1,
    "partial": true,
    "quoteLength": 67,
    "ratio": 0.9077,
    "reason": "partial_match",
    "supported": false
  },
  "ok": true,
  "tool": "evidence"
}
```

One changed word -> not a substring, but word-overlap ratio 0.9077 >= 0.85, so `partial: true` with the closest page fragment.

```bash
python -X utf8 evidence.py verify --pdf paper.pdf --page 1 \
    --quote "the catalyst was recycled five times without loss of activity" --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "verify",
  "data": {
    "bestSnippet": "which provides a novel and eﬃcient process for",
    "pageNumber": 1,
    "partial": false,
    "quoteLength": 61,
    "ratio": 0.2804,
    "reason": "no_match",
    "supported": false
  },
  "ok": true,
  "tool": "evidence"
}
```

An invented quote comes back `supported: false`, `partial: false` with a low ratio. Limitation: `bestSnippet` for a very dissimilar quote is the best local alignment of common words, so it is not necessarily a meaningful sentence; always check `supported`/`partial` first.

### `record`

```bash
python -X utf8 evidence.py record --path evidence.json --pdf paper.pdf --page 1 \
    --quote "a broad substrate scope, good product yields, and atom economy" --kind reaction --id R1 --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "record",
  "data": {
    "record": {
      "id": "R1",
      "kind": "reaction",
      "page": 1,
      "partial": false,
      "pdfSha256": "8e53c6df0d329c098a87e43b2a09c6611862e055517bc7c542a3cd64b99b30ce",
      "quote": "a broad substrate scope, good product yields, and atom economy",
      "ratio": 1.0,
      "supported": true
    },
    "totals": {
      "partial": 0,
      "records": 1,
      "supported": 1,
      "unsupported": 0
    }
  },
  "ok": true,
  "tool": "evidence"
}
```

Verifies and persists `{id, kind, page, quote, supported, partial, ratio, pdfSha256}`; repeats are deduped on `(id, page, normalised quote)` and return the stored record. `pdfSha256` pins the evidence to the exact PDF bytes. Limitation: `kind` must be one of `reaction|condition|structure|yield`, and no cross-check against the review package is performed.

### `list`

```bash
python -X utf8 evidence.py list --path evidence.json --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "list",
  "data": {
    "records": [
      {
        "id": "R1",
        "kind": "reaction",
        "page": 1,
        "partial": false,
        "pdfSha256": "8e53c6df0d329c098a87e43b2a09c6611862e055517bc7c542a3cd64b99b30ce",
        "quote": "a broad substrate scope, good product yields, and atom economy",
        "ratio": 1.0,
        "supported": true
      }
    ],
    "totals": {
      "partial": 0,
      "records": 1,
      "supported": 1,
      "unsupported": 0
    }
  },
  "ok": true,
  "tool": "evidence"
}
```

Records in insertion order plus totals. Limitation: records are never edited or deleted by the tool; a wrong quote must be removed by hand from the JSON file.

### `audit`

```bash
python -X utf8 evidence.py audit --path evidence.json --json
```

Captured `stdout` (exit 0, pretty-printed; the real stdout is one compact line):

```json
{
  "command": "audit",
  "data": {
    "partial": 0,
    "records": 1,
    "supportRate": 1.0,
    "supported": 1,
    "unsupported": 0,
    "unsupportedRecords": []
  },
  "ok": true,
  "tool": "evidence"
}
```

`supportRate = supported / records`; `unsupportedRecords` lists the records that are neither supported nor partial. Limitation: an empty/absent evidence file audits as zero records with `supportRate: 0.0`, not as an error, so the agent must not read that as a failure.

---

## Limitations that matter most

1. **`reconstruct.py` models dummy replacement only.** No reagents, catalysts, solvents, stoichiometry or atom mapping are inferred; substituent SMILES attach at their atom 0, so `"2":"CC"` is ethyl and `"2":"C"` is methyl.
2. **`name2structure.py` depends on a local java + OPSIN jar.** Without them the tool fails with `provider_not_configured` (never guesses); OPSIN also cannot resolve many trivial/trade names, and unresolved names stay `unparsed`.
3. **`evidence.py` verifies text, not meaning.** Extraction artefacts (ligatures, hyphenation, reading order, image-only pages) can downgrade a real quote to `partial`/unsupported, and a `supported` quote only proves the text is on that page - not that it supports the claimed value.
4. **`registry.py` is bookkeeping, not validation.** It detects label/structure conflicts among recorded entries, but it cannot know about structures the agent never recorded and does not check reaction stoichiometry.
