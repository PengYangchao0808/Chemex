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
