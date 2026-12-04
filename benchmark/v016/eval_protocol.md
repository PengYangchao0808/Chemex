# ChemEx V0.1.6 — evaluation protocol (frozen splits, strict metrics, five arms, blind protocol)

Status: **harness frozen; V0.1.6 model runs not yet executed.**  This document is written by the
independent evaluation agent (Agent D).  It defines what is frozen, how every number is computed,
how the arms are isolated from the frozen V0.1.5 baseline, and how the blind runs are intended to
put the gold outside the agent-readable filesystem.  Nothing here tunes on, or inspects the answers
of, the new blind sets.

Files owned by this workstream:

| file | role |
|---|---|
| `benchmark/datasets/v016/SPLITS_V016.json` | frozen split registry + machine-checked invariants |
| `benchmark/datasets/v016/tasks_{fig,doc,recon}_{dev,blind}.json` | 181 frozen tasks |
| `benchmark/v016/build_tasks_v016.py` | deterministic split builder (`--write` / `--check`) |
| `benchmark/v016/score_strict.py` | strict metrics + paired bootstrap + measured cost |
| `benchmark/v016/arms_v016.py` | E00–E04 arm states, fingerprint verification, gold isolation |
| `benchmark/v016/run_arms.py` | run matrix planner (`--dry-run`) and executor (`--execute`) |
| `benchmark/v016/aggregate_v016.py` | acceptance report from the strict score reports |
| `benchmark/v016/audit_v016.py` | independent audit (second implementation) |
| `benchmark/reports/v016/SPLITS_V016_REPORT.json` | split-freeze summary |
| `benchmark/reports/v016/RUN_PLAN.json` | last dry-run plan (regenerated on every plan) |
| `benchmark/reports/v016/audit/{AUDIT.json,INDEPENDENT_AUDIT.md}` | audit outputs |

The V0.1.5 harness (`benchmark/v015/**`), the V0.1.5 datasets and the lead-frozen OpenChemIE split
`benchmark/datasets/v016/SPLITS_RECON_V016.json` are **read-only** for this workstream.

---

## 1. Frozen splits (V0.1.6)

`python -X utf8 -m benchmark.v016.build_tasks_v016 --write` writes the registry and task files;
`--check` re-reads them from disk and re-verifies the recorded per-task hashes.  The registry
records every invariant as a boolean plus the source files it used; the independent audit re-derives
the same invariants from the task files without importing the builder.

### Document split (19-paper ChemEAGLE PDF archive, DOI-level)

| role | papers | count |
|---|---|---|
| dev | `acs.joc.2c00176`, `acs.joc.3c01355` (inherited V0.1.5 doc-dev) + `acs.joc.3c00690`, `acs.joc.3c00062` (V0.1.5 development pool) + `acs.joc.3c00067` (never used by any V0.1.5 task) | 5 |
| blind | `acs.joc.3c00760`, `acs.joc.3c00766`, `acs.joc.3c00972`, `acs.joc.3c01171`, `acs.orglett.2c02717`, `acs.orglett.2c03800`, `acs.orglett.2c03811`, `acs.orglett.2c03900` — **none was an input to any V0.1.5 task** | 8 |
| historical regression | 2 V0.1.5 blind papers (`acs.orglett.2c03765`, `acs.joc.3c00999`) + 4 leftovers (`acs.joc.3c00976`, `acs.joc.3c01427`, `acs.orglett.3c01437`, `acs.joc.2c02738`) | 6 |

Rationale: 11 document papers had to be new (3 dev + 8 blind) but only nine archive papers were
never touched by V0.1.5.  The assignment above spends those nine on the **blind set first**
(eight blind papers are pristine; the ninth is a dev paper), and takes the two remaining dev
papers from the V0.1.5 *development* pool, which was never blind.  Blind purity was preferred over
a literally "all-new" dev set; this is recorded as a disclosure in `SPLITS_V016.json`.

### Figure split (ChemEAGLE 324-figure annotation set)

