# T1 / T2 — ChEMU Extended and ReactionSeek

Generated 2026-12-03T12:50:30Z by `benchmark/v012/text/report_text.py`.

Status: **partial**; scored holdout documents: **84**/100.

| Tier | Arm | Tasks | Scored | Condition acc. (matched/total) | 95% CI | Yield (m/t) | Qualifier (m/t) | Raw contract | Tokens/doc | s/doc |
|---|---|---:|---:|---|---|---|---|---:|---:|---:|
| dev | B00 | 20 | 20 | 0.0196 (1/51) | [0.000, 0.060] | 0.0500 (1/20) | 0.0500 (1/20) | 0/20 | 10204.6 | 67.3 |
| dev | B00-C | 20 | 20 | 0.0196 (1/51) | [0.000, 0.060] | 0.0500 (1/20) | 0.0500 (1/20) | 0/20 | 9030.0 | 57.9 |
| dev | B01 | 12 | 6 | 0.4444 (8/18) | [0.222, 0.611] | 0.8333 (5/6) | 0.8333 (5/6) | 6/12 | 21604.2 | 109.0 |
| dev | B02 | 12 | 12 | 0.5312 (17/32) | [0.364, 0.700] | 0.8333 (10/12) | 0.8333 (10/12) | 12/12 | 34691.8 | 138.6 |
| holdout | B00 | 100 | 84 | 0.0606 (12/198) | [0.020, 0.108] | 0.1023 (9/88) | 0.1023 (9/88) | 0/100 | 10008.4 | 83.2 |

## Paired comparisons (document bootstrap)

- dev: B00 → B00-C on 18 paired documents: delta 0.0000, 95% CI [0.0, 0.0]
- dev: B00 → B01 on 6 paired documents: delta 0.4248, 95% CI [0.16666666666666666, 0.6111111111111112]
- dev: B00 → B02 on 11 paired documents: delta 0.5116, 95% CI [0.30303030303030304, 0.6875]
- dev: B00-C → B01 on 6 paired documents: delta 0.4248, 95% CI [0.16666666666666666, 0.6111111111111112]
- dev: B00-C → B02 on 11 paired documents: delta 0.5116, 95% CI [0.30303030303030304, 0.6875]
- dev: B01 → B02 on 6 paired documents: delta 0.0868, 95% CI [-0.16666666666666669, 0.33333333333333337]

## T2 blocker

The cited ReactionSeek Zenodo archive contains only examples/ChEMU; no Organic Syntheses 50+50 tier exists to verify.

Evidence: `benchmark/reports/v012/access/reactionseek-zenodo.json`

## Limits

- ChEMU annotates compound names, not structures: no structure-level metric exists on this corpus.
- The holdout tier was scored once; it was never used for iteration in V0.1.2.
- Document-level bootstrap treats each ChEMU snippet as one cluster; it does not model parent-patent clustering (no parent map in the archive).
- A scored task whose deterministic projection still failed contract validation is flagged in scoredWithInvalidRepairedPackage; its fields are scored but its package shape is not certified.
- Agent arms ran with DSH_PERMISSION_MODE=danger-full-access because the default workspace-write sandbox aborts every agent start on this machine (NTFS ACL grant, Win32 5). The same mode applies to every agent arm, so it is not an arm-specific advantage.
