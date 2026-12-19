"""Pass 1 deterministic ledger builder for ChemEx V2 Agent P0/P1.

No LLM and no database writes happen here.  The ledger reads Docling assets,
builds typed table expectations (including negative exclusions), derives
ReactionUnits from the scope tables or kept Scheme crops, and records the
coverage receipt that later diffusion uses as its contract.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping
import hashlib
import re
import time

from . import anchors, page_bundle
from .state import (
    CompoundIndex, CompoundRecord, EvidenceRef, LayoutComplexity, PaperLedger,
    ReactionFamily, ReactionUnit, SlotName, SlotState, SlotValue, TableExpectation,
    canonical_json, digest_of, make_unit_uid, to_jsonable, utc_now,
)
from .. import auto_extract, cross_doc, table_conditions as tc
from ..parsers import scheme_filter


def _clean(s: Any) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()


def _asset_doc_id(asset: Mapping[str, Any], paper_id: str, index: int) -> str:
    return str(asset.get("doc_id") or f"{paper_id}-doc-{index}")


def _is_characterization_block(block: Mapping[str, Any]) -> bool:
    return str(block.get("section_type") or "").casefold() in {"characterization", "references", "front_matter"}


def _evidence_from_table_row(doc_id: str, ev: Mapping[str, Any], *, table_id: str | None = None) -> EvidenceRef:
    return EvidenceRef(doc_id=doc_id, page=ev.get("page"), bbox_pdf_points=ev.get("bbox_pdf_points"),
                       quote=ev.get("quote"), table_id=ev.get("table_id") or table_id,
                       block_id=ev.get("block_id"), cell_refs=list(ev.get("cell_refs") or []),
                       field_path=ev.get("field_path"), source=ev.get("evidence_type") or "table_conditions")


def _table_caption_evidence(doc_id: str, table: Mapping[str, Any]) -> EvidenceRef:
    return EvidenceRef(doc_id=doc_id, page=table.get("page"), bbox_pdf_points=table.get("bbox_pdf_points"),
                       quote=_clean(table.get("caption")), table_id=table.get("table_id"),
                       field_path="table_caption", source="ledger")


def _shared_context_for_table(asset: Mapping[str, Any], doc_id: str, table: Mapping[str, Any], plan: Mapping[str, Any],
                              *, family_uid: str = "") -> dict[str, Any]:
    """Find the reaction's family-level prose conditions without pulling in characterisation data.

    Only blocks in the same section *before* the table caption are considered;
    each is passed through :func:`auto_extract._conditions` (the existing
    characterisation guard).  A selected prose temperature from the condition
    plan is retained as an explicit family-level witness when the table has no
    numeric temperature column.
    """
    blocks = list(asset.get("blocks") or [])
    caption_idx: int | None = None
    cap_ref = table.get("caption_ref")
    if cap_ref:
        for i, b in enumerate(blocks):
            if b.get("block_id") == cap_ref:
                caption_idx = i; break
    if caption_idx is None:
        needle = _clean(table.get("caption"))[:60].casefold()
        if needle:
            for i, b in enumerate(blocks):
                if str(b.get("text") or "").casefold().startswith(needle):
                    caption_idx = i; break
    if caption_idx is None:
        caption_idx = len(blocks)
    same_section = table.get("section_id")
    candidates: list[dict[str, Any]] = []
    for i, b in enumerate(blocks[:caption_idx]):
        if same_section and b.get("section_id") and b.get("section_id") != same_section:
            continue
        if _is_characterization_block(b):
            continue
        if str(b.get("label") or "").casefold() in {"caption", "page_header", "page_footer", "footnote"}:
            continue
        text = _clean(b.get("text"))
        if not text:
            continue
        cond = auto_extract._conditions(text)
        score = sum(1 for k in ("solvent", "temperature_c", "time_h") if cond.get(k) is not None)
        if score:
            candidates.append({"block": b, "conditions": cond, "index": i, "score": score})
    chosen = None
    if candidates:
        # The closest substantive condition paragraph before the table wins;
        # prefer one that explicitly mentions the reaction/scheme/table.
        def rank(c: dict[str, Any]):
            tx = _clean((c["block"]).get("text")).casefold()
            relevant = int(bool(re.search(r"scheme|table|cycloaddit|reaction|yield|condition", tx)))
            return (1 if relevant else 0, c["score"], c["index"])
        chosen = max(candidates, key=rank)
    shared: dict[str, Any] = {}
    evidence: list[dict[str, Any]] = []
    if chosen:
        shared.update({k: v for k, v in chosen["conditions"].items() if v not in (None, [], "")})
        ev = EvidenceRef(doc_id=doc_id, page=chosen["block"].get("page"), bbox_pdf_points=chosen["block"].get("bbox_pdf_points"),
                         quote=_clean(chosen["block"].get("text"))[:1000], block_id=chosen["block"].get("block_id"),
                         field_path="family_shared_conditions", source="shared_context").to_dict()
        evidence.append(ev)
    # The plan may have selected a numeric temperature from an explicit prose
    # sentence (W217).  Keep that as family-level, not as a table-cell value.
    sel = plan.get("selected_temperature") or {}
    if sel and sel.get("temperature_c") is not None and shared.get("temperature_c") is None:
        shared["temperature_c"] = sel["temperature_c"]
        shared["temperature_source"] = "general_procedure_prose"
        evidence.append(EvidenceRef(doc_id=doc_id, page=sel.get("page"), bbox_pdf_points=sel.get("bbox_pdf_points"),
                                    quote=sel.get("quote"), block_id=sel.get("block_id"),
                                    field_path="family_shared_conditions.temperature_c",
                                    source="general_procedure_prose").to_dict())
    return {"conditions": shared, "evidence": evidence, "candidate_blocks": len(candidates)}


def _row_condition_levels(plan_row: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Split a plan row into genuine table-cell values and non-table prose defaults."""
    c = dict(plan_row.get("conditions") or {})
    table_row: dict[str, Any] = {}
    if plan_row.get("time_h") is not None and c.get("time_source") == "table":
        table_row["time_h"] = plan_row.get("time_h")
    if plan_row.get("time_nitrone_min") is not None:
        table_row["time_nitrone_min"] = plan_row.get("time_nitrone_min")
    if plan_row.get("temperature_c") is not None and c.get("temperature_source") == "table":
        table_row["temperature_c"] = plan_row.get("temperature_c")
    if plan_row.get("solvent"):
        table_row["solvent"] = plan_row.get("solvent")
    if plan_row.get("ee") is not None:
        table_row["ee"] = plan_row.get("ee")
    if plan_row.get("dr") is not None:
        table_row["dr"] = plan_row.get("dr")
    non_table: dict[str, Any] = {}
    if plan_row.get("temperature_c") is not None and c.get("temperature_source") != "table":
        non_table["temperature_c"] = plan_row.get("temperature_c")
    return table_row, non_table


