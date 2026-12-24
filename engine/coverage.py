from __future__ import annotations
import math
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from chemex.engine.metrics import (
    PROVENANCE_TIERS,
    SCHEME_TOPOLOGIES,
    TERMINAL_TIERS,
    _LEGACY_BOOL_KEYS,
    _as_int,
    _coerce_bool,
    _dedupe,
    _finite,
    _norm_tier,
    _truthy,
    _unit_legacy_fields,
)
from chemex.engine.thresholds import (
    _GRAPH_ID_KEYS,
    _STATE_UNIT_TOPOLOGY_KEYS,
    _extract_graphs,
    _graph_applicable,
    _graph_deduplicated,
    _graph_edge_count,
    _graph_edges,
    _graph_id,
    _graph_topology,
    _graph_unit_refs,
)


def _unit_label(unit: Mapping[str, Any]) -> str:
    for key in ("label", "product_label", "unit_uid"):
        value = unit.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "?"


def _unit_lookup_keys(unit: Mapping[str, Any]) -> set[str]:
    keys: set[str] = set()
    for key in ("unit_uid", "label", "product_label"):
        value = unit.get(key)
        if isinstance(value, str) and value.strip():
            keys.add(value.strip())
    for key in ("aliases", "labels"):
        values = unit.get(key)
        if isinstance(values, (list, tuple)):
            for value in values:
                if isinstance(value, str) and value.strip():
                    keys.add(value.strip())
    return keys


def _map_units_to_graphs(units: Sequence[Mapping[str, Any]],
                         graphs: Sequence[Mapping[str, Any]]) -> tuple[list[int | None], list[str]]:
    warnings: list[str] = []
    lookup: dict[str, int] = {}
    for i, unit in enumerate(units):
        for key in _unit_lookup_keys(unit):
            lookup.setdefault(key, i)
    unit_graph: list[int | None] = [None] * len(units)
    for gi, graph in enumerate(graphs):
        for ref in _graph_unit_refs(graph):
            idx = lookup.get(ref.strip())
            if idx is not None and unit_graph[idx] is None:
                unit_graph[idx] = gi
    gid_map: dict[str, int] = {}
    for gi, graph in enumerate(graphs):
        for key in _GRAPH_ID_KEYS:
            value = graph.get(key)
            if isinstance(value, str) and value.strip():
                gid_map.setdefault(value.strip(), gi)
    for i, unit in enumerate(units):
        if unit_graph[i] is not None:
            continue
        for key in ("graph_id", "scheme_id", "graph_uid"):
            value = unit.get(key)
            if isinstance(value, str) and value.strip() in gid_map:
                unit_graph[i] = gid_map[value.strip()]
                break
    if graphs and units and all(gi is None for gi in unit_graph) and len(graphs) == 1:
        unit_graph = [0] * len(units)
        warnings.append("single_graph_unit_mapping_assumed")
    return unit_graph, warnings


def _unit_topology(unit: Mapping[str, Any]) -> str:
    for key in _STATE_UNIT_TOPOLOGY_KEYS:
        value = unit.get(key)
        if value is not None and str(value).strip():
            return str(value).strip().lower()
    return ""


def _unit_is_terminal(unit: Mapping[str, Any]) -> bool:
    ps = unit.get("product_smiles")
    has_product = False
    if isinstance(ps, str):
        has_product = bool(ps.strip())
    elif isinstance(ps, (list, tuple)):
        has_product = any(isinstance(x, str) and x.strip() for x in ps)
    elif ps is not None:
        has_product = bool(ps)
    if not has_product:
        return False
    tier = unit.get("provenance_tier", unit.get("tier"))
    if tier is not None and str(tier).strip():
        return _norm_tier(tier) in TERMINAL_TIERS
    return True


def _edge_is_applicable(edge: Any) -> bool:
    if not isinstance(edge, Mapping):
        return True
    if _coerce_bool(edge.get("applicable")) is False:
        return False
    if _coerce_bool(edge.get("not_applicable")) is True:
        return False
    topology = str(edge.get("topology") or edge.get("scheme_topology") or "").strip().lower()
    return topology != "not_applicable"


