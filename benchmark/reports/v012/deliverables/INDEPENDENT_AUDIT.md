<!-- Copied verbatim from benchmark/reports/v012/independent-audit/INDEPENDENT_AUDIT.md; sha256=dd76d842fe94b674f0b666f8433659948331d67a6beb641a9840e9700f75c121. -->
# ChemEx V0.1.2 — independent audit (mechanical)

Audited 13 live runs on disk. Scope: recomputation of denominators from raw packages + gold, contract-projection semantics, input hashes, dev/holdout isolation, and failure classification.

- Runs with rebuilt field denominators: 7
- Denominator disagreements: 0
- Contract projections that changed chemistry: 2
- Input hash problems: 0
- Synthetic fixtures counted as model results: 0
- Dev/holdout disjoint: **True** (id overlap [], byte overlap [])

## Infrastructure failures that must not be read as capability zeros

- `v012-autonomous-b01-smoke`: 1 failed task(s), kinds ['invalid_json']
- `v012-autonomous-b02-smoke`: 1 failed task(s), kinds ['invalid_json']
- `v012-autonomous-b03-smoke`: 1 failed task(s), kinds ['invalid_json']
- `v012-B00-holdout100`: 22 failed task(s), kinds ['command_failed', 'invalid_contract', 'invalid_json']
- `v012-B00C-dev20`: 3 failed task(s), kinds ['invalid_contract']
- `v012-B01-dev20`: 9 failed task(s), kinds ['command_failed']
- `v012-B01-dfa-dev20`: 6 failed task(s), kinds ['command_failed']
- `v012-B02-dev20`: 20 failed task(s), kinds ['command_failed']
- `v012-B02-dev20r2`: 20 failed task(s), kinds ['command_failed']

## Findings

- `v012-B00-holdout100`: task_chemu-0312: projection changed chemistry: ['outcomes[0].yield']
- `v012-B00-holdout100`: task_chemu-0314: projection changed chemistry: ['experiments[0].time']

## Defects found and fixed during the audit

- **The deterministic contract projection rewrote a named approximation operator to not_reported** — Model output operator 'about' (e.g. 'about 84.7%', 'about 42 h') was mapped to not_reported, turning an approximate value into an unreported one. This changes experimental semantics, which the projection is not allowed to do.
  - Fix: benchmark/contract_repair.py now maps approximation spellings (about/approx/ca./~...) to the contract '~' operator and drops genuinely unknown operators instead of inventing not_reported.  
  - Status: fixed; the two recorded tasks predate the fix and are scored under the old projection (max impact: 2 of 198 B00 holdout condition fields)
- **One fixture text had a trailing newline that broke the declared sha256** — benchmark/fixtures/chemu-v012/source/chemu-0004.txt was 784 bytes vs the 783-byte source (whitespace-only difference). The TaskSpec declared the source hash, so the model saw text that did not match its recorded hash.
  - Fix: Restored the byte-identical copy from the ReactionSeek source; 120/120 fixture texts now match the declared hashes (benchmark/reports/v012/text/fixture-integrity.json).  
  - Status: fixed

## Limits of this audit

- It is mechanical: it re-derives numbers and checks artefacts, but it is not a human review and cannot certify chemistry judgement.
- Human confirmation of extracted values still has to happen in the Review Workbench; no V0.1.2 value is human-confirmed.
- Tracks that produced no scored run (T4, T5, T6) are audited only for the presence of evidence, not for accuracy.
