# ReviewPackage contract skeleton — shape traps that cost real runs

**Load when** you are about to emit a ReviewPackage and need the frozen shape checklist.
**Load when not** the package was already validated by the contract validator in this run.


Owner: this reference. Added in V0.1.1 after the first **real** live runs: 6 of 8 direct-arm tasks
failed the frozen contract on *shape alone*, before any chemistry could be scored. The numbers in
this file are the observed failure counts from those runs (`benchmark/runs/B00-chemu-dev`,
tickets `ET-*` in `ERROR_ANALYSIS.jsonl`); they are not estimates.

Read this **before emitting the final JSON**, and run the self-check at the end.

## 1. The skeleton

Copy the shape, replace the values with what you actually extracted:

```json
{
  "schemaVersion": "0.1.0",
  "paperId": "<TaskSpec paperId>",
  "runId": "<paperId>-r1",
  "revision": 1,
  "templates": [],
  "experiments": [{
    "experimentId": "exp_1",
    "paperId": "<paperId>",
    "entryLabel": "1",
    "conditions": {
      "temperature": {"raw": "80 C", "value": 80, "operator": "=", "unit": "C"},
      "time": {"raw": "16 h", "value": 16, "operator": "=", "unit": "h"},
      "solvent": [{"name": "toluene"}]
    },
    "status": "machine",
    "evidenceRefs": ["ev_1"],
    "flags": [],
    "revision": 1
  }],
  "outcomes": [{
    "outcomeId": "out_1",
    "experimentId": "exp_1",
    "role": "desired",
    "status": "machine",
    "product": {"name": "<verbatim product name>"},
    "yield": {
      "raw": "82%",
      "measure": {"raw": "82%", "value": 82, "operator": "=", "unit": "%"},
      "basis": "unknown",
      "scope": "single_step"
    },
    "evidenceRefs": ["ev_1"]
  }],
  "evidence": [{
    "evidenceId": "ev_1",
    "kind": "text",
    "anchor": {"sourcePath": "<declared input path>", "entry": "1"},
    "quote": "<exact substring of the source>"
  }],
  "coverage": [{"sourceId": "chemu-0000", "kind": "main_text", "status": "processed"}],
  "flags": [],
  "provenance": {
    "modelId": "<model id>",
    "skillVersion": "<skill version or none>",
    "toolVersions": [],
    "generatedToolRefs": [],
    "createdAt": "<ISO-8601 UTC>"
  }
}
```

An honest partial answer is still a valid package: `experiments: []`, `outcomes: []`,
`evidence: []`, and a `coverage` entry with `"status": "skipped"` and a `note` saying why.
Never pad a package with invented entries to look complete.

## 2. The seven traps observed in the first live run

| Trap | What the schema requires | Failure it caused | Tacit fix |
|---|---|---|---|
| `coverage[].kind` omitted | required enum `main_text \| si \| table \| figure \| scheme \| other` | 6/6 contract-invalid tasks | always state `kind` |
| `coverage[].sourceId` set to a path | id pattern `^[A-Za-z0-9][A-Za-z0-9_.:-]*$` | 1 task | use the file stem (`chemu-0005`), never a path |
| `measure.operator: null` | `operator` is an **enum**; it is not nullable | 3 tasks | omit `operator` entirely when there is none, or use `not_reported` for a stated non-report |
| `evidence[].id` instead of `evidenceId` | `evidenceId` is required, no extra keys | 4 tasks | one spelling: `evidenceId` |
| ids containing spaces (`exp_Example 51-5`) | id pattern | 1 task | `exp_51-5`, `exp_` + a sanitised label |
| `value: null` with a qualitative reading (`RT`) | allowed (`value` is nullable) | 1 task failed only because `operator` was null | keep `raw`, leave `value` null, omit `operator` |
| `unit` from prose (`hours`) | any string is allowed, but scoring normalises to `h`/`min` | not fatal, loses accuracy | run `chemdata_normalize` and use its unit |

## 3. Nullable fields — get this exactly right

- `measure.value` — `number | null` → null is legal (qualitative / not stated).
- `measure.unit` — `string | null` → null is legal.
- `measure.operator` — **enum only**. Omit the key rather than sending null.
- `conditions.temperature` / `.time` / `.concentration` / `.scale` — object **or null**.
- `product.smiles` — `string | null`; `product.name` is required. No SMILES is a valid answer.
- `outcome.yield` — object; `raw` and `measure` are required inside it.

## 4. Self-check (binary, run before emitting)

1. `coverage[]` has at least one entry and every entry has `sourceId`, `kind`, `status`.
2. `sourceId` values match `^[A-Za-z0-9][A-Za-z0-9_.:-]*$` (no `/`, no spaces).
3. Every `experimentId` / `outcomeId` / `evidenceId` matches the same id pattern.
4. No `measure` object contains `"operator": null`.
5. Every `evidenceRefs` id exists in `evidence[]`, and every evidence entry has `kind` + `anchor`.
6. Every evidence `quote` is an exact substring of the declared source (never paraphrased).
7. `product.name` present on every outcome; no invented SMILES.
8. `provenance` has all five required fields and `createdAt` is ISO-8601 UTC.

A package that fails any of these is not a result — emit the honest partial package instead.
