from __future__ import annotations
from typing import Any
from rdkit import Chem
from rdkit.Chem import Descriptors, rdCIPLabeler
from chemex.tools import hrms
from chemex.tools.abbreviations import (
    _atom_counts,
)
from chemex.tools.formula_delta import (
    _SENTINEL,
    _empty_side,
)


def _stereo_features(work: Chem.Mol) -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]], list[dict[str, Any]]]:
    """Collect tetrahedral CIP and double-bond E/Z features, including unspecified ones."""
    tetra: dict[int, dict[str, Any]] = {}
    double: dict[int, dict[str, Any]] = {}
    other: list[dict[str, Any]] = []
    for si in Chem.FindPotentialStereo(work):
        specified = bool(si.specified == Chem.StereoSpecified.Specified)
        desc = str(si.descriptor)
        centered = int(si.centeredOn)
        controlling = [int(x) for x in si.controllingAtoms if int(x) != _SENTINEL]
        if si.type == Chem.StereoType.Atom_Tetrahedral:
            atom = work.GetAtomWithIdx(centered)
            cip = atom.GetProp("_CIPCode") if atom.HasProp("_CIPCode") else None
            tetra[centered] = {
                "atom_index": centered,
                "cip": cip if specified else None,
                "specified": specified,
                "descriptor": desc,
                "controlling_atoms": controlling,
            }
        elif si.type == Chem.StereoType.Bond_Double:
            bond = work.GetBondWithIdx(centered)
            cip = bond.GetProp("_CIPCode") if bond.HasProp("_CIPCode") else None
            double[centered] = {
                "bond_index": centered,
                "atoms": [int(bond.GetBeginAtomIdx()), int(bond.GetEndAtomIdx())],
                "cip": cip if specified else None,
                "specified": specified,
                "descriptor": desc,
                "controlling_atoms": controlling,
            }
        else:
            other.append({
                "type": str(si.type),
                "centered_on": centered,
                "specified": specified,
                "descriptor": desc,
            })
    return tetra, double, other


def _analyze_bridge_side(smiles: Any) -> tuple[dict[str, Any], Chem.Mol | None]:
    if not isinstance(smiles, str) or not smiles.strip():
        return _empty_side(smiles, "SMILES must be a non-empty string"), None
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception as exc:
        return _empty_side(smiles, f"RDKit rejected SMILES: {type(exc).__name__}: {exc}"), None
    if mol is None:
        return _empty_side(smiles, f"RDKit rejected SMILES: {smiles!r}"), None
    if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        return _empty_side(smiles, "SMILES contains dummy atom(s) [*]; bridge-check requires concrete structures"), None
    try:
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
        connectivity = Chem.MolToSmiles(mol, isomericSmiles=False, canonical=True)
        counts = _atom_counts(mol)
        formula = hrms._hill_formula(counts)
        try:
            exact_mass = float(hrms._formula_mass(counts))
        except Exception:
            exact_mass = float(Descriptors.ExactMolWt(mol))
        formal_charge = int(Chem.GetFormalCharge(mol))
    except Exception as exc:
        return _empty_side(smiles, f"RDKit failed to canonicalise/formulate SMILES: {type(exc).__name__}: {exc}"), None

    work = Chem.Mol(mol)
    try:
        Chem.AssignStereochemistry(work, cleanIt=True, force=True)
        try:
            rdCIPLabeler.AssignCIPLabels(work)
        except Exception:
            pass
        tetra, double, other = _stereo_features(work)
    except Exception as exc:
        return _empty_side(smiles, f"RDKit stereochemistry perception failed: {type(exc).__name__}: {exc}"), None

    side = {
        "smiles": smiles,
        "valid": True,
        "canonical_smiles": canonical,
        "connectivity_smiles": connectivity,
        "formula": formula,
        "exact_mass": round(exact_mass, 6),
        "formal_charge": formal_charge,
        "tetrahedral_centers": [tetra[i] for i in sorted(tetra)],
        "double_bonds": [double[i] for i in sorted(double)],
        "unspecified_tetrahedral_centers": [i for i in sorted(tetra) if not tetra[i]["specified"]],
        "unspecified_double_bonds": [i for i in sorted(double) if not double[i]["specified"]],
        "other_stereo": other,
    }
    return side, mol


