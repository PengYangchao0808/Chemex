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