def _table_labels(row: Mapping[str, Any]) -> list[str]:
    raw = list(row.get("labels") or [])
    if not raw and row.get("label"):
        raw = [row.get("label")]
    out = []
    for x in raw:
        lab = anchors.normalize_label(x)
        if lab and lab not in out:
            out.append(lab)
    return out


def _family_complexity(*, caption: str, expectations: list[TableExpectation], source_docs: set[str] | None = None,
                       has_bbox: bool = True) -> tuple[str, list[str]]:
    reasons: list[str] = []
    c = _clean(caption)
    if not c or re.fullmatch(r"(?:scheme|table)\s*[0-9ivx]+[.:]?", c, re.I):
        reasons.append("caption_missing_or_generic")
    if not has_bbox:
        reasons.append("missing_bbox")
    if expectations and any(e.read_status == tc.TableReadStatus.PRESENT_NO_CELLS.value for e in expectations):
        reasons.append("table_without_cells")
    if len(expectations) > 1:
        reasons.append("multi_document_anchor")
    if len(source_docs or set()) > 1:
        reasons.append("multi_document_source")
    return (LayoutComplexity.CLS.value if reasons else LayoutComplexity.SLS.value), reasons


def _make_table_expectations(paper_id: str, assets: list[dict[str, Any]], docs: list[str],
                             plans: dict[str, dict[str, Any]]) -> tuple[list[TableExpectation], dict[tuple[str, str], list[dict[str, Any]]], dict[str, Any]]:
    """Build one TableExpectation for every Docling table; return parsed rows by (doc, table)."""
    out: list[TableExpectation] = []
    rows_by_key: dict[tuple[str, str], list[dict[str, Any]]] = {}
    docs_meta: dict[str, Any] = {}
    for asset, doc_id in zip(assets, docs):
        plan = plans[doc_id]
        scope: dict[str, list[dict[str, Any]]] = {}
        opt: dict[str, list[dict[str, Any]]] = {}
        for row in plan.get("scope_rows") or []:
            scope.setdefault(str(row.get("table_id") or ""), []).append(row)
        for row in plan.get("optimization_rows") or []:
            opt.setdefault(str(row.get("table_id") or ""), []).append(row)
        tables = list(asset.get("tables") or [])
        docs_meta[doc_id] = {"tables": len(tables), "scope_rows": len(plan.get("scope_rows") or []),
                             "optimization_rows": len(plan.get("optimization_rows") or []),
                             "table_statuses": []}
        for table in tables:
            tid = str(table.get("table_id") or "")
            ci = tc.classify_table(table)
            intent = str(ci.get("intent") or TableIntent_OTHER())
            status = str(ci.get("read_status") or tc.TableReadStatus.NOT_ATTEMPTED.value)
            rows = scope.get(tid, []) if intent == tc.TableIntent.SCOPE_TABLE.value else opt.get(tid, [])
            if intent == tc.TableIntent.SCOPE_TABLE.value:
                rows = scope.get(tid, [])
            elif intent == tc.TableIntent.OPTIMIZATION_TABLE.value:
                rows = opt.get(tid, [])
            else:
                rows = []
            reasons = list(ci.get("reason_codes") or [])
            if intent in {tc.TableIntent.SCOPE_TABLE.value, tc.TableIntent.OPTIMIZATION_TABLE.value}:
                if status == tc.TableReadStatus.GRID_PARSED.value and not rows:
                    status = tc.TableReadStatus.CLASSIFIER_REJECTED.value
                    reasons.append("NO_ROWS_PARSED")
                if rows:
                    status = tc.TableReadStatus.GRID_PARSED.value
            labels: list[str] = []
            for r in rows:
                for lab in _table_labels(r):
                    if lab not in labels:
                        labels.append(lab)
            exp = TableExpectation(
                expectation_id=f"{doc_id}:{tid}", table_id=tid, page=table.get("page"), doc_id=doc_id,
                caption=_clean(table.get("caption")), intent=intent, read_status=status,
                expected_rows=len(rows) if rows else None,
                count_confidence="exact" if rows else "unknown", labels=labels, reason_codes=sorted(set(reasons)),
                bbox_pdf_points=table.get("bbox_pdf_points"),
                evidence=[_table_caption_evidence(doc_id, table)],
                footnote_refs=page_bundle.footnote_refs_for_table(table),
            )
            out.append(exp)
            if rows:
                rows_by_key[(doc_id, tid)] = rows
            docs_meta[doc_id]["table_statuses"].append({"table_id": tid, "intent": intent, "read_status": status,
                                                        "rows": len(rows)})
    return out, rows_by_key, docs_meta


def TableIntent_OTHER() -> str:  # tiny helper to avoid an import-time enum leak in this module
    return tc.TableIntent.OTHER.value


