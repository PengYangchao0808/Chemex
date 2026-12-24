from __future__ import annotations
import hashlib
import math
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state import graph_types as p6_graph
from chemex import paths
from chemex.state.db import (
    DEFAULT_LIMITS,
    FAIL_VERDICTS,
    MAX_MACRO_ROUNDS,
    MAX_REPAIR,
    PASS_VERDICTS,
    SUBAGENTS,
    SkillError,
    TERMINAL_STATUSES,
    _abbrev_specs,
    _check_hrms,
    _norm_quote,
    _resolve_asset,
    _sha_text,
    _slug,
    _utc_now,
    _verify_chem,
)
from chemex.state.graph import (
    _find_unit,
    _normalise_evidence,
    _normalise_reactants,
    _review_packet,
)
from chemex.state.documents import (
    _render_crop_png,
    _text_paths_from_meta,
)


def _register_failure(unit: dict[str, Any], meta: dict[str, Any], reason: str, *, suggested_action: str | None = None,
                      recrop_hint: Any = None, detail: Mapping[str, Any] | None = None) -> str:
    """Apply repair budget to a failed structure/HRMS/visual attempt. Returns 'retry' or 'terminal'."""
    limits = meta.get("limits") or DEFAULT_LIMITS
    max_repair = int(limits.get("max_repair", MAX_REPAIR))
    max_rounds = int(limits.get("max_macro_rounds", MAX_MACRO_ROUNDS))
    now = _utc_now()
    entry = {"round_id": int(unit.get("round_id") or 1), "repair_count": int(unit.get("repair_count") or 0),
             "reason": reason, "suggested_action": suggested_action, "detail": dict(detail or {}), "at": now,
             "candidate_smiles": unit.get("product_smiles"), "compare_image": unit.get("compare_image"),
             "hrms_status": unit.get("hrms_status"), "visual_state": unit.get("visual_state")}
    unit.setdefault("repair_history", []).append(entry)
    can_retry = int(unit.get("repair_count") or 0) < max_repair and int(unit.get("round_id") or 1) < max_rounds
    if not can_retry:
        unit["status"] = "needs_review"
        unit["stop_reason"] = f"repair_budget_exhausted:{reason}" if reason else "repair_budget_exhausted"
        unit["pending_action"] = None
        unit["review_packet"] = _review_packet({**unit, "paper_id": meta.get("paper_id")}, unit["stop_reason"])
        if reason == "HRMS_MISMATCH":
            unit["hrms_state"] = "conflict"; unit["hrms_status"] = unit["hrms_status"] or "MISMATCH"
        elif reason == "VISUAL_MISMATCH":
            unit["visual_state"] = "conflict"
        return "terminal"
    unit["repair_count"] = int(unit.get("repair_count") or 0) + 1
    unit["round_id"] = int(unit["repair_count"]) + 1
    unit["status"] = "repair_pending"
    unit["stop_reason"] = f"repair:{reason}"
    unit["review_packet"] = None
    if suggested_action == "RECROP":
        unit["pending_action"] = "recrop"
        if recrop_hint is not None:
            unit["repair_history"][-1]["recrop_hint"] = recrop_hint
    else:
        unit["pending_action"] = "structure"
    return "retry"


def _converge(unit: dict[str, Any]) -> None:
    unit["status"] = "converged"
    unit["stop_reason"] = "no_action"
    unit["pending_action"] = None
    unit["refresh_required"] = False
    unit["review_packet"] = None
    if unit.get("structure_state") == "verified" and unit.get("visual_state") not in {"verified", "seeded", "not_applicable"}:
        unit["visual_state"] = "verified"


def _check_unit_hrms(unit: dict[str, Any], meta: dict[str, Any]) -> str | None:
    """Run deterministic check-hrms when both target and canonical structure exist.

    Returns 'match' | 'mismatch' | None.  Mutates hrms fields only; caller handles
    finalisation / repair budget.
    """
    target = unit.get("hrms_target") or (meta.get("hrms_targets") or {}).get(unit.get("label") or "")
    if not isinstance(target, Mapping) or target.get("observed_mz") is None or not unit.get("product_smiles"):
        return None
    target = dict(target)
    target.setdefault("ppm_tol", 5.0)
    if target.get("adduct") in (None, ""):
        target["adduct"] = "[M+H]+"
    unit["hrms_target"] = target
    try:
        res = _check_hrms(str(unit["product_smiles"]), target)
    except SkillError as exc:
        unit["hrms_result"] = {"status": "ERROR", "error_code": exc.code, "message": exc.message}
        unit["hrms_status"] = "ERROR"
        unit["hrms_state"] = "conflict"
        return "mismatch"
    unit["hrms_result"] = dict(res)
    unit["hrms_status"] = str(res.get("status") or "MISMATCH")
    unit["hrms_state"] = "verified" if unit.get("hrms_status") == "MATCH" else "conflict"
    return "match" if unit.get("hrms_status") == "MATCH" else "mismatch"


def _finalize_unit(unit: dict[str, Any], meta: dict[str, Any]) -> None:
    """Decide next status for a unit after structure / visual / HRMS updates."""
    if unit.get("status") in TERMINAL_STATUSES:
        return
    if unit.get("structure_state") != "verified" or not unit.get("product_smiles"):
        return

    tier = unit.get("provenance_tier")
    if tier == p6_graph.TIER_SINGLE:
        return  # yellow, terminal needs_review with review_packet already set
    if tier == p6_graph.TIER_BRIDGED:
        bridge = unit.get("bridge_check") or {}
        if not bridge.get("closed"):
            return
        if unit.get("hrms_state") == "conflict":
            _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
            return
        if unit.get("reactant_smiles"):
            unit["verification_strength"] = "bridge_closed" + ("+hrms" if unit.get("hrms_state") == "verified" else "")
            _converge(unit)
        return
    if tier != p6_graph.TIER_VERIFIED:
        return
    if unit.get("legacy_cache"):
        return
    if unit.get("visual_state") == "conflict":
        return
    if unit.get("visual_state") not in {"verified"}:
        if unit.get("compare_image"):
            unit["status"] = "awaiting_visual_review"; unit["stop_reason"] = "awaiting_visual_review"
        return
    if unit.get("hrms_state") == "verified":
        if unit.get("reactant_smiles"):
            unit["verification_strength"] = "visual+hrms"
            _converge(unit)
        return
    if unit.get("hrms_state") == "conflict":
        if unit.get("hrms_status") in {"ERROR"}:
            _register_failure(unit, meta, "HRMS_CHECK_FAILED")
        else:
            _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
        return
    target = unit.get("hrms_target") or (meta.get("hrms_targets") or {}).get(unit.get("label") or "")
    if isinstance(target, Mapping) and target.get("observed_mz") is not None:
        outcome = _check_unit_hrms(unit, meta)
        if outcome == "match":
            if unit.get("reactant_smiles"):
                unit["verification_strength"] = "visual+hrms"
                _converge(unit)
            return
        _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
        return
    tp = meta.get("text_prior") or {}
    if not tp.get("committed") and _text_paths_from_meta(meta):
        unit["status"] = "awaiting_hrms"; unit["stop_reason"] = "awaiting_hrms_target"
        return
    if unit.get("visual_state") == "verified" and unit.get("reactant_smiles"):
        unit["verification_strength"] = "visual_only"
        _converge(unit)
        return
    _register_failure(unit, meta, "HRMS_TARGET_MISSING", suggested_action="REPAIR_STRUCTURE")
    return


