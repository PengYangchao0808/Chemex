# ChemData V0.1.0 — independent release verification

**Verdict: READY-WITH-FIXES. 0 P0, 4 P1, 10 P2.**

**Publication-boundary note (2026-12-01).** This audit ran on the pre-publication tree, including the
**local-only** 15-paper / 47-experiment corpus (which is git-ignored and absent from a clean clone).
Its raw test counts are historical measurements. After publication the shipped demo is the **6-entry
p05 package**, and a clean clone additionally **skips** the tests that genuinely need the local corpus
with `reason="full corpus is local-only and not published"`; no assertion was weakened to hide that.

Audited by a separate reviewer who did not build the bundle. I modified no source file; this is my only write.

**Audit snapshot:** `%TEMP%\chemdata-audit\snapshot` (frozen 2026-11-30T07:37:40-06:00; tree manifest
sha256 `023E57A54248318C6CDB6C23B4FABFAB2EF3E6AEE85506F1892B57E853A466AD`; per-file hashes in
`%TEMP%\chemdata-audit\snapshot-manifest.txt`). **The repo was being edited concurrently during this
audit** — `src/index.js` 07:32, `client/client.js` 07:18, `src/store.js` 07:23/`review.js` 07:21,
`src/rpc.js` 07:21, `docs/_verification_scope.tmp` appeared 07:35, and edits continued after the snapshot
(`tests/chemistry/test_normalize.py`, `skills/chemdata/scripts/normalize.py` at 07:39-07:40). Also, **another agent
installed and enabled the bundle in the desktop profile at ~07:33** (`~/.dsh/profiles/desktop/
node_modules/dsh-plugin-chemdata` → this checkout; the 11 `chemdata_*` tools and the `chemdata`
skill appeared live in this session mid-audit). I did not install/enable it. All findings below were
re-proved against the frozen snapshot; re-run them if the tree moved before release.

## Commands run (raw counts)

| Command (repo root) | Result |
|---|---|
| `node --test tests/contracts tests/review` | **74 pass, 0 fail, 0 skipped** (3.7 s) |
| `node --test "tests/ui/*.test.mjs"` | **35 pass, 0 fail, 0 skipped** |
| `python -m pytest tests/chemistry tests/skill tests/regression -q` | **134 passed, 0 skipped, 0 xfail** (4.8 s) |
| `python -m pytest tests/regression -q` | 74 passed — matches `benchmark/reports/pytest-junit.xml` `tests=74` |
| same three suites against the frozen snapshot | 73+1 fail (see P2-5), 35/35, 134/134 |
| re-check on the live tree at 07:42 (after further edits) | 74 pass, 35 pass, **137 passed**; all P1 repros still reproduce |
| `python -c "import openpyxl,rdkit,pypdf"` | openpyxl 3.1.5, rdkit 2026.03.3, pypdf 7.1.1 |

Skipped/xfail count: **0**. One conditional `pytest.skip` exists at `tests/chemistry/test_document.py:66`
(rasterizer-installed branch) but did not trigger.

Live-bundle checks (after the other agent enabled it): `Tool.listTools` exposed all 11 tools with the exact
`src/tools.js` schemas; the `chemdata` skill appeared in the skill catalog; `chemdata_review list` returned
the live p05 baseline (`sourceAvailable:false`, `sourceLabel:"seed row anchors (no paper PDF attached)"`);
`chemdata_chem canonicalize CCO` returned a real RDKit result.

## Fake-ctx load harness (the load/registration check)

`%TEMP%\chemdata-audit\fake-ctx.mjs` imports the real `index.js`, builds a minimal fake Cordis ctx
(`tools`, `skills`, `storageDomain.open`, `connection.rpc.handle`, `effect`, `logger`, `get`) and runs
`apply(ctx)`, then drives the real services end-to-end. Results (snapshot, deterministic):

- Named + default exports; `apply` async; `inject:['tools']`; `Config['~standard'].validate` works.
- Full ctx: **11 tools** (`chemdata_chem, normalize, rgroup, render, document, ocsr, import, review,
  export, task, feedback`), each with `name/description/parameters/output.schema/render/execute/timeoutMs`;
  **1 skill** (`chemdata`, 13,846-char content, `resourceBase` directory); **RPC `/chemdata`**; storage
  spec `{name:'chemdata_review',version:1,layout:'per-record',tables:[5]}` accepted; **no warnings**;
  **`apply()` resolves `undefined`** (Cordis rejects a non-function effect value — `cordis/src/fiber.ts:371`;
  the pre-07:32 tree returned an object here and was fixed mid-audit).
- Ctx with only `tools` (no storageDomain/skills/connection): **no throw**; 11 tools still registered;
  3 explicit warnings; `chemdata_review` answers `{ok:false,error:{code:'storage_unavailable'}}`.
  A bare `{tools}` ctx also does not throw.
