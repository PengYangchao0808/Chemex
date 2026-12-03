# Condition disambiguation: which expression belongs to the reaction

Load this reference when a procedure contains more than one temperature or duration, or when it
describes workup, purification, drying or analysis in the same paragraph as the reaction.

## Pipe: enumerate deterministically, then attribute semantically

1. Run `chemdata_normalize` with `command: "scan-text"` on the whole experimental passage. It returns
   every temperature, time, yield, pressure, concentration, equivalents and amount candidate with
   `candidateId`, `raw`, `start`, `end` and a short `context`, and it never assigns a candidate to an
   experiment. Treat it as the candidate universe: a condition that is not in the scan still has to
   be justified by a literal in the text.
2. Run `command: "batch"` on the scan output to normalize every candidate in one call. Qualifiers
   survive: `<10%` keeps operator `<`, `about 84.7%` becomes `~84.7`, `54% (2 steps)` carries
   `scopeHint.sequence`, `overnight` and `RT` carry their convention warnings. Never retype a value
   the batch result already normalized.
3. Assign each candidate to exactly one **stage** using the sentence it appears in:

   | Stage | Typical wording | Goes into `conditions`? |
   |---|---|---|
   | `preparation` | "dissolved in", "suspended in", "the solution of" | No, unless the same solvent carries the reaction |
   | `addition` | "was added", "was added dropwise", "charged with" | No |
   | `reaction` | "stirred at", "heated to", "maintained at", "for 16 h" | Yes |
   | `workup` | "quenched", "extracted", "washed", "concentrated under reduced pressure" | No |
   | `purification` | "chromatography", "recrystallised", "dried at 60 °C", "freeze-drying" | No |
   | `analysis` | "NMR", "HPLC", "yield was determined" | No for conditions; yield may be reported |

4. **Condition Coverage Check (mandatory before emitting).** Every candidate from step 1 must have a
   disposition recorded in the package: attached to the experiment's `conditions`, declared as a
   different stage, or flagged for review. A candidate may never disappear silently, and a candidate
   must never be forced into `conditions` just to satisfy coverage.

## Rules that fix observed V0.1.2 errors

- **Reaction vs drying**: a drying cabinet temperature ("dried at 60 °C") and a rotary-evaporator
  bath temperature are purification, not reaction temperature.
- **Reaction vs purification solvent**: DMSO used to dissolve the residue for preparative HPLC is a
  purification solvent, not the reaction solvent; only the medium of the actual reaction belongs in
  `conditions.solvent`.
- **Reagent vs solvent**: TFA used as an additive or catalyst is not the reaction solvent; report it
  under reagents/conditions commentary, not as `solvent`.
- **Multiple stages in one entry**: when a text genuinely reports two reaction stages (for example
  "stirred at 0 °C for 30 min, then warmed to room temperature for 12 h"), keep the reported values
  and flag the experiment as multi-stage for review instead of silently collapsing them to one
  temperature and one time.
- **Unnumeric but reported**: `RT`, `room temperature`, `overnight`, `reflux` stay in `raw` with the
  operator/normalization the batch result states; a convention value is a convention, not a
  measurement written by the authors.

## What this reference never does

It never decides chemistry that the text does not state (no inferred exotherm, no implied solvent),
and it never rewrites a reported value to match a reference answer. If the stage of a candidate is
genuinely ambiguous, flag it (`CONDITION_SCOPE_AMBIGUOUS`) and leave the value as reported.