def _norm_bbox(raw: Any) -> list[float] | None:
    if raw is None:
        return None
    vals: Any = raw
    if isinstance(raw, str):
        parts = [x.strip() for x in raw.split(",")]
        if len(parts) != 4:
            return None
        vals = parts
    if not isinstance(vals, (list, tuple)) or len(vals) != 4:
        return None
    try:
        out = [float(x) for x in vals]
    except (TypeError, ValueError):
        return None
    if not all(math.isfinite(x) for x in out) or out[2] <= out[0] or out[3] <= out[1]:
        return None
    return out


def _normalise_evidence_checked(raw: Any, *, require_quote: bool = True) -> list[dict[str, Any]]:
    if raw in (None, ""):
        raise SkillError("EVIDENCE_REQUIRED", "evidence_refs is required")
    if not isinstance(raw, (list, tuple)):
        raise SkillError("EVIDENCE_REQUIRED", "evidence_refs must be a list of objects")
    ev = _normalise_evidence(raw)
    if not ev:
        raise SkillError("EVIDENCE_REQUIRED", "at least one evidence_ref with doc_id and positive page is required")
    if require_quote and not any(str(e.get("quote") or "").strip() for e in ev):
        raise SkillError("EVIDENCE_REQUIRED", "at least one evidence_ref must include a non-empty verbatim quote")
    return ev


GAP_ACTIONS = frozenset({
    "NEEDS_REVIEW", "NEEDS_UNIT_SPLIT", "UNIT_SPLIT", "NEEDS_ARROW_LEVEL_SPLIT",
    "NEEDS_ARROW_SPLIT", "NO_SINGLE_PRODUCT", "MULTI_PRODUCT", "MULTI_STEP",
    "NOT_A_REACTION", "RETROSYNTHETIC_CARTOON", "GAP",
})


def _apply_structure_gap(unit: dict[str, Any], payload: Mapping[str, Any], rnd: int) -> dict[str, Any]:
    """Record an honest terminal gap (needs_review) when a scheme unit cannot be
    represented as one product + reactants without fabrication.

    This is deliberately terminal and never invents SMILES.  The reviewer sees
    the gap codes/review_packet; an audit task is planned once all units are
    terminal.  A later schema/unit-splitting pass can reopen the unit.
    """
    now = _utc_now()
    suggestion = str(payload.get("suggested_action") or payload.get("action") or "NEEDS_REVIEW").strip().upper()
    if suggestion not in GAP_ACTIONS:
        suggestion = "NEEDS_REVIEW"
    codes = sorted({str(x).strip() for x in (payload.get("gap_codes") or []) if str(x).strip()})
    if not codes:
        codes = [suggestion]
    ev_in = payload.get("evidence_refs")
    ev_out: list[dict[str, Any]] = []
    if ev_in not in (None, ""):
        ev_out = _normalise_evidence_checked(ev_in, require_quote=True)
        for e in ev_out:
            if not any(x.get("doc_id") == e["doc_id"] and x.get("page") == e["page"] and _norm_quote(x.get("quote")) == _norm_quote(e.get("quote")) for x in unit.get("evidence") or []):
                unit.setdefault("evidence", []).append(e)
    note = str(payload.get("notes") or payload.get("reason") or "").strip()
    unit["status"] = "needs_review"
    unit["pending_action"] = None
    unit["stop_reason"] = "needs_review:STRUCTURE_GAP"
    unit["structure_state"] = unit.get("structure_state") or "missing"
    codes_all = sorted(set(str(x) for x in (unit.get("gap_codes") or [])) | set(codes))
    unit["gap_codes"] = codes_all
    unit["notes"] = note
    unit.setdefault("gap_history", []).append({"round_id": rnd, "suggested_action": suggestion, "gap_codes": codes_all,
                                               "notes": note, "at": now, "no_structure_committed": True})
    unit["review_packet"] = {
        "schema": "chemex.agent.structure-gap.v1", "kind": "unit_gap", "label": unit.get("label"),
        "round_id": rnd, "suggested_action": suggestion, "gap_codes": codes_all,
        "notes": note, "summary": f"结构未能忠实压缩为单产物+反应物：{', '.join(codes_all)}",
        "evidence_refs": ev_out or list(unit.get("evidence") or []),
        "can_be_auto_accepted": False,
        "guard": "no structure/SMILES was committed; unit is terminal needs_review pending human split / re-extraction or reject",
        "at": now,
    }
    return {"label": unit.get("label"), "status": "needs_review", "suggested_action": suggestion,
            "gap_codes": codes_all, "notes": note, "round_id": rnd,
            "no_structure_committed": True, "review_packet": "unit_gap"}


def _p6_anchor_lookup(units: Sequence[Mapping[str, Any]], label: Any, current_uid: str) -> dict[str, Any] | None:
    key = str(label or "").strip()
    if not key:
        return None
    cands = [u for u in units if u.get("unit_uid") != current_uid
             and (key == u.get("label") or key == u.get("product_label") or key in (u.get("aliases") or []) or key in (u.get("labels") or []))]
    verified = [u for u in cands if u.get("structure_state") == "verified" and u.get("provenance_tier") == p6_graph.TIER_VERIFIED
                and not p6_graph.is_legacy_cache_unit(u)]
    return verified[0] if verified else (cands[0] if cands else None)
