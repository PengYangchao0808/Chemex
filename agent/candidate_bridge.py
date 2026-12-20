"""Idempotent ReactionUnit → isolated structure_candidates bridge for P0/P1.

Writes only `structure_candidates` in the caller's isolated DB.  Production
reaction/review tables are never touched; all new metadata lives in the
existing `mapping_json` column as JSON.
"""
from __future__ import annotations

from typing import Any, Mapping
import hashlib
import json
import sqlite3

from .state import ReactionUnit, canonical_json, digest_of, to_jsonable
from .. import candidates as candidate_store


CANDIDATE_PROVIDER = "chemex-agent-p0p1"
SCHEMA = "chemex.agent.candidate.v1"


def candidate_id_for(unit: ReactionUnit) -> str:
    return "CAND-" + hashlib.sha256(("chemex-agent-p0p1|" + unit.unit_uid).encode("utf-8")).hexdigest()[:16]


def reaction_id_for(unit: ReactionUnit) -> str:
    ctx = unit.context or {}
    legacy = ctx.get("legacy_reaction_id") or ctx.get("reaction_id")
    if legacy:
        return str(legacy)
    return f"EVAL-{unit.paper_id}-{unit.unit_uid[:12]}"


def _slot_value(unit: ReactionUnit, name: str, default: Any = None) -> Any:
    s = unit.slots.get(name)
    return s.value if s is not None and s.value is not None else default


def _slot_list(unit: ReactionUnit, name: str) -> list[str]:
    """Slot value as a clean list of strings (reactant_smiles is list | str)."""
    s = unit.slots.get(name)
    value = s.value if s is not None else None
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v or "").strip()]
    return [str(value)]


def _reactant_unverified(unit: ReactionUnit) -> bool:
    """A required reactant_structure slot in missing/tentative/conflict is a gap."""
    s = unit.slots.get("reactant_structure")
    return bool(s is not None and s.required and s.state.value in {"missing", "tentative", "conflict"})


def _hrms_status(unit: ReactionUnit) -> str:
    s = unit.slots.get("hrms")
    if s is None:
        return "NOT_APPLICABLE"
    if s.state.value == "conflict":
        return "HRMS_MISMATCH"
    if s.state.value == "verified":
        val = s.value if isinstance(s.value, Mapping) else {}
        return "HRMS_MATCH" if val.get("status") == "MATCH" else "HRMS_MATCH"
    if s.state.value in {"not_applicable", "not_reported"}:
        return s.state.value.upper()
    return "NOT_EVALUATED"


def _objects_for(unit: ReactionUnit) -> list[dict[str, Any]]:
    ctx = unit.context or {}
    raw = ctx.get("_molparser_objects")
    if isinstance(raw, list) and raw:
        out = []
        for i, o in enumerate(raw):
            if not isinstance(o, Mapping):
                continue
            out.append({"object_index": o.get("object_index", i), "role_hint": o.get("role_hint"),
                        "smiles": o.get("smiles"), "esmi": o.get("esmi"), "confidence": o.get("confidence"),
                        "bbox_pdf_points": o.get("bbox_pdf_points"), "markush": o.get("markush")})
        return out
    out = []
    p = _slot_value(unit, "product_structure")
    if isinstance(p, list):
        out = [{"object_index": i, "role_hint": "product", "smiles": s} for i, s in enumerate(p)]
    elif isinstance(p, str):
        out = [{"object_index": 0, "role_hint": "product", "smiles": p}]
    if not out and ctx.get("row_text"):
        out = [{"object_index": 0, "role_hint": "table_row", "labels": list(unit.labels),
                "entry": ctx.get("entry_raw"), "yield": _slot_value(unit, "yield"),
                "row_text": ctx.get("row_text")}]
    return out