def _edge_extracted(edge: Any, graph_index: int, graphs: Sequence[Mapping[str, Any]],
                    units: Sequence[Mapping[str, Any]], unit_graph: Sequence[int | None],
                    lookup: Mapping[str, int]) -> bool:
    if not isinstance(edge, Mapping):
        return False
    for key in ("extracted", "has_terminal_structure", "terminal_structure", "has_structure"):
        if key in edge:
            b = _coerce_bool(edge.get(key))
            if b is not None:
                return b
    ps = edge.get("product_smiles")
    if isinstance(ps, str) and ps.strip():
        return True
    refs: list[str] = []
    for key in ("unit_uids", "unit_uid", "unit_ids", "units"):
        value = edge.get(key)
        if isinstance(value, str):
            refs.append(value)
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, str):
                    refs.append(item)
                elif isinstance(item, Mapping):
                    uid = item.get("unit_uid") or item.get("label")
                    if isinstance(uid, str):
                        refs.append(uid)
    candidate_indices: list[int] = []
    if refs:
        for ref in refs:
            idx = lookup.get(ref.strip())
            if idx is not None and idx not in candidate_indices:
                candidate_indices.append(idx)
    if not candidate_indices:
        candidate_indices = [i for i, gi in enumerate(unit_graph) if gi == graph_index]
        if not candidate_indices and len(graphs) == 1:
            candidate_indices = list(range(len(units)))
    if candidate_indices:
        arrow = None
        for key in ("arrow_id", "arrow", "edge_id", "id"):
            if edge.get(key) is not None:
                arrow = str(edge.get(key)).strip()
                break
        product_label = None
        for key in ("product_label", "label", "product"):
            if edge.get(key) is not None:
                product_label = str(edge.get(key)).strip()
                break
        matched: list[int] = []
        if arrow is not None:
            for i in candidate_indices:
                ua = units[i].get("arrow_id")
                if ua is not None and str(ua).strip() == arrow:
                    matched.append(i)
        if not matched and product_label is not None:
            for i in candidate_indices:
                keys = _unit_lookup_keys(units[i])
                if product_label in keys:
                    matched.append(i)
        if matched:
            return any(_unit_is_terminal(units[i]) for i in matched)
    return False


