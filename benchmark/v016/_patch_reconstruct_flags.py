"""Register the reconstruction operator flags that the V0.1.6 contract exposes.

`chemdata_reconstruct` already forwarded ``--template/--substituents/--cases/--concrete``; the new
operators need ``--rgroups`` (bind), ``--site-hint`` (bind), ``--sites`` (assemble-sites),
``--assignments`` + ``--reactant-template/--product-template`` (transfer).  Without these the host
schema silently drops the argument and the Python side reports a missing-input error.
"""
from __future__ import annotations

from pathlib import Path

PATH = Path("src/tools.js")
text = PATH.read_text(encoding="utf-8")

OLD_PROPS = """        cases: { type: 'string', description: 'JSON list for assemble-batch: [{"id","template","substituents"}].' },
        concrete: { type: 'string', description: 'Concrete reaction JSON (check / derive).' },
      },"""
NEW_PROPS = """        cases: { type: 'string', description: 'JSON list for assemble-batch: [{"id","template","substituents"}].' },
        concrete: { type: 'string', description: 'Concrete reaction JSON (check / derive).' },
        rgroups: { type: 'string', description: 'JSON object mapping R labels to fragment SMILES (bind).' },
        sites: { type: 'string', description: 'JSON Attachment Graph or site-keyed group map (assemble-sites / bind).' },
        siteHint: { type: 'string', description: 'Optional Attachment-Graph site that resolves a bare-fragment ambiguity (bind).' },
        assignments: { type: 'string', description: 'JSON label/site assignments of the reactant side (transfer).' },
        reactantTemplate: { type: 'string', description: 'Reactant-side Markush template SMILES or template JSON (transfer).' },
        productTemplate: { type: 'string', description: 'Product-side Markush template SMILES or template JSON (transfer).' },
      },"""
assert OLD_PROPS in text, "reconstruct properties block not found"
text = text.replace(OLD_PROPS, NEW_PROPS, 1)

OLD_FLAGS = """      pushFlag(argv, '--cases', args.cases)
      pushFlag(argv, '--concrete', args.concrete)
      return fromPython(await python.run('reconstruct.py', argv, { signal: exec?.signal }))"""
NEW_FLAGS = """      pushFlag(argv, '--cases', args.cases)
      pushFlag(argv, '--concrete', args.concrete)
      pushFlag(argv, '--rgroups', args.rgroups)
      pushFlag(argv, '--sites', args.sites)
      pushFlag(argv, '--site-hint', args.siteHint)
      pushFlag(argv, '--assignments', args.assignments)
      pushFlag(argv, '--reactant-template', args.reactantTemplate)
      pushFlag(argv, '--product-template', args.productTemplate)
      return fromPython(await python.run('reconstruct.py', argv, { signal: exec?.signal }))"""
assert OLD_FLAGS in text, "reconstruct pushFlag block not found"
text = text.replace(OLD_FLAGS, NEW_FLAGS, 1)

PATH.write_text(text, encoding="utf-8")
print("reconstruct operator flags registered")
