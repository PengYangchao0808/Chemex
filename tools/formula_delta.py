from __future__ import annotations
from collections.abc import Mapping
from typing import Any
from chemex.tools import hrms
from chemex.tools.abbreviations import (
    FORMULA_DELTA_DIRECTION,
    P6ToolError,
    _FORMULA_DELTA_CAVEAT,
    _build_hints,
    _format_delta_formula,
    _formula_from_smiles,
    _hill_order,
    _mass_from_counts,
    _parse_formula_input,
)


# ---------------------------------------------------------------------------
# formula_delta
# ---------------------------------------------------------------------------

_HRMS_CONTEXT_KEYS = (
    "status", "formula_relation", "mass_match", "formula_match", "adduct",
    "observed_mz", "calc_mz", "delta_ppm", "delta_da", "neutral_formula",
    "neutral_exact_mass", "electron_correction",
)


def formula_delta(observed_formula: Any = None, candidate_formula: Any = None, *,
                  candidate_smiles: Any = None, smiles: Any = None,
                  calc_formula: Any = None, hrms_result: Mapping[str, Any] | None = None,
                  observed: Any = None, candidate: Any = None) -> dict[str, Any]:
    """Compare observed (A) with candidate (B) formulas: delta = A - B.

    Accepted inputs
    ---------------
    - observed_formula + candidate_formula (or calc_formula, an HRMS alias);
    - observed_formula + candidate_smiles / smiles (neutral formula from RDKit);
    - hrms_result: an HRMS result dict with observed_formula and calc_formula
      (other HRMS fields are copied into hrms_context and adjust the hints);
    - a single positional mapping is treated as hrms_result.

    Direction is always A(observed) - B(candidate); positive delta means the
    observed formula has more of that element.  Raises P6ToolError for missing
    or unparseable formulas / SMILES.
    """
    if (observed_formula is not None and not isinstance(observed_formula, str)
            and isinstance(observed_formula, Mapping) and hrms_result is None):
        hrms_result = observed_formula
        observed_formula = None
    if observed is not None and observed_formula is None:
        observed_formula = observed
    if candidate is not None and candidate_formula is None:
        candidate_formula = candidate

    hrms_context: dict[str, Any] | None = None
    candidate_source: str | None = None
    derived_smiles: str | None = None

    if hrms_result is not None:
        if not isinstance(hrms_result, Mapping):
            raise P6ToolError("BAD_ARGS", "hrms_result must be a JSON object")
        if observed_formula is None:
            observed_formula = hrms_result.get("observed_formula")
        if candidate_formula is None and calc_formula is None:
            if hrms_result.get("calc_formula") is not None:
                candidate_formula = hrms_result.get("calc_formula")
                candidate_source = "hrms_result.calc_formula"
            elif hrms_result.get("candidate_formula") is not None:
                candidate_formula = hrms_result.get("candidate_formula")
                candidate_source = "hrms_result.candidate_formula"
        if candidate_formula is None and calc_formula is None and candidate_smiles is None and smiles is None:
            candidate_smiles = hrms_result.get("candidate_smiles")
            if candidate_smiles is None:
                candidate_smiles = hrms_result.get("smiles")
            if candidate_smiles is not None:
                candidate_source = "hrms_result.smiles"
        ctx = {k: hrms_result[k] for k in _HRMS_CONTEXT_KEYS if k in hrms_result}
        if ctx:
            hrms_context = ctx

    if candidate_formula is None and calc_formula is not None:
        candidate_formula = calc_formula
        candidate_source = candidate_source or "calc_formula"
    elif candidate_formula is not None:
        candidate_source = candidate_source or "candidate_formula"
        if calc_formula is not None:
            # Both spellings were supplied explicitly: candidate_formula wins,
            # but a genuinely inconsistent calc_formula is not silently accepted.
            try:
                _c1, _w1, _t1 = _parse_formula_input(candidate_formula, "candidate_formula")
                _c2, _w2, _t2 = _parse_formula_input(calc_formula, "calc_formula")
            except P6ToolError:
                _c1 = _c2 = None
            if _c1 is not None and _c2 is not None and _c1 != _c2:
                raise P6ToolError(
                    "CONFLICTING_FORMULAS",
                    f"candidate_formula {candidate_formula!r} and calc_formula {calc_formula!r} disagree",
                )

    if observed_formula is None:
        raise P6ToolError("BAD_ARGS", "observed_formula is required")
    if candidate_formula is None:
        use_smiles = candidate_smiles if candidate_smiles is not None else smiles
        if use_smiles is None:
            raise P6ToolError("BAD_ARGS", "candidate_formula/calc_formula or candidate SMILES is required")
        _smi_formula, derived_smiles, _smi_counts, _smi_mass = _formula_from_smiles(use_smiles)
        candidate_formula = _smi_formula
        candidate_source = candidate_source or ("candidate_smiles" if candidate_smiles is not None else "smiles")

    obs_counts, obs_warnings, obs_input = _parse_formula_input(observed_formula, "observed_formula")
    cand_counts, cand_warnings, cand_input = _parse_formula_input(candidate_formula, "candidate_formula")
    warnings = list(obs_warnings) + list(cand_warnings)

    all_els = set(obs_counts) | set(cand_counts)
    delta = {
        el: int(obs_counts.get(el, 0) - cand_counts.get(el, 0))
        for el in _hill_order(all_els)
        if obs_counts.get(el, 0) != cand_counts.get(el, 0)
    }
    obs_mass = _mass_from_counts(obs_counts)
    cand_mass = _mass_from_counts(cand_counts)
    delta_mass = obs_mass - cand_mass
    mass_delta_ppm = (delta_mass / cand_mass * 1e6) if cand_mass else None

    hints, hint_codes = _build_hints(delta)
    if hrms_context is not None:
        rel = hrms_context.get("formula_relation")
        mass_match = hrms_context.get("mass_match")
        extra_code: str | None = None
        extra_text: str | None = None
        if rel == "neutral":
            extra_code = "HRMS_NEUTRAL_FORMULA_BASIS"
            extra_text = (
                "HRMS 语境：observed_formula 与 neutral_formula 一致（formula_relation=neutral），"
                "而 calc_formula 是离子式；这里的净差包含加合物/电荷对应的 H（例如 [M+H]+ 常表现为 −H）。"
                "若 mass_match=False，优先核对 m/z、加合物、电荷与电子校正，而不是把该 H 差当作元素组成错误。"
            )
        elif rel == "ion" and mass_match is False:
            extra_code = "HRMS_FORMULA_MATCH_MASS_MISMATCH"
            extra_text = (
                "HRMS 语境：observed_formula 与 calc_formula（离子式）一致，元素组成无差异；"
                "MISMATCH 来自质量偏差，优先检查 observed_mz 录入、加合物、电荷/电子校正或同位素峰选取。"
            )
        elif rel == "mismatch":
            extra_code = "HRMS_FORMULA_MISMATCH"
            extra_text = (
                "HRMS 语境：observed_formula 与 calc_formula（离子式）不一致（formula_relation=mismatch）；"
                "delta 为观测式 − 计算离子式 的精确元素差，可辅助判断 reported formula 是否写错/多算元素；"
                "也请对照 neutral_formula 排除中性式与离子式混用。"
            )
        if extra_code and extra_text:
            hint_codes.append(extra_code)
            hints.append(extra_text)

    observed_hill = hrms._hill_formula(obs_counts)
    candidate_hill = hrms._hill_formula(cand_counts)

    out: dict[str, Any] = {
        "direction": "A-B",
        "direction_label": FORMULA_DELTA_DIRECTION,
        "direction_detail": "A=observed_formula, B=candidate_formula; delta = A - B (positive means observed has more of the element)",
        "a_label": "observed",
        "b_label": "candidate",
        "observed_formula": observed_hill,
        "candidate_formula": candidate_hill,
        "observed_exact_mass": round(obs_mass, 6),
        "candidate_exact_mass": round(cand_mass, 6),
        "delta": delta,
        "delta_formula": _format_delta_formula(delta),
        "is_empty": not delta,
        "formula_identical": not delta,
        "delta_abs_atoms": sum(abs(v) for v in delta.values()),
        "mass_delta_da": round(delta_mass, 6),
        "mass_delta_ppm": (round(mass_delta_ppm, 3) if mass_delta_ppm is not None else None),
        "mass_convention": "neutral_atom_monoisotopic_sum_electron_mass_ignored",
        "a": {
            "label": "observed",
            "formula": observed_hill,
            "counts": obs_counts,
            "exact_mass": round(obs_mass, 6),
            "input": obs_input,
        },
        "b": {
            "label": "candidate",
            "formula": candidate_hill,
            "counts": cand_counts,
            "exact_mass": round(cand_mass, 6),
            "input": cand_input,
        },
        "candidate_formula_source": candidate_source,
        "hints": hints,
        "hint_codes": hint_codes,
        "caveat": _FORMULA_DELTA_CAVEAT,
        "warnings": warnings,
    }
    if derived_smiles is not None:
        out["candidate_smiles_canonical"] = derived_smiles
    if hrms_context is not None:
        out["hrms_context"] = hrms_context
    return out


