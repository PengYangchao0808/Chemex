"""P6 acceptance hard-gate tests (synthetic, isolated; never production).

Covers the four hard thresholds (95% / 90% / 90% / 5%), sample-size minimum,
legacy-cache exclusion, missing/unknown gold, state summary from state.json and
state.sqlite3 (read-only), and the CLI report path.
"""
from __future__ import annotations

import copy
import hashlib
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from chemex import p6_gate
from chemex.p6_gate import (
    THRESHOLDS,
    compute_structure_accuracy_from_gold,
    evaluate_gates,
    evaluate_state_dirs,
    gate_from_state_dirs,
    is_legacy_provenance,
    metrics_from_state_summary,
    normalize_metrics,
)
from chemex.scripts import p6_acceptance

ROOT = Path(__file__).resolve().parents[3]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _sample(n: int = 20, incorrect: int = 0, unsure: int = 0, *, start: int = 0) -> list[dict]:
    rows = []
    for i in range(n):
        if i < incorrect:
            result = "incorrect"
        elif i < incorrect + unsure:
            result = "unsure"
        else:
            result = "correct"
        rows.append({
            "reaction_id": f"R{start + i:03d}",
            "machine_pass": True,
            "human_blind_result": result,
        })
    return rows


def _passing_metrics() -> dict:
    return {
        "extractable_reaction_coverage": {
            "applicable_reactions": 20,
            "extracted_reactions": 19,
        },
        "structure_accuracy": {
            "structures_expected": 100,
            "structures_correct": 90,
            "legacy_cache_used": 0,
        },
        "complete_slot_rate": {
            "eligible_reactions": 100,
            "complete_reactions": 90,
        },
    }


def _all_pass_metrics() -> dict:
    metrics = _passing_metrics()
    metrics["false_pass_rate"] = {
        "sample_size": 20,
        "false_pass_count": 1,
        "unsure_count": 0,
    }
    return metrics


def _unit(
    uid: str,
    label: str,
    *,
    tier: str = "UNRESOLVED_GAP",
    topology: str = "single_step",
    graph_id: str = "g1",
    arrow_id: str = "a1",
    product_smiles: str | None = None,
    reactant_smiles: list[str] | None = None,
    conditions: dict | None = None,
    yield_raw: str | None = None,
    yield_percent: float | None = None,
    legacy_cache: bool = False,
    provenance: dict | None = None,
    **extra,
) -> dict:
    unit = {
        "unit_uid": uid,
        "label": label,
        "product_label": label,
        "graph_id": graph_id,
        "scheme_id": graph_id,
        "scheme_topology": topology,
        "arrow_id": arrow_id,
        "step_index": 1,
        "provenance_tier": tier,
        "legacy_cache": legacy_cache,
        "product_smiles": product_smiles,
        "reactant_smiles": reactant_smiles if reactant_smiles is not None else [],
        "conditions": conditions if conditions is not None else {},
        "yield_raw": yield_raw,
        "yield_percent": yield_percent,
        "status": "converged" if product_smiles else "pending",
        "structure_state": "verified" if product_smiles else "missing",
        "provenance": provenance if provenance is not None else {"source": "p6_graph"},
        "evidence": [],
    }
    unit.update(extra)
    return unit


def _graph(gid: str, *, topology: str = "single_step", applicable: bool = True,
           edges_count: int = 1, unit_uids: list[str] | None = None,
           deduplicated: bool = False) -> dict:
    return {
        "graph_id": gid,
        "topology": topology,
        "applicable": applicable,
        "nodes_count": 2,
        "edges_count": edges_count,
        "unit_uids": list(unit_uids or []),
        "arrow_ids": [],
        "deduplicated": deduplicated,
        "reason": "test graph",
    }


def _simple_state(paper: str = "P1", *, legacy: bool = False) -> dict:
    unit = _unit(
        "u1", "A1", tier="VERIFIED_DRAWN", graph_id="g1", arrow_id="a1",
        product_smiles="CCO", reactant_smiles=["CC=O"],
        conditions={"solvent": "EtOH"}, yield_raw="80%",
        legacy_cache=legacy,
        provenance={"structure_provenance": "p3_cache"} if legacy else {"source": "p6_graph"},
    )
    meta = {
        "engine_version": "p6",
        "paper_id": paper,
        "reaction_graphs": [_graph("g1", unit_uids=["u1"], edges_count=1)],
    }
    return {
        "schema": "chemex.skill-state.v1",
        "paper_id": paper,
        "phase": "work",
        "engine_version": "p6",
        "counts": {},
        "meta": meta,
        "units": [unit],
    }


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _dir_snapshot(path: Path) -> dict[str, tuple[int, str]]:
    out = {}
    for p in sorted(path.iterdir()):
        if p.is_file():
            out[p.name] = (p.stat().st_size, _file_sha(p))
    return out


# ---------------------------------------------------------------------------
# thresholds / all-pass / schema
# ---------------------------------------------------------------------------


