# R-group reconstruction — shared scaffold, peel, fill, assemble

**Load when** a paper draws one generic scaffold and tabulates substituents, uses `R1`/`R2` dummies,
or leaves a reactant undrawn so the entry's structures must be completed from a template.

**Load when not** every entry draws its own complete structures; then read them directly and use this
file only to verify that the entries really share one scaffold.

## The template object

A `template` in the package holds what is genuinely shared:

- `templateId` (`tpl_*`) and a human `label` such as the reaction class.
- `reactants` and `products` as `species`, using dummy atoms (`[*:1]`, `[1*]`) only where the paper
  actually draws a variable position.
- `rgroups`: one entry per variable, with the R label exactly as drawn (`R1`, `R2`) and, when the
  drawing or text states it, `atSmiles` for the attachment environment.
- `sharedConditions` for conditions stated once for the whole series.
- `evidenceRefs` pointing at the scheme that draws the scaffold.

A concrete `experiment` points at the template with `templateRef`. The concrete structures belong to
the experiment or outcome, never inside the template.

## Decision tree

1. **Scaffold drawn once with R dummies, a table of values.** Run
   `rgroup.py detect-dummies` to list the dummy labels. For each table row, map the printed value to
   its R label, then `rgroup.py expand --template <tmpl> --rgroups '{"R1":"...","R2":"..."}'`. Validate
   every expanded structure with `chemistry.py validate` and render it.
2. **Every entry draws a complete structure.** Do not reconstruct: extract directly. Optionally run
   `rgroup.py reverse-rgroup` with the template to confirm each product really matches the scaffold,
   and record a mismatch as `SCAFFOLD_MISMATCH`.
3. **Products drawn, reactants partly undrawn.** `rgroup.py reverse-assemble` may recover a reactant
   only by cutting an *acyclic single bond* of the product. Treat its output as a candidate, never as
   confirmed: validate it, and if no reported reagent corroborates it, flag `REACTANT_UNDERDETERMINED`.
4. **Ring-forming reaction, including the [3+2] nitrone/alkene case.** `reverse-assemble` returns no
   candidates by design, because the formed bonds are ring bonds. Do not work around it. If the
   partners are not drawn or named, they are absent: record the experiment with the product only and
   flag it. Deriving "it must have been a nitrone plus an alkene" from the product is mechanism
   reasoning and is out of scope for ChemData.
5. **Generic R group with no value list** (`R = alkyl`, `Ar`, `Het`): template only. A concrete
   product cannot be produced; flag `STRUCTURE_UNDERDETERMINED`.

## When reverse assembly is underdetermined

`rgroup.py reverse-assemble` documents its own limits. Treat each one as a reason to stop:

- It sees only acyclic single bonds; ring bonds, ring fusions, and ring closures are invisible.
- It has no atom mapping, so it cannot model a bond-order change or an oxidation-state change.
- It never infers catalysts, additives, or solvents.
- It can return several equally plausible cut pairs; equal plausibility means underdetermined, and
  the tool says so. Do not pick the pair that "looks like" the paper's chemistry.
- A symmetric product can be cut in more than one way with the same two fragments; that redundancy is
  harmless only if both fragments are identical.

## Stereo at a substituted or newly formed bond

- Substituting a dummy replaces a bond; it cannot create stereochemistry. If the position becomes a
  stereocentre in the concrete structure, the configuration must come from a drawing or a text
  statement, and `expand` will not supply it.
- If the template carries stereo and the expansion changes the local symmetry, the result's
  stereocentres may not be the intended ones: render the result and check every marked centre.
- A product drawn with a wedge at a ring junction, expanded from a flat template, has unspecified
  stereo. Keep it unspecified and flag `STEREO_UNRESOLVED`; see `lessons/stereochemistry.md`.
- `dr` is a ratio, not a configuration. Never use a reported `dr` value to choose a single
  stereoisomer for the product SMILES.

## Worked micro-examples

- Template `[*:1]C(=O)N[*:2]` with `{"R1":"CC","R2":"OCC"}` expands to one concrete amide. Two dummy
  labels, two values, one product; this is the canonical fill operation.
- A table cell lists `R1 = Me, Et, Bn` under one drawn scaffold: three concrete products, three
  experiments if the conditions differ, and one template.
- A nitrone cycloaddition product is drawn as an isoxazolidine with a dashed ring-junction bond. The
  template holds the ring with unspecified junction stereo; the product's stereo comes from the
  drawing. `reverse-assemble` yields nothing, as expected for a ring-forming reaction.
- A paper draws a product and names the alkene but not the nitrone. Both partners are then partially
  undrawn. Record the alkene from the name (validated), leave the other partner absent rather than
  reconstructing the nitrone from the ring.

## Do / don't

| Do | Don't |
|---|---|
| Map each printed value to its R label | Substitute the first column into `R1` by position |
| Keep dummies only in the template | Leave `[R1]` in a concrete product |
| Validate and render every expanded structure | Trust an expansion without a structure check |
| Treat reverse-assemble output as a candidate | Present a cut fragment as the reported reagent |
| Record underdetermined partners as absent | Invent the partner from the product's skeleton |
| Keep the paper's R-value order | Re-sort substituents for tidiness |

## Escalate

Dummy count different from the value count, a value list that does not match the printed labels, an
expansion that fails validation, or a scaffold mismatch: stop, raise `RGROUP_MISMATCH` or
`STRUCTURE_UNDERDETERMINED`, and leave the affected entries `needs_review`. A template plus honest
gaps is a valid package; a filled template with guessed values is not.

## Bulk deterministic assembly (`reconstruct.py`)

When a scope figure enumerates many examples, assemble all of them in ONE tool call instead of one
`expand` per molecule and instead of writing the assembled product by hand:

```
reconstruct.py assemble-batch --cases '[
  {"id":"4a","template":{"reactants":["[*:1]C(=O)NN=CC(F)(F)F"],"products":["[*:1]C(=O)N1NC(C(F)(F)F)N=C1N"]},
   "substituents":{"1":"[*]c1ccccc1"}},
  {"id":"4b","template":{...},"substituents":{"1":"[*]C","2":"H"}}
]'
```

- `substituents` keys are the template dummy labels (`"1"` for `[*:1]`, `"2"` for `[*:2]`, `"R1"` is
  accepted). Give the fragment with its attachment atom marked by a dummy (`[*]c1ccccc1`), not a bare
  SMILES, when the fragment is asymmetric: the bare form loses which atom bonds to the core.
- Write `"H"` for a variable position that the concrete example leaves as hydrogen. Omitting it makes
  the assembly fail rather than silently guessing.
- The reply's `results[].products`/`reactants` are canonical RDKit SMILES with explicit hydrogens
  removed; use them verbatim as the final structures and set `constructedBy: "tool"`.
- `reconstruct.py check --template ... --substituents ... --concrete ...` tells you whether a final
  structure you already have is what the tool would build. A `false` means the structure was written by
  hand or the substituent mapping is wrong; fix the mapping, do not keep the hand-written SMILES.
- Two dummies that share one label (`*` twice in a template) cannot be assembled deterministically:
  re-label them from the printed R positions before assembling. If the figure does not distinguish them,
  the examples are genuinely ambiguous — keep the template generic and say so.
- Stereo on a newly substituted position or a ring junction is not created by assembly. If the drawing
  shows wedges/E-Z at that position, transcribe it from the drawing and mark the entry `STEREO_UNRESOLVED`
  when it cannot be reconciled with the tool output.
