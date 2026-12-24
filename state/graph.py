from __future__ import annotations
import hashlib
import re
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state import graph_types as p6_graph
from chemex import paths
from chemex.state.db import (
    PAGE_DPI_ZOOM,
    _utc_now,
)
from chemex.state.documents import (
    _ensure_page_image,
    _render_crop_png,
)


# ---------------------------------------------------------------------------
# Unit / task helpers
# ---------------------------------------------------------------------------
def _new_unit(*, unit_uid: str, label: str | None, labels: Sequence[str] | None = None, family_id: str | None = None,
              doc_id: str | None = None, page: int | None = None, kind: str = "unit",
              status: str = "pending", provenance: Mapping[str, Any] | None = None) -> dict[str, Any]:
    now = _utc_now()
    labs = [str(x) for x in (labels or []) if str(x).strip()]
    if label and label not in labs:
        labs = [label] + labs
    return {
        "unit_uid": unit_uid, "label": label, "labels": labs,
        "aliases": sorted({str(x) for x in labs + ([label] if label else []) if str(x).strip()}),
        "family_id": family_id, "doc_id": doc_id, "page": int(page) if page is not None else None, "kind": kind,
        "status": status, "stop_reason": None, "repair_count": 0, "round_id": 1,
        "structure_state": "missing", "hrms_state": "missing", "visual_state": "missing",
        "product_smiles": None, "reactant_smiles": [], "reactant_source": None,
        "formula": None, "exact_mass": None,
        "hrms_status": None, "hrms_target": {}, "hrms_result": {},
        "structure_source": None, "route_used": None,
        "compare_image": None, "crop_path": None, "crop_bbox_pdf_points": None, "page_image": None,
        "recrop_history": [], "repair_history": [], "hypotheses": [], "visual_review": {},
        "review_packet": None,
        "yield_raw": None, "yield_percent": None, "conditions": {}, "row_text": None,
        "evidence": [], "iupac_names": [], "abbreviations": {},
        "pending_action": None, "refresh_required": False,
        "provenance": dict(provenance or {}), "created_at": now, "updated_at": now,
        # ---- P6 reaction-graph / provenance fields (additive; P5 leaves defaults) ----
        "legacy_cache": False, "scheme_id": None, "graph_id": None, "scheme_topology": None,
        "arrow_id": None, "step_index": None, "route_id": None,
        "product_node_ids": [], "reactant_node_ids": [], "via_node_ids": [],
        "product_label": None, "reactant_labels": [],
        "drawn_product": True, "provenance_hint": None,
        "provenance_tier": p6_graph.TIER_UNRESOLVED,
        "derivation": {}, "bridge_check": {}, "anchor_labels": [],
        "gap_codes": [], "gap_history": [], "notes": None,
        # ---- P6-C strict fields: outcome, step-wise RDKit gates, triage, SI backing ----
        "reaction_outcome": None, "step_verify": {}, "stereo_audit": {}, "stereo_flag": False,
        "triage_light": None, "visual_gate": {}, "intermediate_hrms_backing": [], "si_hrms_match": {},
        "step_verify_required": False,
    }


def _find_unit(units: Sequence[dict[str, Any]], key: Any) -> dict[str, Any] | None:
    k = str(key or "").strip()
    if not k:
        return None
    for u in units:
        if k == u.get("unit_uid") or k == u.get("label") or k in (u.get("aliases") or []) or k in (u.get("labels") or []):
            return u
    kl = k.casefold()
    for u in units:
        if any(str(x).casefold() == kl for x in ([u.get("label"), u.get("unit_uid")] + list(u.get("aliases") or [])) if x):
            return u
    return None


def _unit_uid(paper: str, family_id: str | None, label: str) -> str:
    return hashlib.sha256(f"{paper}|{family_id or ''}|{label}".encode("utf-8")).hexdigest()[:16]


def _family_id(paper: str, anchor: str) -> str:
    return "fam-" + hashlib.sha256(f"{paper}|{anchor}".encode("utf-8")).hexdigest()[:12]


