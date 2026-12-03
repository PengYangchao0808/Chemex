# Stereo audit: verify drawn stereochemistry before and after structure work

Load this reference whenever a structure carries wedges, dashes, or E/Z double bonds, and always after
any format conversion, template expansion or reverse assembly.

## Deterministic checks first

- `chemdata_chem` with `command: "stereo-audit"` and `smiles` (or `molblock`/`file`) returns
  `tetrahedral` / `doubleBonds` counts (`potential`, `assigned`, `unassigned`, `ambiguous`), per-centre
  CIP when assignable, invalid chiral tags and warnings. Run it on every structure before emitting it
  and again after conversion.
- `chemdata_chem` with `command: "stereo-diff"`, `a` and `b`, compares two connectivity-identical
  structures on an atom mapping and reports each difference (`tetrahedral` / `doubleBond`,
  `assignmentA`, `assignmentB`, `status`). Never compare SMILES `@`/`@@` counts by eye; atom order and
  symmetry make that meaningless.

An unassigned potential centre is **not automatically an error**: the authors may have drawn the
compound without defining that centre. Only the drawing decides, never the reference answer.

## Two-stage recognition

1. **Stage 1 — normal recognition.** Keep the pipeline that already works; do not re-read every image
   several times.
2. **Stage 2 — targeted re-check, only when triggered.** Re-examine the original image for one of:
   - a stereocentre is drawn with a wedge/dash but the transcription has it unspecified;
   - a double bond is drawn with clear geometry but the transcription has no E/Z;
   - two independent transcriptions of the same drawing share connectivity but differ in stereo;
   - a conversion (molblock ↔ SMILES, R-group expansion, reverse assembly) changed the assigned
     stereo count.

## Acceptance rule for a re-checked answer

Accept a new transcription only when all three hold:

1. it parses and keeps the same connectivity as the first answer;
2. it assigns strictly more stereo features than the first answer (or resolves a documented conflict);
3. it is supported by the drawn image — a second model agreeing is supporting evidence, not proof.

Otherwise keep the first answer. **Never invent a configuration the drawing does not show**, and never
copy a configuration from a reference package.

## What to record

For every structure: the first answer, the trigger (if any), the second answer, `stereo-diff` between
them, which one was kept and why. A wrong correction costs accuracy: report the number of structures
whose stereo got worse after the guard (the false-fix rate) next to the number that improved.