def test_thresholds_are_frozen():
    assert THRESHOLDS == {
        "extractable_reaction_coverage": 0.95,
        "structure_accuracy": 0.90,
        "complete_slot_rate": 0.90,
        "false_pass_rate": 0.05,
        "min_false_pass_sample": 20,
    }


def test_all_four_gates_at_boundary_unlock_manual_review_only():
    metrics = _passing_metrics()
    metrics["false_pass_rate"] = {"sample_size": 20, "false_pass_count": 1, "unsure_count": 0}
    sample = _sample(20, incorrect=1)
    original_metrics = copy.deepcopy(metrics)
    original_sample = copy.deepcopy(sample)

    result = evaluate_gates(metrics, sample=sample, evaluated_at="2026-12-20T00:00:00Z")

    assert result["schema"] == "chemex.p6-gate.v1"
    assert result["evaluated_at"] == "2026-12-20T00:00:00Z"
    assert result["thresholds"] == THRESHOLDS
    assert result["failures"] == []
    assert result["all_gates_passed"] is True
    assert result["eligible"] is True
    assert result["unlocked"] is True
    assert result["manual_review_unlocked"] is True
    assert result["frozen"] is False
    assert result["m4_frozen"] is False
    assert result["m4_state"] == "UNLOCKED_FOR_MANUAL_REVIEW"
    assert result["sample_size"] == 20
    # Unlocking only opens manual review; the gate never signs human_confirmed.
    assert result["human_confirmed"] is False
    assert result["requires_human_confirmation"] is True
    assert result["checks"]["extractable_reaction_coverage"]["value"] == pytest.approx(0.95)
    assert result["checks"]["structure_accuracy"]["value"] == pytest.approx(0.90)
    assert result["checks"]["complete_slot_rate"]["value"] == pytest.approx(0.90)
    assert result["checks"]["false_pass_rate"]["value"] == pytest.approx(0.05)
    assert all(c["passed"] for c in result["checks"].values())
    # side-effect free
    assert metrics == original_metrics
    assert sample == original_sample
    # JSON-serialisable and round-trips
    text = json.dumps(result, ensure_ascii=False)
    assert json.loads(text)["manual_review_unlocked"] is True


def test_no_inputs_fails_closed_without_bad_prefixes():
    result = evaluate_gates({})
    assert result["manual_review_unlocked"] is False
    assert result["unlocked"] is False
    assert result["eligible"] is False
    assert result["frozen"] is True
    assert result["m4_frozen"] is True
    assert set(result["missing_data"]) == {"coverage", "gold", "slots", "sample"}
    for code in (
        "missing_extractable_reaction_coverage",
        "missing_gold",
        "missing_complete_slot_rate",
        "missing_sample",
    ):
        assert code in result["failures"]
    assert not any(code.startswith("extractable_reaction_coverage_missing") for code in result["failures"])
    assert not any(code.startswith("complete_slot_rate_missing") for code in result["failures"])


# ---------------------------------------------------------------------------
# (1) coverage 95% boundary
# ---------------------------------------------------------------------------


def test_coverage_95_boundary_is_inclusive_and_zero_denominator_fails():
    metrics = _all_pass_metrics()
    metrics["extractable_reaction_coverage"] = {"applicable_reactions": 20, "extracted_reactions": 19}
    ok = evaluate_gates(metrics)
    assert ok["checks"]["extractable_reaction_coverage"]["passed"] is True
    assert ok["manual_review_unlocked"] is True

    metrics["extractable_reaction_coverage"] = {"applicable_reactions": 20, "extracted_reactions": 18}
    bad = evaluate_gates(metrics)
    assert bad["checks"]["extractable_reaction_coverage"]["passed"] is False
    assert "extractable_reaction_coverage_below_threshold" in bad["failures"]
    assert bad["manual_review_unlocked"] is False
    assert bad["frozen"] is True

    metrics["extractable_reaction_coverage"] = {"applicable_reactions": 0, "extracted_reactions": 0}
    zero = evaluate_gates(metrics)
    assert "extractable_reaction_coverage_zero_denominator" in zero["failures"]
    assert zero["checks"]["extractable_reaction_coverage"]["value"] is None
    assert zero["manual_review_unlocked"] is False

    # NOT_APPLICABLE edges are excluded from the denominator by construction.
    metrics["extractable_reaction_coverage"] = {
        "applicable_reactions": 20, "extracted_reactions": 19, "not_applicable_reactions": 7,
    }
    assert evaluate_gates(metrics)["checks"]["extractable_reaction_coverage"]["passed"] is True