| role | composition | count |
|---|---|---|
| dev | 12 inherited V0.1.5 figure-dev figures + 5 linked OpenChemIE figures of document-dev papers (`acs.joc.3c00062 ex1–3`, `acs.joc.3c00067 ex1`, `acs.joc.3c00690 ex1`) + 7 research + 6 review picked by sha256 hash order | 30 |
| blind | 30 research + 30 review, all new, all in the V0.1.5 answerable-size band (3–24 annotated reactions) | 60 |
| historical regression | the 10 V0.1.5 figure-test figures (as re-run tasks, unchanged) | — |
| future | 234 figures remain unused | — |

The figure blind set contains research/review figures only — the same composition as the V0.1.5
figure test set — so the figure metrics remain historically comparable.  Paper keys use the
V0.1.5 rule (`<stem>.pdf`), which makes every OpenChemIE figure of one DOI share one paper key; the
paper-level dev/blind disjointness check therefore bites exactly where it should.

### Reconstruction split

Materialised read-only from the lead's frozen `SPLITS_RECON_V016.json` (60 dev / 18 held-out
figures; the file's sha256 is recorded in the registry and never rewritten by this workstream).
`tasks_recon_dev.json` / `tasks_recon_blind.json` are generated from that file only.

### Invariants (all machine-checked, all `true` in the registry)

- document dev vs blind DOI-disjoint; the 19 archive papers are partitioned exactly once;
- figure dev vs blind figure-disjoint **and** paper-disjoint;
- the 12 inherited V0.1.5 figure-dev figures are present; the 18 new dev figures are new to the
  figure track; the 60 blind figures are new to every V0.1.5 task;
- every new blind input path is disjoint from every V0.1.5 dev/test task input path;
- reconstruction dev/blind figure-disjoint, equal to the frozen split, held-out figures absent from
  every reconstruction dev task;
- prompts are the V0.1.5 prompt objects (imported, never forked);
- all inputs (figure images, PDFs, R-group diagrams) exist.

Disclosed cross-track overlap: `acs.joc.3c01355 example 1.png` is (a) one of the 12 inherited
V0.1.5 figure-dev figures and (b) an OpenChemIE algorithm **held-out** figure.  It cannot be moved
without breaking the "keep the 12 inherited figures" composition rule; it is **not** used by a
reconstruction dev task and no reconstruction annotation of it is read by the builder.  The audit
enforces the reconstruction-level disjointness and checks that this is the only disclosed overlap.

Gold-content blindness: the builder read per-figure reaction *counts* (only to keep the V0.1.5
3–24-reaction answerable band) and figure/paper identity.  It did not read blind reaction
structures/conditions.  Blind task metadata deliberately omits the per-figure reaction count.

---

## 2. Strict metrics (`benchmark/v016/score_strict.py`)

The scorer reads the same prediction and gold schemas the V0.1.5 scorers read.  It adds metrics; it
does **not** change a V0.1.5 scoring rule.  `soft` F1 calls the existing
`benchmark.v015.chemeagle_compat` path unchanged; condition/yield association and document
evidence checks import the V0.1.5 implementation.

| metric | definition | denominator (reported in every block) |
|---|---|---|
| `softF1` | ChemEAGLE-compatible structures-only F1 (existing rule) | `n_pred` = all predicted reaction entries (documents: V0.1.5 chemically-valid rows); `n_ref` = reference reactions |
| `strictReaction` | **complete stereo-aware reactant multiset AND product multiset equality**, one-to-one maximum matching | all predicted reaction entries / reference reactions |
| `strictReactionConnectivity` | same without stereochemistry | same |
| `productExactMatch` | complete stereo-aware product multiset equality, reactants ignored | same |
| `reactantExactMatch` | complete stereo-aware reactant multiset equality, products ignored | same |
| `stereoAwareness` | of the connectivity-matching pairs, how many differ in stereo | connectivity-only matched pairs |
| `reactionPrecisionRecallAgainstReference` | Reaxys (documents), OpenChemIE (reconstruction), ChemEAGLE annotation (figures) | all predicted entries / reference reactions |
| `conditionTokenF1` | V0.1.5 condition-token F1 on strict-matched pairs (documents: figure-annotation overlap) | strict-matched pairs with a condition-bearing reference |
| `yieldExactOnMatched` | predicted yield number intersects the matched reference yield number | matched pairs whose reference carries a yield |
| `evidenceSupport` | document only: verbatim quote rate + page-location rate (V0.1.5 rule) | cited valid-page quotes / all predicted entries |
| `tokensPerCorrectReaction` | measured tokens / strict matches; **null when unmeasured** | strict stereo-aware matches |
| `reactionsPerAgentHour` | predicted entries / agent wall-clock hours | summed wall-clock hours |

