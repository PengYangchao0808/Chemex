"""P4 VLM-led multi-agent loop: Agent 1 -> Agent 3 -> Agent 2 -> Agent 1.

The module is deliberately split into three seams so that it can be tested and
audited without a live model:

* :func:`apply_agent1_global`, :func:`apply_agent3_prior` and
  :func:`apply_agent1_audit` merge validated, evidence-grounded VLM proposals
  into the shared :class:`PaperLedger`; they never accept a chemistry answer
  from Agent 1 or Agent 3.
* :class:`ToolCLI` is a thin batch-only wrapper around ``chemex.tool_cli``;
  every deterministic chemistry result (OPSIN, canonical SMILES, formula,
  HRMS, Ketcher rendering) comes from that CLI.
* :class:`StructureLoop` runs Agent 2's micro loop: resolve a route, verify
  chemistry, check HRMS, render a Ketcher side-by-side image, ask a separate
  visual reviewer, and (only if needed) repair at most ``max_repair_steps``
  times.  The outer attempt cap is ``max_repair_steps + 1`` (3 by default).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence
import hashlib
import json
import re
import subprocess
import sys
import time

from .state import EvidenceRef, Hypothesis, ReactionUnit, SlotName, SlotState, digest_of
from . import vlm_prompts as P
from .. import cache, hrms as hrms_mod


MAX_MACRO_ROUNDS = 3
MAX_REPAIR_STEPS = 2
SCHEMA_LOOP = "chemex.agent.vlm-structure-loop.v1"
SCHEMA_AUDIT = "chemex.agent.vlm-audit.v1"


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _ws_drop(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).casefold()


def _safe_key(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text or ""))[:60] or "item"


def _unit_label(unit: ReactionUnit) -> str | None:
    ctx = unit.context or {}
    for key in ("product_label", "entity_label", "label"):
        if ctx.get(key):
            return str(ctx[key])
    return str(unit.labels[0]) if unit.labels else None


def _find_unit(ledger: Any, key: Any) -> ReactionUnit | None:
    k = str(key or "").strip()
    if not k:
        return None
    for u in ledger.units:
        if (k == str(u.unit_uid) or k == str(u.context.get("product_label") or "")
                or k == str(u.context.get("entity_label") or "") or k in u.labels):
            return u
    return None


def build_anchor_map(ledger: Any) -> dict[str, dict[str, Any]]:
    """Cross-modal index: label -> family / row / table / page anchors."""
    out: dict[str, dict[str, Any]] = {}
    for u in ledger.units:
        label = _unit_label(u)
        if not label:
            continue
        ctx = u.context or {}
        out[label] = {
            "unit_uid": u.unit_uid, "family_uid": u.family_uid, "row_anchor": u.row_anchor,
            "doc_id": ctx.get("doc_id"), "page": ctx.get("page"),
            "table_id": ctx.get("table_id"), "entry": ctx.get("entry_raw"),
            "product_label": label, "substrate_label": ctx.get("substrate_label"),
            "scheme_id": ctx.get("scheme_id"),
        }
    return out


def ledger_summary(ledger: Any, *, include_text: bool = False) -> dict[str, Any]:
    """Incremental summary for Agent 1 audit: gaps/conflicts, not whole text."""
    units = []
    for u in ledger.units:
        ctx = u.context or {}
        hr = u.slots.get(SlotName.HRMS.value)
        ps = u.slots.get(SlotName.PRODUCT_STRUCTURE.value)
        rs = u.slots.get(SlotName.REACTANT_STRUCTURE.value)
        sl = u.context.get("structure_loop") or {}
        units.append({
            "label": _unit_label(u), "labels": list(u.labels), "unit_uid": u.unit_uid,
            "status": u.status, "stop_reason": u.stop_reason,
            "missing_slots": u.missing_slots(), "round_id": int(getattr(u, "round_id", 1) or 1),
            "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "blockers": sorted({b for s in u.slots.values() for b in (s.blockers or [])}),
            "product_structure_state": ps.state.value if ps else None,
            "reactant_structure_state": rs.state.value if rs else None,
            "reactant_smiles": _unit_slot_values(rs.value if rs else None),
            "hrms_state": hr.state.value if hr else None,
            "hrms_status": (hr.value or {}).get("status") if hr and isinstance(hr.value, Mapping) else None,
            "compare_image": ctx.get("compare_image") or sl.get("compare_image"),
            "structure_source": ctx.get("structure_source"),
            "structure_refresh_required": bool(ctx.get("structure_refresh_required")),
            "warnings": list(ctx.get("warnings") or [])[:20],
        })
    tables = [{"table_id": getattr(e, "table_id", None), "page": getattr(e, "page", None),
               "intent": getattr(e, "intent", None), "read_status": getattr(e, "read_status", None),
               "labels": list(getattr(e, "labels", None) or [])}
              for e in (getattr(ledger, "table_expectations", None) or [])]
    families = [{"family_uid": f.family_uid, "anchor": f.anchor, "kind": f.kind,
                 "page": f.page, "caption": (f.caption or "")[:240],
                 "expected_units": f.expected_units, "count_confidence": f.count_confidence,
                 "strategy": (f.shared_context.get("agent1") or {}).get("strategy")}
                for f in ledger.families]
    pending_refresh = pending_structure_refresh(ledger)
    return {"paper_id": ledger.paper_id, "ledger_id": ledger.ledger_id,
            "families": families, "tables": tables, "units": units,
            "structure_refresh_pending": [p["label"] for p in pending_refresh],
            "counts": {"units": len(units),
                       "status": {s: sum(1 for x in units if x["status"] == s)
                                  for s in sorted({x["status"] for x in units})},
                       "missing_slots": sorted({m for x in units for m in x["missing_slots"]}),
                       "structure_refresh_pending": len(pending_refresh),
                       "hrms_conflicts": sum(1 for x in units if x["hrms_status"] == "MISMATCH")}}


# ---------------------------------------------------------------------------
# Agent 1 (global navigation) and Agent 3 (text prior) proposal application
# ---------------------------------------------------------------------------
def _anchor_lookup(ledger: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in ledger.families:
        out[str(f.family_uid)] = f
        out[str(f.anchor)] = f
    return out


def apply_agent1_global(ledger: Any, data: Mapping[str, Any], *, pages_by_doc: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Apply a global map proposal (strategy + anchors) without chemistry answers."""
    warnings: list[str] = []
    if not isinstance(data, Mapping):
        raise ValueError("Agent 1 global payload must be an object")
    families = data.get("families")
    if not isinstance(families, list):
        raise ValueError("Agent 1 global payload requires a families array")
    anchor_map = build_anchor_map(ledger)
    for u in ledger.units:
        u.anchor_map = dict(anchor_map.get(_unit_label(u) or "", {}))
        u.round_id = max(int(getattr(u, "round_id", 1) or 1), 1)
    lookup = _anchor_lookup(ledger)
    applied: list[str] = []
    strategy_hint: dict[str, str] = {}
    for i, fam in enumerate(families):
        if not isinstance(fam, Mapping):
            warnings.append(f"family_{i}_not_object"); continue
        key = str(fam.get("family_anchor") or fam.get("family_uid") or fam.get("anchor") or "")
        f = lookup.get(key)
        if f is None:
            warnings.append(f"UNKNOWN_FAMILY_ANCHOR:{key}"); continue
        if pages_by_doc is not None and fam.get("page") is not None:
            doc = str(getattr(f, "doc_id", "") or fam.get("doc_id") or "")
            try:
                pg = int(fam.get("page"))
                if doc in pages_by_doc and not (1 <= pg <= int(pages_by_doc[doc])):
                    warnings.append(f"PAGE_OUT_OF_RANGE:{key}:{pg}"); continue
            except (TypeError, ValueError):
                warnings.append(f"PAGE_INVALID:{key}")
        bbox = fam.get("bbox_pdf_points")
        if bbox is not None:
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4 and all(isinstance(x, (int, float)) for x in bbox):
                bbox = [float(x) for x in bbox]
            else:
                warnings.append(f"BBOX_INVALID:{key}"); bbox = None
        routes = fam.get("route_by_label") if isinstance(fam.get("route_by_label"), Mapping) else {}
        record = {k: fam.get(k) for k in ("strategy", "core_template_hint", "notes", "page", "bbox_pdf_points")}
        record["family_anchor"] = f.anchor
        record["route_by_label"] = dict(routes)
        record["bbox_pdf_points"] = bbox
        record["round"] = 1
        f.shared_context["agent1"] = record
        for u in ledger.units:
            if u.family_uid != f.family_uid:
                continue
            lab = _unit_label(u)
            u.context["macro_round"] = 1
            if fam.get("strategy"):
                u.context["strategy"] = fam.get("strategy")
            if lab and lab in routes:
                u.context["route_hint"] = routes[lab]
                strategy_hint[lab] = str(routes[lab])
        applied.append(str(f.family_uid))
    ledger.metadata["agent1_global"] = dict(data)
    ledger.metadata["agent1_global_applied"] = {"families": applied, "warnings": warnings,
                                               "route_hints": strategy_hint}
    return {"families_applied": len(applied), "route_hints": strategy_hint, "warnings": warnings}


def _grounded_quote(quote: Any, excerpts: Sequence[Mapping[str, Any]] | None) -> tuple[bool, str | None, int | None]:
    if excerpts is None:
        return True, None, None
    q = _ws_drop(quote)
    if not q:
        return False, None, None
    for ex in excerpts:
        if q in _ws_drop(ex.get("text") or ""):
            return True, str(ex.get("doc_id") or "") or None, ex.get("page")
    return False, None, None