def _derive_coverage(units: Sequence[Mapping[str, Any]],
                     graphs: Sequence[Mapping[str, Any]],
                     unit_graph: Sequence[int | None],
                     applicable_flags: Sequence[bool],
                     terminal_flags: Sequence[bool],
                     warnings: list[str]) -> dict[str, Any]:
    if not graphs:
        applicable_idx = [i for i, ok in enumerate(applicable_flags) if ok]
        return {
            "applicable_reactions": len(applicable_idx),
            "extracted_reactions": sum(1 for i in applicable_idx if terminal_flags[i]),
            "not_applicable_reactions": len(units) - len(applicable_idx),
            "applicable_units": len(applicable_idx),
            "basis": "units",
            "warnings": [],
        }

    applicable_graph_indices = [gi for gi, g in enumerate(graphs) if _graph_applicable(g)]
    deduplicated_graph_indices = [gi for gi, g in enumerate(graphs) if _graph_deduplicated(g)]
    not_applicable_graph_indices = [
        gi for gi, g in enumerate(graphs)
        if not _graph_applicable(g) and not _graph_deduplicated(g)
    ]
    all_edge_counts = [_graph_edge_count(g) for g in graphs]
    all_edges = [_graph_edges(g) for g in graphs]
    if any(_graph_applicable(g) and all_edge_counts[gi] is None for gi, g in enumerate(graphs)):
        warnings.append("graph_edges_count_missing_fallback_to_units")
        applicable_idx = [i for i, ok in enumerate(applicable_flags) if ok]
        return {
            "applicable_reactions": len(applicable_idx),
            "extracted_reactions": sum(1 for i in applicable_idx if terminal_flags[i]),
            "not_applicable_reactions": len(units) - len(applicable_idx),
            "applicable_units": len(applicable_idx),
            "basis": "units_fallback",
            "warnings": ["graph_edges_count_missing_fallback_to_units"],
        }

    # Exact edge-level mapping when every applicable graph carries an edges list.
    if all(all_edges[gi] is not None for gi in applicable_graph_indices):
        lookup: dict[str, int] = {}
        for i, unit in enumerate(units):
            for key in _unit_lookup_keys(unit):
                lookup.setdefault(key, i)
        applicable_edges = 0
        extracted_edges = 0
        not_applicable_edges = 0
        deduplicated_edges = 0
        for gi in range(len(graphs)):
            edges = all_edges[gi]
            if _graph_deduplicated(graphs[gi]):
                if edges is not None:
                    deduplicated_edges += len(edges)
                continue
            if not _graph_applicable(graphs[gi]):
                if edges is not None:
                    not_applicable_edges += len(edges)
                continue
            for edge in edges or []:
                if not _edge_is_applicable(edge):
                    continue
                applicable_edges += 1
                if _edge_extracted(edge, gi, graphs, units, unit_graph, lookup):
                    extracted_edges += 1
        if extracted_edges > applicable_edges:
            warnings.append("extracted_edges_exceeds_applicable_edges")
        return {
            "applicable_reactions": applicable_edges,
            "extracted_reactions": extracted_edges,
            "not_applicable_reactions": not_applicable_edges,
            "deduplicated_reactions": deduplicated_edges,
            "applicable_units": sum(1 for ok in applicable_flags if ok),
            "basis": "graph_edges",
            "warnings": [],
        }

    # Counts-only graphs: denominator = sum(edges_count) of applicable graphs.
    applicable_edges = sum(all_edge_counts[gi] or 0 for gi in applicable_graph_indices)
    not_applicable_edges = sum(all_edge_counts[gi] or 0 for gi in not_applicable_graph_indices)
    deduplicated_edges = sum(all_edge_counts[gi] or 0 for gi in deduplicated_graph_indices)
    mapped_any = any(gi is not None for gi in unit_graph)
    if not mapped_any and units:
        warnings.append("graph_unit_mapping_missing_fallback_to_units")
        applicable_idx = [i for i, ok in enumerate(applicable_flags) if ok]
        return {
            "applicable_reactions": len(applicable_idx),
            "extracted_reactions": sum(1 for i in applicable_idx if terminal_flags[i]),
            "not_applicable_reactions": len(units) - len(applicable_idx),
            "applicable_units": len(applicable_idx),
            "basis": "units_fallback",
            "warnings": ["graph_unit_mapping_missing_fallback_to_units"],
        }
    unmapped = sum(1 for i, gi in enumerate(unit_graph) if gi is None and applicable_flags[i])
    if unmapped:
        warnings.append(f"units_without_graph_mapping:{unmapped}")
    keys: set[tuple[str, str]] = set()
    for i, unit in enumerate(units):
        if not applicable_flags[i] or not terminal_flags[i]:
            continue
        gi = unit_graph[i]
        gid = _graph_id(graphs[gi], gi) if gi is not None else "unmapped"
        arrow = unit.get("arrow_id")
        if arrow is None or not str(arrow).strip():
            arrow = unit.get("step_index")
        if arrow is None or not str(arrow).strip():
            arrow = unit.get("unit_uid") or unit.get("label") or f"unit-{i}"
        keys.add((gid, str(arrow).strip()))
    extracted_edges = len(keys)
    if extracted_edges > applicable_edges:
        warnings.append("extracted_edges_exceeds_applicable_edges")
    return {
        "applicable_reactions": applicable_edges,
        "extracted_reactions": extracted_edges,
        "not_applicable_reactions": not_applicable_edges,
        "deduplicated_reactions": deduplicated_edges,
        "applicable_units": sum(1 for ok in applicable_flags if ok),
        "basis": "graph_counts",
        "warnings": [],
    }


# ---- slot completeness helpers --------------------------------------------

_YIELD_EXPECTED_KEYS = (
    "yield_expected", "source_has_yield", "has_source_yield", "yield_required",
    "yield_in_source", "source_yield_reported", "yield_reported", "has_yield",
)
_YIELD_PLACEHOLDERS = {
    "", "-", "--", "—", "–", "n/a", "na", "n.d.", "nd", "n.r.", "nr", "none",
    "null", "unknown", "?", "not reported", "not determined", "no yield",
    "not_reported", "not_determined",
}


