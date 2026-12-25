from __future__ import annotations
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from chemex.engine.diagnostics import (
    LIGHTS,
    NEGATIVE_OUTCOMES,
    SCHEMA,
    UNITS_SCHEMA,
    _as_int,
    _bridge_info,
    _budget_exhausted,
    _dedupe,
    _gate,
    _graph_exclusion,
    _hrms_info,
    _illegal_reasons,
    _is_legacy_unit,
    _norm_tier,
    _norm_token,
    _normalise_outcome,
    _result,
    _step_verify_info,
    _stereo_info,
    _truthy,
    _unit_gap_evidence,
    _visual_info,
)


def classify_unit(unit: Mapping[str, Any], meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Classify one P6 unit as GREEN / YELLOW / RED with machine-readable reasons.

    Pure function: the unit and meta mappings are never mutated.  Priority is
    RED > YELLOW > GREEN.  Negative reaction outcomes (not_formed / trace /
    complex_mixture) are never positive and never GREEN.  A live recomputation
    always wins over a stale persisted triage_light (which is only echoed in
    persisted_triage_light).
    """
    meta_map: Mapping[str, Any] = meta if isinstance(meta, Mapping) else {}
    if not isinstance(unit, Mapping):
        return {
            "schema": SCHEMA, "light": "RED", "triage": "RED", "color": "RED",
            "reasons": ["illegal_structure:unit_not_mapping"], "unit_uid": None, "label": None,
            "positive": False, "forward": False, "reaction_outcome": None,
            "outcome_defaulted": False, "provenance_tier": None, "verification_strength": None,
            "step_verify_present": False, "step_verify_passed": None, "step_verify_failures": [],
            "hrms_verdict": None, "hrms_match": False, "hrms_mismatch": False,
            "hrms_formula_mismatch": False, "hrms_target_present": False,
            "visual_ok": False, "visual_conflict": False, "stereo_flag": False,
            "stereo_audit_done": False, "stereo_warning_entries": [],
            "bridge_closed": None, "bridge_resolved": None, "legacy_cache_reused": False,
            "excluded": None, "persisted_triage_light": None, "persisted_light_matches": None,
        }

    outcome, outcome_defaulted = _normalise_outcome(unit)
    tier = _norm_tier(unit.get("provenance_tier", unit.get("tier", unit.get("structure_tier"))))
    sv = _step_verify_info(unit)
    stereo = _stereo_info(unit, sv)
    hrms = _hrms_info(unit, meta_map)
    visual = _visual_info(unit)
    bridge = _bridge_info(unit)
    illegal = _illegal_reasons(unit, sv, tier)
    legacy = _is_legacy_unit(unit)
    exclusion = _graph_exclusion(unit, meta_map)
    positive = bool(outcome == "formed" and exclusion is None)

    red: list[str] = []
    yellow: list[str] = []
    green: list[str] = []

    if illegal:
        red.extend("illegal_structure:" + reason for reason in illegal)
    if legacy:
        red.append("legacy_cache_reused")
    if visual["conflict"]:
        red.append("visual_mismatch")
    if hrms["mismatch"]:
        red.append("hrms_formula_mismatch" if hrms["formula_mismatch"] else "hrms_mismatch")
        red.extend("hrms:" + r for r in hrms["reasons"])
    elif hrms.get("author_si_formula_typo"):
        yellow.append("hrms_author_si_formula_typo")
    elif hrms.get("marginal_mass"):
        yellow.append("hrms_marginal_mass")

    if stereo["stereo_flag"]:
        yellow.append("stereo_flag")
    if not stereo["audit_done"]:
        yellow.append("stereo_audit_missing")
    if stereo["has_warning"]:
        yellow.append("stereo_warning")

    def _common_kwargs() -> dict[str, Any]:
        return {
            "outcome": outcome, "outcome_defaulted": outcome_defaulted, "positive": positive,
            "tier": tier, "exclusion": exclusion, "sv": sv, "stereo": stereo, "hrms": hrms,
            "visual": visual, "bridge": bridge, "legacy": legacy,
        }

    # Negative outcomes are non-positive examples: never GREEN, and their
    # missing product / UNRESOLVED_GAP tier is not a red gap.
    if outcome in NEGATIVE_OUTCOMES:
        yellow.insert(0, "negative_outcome:" + outcome)
        light = "RED" if red else "YELLOW"
        return _result(unit, light, red + yellow if red else yellow, **_common_kwargs())
    if outcome != "formed":
        yellow.insert(0, "outcome_unknown:" + str(outcome))
        if tier == "UNRESOLVED_GAP" or _unit_gap_evidence(unit):
            red.append("unresolved_gap")
        return _result(unit, "RED" if red else "YELLOW", red + yellow if red else yellow, **_common_kwargs())

    # Formed / positive-outcome units.
    if tier == "UNRESOLVED_GAP":
        red.append("unresolved_gap")
    elif tier is None:
        yellow.append("tier_missing")
    elif tier not in {"VERIFIED_DRAWN", "INFERRED_BRIDGED", "INFERRED_SINGLE"}:
        if _unit_gap_evidence(unit):
            red.append("unresolved_gap")
        else:
            yellow.append("tier_unknown:" + str(tier))
    if _unit_gap_evidence(unit) and not any(r.startswith("unresolved_gap") for r in red):
        red.append("unresolved_gap")

    if tier == "INFERRED_SINGLE":
        yellow.append("inferred_single")
    elif tier == "VERIFIED_DRAWN":
        if not visual["ok"] and not visual["conflict"]:
            yellow.append("visual_unverified")
        if not hrms["match"] and not hrms["mismatch"]:
            if hrms["verdict"] == "pending":
                yellow.append("hrms_pending")
            elif hrms["strength"] == "visual_only":
                yellow.append("visual_only")
                yellow.append("hrms_missing")
            else:
                yellow.append("hrms_missing")
    elif tier == "INFERRED_BRIDGED":
        if bridge["invalid"]:
            red.append("illegal_structure:bridge_check_invalid")
        elif not bridge["closed"]:
            if bridge["resolved"]:
                yellow.append("bridge_not_closed_resolved")
            else:
                red.append("bridge_not_closed")
        if hrms["mismatch"]:
            pass  # already RED from global mismatch detection
        elif hrms["match"]:
            pass
        elif hrms["target"] or hrms["verdict"] == "pending":
            yellow.append("hrms_pending")
        elif hrms["backing"]["present"]:
            if hrms["backing"]["mismatch"]:
                red.append("hrms_mismatch")
            elif hrms["backing"]["match"]:
                pass
            else:
                yellow.append("hrms_pending")

    # Step-wise verification (every drawn single step / inferred intermediate).
    if sv["passed"] is True:
        pass
    elif sv["passed"] is False:
        if _budget_exhausted(unit, meta_map, sv):
            red.append("step_verify_failed_budget_exhausted")
        else:
            yellow.append("step_verify_failed_repairable")
    else:
        yellow.append("step_verify_missing" if not sv["present"] else "step_verify_unknown")

    if exclusion is not None:
        yellow.append("graph_excluded:" + exclusion)

    if red:
        return _result(unit, "RED", red + yellow, **_common_kwargs())
    if yellow:
        return _result(unit, "YELLOW", yellow, **_common_kwargs())

    if tier == "VERIFIED_DRAWN":
        green.append("green_verified_drawn")
    elif tier == "INFERRED_BRIDGED":
        green.append("green_inferred_bridged")
    else:
        green.append("green")
    return _result(unit, "GREEN", green, **_common_kwargs())


def classify_units(units: Sequence[Any] | None, meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Classify a list of units and return per-light totals plus per-unit results."""
    warnings: list[str] = []
    if units is None:
        items_raw: list[Any] = []
    elif isinstance(units, Mapping):
        warnings.append("units_not_a_list")
        items_raw = list(units.values())
    elif isinstance(units, (list, tuple)):
        items_raw = list(units)
    else:
        warnings.append("units_not_a_list")
        items_raw = []
    lights = {light: 0 for light in LIGHTS}
    by_light: dict[str, list[Any]] = {light: [] for light in LIGHTS}
    items: list[dict[str, Any]] = []
    for index, unit in enumerate(items_raw):
        item = dict(classify_unit(unit, meta))
        item["index"] = index
        light = item["light"]
        lights[light] += 1
        by_light[light].append(item.get("unit_uid") or item.get("label") or f"#{index}")
        items.append(item)
    return {
        "schema": UNITS_SCHEMA,
        "total": len(items),
        "lights": lights,
        "by_light": by_light,
        "green": lights["GREEN"],
        "yellow": lights["YELLOW"],
        "red": lights["RED"],
        "positive_units": sum(1 for it in items if it.get("positive")),
        "forward_units": sum(1 for it in items if it.get("forward")),
        "units": items,
        "warnings": _dedupe(warnings),
    }


# ---------------------------------------------------------------------------
# State loading (read-only)
# ---------------------------------------------------------------------------


def _load_state_docs(state_dirs: Any) -> tuple[list[dict[str, Any]], list[str], list[str], list[str]]:
    """Return (papers, state_dirs, missing_roots, warnings); never writes."""
    warnings: list[str] = []
    if _gate is not None:
        dirs, missing_roots, discovery_warnings = _gate.discover_state_dirs(state_dirs)
        warnings.extend(discovery_warnings)
        papers: list[dict[str, Any]] = []
        for state_dir in dirs:
            loaded, source, load_warnings = _gate._load_state_dir(state_dir)
            warnings.extend(load_warnings)
            for state in loaded:
                if not isinstance(state, Mapping):
                    continue
                raw_units = state.get("units")
                units = [u for u in raw_units if isinstance(u, Mapping)] if isinstance(raw_units, list) else []
                meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
                counts = state.get("counts") if isinstance(state.get("counts"), Mapping) else {}
                paper_id = state.get("paper_id") or meta.get("paper_id") or Path(state_dir).name
                papers.append({
                    "paper_id": str(paper_id),
                    "state_dir": str(state_dir),
                    "state_source": source,
                    "state": dict(state),
                    "units": units,
                    "meta": dict(meta),
                    "counts": dict(counts),
                })
        return papers, [str(d) for d in dirs], list(missing_roots), _dedupe(warnings)
    # Minimal fallback loader if p6_gate cannot be imported.
    raw_paths = []
    if isinstance(state_dirs, (str, Path)):
        raw_paths = [Path(state_dirs)]
    elif isinstance(state_dirs, (list, tuple)):
        raw_paths = [Path(p) for p in state_dirs]
    dirs: list[Path] = []
    missing_roots: list[str] = []
    for path in raw_paths:
        if not path.exists():
            missing_roots.append(str(path))
            warnings.append(f"state_root_missing:{path}")
            continue
        if path.is_file():
            dirs.append(path.parent)
        elif (path / "state.json").is_file() or (path / "state.sqlite3").is_file():
            dirs.append(path)
        else:
            for child in sorted(path.iterdir(), key=lambda p: p.name.lower()):
                if child.is_dir() and ((child / "state.json").is_file() or (child / "state.sqlite3").is_file()):
                    dirs.append(child)
    papers = []
    for d in dirs:
        if (d / "state.json").is_file():
            try:
                state = json.loads((d / "state.json").read_text(encoding="utf-8-sig"))
            except Exception as exc:
                warnings.append(f"state_json_unreadable:{d}:{type(exc).__name__}")
                continue
            units = state.get("units") if isinstance(state.get("units"), list) else []
            meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
            papers.append({"paper_id": str(state.get("paper_id") or meta.get("paper_id") or d.name),
                           "state_dir": str(d), "state_source": "state.json", "state": state,
                           "units": [u for u in units if isinstance(u, Mapping)], "meta": dict(meta),
                           "counts": dict(state.get("counts") or {})})
        elif (d / "state.sqlite3").is_file():
            papers.append({"paper_id": d.name, "state_dir": str(d), "state_source": "state.sqlite3",
                           "state": {}, "units": [], "meta": {}, "counts": {},
                           "warnings": ["state_sqlite_fallback_requires_p6_gate"]})
    return papers, [str(d) for d in dirs], missing_roots, _dedupe(warnings)


def _paper_has_si(meta: Mapping[str, Any], state: Mapping[str, Any] | None = None) -> bool:
    state = state if isinstance(state, Mapping) else {}
    docs = meta.get("documents")
    if docs is None:
        docs = state.get("documents")
    if isinstance(docs, (list, tuple)):
        for doc in docs:
            if not isinstance(doc, Mapping):
                continue
            dtype = _norm_token(doc.get("doc_type") or doc.get("type") or doc.get("kind"))
            if dtype in {"si", "supporting_information", "supplementary", "supplement"}:
                return True
            if _truthy(doc.get("is_si")) or _truthy(doc.get("has_si")) or _truthy(doc.get("si")):
                return True
    if _truthy(meta.get("has_si")) or _truthy(state.get("has_si")):
        return True
    if docs is None:
        for key in ("si_index", "si_paths", "si_text_paths", "si_pdf", "si_documents", "si_files"):
            if _truthy(meta.get(key)):
                return True
    return False


def _unit_via_shortcut(unit: Mapping[str, Any]) -> bool:
    via = unit.get("via_node_ids")
    if isinstance(via, (list, tuple)) and any(str(v).strip() for v in via):
        return True
    if isinstance(via, str) and via.strip():
        return True
    deriv = unit.get("derivation") if isinstance(unit.get("derivation"), Mapping) else {}
    skipped = _as_int(deriv.get("skipped_steps"))
    if skipped is not None and skipped > 0:
        return True
    skipped_alt = _as_int(unit.get("skipped_steps"))
    if skipped_alt is not None and skipped_alt > 0:
        return True
    for key in ("via_shortcut", "uses_shortcut", "shortcut"):
        if _truthy(unit.get(key)):
            return True
    return False