Strict keys are deliberately different from the ChemEAGLE-compatible canon path: every disconnected
fragment is kept (a salt is part of the structure and is not dropped), there is no InChI
ionic/metal unification, explicit hydrogens are stripped, and dummy atoms keep their graph position
while isotope/map labels are cleared (`[*:1]`, `[1*]`, bare `*` compare equal).  Reactant/condition
role reconciliation is **not** applied in strict matching.

**Ambiguous references — recorded one-to-one discipline (same as V0.1.5).**  References are a
*multiset*; duplicate reference signatures are distinct instances.  Every prediction matches at most
one reference and vice versa, maximising the number of pairs (maximum-cardinality bipartite
matching).  A Reaxys reaction that maps to several extracted instances therefore yields exactly one
TP; the other extracted instances are FPs and unmatched references stay FNs.  No preference is
given among equal-cardinality matchings because the TP count is invariant.  This choice is recorded
verbatim in every score report (`matchingDiscipline`).

**Stereo.**  Figure and reconstruction references carry stereo, so the stereo-aware strict F1 is
their primary metric.  The Reaxys reference carries no stereo, so document strict F1 is
connectivity-only; the stereo-aware number is computed but labelled reference-limited.  The
self-test below demonstrates the distinction (stereo-stripped predictions: connectivity F1 1.0,
stereo-aware F1 0.3735, soft F1 1.0, 203/324 connectivity matches with a stereo mismatch).

**Cost.**  Tokens come from the DSH session store (`benchmark.v015.cost` extraction) or from
`--costs <json>`; if neither is available the metric is `null`.  Numbers are never estimated.

**Paired comparison.**  Cluster bootstrap over tasks (figures / papers), `E0x − E00`, reporting the
point delta, 95% CI and `p(delta>0)` per metric (strictF1, strictF1Connectivity, productF1, softF1).
The frozen V0.1.5 baseline is **E00** and must be part of the same `score_strict` call as the arm it
is compared with.

Validation performed (synthetic runs, `tmp/v016-selftest/`):

| self-test | result |
|---|---|
| perfect predictions on the frozen dev tasks (own output echoed) | strictF1 = 1.0000 on figure (324 rxn), document (523 rxn) and reconstruction (777 rxn) |
| every third reaction dropped + corrupted product | figure strictF1 0.3752, document 0.8593, recon 0.6898 |
| stereo stripped from gold figure structures | strictF1 0.3735 vs connectivity 1.0000, 203/324 stereo mismatches, soft 1.0000 |
| bootstrap | contrast `degraded − perfect`: ΔstrictF1 = −0.6265, CI95 [−0.8367, −0.4368], 30 clusters |
| evidence | perfect document run: quoteVerbatimRate 1.0, pageLocationRate 1.0 (523/523) |

---

## 3. Arms and the fingerprint situation

| arm | definition | plugin state | fingerprint that will be recorded |
|---|---|---|---|
| **E00** | frozen V0.1.5 plugin (paired baseline for every blind arm) | byte-exact V0.1.5 toolset, reconstructed from `git show v0.1.5:<path>` (+CRLF where the V0.1.5 manifests hashed CRLF) or `benchmark/v015/release_snapshot` | `358b5fc1f0c332d032c1c080a43d108e3f2e7ef6e0513d4e71935d995c29a1cb` (verified against three V0.1.5 blind-test run manifests and the release snapshot) |
| **E01** | working tree: reconstruction algorithms | frozen V0.1.5 base + the `reconstruction` layer | computable once `ARM_LAYERS.json` exists |
| **E02** | working tree: document index | frozen V0.1.5 base + the `document-index` layer | idem |
| **E03** | working tree: cache + converged skill | frozen V0.1.5 base + the `cache-converged-skill` layer | idem |
| **E04** | working tree: integrated | the integrated worktree exactly as frozen by the lead | current `toolset_fingerprint()` at run time |