def _all_atom_mappings(cand_mol: Chem.Mol, tgt_mol: Chem.Mol) -> list[tuple[int, ...]]:
    """Candidate-index -> target-index graph isomorphisms (stereo ignored)."""
    if cand_mol.GetNumAtoms() != tgt_mol.GetNumAtoms():
        return []
    out: list[tuple[int, ...]] = []
    seen: set[tuple[int, ...]] = set()
    try:
        raw = tgt_mol.GetSubstructMatches(cand_mol, useChirality=False, uniquify=False, maxMatches=2048)
    except Exception:
        raw = ()
    for match in raw:
        mapping = tuple(int(x) for x in match)
        if len(mapping) != cand_mol.GetNumAtoms() or len(set(mapping)) != len(mapping):
            continue
        if mapping not in seen:
            seen.add(mapping)
            out.append(mapping)
    # Canonical-rank fallback: for isomorphic graphs RDKit canonical ranks
    # (breakTies=True, chirality excluded) label corresponding atoms equally.
    try:
        n = cand_mol.GetNumAtoms()
        c_ranks = list(Chem.CanonicalRankAtoms(Chem.Mol(cand_mol), breakTies=True, includeChirality=False))
        t_ranks = list(Chem.CanonicalRankAtoms(Chem.Mol(tgt_mol), breakTies=True, includeChirality=False))
        if len(c_ranks) == len(t_ranks) == n and len(set(c_ranks)) == n and len(set(t_ranks)) == n:
            t_by_rank = {int(rank): idx for idx, rank in enumerate(t_ranks)}
            if all(int(rank) in t_by_rank for rank in c_ranks):
                mapping = tuple(t_by_rank[int(rank)] for rank in c_ranks)
                if mapping not in seen:
                    seen.add(mapping)
                    out.append(mapping)
    except Exception:
        pass
    return out


def _effective_label(feature: dict[str, Any] | None) -> tuple[bool, str | None]:
    if feature is None:
        return False, None
    if not feature.get("specified"):
        return False, None
    return True, feature.get("cip") or feature.get("descriptor")


def _pair_diff(tetra: bool, cf: dict[str, Any] | None, tf: dict[str, Any] | None,
               c_ref: Any, t_ref: Any, c_atoms: list[int] | None = None,
               t_atoms: list[int] | None = None) -> dict[str, Any] | None:
    c_spec, c_label = _effective_label(cf)
    t_spec, t_label = _effective_label(tf)
    if not c_spec and not t_spec:
        return None
    if c_spec and t_spec and c_label == t_label:
        return None
    c_txt = str(c_label) if c_spec else "unspecified"
    t_txt = str(t_label) if t_spec else "unspecified"
    if c_spec and t_spec:
        status = "both_specified_different"
    elif c_spec:
        status = "candidate_specified_target_unspecified"
    else:
        status = "candidate_unspecified_target_specified"
    change = f"{c_txt} -> {t_txt}"
    if tetra:
        ci = int(c_ref)
        ti = int(t_ref)
        if c_spec and t_spec:
            description = f"四面体手性中心：候选原子 {ci}（{c_txt}）→ 目标原子 {ti}（{t_txt}），CIP 标签不同"
        elif c_spec:
            description = f"四面体手性中心：候选原子 {ci}（{c_txt}）→ 目标原子 {ti}（未指定手性）"
        else:
            description = f"四面体手性中心：候选原子 {ci}（未指定手性）→ 目标原子 {ti}（{t_txt}）"
        return {
            "type": "tetrahedral",
            "candidate_atom_index": ci,
            "target_atom_index": ti,
            "candidate_cip": cf.get("cip") if cf else None,
            "target_cip": tf.get("cip") if tf else None,
            "candidate_label": c_txt,
            "target_label": t_txt,
            "candidate_specified": c_spec,
            "target_specified": t_spec,
            "status": status,
            "change": change,
            "description": description,
        }
    ci_bond = int(c_ref)
    ti_bond = int(t_ref)
    ca = [int(x) for x in (c_atoms or [])]
    ta = [int(x) for x in (t_atoms or [])]
    ca_txt = f"{ca[0]}={ca[1]}" if len(ca) > 1 else "?"
    ta_txt = f"{ta[0]}={ta[1]}" if len(ta) > 1 else "?"
    if c_spec and t_spec:
        description = (
            f"双键 E/Z：候选键 {ci_bond}（原子 {ca_txt}，{c_txt}）"
            f"→ 目标键 {ti_bond}（原子 {ta_txt}，{t_txt}），E/Z 不同"
        )
    elif c_spec:
        description = (
            f"双键 E/Z：候选键 {ci_bond}（原子 {ca_txt}，{c_txt}）"
            f"→ 目标键 {ti_bond}（未指定 E/Z）"
        )
    else:
        description = (
            f"双键 E/Z：候选键 {ci_bond}（未指定 E/Z）"
            f"→ 目标键 {ti_bond}（原子 {ta_txt}，{t_txt}）"
        )
    return {
        "type": "double_bond",
        "candidate_bond_index": ci_bond,
        "target_bond_index": ti_bond,
        "candidate_atoms": ca,
        "target_atoms": ta,
        "candidate_cip": cf.get("cip") if cf else None,
        "target_cip": tf.get("cip") if tf else None,
        "candidate_label": c_txt,
        "target_label": t_txt,
        "candidate_specified": c_spec,
        "target_specified": t_spec,
        "status": status,
        "change": change,
        "description": description,
    }