def test_percentage_and_fraction_scalars_are_normalized():
    metrics = _all_pass_metrics()
    metrics["extractable_reaction_coverage"] = 95.0
    metrics["complete_slot_rate"] = "90%"
    assert evaluate_gates(metrics)["manual_review_unlocked"] is True

    metrics["extractable_reaction_coverage"] = 0.95
    metrics["complete_slot_rate"] = 0.90
    assert evaluate_gates(metrics)["manual_review_unlocked"] is True

    metrics["extractable_reaction_coverage"] = 94.9
    assert "extractable_reaction_coverage_below_threshold" in evaluate_gates(metrics)["failures"]

    # Structure accuracy and false-pass rate require explicit counts/sample.
    metrics2 = _all_pass_metrics()
    metrics2["structure_accuracy"] = 0.99
    metrics2["false_pass_rate"] = 0.0
    invalid = evaluate_gates(metrics2)
    assert "structure_accuracy_counts_required" in invalid["failures"]
    assert "missing_gold" in invalid["failures"]
    assert "false_pass_counts_required" in invalid["failures"]
    assert invalid["manual_review_unlocked"] is False


# ---------------------------------------------------------------------------
# (2) structure accuracy 90% boundary, gold tiers, legacy cache
# ---------------------------------------------------------------------------


def test_structure_accuracy_90_boundary_and_legacy_cache_fails():
    metrics = _all_pass_metrics()
    metrics["structure_accuracy"] = {
        "structures_expected": 100, "structures_correct": 90, "legacy_cache_used": 0,
    }
    ok = evaluate_gates(metrics)
    assert ok["checks"]["structure_accuracy"]["passed"] is True
    assert ok["manual_review_unlocked"] is True

    metrics["structure_accuracy"] = {
        "structures_expected": 100, "structures_correct": 89, "legacy_cache_used": 0,
    }
    bad = evaluate_gates(metrics)
    assert bad["checks"]["structure_accuracy"]["passed"] is False
    assert "structure_accuracy_below_threshold" in bad["failures"]
    assert bad["manual_review_unlocked"] is False

    # Any legacy cache use is forbidden even when the raw count looks perfect.
    metrics["structure_accuracy"] = {
        "structures_expected": 100, "structures_correct": 100, "legacy_cache_used": 1,
    }
    legacy = evaluate_gates(metrics)
    assert legacy["checks"]["structure_accuracy"]["passed"] is False
    assert "structure_accuracy_legacy_cache_used" in legacy["failures"]
    assert legacy["checks"]["structure_accuracy"]["counts"]["structures_correct_eligible"] == 99
    assert legacy["checks"]["structure_accuracy"]["value"] == pytest.approx(0.99)
    assert legacy["manual_review_unlocked"] is False

    # Alternate lead field name + state-level legacy cross-check.
    metrics["structure_accuracy"] = {
        "structures_expected": 100, "structures_correct": 100, "structures_legacy_cache_used": 2,
    }
    alias = evaluate_gates(metrics)
    assert "structure_accuracy_legacy_cache_used" in alias["failures"]
    metrics["structure_accuracy"] = {
        "structures_expected": 100, "structures_correct": 100, "legacy_cache_used": 0,
    }
    state_legacy = evaluate_gates(metrics, state_legacy_cache_used=1)
    assert "structure_accuracy_legacy_cache_used" in state_legacy["failures"]
    assert state_legacy["manual_review_unlocked"] is False


def test_structure_gold_records_count_only_verified_drawn_and_inferred_bridged():
    records = []
    for i in range(45):
        records.append({
            "structure_id": f"p{i}", "role": "product", "provenance_tier": "VERIFIED_DRAWN",
            "correct": True, "legacy_cache": False,
        })
    for i in range(45):
        records.append({
            "structure_id": f"r{i}", "role": "reactant", "provenance_tier": "INFERRED_BRIDGED",
            "correct": True, "legacy_cache": False,
        })
    for i in range(10):
        records.append({
            "structure_id": f"s{i}", "role": "product", "provenance_tier": "INFERRED_SINGLE",
            "correct": True, "legacy_cache": False,
        })

    gold = {"frozen": True, "records": records}
    counts = compute_structure_accuracy_from_gold(gold)
    assert counts["structures_expected"] == 100
    assert counts["structures_correct"] == 100          # raw claimed correct
    assert counts["structures_correct_eligible"] == 90  # INFERRED_SINGLE never counts
    assert counts["by_tier"]["INFERRED_SINGLE"] == 10

    metrics = _all_pass_metrics()
    metrics.pop("structure_accuracy")
    ok = evaluate_gates(metrics, gold=gold)
    assert ok["checks"]["structure_accuracy"]["value"] == pytest.approx(0.90)
    assert ok["checks"]["structure_accuracy"]["passed"] is True
    assert ok["manual_review_unlocked"] is True
    assert ok["checks"]["structure_accuracy"]["counts"]["structures_correct_eligible"] == 90

    # INFERRED_SINGLE-only gold must not be reported as accurate.
    single_only = [dict(r) for r in records if r["provenance_tier"] == "INFERRED_SINGLE"]
    bad = evaluate_gates(metrics, gold=single_only)
    assert bad["checks"]["structure_accuracy"]["value"] == pytest.approx(0.0)
    assert bad["manual_review_unlocked"] is False

    # A legacy-cache record is excluded AND fails the gate.
    poisoned = copy.deepcopy(records)
    poisoned[0]["structure_source"] = "p3_cache"
    legacy = evaluate_gates(metrics, gold=poisoned)
    assert legacy["checks"]["structure_accuracy"]["counts"]["legacy_cache_used"] == 1
    assert legacy["checks"]["structure_accuracy"]["counts"]["structures_correct_eligible"] == 89
    assert "structure_accuracy_legacy_cache_used" in legacy["failures"]
    assert "structure_accuracy_below_threshold" in legacy["failures"]
    assert legacy["manual_review_unlocked"] is False