def _p6_bridge_check(candidate: str, target: str) -> dict[str, Any]:
    """Deterministic closed-loop check: full isomeric canonical match is required.

    Delegates to the shared chemex.p6_tools.bridge_check when available so the
    CLI and state machine agree on stereo-difference semantics; the compact
    fallback below keeps the state machine usable on its own.
    """
    try:
        from chemex.tools import formula as _p6_tools
        res = _p6_tools.bridge_check(candidate, target)
        if isinstance(res, dict):
            out = dict(res)
            out.setdefault("schema", "chemex.p6.bridge-check.v1")
            return out
    except Exception:
        pass
    from rdkit import Chem
    try:
        from rdkit.Chem import rdMolDescriptors
    except Exception:
        rdMolDescriptors = None
    out: dict[str, Any] = {"schema": "chemex.p6.bridge-check.v1", "closed": False}
    cm = Chem.MolFromSmiles(str(candidate or "")); tm = Chem.MolFromSmiles(str(target or ""))
    if cm is None or tm is None:
        out.update({"verdict": "INVALID", "canonical_match": False, "connectivity_match": False, "stereo_match": False,
                    "error": "candidate or target SMILES is invalid"})
        return out
    cc = Chem.MolToSmiles(cm, isomericSmiles=True, canonical=True)
    tc = Chem.MolToSmiles(tm, isomericSmiles=True, canonical=True)
    cn = Chem.MolToSmiles(Chem.MolFromSmiles(Chem.MolToSmiles(cm, isomericSmiles=False)), isomericSmiles=False, canonical=True)
    tn = Chem.MolToSmiles(Chem.MolFromSmiles(Chem.MolToSmiles(tm, isomericSmiles=False)), isomericSmiles=False, canonical=True)
    canonical_match = cc == tc
    connectivity_match = cn == tn
    stereo_centers_c = len(Chem.FindMolChiralCenters(cm, includeUnassigned=True, useLegacyImplementation=False))
    stereo_centers_t = len(Chem.FindMolChiralCenters(tm, includeUnassigned=True, useLegacyImplementation=False))
    stereo_bonds_c = sum(1 for b in cm.GetBonds() if str(b.GetStereo()) not in {"STEREONONE", "STEREOANY"})
    stereo_bonds_t = sum(1 for b in tm.GetBonds() if str(b.GetStereo()) not in {"STEREONONE", "STEREOANY"})
    stereo_match = canonical_match if connectivity_match else False
    verdict = "CLOSED" if canonical_match else ("STEREO_MISMATCH" if connectivity_match else "CONSTITUTION_MISMATCH")
    out.update({
        "closed": canonical_match, "verdict": verdict,
        "canonical_match": canonical_match, "connectivity_match": connectivity_match, "stereo_match": stereo_match,
        "candidate_canonical": cc, "target_canonical": tc,
        "candidate_connectivity": cn, "target_connectivity": tn,
        "candidate_formula": rdMolDescriptors.CalcMolFormula(cm) if rdMolDescriptors else None,
        "target_formula": rdMolDescriptors.CalcMolFormula(tm) if rdMolDescriptors else None,
        "stereo_differences": [] if stereo_match else [{
            "kind": "stereochemistry_mismatch" if connectivity_match else "constitution_mismatch",
            "candidate_chiral_centers": stereo_centers_c, "target_chiral_centers": stereo_centers_t,
            "candidate_stereo_bonds": stereo_bonds_c, "target_stereo_bonds": stereo_bonds_t,
            "hint": "canonical connectivity matches but isomeric SMILES differs; check R/S and E/Z assignments" if connectivity_match else "constitution differs before stereochemistry; check bond topology/substituents",
        }],
    })
    return out


def _p6_resolve_anchor_labels(units: Sequence[Mapping[str, Any]], labels: Sequence[Any], current_uid: str) -> tuple[list[dict[str, Any]], list[str]]:
    resolved: list[dict[str, Any]] = []
    problems: list[str] = []
    seen: set[str] = set()
    for lab in labels:
        u = _p6_anchor_lookup(units, lab, current_uid)
        if u is None:
            problems.append(f"ANCHOR_NOT_FOUND:{lab}")
            continue
        if u.get("structure_state") != "verified" or u.get("provenance_tier") != p6_graph.TIER_VERIFIED or p6_graph.is_legacy_cache_unit(u):
            problems.append(f"ANCHOR_NOT_VERIFIED_DRAWN:{lab}")
            continue
        if u["unit_uid"] in seen:
            continue
        seen.add(u["unit_uid"])
        resolved.append({"label": u.get("label"), "unit_uid": u["unit_uid"], "product_label": u.get("product_label"),
                         "smiles": u.get("product_smiles"), "tier": u.get("provenance_tier")})
    return resolved, problems


def _apply_structure_gap_p6(unit: dict[str, Any], payload: Mapping[str, Any], rnd: int) -> dict[str, Any]:
    res = _apply_structure_gap(unit, payload, rnd)
    unit["provenance_tier"] = p6_graph.TIER_UNRESOLVED
    recheck_actions = {"NOT_A_REACTION", "RETROSYNTHETIC_CARTOON", "MULTI_STEP", "NEEDS_UNIT_SPLIT", "NEEDS_ARROW_LEVEL_SPLIT", "UNIT_SPLIT", "NEEDS_ARROW_SPLIT", "MULTI_PRODUCT", "NO_SINGLE_PRODUCT"}
    if str(res.get("suggested_action") or "") in recheck_actions:
        unit["gap_codes"] = sorted(set(list(unit.get("gap_codes") or []) + ["NEEDS_TOPOLOGY_RECHECK"]))
    unit["derivation"] = dict(unit.get("derivation") or {})
    unit["derivation"].update({"status": "gap", "gap_suggested_action": res.get("suggested_action"), "gap_codes": unit.get("gap_codes") or [], "at": _utc_now()})
    return res


