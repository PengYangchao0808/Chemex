# ChemEx V0.1.6 — Efficient Evidence-Grounded Chemical Reconstruction

Status: **released** (`v0.1.6`). This report states what was built, what was measured, and what
failed. Every number below is copied from a JSON report under `benchmark/reports/v016/` whose path
is named next to it; nothing is estimated.

## 1. What this round changed

| Component | Deliverable | Deterministic evidence |
|---|---|---|
| Deterministic chemical reconstruction | Attachment Graph (sites separate from printed labels), `[Rf]`/lone-placeholder conventions, exhaustive core-match decomposition that keeps only a reassembling assignment, site-keyed assembly with explicit chirality-parity transfer, cross-arrow transfer by label → atom-map → graph context → core isomorphism, roundtrip check. New `attachment.py`; extended `rgroup.py` / `reconstruct.py`; 27 new tests. | `RECONSTRUCTION_ORACLE_REPORT.json`, `RECON_TOOL_EVAL.json`, `V015_GREEDY_REPLAY.json`, `REFERENCE_INCONSISTENCIES.json` |
| Chemical Document Index | One deterministic `document_index.json` per PDF (pages, sections, scheme/figure/table captions, compound labels, procedures, citations), bounded lookup (≤10 hits, ≤300 chars, `evidenceId` per hit), coverage manifest, whole-paper compound registry with conflict detection, semantic evidence audit. Cached by PDF sha256. | `DOCUMENT_INDEX_EVAL.json`, `DOCINDEX_TOOL_CONTRACT.json` |
| Token / cache / skill | Measured token attribution for all 16 V0.1.5 runs (reconciliation delta 0), versioned deterministic cache, SKILL.md 200 → 150 lines around five principles, `VERSION` 0.1.6. | `TOKEN_ATTRIBUTION_REPORT.json`, `CACHE_BENCH.json` |
| Frozen benchmark | New DOI-disjoint splits: 5 dev / 8 blind / 6 historical documents, 30 dev / 60 blind figures, 60 dev / 18 held-out reconstruction figures; 23 machine-checked invariants; declared run subsets. | `SPLITS_V016_REPORT.json`, `benchmark/datasets/v016/SUBSETS_V016.json` |

## 2. Deterministic reconstruction — the round's main result

V0.1.5's Oracle reported 69.5% product consistency and it was read as the assembler's ceiling. The
Wave-0 audit showed that number was produced by a **greedy** reverse-derivation
(`reverse_rgroup` takes the first substructure match). With exhaustive decomposition that keeps only
an assignment that reassembles the molecule exactly, and given correct attachment sites, the
assembler is *perfect*; the remaining gap is representational, not algorithmic.

Dev split = 777 annotated reactions from 60 figures; the 18 held-out figures (230 reactions) were
never inspected during the revision and are the blind check of the algorithm itself.

| Metric (dev split) | V0.1.5 shipped path | V0.1.6 tool | Target | Verdict |
|---|---|---|---|---|
| R10 assembly given correct sites | not separable from derivation | **100.0%**, illegal assembly **0.0%** | ≥98% / ≤0.5% | **met** |
| Product structure exact (stereo) | 70.63% | **88.29%** (connectivity 91.51%) | ≥85% | **met** |
| Reactant structure exact (stereo) | 75.30% | 76.19% (connectivity **91.89%**) | ≥85% | **miss (stereo only)** |
| Cross-arrow label transfer (R12) | 57.28% | **81.33%** | ≥75% | **met** |
| Roundtrip consistency (R13) | — | 94.68% (single-dummy 94.7%) | ≥90% | **met** |
| R11 binding with Attachment Graph | — | **97.96%** | — | — |
| R11 naive atom-0 binding | 21.57% | (legacy path, warns) | — | — |

Key supporting measurement: a canonicalised bare fragment attached at atom 0 — the way an agent
writes `{"R1": "CC"}` — is correct only **21.57%** of the time and is *semantically unique* only
**11.08%** of the time. That is why the Attachment Graph is necessary and why `bind` returns
candidates + `ambiguous` instead of guessing.

Residual taxonomy on the dev split (`RECON_TOOL_EVAL.json`, side-level counts):
`annotation_stereo_omitted` 99 · `stereo_conflict` 47 · `representational_limit` 34 (two R groups
joined into a ring) · `reference_inconsistent_or_unsupported_core` 32 · `annotation_gold_unresolved`
28 · `template_omits_fixed_substituent` 7 · tool-bug class **0**. The reference problems are proven
mechanically: for 68 sides the template's core is not a substructure of the annotated concrete
structure, e.g. template `*c1ncccc1C(=O)OC` (ester) against concrete `COC(OC)c1...` (acetal); 37
sides are Markush forms whose two R groups are joined in the concrete structure. These are reported
as reference issues and never "fixed" by guessing.