def test_gold_roles_must_cover_reactants_and_products():
    records = [
        {"structure_id": "p1", "role": "product", "provenance_tier": "VERIFIED_DRAWN", "correct": True},
        {"structure_id": "p2", "role": "product", "provenance_tier": "VERIFIED_DRAWN", "correct": True},
    ]
    result = evaluate_gates(_all_pass_metrics(), gold=records)
    assert "structure_accuracy_invalid_gold" in result["failures"]
    assert result["manual_review_unlocked"] is False


def test_unknown_gold_never_unlocks():
    metrics = _passing_metrics()
    metrics.pop("structure_accuracy")
    metrics["false_pass_rate"] = {"sample_size": 20, "false_pass_count": 0, "unsure_count": 0}
    result = evaluate_gates(metrics)
    assert result["checks"]["structure_accuracy"]["status"] == "unknown"
    assert "missing_gold" in result["failures"]
    assert "gold" in result["missing_data"]
    assert result["manual_review_unlocked"] is False
    assert result["frozen"] is True

    # Gold with only counts that do not cover structures is not gold either.
    bad_gold = evaluate_gates(metrics, gold={"note": "todo"})
    assert "missing_gold" in bad_gold["failures"]
    assert bad_gold["manual_review_unlocked"] is False


def test_legacy_provenance_detection():
    assert is_legacy_provenance("p3_cache") is True
    assert is_legacy_provenance("p2_cached_structure") is True
    assert is_legacy_provenance("p3_unit") is True
    assert is_legacy_provenance({"structure_provenance": "p3_e2e_snapshot"}) is True
    assert is_legacy_provenance({"legacy_cache": True}) is True
    assert is_legacy_provenance("legacy cache hit") is True
    assert is_legacy_provenance("p4_vlm_loop") is False
    assert is_legacy_provenance("p4_ledger_final") is False
    assert is_legacy_provenance({"source": "p6_graph", "legacy_cache": False}) is False


# ---------------------------------------------------------------------------
# (3) complete slot rate 90% boundary + yield rules
# ---------------------------------------------------------------------------


def test_complete_slot_rate_90_boundary_and_zero_denominator():
    metrics = _all_pass_metrics()
    metrics["complete_slot_rate"] = {"eligible_reactions": 100, "complete_reactions": 90}
    ok = evaluate_gates(metrics)
    assert ok["checks"]["complete_slot_rate"]["passed"] is True
    assert ok["manual_review_unlocked"] is True

    metrics["complete_slot_rate"] = {"eligible_reactions": 100, "complete_reactions": 89}
    bad = evaluate_gates(metrics)
    assert "complete_slot_rate_below_threshold" in bad["failures"]
    assert bad["manual_review_unlocked"] is False

    metrics["complete_slot_rate"] = {"eligible_reactions": 0, "complete_reactions": 0}
    zero = evaluate_gates(metrics)
    assert "complete_slot_rate_zero_denominator" in zero["failures"]
    assert zero["manual_review_unlocked"] is False