def apply_agent3_prior(ledger: Any, data: Mapping[str, Any], *,
                       text_excerpts: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Apply grounded abbreviations / IUPAC names / HRMS targets from Agent 3."""
    warnings: list[str] = []
    if not isinstance(data, Mapping):
        raise ValueError("Agent 3 prior payload must be an object")
    ev_added = 0

    def add_ev(unit: ReactionUnit, *, doc_id: str | None, page: Any, quote: str | None, field_path: str) -> str | None:
        try:
            pg = int(page) if page is not None else None
        except (TypeError, ValueError):
            pg = None
        if not doc_id or not pg or not quote:
            return None
        if any(e.doc_id == doc_id and e.page == pg and _norm(e.quote) == _norm(quote)
               and e.field_path == field_path for e in unit.evidence):
            return next(e.evidence_id for e in unit.evidence if e.doc_id == doc_id and e.page == pg
                        and _norm(e.quote) == _norm(quote) and e.field_path == field_path)
        ev = EvidenceRef(doc_id=doc_id, page=pg, quote=quote, field_path=field_path,
                         source="vlm_agent3_prior")
        unit.evidence.append(ev)
        return ev.evidence_id

    # abbreviations, applied to every unit in the paper (they are usually shared table footnotes)
    abbrevs = data.get("abbreviations") or {}
    if not isinstance(abbrevs, Mapping):
        warnings.append("ABBREVIATIONS_NOT_OBJECT"); abbrevs = {}
    abbrev_clean: dict[str, str] = {}
    for name, raw in abbrevs.items():
        if isinstance(raw, str):
            exp, quote, doc_id, page = raw, None, None, None
        elif isinstance(raw, Mapping):
            exp = str(raw.get("expansion") or raw.get("value") or "").strip()
            quote, doc_id, page = raw.get("quote"), raw.get("doc_id"), raw.get("page")
        else:
            warnings.append(f"ABBREV_INVALID:{name}"); continue
        if not str(name).strip() or not exp:
            warnings.append(f"ABBREV_INVALID:{name}"); continue
        ok, inferred_doc, inferred_page = _grounded_quote(quote, text_excerpts)
        if not ok:
            warnings.append(f"ABBREV_QUOTE_NOT_GROUNDED:{name}"); continue
        doc_id = doc_id or inferred_doc
        page = page if page is not None else inferred_page
        abbrev_clean[str(name)] = exp
        for u in ledger.units:
            u.abbreviations[str(name)] = exp
            add_ev(u, doc_id=doc_id, page=page, quote=quote, field_path="agent3_prior")
    ledger.metadata["abbreviations"] = dict(abbrev_clean)

    # IUPAC names
    n_names = 0
    for item in data.get("iupac") or []:
        if not isinstance(item, Mapping):
            continue
        label = str(item.get("label") or "")
        name = str(item.get("name") or "").strip()
        u = _find_unit(ledger, label)
        if u is None or not name:
            warnings.append(f"IUPAC_UNMATCHED_OR_EMPTY:{label}"); continue
        ok, inferred_doc, inferred_page = _grounded_quote(item.get("quote"), text_excerpts)
        if not ok:
            warnings.append(f"IUPAC_QUOTE_NOT_GROUNDED:{label}"); continue
        doc_id = item.get("doc_id") or inferred_doc
        page = item.get("page") if item.get("page") is not None else inferred_page
        u.context.setdefault("iupac_names", [])
        if name not in u.context["iupac_names"]:
            u.context["iupac_names"].append(name)
        u.context.setdefault("iupac_evidence", []).append({"name": name, "doc_id": doc_id, "page": page,
                                                           "quote": str(item.get("quote") or "")})
        add_ev(u, doc_id=doc_id, page=page, quote=item.get("quote"), field_path="agent3_prior")
        n_names += 1

    # HRMS targets
    n_hrms = 0
    for item in data.get("hrms") or []:
        if not isinstance(item, Mapping):
            continue
        label = str(item.get("label") or "")
        u = _find_unit(ledger, label)
        if u is None:
            warnings.append(f"HRMS_UNMATCHED_LABEL:{label}"); continue
        try:
            mz = float(item.get("observed_mz"))
        except (TypeError, ValueError):
            warnings.append(f"HRMS_BAD_MZ:{label}"); continue
        if not (mz > 0):
            warnings.append(f"HRMS_BAD_MZ:{label}"); continue
        adduct = str(item.get("adduct") or item.get("ion") or "").strip()
        formula = str(item.get("observed_formula") or "").strip() or None
        if formula:
            try:
                if hrms_mod.parse_formula(formula) is None:
                    warnings.append(f"HRMS_BAD_FORMULA:{label}:{formula}"); formula = None
            except Exception:
                warnings.append(f"HRMS_BAD_FORMULA:{label}:{formula}"); formula = None
        ok, inferred_doc, inferred_page = _grounded_quote(item.get("quote"), text_excerpts)
        if not ok:
            warnings.append(f"HRMS_QUOTE_NOT_GROUNDED:{label}"); continue
        doc_id = item.get("doc_id") or inferred_doc
        page = item.get("page") if item.get("page") is not None else inferred_page
        target = {"observed_mz": mz, "adduct": adduct, "observed_formula": formula,
                  "ppm_tol": float(item.get("ppm_tol") or 5.0),
                  "doc_id": doc_id, "page": page, "quote": str(item.get("quote") or "")}
        u.hrms_target = target
        add_ev(u, doc_id=doc_id, page=page, quote=item.get("quote"), field_path="agent3_prior")
        n_hrms += 1
    ledger.metadata["agent3_prior"] = dict(data)
    ledger.metadata["agent3_prior_applied"] = {"abbreviations": abbrev_clean, "iupac": n_names,
                                              "hrms": n_hrms, "warnings": warnings}
    return {"abbreviations": len(abbrev_clean), "iupac": n_names, "hrms": n_hrms, "warnings": warnings}


def apply_agent1_audit(ledger: Any, data: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(data, Mapping):
        raise ValueError("Agent 1 audit payload must be an object")
    findings = data.get("findings") if isinstance(data.get("findings"), list) else []
    dispatch = data.get("dispatch") if isinstance(data.get("dispatch"), list) else []
    ledger.metadata["agent1_audit"] = dict(data)
    warnings: list[str] = []
    applied = 0
    for item in dispatch:
        if not isinstance(item, Mapping):
            continue
        u = _find_unit(ledger, item.get("label"))
        if u is None:
            warnings.append(f"AUDIT_DISPATCH_UNKNOWN_LABEL:{item.get('label')}"); continue
        u.context["agent1_audit_dispatch"] = dict(item)
        applied += 1
    ledger.metadata["agent1_audit_applied"] = {"findings": len(findings), "dispatch": applied,
                                              "warnings": warnings}
    return {"findings": len(findings), "dispatch": applied, "warnings": warnings}


# ---------------------------------------------------------------------------
# P5 reactant_structure support: shared scheme reactants + per-row substrates
# ---------------------------------------------------------------------------
# A reactant proposal is a plain mapping.  Supported canonical payload::
#
#   {"shared": [SPEC, ...] | {"reactants": [SPEC, ...], "source": "scheme-1",
#                             "family_uid": "fam-..."},
#    "per_row": {"12a": [SPEC, ...] | {"reactants": [...]}, ...},
#    "proposals": [{"scope": "shared"|"row", "label": "...", "reactants": [...]}, ...]}
#
# SPEC fields: route ("opsin" | "template_graft" | "vlm_smiles" | "smiles" |
# "ocsr"), name (+ optional fallback for OPSIN), smiles/template_smiles +
# abbrev, compare_crop/source_crop, and verbatim grounding: name + quote
# (optionally doc_id/page) OR a real crop path OR a plan_ref.  The helper never
# builds a complete SMILES itself: OPSIN/OCSR proposals return raw SMILES which
# are canonicalised by verify-chem; template/direct raw SMILES also go through
# verify-chem.  Shared reactants are resolved once, then inherited by every
# unit in scope; per-row substrates are resolved only for their row.  The
# product is re-verified against the reactant list (verify-chem atoms_balanced /
# atom_diff) before reactant_structure is written VERIFIED.  With
# require_visual=True (default) each resolved reactant is rendered with
# Ketcher and reviewed via the Agent 2 review contract; a missing/failed review,
# missing grounding, failed verification, or unbalanced atom count leaves the
# slot TENTATIVE/MISSING/CONFLICT with gap codes and unit status needs_review.
SCHEMA_REACTANT = "chemex.agent.reactant-structure.v1"
REACTANT_STRUCTURE_MISSING = "REACTANT_STRUCTURE_MISSING"
REACTANT_GROUNDING_MISSING = "REACTANT_GROUNDING_MISSING"
REACTANT_QUOTE_NOT_GROUNDED = "REACTANT_QUOTE_NOT_GROUNDED"
REACTANT_ATOMS_UNBALANCED = "REACTANT_ATOMS_UNBALANCED"
REACTANT_VISUAL_REVIEW_PENDING = "REACTANT_VISUAL_REVIEW_PENDING"
REACTANT_VISUAL_REVIEW_FAILED = "REACTANT_VISUAL_REVIEW_FAILED"
REACTANT_PRODUCT_STRUCTURE_MISSING = "REACTANT_PRODUCT_STRUCTURE_MISSING"
_REACTANT_VISUAL_PASS = {"MATCH", "PASS", "OK"}


def _reactant_route(spec: Mapping[str, Any]) -> str:
    route = str(spec.get("route") or "").strip().lower()
    if route:
        return route
    if str(spec.get("name") or "").strip():
        return "opsin"
    if spec.get("smiles") or spec.get("template_smiles") or spec.get("raw_smiles"):
        return "template_graft"
    for key in ("source_crop", "compare_crop", "crop", "image"):
        if str(spec.get(key) or "").strip():
            return "ocsr"
    return ""


def _reactant_spec_list(raw: Any) -> list[dict[str, Any]]:
    """Normalise a list/single/group reactant proposal into a list of spec dicts."""
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        if isinstance(raw.get("reactants"), (list, tuple)):
            return [dict(x) for x in raw["reactants"] if isinstance(x, Mapping)]
        if any(k in raw for k in ("name", "route", "smiles", "template_smiles", "raw_smiles")):
            return [dict(raw)]
        return []
    if isinstance(raw, (list, tuple)):
        out = []
        for item in raw:
            if isinstance(item, Mapping):
                out.append(dict(item))
            elif isinstance(item, str) and item.strip():
                out.append({"route": "opsin", "name": item.strip()})
        return out
    return []


def _inherit_reactant_group_grounding(specs: list[dict[str, Any]], group: Any) -> None:
    """A row/scheme group quote applies to each spec that lacks its own quote."""
    if not isinstance(group, Mapping):
        return
    quote = str(group.get("quote") or "").strip()
    for spec in specs:
        if quote and not str(spec.get("quote") or "").strip():
            spec["quote"] = quote
        for key in ("doc_id", "page"):
            if group.get(key) is not None and spec.get(key) is None:
                spec[key] = group[key]


def _normalize_reactant_plan(ledger: Any, data: Mapping[str, Any] | None) -> dict[str, Any]:
    """Parse the supported shared/per-row proposal shapes without touching units."""
    warnings: list[str] = []
    if data is None:
        return {"shared": [], "rows": {}, "shared_source": None, "shared_family_uid": None, "warnings": warnings}
    if not isinstance(data, Mapping):
        raise ValueError("reactant proposal payload must be an object")
    shared: list[dict[str, Any]] = []
    shared_source = data.get("shared_source") or data.get("shared_from")
    shared_family_uid = data.get("shared_family_uid") or data.get("family_uid")
    shared_raw = data.get("shared")
    if isinstance(shared_raw, Mapping):
        shared.extend(_reactant_spec_list(shared_raw))
        shared_source = shared_raw.get("source") or shared_raw.get("shared_from") or shared_raw.get("scheme_id") or shared_source
        shared_family_uid = shared_raw.get("family_uid") or shared_family_uid
    elif shared_raw is not None:
        shared.extend(_reactant_spec_list(shared_raw))
    rows: dict[str, list[dict[str, Any]]] = {}
    rows_raw = data.get("per_row") if data.get("per_row") is not None else data.get("rows")
    if isinstance(rows_raw, Mapping):
        for key, raw in rows_raw.items():
            unit = _find_unit(ledger, key)
            if unit is None:
                warnings.append(f"REACTANT_ROW_UNKNOWN_LABEL:{key}")
                continue
            specs = _reactant_spec_list(raw)
            _inherit_reactant_group_grounding(specs, raw)
            rows.setdefault(unit.unit_uid, []).extend(specs)
    elif rows_raw is not None:
        warnings.append("REACTANT_PER_ROW_NOT_OBJECT")
    props = data.get("proposals")
    if isinstance(props, list):
        for i, item in enumerate(props):
            if not isinstance(item, Mapping):
                warnings.append(f"REACTANT_PROPOSAL_INVALID:{i}")
                continue
            scope = str(item.get("scope") or item.get("mode") or "").strip().casefold()
            is_group = "reactants" in item
            target = item.get("label") or item.get("unit_uid") or item.get("target")
            if is_group:
                specs = _reactant_spec_list(item)
                _inherit_reactant_group_grounding(specs, item)
                if scope in {"shared", "scheme"} or not target:
                    shared.extend(specs)
                    shared_source = item.get("source") or item.get("shared_from") or shared_source
                    shared_family_uid = item.get("family_uid") or shared_family_uid
                else:
                    unit = _find_unit(ledger, target)
                    if unit is None:
                        warnings.append(f"REACTANT_ROW_UNKNOWN_LABEL:{target}")
                        continue
                    rows.setdefault(unit.unit_uid, []).extend(specs)
            elif scope in {"shared", "scheme"} and not target:
                shared.append(dict(item))
                shared_source = item.get("source") or item.get("shared_from") or shared_source
            else:
                unit_key = target or item.get("label") or item.get("unit_uid")
                unit = _find_unit(ledger, unit_key) if unit_key else None
                if unit is None:
                    warnings.append(f"REACTANT_ROW_UNKNOWN_LABEL:{unit_key}")
                    continue
                rows.setdefault(unit.unit_uid, []).append(dict(item))
    # A scheme-level quote/plan may be attached to the shared group instead of
    # every spec; inherit it so grounding does not need to be repeated.
    shared_quote = ""
    if isinstance(shared_raw, Mapping):
        shared_quote = str(shared_raw.get("quote") or "").strip()
    if shared_quote:
        for spec in shared:
            spec.setdefault("quote", shared_quote)
            for k in ("doc_id", "page"):
                if shared_raw.get(k) is not None and spec.get(k) is None:
                    spec[k] = shared_raw[k]
    return {"shared": shared, "rows": rows, "shared_source": shared_source,
            "shared_family_uid": shared_family_uid, "warnings": warnings}


def _reactant_spec_identity(spec: Mapping[str, Any]) -> dict[str, Any]:
    return {"route": _reactant_route(spec), "name": _norm(spec.get("name")),
            "smiles": str(spec.get("smiles") or spec.get("template_smiles") or "").strip(),
            "quote": _norm(spec.get("quote")),
            "crop": str(spec.get("compare_crop") or spec.get("source_crop") or spec.get("crop") or "").strip(),
            "plan_ref": str(spec.get("plan_ref") or spec.get("plan_id") or spec.get("proposal_ref") or "").strip(),
            "abbrev": spec.get("abbrev") or spec.get("abbreviations")}


def _reactant_spec_key(spec: Mapping[str, Any], scope: str, unit_uid: str | None = None) -> str:
    """Stable id for a reactant spec; shared specs are independent of any row."""
    explicit = str(spec.get("reactant_id") or spec.get("spec_id") or spec.get("id") or spec.get("key") or "").strip()
    seed = {"scope": scope, "unit_uid": unit_uid if scope == "row" else None,
            "explicit": explicit, "identity": _reactant_spec_identity(spec)}
    return ("sh-" if scope == "shared" else "rw-") + digest_of(seed, length=16)


def _reactant_grounding(spec: Mapping[str, Any], *, text_excerpts: Sequence[Mapping[str, Any]] | None,
                        doc_id: Any, page: Any) -> dict[str, Any]:
    """Verbatim grounding: quote (span-checked when excerpts are supplied), crop file, or plan_ref."""
    quote = str(spec.get("quote") or "").strip()
    crop = str(spec.get("compare_crop") or spec.get("source_crop") or spec.get("crop") or spec.get("image") or "").strip()
    plan_ref = str(spec.get("plan_ref") or spec.get("plan_id") or spec.get("proposal_ref") or "").strip()
    doc = spec.get("doc_id")
    pg = spec.get("page")
    if quote:
        if text_excerpts is not None:
            ok, inferred_doc, inferred_page = _grounded_quote(quote, text_excerpts)
            if not ok:
                return {"grounded": False, "gap": REACTANT_QUOTE_NOT_GROUNDED, "quote": quote}
            # A quote found in a supplied excerpt supplies its real page/doc unless
            # the proposal itself pinned an explicit location.
            doc = doc or inferred_doc or doc_id
            pg = pg if pg is not None else (inferred_page if inferred_page is not None else page)
        else:
            doc = doc or doc_id
            pg = pg if pg is not None else page
        return {"grounded": True, "kind": "quote", "quote": quote, "doc_id": doc, "page": pg, "crop": crop or None}
    doc = doc or doc_id
    pg = pg if pg is not None else page
    if crop and Path(crop).is_file():
        return {"grounded": True, "kind": "crop", "quote": f"crop:{Path(crop).name}", "crop": crop,
                "doc_id": doc, "page": pg}
    if plan_ref:
        return {"grounded": True, "kind": "plan", "quote": plan_ref, "plan_ref": plan_ref,
                "doc_id": doc, "page": pg}
    return {"grounded": False, "gap": REACTANT_GROUNDING_MISSING}


def _ensure_reactant_evidence(unit: ReactionUnit, grounding: Mapping[str, Any], *, spec_key: str) -> list[str]:
    doc_id = grounding.get("doc_id")
    page = grounding.get("page")
    quote = grounding.get("quote")
    if not doc_id or page is None or not quote:
        return []
    try:
        pg = int(page)
    except (TypeError, ValueError):
        return []
    if pg < 1:
        return []
    for ev in unit.evidence:
        if ev.doc_id == str(doc_id) and ev.page == pg and _norm(ev.quote) == _norm(quote) and ev.field_path == "reactant_grounding":
            return [ev.evidence_id]
    ev = EvidenceRef(doc_id=str(doc_id), page=pg, quote=str(quote), field_path="reactant_grounding",
                     source="p5_reactant_plan")
    unit.evidence.append(ev)
    return [ev.evidence_id]


def _reactant_new_state(key: str, spec: Mapping[str, Any], scope: str, unit_uid: str | None, *,
                        text_excerpts: Sequence[Mapping[str, Any]] | None, doc_id: Any, page: Any) -> dict[str, Any]:
    spec = dict(spec)
    route = _reactant_route(spec)
    grounding = _reactant_grounding(spec, text_excerpts=text_excerpts, doc_id=doc_id, page=page)
    gaps = [] if grounding.get("grounded") else [grounding.get("gap") or REACTANT_GROUNDING_MISSING]
    return {"key": key, "spec": spec, "scope": scope, "unit_uid": unit_uid, "route": route,
            "route_used": None, "raw_smiles": None, "canonical": [], "verify": {},
            "grounding": grounding, "gap_codes": gaps, "visual": {}, "compare_image": None,
            "rendered": False, "fallback_reason": None, "attempts": []}


def build_reactant_structure_slots(ledger: Any) -> dict[str, Any]:
    """Upgrade reactant_structure to a REQUIRED slot on every unit (never verifies).

    Existing VERIFIED reactants (e.g. imported P2 slots) are preserved.  Every
    other unit gets reactant_structure.required=True and a missing/tentative/
    conflict slot carrying gap codes; its status becomes needs_review with
    stop_reason needs_review:REACTANT_STRUCTURE_MISSING unless another review
    reason already exists.  Safe to call before apply_reactant_proposals or
    standalone from a skill/orchestrator that wants the reactant gap surfaced.
    """
    units: list[dict[str, Any]] = []
    for u in ledger.units:
        ctx = u.context if isinstance(u.context, dict) else {}
        slot = u.ensure_slot(SlotName.REACTANT_STRUCTURE, required=True)
        if slot.state == SlotState.VERIFIED and _unit_slot_values(slot.value):
            if not ctx.get("reactant_source"):
                ctx["reactant_source"] = getattr(u, "reactant_source", None) or "existing-verified"
            ctx.setdefault("reactant_shared", bool(getattr(u, "reactant_shared", False)))
            ctx["reactant_gap_codes"] = []
            u.reactant_source = ctx.get("reactant_source")
            u.reactant_shared = bool(ctx.get("reactant_shared"))
            u.reactant_shared_from = ctx.get("reactant_shared_from")
            u.reactant_gap_codes = []
            units.append({"label": _unit_label(u), "unit_uid": u.unit_uid, "state": slot.state.value,
                          "verified": True, "gap_codes": []})
            continue
        if slot.state != SlotState.CONFLICT:
            slot.state = SlotState.MISSING
        blockers = list(slot.blockers or [])
        if REACTANT_STRUCTURE_MISSING not in blockers:
            blockers.append(REACTANT_STRUCTURE_MISSING)
        slot.blockers = blockers
        slot.required = True
        slot.updated_by = slot.updated_by or "P5_REACTANT_STRUCTURE_SLOT"
        gaps = list(dict.fromkeys(list(ctx.get("reactant_gap_codes") or []) + [REACTANT_STRUCTURE_MISSING]))
        ctx["reactant_gap_codes"] = gaps
        ctx.setdefault("reactant_source", None)
        ctx.setdefault("reactant_shared", False)
        u.reactant_source = ctx.get("reactant_source")
        u.reactant_shared = bool(ctx.get("reactant_shared"))
        u.reactant_gap_codes = list(gaps)
        if u.status != "needs_review":
            u.status = "needs_review"
            u.stop_reason = f"needs_review:{REACTANT_STRUCTURE_MISSING}"
            ctx["review_stop_reason"] = u.stop_reason
        elif not u.stop_reason or u.stop_reason == "no_action":
            u.stop_reason = f"needs_review:{REACTANT_STRUCTURE_MISSING}"
            ctx["review_stop_reason"] = u.stop_reason
        units.append({"label": _unit_label(u), "unit_uid": u.unit_uid, "state": slot.state.value,
                      "verified": False, "gap_codes": gaps})
    return {"schema": SCHEMA_REACTANT, "paper_id": getattr(ledger, "paper_id", None),
            "units": units, "verified": sum(1 for x in units if x["verified"]),
            "needs_review": sum(1 for x in units if not x["verified"]),
            "missing": sum(1 for x in units if x["state"] == "missing")}

def apply_reactant_proposals(ledger: Any, proposals: Mapping[str, Any] | None, *, tools: Any,
                             gateway: Any = None, out_dir: str | Path | None = None,
                             text_excerpts: Sequence[Mapping[str, Any]] | None = None,
                             require_visual: bool = True) -> dict[str, Any]:
    """Resolve grounded shared/per-row reactant proposals via ToolCLI and write slots.

    The deterministic chain mirrors the product StructureLoop: Agent proposals ->
    OPSIN (batch, once per unique shared/per-row spec, optional fallback) / OCSR
    / template-graft raw SMILES -> verify-chem canonicalisation -> optional
    Ketcher render-mol + Agent 2 visual review -> verify-chem product-vs-
    reactants atom balance.  This function never constructs a complete SMILES:
    canonical reactant lists come from verify-chem output only.  It writes
    reactant_structure (required) and the unit/context provenance consumed by
    candidate_bridge.mapping["reactant_smiles"] / reactant_source / shared.

    Units with no proposals become MISSING with REACTANT_STRUCTURE_MISSING.
    A failed grounding/OPSIN/OCSR/verify/render/review leaves the slot TENTATIVE
    (or MISSING) and the unit needs_review; an atom-imbalanced reactant set is
    CONFLICT with REACTANT_ATOMS_UNBALANCED (value kept for human review); only
    a fully resolved, balanced, visually reviewed set is VERIFIED.  Pass
    require_visual=False only when a caller has its own visual gate.
    """
    if tools is None:
        raise ValueError("apply_reactant_proposals requires a ToolCLI-like tools object")
    base = build_reactant_structure_slots(ledger)
    plan = _normalize_reactant_plan(ledger, proposals)
    warnings: list[str] = list(plan["warnings"])
    out_root = Path(out_dir).resolve() if out_dir is not None else None
    units = list(ledger.units)
    shared_units = [u for u in units if not plan["shared_family_uid"] or u.family_uid == plan["shared_family_uid"]]
    if plan["shared_family_uid"] and not shared_units:
        warnings.append(f"REACTANT_SHARED_FAMILY_NOT_FOUND:{plan['shared_family_uid']}")
    registry: dict[str, dict[str, Any]] = {}
    shared_keys: list[str] = []
    unit_spec_keys: dict[str, list[str]] = {u.unit_uid: [] for u in units}
    calls = {"opsin": 0, "ocsr": 0, "verify": 0, "render_mol": 0, "visual_review": 0}
    first_ctx = (shared_units[0].context or {}) if shared_units else {}
    for spec in plan["shared"]:
        key = _reactant_spec_key(spec, "shared")
        if key not in registry:
            registry[key] = _reactant_new_state(key, spec, "shared", None, text_excerpts=text_excerpts,
                                                 doc_id=first_ctx.get("doc_id"), page=first_ctx.get("page"))
            if not registry[key]["grounding"].get("grounded"):
                warnings.append(f"{registry[key]['gap_codes'][0]}:{key}")
        if key not in shared_keys:
            shared_keys.append(key)
    for key in shared_keys:
        for u in shared_units:
            unit_spec_keys[u.unit_uid].append(key)
    for u in units:
        uctx = u.context if isinstance(u.context, dict) else {}
        for spec in plan["rows"].get(u.unit_uid, []):
            key = _reactant_spec_key(spec, "row", u.unit_uid)
            if key not in registry:
                registry[key] = _reactant_new_state(key, spec, "row", u.unit_uid, text_excerpts=text_excerpts,
                                                     doc_id=uctx.get("doc_id"), page=uctx.get("page"))
                if not registry[key]["grounding"].get("grounded"):
                    warnings.append(f"{registry[key]['gap_codes'][0]}:{key}")
            if key not in unit_spec_keys[u.unit_uid]:
                unit_spec_keys[u.unit_uid].append(key)

    # ---- OPSIN: one batch for all unique grounded names ----------------------
    opsin_states = [st for st in registry.values() if not st["gap_codes"] and not st["raw_smiles"] and st["route"] == "opsin"]
    named = [st for st in opsin_states if str(st["spec"].get("name") or "").strip()]
    for st in opsin_states:
        if not str(st["spec"].get("name") or "").strip():
            st["gap_codes"].append("REACTANT_NAME_MISSING")
    if named:
        calls["opsin"] += 1
        payload = tools.opsin([{"id": st["key"], "name": str(st["spec"].get("name") or "")} for st in named])
        rmap = _result_map(payload)
        for st in named:
            row = rmap.get(st["key"]) or {}
            data = row.get("data") or {}
            if row.get("ok") and data.get("status") == "OK" and data.get("smiles"):
                st["raw_smiles"] = str(data["smiles"])
                st["route_used"] = "opsin"
                st["attempts"].append({"route": "opsin", "status": "OK", "cache_hit": bool(data.get("cache_hit"))})
                continue
            stt = str(data.get("status") or row.get("error_code") or "ERROR")
            st["attempts"].append({"route": "opsin", "status": stt})
            fb = st["spec"].get("fallback")
            if isinstance(fb, Mapping):
                merged = {**st["spec"], **dict(fb)}
                st["spec"] = merged
                st["route"] = _reactant_route(merged)
                st["fallback_reason"] = f"OPSIN_{stt}"
                continue
            st["gap_codes"].append(f"REACTANT_OPSIN_{stt}")

    # ---- OCSR: crop -> raw SMILES (canonicalised by verify below) -------------
    ocsr_states = [st for st in registry.values() if not st["gap_codes"] and not st["raw_smiles"] and st["route"] == "ocsr"]
    ocsr_items: list[dict[str, Any]] = []
    for st in ocsr_states:
        spec = st["spec"]
        image = spec.get("source_crop") or spec.get("compare_crop") or spec.get("crop") or spec.get("image")
        if not image:
            st["gap_codes"].append("REACTANT_CROP_MISSING")
            continue
        ocsr_items.append({"id": st["key"], "image": str(image)})
    if ocsr_items:
        calls["ocsr"] += 1
        payload = tools.ocsr(ocsr_items)
        rmap = _result_map(payload)
        for it in ocsr_items:
            st = registry[it["id"]]
            row = rmap.get(st["key"]) or {}
            data = row.get("data") or {}
            objs = data.get("objects") or []
            pick = next((o for o in objs if isinstance(o, Mapping) and o.get("smiles")), None)
            if row.get("ok") and pick is not None:
                st["raw_smiles"] = str(pick.get("smiles"))
                st["route_used"] = "ocsr"
                st["ocsr_confidence"] = pick.get("confidence")
                st["attempts"].append({"route": "ocsr", "status": "OK", "cache_hit": bool(data.get("cache_hit"))})
                continue
            stt = str(row.get("error_code") or "NO_OBJECT")
            st["attempts"].append({"route": "ocsr", "status": stt})
            fb = st["spec"].get("fallback")
            if isinstance(fb, Mapping):
                merged = {**st["spec"], **dict(fb)}
                st["spec"] = merged
                st["route"] = _reactant_route(merged)
                st["fallback_reason"] = f"OCSR_{stt}"
                continue
            st["gap_codes"].append(f"REACTANT_OCSR_{stt}")

    # ---- template_graft / vlm_smiles / smiles: raw proposal goes through verify
    for st in registry.values():
        if st["gap_codes"] or st["raw_smiles"]:
            continue
        spec = st["spec"]
        route = st["route"]
        if route in {"template_graft", "vlm_smiles", "smiles"}:
            raw = spec.get("smiles") or spec.get("template_smiles") or spec.get("raw_smiles")
            if raw:
                st["raw_smiles"] = str(raw)
                st["route_used"] = route
                st["attempts"].append({"route": route, "status": "PROPOSED"})
            else:
                st["gap_codes"].append("REACTANT_STRUCTURE_PROPOSAL_MISSING")
        elif route == "opsin":
            if not st["gap_codes"]:
                st["gap_codes"].append("REACTANT_NAME_MISSING")
        elif route == "ocsr":
            continue
        elif not route:
            st["gap_codes"].append("REACTANT_ROUTE_MISSING")
        else:
            st["gap_codes"].append(f"REACTANT_ROUTE_UNSUPPORTED:{route}")

    # ---- verify-chem: canonical reactant SMILES (never hand-built) ------------
    verify_states = [st for st in registry.values() if st["raw_smiles"] and not st["gap_codes"]]
    if verify_states:
        calls["verify"] += 1
        vitems = []
        for st in verify_states:
            it: dict[str, Any] = {"id": st["key"], "smiles": st["raw_smiles"]}
            ab = _abbrev_specs(st["spec"].get("abbrev") or st["spec"].get("abbreviations"))
            if ab:
                it["abbrev"] = ab
            vitems.append(it)
        payload = tools.verify(vitems)
        rmap = _result_map(payload)
        for st in verify_states:
            row = rmap.get(st["key"]) or {}
            data = row.get("data") or {}
            st["verify"] = dict(data)
            if not row.get("ok"):
                st["gap_codes"].append("REACTANT_VERIFY_" + str(row.get("error_code") or "ERROR"))
            elif not data.get("valid"):
                st["gap_codes"].append("REACTANT_VERIFY_INVALID")
            elif data.get("has_dummy"):
                st["gap_codes"].append("REACTANT_VERIFY_HAS_DUMMY")
            else:
                canon = str(data.get("canonical_smiles") or "")
                parts = [p for p in canon.split(".") if p.strip()]
                if parts:
                    st["canonical"] = parts
                else:
                    st["gap_codes"].append("REACTANT_CANONICAL_SMILES_MISSING")

    # ---- grounding evidence per unit ------------------------------------------
    unit_ev_ids: dict[str, list[str]] = {}
    for u in units:
        ids: list[str] = []
        for key in unit_spec_keys[u.unit_uid]:
            g = registry[key]["grounding"]
            if g.get("grounded"):
                ids.extend(_ensure_reactant_evidence(u, g, spec_key=key))
        unit_ev_ids[u.unit_uid] = sorted(set(ids))
    unit_gaps: dict[str, list[str]] = {}
    for u in units:
        gaps: list[str] = []
        for key in unit_spec_keys[u.unit_uid]:
            gaps.extend(registry[key]["gap_codes"])
        unit_gaps[u.unit_uid] = list(dict.fromkeys(gaps))

    # ---- product-vs-reactants consistency (verify-chem atoms_balanced) --------
    unit_check: dict[str, dict[str, Any]] = {}
    unit_products: dict[str, dict[str, Any]] = {}
    consistency_items: list[dict[str, Any]] = []
    for u in units:
        keys = unit_spec_keys[u.unit_uid]
        if not keys:
            continue
        states = [registry[k] for k in keys]
        if not all(st["canonical"] and not st["gap_codes"] for st in states):
            continue
        ps = u.slots.get(SlotName.PRODUCT_STRUCTURE.value)
        products = _unit_slot_values(ps.value if ps is not None else None)
        if not products:
            unit_gaps[u.unit_uid].append(REACTANT_PRODUCT_STRUCTURE_MISSING)
            continue
        rlist: list[str] = []
        for st in states:
            for smi in st["canonical"]:
                if smi not in rlist:
                    rlist.append(smi)
        prod = ".".join(products)
        unit_products[u.unit_uid] = {"product": prod, "reactants": rlist}
        consistency_items.append({"id": u.unit_uid, "smiles": prod, "reactants": rlist})
    if consistency_items:
        calls["verify"] += 1
        payload = tools.verify(consistency_items)
        rmap = _result_map(payload)
        for uid, pinfo in unit_products.items():
            row = rmap.get(uid) or {}
            data = row.get("data") or {}
            if not row.get("ok"):
                code = str(row.get("error_code") or "ERROR")
                unit_check[uid] = {"provided": True, "balanced": False, "atoms_balanced": False,
                                   "atom_diff": {}, "error_code": code}
                unit_gaps[uid].append("REACTANT_CONSISTENCY_VERIFY_FAILED:" + code)
                continue
            rcheck = data.get("reactant_check") if isinstance(data.get("reactant_check"), Mapping) else {}
            ab = data.get("atoms_balanced")
            if ab is None:
                ab = rcheck.get("balanced")
            balanced = bool(ab)
            unit_check[uid] = {"provided": bool(rcheck.get("provided", True)), "balanced": balanced,
                               "atoms_balanced": data.get("atoms_balanced"),
                               "atom_diff": (data.get("atom_diff") if data.get("atom_diff") is not None
                                             else (rcheck.get("atom_diff") or {})),
                               "product_smiles": pinfo["product"],
                               "reactant_smiles": list(pinfo["reactants"])}
            if not balanced:
                unit_gaps[uid].append(REACTANT_ATOMS_UNBALANCED)

    # ---- Ketcher render-mol + Agent 2 visual review (optional but default) ----
    visual_gaps: dict[str, str] = {}
    eligible_keys: list[str] = []
    for u in units:
        for key in unit_spec_keys[u.unit_uid]:
            st = registry[key]
            if st["canonical"] and not st["gap_codes"] and key not in eligible_keys:
                eligible_keys.append(key)
    if require_visual and eligible_keys:
        if gateway is None or out_root is None:
            for key in eligible_keys:
                visual_gaps[key] = REACTANT_VISUAL_REVIEW_PENDING
                registry[key]["visual"] = {"performed": False, "verdict": None, "gap": REACTANT_VISUAL_REVIEW_PENDING}
        else:
            items: list[dict[str, Any]] = []
            for key in eligible_keys:
                st = registry[key]
                spec = st["spec"]
                dest = out_root / "reactant_compare" / f"{_safe_key(ledger.paper_id)}_{key}_ketcher.png"
                it = {"id": key, "smiles": ".".join(st["canonical"]), "out": str(dest),
                      "label": f"{ledger.paper_id} {key}", "renderer": "ketcher"}
                crop = spec.get("compare_crop") or spec.get("source_crop") or spec.get("crop")
                if crop and Path(str(crop)).is_file():
                    it["compare_crop"] = str(crop)
                for extra in ("align_template", "rotate", "flip_x", "flip_y"):
                    if spec.get(extra) is not None:
                        it[extra] = spec[extra]
                if spec.get("ketcher_dir"):
                    it["ketcher_dir"] = spec["ketcher_dir"]
                items.append(it)
            rendered_keys: list[str] = []
            try:
                calls["render_mol"] += 1
                payload = tools.render_mol(items)
                rmap = _result_map(payload)
                for key in eligible_keys:
                    st = registry[key]
                    row = rmap.get(key) or {}
                    data = row.get("data") or {}
                    if row.get("ok") and data.get("out_path"):
                        st["rendered"] = True
                        st["compare_image"] = str(data.get("out_path"))
                        st["visual"] = {"performed": False, "verdict": None,
                                        "compare_image": st["compare_image"],
                                        "compared": bool(data.get("compared"))}
                        rendered_keys.append(key)
                    else:
                        visual_gaps[key] = "REACTANT_RENDER_FAILED"
                        st["visual"] = {"performed": False, "verdict": None, "gap": "REACTANT_RENDER_FAILED"}
            except Exception as exc:
                warnings.append(f"REACTANT_RENDER_ERROR:{type(exc).__name__}: {exc}")
                for key in eligible_keys:
                    if registry[key].get("rendered"):
                        rendered_keys.append(key)
                    elif key not in visual_gaps:
                        visual_gaps[key] = "REACTANT_RENDER_FAILED"
                        registry[key]["visual"] = {"performed": False, "verdict": None, "gap": "REACTANT_RENDER_FAILED"}
            if rendered_keys:
                review_items = []
                for key in rendered_keys:
                    st = registry[key]
                    review_items.append({"label": key, "page": st["grounding"].get("page"),
                                         "smiles": ".".join(st["canonical"]),
                                         "compare_image": st.get("compare_image"),
                                         "route": st.get("route_used")})
                prompt = P.agent2_review_prompt(paper_id=ledger.paper_id, items=review_items)
                req_id = f"{ledger.paper_id}:agent2:reactant_review:r1"
                try:
                    calls["visual_review"] += 1
                    resp = gateway.ask(req_id, role="agent2_visual", prompt=prompt,
                                       images=[registry[k]["compare_image"] for k in rendered_keys],
                                       expect_json=True, schema=P.AGENT2_REVIEW_SCHEMA,
                                       metadata={"stage": "reactant_visual_review", "labels": rendered_keys})
                except Exception as exc:
                    if getattr(exc, "code", "") == "VLM_RESPONSE_PENDING":
                        raise
                    warnings.append(f"REACTANT_VISUAL_REVIEW_ERROR:{type(exc).__name__}: {exc}")
                    for key in rendered_keys:
                        visual_gaps[key] = "REACTANT_VISUAL_REVIEW_ERROR"
                        registry[key]["visual"].update({"error": f"{type(exc).__name__}: {exc}"})
                else:
                    data = resp.data if isinstance(resp.data, Mapping) else {}
                    reviews = data.get("reviews") if isinstance(data.get("reviews"), list) else []
                    by_label = {str(r.get("label")): dict(r) for r in reviews if isinstance(r, Mapping)}
                    for key in rendered_keys:
                        st = registry[key]
                        rv = by_label.get(key) or {"verdict": "MISSING", "issues": ["REVIEW_MISSING_FOR_LABEL"]}
                        verdict = str(rv.get("verdict") or "").upper()
                        st["visual"].update({"performed": True, "verdict": verdict,
                                             "confidence": rv.get("confidence"),
                                             "issues": list(rv.get("issues") or []),
                                             "notes": rv.get("notes"), "request_id": req_id,
                                             "provider": getattr(resp, "provider", None),
                                             "model": getattr(resp, "model", None)})
                        if verdict not in _REACTANT_VISUAL_PASS:
                            visual_gaps[key] = REACTANT_VISUAL_REVIEW_FAILED
    for u in units:
        for key in unit_spec_keys[u.unit_uid]:
            gap = visual_gaps.get(key)
            if gap and gap not in unit_gaps[u.unit_uid]:
                unit_gaps[u.unit_uid].append(gap)

    # ---- write slots + provenance ---------------------------------------------
    summary_units: list[dict[str, Any]] = []
    for u in units:
        ctx = u.context if isinstance(u.context, dict) else {}
        keys = unit_spec_keys[u.unit_uid]
        slot = u.ensure_slot(SlotName.REACTANT_STRUCTURE, required=True)
        ev_ids = unit_ev_ids.get(u.unit_uid, [])
        if not keys:
            existing = slot.state == SlotState.VERIFIED and bool(_unit_slot_values(slot.value))
            gaps = list(ctx.get("reactant_gap_codes") or ([] if existing else [REACTANT_STRUCTURE_MISSING]))
            summary_units.append({"label": _unit_label(u), "unit_uid": u.unit_uid, "status": u.status,
                                  "state": slot.state.value, "reactant_smiles": _unit_slot_values(slot.value),
                                  "reactant_source": ctx.get("reactant_source"),
                                  "reactant_shared": bool(ctx.get("reactant_shared")),
                                  "reactant_shared_from": ctx.get("reactant_shared_from"),
                                  "balanced": None, "atom_diff": None, "gap_codes": gaps,
                                  "verified": bool(existing)})
            continue
        states = [registry[k] for k in keys]
        gaps = list(unit_gaps.get(u.unit_uid) or [])
        canonical: list[str] = []
        for st in states:
            for smi in st["canonical"]:
                if smi not in canonical:
                    canonical.append(smi)
        check = unit_check.get(u.unit_uid)
        balanced = bool(check.get("balanced")) if check else None
        if not gaps and (check is None or balanced is not True):
            gaps.append("REACTANT_CONSISTENCY_NOT_VERIFIED")
        verified = (not gaps) and bool(canonical) and balanced is True
        has_shared = any(registry[k]["scope"] == "shared" for k in keys)
        has_row = any(registry[k]["scope"] == "row" for k in keys)
        source = "+".join([name for flag, name in ((has_shared, "shared-scheme"), (has_row, "per-row")) if flag]) or None
        shared_from = None
        if has_shared:
            shared_from = plan.get("shared_source") or "shared-scheme"
        mode = "shared+per-row" if has_shared and has_row else ("shared" if has_shared else "per-row")
        vis_performed = all(bool((registry[k].get("visual") or {}).get("performed")) for k in keys)
        spec_info = []
        for k in keys:
            st = registry[k]
            g = st["grounding"]
            spec_info.append({"spec_key": k, "scope": st["scope"], "route": st["route"],
                              "route_used": st["route_used"], "name": st["spec"].get("name") or None,
                              "grounding": {kk: g.get(kk) for kk in ("kind", "doc_id", "page", "quote", "crop", "plan_ref") if g.get(kk) is not None},
                              "canonical_smiles": list(st["canonical"]),
                              "visual_verdict": (st.get("visual") or {}).get("verdict"),
                              "compare_image": st.get("compare_image"),
                              "fallback_reason": st.get("fallback_reason"),
                              "gap_codes": list(st["gap_codes"]) + ([visual_gaps[k]] if visual_gaps.get(k) else [])})
        provenance = {"schema": SCHEMA_REACTANT, "paper_id": ledger.paper_id, "unit_uid": u.unit_uid,
                      "mode": mode, "source": source, "shared": has_shared, "shared_from": shared_from,
                      "spec_keys": list(keys),
                      "shared_keys": [k for k in keys if registry[k]["scope"] == "shared"],
                      "row_keys": [k for k in keys if registry[k]["scope"] == "row"],
                      "specs": spec_info, "consistency": check, "balanced": balanced,
                      "atom_diff": (check or {}).get("atom_diff") if check else None,
                      "gap_codes": list(gaps), "verified": verified,
                      "visual_review": {"required": bool(require_visual), "performed": vis_performed}}
        ctx["reactant_provenance"] = provenance
        ctx["reactant_gap_codes"] = list(gaps)
        ctx["reactant_source"] = source
        ctx["reactant_shared"] = bool(has_shared)
        ctx["reactant_shared_from"] = shared_from
        u.reactant_source = source
        u.reactant_shared = bool(has_shared)
        u.reactant_shared_from = shared_from
        u.reactant_gap_codes = list(gaps)
        slot.required = True
        slot.evidence_ids = ev_ids
        slot.updated_by = "P5_REACTANT_PIPELINE"
        if verified:
            slot.value = canonical
            slot.state = SlotState.VERIFIED
            slot.blockers = []
            slot.confidence = 0.9
            if not u.missing_slots() and not u.review_packet and not ctx.get("structure_refresh_required"):
                if u.status in {"needs_review", "partial", "converged", "open"}:
                    u.status, u.stop_reason = "converged", "no_action"
            elif u.status == "converged":
                u.status, u.stop_reason = "partial", "structure_verified_other_gaps"
        elif balanced is False and canonical:
            slot.value = canonical
            slot.state = SlotState.CONFLICT
            slot.blockers = list(gaps)
            slot.confidence = None
            if u.status != "needs_review":
                u.status = "needs_review"
                u.stop_reason = f"needs_review:{gaps[0] if gaps else REACTANT_ATOMS_UNBALANCED}"
                ctx["review_stop_reason"] = u.stop_reason
            elif not u.stop_reason or u.stop_reason in {"no_action", f"needs_review:{REACTANT_STRUCTURE_MISSING}"}:
                u.stop_reason = f"needs_review:{gaps[0] if gaps else REACTANT_ATOMS_UNBALANCED}"
                ctx["review_stop_reason"] = u.stop_reason
        else:
            slot.value = canonical if canonical else None
            slot.state = SlotState.TENTATIVE if canonical else SlotState.MISSING
            slot.blockers = list(gaps)
            slot.confidence = None
            if u.status != "needs_review":
                u.status = "needs_review"
                u.stop_reason = f"needs_review:{gaps[0] if gaps else REACTANT_STRUCTURE_MISSING}"
                ctx["review_stop_reason"] = u.stop_reason
            elif not u.stop_reason or u.stop_reason in {"no_action", f"needs_review:{REACTANT_STRUCTURE_MISSING}"}:
                u.stop_reason = f"needs_review:{gaps[0] if gaps else REACTANT_STRUCTURE_MISSING}"
                ctx["review_stop_reason"] = u.stop_reason
        summary_units.append({"label": _unit_label(u), "unit_uid": u.unit_uid, "status": u.status,
                              "state": slot.state.value, "reactant_smiles": list(slot.value or []),
                              "reactant_source": source, "reactant_shared": bool(has_shared),
                              "reactant_shared_from": shared_from, "balanced": balanced,
                              "atom_diff": (check or {}).get("atom_diff") if check else None,
                              "gap_codes": list(gaps), "verified": verified})
    shared_canonical: list[str] = []
    for key in shared_keys:
        for smi in registry[key]["canonical"]:
            if smi not in shared_canonical:
                shared_canonical.append(smi)
    return {"schema": SCHEMA_REACTANT, "paper_id": getattr(ledger, "paper_id", None),
            "mode": {"shared_specs": len(shared_keys), "row_units": sum(1 for v in plan["rows"].values() if v)},
            "shared": {"spec_keys": shared_keys, "canonical_smiles": shared_canonical,
                       "source": plan.get("shared_source") or ("shared-scheme" if shared_keys else None),
                       "family_uid": plan.get("shared_family_uid")},
            "units": summary_units,
            "verified": sum(1 for x in summary_units if x["verified"]),
            "needs_review": sum(1 for x in summary_units if not x["verified"]),
            "gap_codes": sorted({g for x in summary_units for g in x["gap_codes"]}),
            "warnings": list(dict.fromkeys(warnings)),
            "tool_calls": calls}


# ---------------------------------------------------------------------------
# Legacy structure-cache policy (P5 refresh switch; shared by pilot + skill)
# ---------------------------------------------------------------------------
SCHEMA_STRUCTURE_CACHE = "chemex.agent.legacy-structure-cache.v1"
LEGACY_STRUCTURE_REFRESH_BLOCKER = "LEGACY_STRUCTURE_CACHE_INVALIDATED"
LEGACY_STRUCTURE_REFRESH_REASON = LEGACY_STRUCTURE_REFRESH_BLOCKER
_LEGACY_STRUCTURE_ORIGINS = {"p3_cache_ocsr"}
_LEGACY_STRUCTURE_UPDATED_BY = {"P3_CACHE_OCSR_SEED"}


def _unit_slot_values(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value if str(v or "").strip()]
    return [str(value)]


def is_legacy_cached_structure(unit: ReactionUnit) -> bool:
    """True when a unit product structure came from a legacy (P3/P2) cache.

    A unit that was invalidated and then genuinely re-solved by a fresh route
    no longer counts as legacy (refresh_completed and no pending flag).
    """
    ctx = unit.context or {}
    lc = ctx.get("legacy_structure_cache")
    if isinstance(lc, dict) and lc.get("refresh_completed") and not ctx.get("structure_refresh_required"):
        return False
    if isinstance(lc, dict) and lc.get("invalidated"):
        return True
    if ctx.get("p4_seed") or ctx.get("p3_mapping"):
        return True
    src = str(ctx.get("structure_source") or "")
    if "p3 cache" in src.casefold():
        return True
    ps = unit.slots.get(SlotName.PRODUCT_STRUCTURE.value)
    if ps is not None and str(ps.updated_by or "") in _LEGACY_STRUCTURE_UPDATED_BY:
        return True
    return any(str(h.origin or "") in _LEGACY_STRUCTURE_ORIGINS for h in unit.hypotheses)


def structure_refresh_pending(unit: ReactionUnit) -> bool:
    """True while a legacy cached structure is invalidated and awaits fresh solving."""
    return bool((unit.context or {}).get("structure_refresh_required"))


def pending_structure_refresh(ledger: Any) -> list[dict[str, Any]]:
    """Ledger-level work queue for fresh structure solving (read by the skill state machine)."""
    out: list[dict[str, Any]] = []
    for u in ledger.units:
        if not structure_refresh_pending(u):
            continue
        ctx = u.context or {}
        lc = ctx.get("legacy_structure_cache") if isinstance(ctx.get("legacy_structure_cache"), dict) else {}
        out.append({"unit_uid": u.unit_uid, "label": _unit_label(u), "family_uid": u.family_uid,
                    "reason": ctx.get("structure_refresh_reason") or LEGACY_STRUCTURE_REFRESH_REASON,
                    "stale_smiles": list(lc.get("stale_smiles") or []),
                    "previous_structure_source": lc.get("previous_structure_source")})
    return out


def _sync_pending_structure_refresh(ledger: Any) -> None:
    meta = getattr(ledger, "metadata", None)
    if isinstance(meta, dict) and "pending_structure_refresh" in meta:
        meta["pending_structure_refresh"] = pending_structure_refresh(ledger)


def structure_source_is_fresh(unit: ReactionUnit) -> bool:
    """Audit helper: product slot is verified AND provenance is not a legacy cache label."""
    ctx = unit.context or {}
    if ctx.get("structure_refresh_required"):
        return False
    ps = unit.slots.get(SlotName.PRODUCT_STRUCTURE.value)
    if ps is None or ps.state != SlotState.VERIFIED:
        return False
    src = str(ctx.get("structure_source") or "")
    return bool(src) and "p3 cache" not in src.casefold() and "p2 cache" not in src.casefold()


def invalidate_legacy_structure_cache(ledger: Any, *, refresh: bool = False) -> dict[str, Any]:
    """Apply the legacy-structure-cache policy to a ledger.

    ``refresh=False`` (default) is a pure audit record: P4 seeded P3-cache
    provenance and converged status are left untouched.  ``refresh=True`` (the
    ``--no-legacy-structure-cache`` / ``--refresh-structure-cache`` pilot flag,
    or a skill calling this helper before scheduling fresh work) invalidates
    every legacy-cached product structure:

    * product_structure -> required MISSING with blocker
      LEGACY_STRUCTURE_CACHE_INVALIDATED (stale SMILES kept only in context);
    * hrms -> TENTATIVE (a cached-structure HRMS verdict is not a fresh result);
    * P3-cache hypotheses -> status "stale";
    * structure_source -> None, context.structure_refresh_required -> True,
      p4_seed.invalidated -> True;
    * unit status -> needs_review with stop_reason
      needs_review:LEGACY_STRUCTURE_CACHE_INVALIDATED;
    * ledger.metadata["pending_structure_refresh"] lists units still awaiting a
      fresh StructureLoop pass; metadata["legacy_structure_cache"] records the
      policy decision (schema chemex.agent.legacy-structure-cache.v1).

    Idempotent: a second call skips already invalidated units, and a unit
    completed by a fresh pass is no longer legacy.  StructureLoop._finalize_pass
    clears structure_refresh_required, records the fresh route provenance and
    resyncs the pending list.
    """
    metadata = getattr(ledger, "metadata", None)
    if not isinstance(metadata, dict):
        metadata = {}
        ledger.metadata = metadata
    legacy_units: list[dict[str, Any]] = []
    invalidated: list[dict[str, Any]] = []
    already: list[str] = []
    for u in ledger.units:
        if not is_legacy_cached_structure(u):
            continue
        label = _unit_label(u) or u.unit_uid
        legacy_units.append({"unit_uid": u.unit_uid, "label": label})
        if not refresh:
            continue
        ctx = u.context if isinstance(u.context, dict) else {}
        lc = ctx.get("legacy_structure_cache")
        if isinstance(lc, dict) and lc.get("invalidated"):
            already.append(label)
            continue
        ps = u.ensure_slot(SlotName.PRODUCT_STRUCTURE, required=True)
        stale = _unit_slot_values(ps.value)
        old_source = ctx.get("structure_source")
        old_updated = ps.updated_by
        ctx["legacy_structure_cache"] = {
            "schema": SCHEMA_STRUCTURE_CACHE, "invalidated": True,
            "refresh_required": True, "refresh_completed": False,
            "reason": LEGACY_STRUCTURE_REFRESH_REASON,
            "previous_structure_source": old_source,
            "previous_updated_by": old_updated,
            "stale_smiles": stale,
        }
        ctx["structure_source"] = None
        ctx["structure_refresh_required"] = True
        ctx["structure_refresh_reason"] = LEGACY_STRUCTURE_REFRESH_REASON
        seed = ctx.get("p4_seed")
        if isinstance(seed, dict):
            seed["invalidated"] = True
            seed["invalidated_by"] = "legacy_structure_cache_refresh"
        ps.value = None
        ps.state = SlotState.MISSING
        ps.blockers = sorted(set(list(ps.blockers or []) + [LEGACY_STRUCTURE_REFRESH_BLOCKER]))
        ps.updated_by = "P4_LEGACY_STRUCTURE_CACHE_INVALIDATION"
        ps.confidence = None
        hs = u.slots.get(SlotName.HRMS.value)
        if hs is not None:
            hs.state = SlotState.TENTATIVE
            hs.blockers = sorted(set(list(hs.blockers or []) + [LEGACY_STRUCTURE_REFRESH_BLOCKER]))
            hs.updated_by = "P4_LEGACY_STRUCTURE_CACHE_INVALIDATION"
        for h in u.hypotheses:
            if str(h.origin or "") in _LEGACY_STRUCTURE_ORIGINS or (isinstance(h.detail, dict) and str(h.detail.get("source") or "") == "P3 cache"):
                h.status = "stale"
                if LEGACY_STRUCTURE_REFRESH_BLOCKER not in (h.warnings or []):
                    h.warnings = list(h.warnings or []) + [LEGACY_STRUCTURE_REFRESH_BLOCKER]
        u.status = "needs_review"
        u.stop_reason = f"needs_review:{LEGACY_STRUCTURE_REFRESH_BLOCKER}"
        ctx["review_stop_reason"] = u.stop_reason
        warnings = list(ctx.get("warnings") or [])
        if LEGACY_STRUCTURE_REFRESH_BLOCKER not in warnings:
            warnings.append(LEGACY_STRUCTURE_REFRESH_BLOCKER)
        ctx["warnings"] = warnings
        invalidated.append({"unit_uid": u.unit_uid, "label": label, "stale_smiles": stale,
                            "previous_structure_source": old_source})
    pending = pending_structure_refresh(ledger)
    record = {
        "schema": SCHEMA_STRUCTURE_CACHE,
        "refresh_requested": bool(refresh),
        "policy": "refresh" if refresh else "reuse_legacy_cache",
        "legacy_units": legacy_units,
        "invalidated": invalidated,
        "already_invalidated": already,
        "pending": [p["label"] for p in pending],
    }
    metadata["legacy_structure_cache"] = record
    if refresh:
        metadata["pending_structure_refresh"] = pending
    return {**record, "count": len(invalidated),
            "status": "pending_structure_refresh" if pending else ("refreshed" if refresh else "reuse")}

# ---------------------------------------------------------------------------
# Deterministic tool CLI wrapper (batch only; no SMILES is invented here)
# ---------------------------------------------------------------------------
class ToolCLIError(RuntimeError):
    def __init__(self, message: str, *, command: str = "", stdout: str = "", stderr: str = ""):
        super().__init__(message)
        self.command, self.stdout, self.stderr = command, stdout, stderr


class ToolCLI:
    """Run batch subcommands of ``python -m chemex.tool_cli`` and log every call."""

    def __init__(self, workspace: str | Path, out_dir: str | Path, *, python: str | None = None,
                 cache_db: str | Path | None = None, timeout_s: float = 300.0):
        self.workspace = Path(workspace).resolve()
        self.out_dir = Path(out_dir).resolve()
        self.batch_dir = self.out_dir / "tool_batches"
        self.batch_dir.mkdir(parents=True, exist_ok=True)
        self.python = python or sys.executable
        self.cache_db = str(Path(cache_db).resolve()) if cache_db else None
        self.timeout_s = float(timeout_s)
        self.log_path = self.out_dir / "tool_calls.jsonl"
        self._seq = 0
        self.calls: list[dict[str, Any]] = []

    def _run(self, command: str, items: list[dict[str, Any]], extra: list[str] | None = None) -> dict[str, Any]:
        self._seq += 1
        slug = f"{self._seq:03d}_{command}"
        batch_path = self.batch_dir / f"{slug}.json"
        batch_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        cmd = [self.python, "-m", "chemex.tool_cli", command, "--batch", str(batch_path), *(extra or [])]
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(cmd, cwd=str(self.workspace), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=self.timeout_s)
        except Exception as exc:
            raise ToolCLIError(f"{command} failed to start: {type(exc).__name__}: {exc}", command=command) from exc
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        stdout, stderr = proc.stdout or "", proc.stderr or ""
        log = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "command": command,
               "n_items": len(items), "batch_path": str(batch_path), "returncode": proc.returncode,
               "elapsed_ms": elapsed_ms}
        if proc.returncode != 0:
            self._append_log({**log, "ok": False, "error": (stdout or stderr)[-1500:]})
            raise ToolCLIError(f"{command} exited {proc.returncode}: {(stdout or stderr)[-700:]}",
                               command=command, stdout=stdout, stderr=stderr)
        try:
            payload = json.loads(stdout.strip().splitlines()[-1])
        except Exception as exc:
            self._append_log({**log, "ok": False, "error": "NON_JSON_STDOUT"})
            raise ToolCLIError(f"{command} returned non-JSON stdout: {stdout[-500:]}",
                               command=command, stdout=stdout, stderr=stderr) from exc
        payload["_elapsed_ms"] = elapsed_ms
        self._append_log({**log, "ok": True, "succeeded": payload.get("succeeded"),
                          "failed": payload.get("failed")})
        self.calls.append(payload)
        return payload

    def _append_log(self, entry: Mapping[str, Any]) -> None:
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(entry), ensure_ascii=False, sort_keys=True) + "\n")

    def _with_cache(self, extra: list[str]) -> list[str]:
        if self.cache_db:
            return extra + ["--cache-db", self.cache_db]
        return extra

    def opsin(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self._run("opsin", items, self._with_cache(["--timeout", "5"]))

    def ocsr(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self._run("ocsr", items, self._with_cache([]))

    def verify(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self._run("verify-chem", items, [])

    def check_hrms(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        # check-hrms results are cached per algorithm version; pass the isolated
        # cache DB so repeated/retried loops never recompute or reuse stale keys.
        return self._run("check-hrms", items, self._with_cache([]))

    def render_mol(self, items: list[dict[str, Any]], *, renderer: str = "ketcher") -> dict[str, Any]:
        return self._run("render-mol", items, ["--renderer", renderer])


def _result_map(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in payload.get("results") or []:
        if isinstance(row, Mapping):
            out[str(row.get("id"))] = dict(row)
    return out


def _abbrev_specs(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, Mapping):
        if isinstance(raw.get("definitions"), Mapping):
            raw = raw["definitions"]
        out = []
        for name, frag in raw.items():
            f = str(frag).strip()
            if f.startswith("*"):
                out.append(f"{name}={f}")
            elif f.startswith("="):
                out.append(f"{name}{f}")
            else:
                out.append(f"{name}=*{f}")
        return out
    if isinstance(raw, (list, tuple)):
        out = []
        for x in raw:
            if isinstance(x, str):
                out.append(x)
            elif isinstance(x, Mapping) and x.get("name") and x.get("fragment"):
                f = str(x["fragment"]).strip()
                out.append(f"{x['name']}={f if f.startswith('*') else '*' + f}")
        return out
    return []


def formula_delta(calc_formula: str | None, observed_formula: str | None) -> dict[str, int]:
    """Neutral/ion formula difference as a compact atom-delta hint for repairs."""
    if not calc_formula or not observed_formula:
        return {}
    try:
        a = hrms_mod.parse_formula(str(calc_formula)) or {}
        b = hrms_mod.parse_formula(str(observed_formula)) or {}
    except Exception:
        return {}
    keys = set(a) | set(b)
    return {str(k): int(b.get(k, 0)) - int(a.get(k, 0)) for k in sorted(keys)
            if int(b.get(k, 0)) != int(a.get(k, 0))}


@dataclass
class _State:
    key: str
    unit: ReactionUnit
    proposal: dict[str, Any]
    attempt: int = 1
    route_used: str | None = None
    raw_smiles: str | None = None
    canonical: str | None = None
    verify: dict[str, Any] = field(default_factory=dict)
    hrms: dict[str, Any] = field(default_factory=dict)
    compare: dict[str, Any] = field(default_factory=dict)
    review: dict[str, Any] = field(default_factory=dict)
    failure: str | None = None
    hrms_failure: str | None = None
    finalized: bool = False


class StructureLoop:
    """Agent 2 local micro loop with deterministic tool and visual gating."""

    def __init__(self, ledger: Any, *, gateway: Any, tools: ToolCLI, out_dir: str | Path,
                 pdf_paths: Mapping[str, str | Path] | None = None,
                 max_repair_steps: int = MAX_REPAIR_STEPS, max_macro_rounds: int = MAX_MACRO_ROUNDS,
                 prompt_version: str | None = None, refresh_structure_cache: bool = False):
        self.ledger = ledger
        self.gateway = gateway
        self.tools = tools
        self.out_dir = Path(out_dir).resolve()
        self.compare_dir = self.out_dir / "compare"
        self.crop_dir = self.out_dir / "crops"
        self.pdf_paths = {k: str(Path(v).resolve()) for k, v in (pdf_paths or {}).items()}
        self.max_repair_steps = min(int(max_repair_steps), MAX_REPAIR_STEPS)
        self.max_macro_rounds = min(int(max_macro_rounds), MAX_MACRO_ROUNDS)
        self._max_attempts = max(1, min(self.max_repair_steps + 1, self.max_macro_rounds))
        self.prompt_version = prompt_version
        # When True, legacy cached product structures (P3 OCSR seed etc.) are
        # invalidated BEFORE this loop solves; a fresh pass removes the pending
        # refresh flag and writes the new route provenance.
        self.refresh_structure_cache = bool(refresh_structure_cache)
        self._states: dict[str, _State] = {}
        self.pending_request: dict[str, str] | None = None

    # -- unit/proposal matching ------------------------------------------------
    def _match_unit(self, p: Mapping[str, Any]) -> tuple[str, ReactionUnit]:
        if p.get("unit_uid"):
            u = _find_unit(self.ledger, p["unit_uid"])
            if u is None:
                raise ValueError(f"proposal references unknown unit_uid: {p['unit_uid']}")
            return str(p.get("label") or _unit_label(u) or u.unit_uid), u
        key = p.get("label") or p.get("key") or p.get("id")
        if not key:
            raise ValueError("proposal needs label or unit_uid")
        u = _find_unit(self.ledger, key)
        if u is None:
            raise ValueError(f"proposal label does not match a ledger unit: {key}")
        return str(key), u

    def _add_review_evidence(self, s: _State) -> str | None:
        if not s.review:
            return None
        u = s.unit
        doc_id = str(u.context.get("doc_id") or "")
        page = u.context.get("page") or s.proposal.get("page")
        if not doc_id or page is None:
            return None
        quote = f"visual review {s.review.get('verdict')}: {s.review.get('notes') or s.review.get('issues') or ''}"[:500]
        try:
            ev = EvidenceRef(doc_id=doc_id, page=int(page), quote=quote,
                             field_path="visual_review", source="vlm_agent2_visual_review")
        except Exception:
            return None
        if not any(e.evidence_id == ev.evidence_id for e in u.evidence):
            u.evidence.append(ev)
        return ev.evidence_id

    # -- main loop ---------------------------------------------------------------
    def run(self, proposals: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        if self.refresh_structure_cache:
            invalidate_legacy_structure_cache(self.ledger, refresh=True)
        self._states = {}
        order: list[str] = []
        for raw in proposals:
            if not isinstance(raw, Mapping):
                raise ValueError("structure proposal must be an object")
            key, unit = self._match_unit(raw)
            if key in self._states:
                raise ValueError(f"duplicate proposal label: {key}")
            prop = dict(raw)
            unit.repair_count = 0
            unit.round_id = 1
            unit.anchor_map = unit.anchor_map or build_anchor_map(self.ledger).get(_unit_label(unit) or "", {})
            order.append(key)
            self._states[key] = _State(key=key, unit=unit, proposal=prop)
        self.ledger.metadata.setdefault("structure_loop", {})
        self.pending_request = None
        for attempt in range(1, self._max_attempts + 1):
            active = [self._states[k] for k in order if not self._states[k].finalized]
            if not active:
                break
            self._run_attempt(active, attempt)
        summary = self.summarize()
        self.ledger.metadata["structure_loop"] = summary
        return summary

    def _run_attempt(self, active: list[_State], attempt: int) -> None:
        for s in active:
            s.attempt = attempt
            s.route_used = None; s.raw_smiles = None; s.canonical = None
            s.verify = {}; s.hrms = {}; s.compare = {}; s.review = {}
            s.failure = None; s.hrms_failure = None
            s.unit.round_id = attempt
        self._resolve_raw(active)
        self._verify(active)
        self._check_hrms(active)
        self._render(active)
        self._review(active, attempt)
        self._judge_and_repair(active, attempt)

    # -- route resolution --------------------------------------------------------
    def _resolve_raw(self, active: list[_State]) -> None:
        # A proposal may declare an OPSIN name with a template fallback.  Resolve
        # names first (cheaper and deterministic), then fall back once if needed.
        for _ in range(2):
            opsin_states = [s for s in active if not s.failure and not s.raw_smiles
                            and str(s.proposal.get("route") or "") == "opsin"]
            if opsin_states:
                items = [{"id": s.key, "name": str(s.proposal.get("name") or "")} for s in opsin_states]
                if any(not i["name"].strip() for i in items):
                    for s in opsin_states:
                        if not str(s.proposal.get("name") or "").strip():
                            s.failure = "OPSIN_NAME_MISSING"
                    opsin_states = [s for s in opsin_states if not s.failure]
                if not opsin_states:
                    continue
                payload = self.tools.opsin([{"id": s.key, "name": str(s.proposal.get("name") or "")} for s in opsin_states])
                rmap = _result_map(payload)
                for s in opsin_states:
                    row = rmap.get(s.key) or {}
                    data = row.get("data") or {}
                    if row.get("ok") and data.get("status") == "OK" and data.get("smiles"):
                        s.raw_smiles = str(data["smiles"]); s.route_used = "opsin"
                        s.proposal["_opsin_status"] = "OK"
                    else:
                        st = data.get("status") if data else row.get("error_code")
                        s.proposal["_opsin_status"] = st or "ERROR"
                        fb = s.proposal.get("fallback")
                        if isinstance(fb, Mapping):
                            s.proposal = {**s.proposal, **dict(fb)}
                            s.proposal["_fallback_reason"] = f"OPSIN_{st or 'NOT_FOUND'}"
                            s.route_used = None
                        else:
                            s.failure = f"OPSIN_{st or 'NOT_FOUND'}"

            ocsr_states = [s for s in active if not s.failure and not s.raw_smiles
                           and str(s.proposal.get("route") or "") == "ocsr"]
            if ocsr_states:
                items = []
                for s in ocsr_states:
                    img = s.proposal.get("source_crop") or s.proposal.get("compare_crop")
                    if not img:
                        s.failure = "OCSR_CROP_MISSING"
                    else:
                        items.append({"id": s.key, "image": str(img)})
                if items:
                    payload = self.tools.ocsr(items)
                    rmap = _result_map(payload)
                    for s in ocsr_states:
                        if s.failure:
                            continue
                        row = rmap.get(s.key) or {}
                        data = row.get("data") or {}
                        objs = data.get("objects") or []
                        pick = next((o for o in objs if isinstance(o, Mapping) and o.get("smiles")), None)
                        if row.get("ok") and pick is not None:
                            s.raw_smiles = str(pick.get("smiles")); s.route_used = "ocsr"
                            s.proposal["_ocsr_confidence"] = pick.get("confidence")
                            s.proposal["_ocsr_abbreviations"] = pick.get("abbreviations")
                            s.proposal["_ocsr_esmiles"] = pick.get("esmiles")
                            s.proposal["_ocsr_cache_hit"] = bool(data.get("cache_hit"))
                        else:
                            s.failure = "OCSR_" + str(row.get("error_code") or "NO_OBJECT")

            for s in active:
                if s.failure or s.raw_smiles:
                    continue
                route = str(s.proposal.get("route") or "")
                if route in {"template_graft", "vlm_smiles", "smiles", "ocsr"}:
                    raw = s.proposal.get("smiles") or s.proposal.get("template_smiles") or s.proposal.get("raw_smiles")
                    if raw:
                        s.raw_smiles = str(raw)
                        s.route_used = "template_graft" if route == "template_graft" else ("vlm_smiles" if route == "vlm_smiles" else "ocsr" if route == "ocsr" else "smiles")
                    else:
                        s.failure = "STRUCTURE_PROPOSAL_MISSING"
                elif route not in {"opsin"}:
                    s.failure = f"UNKNOWN_ROUTE:{route or 'none'}"
            if not any(s.failure is None and s.raw_smiles is None and str(s.proposal.get("route")) == "opsin" for s in active):
                # all OPSIN names either resolved or became failures/fallbacks
                if not any(s.failure is None and s.raw_smiles is None for s in active):
                    break

    def _verify(self, active: list[_State]) -> None:
        run = [s for s in active if not s.failure and s.raw_smiles]
        if not run:
            return
        items = [{"id": s.key, "smiles": s.raw_smiles,
                  "abbrev": _abbrev_specs(s.proposal.get("abbrev") or s.proposal.get("abbreviations")) or None,
                  "reactants": s.proposal.get("reactants") or s.proposal.get("reactant_smiles")}
                 for s in run]
        for it in items:
            if it["abbrev"] is None:
                it.pop("abbrev")
            if it["reactants"] is None:
                it.pop("reactants")
        payload = self.tools.verify(items)
        rmap = _result_map(payload)
        for s in run:
            row = rmap.get(s.key) or {}
            data = row.get("data") or {}
            s.verify = dict(data)
            if not row.get("ok"):
                s.failure = "VERIFY_" + str(row.get("error_code") or "ERROR")
            elif not data.get("valid"):
                s.failure = "VERIFY_INVALID"
            elif data.get("has_dummy"):
                s.failure = "HAS_DUMMY"
            else:
                s.canonical = str(data.get("canonical_smiles") or "") or None
                if not s.canonical:
                    s.failure = "CANONICAL_SMILES_MISSING"

    def _check_hrms(self, active: list[_State]) -> None:
        run = [s for s in active if s.canonical]
        targets = [s for s in run if s.unit.hrms_target]
        for s in run:
            if not s.unit.hrms_target:
                s.hrms_failure = "HRMS_TARGET_MISSING"
        if not targets:
            return
        items = []
        for s in targets:
            t = s.unit.hrms_target
            it = {"id": s.key, "smiles": s.canonical, "observed_mz": t.get("observed_mz"),
                  "adduct": t.get("adduct") or "[M+H]+"}
            if t.get("observed_formula"):
                it["observed_formula"] = t["observed_formula"]
            if t.get("ppm_tol") is not None:
                it["ppm_tol"] = t["ppm_tol"]
            items.append(it)
        payload = self.tools.check_hrms(items)
        rmap = _result_map(payload)
        for s in targets:
            row = rmap.get(s.key) or {}
            data = row.get("data") or {}
            s.hrms = dict(data)
            if not row.get("ok"):
                s.hrms_failure = "HRMS_" + str(row.get("error_code") or "ERROR")
            elif data.get("status") != "MATCH":
                s.hrms_failure = str(data.get("status") or "MISMATCH")

    def _compare_path(self, s: _State, attempt: int) -> Path:
        return self.compare_dir / f"{_safe_key(self.ledger.paper_id)}_{_safe_key(s.key)}_a{attempt}_ketcher.png"

    def _render(self, active: list[_State]) -> None:
        run = [s for s in active if s.canonical]
        items = []
        for s in run:
            crop = s.proposal.get("compare_crop") or s.proposal.get("source_crop")
            it: dict[str, Any] = {"id": s.key, "smiles": s.canonical, "out": str(self._compare_path(s, s.attempt)),
                                  "label": f"{self.ledger.paper_id} {s.key}", "renderer": "ketcher"}
            if crop:
                it["compare_crop"] = str(crop)
            for k in ("align_template", "rotate", "flip_x", "flip_y"):
                if s.proposal.get(k) is not None:
                    it[k] = s.proposal[k]
            if s.proposal.get("ketcher_dir"):
                it["ketcher_dir"] = s.proposal["ketcher_dir"]
            items.append(it)
        if not items:
            return
        payload = self.tools.render_mol(items)
        rmap = _result_map(payload)
        for s in run:
            row = rmap.get(s.key) or {}
            data = row.get("data") or {}
            s.compare = dict(data)
            if not row.get("ok"):
                s.failure = s.failure or ("RENDER_" + str(row.get("error_code") or "ERROR"))
            else:
                if s.proposal.get("align_template") and not data.get("aligned"):
                    s.failure = s.failure or "TEMPLATE_ALIGN_FAILED"
                if not data.get("compared"):
                    s.failure = s.failure or "COMPARE_NOT_CREATED"

    def _review(self, active: list[_State], attempt: int) -> None:
        run = [s for s in active if s.canonical and s.compare.get("out_path") and
               Path(str(s.compare.get("out_path"))).is_file()]
        if not run:
            return
        items = []
        for s in run:
            items.append({"label": s.key, "page": s.unit.context.get("page") or s.proposal.get("page"),
                          "smiles": s.canonical, "compare_image": s.compare.get("out_path"),
                          "route": s.route_used})
        prompt = P.agent2_review_prompt(paper_id=self.ledger.paper_id, items=items)
        request_id = f"{self.ledger.paper_id}:agent2:review:round{attempt}"
        try:
            resp = self.gateway.ask(request_id, role="agent2_visual", prompt=prompt,
                                    images=[s.compare["out_path"] for s in run],
                                    expect_json=True, schema=P.AGENT2_REVIEW_SCHEMA,
                                    metadata={"labels": [s.key for s in run], "round": attempt})
        except Exception as exc:
            if getattr(exc, "code", "") == "VLM_RESPONSE_PENDING":
                raise
            # A provider error means the visual gate cannot pass; do not crash
            # the deterministic part, record the failure for repair/review.
            for s in run:
                s.review = {"verdict": "MISMATCH", "issues": [f"VLM_REVIEW_ERROR:{exc}"]}
            return
        data = resp.data if isinstance(resp.data, Mapping) else {}
        reviews = data.get("reviews") if isinstance(data.get("reviews"), list) else []
        by_label = {str(r.get("label")): dict(r) for r in reviews if isinstance(r, Mapping)}
        for s in run:
            s.review = by_label.get(s.key) or {"verdict": "MISMATCH", "issues": ["REVIEW_MISSING_FOR_LABEL"]}
            s.review["_request_id"] = request_id
            s.review["_provider"] = resp.provider
            s.review["_model"] = resp.model

    # -- pass/fail + repair -------------------------------------------------------
    def _passes(self, s: _State) -> bool:
        verdict = str(s.review.get("verdict") or "").upper()
        return (not s.failure and not s.hrms_failure and bool(s.canonical) and
                verdict in {"MATCH", "PASS", "OK"} and bool(s.compare.get("out_path")))

    def _judge_and_repair(self, active: list[_State], attempt: int) -> None:
        for s in active:
            if s.failure or s.hrms_failure:
                # If the reviewer explicitly requested RECROP and supplied a bbox,
                # do that before spending a VLM repair turn.
                pass
            if self._passes(s):
                self._finalize_pass(s)
                continue
            if attempt >= self._max_attempts:
                self._finalize_fail(s, "repair_budget_exhausted")
                continue
            # 1) explicit repair proposal in the reviewer payload
            rep = s.review.get("repair") if isinstance(s.review.get("repair"), Mapping) else None
            if rep:
                s.proposal = {**s.proposal, **dict(rep)}
                s.unit.repair_count += 1; s.unit.round_id = attempt + 1
                continue
            # 2) recrop requested by reviewer
            if str(s.review.get("suggested_action") or "").upper() == "RECROP" and s.review.get("recrop_bbox_pdf_points"):
                if self._apply_recrop(s, attempt):
                    continue
            # 3) ask Agent 2 for a structured repair using the compare image + delta
            try:
                outcome = self._request_repair(s, attempt)
            except Exception as exc:
                if getattr(exc, "code", "") == "VLM_RESPONSE_PENDING":
                    raise
                outcome = "error"
            if outcome == "proposed":
                continue
            if outcome == "declined":
                self._finalize_fail(s, "agent2_declined_repair")
                continue
            # no visual image or no repair channel -> deterministic failure
            self._finalize_fail(s, "repair_not_possible")

    def _apply_recrop(self, s: _State, attempt: int) -> bool:
        try:
            bbox = [float(x) for x in s.review.get("recrop_bbox_pdf_points")]
            if len(bbox) != 4:
                return False
            doc_id = str(s.unit.context.get("doc_id") or "")
            pdf = self.pdf_paths.get(doc_id)
            page = s.unit.context.get("page")
            if not pdf or page is None:
                return False
            out = self.crop_dir / f"{_safe_key(self.ledger.paper_id)}_{_safe_key(s.key)}_recrop_a{attempt}.png"
            cache.crop_region(pdf, int(page), bbox, out, padding=2.0, zoom=float(s.proposal.get("recrop_zoom") or 4.5))
            s.proposal["compare_crop"] = str(out)
            s.proposal["source_crop"] = str(out)
            s.proposal["recrop_bbox_pdf_points"] = bbox
            s.proposal["_recrop_history"] = list(s.proposal.get("_recrop_history") or []) + [
                {"attempt": attempt, "bbox": bbox, "path": str(out),
                 "previous_compare": s.compare.get("out_path"),
                 "review": dict(s.review or {})}]
            s.unit.repair_count += 1; s.unit.round_id = attempt + 1
            return True
        except Exception:
            return False

    def _request_repair(self, s: _State, attempt: int) -> str:
        item = {
            "label": s.key, "route": s.proposal.get("route"), "route_used": s.route_used,
            "attempt": attempt, "proposal": {k: v for k, v in s.proposal.items() if not str(k).startswith("_")},
            "failure": s.failure, "hrms_failure": s.hrms_failure,
            "hrms_target": s.unit.hrms_target, "hrms_result": s.hrms,
            "verify_result": s.verify, "visual_review": s.review,
            "compare_image": s.compare.get("out_path"),
            "formula_delta_observed_minus_calc": formula_delta(s.hrms.get("calc_formula"),
                                                                 s.unit.hrms_target.get("observed_formula")),
        }
        images = [s.compare["out_path"]] if s.compare.get("out_path") and Path(str(s.compare["out_path"])).is_file() else []
        req_id = f"{self.ledger.paper_id}:agent2:repair:{_safe_key(s.key)}:round{attempt}"
        resp = self.gateway.ask(req_id, role="agent2_repair", prompt=P.agent2_repair_prompt(paper_id=self.ledger.paper_id, item=item),
                                images=images, expect_json=True, schema=P.AGENT2_REPAIR_SCHEMA,
                                metadata={"label": s.key, "attempt": attempt})
        data = resp.data if isinstance(resp.data, Mapping) else {}
        if data.get("decline"):
            return "declined"
        prop = data.get("proposal")
        if not isinstance(prop, Mapping) or not prop:
            return "error"
        s.proposal = {**s.proposal, **dict(prop)}
        s.proposal["_repair_history"] = list(s.proposal.get("_repair_history") or []) + [
            {"attempt": attempt, "request_id": req_id, "proposal": dict(prop),
             "previous_compare": s.compare.get("out_path"),
             "previous_review": dict(s.review or {}),
             "failure": s.failure, "hrms_failure": s.hrms_failure}]
        s.unit.repair_count += 1; s.unit.round_id = attempt + 1
        return "proposed"

    # -- terminal state writers ---------------------------------------------------
    def _slot_evidence_ids(self, s: _State) -> list[str]:
        eid = self._add_review_evidence(s)
        ids = sorted({e.evidence_id for e in s.unit.evidence if e.evidence_id})
        if eid and eid not in ids:
            ids.append(eid)
        return ids

    def _finalize_pass(self, s: _State) -> None:
        s.finalized = True
        u = s.unit
        ev_ids = self._slot_evidence_ids(s)
        route = s.route_used or "unknown"
        src = {"opsin": "opsin+verify-chem", "template_graft": "template-graft+verify-chem",
               "ocsr": "ocsr+verify-chem", "vlm_smiles": "vlm-smiles+verify-chem"}.get(route, route + "+verify-chem")
        src += "+hrms+ketcher-review"
        u.context["structure_source"] = src
        # A fresh pass completes any pending legacy-cache refresh: provenance now
        # names the new route, and the ledger work queue drops this unit.
        lc = u.context.get("legacy_structure_cache")
        if isinstance(lc, dict) and lc.get("invalidated"):
            lc["refresh_completed"] = True
            lc["refresh_required"] = False
            lc["resolved_by_route"] = route
            lc["resolved_smiles"] = [s.canonical]
            lc["resolved_structure_source"] = src
            lc["resolved_at_attempt"] = s.attempt
        u.context["structure_refresh_required"] = False
        u.context.pop("structure_refresh_reason", None)
        u.context["compare_image"] = s.compare.get("out_path")
        u.context["structure_loop"] = {
            "schema": SCHEMA_LOOP, "status": "verified", "route_used": route,
            "attempt": s.attempt, "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "round_id": int(getattr(u, "round_id", s.attempt) or s.attempt),
            "compare_image": s.compare.get("out_path"),
            "aligned": s.compare.get("aligned"), "renderer": s.compare.get("renderer"),
            "verify": s.verify, "hrms": s.hrms, "visual_review": s.review,
            "route_history": [route],
            "recrop_history": list(s.proposal.get("_recrop_history") or []),
            "repair_history": list(s.proposal.get("_repair_history") or []),
        }
        u.set_slot(SlotName.PRODUCT_STRUCTURE, [s.canonical], state=SlotState.VERIFIED, required=True,
                   evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP")
        h = s.hrms
        u.set_slot(SlotName.HRMS, {
            "label": s.key, "status": h.get("status"),
            "observed_formula": h.get("observed_formula") or u.hrms_target.get("observed_formula"),
            "candidate_ion_formula": h.get("calc_formula"),
            "delta_da": h.get("delta_da"), "delta_ppm": h.get("delta_ppm"),
            "observed_mz": h.get("observed_mz"), "calc_mz": h.get("calc_mz"),
            "adduct": h.get("adduct"), "record_id": None,
        }, state=SlotState.VERIFIED, required=True, evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP")
        hyp = Hypothesis(
            hypothesis_id="hyp-" + digest_of([u.unit_uid, "p4", s.canonical, route]),
            smiles=s.canonical, role="product", origin=f"p4_agent2_{route}",
            status="verified", formula=s.verify.get("formula"),
            observed_formula=h.get("observed_formula") or u.hrms_target.get("observed_formula"),
            delta_da=h.get("delta_da"), delta_ppm=h.get("delta_ppm"), evidence_ids=ev_ids,
            detail={"route_used": route, "attempt": s.attempt,
                    "compare_image": s.compare.get("out_path"),
                    "visual_review": s.review.get("verdict"),
                    "structure_source": src, "round_id": u.round_id,
                    "repair_count": u.repair_count},
        )
        u.add_hypothesis(hyp)
        u.review_packet = None
        if not u.missing_slots():
            u.status, u.stop_reason = "converged", "no_action"
        else:
            u.status, u.stop_reason = "partial", "structure_verified_other_gaps"
        _sync_pending_structure_refresh(self.ledger)

    def _finalize_fail(self, s: _State, reason: str) -> None:
        s.finalized = True
        u = s.unit
        ev_ids = self._slot_evidence_ids(s)
        verify_reason = s.failure or s.hrms_failure or "visual_review_failed"
        u.context["structure_source"] = None
        if s.compare.get("out_path"):
            u.context["compare_image"] = s.compare.get("out_path")
        loop_rec = {
            "schema": SCHEMA_LOOP, "status": "needs_review", "reason": reason,
            "failure": s.failure, "hrms_failure": s.hrms_failure,
            "route_used": s.route_used, "attempt": s.attempt,
            "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "round_id": int(getattr(u, "round_id", s.attempt) or s.attempt),
            "compare_image": s.compare.get("out_path"),
            "verify": s.verify, "hrms": s.hrms, "visual_review": s.review,
            "compare": s.compare,
            "recrop_history": list(s.proposal.get("_recrop_history") or []),
            "repair_history": list(s.proposal.get("_repair_history") or []),
        }
        u.context["structure_loop"] = loop_rec
        if s.canonical:
            u.set_slot(SlotName.PRODUCT_STRUCTURE, [s.canonical], state=SlotState.CONFLICT, required=True,
                       evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP", blockers=[str(verify_reason)])
            hyp = Hypothesis(
                hypothesis_id="hyp-" + digest_of([u.unit_uid, "p4", s.canonical, s.route_used or "unknown"]),
                smiles=s.canonical, role="product", origin=f"p4_agent2_{s.route_used or 'unknown'}",
                status="needs_review", formula=s.verify.get("formula"),
                observed_formula=(s.hrms.get("observed_formula") or u.hrms_target.get("observed_formula")),
                delta_da=s.hrms.get("delta_da"), delta_ppm=s.hrms.get("delta_ppm"), evidence_ids=ev_ids,
                warnings=[str(verify_reason)],
                detail={"attempt": s.attempt, "compare_image": s.compare.get("out_path"),
                        "visual_review": s.review.get("verdict")},
            )
            u.add_hypothesis(hyp)
        else:
            u.set_slot(SlotName.PRODUCT_STRUCTURE, None, state=SlotState.MISSING, required=True,
                       evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP", blockers=[str(verify_reason)])
        if s.hrms:
            u.set_slot(SlotName.HRMS, {
                "label": s.key, "status": s.hrms.get("status"),
                "observed_formula": s.hrms.get("observed_formula"),
                "candidate_ion_formula": s.hrms.get("calc_formula"),
                "delta_da": s.hrms.get("delta_da"), "delta_ppm": s.hrms.get("delta_ppm"),
                "review_packet": True,
            }, state=SlotState.CONFLICT if s.hrms_failure else SlotState.TENTATIVE,
               required=True, evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP",
               blockers=[s.hrms_failure] if s.hrms_failure else [])
        u.status = "needs_review"
        u.stop_reason = f"needs_review:{reason}"
        u.context["review_stop_reason"] = u.stop_reason
        u.review_packet = {
            "schema": "chemex.agent.review-packet.v4", "unit_uid": u.unit_uid,
            "paper_id": u.paper_id, "label": s.key, "review_status": "needs_review",
            "reason": verify_reason, "failure": s.failure, "hrms_failure": s.hrms_failure,
            "candidate_smiles": s.canonical, "candidate_formula": s.verify.get("formula"),
            "hrms_target": dict(u.hrms_target or {}), "hrms_result": dict(s.hrms or {}),
            "visual_review": dict(s.review or {}), "compare_image": s.compare.get("out_path"),
            "recrop_history": s.proposal.get("_recrop_history") or [],
            "repair_history": s.proposal.get("_repair_history") or [],
            "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "questions": ["Is the original crop complete and correctly anchored to this label?",
                          "Does the SI HRMS formula/mz belong to this label, or is the printed formula inconsistent?",
                          "If a proposed structure is shown, should it be accepted, rejected, or corrected?"],
        }

    def summarize(self) -> dict[str, Any]:
        passed = [s for s in self._states.values() if s.finalized and s.unit.status == "converged"]
        failed = [s for s in self._states.values() if s.finalized and s.unit.status == "needs_review"]
        pending = [s for s in self._states.values() if not s.finalized]
        return {
            "schema": SCHEMA_LOOP, "paper_id": self.ledger.paper_id,
            "max_repair_steps": self.max_repair_steps, "max_macro_rounds": self.max_macro_rounds,
            "refresh_structure_cache": bool(self.refresh_structure_cache),
            "structure_refresh_pending": [p["label"] for p in pending_structure_refresh(self.ledger)],
            "proposed": len(self._states), "verified": len(passed), "needs_review": len(failed),
            "pending": len(pending),
            "units": [{"label": s.key, "status": (s.unit.status if s.finalized else "pending"),
                       "structure_refresh_required": bool((s.unit.context or {}).get("structure_refresh_required")),
                       "route_used": s.route_used, "attempt": s.attempt,
                       "repair_count": int(getattr(s.unit, "repair_count", 0) or 0),
                       "round_id": int(getattr(s.unit, "round_id", 1) or 1),
                       "failure": s.failure, "hrms_failure": s.hrms_failure,
                       "compare_image": s.compare.get("out_path"),
                       "review_verdict": s.review.get("verdict")}
                      for s in self._states.values()],
        }


__all__ = ["MAX_MACRO_ROUNDS", "MAX_REPAIR_STEPS", "ToolCLI", "ToolCLIError", "StructureLoop",
           "build_anchor_map", "ledger_summary", "apply_agent1_global", "apply_agent3_prior",
           "invalidate_legacy_structure_cache", "is_legacy_cached_structure",
           "structure_refresh_pending", "pending_structure_refresh", "structure_source_is_fresh",
           "LEGACY_STRUCTURE_REFRESH_BLOCKER", "SCHEMA_STRUCTURE_CACHE",
           "build_reactant_structure_slots", "apply_reactant_proposals",
           "SCHEMA_REACTANT", "REACTANT_STRUCTURE_MISSING", "REACTANT_GROUNDING_MISSING",
           "REACTANT_QUOTE_NOT_GROUNDED", "REACTANT_ATOMS_UNBALANCED",
           "REACTANT_VISUAL_REVIEW_PENDING", "REACTANT_VISUAL_REVIEW_FAILED",
           "REACTANT_PRODUCT_STRUCTURE_MISSING",
           "apply_agent1_audit", "formula_delta"]
