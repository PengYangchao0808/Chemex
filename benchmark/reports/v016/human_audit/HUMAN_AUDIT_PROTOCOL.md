# First human-audit pilot (V0.1.6)

Status: **prepared, not performed**. No human auditor was available in this session, so
`VRPH` stays a modelled estimate and nothing below is reported as a measured human rate.

## Sample
- file: `benchmark/reports/v016/human_audit/HUMAN_AUDIT_SAMPLE.jsonl` (16 predicted reactions)
- reconstruction: up to one dev figure per template stratum (single / labeled_multi /
  ambiguous_multi / fixed), first 8 printed examples each;
- documents: the two V0.1.6 document-dev papers, first 8 predicted reactions each;
- selection is deterministic (task order + declared cap); the sample is development data,
  not the blind set.

## Procedure (per row, one row at a time)
1. Open the cited page/quote in the source PDF (or the R-group figure) and compare it with
   `prediction`.
2. Set `verdict` to exactly one of `confirm`, `edit`, `reject`, `missing`.
3. For `edit`, write the corrected reaction JSON into `editedSmiles`; for `missing`, write
   the reaction the extraction missed into `missingReaction`; for `reject`, give a one-line
   `notes` reason.
4. Record `timeSpentSeconds` for the row (wall clock, including reading the evidence).
5. Do not consult the reference annotations while timing; only the printed figure/paper.

## What the timing feeds
- `VRPH = verified reactions / human hours` from the sum of `timeSpentSeconds` over rows
  whose verdict is `confirm` or `edit` (a `reject` costs time but produces no verified row);
- `C_verified = (machine tokens priced + human hours priced) / verified reactions`.

## Honest limits
- n is a pilot, not a productivity measurement; a single auditor's timing has no confidence
  interval and the rows are not a random sample of the corpus;
- the Web Workbench import of this sample (ReviewPackage projection) is a V0.1.7 item; this
  pilot is a JSONL so it can be run without any UI work.