def test_state_slots_yield_expected_only_when_source_has_yield(tmp_path):
    units = [
        _unit("u1", "A1", tier="VERIFIED_DRAWN", arrow_id="a1", product_smiles="CCO",
              reactant_smiles=["CC=O"], conditions={"solvent": "EtOH"}, yield_raw="77%"),
        _unit("u2", "A2", tier="VERIFIED_DRAWN", arrow_id="a2", product_smiles="CCO",
              reactant_smiles=["CC=O"], conditions={"solvent": "EtOH"}),
        _unit("u3", "A3", tier="VERIFIED_DRAWN", arrow_id="a3", product_smiles="CCO",
              reactant_smiles=["CC=O"], conditions={"solvent": "EtOH"}, yield_raw="n.r."),
        _unit("u4", "A4", tier="VERIFIED_DRAWN", arrow_id="a4", product_smiles="CCO",
              reactant_smiles=[], conditions={"solvent": "EtOH"}, yield_raw="77%"),
        _unit("u5", "A5", tier="VERIFIED_DRAWN", arrow_id="a5", product_smiles="CCO",
              reactant_smiles=["CC=O"], conditions={"solvent": "EtOH"}, yield_expected=True),
        _unit("u6", "A6", tier="VERIFIED_DRAWN", arrow_id="a6", product_smiles="CCO",
              reactant_smiles=["CC=O"], conditions={"solvent": "EtOH"},
              evidence=[{"field_path": "yield_value", "quote": "80%"}]),
    ]
    state = {
        "schema": "chemex.skill-state.v1", "paper_id": "P_SLOT", "phase": "work",
        "engine_version": "p6", "counts": {},
        "meta": {"engine_version": "p6", "paper_id": "P_SLOT",
                 "reaction_graphs": [_graph("g1", edges_count=len(units),
                                             unit_uids=[u["unit_uid"] for u in units])]},
        "units": units,
    }
    _write_json(tmp_path / "P_SLOT" / "state.json", state)
    summary = gate_from_state_dirs(tmp_path)
    slots = summary["slots"]
    assert slots["eligible_reactions"] == 6
    assert slots["complete_reactions"] == 3  # u1, u2 (no yield in source), u3 (n.r.)
    assert slots["missing_slot_counts"] == {
        "reactant_smiles": 1, "product_smiles": 0, "conditions": 0, "yield": 2,
    }
    assert slots["yield_expected_units"] == 4
    assert slots["yield_expectation_explicit_units"] == 1
    assert slots["yield_expectation_inferred_units"] == 5
    # u6 has source yield evidence but no usable yield -> incomplete on yield.
    assert summary["papers"][0]["slots"]["missing_units"]["A6"] == ["yield"]


# ---------------------------------------------------------------------------
# (4) false-pass 5% boundary, sample size >= 20, unsure conservative
# ---------------------------------------------------------------------------


def test_false_pass_5pct_boundary_and_unsure_counts_as_error():
    metrics = _passing_metrics()
    metrics["false_pass_rate"] = {"sample_size": 20, "false_pass_count": 1, "unsure_count": 0}
    ok = evaluate_gates(metrics)
    assert ok["checks"]["false_pass_rate"]["passed"] is True
    assert ok["checks"]["false_pass_rate"]["value"] == pytest.approx(0.05)
    assert ok["manual_review_unlocked"] is True

    metrics["false_pass_rate"] = {"sample_size": 20, "false_pass_count": 2, "unsure_count": 0}
    bad = evaluate_gates(metrics)
    assert "false_pass_rate_above_threshold" in bad["failures"]
    assert bad["manual_review_unlocked"] is False

    # unsure is counted as a false pass (conservative).
    metrics["false_pass_rate"] = {"sample_size": 20, "false_pass_count": 0, "unsure_count": 1}
    unsure_ok = evaluate_gates(metrics)
    assert unsure_ok["checks"]["false_pass_rate"]["counts"]["effective_false_pass_count"] == 1
    assert unsure_ok["checks"]["false_pass_rate"]["value"] == pytest.approx(0.05)
    assert unsure_ok["checks"]["false_pass_rate"]["passed"] is True

    metrics["false_pass_rate"] = {"sample_size": 20, "false_pass_count": 1, "unsure_count": 1}
    unsure_bad = evaluate_gates(metrics)
    assert unsure_bad["checks"]["false_pass_rate"]["value"] == pytest.approx(0.10)
    assert unsure_bad["manual_review_unlocked"] is False


def test_false_pass_sample_list_and_minimum_sample_size():
    metrics = _passing_metrics()
    ok = evaluate_gates(metrics, sample=_sample(20, incorrect=1))
    assert ok["checks"]["false_pass_rate"]["passed"] is True
    assert ok["checks"]["false_pass_rate"]["counts"]["sample_size"] == 20
    assert ok["manual_review_unlocked"] is True

    too_small = evaluate_gates(metrics, sample=_sample(19, incorrect=0))
    assert "false_pass_sample_insufficient" in too_small["failures"]
    assert too_small["checks"]["false_pass_rate"]["passed"] is False
    assert too_small["manual_review_unlocked"] is False

    two_unsure = evaluate_gates(metrics, sample=_sample(20, incorrect=0, unsure=2))
    assert two_unsure["checks"]["false_pass_rate"]["value"] == pytest.approx(0.10)
    assert two_unsure["manual_review_unlocked"] is False

    # Non-machine-pass entries are not eligible for false-pass sampling.
    rows = _sample(20, incorrect=0) + [
        {"reaction_id": f"X{i}", "machine_pass": False, "human_blind_result": "incorrect"}
        for i in range(3)
    ]
    filtered = evaluate_gates(metrics, sample=rows)
    assert filtered["checks"]["false_pass_rate"]["counts"]["sample_size"] == 20
    assert filtered["checks"]["false_pass_rate"]["counts"]["excluded_non_machine_pass"] == 3
    assert filtered["manual_review_unlocked"] is True

    # Sample present but n<20 because non-machine-pass entries were excluded.
    small = _sample(19, incorrect=0) + [
        {"reaction_id": "X0", "machine_pass": False, "human_blind_result": "correct"}
    ]
    assert "false_pass_sample_insufficient" in evaluate_gates(metrics, sample=small)["failures"]


