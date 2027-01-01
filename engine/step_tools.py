"""P6-C RDKit endpoint diff, stereo audit and step-wise reaction verification.

Local, deterministic, no network, no file writes.  Public functions are
re-exported through chemex.tool_cli commands diff-endpoints, stereo-audit and
step-verify --batch.
"""
from __future__ import annotations

import re
from collections import Counter
from functools import lru_cache
from typing import Any, Mapping, Sequence

from rdkit import Chem
from rdkit.Chem import rdMolDescriptors

from chemex.engine import stereo_mapping, reaction_center
from chemex.tools import mcs_solver

from chemex.tools import formula as p6_tools
from chemex.tools.validate import structure_sanity_flags

FORMULA_DELTA_VERSION = "p6c-formula-delta-v2"

_SMARTS = {
    "hydroxyl": "[OX2H]",
    "carbonyl": "[CX3]=[OX1]",
    "carboxylic_acid": "C(=O)[OX2H1]",
    "ester": "C(=O)[OX2][#6]",
    "amide": "C(=O)[NX3]",
    "amine": "[NX3;H2,H1,H0;!$(NC=O)]",
    "halide": "[F,Cl,Br,I]",
    "silyl_ether": "[Si]-[O]",
    "nitro": "[N+](=O)[O-]",
    "nitrile": "C#N",
    "azide": "N=[N+]=[N-]",
    "alkene": "C=C",
    "alkyne": "C#C",
    "aromatic": "a",
    "ether": "[OD2]([#6])[#6]",
    "acetal": "[CX4]([OX2])[OX2]",
    "sulfonamide": "S(=O)(=O)[NX3]",
}
_COMPILED = {k: Chem.MolFromSmarts(v) for k, v in _SMARTS.items()}

