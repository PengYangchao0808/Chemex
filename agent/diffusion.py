"""Beat 2A/2B/2C + explicit-unit-queue deterministic diffusion (P1).

The engine is deliberately not an autonomous LLM loop.  It runs one bounded
action from :mod:`chemex.agent.planner` at a time, records every action on
the ReactionUnit, and stops on missing-slot closure, an evidence conflict, a
budget or two no-increment rounds.
"""
from __future__ import annotations

from collections import Counter, deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping
import hashlib
import re
import time

from . import planner
from .navigator import FakeNavigator, Navigator
from .observer import ActionObserver
from .state import (
    EvidenceRef, Hypothesis, ReactionFamily, ReactionUnit, SlotName, SlotState,
    canonical_json, digest_of, make_unit_uid, to_jsonable, utc_now,
)
from .tools import ToolBelt, ToolOutcome, ToolStatus, annotate_table_structure_eligibility
from .. import auto_extract, conditions, cross_doc


COND_FIELDS = ("solvent", "temperature_c", "time_h", "time_nitrone_min", "reagents",
               "atmosphere", "scale_mmol", "ee", "dr")
COND_LEVEL_ORDER = ("family_shared", "si_general_procedure", "si_specific_step", "table_footnote", "table_row")


def _clean_conditions(d: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(d, Mapping):
        return out
    for k in COND_FIELDS:
        v = d.get(k)
        if v is None or v == "" or v == []:
            continue
        out[k] = v
    return out


def _has_any_conditions(d: Mapping[str, Any] | None) -> bool:
    return bool(d and _clean_conditions(d))


def _add_evidence(unit: ReactionUnit, ev: Mapping[str, Any] | EvidenceRef | None) -> str | None:
    if ev is None:
        return None
    if isinstance(ev, EvidenceRef):
        ref = ev
    else:
        try:
            ref = EvidenceRef.from_dict(dict(ev))
        except Exception:
            return None
    existing = {str(x.evidence_id) for x in unit.evidence if x.evidence_id}
    if str(ref.evidence_id) not in existing:
        unit.evidence.append(ref)
    return str(ref.evidence_id)


def _valid_rdkit_smiles(smiles: str | None) -> tuple[bool, str | None, str | None]:
    if not smiles:
        return False, None, None
    try:
        from rdkit import Chem
        from rdkit.Chem import rdMolDescriptors
        m = Chem.MolFromSmiles(str(smiles))
        if m is None:
            return False, None, None
        return True, Chem.MolToSmiles(m, isomericSmiles=True, canonical=True), rdMolDescriptors.CalcMolFormula(m)
    except Exception:
        return False, None, None


def footnote_safety_check(unit: ReactionUnit, family: ReactionFamily | None) -> dict[str, Any]:
    """Independent read-only pass over footnote definitions.

    Every footnote is run through the existing `auto_extract._conditions`
    characterisation guard.  Raw-parser vs guarded results are compared so that
    an m.p./NMR-derived pseudo negative temperature or time is recorded as
    blocked rather than inherited as a condition.

    Merge semantics: header-level (table default) footnotes are applied first;
    row-marked footnotes (scope="row", e.g. a single-entry exception) are
    applied afterwards and therefore override the header default for fields
    they define.  Legacy refs without a scope keep their original order.
    """
    refs = list(unit.footnote_refs or (family.footnotes if family is not None else []) or [])
    out = {"checked": 0, "accepted": [], "rejected": [], "blocked_characterisation_artefacts": 0,
           "guard_applied": True, "conditions": {}, "evidence": [],
           "merge_policy": "header_default_then_row_specific", "merge_order": []}
    def _scope_rank(ref: Mapping[str, Any]) -> int:
        return 1 if isinstance(ref, Mapping) and str(ref.get("scope") or "").strip().lower() in {"row", "row_specific", "entry"} else 0
    merged: dict[str, Any] = {}
    for ref in sorted(refs, key=_scope_rank):
        if not isinstance(ref, Mapping):
            continue
        text = str(ref.get("text") or ref.get("raw_text") or ref.get("footnote") or "").strip()
        if not text:
            continue
        out["checked"] += 1
        try:
            raw = conditions.parse_conditions(text)
        except Exception:
            raw = {}
        try:
            guarded = auto_extract._conditions(text)
        except Exception:
            guarded = {}
        is_char = conditions.is_characterization_text(text)
        raw_negative = isinstance(raw.get("temperature_c"), (int, float)) and raw["temperature_c"] < 0
        raw_time = raw.get("time_h") is not None
        if is_char and (raw_negative or raw_time or raw.get("temperature_c") is not None):
            out["blocked_characterisation_artefacts"] += 1
        cleaned = _clean_conditions(guarded)
        if cleaned:
            merged.update(cleaned)
            out["merge_order"].append({"marker": ref.get("marker"), "scope": ref.get("scope") or "default"})
            out["accepted"].append({"marker": ref.get("marker"), "scope": ref.get("scope") or "default", "text": text[:500],
                                    "conditions": cleaned,
                                    "evidence": ref.get("evidence") if isinstance(ref.get("evidence"), Mapping) else None})
            if isinstance(ref.get("evidence"), Mapping):
                out["evidence"].append(dict(ref["evidence"]))
        else:
            out["rejected"].append({"marker": ref.get("marker"), "scope": ref.get("scope") or "default", "text": text[:300],
                                    "reason": "characterisation_guard" if is_char else "no_condition_tokens",
                                    "raw": raw})
    out["conditions"] = merged
    return out


def _condition_level_list(unit: ReactionUnit) -> list[tuple[str, dict[str, Any], list[str]]]:
    """Build ordered (low→high) condition levels and register their evidence."""
    ctx = unit.context or {}
    levels: dict[str, dict[str, Any]] = dict(ctx.get("condition_levels") or {})
    # Evidence ids for a level are derived from its evidence dicts.
    out: list[tuple[str, dict[str, Any], list[str]]] = []
    for lvl in COND_LEVEL_ORDER:
        src = levels.get(lvl) or {}
        cond = _clean_conditions(src.get("conditions") or {})
        ids: list[str] = []
        evs = src.get("evidence") or []
        if isinstance(evs, Mapping):
            evs = [evs]
        for ev in evs:
            if not isinstance(ev, Mapping):
                continue
            # Always register the evidence object itself; an evidence_id that
            # is not present in unit.evidence would violate the observer's
            # reference-consistency check.
            raw = ev.get("evidence") if isinstance(ev.get("evidence"), Mapping) else None
            eid = _add_evidence(unit, raw or ev)
            if eid:
                ids.append(str(eid))
        if lvl == "table_row":
            # Table conditions in this project are evidence rows like conditions.time_h.
            for ev in unit.evidence:
                fp = str(ev.field_path or "")
                if fp.startswith("conditions.") or fp in {"conditions.temperature_c", "conditions.solvent", "conditions.time_h"}:
                    if ev.evidence_id and ev.evidence_id not in ids:
                        ids.append(str(ev.evidence_id))
        out.append((lvl, cond, ids))
    return out


def resolve_condition_inheritance(unit: ReactionUnit, family: ReactionFamily | None) -> dict[str, Any]:
    """Apply five-level condition precedence.

    Lowest → highest: family_shared → SI GP → SI specific step → table footnote
    → table row.  Only non-empty fields override; the provenance of every
    field is recorded on the unit for audits.
    """
    ctx = unit.context
    levels = ctx.setdefault("condition_levels", {})
    if family is not None and family.shared_context:
        # family shared is canonical on the parent; keep the unit copy too
        levels["family_shared"] = {"conditions": dict(family.shared_context.get("conditions") or {}),
                                   "evidence": list(family.shared_context.get("evidence") or [])}
    fs = ctx.get("footnote_safety") or {}
    levels["table_footnote"] = {"conditions": dict(fs.get("conditions") or {}), "evidence": list(fs.get("evidence") or [])}
    levels.setdefault("table_row", {"conditions": {}})
    resolved: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    used_ids: set[str] = set()
    for lvl, cond, ids in _condition_level_list(unit):
        for field in COND_FIELDS:
            if field in cond and cond[field] not in (None, "", []):
                resolved[field] = cond[field]
                provenance[field] = {"level": lvl, "value": cond[field], "evidence_ids": ids}
                used_ids.update(ids)
    ctx["condition_inheritance"] = {"order": list(COND_LEVEL_ORDER), "resolved": dict(resolved),
                                    "provenance": provenance, "applied_levels": [x[0] for x in _condition_level_list(unit) if x[1]]}
    slot = unit.ensure_slot(SlotName.CONDITIONS)
    if resolved:
        slot.value = dict(resolved)
        # VLM-transcribed values must stay TENTATIVE even after footnote
        # inheritance; non-VLM units keep the historical VERIFIED behaviour.
        slot.state = SlotState.TENTATIVE if ctx.get("value_state_cap") == "tentative" else SlotState.VERIFIED
        slot.evidence_ids = sorted(used_ids)
        slot.blockers = []
        slot.updated_by = "condition_inheritance"
        slot.confidence = 0.95
    elif slot.required:
        slot.state = SlotState.MISSING
        slot.blockers = ["no_condition_source"]
    elif slot.state != SlotState.VERIFIED:
        slot.state = SlotState.NOT_APPLICABLE
    return ctx["condition_inheritance"]


@dataclass
class PaperDiffusionResult:
    paper_id: str
    status: str
    stop_reason: str | None
    blocked_tables: list[dict[str, Any]] = field(default_factory=list)
    unit_status_counts: dict[str, int] = field(default_factory=dict)
    units_total: int = 0
    actions_attempted: int = 0
    unit_queue_pops: int = 0
    navigator_requests: int = 0
    real_vlm_calls: int = 0
    condition_inheritance: dict[str, Any] = field(default_factory=dict)
    footnote_safety: dict[str, Any] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


class DiffusionEngine:
    def __init__(self, ledger, assets: list[dict[str, Any]], *, toolbelt: ToolBelt, navigator: Navigator,
                 cross_doc_map: Mapping[str, Any] | None = None,
                 general_procedures: list[dict[str, Any]] | None = None,
                 max_actions_per_unit: int = 6, max_no_progress: int = 2):
        self.ledger = ledger
        self.assets = list(assets)
        self.tools = toolbelt
        self.navigator = navigator
        self.observer = ActionObserver()
        self.max_actions_per_unit = int(max_actions_per_unit)
        self.max_no_progress = int(max_no_progress)
        self.families = {f.family_uid: f for f in ledger.families}
        self.assets_by_doc = {a.get("doc_id"): a for a in self.assets}
        self.si_assets = [a for a in self.assets if str(a.get("doc_type") or "").casefold() == "si"]
        self.cmap = cross_doc_map or cross_doc._cached_cross_doc_map(self.assets)
        self.gps = list(general_procedures or cross_doc.extract_general_procedures(self.assets).get("procedures") or [])
        self.scheme_lookup: dict[tuple[str, str], dict[str, Any]] = {}
        for a in self.assets:
            for s in a.get("schemes") or []:
                self.scheme_lookup[(str(a.get("doc_id")), str(s.get("scheme_id")))] = s
        self.action_total = 0
        self.queue_pops = 0
        self._prepared: set[str] = set()

    # ------------------------------------------------------------------
    def _evidence_ids_for(self, unit: ReactionUnit, paths: set[str]) -> list[str]:
        return sorted({str(e.evidence_id) for e in unit.evidence if e.evidence_id and e.field_path in paths})

    def _prepare_unit(self, unit: ReactionUnit) -> None:
        if unit.unit_uid in self._prepared:
            return
        self._prepared.add(unit.unit_uid)
        fam = self.families.get(unit.family_uid)
        unit.context.setdefault("has_si", bool(self.si_assets))
        unit.context.setdefault("doc_id", fam.doc_id if fam else None)
        if not unit.footnote_refs and fam is not None:
            unit.footnote_refs = list(fam.footnotes or [])
        fs = footnote_safety_check(unit, fam)
        unit.context["footnote_safety"] = fs
        # Add any footnote evidence that was accepted (and note it in the unit).
        for ev in fs.get("evidence") or []:
            _add_evidence(unit, ev)
        resolve_condition_inheritance(unit, fam)
        # Beat 2C: CompoundIndex / cross-family structure resolution for labels.
        names: list[str] = []
        for lab in unit.labels:
            rec = self.ledger.compound_index.get(lab)
            if rec is not None and rec.name_text and rec.name_text not in names:
                names.append(rec.name_text)
            entry = (self.cmap.get("labels") or {}).get(lab)
            if entry:
                try:
                    for nm in cross_doc.cleaned_name_candidates(entry):
                        nm = str(nm).strip()
                        if len(nm) >= 12 and nm not in names:
                            names.append(nm)
                except Exception:
                    pass
        if names:
            # Keep at most two names to bound single-name OPSIN attempts.
            unit.context["opsin_candidates"] = names[:2]
            unit.context["cross_family_name_candidates"] = names[:4]

    # ------------------------------------------------------------------
    def _trace(self, unit: ReactionUnit, action: planner.PlannedAction, key: str, outcome: ToolOutcome | None, *,
               delta: dict[str, Any], before: str, after: str, error: str | None = None,
               detail: dict[str, Any] | None = None, elapsed_ms: float | None = None) -> None:
        unit.rounds += 1
        seq = len(unit.trace) + 1
        step = {"step_id": f"{unit.unit_uid}:{seq}", "unit_uid": unit.unit_uid, "seq": seq,
                "round": unit.rounds, "action": action.kind, "action_key": key,
                "input_digest": digest_of(action.args), "outcome": outcome.status if outcome else (error or "ERROR"),
                "delta": to_jsonable(delta), "evidence_refs": [],
                "duration_ms": float(outcome.elapsed_ms if outcome else (elapsed_ms or 0.0)),
                "cache_hit": bool(outcome.cache_hit) if outcome else None,
                "error": error or (outcome.error if outcome else None),
                "detail": to_jsonable(detail or {})}
        # store a TraceStep-compatible object by using a small dataclass-free dict;
        # the serialized unit retains dict traces which is enough for replay.
        unit.trace.append(step)
        unit.action_count += 1
        self.action_total += 1

    def _execute(self, unit: ReactionUnit, action: planner.PlannedAction) -> tuple[ToolOutcome | None, dict[str, Any], str | None]:
        ctx = unit.context
        if action.kind == "VISION_SCHEME":
            doc_id = ctx.get("doc_id") or (self.families.get(unit.family_uid).doc_id if self.families.get(unit.family_uid) else None)
            sid = str(ctx.get("scheme_id") or "")
            scheme = self.scheme_lookup.get((str(doc_id), sid))
            if scheme is None:
                return None, {}, "scheme_not_found"
            asset = self.assets_by_doc.get(str(doc_id)) or {}
            doc_dir = asset.get("_doc_dir") or str(Path(str(asset.get("source_pdf") or ".")).parent)
            outcome = self.tools.vision_scheme(scheme, doc_dir, asset.get("pages") or [])
            if outcome.ok:
                payload = outcome.payload or {}
                objs = list(payload.get("objects") or [])
                ctx["_molparser_objects"] = objs
                ctx["_mcs_needed"] = True
                ctx["vision"] = {"model_version": payload.get("model_version"), "input_sha256": payload.get("input_sha256"),
                                 "device": self.tools.metrics.get("vision_device")}
                products = [o.get("smiles") for o in objs if o.get("role_hint") == "product" and o.get("smiles")]
                reactants = [o.get("smiles") for o in objs if o.get("role_hint") == "reactant" and o.get("smiles")]
                if products:
                    unit.set_slot(SlotName.PRODUCT_STRUCTURE, products, state=SlotState.TENTATIVE, required=True,
                                  updated_by="VISION_SCHEME", confidence=None)
                if reactants:
                    unit.set_slot(SlotName.REACTANT_STRUCTURE, reactants, state=SlotState.TENTATIVE, required=False,
                                  updated_by="VISION_SCHEME")
                unit.context.setdefault("warnings", [])
                unit.context["warnings"].extend(str(w) for w in (outcome.warnings or []))
            else:
                if outcome.status == ToolStatus.UNAVAILABLE.value:
                    ctx["_blocked_reason"] = "MOLPARSER_UNAVAILABLE"
                unit.context.setdefault("warnings", []).append(f"VISION_{outcome.status}:{outcome.error}")
            return outcome, {"objects": len(ctx.get("_molparser_objects") or []), "vision_model": ctx.get("vision")}, None

        if action.kind == "MCS_ANALYZE":
            objs = list(ctx.get("_molparser_objects") or [])
            products = list(dict.fromkeys(str(o.get("smiles")) for o in objs if o.get("role_hint") == "product" and o.get("smiles")))
            reactants = list(dict.fromkeys(str(o.get("smiles")) for o in objs if o.get("role_hint") == "reactant" and o.get("smiles")))
            pv = [s for s in products if _valid_rdkit_smiles(s)[0]]
            rv = [s for s in reactants if _valid_rdkit_smiles(s)[0]]
            if rv and pv:
                out = self.tools.analyze_reaction(rv, pv)
                analysis = out.payload if isinstance(out.payload, dict) else {}
            else:
                out = ToolOutcome("analyze_reaction", ToolStatus.NOT_APPLICABLE.value,
                                  error="no_valid_reactant_or_product_smiles")
                analysis = {}
            obs = self.observer.check_reaction(rv, pv) if rv and pv else self.observer.check_reaction([], [])
            ctx["mcs_analysis"] = {"ok": analysis.get("ok"), "status": analysis.get("status"),
                                   "mapping_source": analysis.get("mapping_source"),
                                   "atom_balance_ok": analysis.get("atom_balance_ok"),
                                   "reaction_smiles": analysis.get("reaction_smiles"),
                                   "warnings": analysis.get("warnings") or []}
            ctx["observer_reaction"] = obs.to_dict()
            ctx["_mcs_needed"] = False
            if pv:
                unit.set_slot(SlotName.PRODUCT_STRUCTURE, pv, state=SlotState.VERIFIED, required=True,
                              updated_by="MCS_ANALYZE")
            else:
                unit.set_slot(SlotName.PRODUCT_STRUCTURE, products or None, state=SlotState.MISSING, required=True,
                              updated_by="MCS_ANALYZE", blockers=["NO_VALID_PRODUCT_SMILES"])
            if rv:
                unit.set_slot(SlotName.REACTANT_STRUCTURE, rv, state=SlotState.VERIFIED, required=False,
                              updated_by="MCS_ANALYZE")
            role_value = {"product": len(pv), "reactant": len(rv), "hint_source": "heuristic_bbox_layout_v1",
                          "reaction_smiles": analysis.get("reaction_smiles")}
            unit.set_slot(SlotName.ROLE, role_value, state=SlotState.TENTATIVE, required=False,
                          updated_by="MCS_ANALYZE")
            if pv:
                hyp = Hypothesis(
                    hypothesis_id="hyp-" + digest_of([unit.unit_uid, "molparser_product", pv[0]]),
                    smiles=pv[0], role="product", origin="vision_molparser",
                    status="verified" if analysis.get("ok") else "tentative",
                    formula=_valid_rdkit_smiles(pv[0])[2], evidence_ids=[e.evidence_id for e in unit.evidence][:5],
                    warnings=list(obs.flags) + list(analysis.get("warnings") or [])[:5],
                    detail={"mapping_source": analysis.get("mapping_source"), "source": "MCS_ANALYZE"},
                )
                unit.add_hypothesis(hyp)
            unit.context.setdefault("warnings", []).extend(list(obs.flags))
            return out, {"reactants": len(rv), "products": len(pv), "mcs_ok": analysis.get("ok"),
                         "mapping_source": analysis.get("mapping_source")}, None

        if action.kind == "VISION_TABLE_STRUCT":
            doc_id = ctx.get("doc_id") or (self.families.get(unit.family_uid).doc_id
                                            if self.families.get(unit.family_uid) else None)
            asset = self.assets_by_doc.get(str(doc_id)) or {}
            outcome = self.tools.bind_table_structure(unit, asset)
            payload = dict(outcome.payload or {})
            ctx["structure_binding"] = payload
            raw_objs = list(payload.get("objects") or [])
            quote = ""
            if raw_objs and isinstance(raw_objs[0], Mapping):
                quote = str(raw_objs[0].get("smiles") or raw_objs[0].get("esmiles") or "")
            quote = (quote or str(payload.get("blocker") or "table_cell_ocsr"))[:500]
            ev = EvidenceRef(doc_id=str(doc_id), page=payload.get("page") or ctx.get("page"),
                             bbox_pdf_points=payload.get("cell_bbox_pdf_points"),
                             quote=quote, table_id=payload.get("table_id") or ctx.get("table_id"),
                             field_path="product_structure", source="table_cell_ocsr")
            eid = _add_evidence(unit, ev)
            slot = unit.ensure_slot(SlotName.PRODUCT_STRUCTURE, required=True)
            slot.required = True
            blockers = list(payload.get("blockers") or [])
            if payload.get("blocker") and payload["blocker"] not in blockers:
                blockers.insert(0, str(payload["blocker"]))
            smi = payload.get("accepted_smiles")
            if smi:
                ok_smi, canonical, _formula = _valid_rdkit_smiles(str(smi))
                if ok_smi and canonical:
                    unit.set_slot(SlotName.PRODUCT_STRUCTURE, [canonical], state=SlotState.TENTATIVE,
                                  required=True, evidence_ids=[eid] if eid else [],
                                  updated_by="VISION_TABLE_STRUCT", blockers=[])
                    slot = unit.slots[SlotName.PRODUCT_STRUCTURE.value]
                else:
                    blockers.append("OCSR_INVALID_SMILES")
            if not smi or blockers:
                # Strict no-promotion: keep the value/state MISSING and record
                # the exact blocker on the slot so it is visible in diffs/audit.
                slot.value = None
                slot.state = SlotState.MISSING
                slot.required = True
                slot.blockers = list(dict.fromkeys(blockers or ["OCSR_UNVERIFIED_NO_INDEPENDENT_CHECK"]))
                slot.evidence_ids = sorted(set(list(slot.evidence_ids or []) + ([eid] if eid else [])))
                slot.updated_by = "VISION_TABLE_STRUCT"
            ctx.setdefault("warnings", [])
            for w in payload.get("warnings") or []:
                if str(w) not in ctx["warnings"]:
                    ctx["warnings"].append(str(w))
            return outcome, {"product_label": payload.get("product_label"),
                             "blocker": slot.blockers[0] if slot.blockers else None,
                             "objects": len(raw_objs), "cache_hit": outcome.cache_hit}, None

        if action.kind == "SI_SLICE":
            label = str(action.args.get("labels", [unit.labels[0] if unit.labels else ""])[0])
            out = self.tools.si_slice_with_gp(label, si_assets=self.si_assets, cross_doc_map=self.cmap,
                                              general_procedures=self.gps)
            if out.ok:
                payload = dict(out.payload or {})
                ev_ids = []
                for ev in out.evidence_refs or []:
                    eid = _add_evidence(unit, ev)
                    if eid:
                        ev_ids.append(eid)
                unit.set_slot(SlotName.SI_EXPERIMENT, {"label": label, "blocks": len(payload.get("blocks") or []),
                                                       "general_procedures": [g.get("gp_id") for g in payload.get("general_procedures") or []],
                                                       "excerpt_chars": len(payload.get("excerpt") or "")},
                              state=SlotState.VERIFIED, required=True, evidence_ids=sorted(set(ev_ids)),
                              updated_by="SI_SLICE")
                gp_cond = _clean_conditions(payload.get("gp_conditions") or {})
                si_cond = _clean_conditions(payload.get("slice_conditions") or {})
                lv = unit.context.setdefault("condition_levels", {})
                if gp_cond:
                    gp_ids = [e.evidence_id for e in unit.evidence if e.field_path in {"si_general_procedure", "general_procedure"}]
                    lv["si_general_procedure"] = {"conditions": gp_cond, "evidence": [e.to_dict() for e in unit.evidence if e.evidence_id in gp_ids]}
                if si_cond:
                    lv["si_specific_step"] = {"conditions": si_cond, "evidence": [e.to_dict() for e in unit.evidence if e.field_path == "si_experiment"]}
                # Now that SI is present, condition inheritance and IUPAC candidates can improve.
                fam = self.families.get(unit.family_uid)
                resolve_condition_inheritance(unit, fam)
                entry = (self.cmap.get("labels") or {}).get(cross_doc._norm_label(label))
                if entry:
                    names = []
                    for nm in cross_doc.cleaned_name_candidates(entry):
                        if len(str(nm)) >= 12:
                            names.append(str(nm))
                    if names:
                        unit.context["opsin_candidates"] = names[:2]
                        unit.context["iupac_candidates"] = names[:2]
                unit.context["si_excerpt"] = str(payload.get("excerpt") or "")[:6000]
            else:
                slot = unit.ensure_slot(SlotName.SI_EXPERIMENT)
                slot.blockers = [out.status]
                unit.context.setdefault("warnings", []).append(f"SI_SLICE_{out.status}")
            return out, {"label": label, "status": out.status}, None

        if action.kind == "OPSIN_SINGLE":
            name = str(action.args.get("name") or "")
            used = list(unit.context.get("_opsin_used_names") or [])
            if name in used:
                return None, {"skipped": "already_used"}, "already_used"
            used.append(name)
            unit.context["_opsin_used_names"] = used
            out = self.tools.opsin_single(name, paper_id=unit.paper_id)
            payload = dict(out.payload or {})
            if out.ok and payload.get("smiles"):
                ok, canonical, formula = _valid_rdkit_smiles(payload.get("smiles"))
                if ok:
                    unit.set_slot(SlotName.PRODUCT_STRUCTURE, [canonical], state=SlotState.VERIFIED, required=True,
                                  updated_by="OPSIN_SINGLE")
                    unit.context["reaction_smiles"] = None
                    hyp = Hypothesis(
                        hypothesis_id="hyp-" + digest_of([unit.unit_uid, "opsin", canonical]),
                        smiles=canonical, role="product", origin="OPSIN_SINGLE", status="verified",
                        formula=formula, evidence_ids=[e.evidence_id for e in unit.evidence if e.field_path == "si_experiment"][:5],
                        detail={"name": name, "name_norm": payload.get("name_norm")},
                    )
                    unit.add_hypothesis(hyp)
                    unit.context["opsin_used"] = payload.get("name_norm") or name
                else:
                    unit.context.setdefault("warnings", []).append("OPSIN_RDKit_INVALID")
            else:
                unit.context.setdefault("warnings", []).append(f"OPSIN_{out.status}:{out.error}")
                # allow the next candidate in a subsequent action, if any
            return out, {"name": name[:120], "opsin_status": out.status}, None

        if action.kind == "HRMS_VERIFY":
            label = str(unit.labels[0] if unit.labels else (action.args.get("labels") or [""])[0])
            pslot = unit.slots.get(SlotName.PRODUCT_STRUCTURE.value)
            val = pslot.value if pslot else None
            smi = None
            if isinstance(val, list) and val:
                smi = str(val[0])
            elif isinstance(val, str):
                smi = val
            if not smi:
                return None, {"skipped": "no_product_structure"}, "no_product_structure"
            obs = self.observer.assess_hrms(unit, si_assets=self.si_assets, label=label, smiles=smi,
                                            cross_doc_map=self.cmap)
            detail = obs.detail
            eid = detail.get("evidence_id") or ""
            if detail.get("new_evidence_ref"):
                _add_evidence(unit, detail["new_evidence_ref"])
            for h in obs.hypotheses:
                unit.add_hypothesis(h)
            if obs.review_packet is not None:
                obs.review_packet["hypotheses"] = [h.to_dict() for h in unit.hypotheses]
                obs.review_packet["hypothesis_count"] = len(unit.hypotheses)
            alignment = detail.get("alignment") or {}
            hstate = alignment.get("status")
            slot = unit.ensure_slot(SlotName.HRMS)
            if hstate == "MATCH":
                slot.value = {"label": label, "status": "MATCH", "observed_formula": alignment.get("observed_formula"),
                              "candidate_ion_formula": alignment.get("candidate_ion_formula"),
                              "delta_da": alignment.get("delta_da"), "delta_ppm": alignment.get("delta_ppm"),
                              "record_id": (alignment.get("label_assignment") or {}).get("record_id")}
                slot.state = SlotState.VERIFIED
                slot.evidence_ids = [eid] if eid else []
                slot.blockers = []
                slot.updated_by = "HRMS_VERIFY"
            elif hstate in {"MISMATCH", "LABEL_AMBIGUOUS"}:
                slot.value = {"label": label, "status": hstate, "observed_formula": alignment.get("observed_formula"),
                              "candidate_ion_formula": alignment.get("candidate_ion_formula"),
                              "delta_da": alignment.get("delta_da"), "delta_ppm": alignment.get("delta_ppm"),
                              "review_packet": True}
                slot.state = SlotState.CONFLICT
                slot.evidence_ids = [eid] if eid else []
                slot.blockers = [str(hstate)]
                slot.updated_by = "HRMS_VERIFY"
                unit.review_packet = obs.review_packet
                unit.context["review_stop_reason"] = f"needs_review:{hstate}"
            else:
                slot.value = {"label": label, "status": hstate or "NO_LABEL_RECORD"}
                slot.state = SlotState.NOT_APPLICABLE
                slot.required = False
                slot.evidence_ids = [eid] if eid else []
                slot.blockers = [str(hstate or "NO_LABEL_RECORD")]
                slot.updated_by = "HRMS_VERIFY"
            return ToolOutcome("HRMS_VERIFY", ToolStatus.OK.value if hstate == "MATCH" else ToolStatus.CONFLICT.value,
                               payload={"alignment": alignment}, elapsed_ms=0.0),                 {"hrms_status": hstate, "label": label, "review_packet": bool(obs.review_packet)}, None

        return None, {}, "unknown_action"

    # ------------------------------------------------------------------
    def _finalize(self, unit: ReactionUnit, reason: str | None = None) -> None:
        ev_obs = self.observer.check_slot_evidence(unit)
        unit.context["evidence_check"] = ev_obs.to_dict()
        if unit.review_packet:
            unit.status = "needs_review"
            unit.stop_reason = str(unit.context.get("review_stop_reason") or "needs_review")
        elif not unit.missing_slots():
            unit.status = "converged"
            unit.stop_reason = "no_action"
        elif unit.context.get("_blocked_reason"):
            unit.status = "blocked"
            unit.stop_reason = f"BLOCKED({unit.context['_blocked_reason']})"
        elif reason == "budget_exhausted":
            unit.status = "partial"
            unit.stop_reason = "budget_exhausted"
        elif reason == "no_progress":
            unit.status = "partial"
            unit.stop_reason = "no_progress"
        else:
            unit.status = "partial"
            unit.stop_reason = "no_action"

    def _handle_blocked_tables(self, result: PaperDiffusionResult) -> None:
        for exp in self.ledger.table_expectations:
            if exp.intent not in {"SCOPE_TABLE", "OPTIMIZATION_TABLE"}:
                continue
            if exp.read_status == "PRESENT_NO_CELLS":
                resp = None
                if hasattr(self.navigator, "read_table"):
                    resp = self.navigator.read_table("", exp.caption, list(exp.labels or []))
                reason = "VLM_UNAVAILABLE" if isinstance(resp, Mapping) and resp.get("status") == "UNAVAILABLE" else "TABLE_UNREADABLE"
                result.blocked_tables.append({"doc_id": exp.doc_id, "table_id": exp.table_id, "page": exp.page,
                                              "caption": exp.caption, "intent": exp.intent,
                                              "read_status": exp.read_status,
                                              "expected_labels": list(exp.labels or []),
                                              "stop_reason": f"BLOCKED({reason})",
                                              "navigator": resp.get("provider") if isinstance(resp, Mapping) else None})
            elif exp.read_status == "CLASSIFIER_REJECTED":
                result.blocked_tables.append({"doc_id": exp.doc_id, "table_id": exp.table_id, "page": exp.page,
                                              "caption": exp.caption, "intent": exp.intent,
                                              "read_status": exp.read_status,
                                              "stop_reason": "BLOCKED(CLASSIFIER_REJECTED)"})
        if hasattr(self.navigator, "requests"):
            result.navigator_requests = len(getattr(self.navigator, "requests") or [])

    def run(self) -> PaperDiffusionResult:
        result = PaperDiffusionResult(self.ledger.paper_id, "partial", None, units_total=len(self.ledger.units))
        # Family-level eligibility must be decided before per-unit planning.
        annotate_table_structure_eligibility(self.ledger)
        self._handle_blocked_tables(result)
        for u in self.ledger.units:
            self._prepare_unit(u)
        q: deque[ReactionUnit] = deque(self.ledger.units)
        nop: Counter[str] = Counter()
        while q:
            unit = q.popleft()
            self.queue_pops += 1
            if unit.status in {"converged", "needs_review", "blocked", "failed"}:
                continue
            if unit.action_count >= self.max_actions_per_unit:
                self._finalize(unit, "budget_exhausted"); continue
            action = planner.next_action(unit)
            if action is None:
                self._finalize(unit); continue
            key = action.action_key(unit.unit_uid)
            tried_keys = set(unit.context.get("_tried_action_keys") or [])
            if key in tried_keys:
                # Idempotence: never execute the same kind/args twice for a unit.
                unit.tried_actions.append(action.kind) if action.kind not in unit.tried_actions else None
                self._finalize(unit); continue
            before = unit.state_digest()
            t0 = time.perf_counter()
            outcome, detail, err = self._execute(unit, action)
            elapsed = (time.perf_counter() - t0) * 1000
            after = unit.state_digest()
            delta = {"state_changed": after != before, "missing_slots": unit.missing_slots()}
            unit.context.setdefault("_tried_action_keys", [])
            unit.context["_tried_action_keys"].append(key)
            if action.kind not in unit.tried_actions:
                unit.tried_actions.append(action.kind)
            # Some executors return synthetic outcomes with zero elapsed; use the
            # wall time of the whole action for metrics.
            if outcome is not None and outcome.elapsed_ms == 0.0:
                outcome.elapsed_ms = elapsed
            self._trace(unit, action, key, outcome, delta=delta, before=before, after=after,
                        error=err, detail=detail, elapsed_ms=elapsed)
            nop[unit.unit_uid] = 0 if after != before else nop[unit.unit_uid] + 1
            if unit.action_count >= self.max_actions_per_unit:
                self._finalize(unit, "budget_exhausted")
            elif nop[unit.unit_uid] >= self.max_no_progress:
                self._finalize(unit, "no_progress")
            elif unit.review_packet:
                self._finalize(unit)
            else:
                q.append(unit)
        for u in self.ledger.units:
            if u.status in {"open", ""}:
                self._finalize(u)
        counts = Counter(u.status for u in self.ledger.units)
        result.unit_status_counts = dict(sorted(counts.items()))
        result.units_total = len(self.ledger.units)
        result.actions_attempted = self.action_total
        result.unit_queue_pops = self.queue_pops
        result.navigator_requests = len(getattr(self.navigator, "requests") or [])
        result.real_vlm_calls = 0
        result.condition_inheritance = {
            "units_with_resolved_conditions": sum(1 for u in self.ledger.units if _has_any_conditions((u.slots.get("conditions").value if u.slots.get("conditions") else None))),
            "level_use": dict(Counter(v.get("level") for u in self.ledger.units for v in ((u.context.get("condition_inheritance") or {}).get("provenance") or {}).values())),
        }
        result.footnote_safety = {
            "units_checked": sum(1 for u in self.ledger.units if (u.context.get("footnote_safety") or {}).get("checked")),
            "accepted": sum(len((u.context.get("footnote_safety") or {}).get("accepted") or []) for u in self.ledger.units),
            "blocked_characterisation_artefacts": sum(int((u.context.get("footnote_safety") or {}).get("blocked_characterisation_artefacts") or 0) for u in self.ledger.units),
        }
        if result.blocked_tables and any(bt.get("stop_reason") == "BLOCKED(VLM_UNAVAILABLE)" for bt in result.blocked_tables):
            result.status, result.stop_reason = "blocked", "BLOCKED(VLM_UNAVAILABLE)"
        elif counts.get("needs_review"):
            result.status, result.stop_reason = "needs_review", "needs_review"
        elif self.ledger.units and counts.get("converged") == len(self.ledger.units):
            result.status, result.stop_reason = "converged", "no_action"
        elif self.ledger.units and counts.get("blocked"):
            result.status, result.stop_reason = "blocked", "has_blocked_units"
        else:
            result.status, result.stop_reason = "partial", "partial"
        return result


def run_paper_diffusion(ledger, assets: list[dict[str, Any]], *, toolbelt: ToolBelt, navigator: Navigator | None = None,
                        cross_doc_map: Mapping[str, Any] | None = None,
                        general_procedures: list[dict[str, Any]] | None = None,
                        max_actions_per_unit: int = 6, max_no_progress: int = 2) -> PaperDiffusionResult:
    nav = navigator if navigator is not None else FakeNavigator()
    engine = DiffusionEngine(ledger, assets, toolbelt=toolbelt, navigator=nav,
                             cross_doc_map=cross_doc_map, general_procedures=general_procedures,
                             max_actions_per_unit=max_actions_per_unit, max_no_progress=max_no_progress)
    return engine.run()


__all__ = ["DiffusionEngine", "PaperDiffusionResult", "run_paper_diffusion",
           "footnote_safety_check", "resolve_condition_inheritance", "COND_LEVEL_ORDER"]
