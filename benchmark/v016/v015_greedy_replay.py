"""Replay the shipped V0.1.5 reconstruction path (greedy reverse-rgroup + expand) per split.

The point is an apples-to-apples "old tool" number on the frozen V0.1.6 split, computed with the
V0.1.5 code itself (``benchmark.v015.oracle_reconstruct.derive_from`` / ``_expand_side`` and
``benchmark.v015.score_recon`` normalisation), so the V0.1.6 ceiling can be compared with the tool
that V0.1.5 actually shipped instead of with a re-implementation.
"""
from __future__ import annotations

import json
from collections import Counter

from benchmark.v015.common import read_json, utc_now, write_json
from benchmark.v015.oracle_reconstruct import (
    _expand_side,
    _mol_smiles,
    _side_key,
    derive_from,
    template_stratum,
)
from benchmark.v016.common import DATA, DATASETS, REPORTS
from benchmark.v016.decompose import is_dummy


def main() -> int:
    gt = read_json(DATA / "derived" / "GT_RECON.json")["figures"]
    split_payload = read_json(DATASETS / "SPLITS_RECON_V016.json")
    split_of = {}
    for split in ("dev", "test"):
        for figure in split_payload[split]["figureKeys"]:
            split_of[figure] = split
    totals: dict[str, Counter] = {}
    strata: dict[tuple[str, str], Counter] = {}
    for figure, entry in sorted(gt.items()):
        split = split_of.get(figure, "unsplit")
        template = entry.get("reactionTemplate") or {}
        stratum = template_stratum(template)
        for label, reaction in sorted((entry.get("detailedReactions") or {}).items()):
            gold_reactants = _mol_smiles(reaction.get("reactants"))
            gold_products = _mol_smiles(reaction.get("products"))
            gold_dummy = False
            for smiles in gold_reactants + gold_products:
                from benchmark.v016.common import mol_of

                mol = mol_of(smiles)
                if mol is not None and any(is_dummy(atom) for atom in mol.GetAtoms()):
                    gold_dummy = True
            for bucket in (split, "all"):
                totals.setdefault(bucket, Counter())["examples"] += 1
                strata.setdefault((bucket, stratum), Counter())["examples"] += 1
                if gold_dummy:
                    totals[bucket]["goldUnresolved"] += 1
                    strata[(bucket, stratum)]["goldUnresolved"] += 1
                    continue
                for side, template_side, gold_side in (
                    ("reactants", _mol_smiles(template.get("reactants")), gold_reactants),
                    ("products", _mol_smiles(template.get("products")), gold_products),
                ):
                    groups, _notices = derive_from(template_side, gold_side)
                    try:
                        expanded = _expand_side(template_side, groups)
                    except Exception:  # noqa: BLE001
                        expanded = []
                    ok = bool(expanded) and _side_key(expanded) == _side_key(gold_side)
                    totals[bucket][f"a0_{side}_ok"] += int(ok)
                    strata[(bucket, stratum)][f"a0_{side}_ok"] += int(ok)
                # A1: reactant-derived labels assembled onto the product template
                reactant_groups, _ = derive_from(
                    _mol_smiles(template.get("reactants")), gold_reactants
                )
                try:
                    transferred = _expand_side(_mol_smiles(template.get("products")), reactant_groups)
                except Exception:  # noqa: BLE001
                    transferred = []
                ok = bool(transferred) and _side_key(transferred) == _side_key(gold_products)
                totals[bucket]["a1_product_ok"] += int(ok)
                strata[(bucket, stratum)]["a1_product_ok"] += int(ok)

    def block(counter: Counter) -> dict:
        attempted = counter["examples"] - counter["goldUnresolved"]
        return {
            "examples": counter["examples"],
            "goldUnresolved": counter["goldUnresolved"],
            "attempted": attempted,
            "a0ProductExact": round(counter["a0_products_ok"] / attempted, 4) if attempted else None,
            "a0ReactantExact": round(counter["a0_reactants_ok"] / attempted, 4) if attempted else None,
            "a1ProductExact": round(counter["a1_product_ok"] / attempted, 4) if attempted else None,
        }

    payload = {
        "schema": "chemex.v016.v015-greedy-replay/1",
        "generatedAt": utc_now(),
        "method": (
            "the shipped V0.1.5 path replayed on the frozen V0.1.6 split: derive substituents with "
            "rgroup.reverse_rgroup (greedy first match) and expand with rgroup.expand, exactly the "
            "code behind the V0.1.5 RECONSTRUCTION_ORACLE a0/a1 numbers"
        ),
        "blocks": {bucket: block(counter) for bucket, counter in sorted(totals.items())},
        "strata": {
            f"{bucket}:{stratum}": block(counter)
            for (bucket, stratum), counter in sorted(strata.items())
        },
    }
    out = REPORTS / "V015_GREEDY_REPLAY.json"
    write_json(out, payload)
    print(json.dumps(payload["blocks"], indent=2))
    for key, value in payload["strata"].items():
        print(key, {k: value[k] for k in ("examples", "a0ProductExact", "a0ReactantExact", "a1ProductExact")})
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