def test_missing_sample_fails_closed():
    result = evaluate_gates(_passing_metrics())
    assert "missing_sample" in result["failures"]
    assert "sample" in result["missing_data"]
    assert result["manual_review_unlocked"] is False
    assert result["checks"]["false_pass_rate"]["status"] == "unknown"


# ---------------------------------------------------------------------------
# state summary from state.json / state.sqlite3 (read-only)
# ---------------------------------------------------------------------------


def _make_state_json_fixture(state_root: Path) -> Path:
    paper_dir = state_root / "PA"
    units = [
        _unit("u1", "A1", tier="VERIFIED_DRAWN", graph_id="g1", arrow_id="a1",
              product_smiles="CCO", reactant_smiles=["CC=O"],
              conditions={"solvent": "EtOH"}, yield_raw="80%"),
        _unit("u2", "A2", tier="UNRESOLVED_GAP", graph_id="g1", arrow_id="a2",
              product_smiles=None, reactant_smiles=[],
              conditions={"solvent": "EtOH"}, yield_raw="70%"),
        _unit("u3", "A3", tier="VERIFIED_DRAWN", topology="scope_or_divergent", graph_id="g2",
              arrow_id="a1", product_smiles="CCO", reactant_smiles=["CC=O"],
              conditions={"solvent": "EtOH"}, yield_raw="50%"),
        _unit("u4", "A4", tier="UNRESOLVED_GAP", topology="not_applicable", graph_id="g3",
              arrow_id="a1"),
    ]
    state = {
        "schema": "chemex.skill-state.v1", "paper_id": "PA", "phase": "work",
        "engine_version": "p6",
        "counts": {
            "units_total": 4, "applicable_reaction_edges": 2,
            "reaction_graphs_total": 3, "not_applicable_graphs": 1,
            "deduplicated_graphs": 1, "legacy_cache_units": 0,
            "provenance_tiers": {"VERIFIED_DRAWN": 2, "INFERRED_BRIDGED": 0,
                                 "INFERRED_SINGLE": 0, "UNRESOLVED_GAP": 2},
            "scheme_topologies": {"single_step": 2, "multi_step_route": 0,
                                  "scope_or_divergent": 1, "not_applicable": 1},
            "m4_frozen": True, "manual_review_unlocked": False,
        },
        "meta": {
            "engine_version": "p6", "paper_id": "PA",
            "reaction_graphs": [
                _graph("g1", topology="single_step", applicable=True, edges_count=2,
                       unit_uids=["u1", "u2"]),
                _graph("g2", topology="scope_or_divergent", applicable=True, edges_count=1,
                       unit_uids=["u3"], deduplicated=True),
                _graph("g3", topology="not_applicable", applicable=False, edges_count=0,
                       unit_uids=["u4"]),
            ],
        },
        "units": units,
    }
    _write_json(paper_dir / "state.json", state)
    return paper_dir


def _make_state_sqlite_fixture(state_root: Path) -> Path:
    paper_dir = state_root / "PB"
    paper_dir.mkdir(parents=True, exist_ok=True)
    db = paper_dir / "state.sqlite3"
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE papers (paper_id TEXT PRIMARY KEY, meta_json TEXT)")
        con.execute(
            "CREATE TABLE units (unit_uid TEXT PRIMARY KEY, paper_id TEXT, label TEXT, "
            "status TEXT, page INTEGER, data_json TEXT, updated_at TEXT)"
        )
        meta = {
            "engine_version": "p6", "paper_id": "PB",
            "reaction_graphs": [
                _graph("gb1", topology="single_step", applicable=True, edges_count=1,
                       unit_uids=["b1"]),
            ],
        }
        con.execute("INSERT INTO papers(paper_id, meta_json) VALUES (?, ?)",
                    ("PB", json.dumps(meta, ensure_ascii=False)))
        unit = _unit(
            "b1", "B1", tier="VERIFIED_DRAWN", graph_id="gb1", arrow_id="a1",
            product_smiles="CCO", reactant_smiles=["CC=O"],
            conditions={"solvent": "EtOH"}, yield_raw="90%",
            legacy_cache=True,
            provenance={"structure_provenance": "p3_cache"},
        )
        con.execute(
            "INSERT INTO units(unit_uid, paper_id, label, status, page, data_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("b1", "PB", "B1", "converged", 1, json.dumps(unit, ensure_ascii=False), "2026-12-20T00:00:00Z"),
        )
        con.commit()
    finally:
        con.close()
    return paper_dir


