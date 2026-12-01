# Nitrone [3+2] cycloadditions — domain reference

**Load when** an entry is a nitrone 1,3-dipolar cycloaddition, a nitrone is drawn or named, or a
product is an isoxazolidine and the regio-/stereochemistry, the yield scope, or the substrate
identity must be decided.

**Load when not** the reaction is a different class; the general extraction rules still apply, and
this file's domain expectations can mislead if forced onto another transformation.

## The transformation, precisely

- A nitrone is a 1,3-dipole with a carbon–nitrogen double bond and an N-oxide: `C=N+(O-)`.
- Reaction with an alkene (the dipolarophile) gives a five-membered isoxazolidine ring: O and N
  adjacent, three carbons. The ring is numbered O1, N2, C3, C4, C5.
- The nitrone carbon becomes C3 and the nitrone nitrogen becomes N2. The two alkene carbons become
  C4 and C5. This mapping is what makes "which alkene carbon is attached to C3" the regiochemistry
  question.
- The two regiochemical outcomes are therefore the 3,4-disubstituted and 3,5-disubstituted
  isoxazolidines. Record what is drawn or named; do not apply "normal/abnormal" demand labels unless
  the paper uses them.
- Up to three new stereocentres can appear (C3, C4, C5). Relative stereochemistry across the ring is
  commonly described as cis/trans or endo/exo; absolute configuration is rarely reported.

## Substrate classes seen in this corpus

- Intramolecular variants: an alkene tethered to the nitrone, so the cycloaddition closes a fused or
  bridged polycyclic isoxazolidine. The dev paper's entries (p05, labels 10–23) are of this kind, and
  all share one scaffold.
- Nitrones carry substituents that make the C=N geometry meaningful (see E/Z below). The corpus also
  records nitrones embedded in cyclic frameworks, where the drawn ring already fixes much of the
  relative stereochemistry.
- Do not generalise beyond the entries you actually read: counts and classes in `docs/DATA_NOTES.md` are
  corpus metadata, not chemistry you may cite for a specific paper.

## E/Z nitrone geometry

- A nitrone's C=N bond has two geometric isomers. E and Z nitrones can give different diastereomeric
  products, so the drawn geometry is information, not decoration.
- If the drawing shows a defined geometry, encode it in the nitrone SMILES (`/` or `\`) and check with
  `chemistry.py canonicalize`; RDKit reports E/Z support in its structure checks.
- If the drawing is ambiguous or the text is silent, do not add a double-bond stereo descriptor.
  Flag the ambiguity if the product's stereochemistry appears to depend on it.
- Never assume the thermodynamically favoured nitrone. That is inference, not extraction.

## Traps specific to this class

1. **`1,3-dipolar` is about the dipole's termini, not a product relationship.** Do not rename the
   reaction class, and do not renumber ring atoms to make "1,3" appear in the product.
2. **Ring naming.** Isoxazolidine (saturated), isoxazoline (one double bond), isoxazole (aromatic) are
   different rings. Authors sometimes use "isoxazolidine" loosely for a fused system. Store the
   author's name in `species.name` and let the validated structure carry the truth; flag
   `NAME_STRUCTURE_MISMATCH` if the name and the drawn ring disagree.
3. **The N–O bond is a real, sometimes labile feature.** Papers may report the cycloadduct and then a
   ring-opened or N–O-cleaved product. Those are different outcomes or different steps, never a typo
   and never one merged structure.
4. **Two-step totals are common.** The nitrone may be prepared in a prior step (including in situ from
   a hydroxylamine and an aldehyde), so a reported `(2 steps)` yield is a sequence total. The scope is
   `sequence`; the cycloaddition step alone did not give that number.
5. **In situ nitrone generation is a scope question.** If the nitrone is formed in the pot rather than
   charged as an isolated substrate, the entry's conditions include the condensation. Record the
   reported conditions and set the scope from the text; do not silently split the sequence.
6. **Regioisomer and diastereomer mixtures.** A reported mixture or ratio (`3,4:3,5`, `dr 3:1`) is a
   ratio, not a yield. Keep it verbatim; never split one yield between products.
7. **endo/exo is not deducible from a flat drawing.** If the drawing omits the relative arrangement,
   the label is absent even when the paper's prose uses the word; anchor the prose if you store it.
8. **Catalyst and additive roles are not inferable from a `试剂/当量` column.** A Lewis acid or a base
   may be catalytic or stoichiometric; record the species and amount as written and leave the role
   unassigned unless the paper states it.
9. **`[3+2]` is a reaction-class tag in this corpus**, not an entry number or a yield. Do not read it
   as part of an entry label.

## Conditions actually recorded in the dev paper

The p05 dev entries (labels 10–23) record `1,2-dichlorobenzene` as solvent, `0.0025 M` concentration,
145–150 °C, 10 h thermal or 1.5 h at 150 °C under microwave heating, with additives screened across
rows (`DIPEA`, `BHT`, `TEMPO`, `K2CO3`, `MgSO4`, `4 Å molecular sieves`, and combinations). This is a
condition screen on one scaffold: the additive changes between rows, the scaffold does not. Extract
each row separately and never carry an additive across a row boundary.

## Checks before accepting a nitrone entry

- The product ring must contain adjacent N and O and be five-membered; `chemistry.py validate` plus a
  rendered `render.py reaction` SVG is the check.
- `chemistry.py reaction-check` should balance the drawn transformation. Intramolecular cases have one
  reactant and one product: the atom count must be identical.
- The product must not still contain a dummy atom or a nitrone `N+(O-)` fragment unless the paper
  reports a nitrone product.
- If stereo descriptors exist on the product, confirm each marked centre is visible in the drawing.
- If the entry reports a yield with no step annotation, scope stays `not_reported`; do not assume
  single-step because the arrow count is one.

## Do / don't

| Do | Don't |
|---|---|
| Map nitrone C→C3, N→N2, alkene C→C4/C5 | Guess the ring numbering from a name |
| Keep E/Z only when drawn or stated | Assume the more stable nitrone |
| Keep a ratio verbatim and flagged | Convert `dr 3:1` into two yields |
| Treat a `(2 steps)` total as a sequence | Assign that total to the cycloaddition step |
| Record additive species exactly as written | Label an additive "catalyst" from the column |
| Render the product ring before accepting it | Accept an OCSR ring without a visual check |

## Worked micro-examples

- The p05 dev screen: one drawn polycyclic nitrone/alkene scaffold, 14 table rows that change only the
  additive and sometimes the heating mode. Read: one template, 14 experiments, each with its own
  additive and its own anchor.
- A row reports `150 (microwave)` and `1.5 h`: peel the heating mode, normalise `150` against the
  column's °C header, store `heatingMode: microwave`, and keep the 10 h thermal rows distinct.
- A product drawn with a dashed ring junction and a reported `dr`: keep the relative drawing and the
  ratio, leave absolute configuration absent.
- A total reported as `54%（2 steps）` in a nitrone paper: the nitrone preparation is plausibly one of
  the steps, so the cycloaddition step cannot be credited with the total. `scope: sequence`.

## Escalate

Ambiguous nitrone geometry that changes the product, a product ring that fails validation, a reported
mixture with no ratio, or conditions that may belong to a preceding step: raise the flag, set
`needs_review`, and leave the uncertain value absent. Chemistry that looks "obvious" is exactly the
chemistry this reference exists to keep out of the package.