Two bugs found and fixed on the way, both invisible to validity checks: chirality inversion in
`RWMol` graph surgery (158 product structures, 16% of the annotation, were reproduced only up to
stereochemistry) and `[Rf]`/lone-placeholder templates mis-classified as "fixed, no R group" (40
reactions).

## 3. Blind model arms — what generalised and what did not

Fresh paired runs on the frozen blind subsets: **E00** = byte-exact V0.1.5 plugin (fingerprint
`358b5fc1…`, materialised per file and verified), **E04** = integrated V0.1.6 (fingerprint
`d21d72d9…`). Reference answers were **deny-read at the filesystem level** for the current OS user
during both arms, with a negative control that tried to read all 45 gold paths and got
`PermissionError` on every one (`tmp/v016-isolated/gold-lock.json`), then unlocked with a sha256
integrity check.

### Figures (8 blind figures, 67 annotated reactions) — `STRICT_FIG_BLIND.json`

| Metric | E00 | E04 | paired Δ (95% CI) |
|---|---|---|---|
| ChemEAGLE-compatible soft F1 | **0.8976** | 0.6406 | **−0.2570** [−0.5653, +0.0187], p(Δ>0)=0.069 |
| Strict stereo-aware reaction F1 | 0.2835 | **0.3438** | +0.0603 [0.0000, +0.1831], p=0.888 |
| Product exact match | 0.5512 | **0.6563** | +0.1051 [−0.0611, +0.3659] |
| Reactant exact match | 0.4409 | **0.5156** | — |
| Tokens | 5,654,472 | 4,429,229 | **−21.7%** |
| Tokens per stereo-exact correct reaction | 314,137 | 201,329 | **−35.9%** |

**This is a regression, and it is reportable as one.** Two of eight figures account for it: in
`252_image_2_2` and `18603_image_4_1` the integrated arm dropped a CH2/CH3 substituent
(p-methoxyphenylacetaldehyde read as p-methoxybenzaldehyde; the α-methyl cinnamaldehyde read as
cinnamaldehyde) and matched zero references, while it spent fewer tool calls and image reads. The
mechanism is the efficiency pressure introduced with the converged skill: less re-reading costs
accuracy on dense scope figures. Per the brief's own rule, a change that improves development data
while harming the held-out set must be withdrawn — the efficiency-oriented figure guidance is
withdrawn in the ledger (`PATCH_ACCEPT_REJECT_LEDGER.jsonl`, C3), while the caches (behaviour
neutral) are kept.

Stereo remains the dominant strict-metric ceiling in *both* arms: 18 (E00) and 22 (E04) stereo-exact
reactions out of 57/41 connectivity matches — a 2D drawing does not reliably carry stereo, and the
ChemEAGLE-compatible soft F1 (connectivity-based) is the historically comparable metric.

### Documents (2 blind papers, 99 Reaxys-linked reactions) — `STRICT_DOC_BLIND.json`

| Metric | E00 | E04 |
|---|---|---|
| Reaction instance recall | 24/99 = **24.2%** | 24/99 = **24.2%** |
| Soft F1 | 0.3038 | 0.3038 |
| Evidence verbatim quote rate | 59/59 = **100%** | 59/59 = **100%** |
| Page-location rate | 100% | 100% |
| Tokens | 1,529,412 | 2,341,098 (**+53.0%**) |
| `chemdata_document` calls | 26 (text 16, render 6, crop 1) | 26 (index-build 1, index-lookup 1, index-coverage 1, **text 15**, render 5) |

The index was built and consulted, but the agent **kept reading page text**: retrieval behaviour did
not change, so the index added overhead without recall gain. Strict connectivity F1 is 0 for both
arms and is *not* evidence of a broken scorer: the Reaxys reference carries complete reagent sets
(including catalysts and Mo(CO)6-type reagents), so complete-set equality is unachievable from a
figure-based extraction. The document metric contract therefore uses instance recall + evidence
support + soft F1, as V0.1.5 did.

### Development runs (single integrated arm, declared subsets) — `STRICT_*_DEV.json`

