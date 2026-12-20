"""ChemEx P6 reaction-graph model helpers (pure, no I/O).

The P6 engine replaces the old "one Scheme = one reaction unit" assumption with
an explicit graph: scheme-level topology + drawn/undrawn nodes + one unit per
reaction arrow.  This module only normalises and validates graph payloads; the
SQLite ledger and deterministic chemistry gates stay in skill_state.py.

Schema: chemex.p6-reaction-graph.v1
"""
from __future__ import annotations

from typing import Any, Mapping, Sequence

GRAPH_SCHEMA = "chemex.p6-reaction-graph.v1"
TOPOLOGY_SINGLE_STEP = "single_step"
TOPOLOGY_MULTI_STEP = "multi_step_route"
TOPOLOGY_SCOPE = "scope_or_divergent"
TOPOLOGY_NOT_APPLICABLE = "not_applicable"
TOPOLOGIES = (TOPOLOGY_SINGLE_STEP, TOPOLOGY_MULTI_STEP, TOPOLOGY_SCOPE, TOPOLOGY_NOT_APPLICABLE)
APPLICABLE_TOPOLOGIES = (TOPOLOGY_SINGLE_STEP, TOPOLOGY_MULTI_STEP, TOPOLOGY_SCOPE)

TIER_VERIFIED = "VERIFIED_DRAWN"
TIER_BRIDGED = "INFERRED_BRIDGED"
TIER_SINGLE = "INFERRED_SINGLE"
TIER_UNRESOLVED = "UNRESOLVED_GAP"
TIERS = (TIER_VERIFIED, TIER_BRIDGED, TIER_SINGLE, TIER_UNRESOLVED)
INFERRED_TIERS = (TIER_BRIDGED, TIER_SINGLE)
OUTCOME_FORMED = "formed"
OUTCOME_NOT_FORMED = "not_formed"
OUTCOME_TRACE = "trace"
OUTCOME_MIXTURE = "complex_mixture"
OUTCOMES = (OUTCOME_FORMED, OUTCOME_NOT_FORMED, OUTCOME_TRACE, OUTCOME_MIXTURE)

_TOPOLOGY_ALIASES = {
    "single_step": TOPOLOGY_SINGLE_STEP,
    "single": TOPOLOGY_SINGLE_STEP,
    "single-step": TOPOLOGY_SINGLE_STEP,
    "one_step": TOPOLOGY_SINGLE_STEP,
    "multi_step_route": TOPOLOGY_MULTI_STEP,
    "multistep_route": TOPOLOGY_MULTI_STEP,
    "multi-step": TOPOLOGY_MULTI_STEP,
    "multi_step": TOPOLOGY_MULTI_STEP,
    "route": TOPOLOGY_MULTI_STEP,
    "scope_or_divergent": TOPOLOGY_SCOPE,
    "scope": TOPOLOGY_SCOPE,
    "divergent": TOPOLOGY_SCOPE,
    "scope-table": TOPOLOGY_SCOPE,
    "scope_table": TOPOLOGY_SCOPE,
    "not_applicable": TOPOLOGY_NOT_APPLICABLE,
    "not-applicable": TOPOLOGY_NOT_APPLICABLE,
    "na": TOPOLOGY_NOT_APPLICABLE,
    "n/a": TOPOLOGY_NOT_APPLICABLE,
    "not_a_reaction": TOPOLOGY_NOT_APPLICABLE,
}
_TIER_ALIASES = {
    "verified_drawn": TIER_VERIFIED,
    "verified": TIER_VERIFIED,
    "drawn_verified": TIER_VERIFIED,
    "inferred_bridged": TIER_BRIDGED,
    "bridged": TIER_BRIDGED,
    "inferred_single": TIER_SINGLE,
    "single": TIER_SINGLE,
    "unresolved_gap": TIER_UNRESOLVED,
    "gap": TIER_UNRESOLVED,
    "unresolved": TIER_UNRESOLVED,
}


class GraphValidationError(ValueError):
    """Structured graph payload validation error."""

    def __init__(self, code: str, message: str, detail: Mapping[str, Any] | None = None):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)
        self.detail = dict(detail or {})


def normalize_topology(raw: Any) -> str:
    s = str(raw or "").strip().casefold().replace(" ", "_")
    if s not in _TOPOLOGY_ALIASES:
        raise GraphValidationError("INVALID_TOPOLOGY", f"unknown scheme topology: {raw!r}; expected one of {list(TOPOLOGIES)}")
    return _TOPOLOGY_ALIASES[s]


