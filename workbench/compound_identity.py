"""Molecular identity and stereo checks shared by the graph and review endpoints."""
from __future__ import annotations

import hashlib
from collections import defaultdict
from typing import Any

from rdkit import Chem

_MOL_INFO_MEM: dict[str, dict[str, Any] | None] = {}


def has_structure_conflict(record: dict[str, Any]) -> bool:
    for issue in record.get("conflicts") or []:
        if isinstance(issue, dict):
            if issue.get("field") in ("structure", "reaction_smiles", "stereo", "product_smiles"):
                return True
            issue = issue.get("code")
        if issue in ("SI_TEXT_E_VS_SCHEME_Z", "SCHEME_TEXT_CONFLICT", "SI_NAME_CONFLICT"):
            return True
    return False


def _split_parent_and_counterions(smiles: str) -> tuple[str, list[str]]:
    parts = [p.strip() for p in str(smiles or "").split(".") if p.strip()]
    if len(parts) <= 1:
        return (parts[0] if parts else ""), []
    best_i = 0
    best_n = -1
    for i, part in enumerate(parts):
        m = Chem.MolFromSmiles(part)
        n = m.GetNumHeavyAtoms() if m is not None else -1
        if n > best_n:
            best_n = n
            best_i = i
    counterions = [p for i, p in enumerate(parts) if i != best_i]
    return parts[best_i], counterions


def analyze_smiles(smiles: str) -> dict[str, Any] | None:
    """Compute cached RDKit InChIKey-14, full InChIKey, and ``FindPotentialStereo`` stats."""
    raw = str(smiles or "").strip()
    if not raw:
        return None
    if raw in _MOL_INFO_MEM:
        return _MOL_INFO_MEM[raw]
    parent_raw, counterions = _split_parent_and_counterions(raw)
    if not parent_raw:
        _MOL_INFO_MEM[raw] = None
        return None
    mol = Chem.MolFromSmiles(parent_raw)
    if mol is None:
        _MOL_INFO_MEM[raw] = None
        return None
    try:
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        can_smi = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
        full_ik = Chem.MolToInchiKey(mol)
        ik14 = full_ik[:14]
        p_stereo = Chem.FindPotentialStereo(mol, cleanIt=True, flagPossible=True)
        tet_all = [si for si in p_stereo if si.type == Chem.StereoType.Atom_Tetrahedral]
        db_all = [si for si in p_stereo if si.type == Chem.StereoType.Bond_Double]
        assigned_chiral = sum(1 for si in tet_all if si.specified == Chem.StereoSpecified.Specified)
        assigned_db = sum(1 for si in db_all if si.specified == Chem.StereoSpecified.Specified)
        total_chiral = len(tet_all)
        total_db = len(db_all)
        info = {
            "parent_smiles": can_smi,
            "counterions": counterions,
            "ik14": ik14,
            "full_ik": full_ik,
            "assigned_centers": assigned_chiral,
            "total_centers": total_chiral,
            "assigned_db": assigned_db,
            "total_db": total_db,
            "is_flat": (total_chiral > 0 and assigned_chiral == 0) or (total_db > 0 and assigned_db == 0),
            "is_full_stereo": assigned_chiral == total_chiral and assigned_db == total_db,
            "svg_cache_key": hashlib.sha256(f"{can_smi}|{' .'.join(counterions)}".encode("utf-8")).hexdigest()[:16],
        }
    except Exception:
        info = None
    _MOL_INFO_MEM[raw] = info
    return info


def _is_stereo_superset(high_smi: str, low_smi: str) -> bool:
    """Require the same molecular graph and preserve every specified centre and bond."""
    hi = analyze_smiles(high_smi)
    lo = analyze_smiles(low_smi)
    if not hi or not lo or not hi["ik14"] or hi["ik14"] != lo["ik14"]:
        return False
    if hi["assigned_centers"] < lo["assigned_centers"] or hi["assigned_db"] < lo["assigned_db"]:
        return False
    if hi["assigned_centers"] == lo["assigned_centers"] and hi["assigned_db"] == lo["assigned_db"]:
        return False
    high = Chem.MolFromSmiles(hi["parent_smiles"])
    low = Chem.MolFromSmiles(lo["parent_smiles"])
    # Compare mapped atoms, not independent canonical ranks. Completing a
    # centre can reorder ranks, and IK14 alone also ignores isotope labels.
    if high is None or low is None or not high.HasSubstructMatch(low, useChirality=True):
        return False
    Chem.RemoveStereochemistry(high)
    Chem.RemoveStereochemistry(low)
    return Chem.MolToSmiles(high) == Chem.MolToSmiles(low)


def collapsed_isomers(rec: dict[str, Any], structure: dict[str, Any]) -> bool:
    """Detect loss of a distinct product pair in a saved reaction, independent of order."""
    products = (rec.get("isomer_split") or {}).get("products") or []
    if len(products) < 2:
        return False
    expected: dict[str, set[str]] = defaultdict(set)
    for p in products:
        info = analyze_smiles(p.get("smiles")) if isinstance(p, dict) else None
        if info and info["full_ik"]:
            expected[info["ik14"]].add(info["full_ik"])
    rxn = str(structure.get("reaction_smiles") or "")
    actual = rxn.split(">>", 1)[1].split(".") if ">>" in rxn else structure.get("products") or []
    observed: dict[str, set[str]] = defaultdict(set)
    for smi in actual:
        info = analyze_smiles(smi)
        if info:
            observed[info["ik14"]].add(info["full_ik"])
    return any(len(keys) > 1 and 0 < len(observed[ik]) < len(keys) for ik, keys in expected.items())


def fill_stereo(rxn: str, refs: list[dict[str, Any]], nodes: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Apply a registry plan to the exact fragments it was derived from."""
    if rxn.count(">>") != 1:
        return rxn, []
    sides = [side.split(".") for side in rxn.split(">>")]
    changes = []
    for ref in refs:
        side = sides[0 if ref["role"] == "reactant" else 1]
        pos = ref["component"]
        if not 0 <= pos < len(side):
            continue
        old = analyze_smiles(side[pos])
        cid = ref["canonical_cid"]
        new = nodes[cid]
        if not old or old["parent_smiles"] != ref["original_parent"]:
            continue
        if not _is_stereo_superset(new["canonical_smiles"], side[pos]):
            continue
        # A flat occurrence may be the other member of a product pair.
        if any(i != pos and (analyze_smiles(s) or {}).get("full_ik") == new["full_inchikey"]
               for i, s in enumerate(side)):
            continue
        side[pos] = new["canonical_smiles"]
        changes.append({"canonical_cid": cid, "role": ref["role"], "component": pos})
    return ">>".join(".".join(side) for side in sides), changes