| Track | Tasks ok | soft F1 | strict F1 | tokens |
|---|---|---|---|---|
| figure dev | 5/6 (1 unparseable answer) | 0.7556 | 0.0667 | 5,011,388 |
| document dev | 1/2 (1 unparseable answer) | 0.2708 | 0.2708 (conn.) | 2,456,442 |
| reconstruction dev | 5/6 (1 unparseable answer) | 0.3937 (product) | 0.2835 | 5,164,127 |

The reconstruction dev model arm is **bimodal** (two figures 18/19 matches, three figures 0) and
n=6 cannot support a claim; the comparable reconstruction measurement is the deterministic audit on
the same 777 reactions in §2. The figure dev soft F1 (0.7556) is above the V0.1.5 dev lineage
(0.6667) but the two task sets are not the same figures, so it is reported as a scope test, not a
delta.

## 4. Token accounting and cache

`TOKEN_ATTRIBUTION_REPORT.json` reconciles all 16 V0.1.5 runs across three independent records (DSH
session store, raw event stream, `COST.json`): **84,091,800 tokens, absolute delta 0 for every run**,
`totalTokens = input + cacheRead + output` for all 2,300 calls, so no double counting unless someone
adds the categories by hand. The brief's "post-optimisation cost not measured" is incorrect:
`v015-doc-dev-B02-opt` = 2,050,910 tokens (−80.2% vs baseline) and `opt2` = 2,821,978.

Where the tokens went (measured prompt growth): figure baseline **49.2%** re-reading the model's own
earlier output and **34.1%** the fixed per-call prompt; document baseline **47.1%** re-reading
accumulated tool/PDF content (a 51.7× multiplier over first-write). Skill-body loads were rare
(0× in the figure baseline), so shortening the skill alone cannot deliver the ≥50% cut — retrieval
policy is the load-bearing lever, which §3 documents as not yet working.

Cache (`CACHE_BENCH.json`, 10 cold + 10 warm calls on real inputs): OPSIN resolve **583×**,
molecule render **7.5×**, page render **33×** (wired and smoke-tested), crop **2×**,
reconstruct assemble **11.7×** (measured, not wired in the frozen tree because the operation is
~5 ms; deferred to V0.1.7). Determinism: identical keys across processes and identical values
cold-vs-warm for all five operations.

## 5. Acceptance against the brief

`V016_ACCEPTANCE_REPORT.json`: **5 of 11 targets met**. Met: R10, single-dummy reconstruction,
product consistency, transfer, illegal assembly. Missed: reactant stereo-exactness (connectivity
exceeds the target), figure soft F1 on the blind subset, document blind recall, both token targets.
The headline is deliberately mixed:

* deterministic reconstruction: **accepted**;
* document index as implemented: **rejected** (no retrieval-behaviour change, +53% tokens);
* figure accuracy generalisation: **regression detected** (−25.7pp soft F1 on the blind subset).

## 6. Honest limits

1. The blind subsets are small (8 figures, 2 papers) because the full frozen splits (60 / 8) are
   beyond this round's budget; the small-n CIs are reported and no claim rests on a CI that crosses
   zero.
2. E01–E03 were **not materialised** as model arms: reconstruction and document-index layers both
   need `src/tools.js`, and the converged SKILL.md is E03's own deliverable, so file-disjoint layers
   would measure a toolset the agent is not told about. `ARM_LAYERS.json` records the decision and
   the deterministic surrogates; only E00/E04 were run, as the brief requires for the blind claim.
3. No human audit was performed — the pilot sample and protocol are prepared
   (`benchmark/reports/v016/human_audit/`), so **VRPH stays a modelled estimate**.
4. The gold ACL lock denies reads for the same OS user; it is a real deny with a negative control,
   not a security boundary (an adversarial agent with `WRITE_DAC` could remove it). The trajectory
   audit is retained as a second barrier.
5. The D05 (PDF + SI) tier is still unmeasurable: the public archive contains no Supporting
   Information.
6. ReactionSeek remains `reference_missing`; no gold was fabricated and it is not scored.

## 7. What V0.1.7 should do, in order

1. **Make the index the only retrieval path** in the document prompt/skill contract (e.g. cap
   whole-page text reads and require `index-lookup` for page location), then re-measure on the 8
   blind papers that are already frozen — this is a policy change, not more index code.
2. **Withdraw the figure-efficiency pressure** and add a dense-scope completeness gate (read every
   printed entry; crop rows before transcription), validating on the 234 figures still untouched.
3. **Human audit** of the prepared pilot sample to replace modelled VRPH with a measured one.
4. The reconstruction tool is ready for production-scale [3+2] work; the remaining
   `annotation_stereo_omitted` / `stereo_conflict` classes need either SI text or review, not code.