def _build_compound_index(paper_id: str, assets: list[dict[str, Any]], docs: list[str],
                          cmap: Mapping[str, Any], all_units: list[ReactionUnit]) -> CompoundIndex:
    index = CompoundIndex()
    labels_map = cmap.get("labels") or {}
    for label, e in labels_map.items():
        lab = anchors.normalize_label(label) or str(label)
        rec = CompoundRecord(label=lab)
        texts: list[str] = []
        for cb in e.get("characterization_blocks") or []:
            doc_id = cb.get("doc_id")
            ev = EvidenceRef(doc_id=doc_id, page=cb.get("page"), bbox_pdf_points=cb.get("bbox_pdf_points"),
                             quote=_clean(cb.get("text"))[:1200], block_id=(cb.get("block_ids") or [None])[0],
                             field_path="characterization", source="characterization_run")
            rec.anchors.append(ev)
            rec.merged_from.append(f"char:{doc_id}:{cb.get('page')}:{(cb.get('block_ids') or [''])[0]}")
            nm = _clean(cb.get("name_text"))
            if nm:
                texts.append(nm)
        for tr in e.get("main_table_rows") or []:
            doc_id = tr.get("doc_id")
            ev = EvidenceRef(doc_id=doc_id, page=tr.get("table_page") or tr.get("page"),
                             bbox_pdf_points=tr.get("row_bbox_pdf_points"), quote=_clean(tr.get("row_text"))[:1000],
                             table_id=tr.get("table_id"), field_path="main_table_row", source="table_row")
            rec.anchors.append(ev)
            rec.merged_from.append(f"table:{doc_id}:{tr.get('table_id')}:{tr.get('row_index')}")
            if tr.get("label"):
                rec.table_row_labels.append(str(tr.get("label")))
        for sr in e.get("scheme_refs") or []:
            doc_id = sr.get("doc_id")
            ev = EvidenceRef(doc_id=doc_id, page=sr.get("page"), quote=_clean(sr.get("caption"))[:500],
                             field_path="scheme_ref", source="scheme_ref")
            rec.anchors.append(ev)
            rec.merged_from.append(f"scheme:{doc_id}:{sr.get('scheme_id')}")
            rec.scheme_ids.append(str(sr.get("scheme_id")))
        rec.hrms_record_ids = [str(r.get("record_id")) for r in e.get("hrms_records") or [] if r.get("record_id")]
        rec.doc_ids = sorted({str(x) for x in e.get("documents") or [] if x})
        rec.occurrences = len(rec.anchors)
        rec.name_text = max(texts, key=len) if texts else None
        rec.ambiguous = len(e.get("characterization_blocks") or []) > 1
        if lab not in index.records:
            index.records[lab] = rec
        else:
            index.records[lab].anchors.extend(rec.anchors)
            index.records[lab].merged_from.extend(rec.merged_from)
            index.records[lab].occurrences += rec.occurrences
    # Add labels that only exist in newly parsed table units (e.g. W200 11a..12g).
    for unit in all_units:
        for lab in unit.labels:
            rec = index.records.get(lab)
            if rec is None:
                rec = CompoundRecord(label=lab)
                index.records[lab] = rec
            existing = {a.evidence_id for a in rec.anchors}
            for ev in unit.anchors:
                if ev.evidence_id not in existing:
                    rec.anchors.append(ev)
                    existing.add(ev.evidence_id)
                    rec.merged_from.append(f"unit:{unit.unit_uid}:{ev.evidence_id}")
            for d in {ev.doc_id for ev in unit.anchors if ev.doc_id}:
                if d not in rec.doc_ids:
                    rec.doc_ids.append(d)
            rec.occurrences = len(rec.anchors)
    # Repeated characterisation blocks can produce the same anchor twice (e.g.
    # W217's 4a appears in a split SI block and a curated slice).  Keep the
    # first occurrence of each evidence id and a de-duplicated provenance list.
    for rec in index.records.values():
        seen: set[str] = set(); anchors_uniq = []
        for ev in rec.anchors:
            key = str(ev.evidence_id or "")
            if key and key not in seen:
                seen.add(key); anchors_uniq.append(ev)
        rec.anchors = anchors_uniq
        rec.merged_from = list(dict.fromkeys(rec.merged_from))
        rec.occurrences = len(rec.anchors)
    index.ambiguous_labels = sorted(k for k, r in index.records.items() if r.ambiguous)
    index.merged_from = [x for r in index.records.values() for x in r.merged_from][:2000]
    return index


