# ChemData contracts (frozen for v0.1.0)

Three contracts only. Do not add a fourth. Do not grow these into a knowledge graph.

| Contract | Direction | Producer → Consumer | Schema |
|---|---|---|---|
| `TaskSpec` | human goal → agent | Workbench/CLI → DSH agent | [`task-spec.schema.json`](./task-spec.schema.json) |
| `ReviewPackage` | agent extraction → reviewer | DSH agent → Review Workbench / export | [`review-package.schema.json`](./review-package.schema.json) |
| `ReviewEvent` | reviewer action → learning loop | Workbench → feedback compiler/store | [`review-event.schema.json`](./review-event.schema.json) |

`contracts/` is the single source of truth. `skills/chemdata/schemas/review-package.schema.json`
and `src/schema.js` must load/validate against these files rather than copy divergent variants.

## Six data invariants

1. Every `Experiment` and `Outcome` has a stable id, unique within the package, and ids are never
   reused across revisions.
2. Every confirmed key field has either an `EvidenceAnchor` or an explicitly reviewed
   `not_reported` status. Absence is recorded, never implied.
3. Literature facts cannot be overwritten by mechanistic inference. ChemData stores what the paper
   reports; RPH modules build activated species / competing paths / mechanism graphs downstream.
4. A machine (`actor: "agent"`) can never set `human_confirmed`. Only `actor: "human"` events can.
5. The machine extraction baseline is immutable. Human corrections create a new revision; the
   original `ReviewPackage` stays retrievable byte-for-byte.
6. Every export carries `paperId`, `runId`, `revision`, so any exported row resolves to one reviewed
   version.

## Conventions

- `paperId`: `p03`-style slugs from the paper index (`benchmark/fixtures/nitrone-3plus2/papers.json`).
- `runId`: benchmark/production run id, e.g. `B02-p03-r1`.
- Element ids: `tpl_*`, `exp_*`, `out_*`, `ev_*`, `flag_*`, `evt_*`.
- Measures keep `raw` verbatim plus parsed `value`/`operator`/`unit`; `"<10%"` is not `10`.
- Units canonicalised only in parsed form: °C, h, min, mol/L, %, equiv.
- `scope` (`single_step` / `sequence` / `global`) may only be filled from textual evidence, never
  inferred from the number alone.
- Unknown/absent values use `null` plus a flag, never a guessed value.
- Evidence anchors: `page` (+ optional normalized `bbox`) when a PDF exists. For imported spreadsheets or
  unpaginated sources, a structured locator (`sourcePath` + `sheet`/`row`/`cell` or `entry`) is valid and
  MUST carry a `SEED_ROW_ANCHOR` flag. Page-less anchors are provenance evidence, never page-level proof;
  a page number is never invented.

## Validation

- JSON Schema draft 2020-12. Browser and Node validate structural shape; the store additionally
  enforces invariants 1–6 at write time.
- Round-trip rule: any `ReviewPackage` accepted by the store must validate against
  `review-package.schema.json` after export.