The V0.1.5 toolset fingerprint is **not hardcoded**: `arms_v016.frozen_v015_fingerprint()` loads it
from `benchmark/runs/v015-{fig,doc,recon}-test-B02-opt/manifest.json`, cross-checks the three
manifests and `release_snapshot/SNAPSHOT.json`, and only then uses the aggregate.  E00
materialisation re-derives the bytes, writes them into the working tree, computes the fingerprint
and refuses to run if it does not reproduce `358b5f…`.  Verified on an isolated copy:
materialised fingerprint == frozen fingerprint; restore returned the pre-test fingerprint; a
14-byte hash drift would abort.

E01–E03 are defined by a **lead-frozen layer manifest** that the V0.1.6 agents' deliverables have to
fill in (`benchmark/datasets/v016/ARM_LAYERS.json`):

```json
{
  "schema": "chemex.v016.arm-layers/1",
  "base": "v015-frozen",
  "layers": {
    "reconstruction":      {"add": ["skills/.../new.py"], "replace": ["skills/.../changed.py"]},
    "document-index":      {"add": [...], "replace": [...]},
    "cache-converged-skill": {"add": [...], "replace": [...]}
  }
}
```

Rules enforced by the materialiser: every named file must be visible to the toolset fingerprint
(otherwise the arm could not be verified), the layers must be file-disjoint, and a named `add` file
must exist in the worktree.  Until the manifest exists, the dry-run reports E01–E03 as
`not_computable_arm_layers_missing` and `--execute` refuses them — it never silently runs the
integrated tree under a different arm name.  The current working tree is still changing (the other
agents are mid-flight), so E04's fingerprint in the dry-run is only a snapshot taken at plan time;
the executor re-verifies it immediately before the run.

### Missing flag in the V0.1.5 runner (exact patch requested from the lead)

`benchmark/v015/run_agent_tasks.py` hardcodes `WORKSPACES = REPO / "tmp" / "v015-workspaces"`.
V0.1.6 isolated workspaces must be `tmp/v016-workspaces/<runId>/<taskId>`.  The runner is reused by
subprocess with its existing flags (`--arm B02 --tasks … --run-id … --phase E0x --concurrency …`),
so the only change needed is:

```diff
@@ benchmark/v015/run_agent_tasks.py
- parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
+ parser.add_argument("--workspaces", default="tmp/v015-workspaces",
+                     help="per-run workspace root (V0.1.6 uses tmp/v016-workspaces)")
  … in main():
+ workspaces = Path(args.workspaces)
- record = run_one(arm_id, arm, task, args.run_id, args.timeout, args.retries, fingerprint)
+ record = run_one(..., workspaces=workspaces)
  … prepare_workspace(run_id, task, workspaces=workspaces)
```

Everything else about the V0.1.5 execution path is reused unchanged: per-task `dsh headless --json`
invocation through `scripts/benchmark/v014-dsh-wrapper.cmd`, `workspace-write` permission mode,
`DSH_PERMISSION_MODE` removed from the child environment, toolset fingerprint + repo head recorded
in every manifest, raw per-task records, retries, and `relaxedPermissionsUsed: false`.

### Run matrix

`python -X utf8 -m benchmark.v016.run_arms --dry-run` plans 5 arms × 3 tracks × {dev, blind, hist}
= **45 runs / 1000 tasks** and prints, per run: exact subprocess command, underlying DSH command,
task ids, planned isolated workspace root, and expected fingerprint.  A cost-conscious sweep
recommendation:

1. blind split, all five arms (fig 60 + doc 8 + recon 18 tasks per arm = 430 tasks) — this is the
   comparison the brief asks for;
2. historical regression, E00 and E04 only (fig 10 + doc 2 + recon 7 = 19 tasks per arm);
3. dev split, all five arms (fig 30 + doc 5 + recon 60 = 95 tasks per arm) — needed to report dev
   numbers but not required for the blind claim.

Every task stays `workspace-write`; no relaxed permissions are requested or recorded.

---

## 4. Gold outside the agent-readable filesystem (blind protocol)