def _diff_for_mapping(cand_side: dict[str, Any], tgt_side: dict[str, Any],
                      mapping: tuple[int, ...], cand_mol: Chem.Mol,
                      tgt_mol: Chem.Mol) -> list[dict[str, Any]]:
    cand_tet = {f["atom_index"]: f for f in cand_side["tetrahedral_centers"]}
    tgt_tet = {f["atom_index"]: f for f in tgt_side["tetrahedral_centers"]}
    cand_dbl = {f["bond_index"]: f for f in cand_side["double_bonds"]}
    tgt_dbl = {f["bond_index"]: f for f in tgt_side["double_bonds"]}
    diffs: list[dict[str, Any]] = []
    n = len(mapping)
    for i in range(n):
        j = int(mapping[i])
        cf = cand_tet.get(i)
        tf = tgt_tet.get(j)
        if cf is None and tf is None:
            continue
        item = _pair_diff(True, cf, tf, i, j)
        if item is not None:
            diffs.append(item)
    # Pair double bonds through the atom mapping.  Iterating all candidate
    # bonds also captures a target-only potential stereo bond.
    for bond in cand_mol.GetBonds():
        bi = int(bond.GetIdx())
        a = int(bond.GetBeginAtomIdx())
        b = int(bond.GetEndAtomIdx())
        j = int(mapping[a])
        k = int(mapping[b])
        tb = tgt_mol.GetBondBetweenAtoms(j, k)
        if tb is None:
            continue
        ti = int(tb.GetIdx())
        cf = cand_dbl.get(bi)
        tf = tgt_dbl.get(ti)
        if cf is None and tf is None:
            continue
        item = _pair_diff(False, cf, tf, bi, ti, [a, b], [j, k])
        if item is not None:
            diffs.append(item)
    diffs.sort(key=lambda d: (0 if d["type"] == "tetrahedral" else 1,
                              d.get("candidate_atom_index", d.get("candidate_bond_index", 0))))
    return diffs