def build_paper_ledger(paper_id: str, assets_list: Iterable[Mapping[str, Any]], *, include_schemes: bool = True) -> PaperLedger:
    """Deterministically build the P0 ledger for one paper from its Docling assets."""
    assets = [dict(a) for a in assets_list if isinstance(a, Mapping)]
    docs = [_asset_doc_id(a, paper_id, i) for i, a in enumerate(assets)]
    if not assets:
        return PaperLedger(ledger_id="ldg-" + digest_of([paper_id]), paper_id=paper_id)
    plans: dict[str, dict[str, Any]] = {}
    for asset, doc_id in zip(assets, docs):
        plans[doc_id] = tc.extract_condition_plan(asset)
    expectations, rows_by_key, docs_meta = _make_table_expectations(paper_id, assets, docs, plans)
    exp_by_id = {e.expectation_id: e for e in expectations}
    # Cross-document label index; build once (may parse tables through the same
    # condition plan and can be a few MB for large SI files).
    try:
        cmap = cross_doc.build_cross_doc_map(assets, paper_id=paper_id)
    except Exception as exc:
        cmap = {"labels": {}, "warnings": [f"cross_doc_error:{type(exc).__name__}:{exc}"]}

    # ------------------------------------------------------------------
    # table scope families (deduplicated across main/SI copies)
    # ------------------------------------------------------------------
    families: list[ReactionFamily] = []
    units: list[ReactionUnit] = []
    scope_specs = []
    for asset, doc_id in zip(assets, docs):
        for table in asset.get("tables") or []:
            tid = str(table.get("table_id") or "")
            rows = rows_by_key.get((doc_id, tid)) or []
            if not rows:
                continue
            ci = tc.classify_table(table)
            if ci.get("intent") != tc.TableIntent.SCOPE_TABLE.value:
                continue
            scope_specs.append({"asset": asset, "doc_id": doc_id, "table": table, "rows": rows,
                                "meta": ci, "doc_type": asset.get("doc_type") or ""})
    # main documents first so the primary anchor is main when a copy exists
    scope_specs.sort(key=lambda s: (0 if str(s["doc_type"]).casefold() == "main" else 1, s["doc_id"], str(s["table"].get("table_id"))))
    family_by_key: dict[tuple[Any, ...], ReactionFamily] = {}
    for spec in scope_specs:
        rows = spec["rows"]
        all_labels = tuple(sorted({x for r in rows for x in _table_labels(r)}))
        cap_norm = re.sub(r"^table\s+\S+[.:]?\s*", "", _clean(spec["table"].get("caption")).casefold())
        key = (cap_norm, all_labels)
        exp = exp_by_id.get(f"{spec['doc_id']}:{spec['table'].get('table_id')}")
        if key in family_by_key:
            fam = family_by_key[key]
            if exp is not None:
                fam.table_expectations.append(exp)
                fam.merged_from.append(f"{spec['doc_id']}:{spec['table'].get('table_id')}")
            continue
        primary = spec
        caption = _clean(primary["table"].get("caption"))
        asset = primary["asset"]
        doc_id = primary["doc_id"]
        fid = "fam-" + digest_of([paper_id, "scope_table", doc_id, primary["table"].get("table_id"), list(all_labels)])
        f_anchor = f"{doc_id}:{primary['table'].get('table_id')}"
        shared = _shared_context_for_table(asset, doc_id, primary["table"], plans[doc_id], family_uid=fid)
        fam = ReactionFamily(
            family_uid=fid, paper_id=paper_id, kind="scope_table", anchor=f_anchor, caption=caption,
            doc_id=doc_id, page=primary["table"].get("page"), bbox_pdf_points=primary["table"].get("bbox_pdf_points"),
            shared_context=shared, footnotes=list(exp.footnote_refs) if exp is not None else [], table_expectations=[exp] if exp is not None else [],
            evidence=[_table_caption_evidence(doc_id, primary["table"])], expected_units=len(rows),
            count_confidence="exact", label_ranges=[],
        )
        # header/caption label ranges (for audit)
        ranges = []
        for text in [caption] + [str(h) for h in (primary["meta"].get("headers") or [])]:
            ranges.extend(x["raw"] for x in anchors.extract_label_ranges(text))
        fam.label_ranges = list(dict.fromkeys(ranges))
        fam.layout_complexity, fam.complexity_reasons = _family_complexity(caption=caption, expectations=fam.table_expectations,
                                                                           has_bbox=bool(primary["table"].get("bbox_pdf_points")))
        family_by_key[key] = fam
        families.append(fam)

        # Build units from the primary table's rows.
        for row in rows:
            labels = _table_labels(row)
            entry_raw = str(row.get("entry_raw") or row.get("entry") or "")
            row_anchor = f"row:{row.get('row_index')}:entry:{entry_raw}"
            uid = make_unit_uid(paper_id, f_anchor, row_anchor, labels)
            u = ReactionUnit(unit_uid=uid, paper_id=paper_id, family_uid=fid, labels=labels, row_anchor=row_anchor)
            # Evidence: table cell refs (with doc_id attached)
            for ev in row.get("evidence") or []:
                ref = _evidence_from_table_row(doc_id, ev, table_id=primary["table"].get("table_id"))
                u.add_evidence(ref)
                u.anchors.append(ref)
            u.context.update({"family_anchor": f_anchor, "table_id": primary["table"].get("table_id"),
                              "family_kind": "scope_table",
                              "row_index": row.get("row_index"), "entry": row.get("entry"),
                              "entry_raw": row.get("entry_raw"), "row_text": row.get("row_text"),
                              "doc_id": doc_id, "page": primary["table"].get("page"),
                              "product_label": row.get("product_label") or row.get("label"),
                              "substrate_label": row.get("substrate_label"),
                              "table_caption": caption,
                              "cell_evidence": [to_jsonable(x) for x in (row.get("evidence") or [])],
                              "footnote_markers": row.get("footnote_markers") or {}})
            u.footnote_refs = list(fam.footnotes)
            anchor_ev_ids = [e.evidence_id for e in u.anchors if e.field_path == "product_label"]
            u.set_slot(SlotName.ANCHOR, {"labels": labels, "entry": row.get("entry_raw") or row.get("entry")},
                       state=SlotState.VERIFIED, required=True, evidence_ids=anchor_ev_ids, updated_by="ledger")
            u.set_slot(SlotName.ROLE, "scope", state=SlotState.VERIFIED, required=False,
                       evidence_ids=[fam.evidence[0].evidence_id] if fam.evidence else [], updated_by="ledger")
            u.set_slot(SlotName.PRODUCT_STRUCTURE, None, state=SlotState.MISSING, required=True, updated_by="ledger")
            u.set_slot(SlotName.REACTANT_STRUCTURE, None, state=SlotState.MISSING, required=False, updated_by="ledger")
            u.set_slot(SlotName.R_GROUPS, None, state=SlotState.NOT_APPLICABLE, required=False, updated_by="ledger")
            # conditions are filled by diffusion's 5-level inheritance; initial MISSING required only if any evidence exists
            has_cond_source = bool(shared.get("conditions")) or bool(row.get("time_h") is not None or row.get("temperature_c") is not None or row.get("solvent"))
            u.set_slot(SlotName.CONDITIONS, None, state=SlotState.MISSING if has_cond_source else SlotState.NOT_APPLICABLE,
                       required=has_cond_source, updated_by="ledger")
            if row.get("yield_value") is not None:
                y_ev = [e.evidence_id for e in u.evidence if e.field_path == "yield_value"]
                u.set_slot(SlotName.YIELD, {"value": row.get("yield_value"), "raw": row.get("yield_raw")},
                           state=SlotState.VERIFIED, required=True, evidence_ids=y_ev, updated_by="ledger")
            else:
                u.set_slot(SlotName.YIELD, None, state=SlotState.NOT_REPORTED, required=False, updated_by="ledger")
            has_si = any(str(a.get("doc_type") or "").casefold() == "si" for a in assets)
            u.context["has_si"] = has_si
            # Only hunt SI when a label anchor exists and the table did not already
            # supply a complete condition/yield row.  For W217/W200 the table is
            # self-contained; for scheme-level units SI may be useful.
            si_required = bool(has_si and labels and not has_cond_source)
            u.set_slot(SlotName.SI_EXPERIMENT, None,
                       state=SlotState.MISSING if si_required else SlotState.NOT_APPLICABLE,
                       required=si_required, updated_by="ledger")
            hrms_required = bool(has_si and labels and any(str(l) in (cmap.get("labels") or {}) and (cmap["labels"][str(l)].get("hrms_records") or []) for l in labels))
            u.set_slot(SlotName.HRMS, None,
                       state=SlotState.MISSING if hrms_required else SlotState.NOT_APPLICABLE,
                       required=hrms_required, updated_by="ledger")
            u.context["condition_levels"] = {
                "family_shared": shared,
                "table_row": {"conditions": _row_condition_levels(row)[0], "row": row},
                "table_footnote": {"footnotes": [to_jsonable(x) for x in (exp.footnote_refs if exp else [])]},
            }
            u.status = "open"
            units.append(u)

    # ------------------------------------------------------------------
    # scheme families: primary unit source when no parsed scope-table rows
    # ------------------------------------------------------------------
    scheme_meta: dict[str, Any] = {}
    if include_schemes:
        for asset, doc_id in zip(assets, docs):
            if any(f.doc_id == doc_id for f in families):
                # scope table already supplies the reaction rows for this document;
                # scheme_filter is still recorded below as context/coverage.
                pass
            try:
                sf = scheme_filter.filter_scheme_candidates(asset)
            except Exception as exc:
                scheme_meta[doc_id] = {"error": f"{type(exc).__name__}: {exc}"}
                continue
            scheme_meta[doc_id] = {"counts": sf.get("counts"), "kept": len(sf.get("candidates") or []),
                                   "reason_counts": sf.get("reason_counts") or {}}
            # If a parsed scope table covers this document, its rows are the
            # account; the kept schemes remain supporting context only.
            if any(f.doc_id == doc_id for f in families):
                continue
            for rec in sf.get("candidates") or []:
                sid = str(rec.get("scheme_id") or "")
                caption = _clean(rec.get("caption"))
                fid = "fam-" + digest_of([paper_id, "scheme", doc_id, sid])
                f_anchor = f"{doc_id}:{sid}"
                guess_labels: list[str] = []
                known = set((cmap.get("labels") or {}).keys())
                # Do not treat bare numbers in a caption ("Figure 1", "4-isoxazolines")
                # as compound labels merely because the paper also has compounds 4/5.
                # Only compound-like labels (3ai, 1b, ...) are accepted here.
                for m in anchors.extract_label_mentions(caption, known_labels=None):
                    if m["label"] in known:
                        guess_labels.append(m["label"])
                guess_labels = sorted(set(guess_labels), key=anchors.label_sort_key)
                fam = ReactionFamily(
                    family_uid=fid, paper_id=paper_id, kind="scheme", anchor=f_anchor, caption=caption,
                    doc_id=doc_id, page=rec.get("page"), bbox_pdf_points=rec.get("bbox_pdf_points"),
                    shared_context={"conditions": {}, "evidence": []}, footnotes=[], table_expectations=[],
                    evidence=[EvidenceRef(doc_id=doc_id, page=rec.get("page"), bbox_pdf_points=rec.get("bbox_pdf_points"),
                                          quote=caption, field_path="scheme", source="scheme_filter")],
                    expected_units=1, count_confidence="lower_bound", label_ranges=[], source_scheme_ids=[sid],
                )
                fam.layout_complexity, fam.complexity_reasons = _family_complexity(caption=caption, expectations=[],
                                                                                   has_bbox=bool(rec.get("bbox_pdf_points")))
                families.append(fam)
                uid = make_unit_uid(paper_id, f_anchor, f"scheme:{sid}", guess_labels)
                u = ReactionUnit(unit_uid=uid, paper_id=paper_id, family_uid=fid, labels=guess_labels,
                                 row_anchor=f"scheme:{sid}")
                for ev in fam.evidence:
                    u.add_evidence(ev); u.anchors.append(ev)
                u.context.update({"family_anchor": f_anchor, "scheme_id": sid, "page": rec.get("page"),
                                  "family_kind": "scheme",
                                  "doc_id": doc_id,
                                  "image_path": rec.get("image_path"), "caption": caption,
                                  "reason": rec.get("reason"), "caption_kind": rec.get("caption_kind"),
                                  "kind": rec.get("kind"), "scheme": rec.get("scheme") or {},
                                  "condition_levels": {"family_shared": {"conditions": {}, "evidence": []}}})
                u.set_slot(SlotName.ANCHOR, {"scheme_id": sid, "labels": guess_labels}, state=SlotState.VERIFIED,
                           required=True, evidence_ids=[e.evidence_id for e in fam.evidence], updated_by="ledger")
                u.set_slot(SlotName.ROLE, None, state=SlotState.TENTATIVE, required=False, updated_by="ledger")
                u.set_slot(SlotName.PRODUCT_STRUCTURE, None, state=SlotState.MISSING, required=True, updated_by="ledger")
                u.set_slot(SlotName.REACTANT_STRUCTURE, None, state=SlotState.MISSING, required=False, updated_by="ledger")
                u.set_slot(SlotName.R_GROUPS, None, state=SlotState.NOT_APPLICABLE, required=False, updated_by="ledger")
                u.set_slot(SlotName.CONDITIONS, None, state=SlotState.NOT_APPLICABLE, required=False, updated_by="ledger")
                u.set_slot(SlotName.YIELD, None, state=SlotState.NOT_REPORTED, required=False, updated_by="ledger")
                has_si = any(str(a.get("doc_type") or "").casefold() == "si" for a in assets)
                si_required = bool(has_si and guess_labels)
                u.set_slot(SlotName.SI_EXPERIMENT, None, state=SlotState.MISSING if si_required else SlotState.NOT_APPLICABLE,
                           required=si_required, updated_by="ledger")
                hrms_required = bool(has_si and any(str(l) in (cmap.get("labels") or {}) and (cmap["labels"][str(l)].get("hrms_records") or []) for l in guess_labels))
                u.set_slot(SlotName.HRMS, None, state=SlotState.MISSING if hrms_required else SlotState.NOT_APPLICABLE,
                           required=hrms_required, updated_by="ledger")
                units.append(u)

    # Deduplicate units by UID while preserving first occurrence.
    seen_units: set[str] = set(); uniq_units: list[ReactionUnit] = []
    for u in units:
        if u.unit_uid not in seen_units:
            seen_units.add(u.unit_uid); uniq_units.append(u)
    units = uniq_units

    index = _build_compound_index(paper_id, assets, docs, cmap, units)

    # ------------------------------------------------------------------
    # coverage receipt
    # ------------------------------------------------------------------
    tables_by_intent: dict[str, int] = {}
    tables_by_status: dict[str, int] = {}
    for e in expectations:
        tables_by_intent[e.intent] = tables_by_intent.get(e.intent, 0) + 1
        tables_by_status[e.read_status] = tables_by_status.get(e.read_status, 0) + 1
    silent_zero = 0
    for e in expectations:
        if e.intent in {tc.TableIntent.SCOPE_TABLE.value, tc.TableIntent.OPTIMIZATION_TABLE.value}:
            if e.read_status == tc.TableReadStatus.GRID_PARSED.value and not e.expected_rows:
                silent_zero += 1
            if e.read_status in {tc.TableReadStatus.NOT_ATTEMPTED.value, ""}:
                silent_zero += 1
            if e.read_status == tc.TableReadStatus.PRESENT_NO_CELLS.value:
                # blocked explicitly; not silent
                pass
    unknowns = [e for e in expectations if e.count_confidence == "unknown" and e.intent in {tc.TableIntent.SCOPE_TABLE.value, tc.TableIntent.OPTIMIZATION_TABLE.value}]
    expected_by_family = {f.family_uid: (f.expected_units, f.count_confidence) for f in families}
    unexplained = []
    for f in families:
        if f.count_confidence == "exact":
            n_units = sum(1 for u in units if u.family_uid == f.family_uid)
            if f.expected_units is not None and n_units != f.expected_units:
                unexplained.append({"family_uid": f.family_uid, "expected_units": f.expected_units,
                                    "actual_units": n_units, "reason": "expected_count_mismatch"})
    layout_counts = {"SLS": sum(1 for f in families if f.layout_complexity == "SLS"),
                     "CLS": sum(1 for f in families if f.layout_complexity == "CLS")}
    coverage = {
        "documents": len(assets), "pages": sum(int(a.get("page_count") or 0) for a in assets),
        "kept_schemes": sum(int((scheme_meta.get(d) or {}).get("kept") or 0) for d in docs),
        "tables_total": len(expectations), "tables_by_intent": dict(sorted(tables_by_intent.items())),
        "tables_by_status": dict(sorted(tables_by_status.items())),
        "scope_table_families": sum(1 for f in families if f.kind == "scope_table"),
        "scheme_families": sum(1 for f in families if f.kind == "scheme"),
        "families_total": len(families), "units_total": len(units),
        "units_by_family_kind": {k: sum(1 for f in families if f.kind == k for u in units if u.family_uid == f.family_uid)
                                  for k in ("scope_table", "scheme")},
        "expected_exact_units": sum(f.expected_units or 0 for f in families if f.count_confidence == "exact"),
        "expected_lower_bound_units": sum(f.expected_units or 0 for f in families if f.count_confidence == "lower_bound"),
        "unknown_expected_families": sum(1 for f in families if f.count_confidence == "unknown"),
        "unknown_expected_tables": len(unknowns),
        "labels_indexed": len(index.records), "ambiguous_labels": list(index.ambiguous_labels),
        "silent_zero": silent_zero, "unexplained_expected_units": unexplained,
        "layout_complexity": layout_counts,
        "no_table_expected": len(expectations) == 0,
        "table_presence": (tc.TableReadStatus.NO_TABLE_EXPECTED.value if len(expectations) == 0 else "TABLES_PRESENT"),
    }
    uncertainties: list[dict[str, Any]] = []
    for e in expectations:
        if e.read_status == tc.TableReadStatus.PRESENT_NO_CELLS.value:
            uncertainties.append({"kind": "table_present_no_cells", "table_id": e.table_id, "doc_id": e.doc_id,
                                   "page": e.page, "caption": e.caption, "intent": e.intent,
                                   "required_reader": "VLM_OR_VISION_TABLE_READER"})
        if e.read_status == tc.TableReadStatus.CLASSIFIER_REJECTED.value:
            uncertainties.append({"kind": "table_classifier_rejected", "table_id": e.table_id, "doc_id": e.doc_id,
                                   "page": e.page, "caption": e.caption, "intent": e.intent,
                                   "reason_codes": e.reason_codes})
    for lab in index.ambiguous_labels:
        rec = index.records.get(lab)
        uncertainties.append({"kind": "label_ambiguous", "label": lab, "occurrences": rec.occurrences if rec else 0})
    for f in families:
        if f.layout_complexity == "CLS":
            uncertainties.append({"kind": "layout_complexity_CLS", "family_uid": f.family_uid,
                                   "reasons": f.complexity_reasons})
            break  # one compact entry is enough; full details live on families
    ledger_id = "ldg-" + digest_of([paper_id, sorted((a.get("doc_id"), a.get("pdf_sha256")) for a in assets)])
    ledger = PaperLedger(
        ledger_id=ledger_id, paper_id=paper_id,
        documents=[{"doc_id": d, "doc_type": a.get("doc_type"), "page_count": a.get("page_count"),
                    "source_pdf": a.get("source_pdf"), "pdf_sha256": a.get("pdf_sha256")} for a, d in zip(assets, docs)],
        families=families, units=units, compound_index=index, table_expectations=expectations,
        coverage=coverage, uncertainties=uncertainties, layout_complexity=layout_counts,
        metadata={"docs": docs_meta, "scheme_filter": scheme_meta, "cross_doc_counts": cmap.get("counts") or {},
                  "cross_doc_warnings": cmap.get("warnings") or [], "page_bundle_count": sum(int(a.get("page_count") or 0) for a in assets)},
    )
    return ledger