- End-to-end through the fake ctx: import p05 → confirm one experiment over the owner RPC → revision 2,
  `verified:1`, **revision 1 byte-identical to the imported fixture**; export manifest carries
  `paperId/runId/revision`; duplicate ids, dangling `outcome.experimentId`, experiment/package paperId
  mismatch, and non-RFC-3339 `provenance.createdAt` are all rejected.
- No bare `@deepseek-ai/*` or `zod` import anywhere in `src/`, `client/`, `index.js`.

Storage-spec duck typing is safe against the installed implementation:
`dsh-storage-domain/src/index.ts:128` calls `tableSpec.valueSchema.parse(raw)` only; `defineDomain` validates
names/version/layout and (absent) global schema only — this spec passes.

## Findings

### P1 — wrong result or dishonest/insecure output

**P1-1. The agent tool can silently rewrite reported literature values, and the "invariant 3" claim is false.**
`src/tools.js:431-447` forwards `command:apply` events to `review.applyEvent` with `source:'agent'` for every
action except confirm/reopen/approve_template_patch — including `edit`, `add`, `delete`. `src/review.js:401-444`
applies an agent `edit` to any element; nothing checks invariant 3 ("literature facts cannot be overwritten by
machine inference") even though `src/store.js:14-20` says all six invariants are enforced at write time.
Repro: `node "%TEMP%\chemdata-audit\fake-ctx-snapshot.mjs"` → `probes.agentEditYield = {ok:true, revision:2}`;
a second `review/get` shows `out_10` yield rewritten from the fixture value to the agent-supplied `99%`.
The human then reviews/confirms the modified revision as if it were the paper's value. `docs/DETAIL.md:41`
describes the tool as "list/get/stats plus agent-side notes", understating this.
*Fix:* restrict the agent tool to `note/next/reject/defer` (or make agent `edit/add/delete` write an
`AGENT_EDIT` flag + require an unchanged-measure check for values backed by evidenceRefs); delete the
false invariant-3 claim if it is only a policy, or enforce it.

**P1-2. The workbench marks rows `human_confirmed` before the Host accepts, and never rolls back.**
`client/client.js:2465-2473` (`doConfirm`) writes the local status/VRPH first; `:2378-2421` keeps the event
queued on error and retries forever; `:950-975` (`acceptAck`) re-applies the local `statuses`/`fieldEdits`
even after replacing state with the server package. The Host legitimately rejects such confirmations
(verified: package-level confirm with one evidence-less experiment → `missing_evidence`; see
`%TEMP%\chemdata-audit\probe2.cjs`). Observed: UI still shows "confirmed" and an inflated confirmed count/VRPH
after `save failed`/`queued retry`. Expected: optimistic "confirming…", revert + visible error on rejection,
never count unacknowledged confirmations. *Fix:* keep pending status separate; on RPC error restore the
prior status and exclude the event from stats until acked.

**P1-3. RPC `export` is not owner-gated and accepts an absolute caller-controlled `outDir` → arbitrary file write.**
`src/rpc.js:48-52` (`assertOwner`) only rejects when `peer.principal.kind !== 'owner'` — a missing peer is
allowed, and the installed `PrincipalMap` has **only** `owner`, so the gate is vacuous in this DSH version.
`review/apply`/`review/reopen` call it; `review/get`, `reviews/list`, `render/template`, `chem/validate`
and **`export`** (`src/rpc.js:176-182`) do not. `export.js:397` uses the payload `outDir` verbatim.
Repro: fake-ctx `probes.exportAnyDir` (`outDir:%TEMP%\chemdata-audit-escape`) and `probes.noPeerRpc`
(both `ok:true`) wrote a real manifest/JSONL/CSV outside the configured workspace. *Fix:* gate every
endpoint (fail closed on missing peer) and resolve `outDir` under `config.workspaceRoot` with a prefix
check.

**P1-4. `SEED_ROW_ANCHOR` is declared mandatory but not enforced at import.**
`contracts/README.md:38-41` says a page-less anchor "MUST carry a `SEED_ROW_ANCHOR` flag"; `store.js:145-192`
only checks that `evidenceRefs` resolve, never the flag or whether the anchor is page/seed-row. Repro:
`probes.seedAnchorWithoutFlag` = `{ok:true}` for a package whose only evidence is
`{sourcePath, sheet, row}` with no flag, so a package can claim page-grade provenance that the contract
forbids accepting. *Fix:* in `checkPackageInvariants`, for every `anchor` without `page`, require a
package flag `code:'SEED_ROW_ANCHOR'` (and reject `anchor` with no supported locator).

### P2 — polish

1. **Element-id edit silently no-ops.** `src/review.js:416-425` builds `patched` then keeps
   `item[field] === patched[field]`, which is false after an id change, so the element is not replaced, yet
   a new revision is still written and success returned. Repro `probes.renameExperimentId`:
   `revision:3`, ids unchanged. *Fix:* match against the original id, or reject id-field edits.
2. **`docs/DETAIL.md:6` claims "no network access is used and no data leaves the machine"** while
   `chemdata_ocsr` POSTs images to a configured HTTP endpoint (`skills/chemdata/scripts/ocsr.py:30-31`;
   documented at `docs/DETAIL.md:96-97`). Scope the claim ("no network for extraction/rendering; OCSR is
   opt-in remote").
3. **Page-text evidence can never render.** Client requests `pageText: 'document/text'`
   (`client/client.js:1040`, used at `:2366`) but the Host channel has no `document/text` endpoint
   (`src/rpc.js:20-29`), so every page-anchored field shows "Page text unavailable … not_found"
   (`client/client.js:1636-1639`). `docs/WORKBENCH_UX.md:24` promises page text/crop. *Fix:* implement the
   endpoint or label it "not provided by this host".
4. **Benchmark report metadata contradicts itself.** `benchmark/reports/baseline-report.json:6-7` says
   `"notAModelResult": false, "containsModelScores": false`, and blocked run rows say `"hasScores": true`
   with all-null metrics (`:181-188` etc.); `capability-report.json` is identical. Human text in
   `BENCHMARK.md` is honest; machine consumers can misread these flags. *Fix:* `notAModelResult:true` for
   reports with no model run, `hasScores:false` when every metric is null.
5. **Environment-coupled test.** `tests/contracts/schema.test.js:101` asserts
   `REPO_ROOT.includes('dsh-plugin-chemdata')`, which fails for any renamed checkout/tarball extraction
   (reproduced: snapshot copy → 73 pass / 1 fail). *Fix:* derive the name from `package.json`.
6. **Owner-gate test asserts an unreachable state.** `tests/review/rpc.test.js:42-48` uses principal
   `{kind:'api'}`, which cannot exist here; the missing-peer bypass (P1-3) is untested. *Fix:* test the
   missing-peer case explicitly and mark non-owner peers UNVERIFIED.
7. **Packaging omissions.** `package.json:14-24` `files` omits `THIRD_PARTY_NOTICES.md` and
   `upstream.lock.json` (a packed install would drop the licence/upstream pins); `src/` and `skills/` ship
   `__pycache__/*.pyc` (stale, platform-specific). *Fix:* add both files; exclude `__pycache__`.
8. **OCSR key env mismatch.** `skills/chemdata/scripts/README.md:71` documents `CHEMDATA_OCSR_KEY`
   (`ocsr.py:51` default) but the DSH config default is `CHEMDATA_OCSR_API_KEY` (`src/index.js:43`), and
   `src/tools.js:344` always passes the latter. *Fix:* align names or document both.
9. **Client duplicate object key.** `client/client.js:2866-2867` defines `openCompeting` twice.
10. **Duplicate-event ack id mismatch.** `src/rpc.js:155` returns the request `eventId`, but
    `store.appendEvent` may store a derived id (`src/store.js:399-412`); the client's ack therefore points at
    an event that does not exist under that id. *Fix:* return `result.event.eventId`.

## Honesty / scientific-integrity checks (D)

- **No fabricated data found.** The evidence checksum `ec6ae00a…b40eaf` in the demo package equals the
  real SHA-256 of the local source workbook `data/[3+2]dataset-20261130.xlsx` (14,966 B; the workbook
  itself is **not published**), the two fixture workbooks
  match `docs/DATA_NOTES.md`, and the public six-entry p05 demo package carries `SEED_ROW_ANCHOR` +
  `MISSING_EVIDENCE` + `MISSING_YIELD_BASIS` flags with no page number or quote invented. (The same
  checks were run on the local-corpus 14-entry package before publication; those 14 entries are not
  shipped.) Live `reviews/list` reports
  `sourceAvailable:false` / "seed row anchors (no paper PDF attached)".
- No `TODO/FIXME/lorem/TBD` in shipped source; the only "placeholder" is the documented, blocked B00 runner
  command (`benchmark/configs/B00.json`, labelled `blockedBy`). No hardcoded page numbers; DOIs come from
  the source workbook via `gold-seed.json`.
- Benchmark scores: synthetic runs are `mode:"fixture"`, `notAModelResult:true`, `synthetic:true`, and
  `pipeline-validation.json` states they are not model results; live runs are `status:"blocked"` with null
  metrics and a `MISSING_CREDENTIAL` blocking reason; external RxnMiner numbers are under `referenceOnly`
  with "must never be quoted as ours". Only the flag inconsistency P2-4 was found.
- Client truth states are explicit: MOCK banner, "Source not attached", "No evidence recorded", seed-row is
  described as provenance not page proof (`client/client.js:1484-1656`). No `dangerouslySetInnerHTML`,
  `innerHTML`, `eval`, or `document.write`; SVG is rendered through `<img src="data:image/svg+xml,…">`
  (`:1699-1711`), and React escapes all package text — no HTML injection path found.

## What I could not verify

- **Live GUI client/slots and RPC over a real browser peer.** Client-side `cordis_inspect` timed out in an
  earlier session; I did not retry from a page-connected state. The RPC handler was exercised only with
  fabricated `peer` objects; the real `PrincipalMap` has one principal kind (`owner`), so non-owner
  behaviour is untestable here.
- **Cordis activation ordering for optional services.** `storageDomain`/`skills`/`connection` are read via
  `ctx.get()` rather than injected (`inject:['tools']`). Activation succeeded live here, but a profile
  where storage-domain becomes ACTIVE later would leave storage/RPC permanently unavailable until restart.
- **Headless model auth / live benchmark runs** — blocked by `MISSING_CREDENTIAL` (no network/key).
- **XLSX export end-to-end over the live tool** — openpyxl is present; only the failure/fallback path is
  unit-tested.
- **Full 15-paper dataset scoring** — `candidate_gold`, `sourceVerified:false`; that 47-experiment
  corpus is local-only and is not published. The public repository ships a **6-entry p05 demo**
  package (the full p05 package had 14 entries and was measured on the local corpus).

## Three things that most threaten release

1. **P1-1**: an agent can rewrite reported literature values and the documentation/store claim that cannot
   happen — a human can then confirm fabricated data, defeating the bundle's central scientific promise.
2. **P1-2**: the workbench shows rows/VRPH as human-confirmed before (or even when) the Host rejects them;
   a reviewer cannot tell persisted review from optimistic local state.
3. **P1-3**: the only owner-gate in the RPC layer is vacuous and `export` takes an absolute `outDir`,
   giving any admitted peer an arbitrary filesystem write.

---

## Post-audit resolution (release engineer, 2026-11-30T08:05-06:00)

All four P1 findings were fixed by the owning agents and re-verified against the **live installed bundle**
(profile `desktop`, DSH 0.2.2-rc.5), not only in unit tests.

| Finding | Fix | Live evidence |
|---|---|---|
| P1-A agent rewrote literature values | `chemdata_review` now read-only + `action:"note"`; `review.applyEvent` refuses non-note agent events | `chemdata_review {command:"reopen"}` → `{ok:false,error:{code:"human_only_action"}}` |
| P1-B vacuous RPC owner gate + arbitrary export path | `assertOwner` fails closed on every endpoint; export path must stay under `<workspaceRoot>/exports` | new tests: unauthorized peer, `path_outside_workspace` |
| P1-C page-less anchor without `SEED_ROW_ANCHOR` accepted | import/revision invariant enforces the flag | negative+positive tests; real p05 fixture imports |
| P1-D client disclosed confirmation before ack | per-event pending state; status/VRPH only on ack; rollback + retry on rejection | 38 UI tests incl. pending/ack/reject/rollback |

**New defect found during live re-activation and fixed (would have been P0 in production):** after
`remove_bundle` + `install_bundle`, the review store degraded to `storage_unavailable`. Cause: the domain
spec exposed `parse()` directly on each table while DSH dereferences
`spec.tables[name].valueSchema.parse` when it re-loads persisted records at `open()`; the in-memory test
double ignored the spec, so no test could catch it. Fixed in `src/store.js` and pinned by
`tests/contracts/spec.test.js` (3 assertions) plus `details.openError` diagnostics. Live re-check:
`chemdata_review stats` → `ok:true`, p05 restored (measured on the local corpus: 14 experiments,
revision 1, 14 evidence anchors; the public demo ships 6 of those).

**All ten P2 findings were also fixed**, including: `document/text` RPC (real-PDF smoke),
`immutable_field`, package `files` (LICENSE/notices/pins, no `__pycache__`), OCSR env-name alignment,
`DETAIL.md` network wording, checkout-name-independent test, and benchmark report honesty
(`notAModelResult:true`, `hasScores:false`, `scoresAreSynthetic` for every synthetic row;
`referenceOnly` numbers excluded from aggregates).

**Final measurements at this commit (pre-publication, local corpus present):** 104 JS host tests, 38
client tests, 139 Python tests (0 skipped, 0 xfail); 24/24 JS files syntax-clean; bundle activates with
no warnings; 11 tools + skill + workbench panel live. `docs/BENCHMARK.md` documents that **no model
score exists yet** and why.

**Still unverified (external, not code):** live client rendering after a full page reload in a fresh
browser session; RPC over a real non-owner peer; any model-scored benchmark run (blocked by credentials,
gated data and the headless profile lacking the bundle).