def _yield_placeholder(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, str):
        s = value.strip().lower()
        if s in _YIELD_PLACEHOLDERS:
            return True
        if any(token in s for token in ("not reported", "not determined", "no yield")):
            return True
    return False


def _has_usable_yield(unit: Mapping[str, Any]) -> bool:
    yp = unit.get("yield_percent")
    if yp is not None:
        f = _finite(yp)
        if f is not None and f >= 0:
            return True
    for key in ("yield_raw", "yield_value", "yield"):
        value = unit.get(key)
        if value is None:
            continue
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if math.isfinite(float(value)):
                return True
            continue
        if isinstance(value, str):
            if _yield_placeholder(value):
                continue
            if value.strip():
                return True
    return False


def _unit_yield_expectation(unit: Mapping[str, Any]) -> tuple[bool, str]:
    for key in _YIELD_EXPECTED_KEYS:
        if key in unit and unit.get(key) is not None:
            b = _coerce_bool(unit.get(key))
            if b is not None:
                return b, f"explicit:{key}"
    for container_key in ("recon", "source", "derivation", "meta"):
        container = unit.get(container_key)
        if isinstance(container, Mapping):
            for key in _YIELD_EXPECTED_KEYS:
                if key in container and container.get(key) is not None:
                    b = _coerce_bool(container.get(key))
                    if b is not None:
                        return b, f"explicit:{container_key}.{key}"
    if _yield_placeholder(unit.get("yield_raw")):
        if isinstance(unit.get("yield_raw"), str):
            return False, "inferred:yield_not_reported"
    evidence_yield = False
    for ev in unit.get("evidence") or []:
        if not isinstance(ev, Mapping):
            continue
        fp = str(ev.get("field_path") or ev.get("field") or "").lower()
        if "yield" in fp and not _yield_placeholder(ev.get("quote")):
            evidence_yield = True
            break
    if evidence_yield:
        return True, "inferred:evidence_yield"
    if _has_usable_yield(unit):
        return True, "inferred:yield_present"
    return False, "inferred:absent"


def _has_reactant(unit: Mapping[str, Any]) -> bool:
    value = unit.get("reactant_smiles")
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return any(isinstance(v, str) and v.strip() for v in value)
    return bool(value)


def _has_product(unit: Mapping[str, Any]) -> bool:
    value = unit.get("product_smiles")
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple)):
        return any(isinstance(v, str) and v.strip() for v in value)
    return bool(value)


def _has_conditions(unit: Mapping[str, Any]) -> bool:
    value = unit.get("conditions")
    if isinstance(value, Mapping):
        return any(_truthy(v) for v in value.values())
    if isinstance(value, (list, tuple)):
        return any(_truthy(v) for v in value)
    if isinstance(value, str):
        return bool(value.strip())
    return bool(value)


def _unit_missing_slots(unit: Mapping[str, Any]) -> tuple[list[str], bool, str]:
    missing: list[str] = []
    if not _has_reactant(unit):
        missing.append("reactant_smiles")
    if not _has_product(unit):
        missing.append("product_smiles")
    if not _has_conditions(unit):
        missing.append("conditions")
    yield_expected, yield_source = _unit_yield_expectation(unit)
    if yield_expected and not _has_usable_yield(unit):
        missing.append("yield")
    return missing, yield_expected, yield_source


def _derive_slots(units: Sequence[Mapping[str, Any]],
                  applicable_indices: Sequence[int],
                  terminal_flags: Sequence[bool],
                  warnings: list[str]) -> dict[str, Any]:
    eligible = len(applicable_indices)
    complete = 0
    extracted_eligible = 0
    extracted_complete = 0
    missing_slot_counts = {"reactant_smiles": 0, "product_smiles": 0, "conditions": 0, "yield": 0}
    missing_units: dict[str, list[str]] = {}
    yield_expected_units = 0
    explicit_units = 0
    inferred_units = 0
    for i in applicable_indices:
        unit = units[i]
        if terminal_flags[i]:
            extracted_eligible += 1
        missing, yexp, ysrc = _unit_missing_slots(unit)
        if yexp:
            yield_expected_units += 1
        if ysrc.startswith("explicit"):
            explicit_units += 1
        else:
            inferred_units += 1
        if missing:
            for slot in missing:
                missing_slot_counts[slot] = missing_slot_counts.get(slot, 0) + 1
            missing_units[_unit_label(unit)] = missing
        else:
            complete += 1
            if terminal_flags[i]:
                extracted_complete += 1
    if inferred_units:
        warnings.append(f"yield_expectation_inferred_for_{inferred_units}_units")
    return {
        "eligible_reactions": eligible,
        "complete_reactions": complete,
        "complete_slot_rate": (complete / eligible) if eligible > 0 else None,
        "extracted_eligible_reactions": extracted_eligible,
        "extracted_complete_reactions": extracted_complete,
        "missing_slot_counts": missing_slot_counts,
        "missing_units": missing_units,
        "yield_expected_units": yield_expected_units,
        "yield_expectation_explicit_units": explicit_units,
        "yield_expectation_inferred_units": inferred_units,
    }