def normalize_tier(raw: Any) -> str:
    s = str(raw or "").strip().casefold().replace(" ", "_")
    if s not in _TIER_ALIASES:
        raise GraphValidationError("INVALID_PROVENANCE_TIER", f"unknown provenance tier: {raw!r}; expected one of {list(TIERS)}")
    return _TIER_ALIASES[s]


def normalize_outcome(raw: Any) -> str | None:
    if raw is None or str(raw).strip() == "":
        return None
    s = str(raw).strip().casefold().replace(" ", "_").replace("-", "_")
    aliases = {"notformed": OUTCOME_NOT_FORMED, "not_formed": OUTCOME_NOT_FORMED, "no_reaction": OUTCOME_NOT_FORMED,
               "complex": OUTCOME_MIXTURE, "mixture": OUTCOME_MIXTURE, "complex_mixture": OUTCOME_MIXTURE,
               "trace_amount": OUTCOME_TRACE, "trace": OUTCOME_TRACE, "formed": OUTCOME_FORMED}
    if s not in aliases:
        raise GraphValidationError("INVALID_REACTION_OUTCOME", f"unknown reaction_outcome: {raw!r}; expected one of {list(OUTCOMES)}")
    return aliases[s]


def _as_list(value: Any) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return list(value)
    return [value]


def _str_list(value: Any) -> list[str]:
    return [str(x).strip() for x in _as_list(value) if str(x).strip()]


def _norm_bool(value: Any, default: bool = True) -> bool:
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().casefold() not in {"0", "false", "no", "n", "undrawn", "inferred"}
    return bool(value)


def _norm_node(raw: Mapping[str, Any], idx: int) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise GraphValidationError("INVALID_GRAPH_NODE", f"nodes[{idx}] must be an object")
    node_id = str(raw.get("node_id") or raw.get("id") or "").strip()
    label = str(raw.get("label") or raw.get("name") or raw.get("compound_label") or "").strip()
    if not node_id:
        node_id = "n-" + (label.replace(" ", "_") or str(idx + 1))
    node_id = node_id.replace(" ", "_")
    roles = [r.casefold() for r in _str_list(raw.get("roles") or raw.get("role"))]
    if not roles:
        if _norm_bool(raw.get("drawn"), True):
            roles = ["intermediate"]
        else:
            roles = ["intermediate"]
    return {
        "node_id": node_id,
        "label": label or node_id,
        "drawn": _norm_bool(raw.get("drawn"), True),
        "roles": sorted(set(roles)),
        "anchor_hint": raw.get("anchor_hint") or raw.get("iupac_name") or raw.get("name_hint"),
        "is_anchor": bool(raw.get("is_anchor") or raw.get("anchor")),
        "uncertainty": raw.get("uncertainty") or raw.get("notes"),
        "evidence_refs": [dict(e) for e in _as_list(raw.get("evidence_refs")) if isinstance(e, Mapping)],
        "raw": dict(raw),
    }


def _norm_conditions(raw: Mapping[str, Any], base: Mapping[str, Any] | None = None) -> dict[str, Any]:
    out: dict[str, Any] = dict(base or {})
    for k in ("reagents", "solvent", "temperature", "time", "atmosphere", "catalyst", "conditions_raw", "notes"):
        if k in raw and raw[k] is not None and raw[k] != "":
            out[k] = raw[k]
    cond = raw.get("conditions")
    if isinstance(cond, Mapping):
        for k, v in cond.items():
            if v is not None and v != "":
                out[k] = v
    return out