def bridge_check(candidate: Any, target: Any) -> dict[str, Any]:
    """Check whether candidate and target are the same closed structure.

    Returns a JSON-serialisable dict with verdict in
    CLOSED / STEREO_MISMATCH / CONSTITUTION_MISMATCH / INVALID.  Full closure
    uses canonical isomeric SMILES; connectivity uses canonical SMILES with
    stereochemistry removed.  Invalid SMILES is a normal result (verdict
    INVALID), not an exception.  Inputs are never modified; analysis runs on
    fresh RDKit molecule copies.
    """
    cand_side, cand_mol = _analyze_bridge_side(candidate)
    tgt_side, tgt_mol = _analyze_bridge_side(target)
    errors: list[str] = []
    warnings: list[str] = []
    if not cand_side.get("valid"):
        errors.append(f"candidate: {cand_side.get('error')}")
    if not tgt_side.get("valid"):
        errors.append(f"target: {tgt_side.get('error')}")

    stereo_differences: list[dict[str, Any]] = []
    unspecified_stereo = {
        "candidate_tetrahedral_centers": list(cand_side.get("unspecified_tetrahedral_centers") or []),
        "candidate_double_bonds": list(cand_side.get("unspecified_double_bonds") or []),
        "target_tetrahedral_centers": list(tgt_side.get("unspecified_tetrahedral_centers") or []),
        "target_double_bonds": list(tgt_side.get("unspecified_double_bonds") or []),
    }
    if errors:
        verdict = "INVALID"
        canonical_match = False
        connectivity_match = False
        stereo_match = False
    else:
        assert cand_mol is not None and tgt_mol is not None
        canonical_match = bool(cand_side["canonical_smiles"] == tgt_side["canonical_smiles"])
        connectivity_match = bool(cand_side["connectivity_smiles"] == tgt_side["connectivity_smiles"])
        if canonical_match and not connectivity_match:
            connectivity_match = True
        if canonical_match:
            verdict = "CLOSED"
            stereo_match = True
        elif connectivity_match:
            verdict = "STEREO_MISMATCH"
            stereo_match = False
            mappings = _all_atom_mappings(cand_mol, tgt_mol)
            best_diffs: list[dict[str, Any]] | None = None
            best_key: tuple[Any, ...] | None = None
            for mapping in mappings:
                diffs = _diff_for_mapping(cand_side, tgt_side, mapping, cand_mol, tgt_mol)
                key = (len(diffs), mapping)
                if best_key is None or key < best_key:
                    best_key = key
                    best_diffs = diffs
                if not diffs:
                    break
            stereo_differences = best_diffs or []
            if not stereo_differences:
                warnings.append(
                    "isomeric canonical SMILES differ but no paired tetrahedral CIP / double-bond E/Z "
                    "difference was found; check other stereochemistry (atropisomer/enhanced stereo/isotopes) "
                    "or graph-symmetry ambiguity."
                )
        else:
            verdict = "CONSTITUTION_MISMATCH"
            stereo_match = False
            warnings.append("connectivity differs; tetrahedral CIP / double-bond E/Z pairing was skipped.")

    if not errors and verdict != "CONSTITUTION_MISMATCH":
        cu_t = unspecified_stereo["candidate_tetrahedral_centers"]
        tu_t = unspecified_stereo["target_tetrahedral_centers"]
        cu_b = unspecified_stereo["candidate_double_bonds"]
        tu_b = unspecified_stereo["target_double_bonds"]
        if cu_t or tu_t or cu_b or tu_b:
            warnings.append(
                "未指定手性：候选未指定四面体中心=" + str(cu_t) + "，目标未指定四面体中心=" + str(tu_t)
                + "；候选未指定双键=" + str(cu_b) + "，目标未指定双键=" + str(tu_b)
                + "。CLOSED/STEREO_MISMATCH 仅按给定 isomeric SMILES 判断，未指定中心不代表绝对构型已确认。"
            )
        if cand_side.get("other_stereo") or tgt_side.get("other_stereo"):
            warnings.append(
                "检测到非四面体/非双键 E/Z 的立体信息（见 other_stereo）；这些类型未纳入 paired stereo_differences，"
                "请结合 canonical isomeric SMILES 判断。"
            )

    out = {
        "verdict": verdict,
        "closed": verdict == "CLOSED",
        "canonical_match": canonical_match,
        "connectivity_match": connectivity_match,
        "stereo_match": stereo_match,
        "candidate": cand_side,
        "target": tgt_side,
        "stereo_differences": stereo_differences,
        "unspecified_stereo": unspecified_stereo,
        "stereo_summary": {
            "candidate_tetrahedral_centers": len(cand_side.get("tetrahedral_centers") or []),
            "target_tetrahedral_centers": len(tgt_side.get("tetrahedral_centers") or []),
            "candidate_double_bonds": len(cand_side.get("double_bonds") or []),
            "target_double_bonds": len(tgt_side.get("double_bonds") or []),
            "tetrahedral_difference_count": sum(1 for d in stereo_differences if d["type"] == "tetrahedral"),
            "double_bond_difference_count": sum(1 for d in stereo_differences if d["type"] == "double_bond"),
            "difference_count": len(stereo_differences),
        },
        "errors": errors,
        "warnings": warnings,
    }
    return out