def _handle_structure_result(conn, meta, payload, task, units, state_dir, ws, *, p6c_si_index) -> tuple[dict[str, Any], list[str]]:
    paper = meta["paper_id"]
    warnings: list[str] = []
    label = str(payload.get("label") or task.get("label") or "").strip()
    unit = _find_unit(units, label) if label else None
    if unit is None:
        raise SkillError("UNKNOWN_LABEL", f"structure result label does not match any ledger unit: {label!r}")
    if task.get("unit_uid") and task["unit_uid"] != unit["unit_uid"]:
        raise SkillError("TASK_UNIT_MISMATCH", f"task {task['task_id']} targets unit {task.get('label')!r}, payload label is {label!r}")
    if task.get("label") and task["label"] != unit.get("label"):
        raise SkillError("TASK_UNIT_MISMATCH", f"task label {task.get('label')!r} != payload unit label {unit.get('label')!r}")
    try:
        rnd = int(payload.get("round_id", task.get("round_id")))
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "round_id must be an integer")
    limits = meta.get("limits") or DEFAULT_LIMITS
    if rnd > int(limits.get("max_macro_rounds", MAX_MACRO_ROUNDS)):
        raise SkillError("ROUND_LIMIT_EXCEEDED", f"round_id {rnd} exceeds max_macro_rounds={limits.get('max_macro_rounds')}")
    if rnd != int(task.get("round_id") or 1) or rnd != int(unit.get("round_id") or 1):
        raise SkillError("ROUND_MISMATCH", f"payload round_id {rnd} != task/unit round_id {task.get('round_id')}/{unit.get('round_id')}; use the round_id from the current task")
    if int(unit.get("repair_count") or 0) > int(limits.get("max_repair", MAX_REPAIR)):
        raise SkillError("REPAIR_LIMIT_EXCEEDED", f"unit {unit.get('label')} repair_count exceeds max_repair={limits.get('max_repair')}")
    if unit.get("status") in TERMINAL_STATUSES:
        raise SkillError("UNIT_TERMINAL", f"unit {unit.get('label')} is already {unit.get('status')}; no further structure commits")
    if unit.get("status") not in {"pending", "repair_pending", "awaiting_visual_review"}:
        raise SkillError("UNIT_NOT_PENDING_STRUCTURE", f"unit {unit.get('label')} status {unit.get('status')!r} does not accept a structure result")

    suggestion = str(payload.get("suggested_action") or payload.get("action") or "").strip().upper()
    gap_codes = [str(x).strip() for x in (payload.get("gap_codes") or []) if str(x).strip()]
    no_product = not str(payload.get("product_smiles", payload.get("smiles")) or "").strip()
    if no_product and (suggestion in GAP_ACTIONS or bool(gap_codes) or str(payload.get("status") or "").lower() in {"needs_review", "gap"}):
        gap_result = _apply_structure_gap_p6(unit, payload, rnd)
        return gap_result, []

    product_raw = payload.get("product_smiles", payload.get("smiles"))
    if not isinstance(product_raw, str) or not product_raw.strip():
        raise SkillError("PRODUCT_SMILES_REQUIRED", "product_smiles is required (canonical_smiles returned by verify-chem)")
    react_raw = payload.get("reactant_smiles", payload.get("reactants"))
    react_list = _normalise_reactants(react_raw)
    if not react_list:
        raise SkillError("REACTANT_SMILES_REQUIRED",
                         "reactant_smiles is required and non-empty: list every reactant (shared + per-row substrate) as tool-verified SMILES",
                         {"label": unit.get("label")})
    abbrev_specs = _abbrev_specs(payload.get("abbrev", payload.get("abbreviations")))
    ev_raw = payload.get("evidence_refs")
    ev = _normalise_evidence_checked(ev_raw, require_quote=True) if ev_raw not in (None, "", []) else list(unit.get("evidence") or [])
    if not ev:
        raise SkillError("EVIDENCE_REQUIRED", "at least one evidence_ref with doc_id, positive page and quote is required")
    try:
        product_ver = _verify_chem(product_raw, abbrev_specs)
    except SkillError as exc:
        raise SkillError(exc.code if exc.code in {"INVALID_SMILES", "UNKNOWN_ABBREV", "AMBIGUOUS_ABBREV", "BAD_ABBREV", "SANITIZE_FAILED", "UNSUPPORTED_DUMMY"} else "INVALID_SMILES",
                         f"product_smiles rejected by verify-chem: {exc.message}", {"label": unit.get("label"), "product_smiles": product_raw, **exc.detail})
    if not product_ver.get("valid") or product_ver.get("has_dummy") or not product_ver.get("canonical_smiles"):
        raise SkillError("INVALID_SMILES", "product_smiles is invalid or still contains dummy atoms after abbreviation expansion", {"label": unit.get("label")})
    canonical = str(product_ver["canonical_smiles"])
    canonical_reactants: list[str] = []
    for r in react_list:
        try:
            rv = _verify_chem(r, abbrev_specs)
        except SkillError as exc:
            raise SkillError("INVALID_SMILES", f"reactant_smiles rejected by verify-chem: {exc.message}", {"reactant": r, "label": unit.get("label")})
        if not rv.get("valid") or rv.get("has_dummy") or not rv.get("canonical_smiles"):
            raise SkillError("INVALID_SMILES", f"reactant_smiles is invalid or still has dummy atoms: {r!r}", {"reactant": r, "label": unit.get("label")})
        cl = str(rv["canonical_smiles"])
        if cl not in canonical_reactants:
            canonical_reactants.append(cl)
    atom_balance: dict[str, Any] = {}
    try:
        diff = _verify_chem(canonical, [], canonical_reactants)
        atom_balance = {"atom_diff": diff.get("atom_diff"), "atoms_balanced": diff.get("atoms_balanced")}
    except SkillError:
        atom_balance = {}

    try:
        outcome = p6_graph.normalize_outcome(payload.get("reaction_outcome") or unit.get("reaction_outcome"))
    except p6_graph.GraphValidationError as exc:
        raise SkillError(exc.code, exc.message, exc.detail)
    if outcome is None:
        raise SkillError("REACTION_OUTCOME_REQUIRED", "P6-C requires reaction_outcome for every structure result: formed|not_formed|trace|complex_mixture", {"label": unit.get("label")})
    unit["reaction_outcome"] = outcome or (unit.get("reaction_outcome") or "formed")

    sv_in = payload.get("step_verify")
    if not isinstance(sv_in, Mapping) or sv_in.get("passed") is not True:
        raise SkillError("STEP_VERIFY_REQUIRED",
                         "P6-C requires a successful step_verify result (all applicable layers passed) embedded in every structure payload",
                         {"label": unit.get("label")})
    layers_in = sv_in.get("layers") if isinstance(sv_in.get("layers"), Mapping) else {}
    if not layers_in:
        raise SkillError("STEP_VERIFY_LAYERS_REQUIRED", "step_verify must include non-empty layers", {"label": unit.get("label")})
    sv_bad = [k for k, v in layers_in.items() if isinstance(v, Mapping) and v.get("passed") is False]
    if sv_bad:
        raise SkillError("STEP_VERIFY_FAILED", f"step_verify reports failed layers: {sv_bad}", {"label": unit.get("label"), "failed_layers": sv_bad})

    tier_raw = payload.get("provenance_tier", payload.get("structure_tier"))
    if tier_raw in (None, ""):
        tier_raw = unit.get("provenance_hint") or (p6_graph.TIER_VERIFIED if unit.get("drawn_product", True) else p6_graph.TIER_SINGLE)
        warnings.append(f"PROVENANCE_TIER_DEFAULTED:{tier_raw}")
    try:
        tier = p6_graph.normalize_tier(tier_raw)
    except p6_graph.GraphValidationError as exc:
        raise SkillError(exc.code, exc.message, exc.detail)
    if tier == p6_graph.TIER_UNRESOLVED:
        raise SkillError("TIER_CONFLICT", "a structure payload with a product cannot be committed as UNRESOLVED_GAP; omit product_smiles and use suggested_action for a gap")
    deriv_in = payload.get("derivation") if isinstance(payload.get("derivation"), Mapping) else {}
    derivation = dict(unit.get("derivation") or {})
    derivation.update(dict(deriv_in))
    derivation.update({"tier": tier, "method": str(derivation.get("method") or ("drawn_visual_hrms" if tier == p6_graph.TIER_VERIFIED else "anchor_derivation")), "at": _utc_now()})
    anchor_labels = derivation.get("anchor_labels") or payload.get("anchor_labels") or []
    if isinstance(anchor_labels, (str, bytes)):
        anchor_labels = [anchor_labels]
    anchor_labels = [str(x).strip() for x in anchor_labels if str(x).strip()]
    anchors, anchor_problems = _p6_resolve_anchor_labels(units, anchor_labels, unit["unit_uid"])
    bridge_result: dict[str, Any] = {}
    compare_raw = payload.get("compare_image")
    compare = _resolve_asset(compare_raw, ws, state_dir)
    if compare_raw not in (None, "") and compare is None:
        raise SkillError("COMPARE_IMAGE_NOT_FOUND", f"compare_image not found: {compare_raw}")
    crop_raw = payload.get("crop_path") or unit.get("crop_path")
    crop = _resolve_asset(crop_raw, ws, state_dir) if crop_raw not in (None, "") else None
    if crop_raw not in (None, "") and crop is None:
        raise SkillError("CROP_IMAGE_NOT_FOUND", f"crop_path not found: {crop_raw}")
    inline_review = payload.get("visual_review") if isinstance(payload.get("visual_review"), Mapping) else None

    if tier == p6_graph.TIER_VERIFIED:
        if unit.get("drawn_product") is False:
            raise SkillError("TIER_REQUIRES_DRAWN_PRODUCT", "VERIFIED_DRAWN requires the product node to be drawn in the original scheme; use INFERRED_* for undrawn nodes")
        if not compare:
            raise SkillError("COMPARE_IMAGE_REQUIRED", "VERIFIED_DRAWN requires a Ketcher side-by-side compare_image (render-mol --renderer ketcher --compare-crop <crop>)")

        if not crop:
            raise SkillError("CROP_PATH_REQUIRED", "P6-C VERIFIED_DRAWN requires crop_path pointing to the high-resolution original-molecule crop under the isolated state tree", {"label": unit.get("label")})
        renderer = str(payload.get("compare_renderer") or "").strip().lower()
        if renderer != "ketcher" and "ketcher" not in compare.casefold():
            raise SkillError("KETCHER_COMPARE_REQUIRED", "P6-C VERIFIED_DRAWN requires a Ketcher compare image (render-mol --renderer ketcher)", {"label": unit.get("label")})
        if not inline_review or str(inline_review.get("verdict") or "").strip().upper() not in PASS_VERDICTS:
            raise SkillError("VISUAL_PASS_REQUIRED", "P6-C VERIFIED_DRAWN requires a recorded passing visual review (inline visual_review verdict MATCH) in the same commit", {"label": unit.get("label")})
        unit["visual_gate"] = {"crop_path": crop, "compare_image": compare,
                               "crop_sha256": hashlib.sha256(Path(crop).read_bytes()).hexdigest() if crop else None,
                               "compare_sha256": hashlib.sha256(Path(compare).read_bytes()).hexdigest() if compare else None,
                               "renderer": "ketcher", "visual_verdict": "MATCH", "review_source": "inline_structure_result"}
        unit["crop_path"] = crop
    elif tier == p6_graph.TIER_BRIDGED:
        if len(anchors) < 2:
            raise SkillError("BRIDGE_ANCHORS_REQUIRED", "INFERRED_BRIDGED requires >=2 distinct VERIFIED_DRAWN anchor labels resolving in this paper",
                             {"anchor_labels": anchor_labels, "anchor_problems": anchor_problems, "resolved": anchors})
        terminal = derivation.get("bridge_terminal_smiles") or payload.get("bridge_terminal_smiles")
        target_smiles = derivation.get("bridge_target_smiles") or payload.get("bridge_target_smiles")
        target_label = derivation.get("bridge_target_label")
        closure_ok = False
        closure_kind = None
        if terminal and target_smiles:
            bridge_result = _p6_bridge_check(str(terminal), str(target_smiles)); closure_kind = "terminal_vs_target"
            closure_ok = bool(bridge_result.get("closed"))
        if not closure_ok:
            if target_smiles:
                bridge_result = _p6_bridge_check(canonical, str(target_smiles)); closure_kind = "candidate_vs_target_smiles"
                closure_ok = bool(bridge_result.get("closed"))
            elif target_label:
                tu = _p6_anchor_lookup(units, target_label, unit["unit_uid"])
                if tu is None or tu.get("structure_state") != "verified" or tu.get("provenance_tier") != p6_graph.TIER_VERIFIED:
                    raise SkillError("BRIDGE_TARGET_NOT_VERIFIED", f"bridge_target_label {target_label!r} is not a VERIFIED_DRAWN anchor unit")
                target_smiles = tu.get("product_smiles")
                bridge_result = _p6_bridge_check(canonical, str(target_smiles)); closure_kind = "candidate_vs_target_label"
                closure_ok = bool(bridge_result.get("closed"))
            else:
                raise SkillError("BRIDGE_TARGET_REQUIRED", "INFERRED_BRIDGED requires bridge_target_smiles or bridge_target_label, or bridge_terminal_smiles + bridge_target_smiles")
        if not closure_ok:
            raise SkillError("BRIDGE_NOT_CLOSED", f"bridge-check failed ({bridge_result.get('verdict') or 'NOT_CLOSED'}): predicted structure does not match target anchor with full stereochemistry",
                             {"bridge_check": bridge_result, "closure_kind": closure_kind})
        bridge_result["closure_kind"] = closure_kind
        derivation["bridge_check"] = bridge_result
        derivation["bridge_target_smiles"] = target_smiles
    elif tier == p6_graph.TIER_SINGLE:
        if len(anchors) < 1:
            raise SkillError("ANCHOR_REQUIRED", "INFERRED_SINGLE requires >=1 VERIFIED_DRAWN anchor label resolving in this paper",
                             {"anchor_labels": anchor_labels, "anchor_problems": anchor_problems})
        if not str(derivation.get("rationale") or payload.get("rationale") or "").strip():
            raise SkillError("DERIVATION_RATIONALE_REQUIRED", "INFERRED_SINGLE requires derivation.rationale (chemical logic) for later sampling")
    derivation["anchor_labels"] = anchor_labels
    derivation["anchors"] = anchors
    derivation["anchor_problems"] = anchor_problems
    derivation["atom_balance"] = atom_balance
    if derivation.get("steps") in (None, "", []):
        derivation["steps"] = [{"step_index": int(unit.get("step_index") or 1), "conditions": unit.get("conditions") or {}}]
    if not str(derivation.get("rationale") or "").strip():
        derivation["rationale"] = str(payload.get("notes") or payload.get("rationale") or "")
    now = _utc_now()
    route = str(payload.get("route_used") or payload.get("route") or payload.get("structure_source") or "").strip().lower()
    if "opsin" in route:
        struct_source = "opsin+verify-chem"
    elif "anchor" in route or "bridge" in route or "infer" in route:
        struct_source = route if "+verify-chem" in route else route + "+verify-chem"
    elif "template" in route:
        struct_source = "template-graft+verify-chem"
    elif "ocsr" in route:
        struct_source = "ocsr+verify-chem"
    elif route:
        struct_source = route if "+verify-chem" in route else route + "+verify-chem"
    else:
        struct_source = "p6-native+verify-chem"
    unit["product_smiles"] = canonical
    unit["reactant_smiles"] = canonical_reactants
    unit["reactant_source"] = str(payload.get("reactant_source") or "dsh-subagent+verify-chem")
    unit["formula"] = product_ver.get("formula")
    unit["exact_mass"] = product_ver.get("exact_mass")
    unit["structure_state"] = "verified"
    unit["route_used"] = route or None
    unit["structure_source"] = struct_source
    unit["compare_image"] = compare
    unit["refresh_required"] = False
    unit["legacy_cache"] = False
    unit["provenance_tier"] = tier
    unit["derivation"] = derivation
    unit["bridge_check"] = bridge_result
    unit["anchor_labels"] = anchor_labels
    unit["structure_origin"] = "p6_fresh"
    sv_store = dict(payload.get("step_verify") or {}) if isinstance(payload.get("step_verify"), Mapping) else {}
    sa_store = dict(payload.get("stereo_audit") or {}) if isinstance(payload.get("stereo_audit"), Mapping) else {}
    if not sa_store and isinstance(sv_store.get("stereo_audit"), Mapping):
        sa_store = dict(sv_store.get("stereo_audit"))
    if not sa_store and isinstance((sv_store.get("layers") or {}).get("stereo_audit"), Mapping):
        sa_store = dict((sv_store.get("layers") or {}).get("stereo_audit"))
    unit["step_verify"] = sv_store
    unit["stereo_audit"] = sa_store
    unit["stereo_flag"] = bool(payload.get("stereo_flag") or sv_store.get("stereo_flag") or sa_store.get("stereo_flag"))
    unit["verification"] = {"verify_chem": {"valid": True, "canonical_smiles": canonical, "formula": product_ver.get("formula")},
                            "atom_balance": atom_balance,
                            "anchor_resolution": {"resolved": anchors, "problems": anchor_problems}}
    for e in ev:
        if not any(x.get("doc_id") == e["doc_id"] and x.get("page") == e["page"] and _norm_quote(x.get("quote")) == _norm_quote(e.get("quote")) for x in unit.get("evidence") or []):
            unit.setdefault("evidence", []).append(e)

    try:

        idx = p6c_si_index.load_hrms_index(state_dir) or p6c_si_index.save_hrms_index(meta, state_dir)
        lut = p6c_si_index.lookup_by_formula(idx, str(product_ver.get("formula") or ""))
        if lut.get("backing"):
            unit["intermediate_hrms_backing"] = [dict(r) for r in (lut.get("records") or [])[:5]]
            unit["si_formula_lookup"] = {"formula": product_ver.get("formula"), "count": lut.get("count"), "unique": lut.get("unique")}
        p6c_si_index.bind_hrms_targets_to_units(meta, [unit], state_dir, force=False)
    except Exception:
        pass
    hrms_outcome = _check_unit_hrms(unit, meta)
    if hrms_outcome is None:
        unit["hrms_state"] = "missing"; unit["hrms_status"] = None
    hyp = {"hypothesis_id": "hyp-" + _sha_text(f"{unit['unit_uid']}|{canonical}|{rnd}|{now}")[:16],
           "smiles": canonical, "candidate_smiles": canonical, "reactant_smiles": list(canonical_reactants), "role": "product",
           "origin": f"p6_{route or 'subagent'}_verify_chem", "round_id": rnd, "provenance_tier": tier,
           "repair_count": int(unit.get("repair_count") or 0), "structure_source": struct_source, "route_used": route or None,
           "formula": product_ver.get("formula"), "exact_mass": product_ver.get("exact_mass"),
           "hrms_status": unit.get("hrms_status"), "hrms_result": dict(unit.get("hrms_result") or {}),
           "compare_image": compare, "evidence_refs": ev, "atom_balance": atom_balance,
           "derivation": derivation, "created_at": now}
    inline_failed = False; inline_suggestion = "NONE"; inline_hint = None
    if inline_review is not None:
        verdict = str(inline_review.get("verdict") or "").strip().upper()
        if verdict in PASS_VERDICTS:
            unit["visual_state"] = "verified"
            unit["visual_review"] = {"verdict": "MATCH", "issues": list(inline_review.get("issues") or []),
                                     "notes": inline_review.get("notes"), "source": "inline_structure_result", "round_id": rnd}
        elif verdict in FAIL_VERDICTS:
            inline_failed = True
            unit["visual_state"] = "conflict"
            unit["visual_review"] = {"verdict": "MISMATCH", "issues": list(inline_review.get("issues") or []),
                                     "notes": inline_review.get("notes"), "source": "inline_structure_result", "round_id": rnd}
            inline_suggestion = str(inline_review.get("suggested_action") or "REPAIR_STRUCTURE").upper()
            inline_hint = inline_review.get("recrop_bbox_pdf_points") or inline_review.get("bbox")
        else:
            raise SkillError("INVALID_VERDICT", f"inline visual_review verdict must be MATCH or MISMATCH, got {verdict!r}")
    if inline_failed:
        hyp["status"] = "needs_review"; hyp["review_reason"] = "VISUAL_MISMATCH"
        unit["hypotheses"].append(hyp)
        unit["repair_history"].append({"round_id": rnd, "repair_count": int(unit.get("repair_count") or 0),
                                       "reason": "INLINE_VISUAL_MISMATCH", "issues": list((unit.get("visual_review") or {}).get("issues") or []),
                                       "candidate_smiles": canonical, "compare_image": compare,
                                       "hrms_status": unit.get("hrms_status"), "suggested_action": inline_suggestion, "at": now})
        _register_failure(unit, meta, "VISUAL_MISMATCH", suggested_action=inline_suggestion, recrop_hint=inline_hint)
        return {"label": unit.get("label"), "canonical_smiles": canonical, "provenance_tier": tier,
                "compare_image": compare, "visual_verdict": "MISMATCH", "status": unit.get("status"),
                "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"), "warnings": warnings}, warnings
    if hrms_outcome == "mismatch":
        hyp["status"] = "needs_review"; hyp["review_reason"] = "HRMS_MISMATCH"
        unit["hypotheses"].append(hyp)
        unit["hrms_state"] = "conflict"
        unit["visual_state"] = "missing" if tier == p6_graph.TIER_VERIFIED else "not_applicable"
        _register_failure(unit, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
        warnings.append("HRMS_MISMATCH_RETAINED")
        return {"label": unit.get("label"), "canonical_smiles": canonical, "provenance_tier": tier,
                "hrms_status": unit.get("hrms_status"), "hrms_result": unit.get("hrms_result"),
                "hrms_formula_delta": (unit.get("hrms_result") or {}).get("formula_delta"),
                "compare_image": compare, "status": unit.get("status"), "repair_count": unit.get("repair_count"),
                "round_id": unit.get("round_id"), "stop_reason": unit.get("stop_reason"), "warnings": warnings}, warnings
    hyp["status"] = "verified" if hrms_outcome == "match" else "structure_verified"
    unit["hypotheses"].append(hyp)
    if tier == p6_graph.TIER_VERIFIED:
        if inline_review is not None and unit.get("visual_state") == "verified":
            _finalize_unit(unit, meta)
        else:
            unit["visual_state"] = "missing"; unit["visual_review"] = {}
            unit["status"] = "awaiting_visual_review"; unit["stop_reason"] = "awaiting_visual_review"
            unit["pending_action"] = None; unit["review_packet"] = None
    elif tier == p6_graph.TIER_BRIDGED:
        unit["visual_state"] = "not_applicable"
        unit["visual_review"] = {"verdict": "NOT_APPLICABLE", "reason": "undrawn structure closed by deterministic bridge-check",
                                 "bridge_check": bridge_result, "source": "p6_bridge"}
        _finalize_unit(unit, meta)
    else:
        unit["visual_state"] = "not_applicable"
        unit["visual_review"] = {"verdict": "NOT_APPLICABLE", "reason": "single-anchor inference pending blind sampling"}
        unit["status"] = "needs_review"; unit["stop_reason"] = "INFERRED_SINGLE_PENDING_SAMPLING"
        unit["pending_action"] = None; unit["refresh_required"] = False
        unit["review_packet"] = {
            "schema": "chemex.p6-inferred-single.v1", "kind": "inferred_single",
            "label": unit.get("label"), "status": "needs_review", "reason": "INFERRED_SINGLE_PENDING_SAMPLING",
            "provenance_tier": tier, "candidate_smiles": canonical, "reactant_smiles": list(canonical_reactants),
            "derivation": derivation, "bridge_check": {}, "anchor_labels": anchor_labels,
            "formula": unit.get("formula"), "hrms_status": unit.get("hrms_status"), "hrms_result": dict(unit.get("hrms_result") or {}),
            "compare_image": compare, "crop_path": unit.get("crop_path"), "page": unit.get("page"), "doc_id": unit.get("doc_id"),
            "evidence_refs": ev, "can_be_auto_accepted": False,
            "questions": ["Single-anchor inferred structure: confirm against the route/SI or reject before any downstream use.",
                          "Marked yellow and excluded from the P6 90% accuracy numerator."],
            "at": now,
        }
    warnings_out = list(warnings)
    return {"label": unit.get("label"), "canonical_smiles": canonical, "product_smiles": canonical,
            "reactant_smiles": canonical_reactants, "formula": product_ver.get("formula"),
            "provenance_tier": tier, "derivation": derivation, "bridge_check": bridge_result,
            "hrms_status": unit.get("hrms_status"), "hrms_result": unit.get("hrms_result"),
            "compare_image": compare, "status": unit.get("status"), "repair_count": unit.get("repair_count"),
            "round_id": unit.get("round_id"), "warnings": warnings_out}, warnings_out


# ---- agent2_structure_result ----


def _handle_visual_review(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    label = str(payload.get("label") or task.get("label") or "").strip()
    unit = _find_unit(units, label) if label else None
    if unit is None:
        raise SkillError("UNKNOWN_LABEL", f"visual review label does not match any unit: {label!r}")
    if task.get("unit_uid") and task["unit_uid"] != unit["unit_uid"]:
        raise SkillError("TASK_UNIT_MISMATCH", f"task targets {task.get('label')!r}, payload label is {label!r}")
    rnd_raw = payload.get("round_id", task.get("round_id"))
    try:
        rnd = int(rnd_raw)
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "round_id must be an integer")
    if rnd > int((meta.get("limits") or DEFAULT_LIMITS).get("max_macro_rounds", MAX_MACRO_ROUNDS)):
        raise SkillError("ROUND_LIMIT_EXCEEDED", f"round_id {rnd} exceeds max_macro_rounds")
    if rnd != int(task.get("round_id") or 1) or rnd != int(unit.get("round_id") or 1):
        raise SkillError("ROUND_MISMATCH", f"payload round_id {rnd} != task/unit round_id {task.get('round_id')}/{unit.get('round_id')}")
    verdict_raw = payload.get("verdict")
    if not isinstance(verdict_raw, str) or verdict_raw.strip().upper() not in (PASS_VERDICTS | FAIL_VERDICTS):
        raise SkillError("INVALID_VERDICT", "verdict must be MATCH or MISMATCH")
    verdict = "MATCH" if verdict_raw.strip().upper() in PASS_VERDICTS else "MISMATCH"
    issues = [str(x) for x in (payload.get("issues") or []) if str(x).strip()]
    suggested = str(payload.get("suggested_action") or "").strip().upper()
    if suggested in {"", "NONE", "NO_ACTION"}:
        suggested = "NONE"
    hint_raw = payload.get("recrop_bbox_pdf_points") or payload.get("bbox") or payload.get("recrop_bbox")
    hint = _norm_bbox(hint_raw) if hint_raw is not None else None
    if hint_raw is not None and hint is None:
        raise SkillError("BAD_BBOX", "recrop_bbox_pdf_points must be four PDF-point numbers [x0,y0,x1,y1]")
    if unit.get("status") != "awaiting_visual_review":
        raise SkillError("UNIT_NOT_AWAITING_VISUAL", f"unit {unit.get('label')} is {unit.get('status')!r}, not awaiting_visual_review")
    if not unit.get("compare_image"):
        raise SkillError("COMPARE_IMAGE_MISSING", "unit has no compare_image to review")
    now = _utc_now()
    review = {"verdict": verdict, "issues": issues, "notes": payload.get("notes"),
              "suggested_action": suggested, "recrop_bbox_pdf_points": hint,
              "compare_image": unit.get("compare_image"), "reviewer": SUBAGENTS["agent2_visual_review"],
              "round_id": rnd, "reviewed_at": now}
    unit["visual_review"] = review
    if verdict == "MATCH":
        unit["visual_state"] = "verified"
        _finalize_unit(unit, meta)
        result = {"label": unit.get("label"), "verdict": "MATCH", "status": unit.get("status"),
                  "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id")}
        return result, warnings
    unit["visual_state"] = "conflict"
    if not issues:
        issues = ["visual_mismatch"]
    action = suggested if suggested in {"RECROP", "REPAIR_STRUCTURE"} else "REPAIR_STRUCTURE"
    _register_failure(unit, meta, "VISUAL_MISMATCH", suggested_action=action, recrop_hint=hint)
    result = {"label": unit.get("label"), "verdict": "MISMATCH", "issues": issues, "suggested_action": action,
              "status": unit.get("status"), "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"),
              "stop_reason": unit.get("stop_reason")}
    return result, warnings