_VLM_COND_FIELDS = ("solvent", "temperature_c", "time_h", "time_nitrone_min", "reagents",
                    "atmosphere", "scale_mmol", "ee", "dr")


def _vlm_footnote_ref(*, marker: str, text: str, scope: str, doc_id: str, page: Any,
                      bbox: list[float] | None, table_id: str, task_id: str) -> dict[str, Any]:
    """One transcribed footnote reference; scope is header default or row override."""
    ev = EvidenceRef(doc_id=doc_id, page=page, bbox_pdf_points=bbox, quote=text[:1000],
                     table_id=table_id, field_path="footnote", source="dsh_skill")
    return {"marker": marker, "text": text, "raw_text": text, "scope": scope,
            "table_id": table_id, "page": page, "bbox_pdf_points": bbox, "block_id": None,
            "vlm_task_id": task_id, "evidence": ev.to_dict()}


def _refresh_vlm_accounting(ledger: PaperLedger, resolved: set[tuple[str | None, str]]) -> None:
    """Recompute derived coverage and clear stale PRESENT_NO_CELLS uncertainties."""
    cov = ledger.coverage
    by_status: dict[str, int] = {}
    by_intent: dict[str, int] = {}
    silent_zero = 0
    unknown_expected = 0
    for exp in ledger.table_expectations:
        by_status[exp.read_status] = by_status.get(exp.read_status, 0) + 1
        by_intent[exp.intent] = by_intent.get(exp.intent, 0) + 1
        if exp.intent in {tc.TableIntent.SCOPE_TABLE.value, tc.TableIntent.OPTIMIZATION_TABLE.value}:
            if exp.read_status == tc.TableReadStatus.GRID_PARSED.value and not exp.expected_rows:
                silent_zero += 1
            if exp.read_status in {tc.TableReadStatus.NOT_ATTEMPTED.value, ""}:
                silent_zero += 1
            if exp.count_confidence == "unknown":
                unknown_expected += 1
    cov["tables_by_status"] = dict(sorted(by_status.items()))
    cov["tables_by_intent"] = dict(sorted(by_intent.items()))
    cov["silent_zero"] = silent_zero
    cov["unknown_expected_tables"] = unknown_expected
    cov["no_table_expected"] = len(ledger.table_expectations) == 0
    cov["table_presence"] = (tc.TableReadStatus.NO_TABLE_EXPECTED.value if not ledger.table_expectations
                             else "TABLES_PRESENT")
    # recount_ledger only refreshes unit/family aggregates; table status and
    # uncertainties are refreshed here so the audit cannot still claim no-cells.
    recount_ledger(ledger)
    ledger.uncertainties = [
        u for u in ledger.uncertainties
        if not (u.get("kind") == "table_present_no_cells"
                and (u.get("doc_id"), u.get("table_id")) in resolved)
    ]