def test_state_summary_reads_json_and_sqlite_without_writing(tmp_path):
    state_root = tmp_path / "skills"
    pa = _make_state_json_fixture(state_root)
    pb = _make_state_sqlite_fixture(state_root)
    before_pa = _dir_snapshot(pa)
    before_pb = _dir_snapshot(pb)

    summary = gate_from_state_dirs(state_root)

    assert summary["schema"] == "chemex.p6-state-summary.v1"
    assert summary["state_available"] is True
    assert summary["papers_total"] == 2
    assert summary["units_total"] == 5
    assert summary["tiers"] == {
        "VERIFIED_DRAWN": 3, "INFERRED_BRIDGED": 0,
        "INFERRED_SINGLE": 0, "UNRESOLVED_GAP": 2,
    }
    assert summary["topology"]["single_step"] == 3
    assert summary["topology"]["scope_or_divergent"] == 1
    assert summary["topology"]["not_applicable"] == 1
    assert summary["graphs"]["total"] == 4
    assert summary["graphs"]["applicable"] == 2
    assert summary["graphs"]["not_applicable"] == 1
    assert summary["graphs"]["deduplicated"] == 1
    assert summary["graphs"]["applicable_edges"] == 3
    assert summary["graphs"]["extracted_edges"] == 2
    assert summary["graphs"]["deduplicated_edges"] == 1
    assert summary["coverage"]["applicable_reactions"] == 3
    assert summary["coverage"]["extracted_reactions"] == 2
    assert summary["coverage"]["deduplicated_reactions"] == 1
    assert summary["slots"]["eligible_reactions"] == 3
    assert summary["slots"]["complete_reactions"] == 2
    assert summary["slots"]["missing_slot_counts"]["reactant_smiles"] == 1
    assert summary["slots"]["missing_slot_counts"]["product_smiles"] == 1
    assert summary["legacy"]["legacy_cache_used"] == 1
    assert summary["legacy"]["units_with_legacy_cache_flag"] == 1
    assert summary["legacy"]["units_with_legacy_provenance"] == 1
    assert summary["reported_counts"]["applicable_reaction_edges"] == 2

    by_paper = {p["paper_id"]: p for p in summary["papers"]}
    assert by_paper["PA"]["state_source"] == "state.json"
    assert by_paper["PB"]["state_source"] == "state.sqlite3"
    assert by_paper["PB"]["legacy"]["legacy_cache_used"] == 1
    assert by_paper["PA"]["coverage"]["applicable_reactions"] == 2
    assert by_paper["PA"]["coverage"]["extracted_reactions"] == 1
    assert by_paper["PA"]["graphs"]["deduplicated"] == 1
    # deduplicated graph (u3) is excluded from the applicable denominator
    assert by_paper["PA"]["slots"]["eligible_reactions"] == 2

    # read-only: no state file changed and no new sidecar file appeared
    assert _dir_snapshot(pa) == before_pa
    assert _dir_snapshot(pb) == before_pb

    derived = metrics_from_state_summary(summary)
    assert derived["extractable_reaction_coverage"] == {
        "applicable_reactions": 3, "extracted_reactions": 2,
        "not_applicable_reactions": 0,
    }
    assert derived["complete_slot_rate"] == {
        "eligible_reactions": 3, "complete_reactions": 2,
    }

    # State legacy cache use is a hard failure even when explicit gold claims 0.
    metrics = _all_pass_metrics()
    metrics["extractable_reaction_coverage"] = {
        "applicable_reactions": 20, "extracted_reactions": 19,
    }
    metrics["complete_slot_rate"] = {
        "eligible_reactions": 100, "complete_reactions": 90,
    }
    metrics["structure_accuracy"] = {
        "structures_expected": 100, "structures_correct": 100, "legacy_cache_used": 0,
    }
    locked = evaluate_state_dirs(state_root, metrics=metrics, sample=_sample(20, incorrect=1))
    assert "structure_accuracy_legacy_cache_used" in locked["failures"]
    assert locked["manual_review_unlocked"] is False
    assert locked["state_summary"]["legacy"]["legacy_cache_used"] == 1


def test_missing_state_root_is_reported_not_fatal(tmp_path):
    summary = gate_from_state_dirs(tmp_path / "does-not-exist")
    assert summary["state_available"] is False
    assert summary["units_total"] == 0
    assert summary["papers"] == []
    assert summary["coverage"]["applicable_reactions"] is None
    assert summary["slots"]["eligible_reactions"] is None
    assert any("state_root_missing" in w for w in summary["warnings"])
    assert metrics_from_state_summary(summary) == {}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _cli_fixture(tmp_path: Path) -> dict[str, Path]:
    state_root = tmp_path / "skills"
    _write_json(state_root / "P1" / "state.json", _simple_state("P1"))
    cohort = tmp_path / "cohort_metrics.json"
    _write_json(cohort, {
        "extractable_reaction_coverage": {"applicable_reactions": 20, "extracted_reactions": 19},
        "complete_slot_rate": {"eligible_reactions": 100, "complete_reactions": 90},
    })
    gold = tmp_path / "gold.json"
    _write_json(gold, {
        "frozen": True,
        "structure_accuracy": {
            "structures_expected": 100, "structures_correct": 90, "legacy_cache_used": 0,
        },
    })
    sample = tmp_path / "sample.json"
    _write_json(sample, _sample(20, incorrect=1))
    return {"state_root": state_root, "cohort": cohort, "gold": gold, "sample": sample}