def _unit_missing_slots(u: Mapping[str, Any]) -> list[str]:
    out: list[str] = []
    if u.get("structure_state") != "verified":
        out.append("product_structure")
    if u.get("hrms_state") != "verified":
        out.append("hrms")
    if not u.get("reactant_smiles"):
        out.append("reactant_structure")
    if u.get("structure_state") == "verified" and u.get("visual_state") not in {"verified", "seeded"}:
        out.append("visual_review")
    return sorted(out)


def _review_packet(unit: Mapping[str, Any], reason: str) -> dict[str, Any]:
    return {
        "schema": "chemex.p5-review-packet.v1",
        "paper_id": unit.get("paper_id"),
        "unit_uid": unit.get("unit_uid"), "label": unit.get("label"), "labels": list(unit.get("labels") or []),
        "status": "needs_review", "reason": str(reason or unit.get("stop_reason") or "needs_review"),
        "candidate_smiles": unit.get("product_smiles"), "reactant_smiles": list(unit.get("reactant_smiles") or []),
        "formula": unit.get("formula"),
        "hrms_status": unit.get("hrms_status"), "hrms_target": dict(unit.get("hrms_target") or {}),
        "hrms_result": dict(unit.get("hrms_result") or {}),
        "visual_review": dict(unit.get("visual_review") or {}),
        "compare_image": unit.get("compare_image"), "crop_path": unit.get("crop_path"),
        "page": unit.get("page"), "doc_id": unit.get("doc_id"),
        "repair_count": int(unit.get("repair_count") or 0), "round_id": int(unit.get("round_id") or 1),
        "hypotheses": list(unit.get("hypotheses") or []),
        "recrop_history": list(unit.get("recrop_history") or []),
        "repair_history": list(unit.get("repair_history") or []),
        "evidence_refs": list(unit.get("evidence") or []),
        "provenance_tier": unit.get("provenance_tier"), "scheme_id": unit.get("scheme_id"),
        "arrow_id": unit.get("arrow_id"), "step_index": unit.get("step_index"),
        "scheme_topology": unit.get("scheme_topology"), "product_label": unit.get("product_label"),
        "reactant_labels": list(unit.get("reactant_labels") or []),
        "derivation": dict(unit.get("derivation") or {}), "bridge_check": dict(unit.get("bridge_check") or {}),
        "gap_codes": list(unit.get("gap_codes") or []), "legacy_cache": bool(unit.get("legacy_cache")),
        "questions": [
            "Is the original crop complete and correctly anchored to this label?",
            "Does the SI/HRMS formula and m/z belong to this label, or is the printed formula inconsistent?",
            "If a proposed structure is shown, should it be accepted, rejected, or corrected in the loopback workbench?",
        ],
    }


def _apply_prior_to_unit(unit: dict[str, Any], meta: Mapping[str, Any]) -> None:
    """Attach seeded paper-level abbreviations / IUPAC names / HRMS targets to a unit."""
    prior = meta.get("text_prior") or {}
    abbrevs = prior.get("abbreviations") or meta.get("abbreviations") or {}
    if isinstance(abbrevs, Mapping):
        for k, v in abbrevs.items():
            unit["abbreviations"].setdefault(str(k), str(v))
    for k in unit.get("aliases") or []:
        for name in (meta.get("iupac_by_label") or {}).get(k, []) or []:
            if name not in unit["iupac_names"]:
                unit["iupac_names"].append(name)
        target = (meta.get("hrms_targets") or {}).get(k)
        if isinstance(target, Mapping) and target.get("observed_mz") is not None and not unit.get("hrms_target"):
            unit["hrms_target"] = dict(target)


# ---------------------------------------------------------------------------
# Seeding
# ---------------------------------------------------------------------------


def _normalise_reactants(raw: Any) -> list[str]:
    if raw in (None, ""):
        return []
    if isinstance(raw, str):
        return [s.strip() for s in raw.split(".") if s.strip()]
    if isinstance(raw, (list, tuple)):
        return [str(s).strip() for s in raw if isinstance(s, str) and s.strip()]
    return []