def candidate_payload(unit: ReactionUnit, *, ledger_id: str | None = None) -> dict[str, Any]:
    ctx = unit.context or {}
    # The candidate timestamp is deliberately not part of candidate_id; a rerun
    # updates the same row (candidate_store.insert_candidate ON CONFLICT).
    evidence = [e.to_dict() for e in unit.evidence]
    cid = candidate_id_for(unit)
    rid = reaction_id_for(unit)
    trace_digest = digest_of([to_jsonable(t) for t in unit.trace])
    reactant_smiles = _slot_list(unit, "reactant_structure")
    reactant_gap_codes = list(dict.fromkeys(
        [str(x) for x in (ctx.get("reactant_gap_codes") or []) if str(x).strip()]
        + [str(x) for x in (getattr(unit, "reactant_gap_codes", None) or []) if str(x).strip()]))
    reactant_slot = unit.slots.get("reactant_structure")
    reactant_source = ctx.get("reactant_source") or getattr(unit, "reactant_source", None)
    reactant_shared = bool(ctx.get("reactant_shared") or getattr(unit, "reactant_shared", False))
    reactant_shared_from = ctx.get("reactant_shared_from") or getattr(unit, "reactant_shared_from", None)
    structure_refresh_required = bool(ctx.get("structure_refresh_required"))
    reactant_unverified = _reactant_unverified(unit)
    mapping = {
        "schema": SCHEMA,
        "granularity": "reaction_unit",
        "unit_uid": unit.unit_uid,
        "ledger_id": ledger_id,
        "family_uid": unit.family_uid,
        "family_kind": ctx.get("family_kind") or ctx.get("kind"),
        "row_anchor": unit.row_anchor,
        "labels": list(unit.labels),
        "stop_reason": unit.stop_reason,
        "missing_slots": unit.missing_slots(),
        "hypotheses": [h.to_dict() for h in unit.hypotheses],
        "review_packet": unit.review_packet,
        "trace_digest": trace_digest,
        "trace_steps": len(unit.trace),
        "condition_inheritance": ctx.get("condition_inheritance"),
        "footnote_safety": ctx.get("footnote_safety"),
        "mcs": ctx.get("mcs_analysis"),
        "observer_reaction": ctx.get("observer_reaction"),
        "table_caption": ctx.get("table_caption"),
        "entry": ctx.get("entry_raw"),
        "row_index": ctx.get("row_index"),
        "row_text": ctx.get("row_text"),
        # P4 shared reaction-ledger fields; absent on P0-P3 units -> empty defaults.
        "anchor_map": dict(getattr(unit, "anchor_map", None) or {}),
        "abbreviations": dict(getattr(unit, "abbreviations", None) or {}),
        "hrms_target": dict(getattr(unit, "hrms_target", None) or {}),
        "repair_count": int(getattr(unit, "repair_count", 0) or 0),
        "round_id": int(getattr(unit, "round_id", 1) or 1),
        "token_usage": dict(getattr(unit, "token_usage", None) or {}),
        "structure_source": ctx.get("structure_source"),
        "compare_image": ctx.get("compare_image"),
        "structure_loop": ctx.get("structure_loop"),
        "iupac_names": list(ctx.get("iupac_names") or []),
        "agent1_route_hint": ctx.get("route_hint"),
        "agent1_audit_dispatch": ctx.get("agent1_audit_dispatch"),
        "p3_cache": ctx.get("p3_mapping"),
        "p4_seed": ctx.get("p4_seed"),
        # P5 reactant support: canonical reactant list + shared/per-row provenance.
        "reactant_smiles": reactant_smiles,
        "reactant_source": reactant_source,
        "reactant_shared": reactant_shared,
        "reactant_shared_from": reactant_shared_from,
        "reactant_provenance": ctx.get("reactant_provenance"),
        "reactant_gap_codes": reactant_gap_codes,
        "reactant_structure_state": reactant_slot.state.value if reactant_slot is not None else None,
        "reactant_structure_required": bool(reactant_slot.required) if reactant_slot is not None else False,
        # P5 legacy-cache refresh: a pending unit is never a clean candidate.
        "structure_refresh_required": structure_refresh_required,
        "legacy_structure_cache": ctx.get("legacy_structure_cache"),
        "evidence_refs": evidence,
        "warnings": list(ctx.get("warnings") or []),
        "reaction_id": rid,
        "candidate_kind": "reaction_unit",
    }
    warnings = []
    for m in unit.missing_slots():
        warnings.append(f"MISSING_SLOT:{m}")
    warnings.extend(str(w) for w in (ctx.get("warnings") or []))
    for code in reactant_gap_codes:
        warnings.append(code)
    if structure_refresh_required:
        warnings.append("STRUCTURE_REFRESH_REQUIRED")
    if unit.review_packet:
        warnings.append("HUMAN_REVIEW_REQUIRED_HRMS")
    if ctx.get("_blocked_reason"):
        warnings.append(str(ctx["_blocked_reason"]))
    # De-duplicate warnings while preserving order.
    warnings = list(dict.fromkeys(warnings))
    status = "needs_review" if (unit.review_packet or unit.status == "needs_review"
                                or structure_refresh_required or reactant_unverified) else "candidate"
    if status == "needs_review":
        confidence = 0.55 if unit.status in {"converged", "needs_review"} else 0.4
    elif unit.status == "converged":
        confidence = 0.9
    else:
        confidence = 0.4
    # Pick a representative anchor for top-level geometry (prefer table row).
    anchor = next((e for e in unit.evidence if e.page is not None), None)
    page = anchor.page if anchor else ctx.get("page")
    doc_id = anchor.doc_id if anchor else ctx.get("doc_id")
    bbox_points = anchor.bbox_pdf_points if anchor else None
    anchors = [e for e in unit.evidence if e.bbox_pdf_points]
    if anchors:
        # Use row/product label bbox if available.
        chosen = next((e for e in anchors if e.field_path in {"product_label", "scheme", "table_caption"}), anchors[0])
        page, doc_id, bbox_points = chosen.page, chosen.doc_id, chosen.bbox_pdf_points
    return {
        "candidate_id": cid, "reaction_id": rid, "paper_id": unit.paper_id,
        "doc_id": doc_id, "page": page,
        "bbox_norm": None,
        "bbox_points": bbox_points, "crop_path": None,
        "provider": CANDIDATE_PROVIDER,
        "model_version": (ctx.get("vision") or {}).get("model_version") or "deterministic-p0p1",
        "input_sha256": digest_of([unit.unit_uid, unit.state_digest()]),
        "objects": _objects_for(unit),
        "reaction_smiles": ctx.get("reaction_smiles"),
        "mapping": mapping,
        "hrms_status": _hrms_status(unit),
        "confidence": confidence, "status": status, "warnings": warnings,
    }


def write_ledger_candidates(conn: sqlite3.Connection, ledger, *, ledger_id: str | None = None) -> dict[str, Any]:
    """Idempotently write one candidate per ReactionUnit to an isolated DB."""
    candidate_store.ensure_candidate_schema(conn)
    written: list[dict[str, Any]] = []
    for unit in ledger.units:
        rec = candidate_payload(unit, ledger_id=ledger_id or ledger.ledger_id)
        cid = candidate_store.insert_candidate(conn, rec)
        written.append({"unit_uid": unit.unit_uid, "candidate_id": cid, "reaction_id": rec["reaction_id"],
                        "status": rec["status"], "hrms_status": rec["hrms_status"],
                        "missing_slots": rec["mapping"]["missing_slots"]})
    return {"schema": "chemex.agent.candidate-bridge.v1", "ledger_id": ledger_id or ledger.ledger_id,
            "written": written, "count": len(written)}


__all__ = ["CANDIDATE_PROVIDER", "SCHEMA", "candidate_id_for", "reaction_id_for", "candidate_payload",
           "write_ledger_candidates"]
