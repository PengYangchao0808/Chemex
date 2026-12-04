"""Dump a few concrete examples per decomposition failure reason (diagnostic only)."""
from __future__ import annotations

import argparse
import json
import sys

from benchmark.v016.common import DATA, mol_of
from benchmark.v016.decompose import (
    _template_sites,
    decompose_molecule,
    decompose_side,
    mol_key,
)
from benchmark.v015.common import read_json


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--reason", default="")
    parser.add_argument("--limit", type=int, default=3)
    parser.add_argument("--stratum", default="")
    args = parser.parse_args()
    gt = read_json(DATA / "derived" / "GT_RECON.json")["figures"]
    from benchmark.v015.oracle_reconstruct import template_stratum

    seen: dict[str, int] = {}
    for figure, entry in sorted(gt.items()):
        template = entry.get("reactionTemplate") or {}
        stratum = template_stratum(template)
        if args.stratum and stratum != args.stratum:
            continue
        for label, reaction in sorted((entry.get("detailedReactions") or {}).items()):
            for side in ("reactants", "products"):
                block = decompose_side(template.get(side), reaction.get(side))
                reason = block.get("reason")
                if not reason:
                    continue
                key = f"{side}:{reason}"
                if args.reason and args.reason not in key:
                    continue
                if seen.get(key, 0) >= args.limit:
                    continue
                seen[key] = seen.get(key, 0) + 1
                print("=" * 100)
                print(f"{key}  stratum={stratum}  figure={figure}  example={label}")
                print("  template molecules:")
                for smiles in template.get(side) or []:
                    info = _template_sites(smiles)
                    print(
                        f"    {smiles}   status={info.get('status')} "
                        f"sites={info.get('sites')}"
                    )
                    print(f"    core={mol_key(info.get('core')) if info.get('core') is not None else None}")
                print("  concrete molecules:", (reaction.get(side) or []))
                print("  per-template reason:", block.get("perPair"))
                for concrete in reaction.get(side) or []:
                    for smiles in template.get(side) or []:
                        result = decompose_molecule(smiles, concrete)
                        if result.get("reason") == reason:
                            print("  detail:", json.dumps(result)[:900])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