def _normalise_evidence(raw: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw, (list, tuple)):
        return out
    for e in raw:
        if not isinstance(e, Mapping):
            continue
        doc_id = str(e.get("doc_id") or "").strip()
        try:
            page = int(e.get("page"))
        except (TypeError, ValueError):
            page = None
        if not doc_id or page is None or page < 1:
            continue
        item: dict[str, Any] = {"doc_id": doc_id, "page": page,
                                "quote": str(e.get("quote") or ""),
                                "bbox": e.get("bbox") if e.get("bbox") is not None else e.get("bbox_pdf_points"),
                                "field_path": e.get("field_path") or e.get("field") or ""}
        for k in ("evidence_id", "source", "table_id", "record_id", "cell_refs", "bbox_norm"):
            if e.get(k) not in (None, ""):
                item[k] = e[k]
        out.append(item)
    return out


def _apply_structure_refresh(unit: dict[str, Any], *, reason: str = "LEGACY_STRUCTURE_CACHE_INVALIDATED") -> bool:
    """For --no-legacy-structure-cache: retain stale structure as provenance, reschedule fresh solve."""
    if not (unit.get("product_smiles") or unit.get("structure_state") in {"verified", "conflict", "tentative"}):
        return False
    stale = {
        "product_smiles": unit.get("product_smiles"),
        "reactant_smiles": list(unit.get("reactant_smiles") or []),
        "structure_source": unit.get("structure_source"),
        "hrms_status": unit.get("hrms_status"), "hrms_result": dict(unit.get("hrms_result") or {}),
        "compare_image": unit.get("compare_image"), "visual_state": unit.get("visual_state"),
        "visual_review": dict(unit.get("visual_review") or {}),
        "status": unit.get("status"), "stop_reason": unit.get("stop_reason"),
        "repair_count": unit.get("repair_count"), "round_id": unit.get("round_id"),
        "review_packet": unit.get("review_packet"),
        "evidence_count": len(unit.get("evidence") or []),
    }
    prov = unit.setdefault("provenance", {})
    prov["stale_structure"] = stale
    prov["structure_provenance"] = prov.get("structure_provenance") or (
        "p3_cache" if "cache" in str(unit.get("structure_source") or "").casefold() else "seeded_structure")
    prov["structure_refresh_required"] = True
    prov["structure_refresh_reason"] = reason
    unit.update({
        "status": "pending", "stop_reason": None, "repair_count": 0, "round_id": 1,
        "structure_state": "missing", "hrms_state": "missing", "visual_state": "missing",
        "product_smiles": None, "reactant_smiles": [], "reactant_source": None,
        "formula": None, "exact_mass": None, "hrms_status": None, "hrms_result": {},
        "structure_source": None, "route_used": None, "compare_image": None,
        "recrop_history": [], "repair_history": [], "hypotheses": [], "visual_review": {},
        "review_packet": None, "pending_action": None, "refresh_required": True,
    })
    return True


def _table_caption_is_waste(caption: str) -> bool:
    pat = re.compile(r"\b(DFT|computational|NMR|1H\s*NMR|13C\s*NMR|IR\b|HRMS|crystal|crystallograph\w*|CCDC|HPLC|chiral|optical purity|X-ray|optimization|conditions?\s+screen\w*)\b", re.I)
    return bool(pat.search(caption or ""))


