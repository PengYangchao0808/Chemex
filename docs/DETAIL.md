# ChemData — bundle detail

ChemData V0.1.0 turns paper/workbook chemistry into **reviewable, provenance-carrying data**:
an agent extracts a frozen `ReviewPackage`, a human confirms or corrects it one keystroke at a
time, and every correction is an append-only event that produces a new revision. RDKit-backed
tools do the deterministic chemistry locally. Extraction, review, import and export are offline;
no network call is made by default, and data leaves the machine only through the **opt-in**
`chemdata_ocsr` tool when you configure an OCSR endpoint and key.

This page is the user-facing summary. Functional behaviour lives here because the bundle does
not ship a preview illustration (adding an image asset is outside this bundle's V0.1.0 scope).

## What it does

- **Chemistry tools** (Host Tools, `chemdata_*`) wrap bundled Python scripts that use RDKit,
  pypdf and optional OCSR providers. Every call returns structured JSON or a precise error code
  (`python_unavailable`, `file_missing`, `provider_not_configured`, `timeout`, …). Nothing is
  guessed and no tool reports a fake success.
- **Review packages** are validated against the frozen `contracts/` schemas before they are
  stored, then kept as an **immutable machine baseline** (revision 1). Human corrections are new
  records (revision 2, 3, …); revision 1 stays retrievable byte-for-byte.
- **Human review** is the only source of `human_confirmed`. The Review Workbench talks to the
  Host over an owner-only Connection RPC channel (`/chemdata`); the agent tool
  `chemdata_review` is read-only (`list`/`get`/`stats`) plus `action:"note"`, and answers
  `human_only_action` for every data-changing action (`edit`/`add`/`delete`/`confirm`/`reject`/
  `defer`/`reopen`). Only a human Workbench event can change stored data, and each change is
  audited as `before`/`after` on an append-only event.
- **Learning loop**: review events are classified into the contract's error categories; repeated
  failures propose deterministic improvement candidates. A candidate becomes `approved` only
  after a passing regression run, and even then `apply` writes a **suggestion file** under
  `<workspaceRoot>/generated-tools/candidates/`. It never edits `skills/` or `benchmark/`.
- **Exports** carry `paperId`, `runId`, `revision` and a sha256 `manifest.json` for every file.

## Host tools

| Tool | Purpose |
|---|---|
| `chemdata_chem` | validate / canonicalize / formula / mass / InChI / reaction-check / same-structure / substructure / MCS / Molfile↔SMILES |
| `chemdata_normalize` | temperature, time, yield, pressure, concentration, equivalents, amount → `raw` + typed `value`/`operator`/`unit` |
| `chemdata_rgroup` | expand, reverse-assemble, reverse-rgroup, detect-dummies |
| `chemdata_render` | molecule/reaction → theme-neutral SVG (`currentColor`) |
| `chemdata_document` | PDF pages/text/search/sha256/inspect/render-page/crop (local files only) |
| `chemdata_ocsr` | structure detection; reports `provider_not_configured` when no endpoint/key is configured |
| `chemdata_import` | validate a ReviewPackage file and import it as the immutable baseline |
| `chemdata_review` | list/get/stats plus `note` only; every data-changing action answers `human_only_action` |
| `chemdata_export` | review-package, experiments, ml-dataset, rph, xlsx |
| `chemdata_task` | build a contract-valid TaskSpec from an argument or a folder of sources |
| `chemdata_feedback` | classify errors, propose/gate/list candidates, export the training set |

The `chemdata` skill (name `chemdata`) is registered at the same time and loads its references
from the installed bundle; its body is `skills/chemdata/SKILL.md`.

## Workflow

1. Create a `TaskSpec` (goal, inputs + sha256, constraints, output contract).
2. The agent extracts and imports a `ReviewPackage`: the machine baseline becomes revision 1.
3. A chemist reviews in the workbench. Each action is a `ReviewEvent`
   (`confirm`/`edit`/`reject`/`defer`/`next`/`add`/`delete`/`reopen`) with `elapsedMs` and an
   optional contract error category. Mutating actions create a new revision; an edit bumps the
   target's own `revision`; a **template edit re-opens every dependent experiment**
   (`needs_review`, affected ids returned).
4. Exports are produced from one revision at a time; every file is listed with its sha256.
5. Repeated corrections can be proposed as candidates, approved by a regression run and applied
   as suggestion patches for a human to implement.

Review statistics: `verified / total`, VRPH (verified experiments ÷ hours derived from human
event `elapsedMs`) and per-category error counts are computed from the event ledger.

## Data contract and provenance

- Three frozen contracts only: `TaskSpec`, `ReviewPackage`, `ReviewEvent` in `contracts/`.
  `src/schema.js` validates against those files; no variant copies exist.
- Measures keep `raw` verbatim plus parsed `value`/`operator`/`unit`; `"<10%"` is value 10 with
  operator `<`, never 10.
- Machine-generated fields carry a machine status; only human events produce `human_confirmed`.
- Invariants actually enforced by the store at write time: stable unique ids never reused across
  revisions; a page-less evidence anchor requires a package `SEED_ROW_ANCHOR` flag; an agent
  actor cannot write `human_confirmed`; the revision-1 machine baseline is immutable; confirmed
  elements need evidence refs. Literature-vs-inference separation is a **policy**, not a value
  diff: the agent tool cannot edit/add/delete, every human change is audited as `before`/`after`,
  and the `rph` export emits literature facts only. The store does not attempt to detect
  mechanistic inference.
- Because the contract's `provenance` object forbids extra fields, `confirmedBy`-style data is
  stored in the side record `packages_index.confirmations` and repeated in a visible
  `HUMAN_REVIEW` package flag on the new revision.
- Storage lives in the DSH storage domain `chemdata_review` under
  `$DSH_HOME/storages/chemdata_review/` (per-record JSON, atomic writes). Tables:
  `review_packages`, `review_events`, `packages_index`, `feedback_candidates`, `export_jobs`.

## Review Workbench RPC (`/chemdata`)

`reviews/list`, `review/get`, `review/apply`, `review/stats`, `review/reopen`,
`render/template`, `chem/validate`, `document/text`, `export`. Each answers
`{ok:true,value}` or `{ok:false,error:{code,message,details}}`; **every** endpoint requires the
profile owner connection and rejects an absent/unknown peer with `unauthorized`.
`document/text` returns page text only for an explicitly attached PDF path (or
`source_not_attached` when the request names a paper with no attachment). Export requests are
resolved under `<workspaceRoot>/exports`; anything escaping it answers
`path_outside_workspace`.

## Limitations (read before trusting output)

- **No paper PDFs or SI files are attached in this workspace.** The published demo package carries
  6 evidence anchors (the local-corpus p05 package carried 14; measured on the local corpus) and they
  are **seed-row anchors** (`sourcePath` + `sheet` + `row` + `entry`) into the source workbook,
  flagged `SEED_ROW_ANCHOR`. They are provenance evidence, **not** page-level proof; page numbers and
  quotes are never invented. Attach the PDFs/SI to upgrade them.
- No local paper metadata (title/journal/year), yield basis, stereochemistry assignment or SI
  tables exist locally; those fields stay `null` / `not_reported` with flags.
- Literature facts only: mechanism, activated species and pathway graphs are out of scope for
  V0.1.0 (downstream RPH modules build those).
- `chemdata_ocsr` is the only network path: it POSTs the image to the configured endpoint
  (`ocsrEndpointEnv`, default `CHEMDATA_OCSR_ENDPOINT`) using the key named by `ocsrApiKeyEnv`
  (default `CHEMDATA_OCSR_KEY`). Without both it reports `provider_not_configured` and makes no
  call. Every other tool is offline.
- `xlsx` export needs `openpyxl` in the configured Python. Without it the export writes CSV
  fallbacks and returns `xlsx_unavailable`; it never fabricates an `.xlsx`.
- The Host half needs the Python interpreter (`config.pythonPath`, default
  `<python>`). If it is missing, chemistry tools answer `python_unavailable` and
  the review/export tools still work.

## Configuration

`pythonPath`, `chemdataRoot` (optional root holding `skills/chemdata/scripts`), `workspaceRoot`
(exports and generated suggestion files), `ocsrEndpointEnv`, `ocsrApiKeyEnv`, `maxConcurrency`,
`timeoutMs`, `feedbackThreshold`.

## Install and smoke test

```powershell
plugin_manager {"action":"install_bundle","target":"<checkout>"}
```

Then check `Tool.listTools` for `chemdata_chem`, call `chemdata_render`, and open the
ChemData review panel in the sidebar. A restart is required after changing Host JavaScript.
