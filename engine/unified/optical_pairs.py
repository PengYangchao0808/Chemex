"""Retrieve exact matches among *observed* paper-local structures; never write a generated reactant."""

from collections import defaultdict
from rdkit import Chem
from chemex.engine import reaction_center as rc
from .sources import plain
from .identity import identifier


def pairs(images, names):
    db = defaultdict(list)
    for x in images:
        if x["smiles"] and x["confidence"] >= 0.65:
            db[plain(x["smiles"])].append(
                dict(smiles=x["smiles"], label=x["label"], image=x["visual_id"])
            )
    for i, x in enumerate(names):
        if x["opsin"] and (len(x["name"]) >= 14 or x["kind"] == "literal_reagent"):
            db[plain(x["opsin"])].append(dict(smiles=x["opsin"], label=x["label"], name_id=i))
    out = []
    for sm in sorted(db):
        m = Chem.MolFromSmiles(sm)
        for path in rc._rings(m):
            try:
                back = rc._reverse(m, path)
            except (RuntimeError, ValueError):
                continue
            if back is None:
                continue
            parts = Chem.MolToSmiles(back).split(".")
            if not all(a in db for a in parts):
                continue
            a = ".".join(db[k][0]["smiles"] for k in parts)
            center = rc.identify(a, db[sm][0]["smiles"])
            if center.status == "exact":
                out.append(dict(family=center.family, left=[db[k] for k in parts], right=db[sm]))
    return out


def associate(rows, candidates):
    # Require a unique full assignment of all participant labels and structures before pinning.
    import itertools

    for i, r in enumerate(rows):
        if (
            r["origin"] != "text"
            or not r["reactants"]
            or len(r["products"]) != 1
            or r["outcome"] != "formed"
        ):
            continue
        options = set()
        for k, c in enumerate(candidates):
            if len(c["left"]) != len(r["reactants"]):
                continue
            for seq in itertools.permutations(c["left"]):
                vals = []
                for p, choices in zip(r["reactants"] + r["products"], [*seq, c["right"]], strict=True):
                    s = {
                        x["smiles"]
                        for x in choices
                        if x["label"] and identifier(x["label"]) == identifier(p["label"])
                    }
                    if len(s) != 1:
                        break
                    vals.append(next(iter(s)))
                else:
                    options.add((k, tuple(vals)))
        if len(options) == 1:
            k, assign = next(iter(options))
            for p, sm in zip(r["reactants"] + r["products"], assign, strict=True):
                p.update(smiles=sm, source="optical_label_pair")
            r["optical_pair"] = k
            r["issues"].append("CHECK_VISUAL_PAIR")