**Threat model.**  The agent runs as the same Windows user as the harness, with the repository
readable.  `_data/v015/derived/GT_*.json`, `_data/.../GT/`, the Reaxys JSON and the OpenChemIE
annotation JSON are technically readable even though the prompt forbids leaving the workspace.
Trajectory auditing (scanning tool-call arguments for gold paths) catches careless access but is
*not* a sandbox: an agent that never names the path in a tool argument (e.g. a Python one-liner that
globs the repository) would not be caught.  V0.1.6 therefore tries to make the gold unreadable at
the filesystem level during blind runs.

**What has been built and tested (cheap, no model calls).**

1. **Goldless plugin staging** — `arms_v016.stage_goldless_plugin()` copies the runtime plugin tree
   (`index.js`, `src/`, `skills/`, `contracts/`, `locale/`, `package.json`, patch/config files) to
   `tmp/v016-isolated/plugin`, excluding `__pycache__`, and asserts that no
   `_data`/`benchmark`/`tests`/`tmp` directory is present.  The staged copy's toolset fingerprint
   equals the source fingerprint (verified: `fce5011e…` == `fce5011e…`, 33 files, 0 forbidden
   directories at test time), so mounting it cannot silently change the measured toolset.
2. **Profile retarget** — `arms_v016.retarget_profile()` / `restore_profile()` retarget the
   `headless` profile's plugin symlink (`%DSH_HOME%/profiles/headless/node_modules/dsh-plugin-chemdata`)
   to the staged copy and restore the previous target afterwards.  The previous target is recorded
   in the execution report.  This requires an exclusive window (see risks).
3. **ACL deny-read on gold paths + negative control** — `arms_v016.lock_gold()` adds a Windows
   deny-read ACE for the current user on every gold/reference path (files: `(RX)`, directories:
   `(OI)(CI)(RX)`), writes a lock manifest, and `run_negative_control()` then tries to read each
   gold file.  **Tested end-to-end on a real gold file** (`GT_FIGURE.json`, 3.46 MB): while locked,
   a normal `open()` raised `PermissionError`; a second independent probe also raised
   `PermissionError`; `unlock_gold()` removed the ACE and the sha256 was bit-identical afterwards
   (`integrity.ok = true`).  A file-level quirk was found and fixed: `icacls <file> /deny
   "user:(OI)(CI)(RX)"` accepts the command but does not apply at file level — files need
   `user:(RX)`.
4. **Isolated workspaces** — task workspaces live under `tmp/v016-workspaces/<runId>/<taskId>`;
   the runner copies exactly the task input into that directory and the agent's cwd is that
   directory.
5. **Trajectory audit retained as belt-and-braces** — `audit_v016.audit_runs()` scans every
   tool-call argument for gold/reference/`_data` path tokens and for workspace escapes.

**Protocol for a blind sweep** (what the lead should follow):

```powershell
# 0) exclusive window: no other agent may edit the worktree or run DSH tasks
# 1) stage the goldless plugin + verify the fingerprint and the absence of _data/
python -X utf8 -m benchmark.v016.arms_v016 --stage-goldless tmp/v016-isolated/plugin
# 2) lock the gold and prove it is unreadable
python -X utf8 -m benchmark.v016.arms_v016 --lock-gold
# 3) run the blind arms (blind split only); E00 restores the frozen V0.1.5 bytes in place.
#    default --arm = all five arms; pass --arm E00 --arm E04 to restrict the sweep
python -X utf8 -m benchmark.v016.run_arms --execute --split blind --goldless
#    (or, to also mount the staged plugin: add --retarget-profile)
# 4) unlock and verify the gold sha256 again
python -X utf8 -m benchmark.v016.arms_v016 --unlock-gold
# 5) score, aggregate, audit (gold readable again)
python -X utf8 -m benchmark.v016.score_strict --tasks … --run … --out benchmark/reports/v016/STRICT_FIG_BLIND.json
python -X utf8 -m benchmark.v016.aggregate_v016
python -X utf8 -m benchmark.v016.audit_v016
```

If the lock is not released because a process died, `--unlock-gold` reads the recorded lock file and
removes the ACE for every recorded path (it works even if the lock file is missing by falling back
to the static gold path list).  `--lock-gold` also unlocks automatically if its own negative control
fails, so a broken probe cannot leave the tree inaccessible.

**Residual risks (stated, not hidden).**