# Reaction-type formula-delta rules.  Each rule is an exact element-delta map
# (prev -> next).  Rules are deliberately explicit and conservative; an unknown
# reaction type is reported as allowed_unchecked rather than silently passed as
# "verified".
_TRANSFORM_RULES: dict[str, list[dict[str, Any]]] = {
    "oxidation": [
        {"delta": {"H": -2}, "hint": "醇氧化为羰基/脱氢 (−H2)"},
        {"delta": {"H": -2, "O": 1}, "hint": "醛氧化为羧酸 (+O −H2)"},
        {"delta": {"H": -4}, "hint": "脱氢氧化 (−H4)"},
    ],
    "reduction": [
        {"delta": {"H": 2}, "hint": "羰基/烯烃还原 (+H2)"},
        {"delta": {"H": 4}, "hint": "完全还原 (+H4)"},
        {"delta": {"H": 2, "O": -1}, "hint": "还原脱氧/脱羰类 (+H2 −O)"},
    ],
    "deprotection_tbs": [
        {"delta": {"C": -6, "H": -14, "Si": -1}, "hint": "TBS 脱保护（净 −C6H14Si）"},
        {"delta": {"C": -6, "H": -14, "O": 1, "Si": -1}, "hint": "TBS 醚脱保护（净 −C6H14Si，O 回归）"},
    ],
    "protection_tbs": [
        {"delta": {"C": 6, "H": 14, "Si": 1}, "hint": "TBS 保护（净 +C6H14Si）"},
        {"delta": {"C": 6, "H": 14, "O": -1, "Si": 1}, "hint": "TBS 醚化（净 +C6H14Si）"},
    ],
    "deprotection_boc": [
        {"delta": {"C": -5, "H": -8, "O": -2}, "hint": "Boc 脱保护（−C5H8O2）"},
    ],
    "protection_boc": [
        {"delta": {"C": 5, "H": 8, "O": 2}, "hint": "Boc 保护（+C5H8O2）"},
    ],
    "halogenation": [
        {"delta": {"Cl": 1, "H": -1}, "hint": "氯代（+Cl −H）"},
        {"delta": {"Br": 1, "H": -1}, "hint": "溴代（+Br −H）"},
        {"delta": {"I": 1, "H": -1}, "hint": "碘代（+I −H）"},
    ],
    "deprotection": [
        {"delta": {"C": -6, "H": -14, "Si": -1}, "hint": "TBS 脱保护"},
        {"delta": {"C": -5, "H": -8, "O": -2}, "hint": "Boc 脱保护（−C5H8O2）"},
        {"delta": {"C": -2, "H": -4, "O": -1}, "subtag": "-C2H4O", "hint": "乙二醇缩酮/缩醛脱保护（−C2H4O）"},
    ],
    "saponification": [
        {"delta": {"C": -2, "H": -2, "O": -1}, "subtag": "-C2H2O", "hint": "乙酸酯皂化水解（−C2H2O）"},
    ],
    "acetylation": [
        {"delta": {"C": 2, "H": 2, "O": 1}, "subtag": "+C2H2O", "hint": "乙酰化（+C2H2O）"},
    ],
    "acetalization": [
        {"delta": {"C": 2, "H": 4, "O": 1}, "subtag": "+C2H4O", "hint": "乙二醇缩酮化（+C2H4O）"},
    ],
    "reductive_cleavage": [
        {"delta": {"N": -1, "O": 1, "H": 1}, "hint": "N–O 还原断裂（N 离去、O/H 来自水/硼烷）"},
        {"delta": {"H": 2}, "hint": "还原断裂 (+H2)"},
    ],
    "dehydration": [
        {"delta": {"H": -2, "O": -1}, "hint": "脱水 (−H2O)"},
    ],
    "elimination": [
        {"delta": {"C": -6, "H": -6, "O": -2, "S": -1}, "subtag": "-PhSO2H", "hint": "苯亚磺酸消除（−PhSO2H）"},
        {"delta": {"H": -1, "Br": -1}, "subtag": "-HBr", "hint": "溴化氢消除（−HBr）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "氯化氢消除（−HCl）"},
        {"delta": {"H": -1, "I": -1}, "subtag": "-HI", "hint": "碘化氢消除（−HI）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "脱水消除（−H2O）"},
        {"delta": {"C": -1, "H": -1, "F": -3, "O": -3, "S": -1}, "subtag": "-HOTf", "hint": "三氟甲磺酸消除（−HOTf）"},
        {"delta": {"C": -2, "H": -4, "O": -2}, "subtag": "-AcOH", "hint": "乙酸消除（−AcOH）"},
        {"delta": {"C": -7, "H": -8, "O": -3, "S": -1}, "subtag": "-TsOH", "hint": "对甲苯磺酸消除（−TsOH）"},
        {"delta": {"C": -1, "H": -4, "O": -3, "S": -1}, "subtag": "-MsOH", "hint": "甲磺酸消除（−MsOH）"},
        {"delta": {"C": -6, "H": -6, "O": -1, "S": -1}, "subtag": "-PhSOH", "hint": "苯次磺酸消除（−PhSOH）"},
    ],
    "oxime_formation": [
        {"delta": {"N": 1, "H": 1}, "hint": "肟形成（+NH2OH −H2O = +N +H）"},
    ],
    "cycloaddition": [
        {"delta": {}, "subtag": "addition", "hint": "环加成（主规则 Δ=0）"},
        {"delta": {"N": -2}, "subtag": "-N2", "hint": "环加成脱氮（−N2）"},
        {"delta": {"C": -1, "O": -2}, "subtag": "-CO2", "hint": "环加成脱羧（−CO2）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "环加成脱水（−H2O）"},
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "氧化环加成/脱氢（−H2）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "氯肟原位腈氧化物环加成（−HCl）"},
        {"delta": {"H": -3, "Cl": -1, "O": -1}, "subtag": "-HCl-H2O", "hint": "羟胺盐酸盐原位硝酮环加成（−HCl −H2O）"},
    ],
    "[3+2]": [
        {"delta": {}, "subtag": "addition", "hint": "[3+2] 环加成（主规则 Δ=0）"},
        {"delta": {"N": -2}, "subtag": "-N2", "hint": "[3+2] 环加成脱氮（−N2）"},
        {"delta": {"C": -1, "O": -2}, "subtag": "-CO2", "hint": "[3+2] 环加成脱羧（−CO2）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "[3+2] 环加成脱水（−H2O）"},
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "氧化 [3+2] 环加成（−H2）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "氯肟原位腈氧化物 [3+2] 环加成（−HCl）"},
        {"delta": {"H": -3, "Cl": -1, "O": -1}, "subtag": "-HCl-H2O", "hint": "羟胺盐酸盐原位硝酮 [3+2] 环加成（−HCl −H2O）"},
    ],
    "intramolecular_cycloaddition": [
        {"delta": {}, "subtag": "addition", "hint": "分子内环加成（Δ=0）"},
        {"delta": {"N": -2}, "subtag": "-N2", "hint": "分子内环加成脱氮（−N2）"},
        {"delta": {"C": -1, "O": -2}, "subtag": "-CO2", "hint": "分子内环加成脱羧（−CO2）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "分子内环加成脱水（−H2O）"},
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "分子内氧化环加成（−H2）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "分子内氯肟原位腈氧化物环加成（−HCl）"},
        {"delta": {"H": -3, "Cl": -1, "O": -1}, "subtag": "-HCl-H2O", "hint": "分子内羟胺盐酸盐原位硝酮环加成（−HCl −H2O）"},
    ],
    "inoc": [
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "分子内腈氧化物环加成（肟原位氧化 −H2）"},
        {"delta": {}, "subtag": "addition", "hint": "腈氧化物直接环加成（Δ=0）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "脱水型 INOC（−H2O）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "氯肟原位 INOC（−HCl）"},
    ],
    "intramolecular_nitrile_oxide_cycloaddition": [
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "分子内腈氧化物环加成（肟原位氧化 −H2）"},
        {"delta": {}, "subtag": "addition", "hint": "腈氧化物直接环加成（Δ=0）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "脱水型 INOC（−H2O）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "氯肟原位 INOC（−HCl）"},
    ],
    "n_o_reduction": [
        {"delta": {"H": 2}, "subtag": "+H2", "hint": "N–O 键还原开环（+H2）"},
        {"delta": {"N": -1, "O": 1, "H": 1}, "subtag": "cleavage", "hint": "N–O 还原断裂水解"},
    ],
    "sonogashira": [
        {"delta": {"H": -1, "I": -1}, "subtag": "-HI", "hint": "Sonogashira 偶联（芳碘 −HI）"},
        {"delta": {"H": -1, "Br": -1}, "subtag": "-HBr", "hint": "Sonogashira 偶联（芳溴 −HBr）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "Sonogashira 偶联（芳氯 −HCl）"},
        {"delta": {"C": -1, "H": -1, "F": -3, "O": -3, "S": -1}, "subtag": "-HOTf", "hint": "Sonogashira 偶联（−HOTf）"},
    ],
    "sonogashira_coupling": [
        {"delta": {"H": -1, "I": -1}, "subtag": "-HI", "hint": "Sonogashira 偶联（芳碘 −HI）"},
        {"delta": {"H": -1, "Br": -1}, "subtag": "-HBr", "hint": "Sonogashira 偶联（芳溴 −HBr）"},
        {"delta": {"H": -1, "Cl": -1}, "subtag": "-HCl", "hint": "Sonogashira 偶联（芳氯 −HCl）"},
        {"delta": {"C": -1, "H": -1, "F": -3, "O": -3, "S": -1}, "subtag": "-HOTf", "hint": "Sonogashira 偶联（−HOTf）"},
    ],
    "composite_step": [],
    "coupling": [],
    "rearrangement": [],
    "unknown": [],
}
_REAGENT_HINTS = [
    ("DMP", "氧化", "DMP/PCC/Swern 类氧化通常 −H2"),
    ("PCC", "氧化", "DMP/PCC/Swern 类氧化通常 −H2"),
    ("Swern", "氧化", "DMP/PCC/Swern 类氧化通常 −H2"),
    ("NaBH4", "还原", "NaBH4 还原通常 +H2"),
    ("DIBAL", "还原", "DIBAL-H 还原"),
    ("Pd/C", "还原/氢解", "Pd/C + H2 还原/氢解"),
    ("TBSCl", "保护_tbs", "TBSCl 保护 +C6H14Si"),
    ("TBAF", "脱保护_tbs", "TBAF 脱 TBS −C6H14Si"),
    ("HCl", "脱保护", "酸脱保护/成盐"),
    ("NBS", "卤化", "NBS 溴代/溴化"),
    ("mCPBA", "氧化", "mCPBA 氧化/环氧化"),
    ("H2", "还原", "氢化还原"),
]


def _err(code: str, message: str, extra: dict[str, Any] | None = None):
    raise p6_tools.P6ToolError(code, message, extra or {})


def _mol(smiles: Any, field: str):
    if not isinstance(smiles, str) or not smiles.strip():
        _err("BAD_SMILES", f"{field} must be a non-empty SMILES", {"field": field})
    try:
        return mcs_solver.molecule(smiles)
    except (ValueError, RuntimeError) as exc:
        _err("INVALID_SMILES", f"RDKit rejected {field}: {exc}", {"field": field, "smiles": smiles})


def _formula(m: Chem.Mol) -> str:
    return rdMolDescriptors.CalcMolFormula(m)


def _functional_groups(m: Chem.Mol) -> dict[str, int]:
    out: dict[str, int] = {}
    for name, patt in _COMPILED.items():
        if patt is not None:
            n = len(m.GetSubstructMatches(patt))
            if n:
                out[name] = n
    return out


def _timeout(value):
    try:
        seconds = int(value)
    except (TypeError, ValueError, OverflowError):
        return 20
    return seconds if 0 < seconds <= 2**32-1 else 20


def _endpoints(item):
    return (item.get("prev_smiles") or item.get("prev") or item.get("start_smiles"),
            item.get("next_smiles") or item.get("next") or item.get("end_smiles"))


def step_request(item):
    if not isinstance(item, Mapping):
        return None
    left, right = _endpoints(item)
    if not all(isinstance(x, str) and x.strip() for x in (left, right)):
        return None
    try:
        if not any(s.specified for s in stereo_mapping.sites(left)):
            return None
        if not item.get("multi_product") and reaction_center.identify(left,right).status=="exact":
            return None
        mcs_solver.molecule(right)
    except (ValueError, RuntimeError):
        return None  # valence layer reports invalid input
    boundaries = ()
    parts = item.get("_participant_smiles")
    if isinstance(parts, tuple) and len(parts)==2:
        boundaries = tuple(tuple(map(len, side)) for side in parts)
    return mcs_solver.Request(left, right, _timeout(item.get("mcs_timeout")), boundaries=boundaries)


def diff_request(left, right, timeout=20):
    if all(isinstance(x, str) and x.strip() for x in (left, right)):
        return mcs_solver.Request(left, right, _timeout(timeout), "diff_endpoints")
    return None


def _mapping(request, m1, m2, patterns):
    if request is None:
        result = mcs_solver.Result("not_requested")
    elif patterns is None:
        result = mcs_solver.solve(request)
    else:
        result = patterns.get(request, mcs_solver.Result("missing_result"))
    q, a, b = mcs_solver.matches(result, m1, m2)
    if not q and result.status == "completed":
        result = mcs_solver.Result("invalid")
    return result, q, a, b


@lru_cache(maxsize=2048)
def _centers(smiles):
    return tuple(Chem.FindMolChiralCenters(mcs_solver.molecule(smiles), includeUnassigned=True,
                                           useLegacyImplementation=False))


def _features(smiles):
    # Return fresh containers for every audit, never a reference to shared mutable state.
    return [{"type": "Atom_Tetrahedral", "centeredOn": int(i),
             "specified": "Specified" if c in ("R", "S") else "Unspecified",
             "descriptor": f"CIP:{c}"} for i, c in _centers(smiles)] + [
        {"type": f.kind, "centeredOn": f.index, "specified": "Specified" if f.specified else "Unspecified",
         "descriptor": f.descriptor} for f in stereo_mapping.sites(smiles) if f.kind != stereo_mapping.TETRA
    ]


def diff_endpoints(start_smiles: str, end_smiles: str, *, timeout: int = 20, patterns=None) -> dict[str, Any]:
    """RDKit MCS endpoint differ: locked core + net change + stereo flips."""
    m1 = _mol(start_smiles, "start_smiles")
    m2 = _mol(end_smiles, "end_smiles")
    result, q, p1, p2 = _mapping(diff_request(start_smiles, end_smiles, timeout), m1, m2, patterns)
    lock = stereo_mapping.evaluate(m1, m2, stereo_mapping.sites(start_smiles),
                                   stereo_mapping.sites(end_smiles), result, q)
    warnings = list(lock["reason_codes"])
    if q is None:
        warnings.append("NO_MCS_FOUND" if result.status == "no_match" else "MCS_" + result.status.upper())
    elif any(len(m.GetSubstructMatches(q, uniquify=False, maxMatches=2)) > 1 for m in (m1, m2)):
        warnings.append("MCS_MULTIPLE_EMBEDDINGS")
    certain = q is not None and not warnings
    delta = p6_tools.formula_delta(observed_formula=_formula(m2), candidate_formula=_formula(m1))
    fg1, fg2 = _functional_groups(m1), _functional_groups(m2)
    fg_added = sorted(k for k in fg2 if fg2[k] > fg1.get(k, 0))
    fg_removed = sorted(k for k in fg1 if fg1[k] > fg2.get(k, 0))
    pair_map = dict(zip(p1, p2)) if q is not None else {}
    sf1, sf2 = _features(start_smiles), _features(end_smiles)
    sf2_by_atom = {f["centeredOn"]: f for f in sf2 if f["type"] == "Atom_Tetrahedral"}
    sf1_by_atom = {f["centeredOn"]: f for f in sf1 if f["type"] == "Atom_Tetrahedral"}
    flips = lock["non_reaction_stereo_changed"]
    mcs_smiles = Chem.MolToSmiles(q) if q is not None else None
    return {
        "ok": True, "schema": "chemex.p6c.diff-endpoints.v1",
        "start_smiles": Chem.MolToSmiles(m1), "end_smiles": Chem.MolToSmiles(m2),
        "formula_start": _formula(m1), "formula_end": _formula(m2),
        "mcs_smarts": Chem.MolToSmarts(q) if q is not None else None,
        "mcs_smiles": mcs_smiles, "mcs_num_atoms": len(p1),
        "start_locked_atoms": sorted(p1) if certain else [], "end_locked_atoms": sorted(p2) if certain else [], "mcs_atom_map": [{"start": a, "end": b} for a, b in zip(p1, p2)],
        "mcs_status": result.status, "mcs_canceled": result.status == "canceled",
        "stereo_lock": lock,
        "locked_core_note": "Candidate core from original input indices. Check stereo changes separately." if certain else None,
        "locked_chiral_centers": [{"start_atom": a, "end_atom": pair_map[a], "descriptor": sf1_by_atom[a]["descriptor"]}
                                  for a in pair_map if certain and a in sf1_by_atom and pair_map[a] in sf2_by_atom
                                  and sf1_by_atom[a]["specified"] == "Specified"
                                  and not any(f.get("start_atom") == a for f in flips)],
        "formula_delta": delta.get("delta"), "delta_formula": delta.get("delta_formula"),
        "formula_delta_full": delta,
        "functional_groups_start": fg1, "functional_groups_end": fg2,
        "functional_groups_added": fg_added, "functional_groups_removed": fg_removed,
        "stereo_flips": flips,
        "stereo_centers_unchanged": lock["locked_tetrahedral_centers"],
        "stereo_unspecified_start": [f for f in sf1 if f["specified"] != "Specified"],
        "stereo_unspecified_end": [f for f in sf2 if f["specified"] != "Specified"],
        "warnings": sorted(set(warnings)),
    }


def stereo_audit(smiles: str, text: str | None = None) -> dict[str, Any]:
    m = _mol(smiles, "smiles")
    feats = _features(smiles)
    center_objs = [{"atom_index": f["centeredOn"], "cip": f["descriptor"].removeprefix("CIP:"),
                    "specified": f["specified"] == "Specified"} for f in feats if f["type"] == "Atom_Tetrahedral"]
    unspec_c = [x for x in center_objs if not x["specified"]]
    unspec_b = [f for f in feats if f["type"] == "Bond_Double" and f["specified"] != "Specified"]
    unspec_other = [f for f in feats if f["type"] not in ("Atom_Tetrahedral", "Bond_Double") and f["specified"] != "Specified"]
    text_l = str(text or "").casefold()
    stereo_words = [w for w in ("ee", "dr", "er ", "noesy", "wedge", "dash", "racemic", "enantiomer", "diastereomer", "cis", "trans") if w in text_l]
    hint = bool(stereo_words) and bool(unspec_c or unspec_b or unspec_other)
    stereo_flag = bool(unspec_c or unspec_b or unspec_other)
    risks = []
    if unspec_c: risks.append({"code": "UNASSIGNED_TETRAHEDRAL", "atoms": [x["atom_index"] for x in unspec_c]})
    if unspec_b: risks.append({"code": "UNASSIGNED_DOUBLE_BOND", "bonds": [f["centeredOn"] for f in unspec_b]})
    if hint: risks.append({"code": "TEXT_STEREO_HINT_WITH_UNSPECIFIED", "keywords": stereo_words})
    return {"ok": True, "schema": "chemex.p6c.stereo-audit.v1", "smiles": Chem.MolToSmiles(m),
            "formula": _formula(m), "chiral_centers": center_objs,
            "unspecified_centers": [x["atom_index"] for x in unspec_c],
            "unspecified_double_bonds": [f["centeredOn"] for f in unspec_b],
            "potential_stereo": feats, "stereo_flag": stereo_flag,
            "text_stereo_hint": hint, "text_stereo_keywords": stereo_words,
            "risk_hints": risks, "warnings": []}


_REACTION_TYPE_ALIASES: dict[str, str] = {
    "nitrone_[3+2]_cycloaddition": "[3+2]",
    "nitrile_oxide_[3+2]_cycloaddition": "[3+2]",
    "nitrone_cycloaddition": "[3+2]",
    "intramolecular_nitrone_cycloaddition": "[3+2]",
    "intramolecular_nitrone_[3+2]_cycloaddition": "[3+2]",
    "intramolecular_nitrone_alkene_[3+2]_cycloaddition": "[3+2]",
    "nitrone_1,3_dipolar_cycloaddition": "[3+2]",
    "strain_promoted_alkyne_nitrone_[3+2]_cycloaddition": "[3+2]",
    "transannular_nitrone_[3+2]_cycloaddition": "[3+2]",
    "nitrile_oxide_cycloaddition": "inoc",
    "intramolecular_nitrile_oxide_alkene_cycloaddition_(inoac)": "inoc",
    "hydroxyl_directed_nitrile_oxide_cycloaddition": "inoc",
    "swern_oxidation": "oxidation",
    "allylic_alcohol_oxidation": "oxidation",
    "reductive_n_o_cleavage": "n_o_reduction",
}


def _normalize_reaction_type(reaction_type: str | None) -> str:
    s = str(reaction_type or "").strip().casefold()
    for dash in ("\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212", "-"):
        s = s.replace(dash, "_")
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return _REACTION_TYPE_ALIASES.get(s, s)


_SEVERE_SANITY_FLAGS = frozenset({
    "DUPLICATE_PRODUCT_ISOMERS",
    "REACTANT_AROMATIC_MISMATCH",
})
_MACROCYCLE_CONTEXT_RE = re.compile(
    r"macrolact|macrocycl|transannular|intramolecular.*cycloadd|\bino(?:ac|c)\b|ring_closing_metathesis|\brcm\b|cycliz",
    re.I,
)
_AROMATIC_LOSS_CONTEXT_RE = re.compile(
    r"wittig|\bhwe\b|horner|dearomat|debenzyl|hydrogenolysis|debenzotriazol|detosyl|fmoc|trityl|desilyl|tbdps|reductive_cleavage|reductive_lactam|reductive_amination",
    re.I,
)
_OXAZINE_CONTEXT_RE = re.compile(r"reverse[_ ]cope|oxazin(?:e|ane)", re.I)
_LEAVING_AROM_SMARTS = (
    # (SMARTS, aromatic rings per match)
    (Chem.MolFromSmarts("[Si](c1ccccc1)(c2ccccc2)"), 2),
    (Chem.MolFromSmarts("C(c1ccccc1)(c2ccccc2)c3ccccc3"), 3),
    (Chem.MolFromSmarts("C(=O)OCC1c2ccccc2-c3ccccc31"), 2),
    (Chem.MolFromSmarts("n1nnc2ccccc21"), 2),
    (Chem.MolFromSmarts("S(=O)(=O)c1ccccc1"), 1),
    (Chem.MolFromSmarts("[#7,#8]Cc1ccccc1"), 1),
    (Chem.MolFromSmarts("c1ccccc1"), 1),
)


def _has_conjugated_macro_polyene(mol: Chem.Mol) -> bool:
    """Return True if any non-aromatic ring (size >= 7) contains conjugated C=C-C=C."""
    for ring in mol.GetRingInfo().AtomRings():
        if len(ring) < 7:
            continue
        rset = set(ring)
        if all(mol.GetAtomWithIdx(a).GetIsAromatic() for a in rset):
            continue
        cc_doubles = [
            b for b in mol.GetBonds()
            if b.GetBeginAtomIdx() in rset and b.GetEndAtomIdx() in rset
            and b.GetBondType() == Chem.BondType.DOUBLE
            and b.GetBeginAtom().GetSymbol() == "C" and b.GetEndAtom().GetSymbol() == "C"
        ]
        if len(cc_doubles) < 2:
            continue
        db_atoms = {b.GetBeginAtomIdx() for b in cc_doubles} | {b.GetEndAtomIdx() for b in cc_doubles}
        for b in mol.GetBonds():
            if b.GetBondType() != Chem.BondType.SINGLE:
                continue
            u, v = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
            if u in rset and v in rset and u in db_atoms and v in db_atoms:
                return True
    return False


def _is_fullerene_substrate(mol: Chem.Mol) -> bool:
    for frag in Chem.GetMolFrags(mol, asMols=True):
        if frag.GetNumAtoms() >= 60 and sum(a.GetIsAromatic() for a in frag.GetAtoms()) >= 50:
            return True
    return False


def _aromatic_loss_explained(reaction_type: str | None, m1: Chem.Mol, m2: Chem.Mol) -> bool:
    rt_norm = str(reaction_type or "").strip().casefold()
    if _AROMATIC_LOSS_CONTEXT_RE.search(rt_norm):
        return True
    if any(a.GetAtomicNum() == 15 for a in m1.GetAtoms()) and not any(a.GetAtomicNum() == 15 for a in m2.GetAtoms()):
        return True
    if _is_fullerene_substrate(m1):
        return True
    # Multi-isomer reactant list or feed mixture in oxidative cleavage: compare max aromatic rings per fragment.
    r_frags = Chem.GetMolFrags(m1, asMols=True)
    p_frags = Chem.GetMolFrags(m2, asMols=True)
    if len(r_frags) >= 2:
        r_max = max(rdMolDescriptors.CalcNumAromaticRings(f) for f in r_frags)
        p_max = max((rdMolDescriptors.CalcNumAromaticRings(f) for f in p_frags), default=0)
        r_formulas = [rdMolDescriptors.CalcMolFormula(f) for f in r_frags]
        if len(set(r_formulas)) < len(r_formulas) and r_max - p_max < 2:
            return True
        if re.search(r"oxidative[_ ]cleavage", rt_norm) and p_max >= r_max:
            return True
    # Leaving protecting groups / aryl reagents (TBDPS, Tr, Fmoc, Ts, Bn/Ph) account for ring drop.
    r_arom = rdMolDescriptors.CalcNumAromaticRings(m1)
    p_arom = rdMolDescriptors.CalcNumAromaticRings(m2)
    drop = r_arom - p_arom
    for patt, n_rings in _LEAVING_AROM_SMARTS[:-1]:
        if patt is not None:
            lost = max(0, len(m1.GetSubstructMatches(patt)) - len(m2.GetSubstructMatches(patt)))
            if lost * n_rings >= drop:
                return True
    return False


def _contextual_sanity_split(
    flags: Sequence[str],
    reaction_type: str | None,
    m1: Chem.Mol,
    m2: Chem.Mol,
) -> tuple[list[str], list[str]]:
    """Separate hard-failing sanity flags from contextually expected warnings.

    Never drops a flag: expected macrocycle, isolated macrolactone polyenes,
    aromatic-leaving-group losses, fullerene cages, and multi-isomer reactant
    lists remain recorded as warnings for human review instead of falsely
    failing the step. Conjugated broken-aryl polyenes (e.g. W2622800981:S4-2)
    stay hard failures.
    """
    if not flags:
        return [], []
    if _SEVERE_SANITY_FLAGS.intersection(flags):
        return list(flags), []
    has_conjugated_polyene = "NONAROM_POLYENE_RING" in flags and (
        _has_conjugated_macro_polyene(m1) or _has_conjugated_macro_polyene(m2)
    )
    if has_conjugated_polyene:
        return list(flags), []
    rt_norm = str(reaction_type or "").strip().casefold()
    hard: list[str] = []
    warned: list[str] = []
    r_frags = Chem.GetMolFrags(m1, asMols=True)
    single_reactant_intramol = len(r_frags) == 1 or (
        len(r_frags) >= 2 and len({Chem.MolToInchiKey(f)[:14] for f in r_frags}) == 1
    )
    for flag in flags:
        if flag == "NONAROM_POLYENE_RING":
            # Only reached when no conjugated C=C-C=C exists in any non-aromatic >=7 ring.
            warned.append(flag)
        elif flag == "UNEXPECTED_MACROCYCLE" and (
            _MACROCYCLE_CONTEXT_RE.search(rt_norm) or single_reactant_intramol
        ):
            warned.append(flag)
        elif flag == "AROMATIC_RING_LOST" and _aromatic_loss_explained(reaction_type, m1, m2):
            warned.append(flag)
        elif flag == "SUSPICIOUS_6RING_NO" and _OXAZINE_CONTEXT_RE.search(rt_norm):
            warned.append(flag)
        else:
            hard.append(flag)
    return hard, warned


def _is_composite_reaction_type(reaction_type: str | None) -> bool:
    raw = str(reaction_type or "").strip().casefold()
    if not raw:
        return False
    norm = _normalize_reaction_type(raw)
    if norm == "composite_step":
        return True
    return bool(re.search(r"\bthen\b", raw))


def detect_collapsed_multistep(
    *,
    conditions_raw: str | None = None,
    reaction_type: str | None = None,
    notes: str | None = None,
    substeps: Sequence[Any] | None = None,
    is_one_pot_tandem: bool = False,
) -> list[str]:
    """Flag collapsed multi-step sequences lacking explicit ``substeps[]``.

    Used by ``recursive.py`` so total-synthesis drafts containing ``then``,
    ``1) ... 2) ...`` / ``i) ... ii) ...``, or ``N steps`` are warned instead
    of silently stored as a single step.
    """
    if is_one_pot_tandem or (isinstance(substeps, Sequence) and not isinstance(substeps, (str, bytes)) and len(substeps) > 1):
        return []
    trans = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2014": "-", "\uff0d": "-"})
    raw = str(conditions_raw or "").translate(trans)
    rt = str(reaction_type or "").translate(trans)
    nt = str(notes or "").translate(trans)
    has_cue = bool(
        re.search(r"\s*,?\s*\bthen\b\s+", raw, re.I)
        or re.search(r"(?:^|[\s;,]+)(?:[1-9]\)|\b(?:i{1,3}|iv|v)\))\s+", raw, re.I)
        or re.search(r"\bthen\b", rt, re.I)
        or re.search(r"\b\d+\s*steps?\b|over\s+(?:two|three|four|\d+)\s+steps?", nt, re.I)
    )
    return ["MULTISTEP_COLLAPSED"] if has_cue else []


def _infer_reaction_rule(reaction_type: str | None, reagents: Sequence[str] | None, delta: Mapping[str, int]) -> tuple[str | None, list[dict[str, Any]]]:
    if _is_composite_reaction_type(reaction_type):
        return "composite_step", []
    rtext = _normalize_reaction_type(reaction_type)
    keys = list(_TRANSFORM_RULES)
    rule_key = None
    # Exact matches win: "protection_tbs" must not be routed to
    # "deprotection_tbs" by the substring test below (P6-C rule-inference bug).
    if rtext in _TRANSFORM_RULES:
        rule_key = rtext
    if rule_key is None:
        for k in keys:
            if rtext and (k in rtext or rtext in k):
                rule_key = k
                break
    if rule_key is None:
        rj = " ".join(str(x) for x in (reagents or [])).casefold()
        if "dmp" in rj or "pcc" in rj or "swern" in rj:
            rule_key = "oxidation"
        elif "nabh4" in rj or "dibal" in rj:
            rule_key = "reduction"
        elif "tbscl" in rj or "tbsotf" in rj:
            rule_key = "protection_tbs"
        elif "tbaf" in rj or re.search(r"(?<![a-z])hf(?![a-z])", rj):
            # word-boundary: "THF" must not be mistaken for HF deprotection
            rule_key = "deprotection_tbs"
    return rule_key, _TRANSFORM_RULES.get(rule_key or "", [])


def _delta_allows(rule: Mapping[str, Any], delta: Mapping[str, int]) -> bool:
    exp = {k: int(v) for k, v in (rule.get("delta") or {}).items() if int(v) != 0}
    return {k: int(v) for k, v in delta.items() if int(v) != 0} == exp


def step_verify(item: Mapping[str, Any], *, infer_rule: bool = True, patterns=None) -> dict[str, Any]:
    prev_s, next_s = _endpoints(item)
    reaction_type = item.get("reaction_type") or item.get("type")
    reagents = item.get("reagents") or []
    if isinstance(reagents, str):
        reagents = [reagents]
    layers: dict[str, Any] = {}
    failures: list[str] = []
    # 1. validity + ring/aromaticity sanity guard
    try:
        m1 = _mol(prev_s, "prev_smiles"); m2 = _mol(next_s, "next_smiles")
        layers["valence"] = {"passed": True, "status": "pass", "detail": "SanitizeMol ok"}
    except p6_tools.P6ToolError as exc:
        return {"ok": True, "schema": "chemex.p6c.step-verify.v1", "passed": False,
                "layers": {"valence": {"passed": False, "status": "fail", "error_code": exc.code, "detail": exc.args[0]}},
                "failures": ["VALENCE_INVALID"], "stereo_flag": False, "warnings": []}
    sanity_flags = structure_sanity_flags(
        [x.strip() for x in str(prev_s).split(".") if x.strip()],
        [x.strip() for x in str(next_s).split(".") if x.strip()],
    )
    sanity_hard, sanity_warn = _contextual_sanity_split(sanity_flags, reaction_type, m1, m2)
    layers["structure_sanity"] = {
        "passed": not sanity_hard,
        "status": "fail" if sanity_hard else ("pass_with_warning" if sanity_warn else "pass"),
        "flags": sanity_flags,
        "warnings": sanity_warn,
        "detail": (
            "no unexpected macrocycle or multi-aromatic-ring loss"
            if not sanity_flags
            else (", ".join(sanity_hard) if sanity_hard else "contextually allowed; review: " + ", ".join(sanity_warn))
        ),
    }
    failures.extend(sanity_hard)
    # 2. Only an assigned substrate site can be checked for preservation.
    # Missing assignments remain visible even when the preservation layer is N/A.
    sites = stereo_mapping.sites(prev_s)
    unassigned = any(not site.specified for site in sites)
    request = step_request(item)
    result, q, _, _ = _mapping(request, m1, m2, patterns)
    center = (reaction_center.Center("multiple_products") if item.get("multi_product")
              else reaction_center.identify(prev_s,next_s))
    lock = stereo_mapping.evaluate(m1, m2, sites, stereo_mapping.sites(next_s), result, q, center)
    if center.status in ("truncated","ambiguous","invalid_edit") and any(s.specified for s in sites):
        lock.update(status="pending",passed=None,reason_codes=["CENTER_"+center.status.upper()],
                    mapping_status=center.status, locked_tetrahedral_centers=0,
                    non_reaction_stereo_changed=[],changed_tetrahedral=[],changed_double_bonds=[])

    if item.get("multi_product") and request is not None and lock["status"] == "pass":
        lock.update(status="pending", passed=None, mapping_status="partial",
                    reason_codes=["MCS_MULTI_PRODUCT_COVERAGE"])
    layers["stereo_lock"] = lock
    if lock["status"] == "fail":
        failures.append("STEREO_LOCK_FAILED")
    lock_warnings = list(lock["reason_codes"])
    if unassigned:
        lock_warnings.append("UNASSIGNED_SUBSTRATE_STEREO")
    # 3. formula delta vs reaction type rules
    d = p6_tools.formula_delta(observed_formula=_formula(m2), candidate_formula=_formula(m1))
    delta = {k: int(v) for k, v in (d.get("delta") or {}).items() if int(v) != 0}
    if infer_rule:
        rule_key, rules = _infer_reaction_rule(reaction_type, reagents, delta)
    else:
        # Drafts may name a sequence or an unfamiliar transformation.
        # Only an exact rule name (or explicit composite "A then B") is routed.
        if _is_composite_reaction_type(reaction_type):
            rule_key, rules = "composite_step", []
        else:
            name = _normalize_reaction_type(reaction_type)
            if name in _TRANSFORM_RULES:
                rule_key = name
            elif name == "[3+2]_cycloaddition":
                rule_key = "[3+2]"
            else:
                rule_key = None
            rules = _TRANSFORM_RULES.get(rule_key or "", [])
    multi_product = bool(item.get("multi_product"))
    if rule_key == "composite_step":
        layers["formula_rule"] = {
            "passed": True,
            "status": "pass_with_warning",
            "reaction_type": "composite_step",
            "composite_reaction_type": reaction_type,
            "delta": delta,
            "delta_formula": d.get("delta_formula"),
            "allowed_unchecked": True,
            "detail": "composite step (e.g. 'A then B'); formula delta recorded, split steps to hard-gate stoichiometry",
            "warnings": ["COMPOSITE_STEP"],
        }
    elif rules:
        def _match_rule(dl: Mapping[str, int]) -> dict[str, Any] | None:
            for r in rules:
                if _delta_allows(r, dl):
                    return r
            return None

        prod_parts = [s.strip() for s in str(next_s or "").split(".") if s.strip()] if multi_product else []
        if multi_product and len(prod_parts) > 1:
            per_product = []
            for idx, ps in enumerate(prod_parts):
                pm = Chem.MolFromSmiles(ps)
                if pm is None:
                    per_product.append({"index": idx, "matched": False, "delta": None, "subtag": None})
                    continue
                pd = p6_tools.formula_delta(observed_formula=_formula(pm), candidate_formula=_formula(m1))
                pdl = {k: int(v) for k, v in (pd.get("delta") or {}).items() if int(v) != 0}
                hit = _match_rule(pdl)
                per_product.append({
                    "index": idx,
                    "matched": hit is not None,
                    "delta": pdl,
                    "subtag": hit.get("subtag") if hit else None,
                })
            n_ok = sum(1 for x in per_product if x["matched"])
            subtags = sorted({x["subtag"] for x in per_product if x.get("subtag")})
            if n_ok == len(per_product):
                layers["formula_rule"] = {
                    "passed": True, "status": "pass", "reaction_type": rule_key,
                    "matched_subtag": subtags[0] if len(subtags) == 1 else subtags,
                    "delta": delta, "delta_formula": d.get("delta_formula"), "allowed": rules,
                    "multi_product": True, "per_product": per_product,
                    "detail": "all products individually matched reaction_type rule",
                }
            elif n_ok > 0:
                layers["formula_rule"] = {
                    "passed": True, "status": "pass_with_warning", "reaction_type": rule_key,
                    "matched_subtag": subtags[0] if len(subtags) == 1 else subtags,
                    "delta": delta, "delta_formula": d.get("delta_formula"), "allowed": rules,
                    "multi_product": True, "per_product": per_product,
                    "detail": f"{n_ok}/{len(per_product)} products individually matched reaction_type rule",
                    "warnings": ["PARTIAL_PRODUCT_RULE_MATCH"],
                }
            else:
                layers["formula_rule"] = {
                    "passed": False, "status": "fail", "reaction_type": rule_key,
                    "delta": delta, "delta_formula": d.get("delta_formula"), "allowed": rules,
                    "multi_product": True, "per_product": per_product,
                    "detail": "no product in multi-product entry matched any rule for reaction_type",
                }
                failures.append("FORMULA_RULE_MISMATCH")
        else:
            hit = _match_rule(delta)
            ok_rule = hit is not None
            reason = "matched" if ok_rule else "formula_delta does not match any rule for reaction_type"
            layers["formula_rule"] = {
                "passed": ok_rule, "status": "pass" if ok_rule else "fail", "reaction_type": rule_key,
                "matched_subtag": hit.get("subtag") if hit else None,
                "delta": delta, "delta_formula": d.get("delta_formula"), "allowed": rules, "detail": reason,
            }
            if not ok_rule:
                failures.append("FORMULA_RULE_MISMATCH")
    else:
        layers["formula_rule"] = {"passed": True, "status": "pass_with_warning", "reaction_type": rule_key or reaction_type or "unknown",
                                  "delta": delta, "delta_formula": d.get("delta_formula"), "allowed_unchecked": True,
                                  "detail": "no explicit rule for this reaction_type; formula delta recorded but not hard-gated", "warnings": ["REACTION_TYPE_RULE_NOT_FOUND"]}
    # 4. stereo audit
    sa = stereo_audit(next_s, item.get("text") or item.get("stereo_text") or item.get("stereo_hint"))
    layers["stereo_audit"] = {"passed": not sa["text_stereo_hint"], "status": "pass" if not sa["text_stereo_hint"] else "flag",
                              "stereo_flag": bool(sa["stereo_flag"]), "unspecified_centers": sa["unspecified_centers"],
                              "unspecified_double_bonds": sa["unspecified_double_bonds"], "text_stereo_hint": sa["text_stereo_hint"],
                              "detail": "unspecified stereo without a textual stereo cue is recorded as YELLOW sampling flag, not a hard fail"}
    if sa["text_stereo_hint"]:
        failures.append("STEREO_FLAG")
    # 5. endpoint closure only when requested
    target = item.get("target_smiles") or item.get("bridge_target_smiles")
    is_terminal = bool(item.get("is_terminal") or item.get("terminal"))
    if target or is_terminal:
        if not target:
            layers["closure"] = {"passed": False, "status": "fail", "detail": "is_terminal requested but no target_smiles supplied"}
            failures.append("CLOSURE_TARGET_MISSING")
        else:
            bc = p6_tools.bridge_check(next_s, target)
            okc = bool(bc.get("closed"))
            layers["closure"] = {"passed": okc, "status": "pass" if okc else "fail", "verdict": bc.get("verdict"),
                                 "canonical_match": bc.get("canonical_match"), "connectivity_match": bc.get("connectivity_match"),
                                 "stereo_match": bc.get("stereo_match")}
            if not okc:
                failures.append("BRIDGE_NOT_CLOSED")
    else:
        layers["closure"] = {"passed": True, "status": "not_requested", "detail": "endpoint closure not requested on this step"}
    passed = all(isinstance(v, Mapping) and v.get("passed") is True for v in layers.values())
    report = center.report() if item.get("multi_product") else reaction_center.map_reaction(prev_s, next_s)
    valence_witness(report)
    result = {"ok": True, "schema": "chemex.p6c.step-verify.v1", "passed": passed, "layers": layers, "failures": sorted(set(failures)),
            "stereo_flag": bool(unassigned or lock_warnings or sa["stereo_flag"] or sa["text_stereo_hint"]), "formula_delta": d.get("delta"),
            "delta_formula": d.get("delta_formula"), "reaction_type_recognized": rule_key, "reaction_center": report,
            "warnings": lock_warnings + sanity_warn + list(layers["formula_rule"].get("warnings") or [])}
    result.update(evaluate_pass2_triggers(
        product_smiles_list=next_s.split(".") if multi_product else [next_s],
        stereo_scope=item.get("stereo_scope"), step_verify_result=result,
        gap_codes=item.get("gap_codes", ()), hrms_status=item.get("hrms_status"),
        outcome=item.get("outcome"),
    ))
    return result


def valence_witness(report):
    """Recheck the representative embedding without treating it as unique stereo evidence."""
    if report["status"] != "exact" or report.get("export_warning") == "INPUT_ALREADY_NUMBERED":
        return
    a, b = [Chem.MolFromSmiles(v) for v in report["representative_smiles"].split(">>")]

    def atoms(mol):
        d = {x.GetAtomMapNum(): (x.GetAtomicNum(), x.GetIsotope()) for x in mol.GetAtoms()}
        if len(d) != mol.GetNumAtoms() or 0 in d:
            raise ValueError("atom mapping not bijective")
        return d

    def pairs(mol):
        return {
            tuple(sorted((x.GetBeginAtom().GetAtomMapNum(), x.GetEndAtom().GetAtomMapNum())))
            for x in mol.GetBonds()
        }

    if atoms(a) != atoms(b):
        raise ValueError("element mismatch")
    if pairs(a) - pairs(b) or len(pairs(b) - pairs(a)) != 2:
        raise ValueError("unexpected bond changes")


def verify_jobs(jobs, *, workers, workspace, cache=True, diff=False, isolate=False):
    """One ordered endpoint -> one RDKit check. Resolve costly MCS requests only once."""
    from . import mcs_batch

    requests = {
        k: diff_request(*_endpoints(v), v.get("mcs_timeout", 2)) if diff else step_request(v)
        for k, v in jobs.items()
    }
    patterns, cost = mcs_batch.resolve(
        requests.values(), workers=workers, workspace=workspace, cache=cache
    )
    done = {}
    for k, request in requests.items():
        item = jobs[k]
        status = patterns[request].status if request is not None else "not_requested"
        try:
            if diff:
                value = diff_endpoints(*_endpoints(item), timeout=item.get("mcs_timeout", 2),
                                       patterns=patterns)
                done[k] = dict(diff=value, solver=status)
            else:
                step = step_verify(item, patterns=patterns)
                done[k] = dict(step=step, solver=status,
                               center=step.get("reaction_center", {"status": "invalid"}))
        except Exception as exc:
            if not isolate:
                raise
            done[k] = {"solver": "error", "error": str(exc)}
    return done, cost


def stereo_completeness_check(smiles: Any, *, stereo_scope: str | None = None) -> dict[str, Any]:
    """Deterministic check for unassigned tetrahedral centers and E/Z double bonds."""
    if not isinstance(smiles, str) or not smiles.strip():
        return {"ok": False, "is_complete": False, "needs_repair": True, "reason": "missing_smiles",
                "n_chiral_total": 0, "n_ez_total": 0, "n_unassigned_chiral": 0, "n_unassigned_ez": 0}
    try:
        ch = _centers(smiles)
        pot_ez = [f for f in stereo_mapping.sites(smiles) if f.kind == "Bond_Double"]
    except (ValueError, RuntimeError):
        return {"ok": False, "is_complete": False, "needs_repair": True, "reason": "invalid_smiles",
                "n_chiral_total": 0, "n_ez_total": 0, "n_unassigned_chiral": 0, "n_unassigned_ez": 0}
    n_ch = len(ch)
    n_ez = len(pot_ez)
    un_ch = sum(1 for _, c in ch if c not in ("R", "S"))
    un_ez = sum(1 for f in pot_ez if not f.specified)
    scope = str(stereo_scope or "").strip().lower() or None
    # Single-center explicit racemates do not require a single wedge/dash assignment.
    single_racemate_ok = (scope == "racemic" and n_ch <= 1 and un_ez == 0)
    is_complete = (un_ch == 0 and un_ez == 0)
    needs_repair = (not is_complete) and (not single_racemate_ok)
    reason = "complete" if is_complete else ("single_center_racemic_allowed" if single_racemate_ok else f"unspecified_{un_ch}_chiral_{un_ez}_ez")
    return {
        "ok": True,
        "stereo_scope": scope,
        "is_complete": is_complete,
        "needs_repair": needs_repair,
        "reason": reason,
        "n_chiral_total": n_ch,
        "n_ez_total": n_ez,
        "n_unassigned_chiral": un_ch,
        "n_unassigned_ez": un_ez,
    }


def evaluate_pass2_triggers(
    *,
    product_smiles_list: Sequence[str],
    stereo_scope: str | None = None,
    step_verify_result: Mapping[str, Any] | None = None,
    gap_codes: Sequence[str] = (),
    hrms_status: str | None = None,
    outcome: str | None = None,
) -> dict[str, Any]:
    """Return deterministic Pass-2 visual/stereo repair triggers for one extracted unit."""
    triggers: list[str] = []
    codes = set(gap_codes or ())
    if outcome == "formed" and not product_smiles_list:
        triggers.append("INCOMPLETE_STRUCTURE")
    for smi in product_smiles_list:
        sc = stereo_completeness_check(smi, stereo_scope=stereo_scope)
        if sc["needs_repair"]:
            triggers.append("UNSPECIFIED_STEREO")
            break
    if step_verify_result:
        layers = step_verify_result.get("layers") or {}
        if (layers.get("stereo_lock") or {}).get("status") == "fail":
            triggers.append("STEREO_FLIP")
        lock = layers.get("stereo_lock") or {}
        if lock.get("status") == "pending" or lock.get("reason_codes"):
            triggers.extend(lock.get("reason_codes") or ["MCS_PENDING"])
        if "UNASSIGNED_SUBSTRATE_STEREO" in (step_verify_result.get("warnings") or ()):
            triggers.append("UNASSIGNED_SUBSTRATE_STEREO")
        if "FORMULA_RULE_MISMATCH" in (step_verify_result.get("failures") or ()):
            triggers.append("FORMULA_RULE_MISMATCH")
    triggers.extend(codes.intersection({
        "MULTISTEP_COLLAPSED", "FORMULA_RULE_MISMATCH", "MULTI_PRODUCT_UNSPLIT",
        "STEREO_FLIP", "UNSPECIFIED_STEREO", "HRMS_MISMATCH", "RECONCILE_COMPOUND",
    }))
    if hrms_status == "MISMATCH":
        triggers.append("HRMS_MISMATCH")
    if len(product_smiles_list) > 1:
        uniq = {Chem.MolToInchiKey(Chem.MolFromSmiles(s)) if Chem.MolFromSmiles(s) else s for s in product_smiles_list}
        if len(uniq) != len(product_smiles_list):
            triggers.append("MULTI_PRODUCT_UNSPLIT")
    dedup = sorted(set(triggers))
    return {"requires_stereo_pass2": bool(dedup), "pass2_triggers": dedup}


__all__ = [
    "diff_endpoints",
    "evaluate_pass2_triggers",
    "stereo_audit",
    "stereo_completeness_check",
    "step_verify",
]