def attach_skill_table_rows(ledger: PaperLedger, asset: Mapping[str, Any], expectation: TableExpectation,
                            result: Mapping[str, Any], *, task_id: str) -> dict[str, Any]:
    """Attach validated DSH Skill table rows as entry-only scope units.

    VLM text never becomes a compound label or a structure: rows without an
    explicitly expected label stay label-less, PRODUCT_STRUCTURE is MISSING,
    and data slots are capped at TENTATIVE.  Footnote semantics: header-level
    footnotes (e.g. a) are defaults for every row; row-marked footnotes
    (e.g. b on entry 9) are applied after them and therefore override.
    """
    if expectation.read_status == tc.TableReadStatus.VLM_PARSED.value:
        return {"families": 0, "units": 0, "tentative": 0, "warnings": [], "blockers": [],
                "duplicate_skill_result": True}
    rows = list(result.get("rows") or [])
    if not rows:
        return {"families": 0, "units": 0, "tentative": 0,
                "warnings": ["EMPTY_VLM_TABLE"], "blockers": ["EMPTY_TABLE"]}
    footnotes = {str(k).strip(): str(v).strip() for k, v in (result.get("footnotes") or {}).items()
                 if str(k).strip() and str(v).strip()}
    validation = dict(result.get("validation") or {})
    scopes = dict(validation.get("footnote_scopes") or {})
    header_markers = [str(m) for m in (scopes.get("header") or []) if str(m) in footnotes]
    row_scopes = {str(k): [str(m) for m in (v or [])] for k, v in (scopes.get("row") or {}).items()}
    if not scopes and footnotes:
        # Direct callers without scope metadata: treat all as table-level
        # defaults rather than guessing which row owns an exception.
        header_markers = list(footnotes)
    doc_id = str(expectation.doc_id or asset.get("doc_id") or "")
    paper_id = ledger.paper_id
    table_id = str(expectation.table_id or "")
    page = expectation.page
    bbox = expectation.bbox_pdf_points
    if bbox is None and expectation.evidence:
        bbox = expectation.evidence[0].bbox_pdf_points
    caption = expectation.caption or ""
    fid = "fam-" + digest_of([paper_id, "dsh_skill_scope_table", doc_id, table_id, task_id])
    f_anchor = f"{doc_id}:{table_id}"
    warnings: list[str] = []
    header_refs = [_vlm_footnote_ref(marker=m, text=footnotes[m], scope="header", doc_id=doc_id,
                                     page=page, bbox=bbox, table_id=table_id, task_id=task_id)
                   for m in header_markers]
    fam_ev = EvidenceRef(doc_id=doc_id, page=page, bbox_pdf_points=bbox, quote=caption[:500],
                         table_id=table_id, field_path="vlm_table", source="dsh_skill")
    fam = ReactionFamily(
        family_uid=fid, paper_id=paper_id, kind="scope_table", anchor=f_anchor, caption=caption,
        doc_id=doc_id, page=page, bbox_pdf_points=bbox, layout_complexity=LayoutComplexity.SLS.value,
        shared_context={"conditions": {}, "evidence": [], "source": "dsh_skill", "vlm_task_id": task_id},
        footnotes=[dict(r) for r in header_refs], table_expectations=[expectation],
        expected_units=len(rows), count_confidence="lower_bound", evidence=[fam_ev],
    )
    units: list[ReactionUnit] = []
    unit_uids: list[str] = []
    all_labels: list[str] = []
    for idx, row in enumerate(rows, start=1):
        entry = str(row.get("entry") or "").strip()
        labels: list[str] = []
        for raw_label in row.get("labels") or []:
            lab = anchors.normalize_label(raw_label)
            if lab and lab not in labels:
                labels.append(lab)
            if lab and lab not in all_labels:
                all_labels.append(lab)
        row_ev = EvidenceRef(doc_id=doc_id, page=page, bbox_pdf_points=bbox, table_id=table_id,
                             field_path="vlm_table_row", source="dsh_skill",
                             quote=str(row.get("row_text") or f"entry={entry} | yield={row.get('yield_raw') or ''}")[:500])
        row_anchor = f"vlm:{task_id}:row:{entry}"
        uid = make_unit_uid(paper_id, f_anchor, row_anchor, labels)
        markers = [str(m) for m in row.get("footnote_markers") or []]
        specific = [m for m in (row_scopes.get(entry) or []) if m in footnotes and m not in header_markers]
        refs = [dict(r) for r in header_refs] + [
            _vlm_footnote_ref(marker=m, text=footnotes[m], scope="row", doc_id=doc_id, page=page,
                              bbox=bbox, table_id=table_id, task_id=task_id) for m in specific]
        parsed_cond = row.get("parsed_conditions") if isinstance(row.get("parsed_conditions"), Mapping) else {}
        row_cond = {k: parsed_cond[k] for k in _VLM_COND_FIELDS
                    if k in parsed_cond and parsed_cond[k] not in (None, "", [])}
        if str(row.get("conditions") or "").strip() and not row_cond:
            warnings.append(f"VLM_CONDITION_UNPARSED:{entry}")
        row_text = " | ".join(x for x in (
            f"entry {entry}",
            ("labels " + ",".join(labels)) if labels else "",
            f"yield {row.get('yield_raw')}" if row.get("yield_raw") else "",
            str(row.get("conditions") or "").strip(),
        ) if x)
        u = ReactionUnit(unit_uid=uid, paper_id=paper_id, family_uid=fid, labels=labels,
                         row_anchor=row_anchor, footnote_refs=refs)
        u.add_evidence(row_ev)
        u.anchors.append(row_ev)
        u.context.update({
            "family_anchor": f_anchor, "table_id": table_id, "family_kind": "scope_table",
            "row_index": idx, "entry": entry, "entry_raw": entry, "row_text": row_text,
            "doc_id": doc_id, "page": page, "product_label": labels[0] if labels else None,
            "substrate_label": None, "table_caption": caption,
            "footnote_markers": markers, "vlm_task_id": task_id, "vlm_origin": True,
            "value_state_cap": "tentative", "source": "dsh_skill",
            "vlm_validation": {"warnings": list(validation.get("warnings") or []),
                               "disallowed_fields_removed": list(validation.get("disallowed_fields_removed") or []),
                               "footnote_scopes": scopes},
            "condition_levels": {"table_row": {"conditions": row_cond, "evidence": [row_ev.to_dict()]}},
            "warnings": [],
        })
        if warnings:
            u.context["warnings"].extend(w for w in warnings if w.endswith(f":{entry}"))
        u.set_slot(SlotName.ANCHOR, {"labels": labels, "entry": entry, "table_entry": entry, "source": "dsh_skill"},
                   state=SlotState.TENTATIVE, required=True, evidence_ids=[row_ev.evidence_id], updated_by="DSH_SKILL")
        u.set_slot(SlotName.ROLE, "scope", state=SlotState.TENTATIVE, required=False,
                   evidence_ids=[row_ev.evidence_id], updated_by="DSH_SKILL")
        u.set_slot(SlotName.PRODUCT_STRUCTURE, None, state=SlotState.MISSING, required=True, updated_by="ledger")
        u.set_slot(SlotName.REACTANT_STRUCTURE, None, state=SlotState.MISSING, required=False, updated_by="ledger")
        u.set_slot(SlotName.R_GROUPS, None, state=SlotState.NOT_APPLICABLE, required=False, updated_by="ledger")
        has_cond_source = bool(row_cond or refs)
        u.set_slot(SlotName.CONDITIONS, None, state=SlotState.MISSING if has_cond_source else SlotState.NOT_APPLICABLE,
                   required=has_cond_source, updated_by="ledger")
        if row.get("yield_value") is not None:
            u.set_slot(SlotName.YIELD, {"value": row.get("yield_value"), "raw": row.get("yield_raw"),
                                         "source": "dsh_skill"}, state=SlotState.TENTATIVE, required=True,
                       evidence_ids=[row_ev.evidence_id], updated_by="DSH_SKILL")
        else:
            u.set_slot(SlotName.YIELD, None, state=SlotState.NOT_REPORTED, required=False, updated_by="ledger")
        # VLM table text never triggers label-scoped SI/HRMS in this phase.
        u.set_slot(SlotName.SI_EXPERIMENT, None, state=SlotState.NOT_APPLICABLE, required=False, updated_by="ledger")
        u.set_slot(SlotName.HRMS, None, state=SlotState.NOT_APPLICABLE, required=False, updated_by="ledger")
        u.status = "open"
        units.append(u); unit_uids.append(uid)
    expectation.read_status = tc.TableReadStatus.VLM_PARSED.value
    expectation.read_via = "dsh_skill"
    expectation.skill_task_id = task_id
    expectation.expected_rows = len(rows)
    expectation.count_confidence = "lower_bound"
    expectation.labels = sorted(set(all_labels), key=anchors.label_sort_key)
    expectation.reason_codes = sorted(set(list(expectation.reason_codes or []) + [f"VLM_PARSED:{task_id}"]))
    expectation.evidence.append(fam_ev)
    all_refs: list[dict[str, Any]] = list(header_refs)
    for entry, markers in row_scopes.items():
        for m in markers:
            if m in footnotes and m not in header_markers and not any(r.get("marker") == m for r in all_refs):
                all_refs.append(_vlm_footnote_ref(marker=m, text=footnotes[m], scope="row", doc_id=doc_id,
                                                  page=page, bbox=bbox, table_id=table_id, task_id=task_id))
    expectation.footnote_refs = all_refs
    ledger.families.append(fam)
    ledger.units.extend(units)
    ledger.metadata.setdefault("vlm_tables", []).append({
        "task_id": task_id, "doc_id": doc_id, "table_id": table_id, "rows": len(rows),
        "unit_uids": unit_uids, "family_uid": fid,
        "footnote_scopes": {"header": header_markers, "row": row_scopes},
        "disallowed_fields_removed": list(validation.get("disallowed_fields_removed") or []),
        "warnings": list(validation.get("warnings") or []),
    })
    _refresh_vlm_accounting(ledger, {(doc_id, table_id)})
    return {"families": 1, "units": len(units), "tentative": sum(
                1 for u in units if any(s.state == SlotState.TENTATIVE for s in u.slots.values())),
            "family_uid": fid, "unit_uids": unit_uids, "warnings": warnings, "blockers": []}