def formula_delta_for_hrms(hrms_result: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """Build formula_delta for a non-MATCH HRMS result when both formulas exist.

    Returns None for MATCH, missing/unparseable formulas, or non-mapping input.
    Never changes the HRMS result's status or match fields.
    """
    if not isinstance(hrms_result, Mapping):
        return None
    if str(hrms_result.get("status") or "").upper() == "MATCH":
        return None
    if not hrms_result.get("observed_formula") or not hrms_result.get("calc_formula"):
        return None
    try:
        return formula_delta(hrms_result=hrms_result)
    except P6ToolError:
        return None


# ---------------------------------------------------------------------------
# bridge_check: dual-anchor closure with RDKit stereochemistry
# ---------------------------------------------------------------------------

_VERDICTS = ("CLOSED", "STEREO_MISMATCH", "CONSTITUTION_MISMATCH", "INVALID")
_SENTINEL = 4294967295


def _empty_side(raw: Any, error: str) -> dict[str, Any]:
    return {
        "smiles": raw if isinstance(raw, str) else None,
        "valid": False,
        "error": error,
        "canonical_smiles": None,
        "connectivity_smiles": None,
        "formula": None,
        "exact_mass": None,
        "formal_charge": None,
        "tetrahedral_centers": [],
        "double_bonds": [],
        "unspecified_tetrahedral_centers": [],
        "unspecified_double_bonds": [],
        "other_stereo": [],
    }
