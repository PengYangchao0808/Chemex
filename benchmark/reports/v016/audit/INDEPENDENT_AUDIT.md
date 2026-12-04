# ChemEx V0.1.6 — Independent Audit

- Status: **READY**
- Verdict: **PASS**
- Generated: 2026-12-04T13:06:15.564975Z
- Checks: 40/40 passed

## What was independently re-derived

- Split invariants were re-derived from the frozen task files; strict F1, reference recall and evidence support were recomputed from the raw run records through a second implementation that does not import benchmark.v016.score_strict; report hashes were re-hashed from disk.

## Check results

| Check | Result | Detail |
|---|---|---|
| A1 document dev/blind DOI-disjoint (re-derived) | PASS | [] |
| A2 the 19-paper archive is exactly partitioned | PASS | {"dev": 5, "blind": 8, "archive": 19} |
| A3 figure dev/blind figure-disjoint (re-derived) | PASS | [] |
| A4 figure dev/blind paper-disjoint (re-derived) | PASS | [] |
| A5 figure dev contains the 12 V0.1.5 figure-dev figures | PASS | {"dev": 30, "inherited": 12} |
| A6 figure blind has 60 figure-dev-only new figures | PASS | 60 |
| A7 new blind inputs disjoint from every V0.1.5 task input | PASS | [] |
| A8 new blind figures absent from V0.1.5 figure tasks | PASS | [] |
| A9 every figure image and document PDF exists | PASS | {} |
| A10 every reconstruction diagram exists | PASS | {} |
| A11 reconstruction task files equal the frozen split and the split file hash is recorded | PASS | {"dev": 60, "blind": 18} |
| A12 no OpenChemIE held-out figure is used by a reconstruction dev task | PASS | [] |
| A13 any held-out/figure-dev overlap is exactly the disclosed inherited figure | PASS | {"overlap": ["acs.joc.3c01355 example 1.png"], "disclosed": ["acs.joc.3c01355 example 1.png"]} |
| A14 recorded split checks are all true and match the re-derivation | PASS | {} |
| A15 prompt bytes are the V0.1.5 prompts (not forked) | PASS | {} |
| A16 blind task metadata carries no per-figure gold count | PASS | [] |
| F1 OpenChemIE held-out figures never used as dev reconstruction tasks | PASS | [] |
| F2 figure-dev/held-out overlap is exactly the disclosed inherited figure | PASS | {"used": ["acs.joc.3c01355 example 1.png"], "disclosed": ["acs.joc.3c01355 example 1.png"]} |
| F3 recon blind task figure set equals the frozen held-out set | PASS | {"blind": 18, "heldOut": 18} |
| D1 every V0.1.6 run used workspace-write and relaxedPermissionsUsed=false | PASS | {"v016-doc-blind-E00": {"arm": "E00", "permissionMode": "workspace-write", "relaxedPermissionsUsed": false, "envSanitized": ["DSH_PERMISSION_MODE"], "fingerprint": "358b5 |
| D2 every V0.1.6 run recorded the expected arm toolset fingerprint | PASS | {} |
| D3 every executed arm has a planned expected fingerprint (arm state verifiable) | PASS | {"arms": ["E00", "E04"], "unplanned": []} |
| E1 no tool-call trace mentions a gold/reference or _data path | PASS | [] |
| E2 no tool-call argument escaped the task workspace | PASS | [] |
| C1 split-freeze report hash reproduces | PASS | {"claim": "5922418b8b0b20ad726ad6c5ca3ec00958b3358124339a5b72ab184f89daa450", "actual": "5922418b8b0b20ad726ad6c5ca3ec00958b3358124339a5b72ab184f89daa450"} |
| C2 acceptance report source hashes reproduce | PASS | [] |
| B:STRICT_DOC_BLIND report task-file sha256 reproduces | PASS | {"claim": "c868b3d89d11500f5c4ccfcb925a7ef9c26d6a50eb8c869722d3f50049ef97cf", "actual": "c868b3d89d11500f5c4ccfcb925a7ef9c26d6a50eb8c869722d3f50049ef97cf"} |
| B:STRICT_DOC_BLIND E00: strict F1 / recall / evidence reproduce independently | PASS | [] |
| B:STRICT_DOC_BLIND E04: strict F1 / recall / evidence reproduce independently | PASS | [] |
| B:STRICT_DOC_DEV report task-file sha256 reproduces | PASS | {"claim": "97573ed6b0c4bcfa762212665896074153a0bd7dce5682230bbe8205ae129b13", "actual": "97573ed6b0c4bcfa762212665896074153a0bd7dce5682230bbe8205ae129b13"} |
| B:STRICT_DOC_DEV E04: strict F1 / recall / evidence reproduce independently | PASS | [] |
| B:STRICT_FIG_BLIND report task-file sha256 reproduces | PASS | {"claim": "a7c7e69e314680270af1fd771e177a3534853072fb44318c95eaa23de3573009", "actual": "a7c7e69e314680270af1fd771e177a3534853072fb44318c95eaa23de3573009"} |
| B:STRICT_FIG_BLIND E00: strict F1 / recall / evidence reproduce independently | PASS | [] |
| B:STRICT_FIG_BLIND E04: strict F1 / recall / evidence reproduce independently | PASS | [] |
| B:STRICT_FIG_DEV report task-file sha256 reproduces | PASS | {"claim": "1ca3029c0470fa516b7d3a82fb5031591c719242438e604320f9bc2cfa9db7ad", "actual": "1ca3029c0470fa516b7d3a82fb5031591c719242438e604320f9bc2cfa9db7ad"} |
| B:STRICT_FIG_DEV E04: strict F1 / recall / evidence reproduce independently | PASS | [] |
| B:STRICT_RECON_DEV report task-file sha256 reproduces | PASS | {"claim": "5848d9872a6ab777e21e7dde2a70ebdb09066c952e82810b066b5a92620ce2fe", "actual": "5848d9872a6ab777e21e7dde2a70ebdb09066c952e82810b066b5a92620ce2fe"} |
| B:STRICT_RECON_DEV E04: strict F1 / recall / evidence reproduce independently | PASS | [] |
| C1 split-freeze report hash reproduces | PASS | {"claim": "5922418b8b0b20ad726ad6c5ca3ec00958b3358124339a5b72ab184f89daa450", "actual": "5922418b8b0b20ad726ad6c5ca3ec00958b3358124339a5b72ab184f89daa450"} |
| C2 acceptance report source hashes reproduce | PASS | [] |

## Disclosures

- The audit does not tune anything and does not read new blind gold content beyond what scoring requires.
- Soft F1 is the existing ChemEAGLE-compatible rule; the second implementation covers the new strict metrics, reference recall and evidence support.
- Bootstrap CIs are re-run from the recorded seed/rounds and per-task counts; they are therefore reproducible but depend on the recorded seed.
- The OpenChemIE split is the lead's frozen file; the audit only reads it.
- One inherited V0.1.5 figure-dev figure is also an OpenChemIE held-out figure; the audit reports this as disclosed, and separately enforces that no *reconstruction* dev task uses a held-out figure.
- CORRECTION 1 (audit-integrity fix): the first version of the independent matching routine appended every explored edge to the augmenting path and over-counted (28 product matches where the maximum is 26). It was replaced with Kuhn's maximum-cardinality matching; the fix makes the audit reproduce the scorer rather than the reverse, and no scored report was changed.
- CORRECTION 2 (check precision): the tool-trace gold scan treated the deterministic document-index cache path `_data/v016/cache/doc/...` as a gold reference because it shares the `_data/` prefix. That prefix is now excluded from the broad token scan; every gold path is still scanned individually. The two flagged calls in one blind task were the agent passing the index file path back to the index tools, which is the intended workflow.
- CORRECTION 3 (expected fingerprint authority): D2 now judges E00 against the recorded V0.1.5 release fingerprint and E04 against `FREEZE_V016.json` (the bytes frozen immediately before the sweep), instead of the older planning dry-run file.