def build_ledger_audit(ledger: PaperLedger) -> dict[str, Any]:
    """Compact, reviewable receipt for one ledger (no trajectories yet)."""
    fams = []
    for f in ledger.families:
        fams.append({"family_uid": f.family_uid, "kind": f.kind, "doc_id": f.doc_id, "page": f.page,
                     "caption": f.caption, "layout_complexity": f.layout_complexity,
                     "complexity_reasons": f.complexity_reasons, "expected_units": f.expected_units,
                     "count_confidence": f.count_confidence,
                     "unit_count": sum(1 for u in ledger.units if u.family_uid == f.family_uid),
                     "table_expectation_ids": [e.expectation_id for e in f.table_expectations]})
    tables = [{"expectation_id": e.expectation_id, "doc_id": e.doc_id, "table_id": e.table_id,
               "page": e.page, "caption": e.caption, "intent": e.intent, "read_status": e.read_status,
               "expected_rows": e.expected_rows, "count_confidence": e.count_confidence,
               "labels": e.labels, "reason_codes": e.reason_codes} for e in ledger.table_expectations]
    units = []
    for u in ledger.units:
        units.append({"unit_uid": u.unit_uid, "family_uid": u.family_uid, "labels": u.labels,
                      "row_anchor": u.row_anchor, "status": u.status, "stop_reason": u.stop_reason,
                      "missing_slots": u.missing_slots(), "slots": {k: {"state": s.state.value,
                                                                        "required": s.required,
                                                                        "value": s.value,
                                                                        "evidence_ids": s.evidence_ids}
                                                                       for k, s in sorted(u.slots.items())}})
    return {"schema": "chemex.agent.ledger-audit.v1", "generated_at": utc_now(),
            "ledger_id": ledger.ledger_id, "paper_id": ledger.paper_id,
            "documents": ledger.documents, "coverage": ledger.coverage,
            "tables": tables, "families": fams, "units": units,
            "uncertainties": ledger.uncertainties,
            "compound_index": {"labels": sorted(ledger.compound_index.records),
                               "ambiguous_labels": ledger.compound_index.ambiguous_labels,
                               "anchor_counts": {k: len(v.anchors) for k, v in ledger.compound_index.records.items()}},
            "metadata": {"scheme_filter": ledger.metadata.get("scheme_filter"),
                         "cross_doc_counts": ledger.metadata.get("cross_doc_counts")}}


