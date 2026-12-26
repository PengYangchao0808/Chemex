"""P6-C RDKit endpoint diff, stereo audit and step-wise reaction verification.

Local, deterministic, no network, no file writes.  Public functions are
re-exported through chemex.tool_cli commands diff-endpoints, stereo-audit and
step-verify --batch.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any, Mapping, Sequence

from rdkit import Chem
from rdkit.Chem import rdFMCS, rdMolDescriptors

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
        {"delta": {"C": -5, "H": -8, "O": -1}, "hint": "Boc 脱保护"},
        {"delta": {"C": -5, "H": -10, "O": -1}, "hint": "Boc 脱保护（含质子化口径）"},
    ],
    "protection_boc": [
        {"delta": {"C": 5, "H": 8, "O": 1}, "hint": "Boc 保护"},
    ],
    "halogenation": [
        {"delta": {"Cl": 1, "H": -1}, "hint": "氯代（+Cl −H）"},
        {"delta": {"Br": 1, "H": -1}, "hint": "溴代（+Br −H）"},
        {"delta": {"I": 1, "H": -1}, "hint": "碘代（+I −H）"},
    ],
    "deprotection": [
        {"delta": {"C": -6, "H": -14, "Si": -1}, "hint": "TBS 脱保护"},
        {"delta": {"C": -5, "H": -8, "O": -1}, "hint": "Boc 脱保护"},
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
        {"delta": {"N": 1, "H": 1, "O": 1}, "hint": "肟形成（+N +H +O）"},
    ],
    "cycloaddition": [
        {"delta": {}, "subtag": "addition", "hint": "环加成（主规则 Δ=0）"},
        {"delta": {"N": -2}, "subtag": "-N2", "hint": "环加成脱氮（−N2）"},
        {"delta": {"C": -1, "O": -2}, "subtag": "-CO2", "hint": "环加成脱羧（−CO2）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "环加成脱水（−H2O）"},
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "氧化环加成/脱氢（−H2）"},
    ],
    "[3+2]": [
        {"delta": {}, "subtag": "addition", "hint": "[3+2] 环加成（主规则 Δ=0）"},
        {"delta": {"N": -2}, "subtag": "-N2", "hint": "[3+2] 环加成脱氮（−N2）"},
        {"delta": {"C": -1, "O": -2}, "subtag": "-CO2", "hint": "[3+2] 环加成脱羧（−CO2）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "[3+2] 环加成脱水（−H2O）"},
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "氧化 [3+2] 环加成（−H2）"},
    ],
    "intramolecular_cycloaddition": [
        {"delta": {}, "subtag": "addition", "hint": "分子内环加成（Δ=0）"},
        {"delta": {"N": -2}, "subtag": "-N2", "hint": "分子内环加成脱氮（−N2）"},
        {"delta": {"C": -1, "O": -2}, "subtag": "-CO2", "hint": "分子内环加成脱羧（−CO2）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "分子内环加成脱水（−H2O）"},
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "分子内氧化环加成（−H2）"},
    ],
    "inoc": [
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "分子内腈氧化物环加成（肟原位氧化 −H2）"},
        {"delta": {}, "subtag": "addition", "hint": "腈氧化物直接环加成（Δ=0）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "脱水型 INOC（−H2O）"},
    ],
    "intramolecular_nitrile_oxide_cycloaddition": [
        {"delta": {"H": -2}, "subtag": "-H2", "hint": "分子内腈氧化物环加成（肟原位氧化 −H2）"},
        {"delta": {}, "subtag": "addition", "hint": "腈氧化物直接环加成（Δ=0）"},
        {"delta": {"H": -2, "O": -1}, "subtag": "-H2O", "hint": "脱水型 INOC（−H2O）"},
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
    m = Chem.MolFromSmiles(smiles)
    if m is None:
        _err("INVALID_SMILES", f"RDKit rejected {field}: {smiles!r}", {"field": field, "smiles": smiles})
    try:
        Chem.SanitizeMol(m)
    except Exception as exc:
        _err("SANITIZE_FAILED", f"{field} failed SanitizeMol: {exc}", {"field": field})
    return m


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


def _mcs(m1: Chem.Mol, m2: Chem.Mol, timeout: int = 20):
    if m1.GetNumAtoms() == 0 or m2.GetNumAtoms() == 0:
        return None, [], []
    params = rdFMCS.MCSParameters()
    params.AtomTyper = rdFMCS.AtomCompare.CompareElements
    params.BondTyper = rdFMCS.BondCompare.CompareOrder
    try:
        params.AtomCompareParameters.RingMatchesRingOnly = True
        params.AtomCompareParameters.CompleteRingsOnly = True
        params.BondCompareParameters.RingMatchesRingOnly = True
        params.BondCompareParameters.CompleteRingsOnly = True
    except Exception:
        pass
    params.Timeout = int(timeout)
    res = rdFMCS.FindMCS([m1, m2], params)
    if not res or not res.smartsString or res.numAtoms <= 0:
        return None, [], []
    q = Chem.MolFromSmarts(res.smartsString)
    if q is None:
        return None, [], []
    p1 = list(m1.GetSubstructMatch(q))
    p2 = list(m2.GetSubstructMatch(q))
    return q, p1, p2


def _stereo_features(m: Chem.Mol) -> list[dict[str, Any]]:
    feats = []
    for info in Chem.FindPotentialStereo(m):
        feats.append({"type": str(info.type), "centeredOn": int(info.centeredOn),
                      "specified": str(info.specified), "descriptor": str(info.descriptor)})
    centers = Chem.FindMolChiralCenters(m, includeUnassigned=True, useLegacyImplementation=False)
    return [{"type": "Atom_Tetrahedral", "centeredOn": int(i), "specified": "Specified" if c in ("R", "S") else "Unspecified",
             "descriptor": f"CIP:{c}"} for i, c in centers] + [f for f in feats if f["type"] != "Atom_Tetrahedral"]


def diff_endpoints(start_smiles: str, end_smiles: str, *, timeout: int = 20) -> dict[str, Any]:
    """RDKit MCS endpoint differ: locked core + net change + stereo flips."""
    m1 = _mol(start_smiles, "start_smiles")
    m2 = _mol(end_smiles, "end_smiles")
    q, p1, p2 = _mcs(m1, m2, timeout=timeout)
    delta = p6_tools.formula_delta(observed_formula=_formula(m2), candidate_formula=_formula(m1))
    fg1, fg2 = _functional_groups(m1), _functional_groups(m2)
    fg_added = sorted(k for k in fg2 if fg2[k] > fg1.get(k, 0))
    fg_removed = sorted(k for k in fg1 if fg1[k] > fg2.get(k, 0))
    pair_map = dict(zip(p1, p2)) if q is not None else {}
    sf1, sf2 = _stereo_features(m1), _stereo_features(m2)
    sf2_by_atom = {f["centeredOn"]: f for f in sf2 if f["type"] == "Atom_Tetrahedral"}
    sf1_by_atom = {f["centeredOn"]: f for f in sf1 if f["type"] == "Atom_Tetrahedral"}
    flips = []
    for a1, a2 in pair_map.items():
        x, y = sf1_by_atom.get(a1), sf2_by_atom.get(a2)
        if x and y and x["specified"] == "Specified" and y["specified"] == "Specified" and x["descriptor"] != y["descriptor"]:
            flips.append({"kind": "tetrahedral", "start_atom": a1, "end_atom": a2,
                          "start": x["descriptor"], "end": y["descriptor"]})
    unchanged_matched = [a for a, b in pair_map.items() if a in sf1_by_atom and b in sf2_by_atom and sf1_by_atom[a]["descriptor"] == sf2_by_atom[b]["descriptor"]]
    mcs_smiles = Chem.MolToSmiles(q) if q is not None else None
    return {
        "ok": True, "schema": "chemex.p6c.diff-endpoints.v1",
        "start_smiles": Chem.MolToSmiles(m1), "end_smiles": Chem.MolToSmiles(m2),
        "formula_start": _formula(m1), "formula_end": _formula(m2),
        "mcs_smarts": Chem.MolToSmarts(q) if q is not None else None,
        "mcs_smiles": mcs_smiles, "mcs_num_atoms": len(p1),
        "start_locked_atoms": sorted(p1), "end_locked_atoms": sorted(p2), "mcs_atom_map": [{"start": a, "end": b} for a, b in zip(p1, p2)],
        "locked_core_note": "atoms in start_locked_atoms/end_locked_atoms are MCS core atoms; agents must not change their element/connectivity/stereo unless listed in flips",
        "locked_chiral_centers": [{"start_atom": a, "end_atom": pair_map.get(a), "descriptor": sf1_by_atom[a]["descriptor"]} for a in pair_map if a in sf1_by_atom and pair_map[a] in sf2_by_atom],
        "formula_delta": delta.get("delta"), "delta_formula": delta.get("delta_formula"),
        "formula_delta_full": delta,
        "functional_groups_start": fg1, "functional_groups_end": fg2,
        "functional_groups_added": fg_added, "functional_groups_removed": fg_removed,
        "stereo_flips": flips,
        "stereo_centers_unchanged": len(unchanged_matched),
        "stereo_unspecified_start": [f for f in sf1 if f["specified"] != "Specified"],
        "stereo_unspecified_end": [f for f in sf2 if f["specified"] != "Specified"],
        "warnings": [] if q is not None else ["NO_MCS_FOUND"],
    }


def stereo_audit(smiles: str, text: str | None = None) -> dict[str, Any]:
    m = _mol(smiles, "smiles")
    feats = _stereo_features(m)
    centers = Chem.FindMolChiralCenters(m, includeUnassigned=True, useLegacyImplementation=False)
    center_objs = [{"atom_index": int(i), "cip": c, "specified": c in ("R", "S")} for i, c in centers]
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


def _normalize_reaction_type(reaction_type: str | None) -> str:
    s = str(reaction_type or "").strip().casefold()
    for dash in ("\u2010", "\u2011", "\u2012", "\u2013", "\u2014", "\u2015", "\u2212", "-"):
        s = s.replace(dash, "_")
    s = re.sub(r"\s+", "_", s)
    s = re.sub(r"_+", "_", s).strip("_")
    return s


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


def _bond_stereo_map(m: Chem.Mol, mapping: Mapping[int, int]) -> dict[tuple[int, int], str]:
    out = {}
    for f in _stereo_features(m):
        if f["type"] != "Bond_Double":
            continue
        b = m.GetBondWithIdx(f["centeredOn"])
        a, c = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
        if a in mapping and c in mapping:
            out[tuple(sorted((mapping[a], mapping[c])))] = f["descriptor"] if f["specified"] == "Specified" else "Unspecified"
    return out


def step_verify(item: Mapping[str, Any], *, infer_rule: bool = True) -> dict[str, Any]:
    prev_s = item.get("prev_smiles") or item.get("prev") or item.get("start_smiles")
    next_s = item.get("next_smiles") or item.get("next") or item.get("end_smiles")
    reaction_type = item.get("reaction_type") or item.get("type")
    reagents = item.get("reagents") or []
    if isinstance(reagents, str):
        reagents = [reagents]
    site_hint = item.get("site_hint")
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
    layers["structure_sanity"] = {
        "passed": not sanity_flags,
        "status": "pass" if not sanity_flags else "fail",
        "flags": sanity_flags,
        "detail": "no unexpected macrocycle or multi-aromatic-ring loss" if not sanity_flags else ", ".join(sanity_flags),
    }
    failures.extend(sanity_flags)
    # 2. MCS + non-reaction stereochemistry lock
    try:
        mcs_timeout = int(item.get("mcs_timeout") or 20)
    except (TypeError, ValueError):
        mcs_timeout = 20
    q, p1, p2 = _mcs(m1, m2, timeout=mcs_timeout)
    pair_start = dict(zip(p1, p2)); pair_end = dict(zip(p2, p1))
    sf1 = {f["centeredOn"]: f for f in _stereo_features(m1) if f["type"] == "Atom_Tetrahedral"}
    sf2 = {f["centeredOn"]: f for f in _stereo_features(m2) if f["type"] == "Atom_Tetrahedral"}

    def _zone(mol, matched):
        changed = set(range(mol.GetNumAtoms())) - set(matched)
        dm = Chem.GetDistanceMatrix(mol)
        zone = set()
        for c in changed:
            for i in range(mol.GetNumAtoms()):
                if dm[c][i] <= 1:
                    zone.add(i)
        return zone

    zone1 = _zone(m1, p1); zone2 = _zone(m2, p2)
    site_atoms: set[int] = set()
    if isinstance(site_hint, (list, tuple)):
        site_atoms = {int(x) for x in site_hint if isinstance(x, int) or str(x).isdigit()}
    changed_pairs = []
    for a, b in pair_start.items():
        if a in zone1 or b in zone2:
            continue  # stereocentre adjacent to a changed atom can legitimately change CIP priority
        x, y = sf1.get(a), sf2.get(b)
        if x and y and x["specified"] == "Specified" and y["specified"] == "Specified" and x["descriptor"] != y["descriptor"]:
            changed_pairs.append({"start_atom": a, "end_atom": b, "start": x["descriptor"], "end": y["descriptor"]})
    lost = [{"start_atom": a, "end_atom": b, "start": sf1[a]["descriptor"]}
            for a, b in pair_start.items() if a not in zone1 and b not in zone2 and a in sf1 and sf1[a]["specified"] == "Specified" and (b not in sf2 or sf2[b]["specified"] != "Specified")]
    lock_bad = changed_pairs + lost
    bs1 = _bond_stereo_map(m1, pair_start); bs2 = _bond_stereo_map(m2, pair_end)
    bond_bad = []
    for bkey, desc in bs1.items():
        if desc == "Unspecified":
            continue
        if bkey in bs2 and bs2[bkey] != desc and not (set(bkey) & zone2):
            bond_bad.append({"start_bond": bkey, "start": desc, "end": bs2[bkey]})
        # if the double bond disappeared it is a reaction site (not a remote stereo flip)
    stereo_lock_passed = not lock_bad and not bond_bad
    layers["stereo_lock"] = {"passed": stereo_lock_passed, "status": "pass" if stereo_lock_passed else "fail",
                             "mcs_atoms": len(p1), "locked_tetrahedral_centers": len([a for a in pair_start if a in sf1 and a in sf2 and sf1[a]["specified"] == "Specified"]),
                             "non_reaction_stereo_changed": lock_bad + bond_bad,
                             "changed_tetrahedral": changed_pairs, "changed_double_bonds": bond_bad,
                             "note": "MCS-matched remote stereocentres must retain specified R/S; changed double-bond descriptors are flagged for site-level review"}
    if not stereo_lock_passed:
        failures.append("STEREO_LOCK_FAILED")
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
    return {"ok": True, "schema": "chemex.p6c.step-verify.v1", "passed": passed, "layers": layers, "failures": sorted(set(failures)),
            "stereo_flag": bool(sa["stereo_flag"] or sa["text_stereo_hint"]), "formula_delta": d.get("delta"),
            "delta_formula": d.get("delta_formula"), "reaction_type_recognized": rule_key,
            "warnings": list(layers["formula_rule"].get("warnings") or [])}


def stereo_completeness_check(smiles: Any, *, stereo_scope: str | None = None) -> dict[str, Any]:
    """Deterministic check for unassigned tetrahedral centers and E/Z double bonds."""
    if not isinstance(smiles, str) or not smiles.strip():
        return {"ok": False, "is_complete": False, "needs_repair": True, "reason": "missing_smiles",
                "n_chiral_total": 0, "n_ez_total": 0, "n_unassigned_chiral": 0, "n_unassigned_ez": 0}
    m = Chem.MolFromSmiles(smiles)
    if m is None:
        return {"ok": False, "is_complete": False, "needs_repair": True, "reason": "invalid_smiles",
                "n_chiral_total": 0, "n_ez_total": 0, "n_unassigned_chiral": 0, "n_unassigned_ez": 0}
    ch = Chem.FindMolChiralCenters(m, includeUnassigned=True, useLegacyImplementation=False)
    pot_ez = [f for f in Chem.FindPotentialStereo(m) if str(f.type) == "Bond_Double"]
    n_ch = len(ch)
    n_ez = len(pot_ez)
    un_ch = sum(1 for _, c in ch if c not in ("R", "S"))
    un_ez = sum(1 for f in pot_ez if str(f.specified) != "Specified")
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
        if "FORMULA_RULE_MISMATCH" in (step_verify_result.get("failures") or ()):
            triggers.append("FORMULA_RULE_MISMATCH")
    if "MULTISTEP_COLLAPSED" in codes:
        triggers.append("MULTISTEP_COLLAPSED")
    if "FORMULA_RULE_MISMATCH" in codes:
        triggers.append("FORMULA_RULE_MISMATCH")
    if hrms_status == "MISMATCH":
        triggers.append("HRMS_MISMATCH")
    if len(product_smiles_list) > 1:
        uniq = {Chem.MolToInchiKey(Chem.MolFromSmiles(s)) if Chem.MolFromSmiles(s) else s for s in product_smiles_list}
        if len(uniq) <= 1:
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