def test_cli_all_pass_writes_report_only_to_out(tmp_path, capsys):
    paths = _cli_fixture(tmp_path)
    out = tmp_path / "reports" / "p6_acceptance.json"
    before = _dir_snapshot(paths["state_root"] / "P1")

    rc = p6_acceptance.main([
        "--state-root", str(paths["state_root"]),
        "--cohort-metrics", str(paths["cohort"]),
        "--gold", str(paths["gold"]),
        "--sample", str(paths["sample"]),
        "--out", str(out),
    ])
    captured = capsys.readouterr()
    assert rc == 0
    assert out.is_file()
    report = json.loads(captured.out)
    on_disk = json.loads(out.read_text(encoding="utf-8"))
    assert report == on_disk
    assert report["schema"] == "chemex.p6-acceptance.v1"
    assert report["manual_review_unlocked"] is True
    assert report["unlocked"] is True
    assert report["eligible"] is True
    assert report["frozen"] is False
    assert report["human_confirmed"] is False
    assert report["failures"] == []
    assert report["checks"]["extractable_reaction_coverage"]["passed"] is True
    assert report["checks"]["structure_accuracy"]["passed"] is True
    assert report["checks"]["complete_slot_rate"]["passed"] is True
    assert report["checks"]["false_pass_rate"]["passed"] is True
    assert report["inputs"]["gold_source"] == "file"
    assert report["inputs"]["sample_source"] == "file"
    assert report["inputs"]["coverage_source"] == "explicit_metrics"
    assert report["inputs"]["slot_source"] == "explicit_metrics"
    assert report["state"]["units_total"] == 1
    assert report["state_summary"]["papers_total"] == 1
    # Only --out was written; state dir is untouched.
    assert _dir_snapshot(paths["state_root"] / "P1") == before
    assert not (paths["state_root"] / "P1" / "report.json").exists()


def test_cli_default_is_locked_and_reports_missing_gold_and_sample(tmp_path, capsys):
    state_root = tmp_path / "skills"
    _write_json(state_root / "P1" / "state.json", _simple_state("P1"))

    rc = p6_acceptance.main(["--state-root", str(state_root)])
    out = capsys.readouterr().out
    assert rc == 0
    report = json.loads(out)
    assert report["manual_review_unlocked"] is False
    assert report["frozen"] is True
    assert "missing_gold" in report["failures"]
    assert "missing_sample" in report["failures"]
    assert "gold" in report["missing_data"] and "sample" in report["missing_data"]
    assert report["state"]["units_total"] == 1
    assert report["inputs"]["gold_source"] is None
    assert report["inputs"]["sample_source"] is None
    # State-derived coverage/slots are present but do not imply gold.
    assert report["checks"]["extractable_reaction_coverage"]["passed"] is True
    assert report["checks"]["complete_slot_rate"]["passed"] is True

    rc_strict = p6_acceptance.main(["--state-root", str(state_root), "--strict"])
    capsys.readouterr()
    assert rc_strict == 1


def test_cli_markdown_output(tmp_path, capsys):
    state_root = tmp_path / "skills"
    _write_json(state_root / "P1" / "state.json", _simple_state("P1"))
    out = tmp_path / "reports" / "p6_acceptance.md"
    rc = p6_acceptance.main(["--state-root", str(state_root), "--format", "md", "--out", str(out)])
    captured = capsys.readouterr().out
    assert rc == 0
    assert "# ChemEx P6 acceptance gate report" in captured
    assert "Manual review unlocked:** NO" in captured
    assert "missing_gold" in captured
    assert "## Hard gates" in captured
    assert out.is_file()
    assert out.read_text(encoding="utf-8").startswith("# ChemEx P6 acceptance gate report")


def test_cli_refuses_out_inside_state_dir(tmp_path, capsys):
    state_root = tmp_path / "skills"
    _write_json(state_root / "P1" / "state.json", _simple_state("P1"))
    rc = p6_acceptance.main([
        "--state-root", str(state_root),
        "--out", str(state_root / "P1" / "report.json"),
    ])
    err = capsys.readouterr().err
    assert rc == 2
    assert "must not be inside" in err
    assert not (state_root / "P1" / "report.json").exists()


def test_cli_module_entrypoint_runs(tmp_path):
    state_root = tmp_path / "skills"
    _write_json(state_root / "P1" / "state.json", _simple_state("P1"))
    proc = subprocess.run(
        [sys.executable, "-m", "chemex.scripts.p6_acceptance", "--state-root", str(state_root)],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=60,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["schema"] == "chemex.p6-acceptance.v1"
    assert report["manual_review_unlocked"] is False
    assert "missing_gold" in report["failures"]
    assert "missing_sample" in report["failures"]
