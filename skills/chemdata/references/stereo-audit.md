# Stereo audit: verify drawn stereochemistry before and after structure work

**Load when** a drawing carries wedges, hashes, E/Z double bonds or an R/S, E/Z, dr, ee or "racemic"
label, and always after OCSR, molblock conversion, R-group expansion, reverse assembly or scaffold peel.
**Load when not** the extraction is plain connectivity from text with no stereo descriptors at all.

## Why this reference exists

V0.1.2 measured the failure mode: stereochemistry was compared only as whole-SMILES equality, so a
correct connectivity with a missing wedge was indistinguishable from a wrong skeleton, and 22 of 200
molecule images lost stereo while keeping connectivity. The deterministic tools below turn "the
stereo is off" into a list of centres and double bonds with assigned / unassigned / inverted states.

## Step 1 — audit before editing

Call `chemdata_chem` with `command: "stereo-audit"` and the SMILES (or molblock/file). Use the JSON it
returns, never your own SMILES parsing:

- `canonicalSmiles` — isomeric canonical form; this is what the package must carry;
- `connectivity` — non-isomeric canonical form; a change here is a constitutional error, not a stereo one;
- `potentialStereocentres` — count of atoms RDKit considers stereogenic;
- `assignedStereocentres` / `unassignedStereocentres` — the audit's core signal;
- `doubleBonds` — each E/Z-capable bond with its current assignment and the drawn substituent count;
- `ambiguous` — centres where the drawing cannot decide the configuration.

Rule: a structure with drawn wedges/hashes must not come back with all centres unassigned. If it
does, the reading lost information; go back to the image before accepting the structure.

## Step 2 — diff two structures on the same atom mapping

Call `chemdata_chem` with `command: "stereo-diff"`, `a` = before, `b` = after. Use it whenever a
tool transformed the structure: canonicalisation, molblock round-trip, template expansion,
`rgroup reverse-rgroup`, `reverse-assemble`, or a manual edit. It reports, per mapped atom:

- centres whose configuration changed, was added or was removed;
- double bonds whose E/Z assignment changed, was added or was removed;
- centres that became unassigned or newly assigned.

Only the intended variable position may change in a template operation. Any other delta is a defect
in the transformation, not a detail to document away.

## Step 3 — repair rules

1. **Not drawn means not assigned.** No wedge, hash or E/Z label → no `@`/`@@`, no `/` or `\` in the
   emitted SMILES. Never invent stereochemistry to look complete.
2. **Drawn but lost.** Re-read a zoomed crop (`chemdata_document` crop + `read_image`) and audit
   again. Accept only when the audit assigns exactly the centres the drawing shows.
3. **E/Z** is assigned only when both substituents on each end are drawn; a wavy bond or "E/Z mixture"
   stays unassigned and is flagged.
4. **Racemate / unknown / dr, ee text** is evidence about the sample, not a configuration: keep the
   structure unassigned and record the text in the package flags/notes.
5. **After expansion or reverse assembly**, run `stereo-diff` against the template. A new centre that
   arose from the variable group is expected; changes elsewhere are bugs.
6. **Relative vs absolute** configuration: a drawing with relative wedges is still assigned per the
   drawing; do not downgrade it to unassigned, but record the evidence in the stereo note.

## Step 4 — report the decision

For each experiment/outcome record a short stereo decision:

- `decision`: `assigned`, `unspecified`, `ambiguous`, `racemic`, `lost_in_conversion`, `inverted`;
- `evidence`: what the drawing shows (wedge/hash, E/Z geometry, printed label, crop id);
- `tool`: `stereo-audit` / `stereo-diff` output summary that supports the decision.

The decision belongs on the record; the raw tool output does not have to be copied into the package.

## Worked example — measured in V0.1.3

The Stereo Guard sent only connectivity-preserving second opinions to a stereo re-check. Of 7 applied
changes on 184 scoreable molecules: 5 fixed a wrong stereo answer, 1 broke a previously correct one
(ACS-0052), 1 was neutral. Net +4 (0.7935 → 0.8152 stereo-aware exact match), false-fix rate 1/7,
cost ≈337k extra tokens and ≈1490 s measured wall time for 200 molecules. The reference exists so the
next release re-measures those numbers instead of assuming the guard is free or always right.

## Hard stops

- Do not emit a SMILES with stereochemistry the drawing does not support.
- Do not "fix" a stereo answer by copying a reference SMILES; the guard must be evidence-driven.
- Do not accept a transformation that changed connectivity just to preserve stereo.
- Do not report stereo accuracy from a set where the reference SMILES itself is unparseable.