def ledger_fingerprint(ledger: PaperLedger) -> str:
    return digest_of(ledger.coverage | {"paper_id": ledger.paper_id,
                                        "families": [(f.family_uid, f.expected_units, f.count_confidence) for f in ledger.families],
                                        "units": [(u.unit_uid, sorted(u.slots)) for u in ledger.units]})


def recount_ledger(ledger: PaperLedger) -> dict[str, Any]:
    """Refresh aggregate counts after a pilot-specific unit is attached."""
    c = ledger.coverage
    fams, units = ledger.families, ledger.units
    c["families_total"] = len(fams)
    c["units_total"] = len(units)
    kinds = sorted({f.kind for f in fams})
    c["units_by_family_kind"] = {k: sum(1 for f in fams if f.kind == k for u in units if u.family_uid == f.family_uid)
                                  for k in kinds}
    c["scope_table_families"] = sum(1 for f in fams if f.kind == "scope_table")
    c["scheme_families"] = sum(1 for f in fams if f.kind == "scheme")
    c["expected_exact_units"] = sum(f.expected_units or 0 for f in fams if f.count_confidence == "exact")
    c["expected_lower_bound_units"] = sum(f.expected_units or 0 for f in fams if f.count_confidence == "lower_bound")
    c["unknown_expected_families"] = sum(1 for f in fams if f.count_confidence == "unknown")
    c["layout_complexity"] = {"SLS": sum(1 for f in fams if f.layout_complexity == "SLS"),
                               "CLS": sum(1 for f in fams if f.layout_complexity == "CLS")}
    return c


__all__ = ["build_paper_ledger", "attach_skill_table_rows", "build_ledger_audit",
           "ledger_fingerprint", "recount_ledger"]