- The deny ACE applies to the *same user*, so a deliberately adversarial agent with shell access and
  `WRITE_DAC` on the files (the owner keeps the right to change the ACL) could remove the deny
  itself.  This is not a security boundary against a hostile agent; it is a boundary against an
  agent that *searches* the filesystem, plus a negative control that proves the normal read path is
  blocked.  A strict boundary needs a separate OS user/SID that owns the gold, a container, or a
  scoring machine that is physically/network separate.
- While gold is locked, the scorer cannot run (same user).  Correct order is: lock → blind runs →
  unlock → score.  Token extraction does not need gold.
- The staged plugin and the profile symlink are process-global: do not run two benchmark sweeps at
  the same time.  `run_arms --execute` takes a lock file (`tmp/v016-execute.lock`) and refuses to
  start when another execution is registered.
- Gold copies exist outside the locked paths only as *derived numbers* (V0.1.5 score reports,
  `benchmark/datasets/v015/SPLITS.json`, `LINKED_FIGURES.json`).  They contain counts/signatures,
  not full annotation structures; `lock_gold` locks `benchmark/reports/v016/*.json` when present to
  keep re-scores from leaking through earlier reports.  V0.1.5 reports under
  `benchmark/reports/v015/` are not locked by default (they are historical public artefacts); if
  the lead wants a maximal guarantee, add that directory to `GOLD_REPORT_GLOBS`.
- A truly "gold outside the filesystem" layout (gold on a separate drive/VM snapshot, mounted only
  for scoring) is the recommended end-state; the ACL protocol is the cheap approximation available
  on this single-user Windows machine.

---

## 5. Reproduction commands

```powershell
# splits
python -X utf8 -m benchmark.v016.build_tasks_v016 --write
python -X utf8 -m benchmark.v016.build_tasks_v016 --check

# arm/fingerprint status + gold isolation
python -X utf8 -m benchmark.v016.arms_v016 --status
python -X utf8 -m benchmark.v016.arms_v016 --gold-manifest
python -X utf8 -m benchmark.v016.arms_v016 --stage-goldless tmp/v016-isolated/plugin
python -X utf8 -m benchmark.v016.arms_v016 --plan-arm E00

# plan (no model) / execute
python -X utf8 -m benchmark.v016.run_arms --dry-run
python -X utf8 -m benchmark.v016.run_arms --dry-run --arm E00 --track fig --split blind
python -X utf8 -m benchmark.v016.run_arms --execute --split blind --goldless

# score one track/split with the frozen baseline in the same call
python -X utf8 -m benchmark.v016.score_strict `
  --tasks benchmark/datasets/v016/tasks_fig_blind.json `
  --run v016-fig-blind-E00 --run v016-fig-blind-E04 `
  --out benchmark/reports/v016/STRICT_FIG_BLIND.json