def _seed_from_inspect(paper: str, inspect: Mapping[str, Any] | None, *, workspace: Path, state_dir: Path,
                       docs: list[dict[str, Any]], meta: dict[str, Any], refresh: bool) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str], dict[str, Any]]:
    """Build a pending ledger from a tool_cli inspect-pdf result (fresh paper)."""
    warnings: list[str] = []
    families: list[dict[str, Any]] = []
    units: list[dict[str, Any]] = []
    extra: dict[str, Any] = {"inspect_tables_total": 0, "tables_included": 0, "tables_skipped": 0, "schemes_kept": 0}
    if not isinstance(inspect, Mapping):
        return units, families, warnings, extra
    main_doc = next((d for d in docs if d.get("doc_type") == "main"), None)
    main_doc_id = main_doc["doc_id"] if main_doc else str(inspect.get("doc_id") or f"{paper}-main")
    main_pdf = main_doc.get("pdf_path") if main_doc else None
    si = inspect.get("si_summary") or {}
    extra["inspect_si_summary"] = dict(si) if isinstance(si, Mapping) else {}
    tables = inspect.get("tables") or []
    extra["inspect_tables_total"] = len(tables)
    for i, t in enumerate(tables):
        if not isinstance(t, Mapping):
            continue
        tid = str(t.get("table_id") or f"table-{i + 1:03d}")
        cap = str(t.get("caption") or "")
        if _table_caption_is_waste(cap):
            extra["tables_skipped"] += 1
            continue
        page = int(t.get("page") or 1)
        bbox = t.get("bbox") or t.get("bbox_pdf_points")
        doc_id = str(t.get("doc_id") or main_doc_id)
        crop = None
        if bbox and main_pdf and doc_id == main_doc_id:
            out = state_dir / "table_crops" / f"{tid}.png"
            try:
                crop = _render_crop_png(main_pdf, page, bbox, out, zoom=2.5, padding=5.0)
            except Exception as exc:
                warnings.append(f"TABLE_CROP_FAILED:{tid}:{type(exc).__name__}")
        page_img = _ensure_page_image({**meta, "documents": docs}, state_dir, doc_id, page, zoom=PAGE_DPI_ZOOM)
        images = [x for x in [crop, page_img] if x]
        fid = _family_id(paper, f"{doc_id}:{tid}")
        families.append({"family_id": fid, "kind": "scope_table", "table_id": tid, "anchor": f"{doc_id}:{tid}",
                         "caption": cap, "doc_id": doc_id, "page": page, "bbox_pdf_points": bbox,
                         "expected_units": int(t.get("num_rows") or 0), "count_confidence": "exact" if t.get("num_rows") else "unknown",
                         "label_ranges": [], "read_status": "pending", "source": "inspect_pdf",
                         "crop_path": crop, "image_paths": images})
        extra["tables_included"] += 1
    for i, s in enumerate(inspect.get("schemes") or []):
        if not isinstance(s, Mapping):
            continue
        if s.get("kept") is False:
            continue
        sid = str(s.get("scheme_id") or f"scheme-{i + 1:03d}")
        page = int(s.get("page") or 1)
        bbox = s.get("bbox") or s.get("bbox_pdf_points")
        doc_id = str(s.get("doc_id") or main_doc_id)
        crop = None
        if bbox and main_pdf and doc_id == main_doc_id:
            out = state_dir / "scheme_crops" / f"{sid}.png"
            try:
                crop = _render_crop_png(main_pdf, page, bbox, out, zoom=2.5, padding=5.0)
            except Exception:
                crop = None
        fid = _family_id(paper, f"{doc_id}:{sid}")
        page_img = _ensure_page_image({**meta, "documents": docs}, state_dir, doc_id, page, zoom=PAGE_DPI_ZOOM)
        families.append({"family_id": fid, "kind": "scheme", "scheme_id": sid, "anchor": f"{doc_id}:{sid}",
                         "caption": str(s.get("caption") or ""), "doc_id": doc_id, "page": page,
                         "bbox_pdf_points": bbox, "expected_units": 1, "count_confidence": "lower_bound",
                         "label_ranges": [], "read_status": "pending", "source": "inspect_pdf",
                         "crop_path": crop, "image_paths": [x for x in [crop, page_img] if x]})
        unit = _new_unit(unit_uid=_unit_uid(paper, fid, sid), label=sid, labels=[], family_id=fid, doc_id=doc_id,
                         page=page, kind="scheme", status="pending",
                         provenance={"paper_id": paper, "source": "inspect_pdf", "placeholder": True})
        unit["crop_path"] = crop
        units.append(unit)
        extra["schemes_kept"] += 1
    for u in units:
        if refresh:
            _apply_structure_refresh(u)
    return units, families, warnings, extra
