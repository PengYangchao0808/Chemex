# Lesson: contract shape — the first real live run failed on JSON shape, not chemistry

Source: the V0.1.1 first real live run (`benchmark/runs/B00-chemu-dev`, 2026-12-03), direct-prediction
arm, 8 real ChEMU patent-example tasks. **6 of 8 packages were rejected by the frozen contract before
any chemistry was scored; the remaining 2 never returned (HTTP 429).** This is the first error class a
new extraction configuration hits, so it is checked first. Matching reference:
`references/package-skeleton.md`.

## 1. `coverage[].kind` is required and was omitted
**Failure.** Every rejected package wrote `coverage: [{"sourceId": "...", "status": "processed"}]`.
The contract requires `kind` (`main_text | si | table | figure | scheme | other`).
**Detect.** Any coverage entry without `kind`.
**Fix.** Add `kind: "main_text"` for a text source; `si` for supporting information; `table` for a
workbook row source.
**Check.** Every coverage entry has all three of `sourceId`, `kind`, `status`.

## 2. `measure.operator` sent as `null`
**Failure.** Qualitative readings were emitted as
`{"raw": "room temperature", "value": null, "operator": null, "unit": null}`. `operator` is an enum,
not a nullable field, so the whole `conditions.temperature` subschema fails.
**Detect.** Any `operator` that is JSON `null`.
**Fix.** Omit the key when no operator exists (`{"raw": "16 hours", "value": 16, "unit": "h"}`); use
`"not_reported"` only when the source explicitly says the value is not reported.
**Check.** No measure object contains `"operator": null`.

## 3. `evidence[].id` instead of `evidenceId`
**Failure.** Four packages used `id`, and the contract has `additionalProperties: false`, so each
evidence entry produced two errors (`evidenceId` missing, `id` unexpected).
**Detect.** Any evidence entry whose key set is not `{evidenceId, kind, anchor}` plus optional
`quote`/`text`/`checksum`.
**Fix.** One spelling only: `evidenceId`.
**Check.** No `id` key anywhere inside `evidence[]`.

## 4. Identifiers containing spaces or paths
**Failure.** `experimentId: "exp_Example 51-5"` and
`coverage.sourceId: "benchmark/fixtures/chemu/source/chemu-0005.txt"` both violate
`^[A-Za-z0-9][A-Za-z0-9_.:-]*$`.
**Detect.** Any id with a space, slash, or a leading non-alphanumeric character.
**Fix.** sanitate the label (`exp_51-5`), and use the bare file stem for `sourceId`; put the path in
`evidence[].anchor.sourcePath`, which is a free string.
**Check.** Every id matches the pattern; every file path lives in an anchor, never in an id.

## 5. HTTP 429 from the shared model route
**Failure.** With concurrency 2 the route rate-limited 2 of 8 calls; both tasks recorded
`command_failed` and zero usage. That is an environment/transport event, not a model result.
**Detect.** `errorKind: command_failed` whose error text carries `HTTP 429`.
**Fix.** Serialise live runs (`concurrency: 1`) and let the direct runner retry with backoff; record the
attempt count on the task.
**Check.** A 429 never silently counts as a wrong answer — it is excluded from accuracy denominators and
reported as a run-health failure.

## What this lesson says about attribution
These five classes are **shape/transport**, not chemistry. They belong to the prompt + this skill + the
runner, and they are fixed once for every arm. Only once a package validates does a mismatch against
gold say anything about extraction ability. Do not read the first live run's zero score as "the model
cannot extract chemistry"; read it as "the contract was not stated operationally enough".
