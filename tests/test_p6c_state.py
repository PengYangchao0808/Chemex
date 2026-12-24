"""P6-C strict state-machine helpers (pure graph validation; no heavy setup)."""
from __future__ import annotations

import pytest

from chemex import p6_graph


def _graph(**over):
    base = {"graph_id": "s1", "topology": "multi_step_route",
            "evidence_refs": [{"doc_id": "d", "page": 1, "quote": "q"}],
            "nodes": [{"node_id": "a", "label": "A", "drawn": True},
                      {"node_id": "i", "label": "I", "drawn": False},
                      {"node_id": "b", "label": "B", "drawn": True}],
            "edges": [{"arrow_id": "e1", "step_index": 1, "from": ["a"], "to": ["i"], "reaction_outcome": "formed"},
                      {"arrow_id": "e2", "step_index": 2, "from": ["i"], "to": ["b"], "reaction_outcome": "formed"}]}
    base.update(over)
    return base


def test_p6c_strict_explicit_step_edges_pass():
    g = p6_graph.normalize_graph(_graph(), "W1", strict_via=True)
    assert [e["arrow_id"] for e in g["edges"]] == ["e1", "e2"]


@pytest.mark.parametrize("strict", [False, True])
def test_p6c_strict_via_shortcut_raises(strict):
    with pytest.raises(p6_graph.GraphValidationError) as ei:
        p6_graph.normalize_graph(_graph(edges=[
            {"arrow_id": "e1", "step_index": 1, "from": ["a"], "to": ["b"], "via": ["i"],
             "skipped_steps": 1, "reaction_outcome": "formed"}]), "W1", strict_via=strict)
    assert ei.value.code == "VIA_SHORTCUT_FORBIDDEN"


def test_reaction_outcome_normalization():
    assert p6_graph.normalize_outcome("not formed") == "not_formed"
    assert p6_graph.normalize_outcome("formed") == "formed"
    assert p6_graph.normalize_outcome("trace") == "trace"
    assert p6_graph.normalize_outcome("complex mixture") == "complex_mixture"
    with pytest.raises(p6_graph.GraphValidationError):
        p6_graph.normalize_outcome("maybe")