def _derive_legacy(units: Sequence[Mapping[str, Any]], meta: Mapping[str, Any],
                   state: Mapping[str, Any], warnings: list[str]) -> dict[str, Any]:
    flag_units = 0
    provenance_units = 0
    legacy_units = 0
    examples: list[dict[str, Any]] = []
    for unit in units:
        fields = _unit_legacy_fields(unit)
        if not fields:
            continue
        legacy_units += 1
        if any(f in _LEGACY_BOOL_KEYS for f in fields):
            flag_units += 1
        if any(f not in _LEGACY_BOOL_KEYS for f in fields):
            provenance_units += 1
        if len(examples) < 20:
            examples.append({
                "label": _unit_label(unit),
                "unit_uid": unit.get("unit_uid"),
                "fields": fields,
            })
    seed = meta.get("seed") if isinstance(meta.get("seed"), Mapping) else {}
    seed_legacy_present = None
    if "legacy_structure_cache_present" in seed:
        seed_legacy_present = bool(seed.get("legacy_structure_cache_present"))
    no_legacy = None
    for container in (state, meta):
        if isinstance(container, Mapping) and "no_legacy_structure_cache" in container:
            b = _coerce_bool(container.get("no_legacy_structure_cache"))
            if b is not None:
                no_legacy = b
                break
    if seed_legacy_present:
        warnings.append("seed_legacy_structure_cache_present")
    if no_legacy is False:
        warnings.append("state_no_legacy_structure_cache_false")
    return {
        "legacy_cache_used": legacy_units,
        "units_with_legacy_cache_flag": flag_units,
        "units_with_legacy_provenance": provenance_units,
        "no_legacy_structure_cache": no_legacy,
        "seed_legacy_structure_cache_present": seed_legacy_present,
        "examples": examples,
    }