# ---- recrop_result ----
def _handle_recrop_result(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    label = str(payload.get("label") or task.get("label") or "").strip()
    unit = _find_unit(units, label) if label else None
    if unit is None:
        raise SkillError("UNKNOWN_LABEL", f"recrop label does not match any unit: {label!r}")
    if task.get("unit_uid") and task["unit_uid"] != unit["unit_uid"]:
        raise SkillError("TASK_UNIT_MISMATCH", f"task targets {task.get('label')!r}, payload label is {label!r}")
    rnd_raw = payload.get("round_id", task.get("round_id"))
    try:
        rnd = int(rnd_raw)
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "round_id must be an integer")
    if rnd > int((meta.get("limits") or DEFAULT_LIMITS).get("max_macro_rounds", MAX_MACRO_ROUNDS)):
        raise SkillError("ROUND_LIMIT_EXCEEDED", f"round_id {rnd} exceeds max_macro_rounds")
    if rnd != int(task.get("round_id") or 1) or rnd != int(unit.get("round_id") or 1):
        raise SkillError("ROUND_MISMATCH", f"payload round_id {rnd} != task/unit round_id {task.get('round_id')}/{unit.get('round_id')}")
    bbox_raw = payload.get("bbox_pdf_points") or payload.get("bbox") or payload.get("recrop_bbox_pdf_points")
    bbox = _norm_bbox(bbox_raw) if bbox_raw is not None else None
    if bbox_raw is not None and bbox is None:
        raise SkillError("BAD_BBOX", "bbox_pdf_points must be four PDF-point numbers [x0,y0,x1,y1]")
    crop_raw = payload.get("crop_path")
    crop_existing = _resolve_asset(crop_raw, ws, state_dir) if crop_raw not in (None, "") else None
    if crop_raw not in (None, "") and crop_existing is None:
        raise SkillError("CROP_NOT_FOUND", f"recrop crop_path not found: {crop_raw}")
    if bbox is None and crop_existing is None:
        raise SkillError("RECROP_BBOX_REQUIRED", "recrop_result requires bbox_pdf_points (or an existing crop_path)")
    try:
        zoom = float(payload.get("zoom") or 4.5)
    except (TypeError, ValueError):
        raise SkillError("INVALID_PAYLOAD", "zoom must be a number > 0")
    if not math.isfinite(zoom) or zoom <= 0 or zoom > 12:
        raise SkillError("INVALID_PAYLOAD", "zoom must be between 0 and 12")
    doc = next((d for d in (meta.get("documents") or []) if d.get("doc_id") == unit.get("doc_id")), None)
    pdf = (doc or {}).get("pdf_path")
    page = unit.get("page")
    new_crop: str | None = None
    if bbox is not None and pdf and page:
        out = state_dir / "crops" / f"{_slug(unit.get('label') or unit['unit_uid'])}_recrop_r{rnd}.png"
        try:
            new_crop = _render_crop_png(pdf, int(page), bbox, out, zoom=zoom, padding=2.0)
        except Exception as exc:
            raise SkillError("RECROP_RENDER_FAILED", f"render-crop failed for {unit.get('label')} page {page}: {type(exc).__name__}: {exc}")
    if new_crop is None and crop_existing is not None:
        new_crop = crop_existing
    if new_crop is None:
        raise SkillError("RECROP_RENDER_FAILED", "could not render recrop and no existing crop_path was supplied")
    now = _utc_now()
    previous = unit.get("crop_path")
    hist = list(unit.get("recrop_history") or [])
    hist.append({"round_id": rnd, "repair_count": int(unit.get("repair_count") or 0), "bbox_pdf_points": bbox,
                 "crop_path": new_crop, "previous_crop_path": previous, "page": page, "doc_id": unit.get("doc_id"),
                 "zoom": zoom, "reason": payload.get("reason") or "", "task_id": task.get("task_id"), "at": now})
    unit["recrop_history"] = hist
    unit["crop_path"] = new_crop
    if bbox is not None:
        unit["crop_bbox_pdf_points"] = bbox
    unit["pending_action"] = None
    if unit.get("status") in {"repair_pending", "pending"}:
        unit["status"] = "repair_pending"
        unit["stop_reason"] = "repair:recropped"
    result = {"label": unit.get("label"), "crop_path": new_crop, "previous_crop_path": previous,
              "bbox_pdf_points": bbox, "round_id": rnd, "repair_count": int(unit.get("repair_count") or 0),
              "status": unit.get("status"), "recrop_history_len": len(hist)}
    return result, warnings
