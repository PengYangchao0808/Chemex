"""Inspect decode failures: what exactly differs between the assembled and the annotated molecule."""
from __future__ import annotations

import argparse
import json
import sys

from rdkit import Chem, RDLogger

RDLogger.DisableLog("rdApp.*")

from benchmark.v016.common import DATA, mol_key, mol_of
from benchmark.v016.decompose import (  # noqa: E402
    assemble_sites,
    decompose_molecule,
    template_sites,
)
from benchmark.v015.common import read_json  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reason", default="assembled_but_wrong")
    parser.add_argument("--limit", type=int, default=4)
    args = parser.parse_args()
    gt = read_json(DATA / "derived" / "GT_RECON.json")["figures"]
    shown = 0
    counts = {"stereoOnly": 0, "connectivity": 0, "unparseable": 0}
    for figure, entry in sorted(gt.items()):
        template = entry.get("reactionTemplate") or {}
        for label, reaction in sorted((entry.get("detailedReactions") or {}).items()):
            for side in ("reactants", "products"):
                gold_mols = [mol_of(smiles) for smiles in (reaction.get(side) or [])]
                if any(
                    mol is not None and any(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms())
                    for mol in gold_mols
                ):
                    continue
                for concrete in reaction.get(side) or []:
                    for template_smiles in template.get(side) or []:
                        result = decompose_molecule(template_smiles, concrete)
                        if result.get("reason") != args.reason:
                            continue
                        decomposition = (result.get("decompositions") or [{}])[0]
                        assembled = decomposition.get("assembled")
                        gold = mol_key(mol_of(concrete))
                        same_conn = (
                            mol_key(mol_of(assembled), stereo=False) == mol_key(mol_of(concrete), stereo=False)
                            if assembled
                            else False
                        )
                        if assembled is None:
                            counts["unparseable"] += 1
                        elif same_conn:
                            counts["stereoOnly"] += 1
                        else:
                            counts["connectivity"] += 1
                        if shown < args.limit:
                            shown += 1
                            print("=" * 100)
                            print(f"{figure} / {label} / {side}")
                            print("  template :", template_smiles)
                            print("  sites    :", decomposition.get("siteGroups"))
                            print("  assembled:", assembled)
                            print("  gold     :", gold)
                            print("  same connectivity:", same_conn)
    print("counts:", json.dumps(counts))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
