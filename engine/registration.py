from __future__ import annotations
from typing import Any, Mapping, Sequence
from chemex.engine import graph_model as p6_graph
from chemex import paths
from chemex.state.db import (
    SkillError,
    _load_graphs,
    _norm_quote,
    _save_graph,
    _slug,
)
from chemex.state.graph import (
    _family_id,
    _find_unit,
    _new_unit,
    _unit_uid,
)
from chemex.state.documents import (
    _ensure_page_image,
)
from chemex.state.structure import (
    _normalise_evidence_checked,
)


# ---- P6: reaction graph survey ----
# ---- P6: reaction graph survey ----
def _p6_evidence_with_defaults(raw: Any, doc_id: str | None, page: int | None, fallback_quote: str | None = None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw if isinstance(raw, (list, tuple)) else []:
        if not isinstance(item, Mapping):
            continue
        e = dict(item)
        if not str(e.get("doc_id") or "").strip() and doc_id:
            e["doc_id"] = doc_id
        if (e.get("page") in (None, "")) and page is not None:
            e["page"] = int(page)
        if not str(e.get("quote") or "").strip() and fallback_quote:
            e["quote"] = fallback_quote
        out.append(e)
    return out


def _p6_pick_unit_label(graph: Mapping[str, Any], edge: Mapping[str, Any], units: Sequence[Mapping[str, Any]], used: set[str]) -> str:
    """Stable unit label: reuse the source label for a single-edge graph, else graph.arrow."""
    gid = str(graph.get("graph_id") or "graph")
    hint = str(edge.get("unit_label_hint") or "").strip()
    if not hint:
        p5 = list(edge.get("existing_p5_labels") or []) or list(graph.get("existing_p5_labels") or [])
        if len(graph.get("edges") or []) == 1 and p5:
            hint = str(p5[0])
        elif len(graph.get("edges") or []) == 1 and len(edge.get("product_labels") or []) == 1:
            hint = str(edge["product_labels"][0])
        elif len(graph.get("edges") or []) == 1:
            hint = gid
        else:
            hint = f"{gid}.{edge.get('arrow_id')}"
    hint = _slug(hint, 64) or _slug(gid, 48) or "unit"
    cand = hint
    n = 2
    while cand in used or _find_unit(units, cand) is not None or _find_unit(units, gid) is not None and cand == gid:
        cand = f"{hint}-{n}"
        n += 1
    return cand


def _handle_reaction_graph(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    """Ingest an Agent-1 reaction graph survey: topology first, then one unit per arrow.

    * not_applicable graphs are recorded and excluded from reaction counts/gaps.
    * each applicable edge becomes exactly one reaction unit (arrow_id / step_index).
    * no SMILES are invented here; structure tasks do the chemistry later.
    """
    paper = meta["paper_id"]
    warnings: list[str] = []
    target = task.get("target") or {}
    graphs_raw = payload.get("graphs")
    if not isinstance(graphs_raw, list) or not graphs_raw:
        raise SkillError("GRAPHS_REQUIRED", "reaction_graph payload requires a non-empty 'graphs' list")
    # default doc/page/image hints from task
    default_doc = payload.get("doc_id") or target.get("doc_id")
    default_page = payload.get("page") if payload.get("page") is not None else target.get("page")
    default_images = list(target.get("image_paths") or task.get("image_paths") or [])
    prepared = []
    for i, raw in enumerate(graphs_raw):
        if isinstance(raw, Mapping):
            g = dict(raw)
            if not g.get("doc_id") and default_doc:
                g["doc_id"] = default_doc
            if g.get("page") is None and default_page is not None:
                g["page"] = default_page
            if not g.get("image_paths"):
                g["image_paths"] = default_images
            prepared.append(g)
        else:
            prepared.append(raw)
    try:
        graphs = p6_graph.normalize_graph_batch({"graphs": prepared}, paper, default_doc_id=default_doc,
                                                 default_page=int(default_page) if default_page is not None else None,
                                                 default_image_paths=default_images,
                                                 strict_via=True)
    except p6_graph.GraphValidationError as exc:
        raise SkillError(exc.code, exc.message, exc.detail) from exc
    existing = {g["graph_id"] for g in _load_graphs(conn, paper)}
    for g in graphs:
        if g["graph_id"] in existing:
            raise SkillError("GRAPH_ALREADY_EXISTS", f"reaction graph {g['graph_id']!r} already exists for {paper}; rebuild with --force for a new survey")
    payload_ev_default = _p6_evidence_with_defaults(payload.get("evidence_refs"), default_doc, default_page)
    task_quote = str(target.get("caption") or target.get("scheme_caption") or "").strip() or None
    created_labels: list[str] = []
    all_graph_summaries: list[dict[str, Any]] = []
    for g in graphs:
        gid = g["graph_id"]
        doc_id = g.get("doc_id") or default_doc
        page = g.get("page") or default_page
        caption = g.get("caption") or task_quote or f"{gid} ({g.get('topology')})"
        g_ev_raw = _p6_evidence_with_defaults(g.get("evidence_refs"), doc_id, page, caption)
        if not g_ev_raw:
            g_ev_raw = _p6_evidence_with_defaults(payload_ev_default, doc_id, page, caption)
        try:
            g_ev = _normalise_evidence_checked(g_ev_raw, require_quote=True)
        except SkillError as exc:
            raise SkillError("GRAPH_EVIDENCE_REQUIRED", f"graph {gid!r}: " + exc.message, {"graph_id": gid})
        g["evidence_refs"] = g_ev
        g["caption"] = caption
        g["doc_id"] = doc_id
        g["page"] = int(page) if page is not None else None
        g["unit_uids"] = []
        g["unit_labels"] = []
        if g["topology"] == p6_graph.TOPOLOGY_NOT_APPLICABLE:
            if not str(g.get("reason") or "").strip():
                raise SkillError("NOT_APPLICABLE_REASON_REQUIRED", f"graph {gid!r} not_applicable requires reason")
            g["excluded_from_gaps"] = True
            _save_graph(conn, paper, g)
            all_graph_summaries.append(p6_graph.graph_summary(g))
            continue
        if True and g.get("topology") != p6_graph.TOPOLOGY_NOT_APPLICABLE:
            missing_outcome = [str(e.get("arrow_id")) for e in (g.get("edges") or []) if not e.get("reaction_outcome")]
            if missing_outcome:
                raise SkillError("REACTION_OUTCOME_REQUIRED",
                                 f"P6-C graph {gid!r}: every reaction edge requires reaction_outcome in {list(p6_graph.OUTCOMES)}; missing for arrows {missing_outcome}",
                                 {"graph_id": gid, "arrow_ids": missing_outcome})
        if g.get("deduplicated"):
            # A general scope arrow (e.g. Scheme 3) may duplicate a row-by-row
            # table (Table 1).  Keep the graph for provenance but do not create
            # duplicate units / double-count coverage.
            g["excluded_from_gaps"] = True
            g["deduplicated_edges"] = len(g.get("edges") or [])
            _save_graph(conn, paper, g)
            all_graph_summaries.append(p6_graph.graph_summary(g))
            continue
        for edge in g["edges"]:
            edge_ev_raw = _p6_evidence_with_defaults(edge.get("evidence_refs"), doc_id, g.get("page"), caption)
            if not edge_ev_raw:
                edge_ev_raw = list(g_ev_raw)
            try:
                edge_ev = _normalise_evidence_checked(edge_ev_raw, require_quote=True)
            except SkillError as exc:
                raise SkillError("GRAPH_EDGE_EVIDENCE_REQUIRED", f"graph {gid!r} edge {edge.get('arrow_id')!r}: " + exc.message,
                                 {"graph_id": gid, "arrow_id": edge.get("arrow_id")})
            # merge graph + edge evidence on the unit
            unit_ev: list[dict[str, Any]] = []
            seen_ev = set()
            for e in list(g_ev) + list(edge_ev):
                k = (e.get("doc_id"), e.get("page"), _norm_quote(e.get("quote")))
                if k not in seen_ev:
                    seen_ev.add(k); unit_ev.append(e)
            used = set(created_labels)
            label = _p6_pick_unit_label(g, edge, units, used)
            created_labels.append(label)
            product_labels = list(edge.get("product_labels") or [])
            product_labels = [x for x in product_labels if x]
            reactant_labels = list(edge.get("reactant_labels") or [])
            unit = _new_unit(
                unit_uid=_unit_uid(paper, _family_id(paper, gid), label), label=label,
                labels=[label] + product_labels, family_id=_family_id(paper, gid),
                doc_id=doc_id, page=int(g["page"]) if g.get("page") is not None else None,
                kind="reaction_edge", status="pending",
                provenance={"source": "p6_reaction_graph", "graph_id": gid, "arrow_id": edge.get("arrow_id"),
                            "topology": g["topology"], "fresh": True},
            )
            alias_set = set([label] + product_labels + list(edge.get("existing_p5_labels") or []))
            if len(g.get("edges") or []) == 1:
                alias_set.update(g.get("existing_p5_labels") or [])
            unit["aliases"] = sorted(a for a in alias_set if a)
            unit["labels"] = [label] + product_labels
            unit["scheme_id"] = gid
            unit["graph_id"] = gid
            unit["scheme_topology"] = g["topology"]
            unit["arrow_id"] = edge.get("arrow_id")
            unit["step_index"] = int(edge.get("step_index") or 1)
            unit["route_id"] = f"{gid}:{edge.get('arrow_id')}"
            unit["product_node_ids"] = list(edge.get("to_node_ids") or [])
            unit["reactant_node_ids"] = list(edge.get("from_node_ids") or [])
            unit["via_node_ids"] = list(edge.get("via_node_ids") or [])
            unit["product_label"] = product_labels[0] if product_labels else None
            unit["reactant_labels"] = reactant_labels
            unit["drawn_product"] = all(bool((g.get("nodes_by_id") or {}).get(t, {}).get("drawn", True)) for t in unit["product_node_ids"]) if unit["product_node_ids"] else True
            unit["provenance_hint"] = edge.get("provenance_hint") or (p6_graph.TIER_VERIFIED if unit["drawn_product"] else p6_graph.TIER_SINGLE)
            unit["provenance_tier"] = p6_graph.TIER_UNRESOLVED
            unit["reaction_outcome"] = edge.get("reaction_outcome")
            unit["step_verify_required"] = True
            unit["legacy_cache"] = False
            unit["conditions"] = dict(edge.get("conditions") or {})
            unit["yield_raw"] = edge.get("yield_raw")
            unit["yield_percent"] = edge.get("yield_percent")
            unit["row_text"] = edge.get("notes") or None
            unit["notes"] = edge.get("notes") or edge.get("provenance_tier_requested")
            unit["evidence"] = unit_ev
            node_hints = []
            for nid in unit["reactant_node_ids"] + unit["product_node_ids"] + list(unit["via_node_ids"] or []):
                n = (g.get("nodes_by_id") or {}).get(nid) or {}
                if n.get("anchor_hint"):
                    node_hints.append({"node_id": nid, "label": n.get("label"), "anchor_hint": n.get("anchor_hint")})
            unit["anchor_labels"] = [nid for nid in unit["reactant_node_ids"] + unit["product_node_ids"] if bool(((g.get("nodes_by_id") or {}).get(nid) or {}).get("is_anchor"))]
            unit["anchor_hints"] = node_hints
            unit["derivation"] = {"topology": g["topology"], "arrow_id": edge.get("arrow_id"),
                                  "step_index": unit["step_index"], "conditions": dict(unit["conditions"]),
                                  "hint": unit["provenance_hint"],
                                  "reaction_outcome": unit["reaction_outcome"],
                                  "skipped_steps": edge.get("skipped_steps") or 0,
                                  "via_node_ids": list(unit["via_node_ids"] or []),
                                  "anchor_hints": node_hints, "status": "not_started"}
            unit["page_image"] = _ensure_page_image(meta, state_dir, doc_id, int(g["page"]) if g.get("page") is not None else None, zoom=1.25)
            units.append(unit)
            edge["unit_uid"] = unit["unit_uid"]
            edge["unit_label"] = label
            g["unit_uids"].append(unit["unit_uid"])
            g["unit_labels"].append(label)
        _save_graph(conn, paper, g)
        all_graph_summaries.append(p6_graph.graph_summary(g))
    meta["reaction_graphs"] = all_graph_summaries
    meta["p6_graphs_committed"] = True
    counts = {"graphs": len(graphs), "applicable_graphs": sum(1 for g in graphs if g.get("applicable")),
              "not_applicable_graphs": sum(1 for g in graphs if not g.get("applicable")),
              "edges": sum(len(g.get("edges") or []) for g in graphs),
              "units_created": len(created_labels), "excluded_graphs": sorted(g["graph_id"] for g in graphs if not g.get("applicable")),
              "deduplicated_graphs": sorted(g["graph_id"] for g in graphs if g.get("deduplicated")),
              "topologies": {t: sum(1 for g in graphs if g["topology"] == t) for t in p6_graph.TOPOLOGIES}}

    try:
        from chemex.engine import si_index as p6c_si_index
        idx = p6c_si_index.load_hrms_index(state_dir) or p6c_si_index.save_hrms_index(meta, state_dir)
        bind = p6c_si_index.bind_hrms_targets_to_units(meta, units, state_dir, force=False)
        counts["si_hrms_binding"] = {k: bind.get(k) for k in ("bound", "ambiguous", "unbound")}
    except Exception as exc:
        warnings.append(f"SI_HRMS_BIND_WARNING:{type(exc).__name__}:{exc}")
    result = {"graphs": counts, "units_created": created_labels, "warnings": warnings}
    return result, warnings