def _analyze_paper(paper_id: str, units: list[dict[str, Any]], meta: Mapping[str, Any],
                   state: Mapping[str, Any], state_dir: Path, state_source: str) -> dict[str, Any]:
    warnings: list[str] = []
    graphs = _extract_graphs(meta, state)
    unit_graph, map_warnings = _map_units_to_graphs(units, graphs)
    warnings.extend(map_warnings)
    applicable_flags: list[bool] = []
    for i, unit in enumerate(units):
        topology = _unit_topology(unit)
        if topology == "not_applicable":
            applicable_flags.append(False)
            continue
        gi = unit_graph[i]
        if gi is not None:
            applicable_flags.append(_graph_applicable(graphs[gi]))
        else:
            applicable_flags.append(True)
    terminal_flags = [_unit_is_terminal(u) for u in units]

    tiers = {t: 0 for t in PROVENANCE_TIERS}
    topology_counts = {t: 0 for t in SCHEME_TOPOLOGIES}
    for unit in units:
        tier = _norm_tier(unit.get("provenance_tier", unit.get("tier")))
        if tier:
            tiers[tier] = tiers.get(tier, 0) + 1
        else:
            tiers["UNSET"] = tiers.get("UNSET", 0) + 1
        topo = _unit_topology(unit) or "unset"
        topology_counts[topo] = topology_counts.get(topo, 0) + 1

    coverage = _derive_coverage(units, graphs, unit_graph, applicable_flags, terminal_flags, warnings)
    applicable_indices = [i for i, ok in enumerate(applicable_flags) if ok]
    slots = _derive_slots(units, applicable_indices, terminal_flags, warnings)
    legacy = _derive_legacy(units, meta, state, warnings)

    graph_topology: Counter[str] = Counter()
    graph_details: list[dict[str, Any]] = []
    applicable_graphs = 0
    not_applicable_graphs = 0
    deduplicated_graphs = 0
    applicable_edges_sum = 0
    not_applicable_edges_sum = 0
    deduplicated_edges_sum = 0
    extracted_edges_sum = 0
    graph_edges_known = True
    for gi, graph in enumerate(graphs):
        topo = _graph_topology(graph)
        graph_topology[topo] += 1
        app = _graph_applicable(graph)
        dedup = _graph_deduplicated(graph)
        if dedup:
            deduplicated_graphs += 1
        elif app:
            applicable_graphs += 1
        else:
            not_applicable_graphs += 1
        ecount = _graph_edge_count(graph)
        if ecount is None:
            graph_edges_known = False
        if dedup:
            deduplicated_edges_sum += ecount or 0
        elif app:
            applicable_edges_sum += ecount or 0
        else:
            not_applicable_edges_sum += ecount or 0
        detail = {
            "graph_id": _graph_id(graph, gi),
            "topology": topo,
            "applicable": app,
            "deduplicated": dedup,
            "raw_applicable": _coerce_bool(graph.get("applicable")),
            "nodes_count": _as_int(graph.get("nodes_count", graph.get("node_count"))),
            "edges_count": ecount,
            "unit_uids": _graph_unit_refs(graph),
            "reason": graph.get("reason"),
        }
        graph_details.append(detail)
    if coverage.get("basis") in {"graph_edges", "graph_counts"}:
        extracted_edges_sum = int(coverage.get("extracted_reactions") or 0)
    else:
        extracted_edges_sum = None  # type: ignore[assignment]

    engine_version = None
    for container in (meta, state):
        if isinstance(container, Mapping) and container.get("engine_version") is not None:
            engine_version = str(container.get("engine_version"))
            break
    if engine_version != "p6":
        warnings.append(f"engine_version_not_p6:{engine_version!r}")

    state_counts = state.get("counts") if isinstance(state.get("counts"), Mapping) else {}
    reported_counts = {
        key: state_counts.get(key) for key in (
            "units_total", "applicable_reaction_edges", "reaction_graphs_total",
            "not_applicable_graphs", "deduplicated_graphs", "legacy_cache_units",
            "provenance_tiers", "scheme_topologies", "m4_frozen",
            "manual_review_unlocked",
        ) if key in state_counts
    }
    reported_app_edges = reported_counts.get("applicable_reaction_edges")
    if isinstance(reported_app_edges, int) and reported_app_edges != coverage.get("applicable_reactions"):
        warnings.append(
            f"reported_applicable_edges_mismatch:{reported_app_edges}!={coverage.get('applicable_reactions')}"
        )
    reported_legacy = reported_counts.get("legacy_cache_units")
    if isinstance(reported_legacy, int) and reported_legacy != legacy.get("legacy_cache_used"):
        warnings.append(
            f"reported_legacy_cache_units_mismatch:{reported_legacy}!={legacy.get('legacy_cache_used')}"
        )

    summary = {
        "paper_id": paper_id,
        "state_dir": str(state_dir),
        "state_source": state_source,
        "engine_version": engine_version,
        "phase": state.get("phase", meta.get("phase")),
        "units_total": len(units),
        "tiers": tiers,
        "topology": topology_counts,
        "graphs": {
            "total": len(graphs),
            "applicable": applicable_graphs,
            "not_applicable": not_applicable_graphs,
            "deduplicated": deduplicated_graphs,
            "topology": dict(graph_topology),
            "applicable_edges": applicable_edges_sum if graph_edges_known or graphs else None,
            "not_applicable_edges": not_applicable_edges_sum if graph_edges_known or graphs else None,
            "deduplicated_edges": deduplicated_edges_sum if graph_edges_known or graphs else None,
            "extracted_edges": extracted_edges_sum,
            "basis": coverage.get("basis"),
            "details": graph_details,
        },
        "coverage": coverage,
        "slots": slots,
        "legacy": legacy,
        "reported_counts": reported_counts,
        "warnings": _dedupe(warnings),
    }
    return summary