def _norm_edge(raw: Mapping[str, Any], idx: int, node_ids: set[str], graph: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(raw, Mapping):
        raise GraphValidationError("INVALID_GRAPH_EDGE", f"edges[{idx}] must be an object")
    arrow_id = str(raw.get("arrow_id") or raw.get("arrow") or raw.get("edge_id") or f"a{idx + 1}").strip().replace(" ", "_")
    frm = _str_list(raw.get("from_node_ids", raw.get("from", raw.get("reactant_node_ids", raw.get("reactants")))))
    to = _str_list(raw.get("to_node_ids", raw.get("to", raw.get("product_node_ids", raw.get("products")))))
    via = _str_list(raw.get("via", raw.get("via_node_ids", raw.get("unDrawnIntermediates", raw.get("undrawn_intermediates")))))
    if not frm:
        raise GraphValidationError("GRAPH_EDGE_NEEDS_REACTANT", f"edge {arrow_id!r} has no 'from' node ids")
    if not to:
        raise GraphValidationError("GRAPH_EDGE_NEEDS_PRODUCT", f"edge {arrow_id!r} has no 'to' node ids")
    for group, vals in (("from", frm), ("to", to), ("via", via)):
        missing = [v for v in vals if v not in node_ids]
        if missing:
            raise GraphValidationError("GRAPH_EDGE_UNKNOWN_NODE", f"edge {arrow_id!r} {group} references unknown node ids {missing}", {"graph_id": graph.get("graph_id")})
    try:
        step_index = int(raw.get("step_index", raw.get("step", idx + 1)))
    except (TypeError, ValueError):
        raise GraphValidationError("INVALID_STEP_INDEX", f"edge {arrow_id!r} step_index must be a positive integer")
    if step_index < 1:
        raise GraphValidationError("INVALID_STEP_INDEX", f"edge {arrow_id!r} step_index must be >= 1")
    conditions = _norm_conditions(raw, graph.get("shared_conditions") or {})
    yield_raw = raw.get("yield_raw", raw.get("yield"))
    yield_percent = raw.get("yield_percent", raw.get("yield_value"))
    if yield_raw is None and yield_percent is not None:
        yield_raw = f"{yield_percent}%"
    try:
        yield_percent = float(yield_percent) if yield_percent not in (None, "") else None
    except (TypeError, ValueError):
        yield_percent = None
    edge_ev = [dict(e) for e in _as_list(raw.get("evidence_refs")) if isinstance(e, Mapping)]
    old_p5 = raw.get("old_p5_label") or raw.get("p5_label")
    existing_p5 = _str_list(raw.get("existing_p5_labels")) or ([str(old_p5)] if old_p5 else [])
    hint_raw = raw.get("provenance_hint") or raw.get("provenance_tier")
    to_nodes = [graph["nodes_by_id"][t] for t in to]
    inferred = any(not n.get("drawn") for n in to_nodes)
    if hint_raw:
        try:
            hint = normalize_tier(hint_raw)
        except GraphValidationError:
            hint = None
        if hint not in INFERRED_TIERS:
            hint = TIER_BRIDGED if inferred and (raw.get("bridge") or raw.get("bridge_targets") or raw.get("skipped_steps") or via) else (TIER_SINGLE if inferred else TIER_VERIFIED)
    else:
        if inferred:
            hint = TIER_BRIDGED if (raw.get("bridge") or raw.get("bridge_targets") or raw.get("skipped_steps") or via) else TIER_SINGLE
        else:
            hint = TIER_VERIFIED
    out = {
        "arrow_id": arrow_id,
        "step_index": step_index,
        "from_node_ids": frm,
        "to_node_ids": to,
        "via_node_ids": via,
        "reactant_labels": [graph["nodes_by_id"][x]["label"] for x in frm],
        "product_labels": [graph["nodes_by_id"][x]["label"] for x in to],
        "conditions": conditions,
        "yield_raw": None if yield_raw is None else str(yield_raw),
        "yield_percent": yield_percent,
        "skipped_steps": int(raw.get("skipped_steps") or 0),
        "reaction_outcome": normalize_outcome(raw.get("reaction_outcome") or raw.get("outcome") or graph.get("reaction_outcome") or graph.get("default_reaction_outcome")),
        "provenance_hint": hint,
        "provenance_tier_requested": raw.get("provenance_tier"),
        "unit_label_hint": raw.get("unit_label") or raw.get("unit_label_hint") or raw.get("label") or old_p5,
        "existing_p5_labels": existing_p5,
        "evidence_refs": edge_ev,
        "notes": raw.get("notes") or raw.get("reason") or raw.get("uncertainty"),
        "raw": dict(raw),
    }
    return out


def normalize_graph(raw: Any, paper_id: str, *, default_doc_id: str | None = None, default_page: int | None = None,
                    default_image_paths: Sequence[str] | None = None, strict_via: bool = False) -> dict[str, Any]:
    """Validate and normalise one scheme graph.  Raises GraphValidationError."""
    if not isinstance(raw, Mapping):
        raise GraphValidationError("INVALID_GRAPH", "each reaction graph must be an object")
    graph_id = str(raw.get("graph_id") or raw.get("scheme_id") or raw.get("id") or "").strip().replace(" ", "_")
    if not graph_id:
        raise GraphValidationError("GRAPH_ID_REQUIRED", "graph requires graph_id (e.g. scheme-001)")
    topology = normalize_topology(raw.get("topology") or raw.get("scheme_topology") or raw.get("type"))
    applicable = topology != TOPOLOGY_NOT_APPLICABLE
    if "applicable" in raw and raw["applicable"] is not None:
        # The topology is authoritative; an explicit contradiction is an error.
        exp = bool(raw["applicable"])
        if exp != applicable:
            raise GraphValidationError("TOPOLOGY_APPLICABLE_CONFLICT",
                                       f"graph {graph_id!r}: topology {topology!r} conflicts with applicable={exp}")
    nodes_raw = raw.get("nodes") or []
    if not isinstance(nodes_raw, list):
        raise GraphValidationError("INVALID_GRAPH_NODES", f"graph {graph_id!r}: nodes must be a list")
    nodes = [_norm_node(n, i) for i, n in enumerate(nodes_raw)]
    node_ids = [n["node_id"] for n in nodes]
    if len(set(node_ids)) != len(node_ids):
        raise GraphValidationError("DUPLICATE_NODE_ID", f"graph {graph_id!r}: duplicate node_id")
    nodes_by_id = {n["node_id"]: n for n in nodes}
    if applicable and not nodes:
        raise GraphValidationError("GRAPH_NODES_REQUIRED", f"graph {graph_id!r} ({topology}) requires nodes")
    g = {
        "graph_id": graph_id,
        "doc_id": raw.get("doc_id") or default_doc_id,
        "page": int(raw["page"]) if raw.get("page") is not None else (int(default_page) if default_page is not None else None),
        "caption": str(raw.get("caption") or "").strip(),
        "topology": topology,
        "applicable": applicable,
        "reason": str(raw.get("reason") or raw.get("not_applicable_reason") or "").strip(),
        "reason_code": raw.get("reason_code") or raw.get("not_applicable_code"),
        "duplicate_of": str(raw.get("duplicate_of") or raw.get("duplicate_of_graph_id") or raw.get("canonical_graph_id") or "").strip() or None,
        "evidence_refs": [dict(e) for e in _as_list(raw.get("evidence_refs")) if isinstance(e, Mapping)],
        "existing_p5_labels": _str_list(raw.get("existing_p5_labels")),
        "nodes": nodes,
        "nodes_by_id": nodes_by_id,
        "shared_conditions": raw.get("shared_conditions") if isinstance(raw.get("shared_conditions"), Mapping) else {},
        "image_paths": _str_list(raw.get("image_paths")) or [str(p) for p in (default_image_paths or [])],
        "notes": raw.get("notes") or raw.get("uncertainty"),
    }
    edges_raw = raw.get("edges") or []
    if not isinstance(edges_raw, list):
        raise GraphValidationError("INVALID_GRAPH_EDGES", f"graph {graph_id!r}: edges must be a list")
    if not applicable and edges_raw:
        raise GraphValidationError("NOT_APPLICABLE_HAS_EDGES",
                                   f"graph {graph_id!r} is not_applicable and must not carry reaction edges")
    edges = [_norm_edge(e, i, set(node_ids), g) for i, e in enumerate(edges_raw)]
    if applicable and not edges:
        raise GraphValidationError("GRAPH_EDGES_REQUIRED", f"graph {graph_id!r} ({topology}) requires >=1 reaction edge")
    if not applicable and edges:
        raise GraphValidationError("NOT_APPLICABLE_HAS_EDGES",
                                   f"graph {graph_id!r} is not_applicable and must not carry reaction edges")
    if topology == TOPOLOGY_SINGLE_STEP and applicable and len(edges) != 1:
        raise GraphValidationError("SINGLE_STEP_MUST_HAVE_ONE_EDGE",
                                   f"graph {graph_id!r}: single_step must have exactly 1 edge, got {len(edges)}")
    g["deduplicated"] = bool(g.get("duplicate_of"))
    if g["deduplicated"] and not g["duplicate_of"]:
        raise GraphValidationError("DUPLICATE_GRAPH_TARGET_REQUIRED", f"graph {graph_id!r}: duplicate_of must name the canonical graph")
    if strict_via:
        for e in edges:
            if int(e.get("skipped_steps") or 0) > 0 or e.get("via_node_ids"):
                raise GraphValidationError(
                    "VIA_SHORTCUT_FORBIDDEN",
                    f"graph {graph_id!r} edge {e.get('arrow_id')!r} uses via/skipped_steps; P6-C requires undrawn intermediates as explicit drawn=false nodes and separate step edges",
                    {"graph_id": graph_id, "arrow_id": e.get("arrow_id"), "via": e.get("via_node_ids"), "skipped_steps": e.get("skipped_steps")},
                )
    arrow_ids = [e["arrow_id"] for e in edges]
    if len(set(arrow_ids)) != len(arrow_ids):
        raise GraphValidationError("DUPLICATE_ARROW_ID", f"graph {graph_id!r}: duplicate arrow_id")
    if applicable and not g["reason"]:
        g["reason"] = f"{topology}: {len(edges)} reaction edge(s) / {len(nodes)} node(s)"
    if not applicable and not g["reason"]:
        raise GraphValidationError("NOT_APPLICABLE_REASON_REQUIRED", f"graph {graph_id!r}: not_applicable requires a reason")
    g["edges"] = edges
    return g


def normalize_graph_batch(payload: Mapping[str, Any], paper_id: str, *, default_doc_id: str | None = None,
                          default_page: int | None = None, default_image_paths: Sequence[str] | None = None,
                          strict_via: bool = False) -> list[dict[str, Any]]:
    graphs = payload.get("graphs") if isinstance(payload, Mapping) else None
    if not isinstance(graphs, list) or not graphs:
        raise GraphValidationError("GRAPHS_REQUIRED", "reaction_graph payload requires a non-empty 'graphs' list")
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, g in enumerate(graphs):
        ng = normalize_graph(g, paper_id, default_doc_id=default_doc_id, default_page=default_page,
                              default_image_paths=default_image_paths, strict_via=strict_via)
        if ng["graph_id"] in seen:
            raise GraphValidationError("DUPLICATE_GRAPH_ID", f"duplicate graph_id {ng['graph_id']!r} in payload")
        seen.add(ng["graph_id"])
        out.append(ng)
    return out


def graph_summary(g: Mapping[str, Any]) -> dict[str, Any]:
    return {"graph_id": g.get("graph_id"), "topology": g.get("topology"), "applicable": bool(g.get("applicable")),
            "doc_id": g.get("doc_id"), "page": g.get("page"), "caption": g.get("caption"),
            "reason": g.get("reason"), "reason_code": g.get("reason_code"),
            "duplicate_of": g.get("duplicate_of"), "deduplicated": bool(g.get("deduplicated")),
            "nodes_count": len(g.get("nodes") or []), "edges_count": len(g.get("edges") or []),
            "node_ids": [n.get("node_id") for n in (g.get("nodes") or [])],
            "arrow_ids": [e.get("arrow_id") for e in (g.get("edges") or [])],
            "unit_uids": list(g.get("unit_uids") or []),
            "unit_labels": list(g.get("unit_labels") or [])}


def is_legacy_cache_unit(unit: Mapping[str, Any]) -> bool:
    """True when a unit's structure came from a P2/P3/P4 cache rather than fresh P6 gates."""
    if unit.get("legacy_cache"):
        return True
    if unit.get("provenance_tier") and unit["provenance_tier"] != TIER_UNRESOLVED:
        return False
    blob = " ".join(str(unit.get(k) or "") for k in ("structure_source", "route_used", "origin", "source")).casefold()
    prov = unit.get("provenance") or {}
    if isinstance(prov, Mapping):
        blob += " " + " ".join(str(v) for v in prov.values()).casefold()
    for marker in ("p3_ocsr", "p3_e2e", "p2_snapshot", "p3_cache", "legacy", "p4_seed", "seeded"):
        if marker in blob:
            return True
    return bool(prov.get("stale_structure") or prov.get("structure_refresh_required"))


__all__ = [
    "GRAPH_SCHEMA", "TOPOLOGY_SINGLE_STEP", "TOPOLOGY_MULTI_STEP", "TOPOLOGY_SCOPE",
    "TOPOLOGY_NOT_APPLICABLE", "TOPOLOGIES", "APPLICABLE_TOPOLOGIES", "TIER_VERIFIED",
    "TIER_BRIDGED", "TIER_SINGLE", "TIER_UNRESOLVED", "TIERS", "INFERRED_TIERS",
    "GraphValidationError", "normalize_topology", "normalize_tier", "normalize_graph",
    "normalize_graph_batch", "graph_summary", "is_legacy_cache_unit",
]