# consolidate + audit
python -X utf8 -m benchmark.v016.aggregate_v016 --require-runs
python -X utf8 -m benchmark.v016.audit_v016 --strict
```

Naming convention: strict score reports are `benchmark/reports/v016/STRICT_<TRACK>_<SPLIT>.json`
(track ∈ FIG/DOC/RECON, split ∈ DEV/BLIND/HIST); the aggregate and the audit discover exactly those
files, so other workstreams' `RECON_*` / `DOCUMENT_*` / `TOKEN_*` reports are never mixed in.

Current state (no V0.1.6 runs yet): `aggregate_v016` writes `AGGREGATE_STATUS.json`
(`status: not_ready`, listing the missing runs/reports, exit 2 with `--require-runs`) and
`audit_v016` writes `audit/AUDIT.json` with `status: not_ready` — both refuse to fabricate numbers.
At audit time all 19 split/isolation checks pass; the missing items are only the V0.1.6 runs, the
strict score reports and the acceptance report.

The audit was additionally exercised end-to-end on synthetic runs: 34/34 checks passed and the
second implementation reproduced every reported strict F1, connectivity F1, product F1, reactant F1,
soft F1, reference recall, evidence count and bootstrap point delta for the figure, document and
reconstruction tracks.

---

## 6. What the lead still has to provide

1. **The `--workspaces` flag patch** to `benchmark/v015/run_agent_tasks.py` (diff in §3) — without
   it the executor falls back to `tmp/v015-workspaces` and the planned V0.1.6 workspace roots in the
   plan are not the real ones.
2. **`benchmark/datasets/v016/ARM_LAYERS.json`** — the file-level partition of the V0.1.6 work into
   the three layers, so E01/E02/E03 can be materialised and fingerprinted.  Until then only E00 and
   E04 are executable.
3. **An exclusive freeze window** for the arm sweep: E00 restores the frozen V0.1.5 bytes *in the
   working tree* and E04 must be the final integrated tree; concurrent edits during the sweep would
   both corrupt the run and be overwritten by the restore.
4. **Optional token costs JSON** (`--costs`) for the efficiency arm; without it the scorer reads the
   DSH session store and reports `null` when the store has no usage record.
5. **Confirmation of the token-cost source** for E03 (cache/converged skill): if that arm changes
   the session-store layout, the cost extractor has to be pointed at the new location explicitly.

---

## 7. Integration notes for the other V0.1.6 workstreams

Other agents added, while this harness was being frozen:
`benchmark/v016/{plugin_state_v016,run_plan_v016,blind_protocol,select_subsets,…}.py`, the declared
subsets `benchmark/datasets/v016/*_subset.json` + `SUBSETS_V016.json`, and their reports.  They are
compatible with this harness as follows:

* **Subsets are fine.**  The subset task files were generated from the frozen
  `tasks_*_{dev,blind}.json` (task ids match) and declare the outcome-blind sampling *before* any
  run.  `score_strict` accepts any task-file shape with a `tasks` list, so subset runs can be scored
  into `STRICT_<TRACK>_<SPLIT>.json` and audited normally (the audit re-derives the full-split
  invariants independently of the subset and recomputes metrics from the report's own task file).
  The full frozen matrix (45 runs / 1000 tasks, `RUN_PLAN.json`) stays available for a later sweep.
* **E00 state: use the verified materialisation.**  `benchmark/v016/plugin_state_v016.py` states that
  the released V0.1.5 fingerprint `358b5fc1…` "cannot be reconstructed from the repository".  That is
  a false negative caused by blanket CRLF conversion: eight of the 30 frozen files are CRLF in the
  frozen working tree while the rest are LF.  A per-file candidate search (try the git blob, then
  LF→CRLF, accept only the form whose sha256 equals the frozen manifest hash) reproduces **all 30**
  files, and `arms_v016.begin_arm_state("E00")` materialises aggregate
  `358b5fc1f0c332d032c1c080a43d108e3f2e7ef6e0513d4e71935d995c29a1cb` exactly (verified in an
  isolated copy, restore verified).  The tag reference in that module's docstring ("tag v0.1.5
  (383cfaf2)") does not exist; `v0.1.5` is `67942e9`.  E00 must be the *released* V0.1.5 toolset,
  i.e. the state whose fingerprint the V0.1.5 blind-test manifests recorded, otherwise the "frozen
  V0.1.5 baseline" label is wrong and the paired blind deltas compare against a different toolset.
* **Gold isolation: the two mechanisms are alternatives, not additive.**  `blind_protocol.py` moves
  the references to a random system-temp directory and back; this module instead denies reads in
  place (ACL) and proves it with a negative control.  The ACL path is the stronger barrier on this
  machine (a moved file is still findable by a filesystem search; a deny ACE blocks the normal read
  path outright) but it applies to the same user and needs the exclusive window.  Do **not** run
  `blind_protocol seal` together with `run_arms --goldless` — the seal has to move the very files the
  ACL lock is denying, so one of the two steps will fail.  Pick one mechanism per sweep and record
  it in the run report; if the move-seal is used, the audit's gold-path trace scan remains the only
  independent evidence, whereas the ACL path additionally writes a tested negative-control record.
* **Two planners, one truth.**  `run_plan_v016.py` plans the *subset* sweep with its own state
  switching; `run_arms.py` plans the full frozen matrix and enforces fingerprint-verified arm
  switches.  Whatever the lead executes, the recorded `toolsetFingerprint` (phase = arm id) is what
  separates E00 from E04; the audit checks it against `RUN_PLAN.json`'s `armFingerprints` map, so
  regenerate `RUN_PLAN.json` (`run_arms --dry-run`) from the final frozen arm states before the
  sweep.

