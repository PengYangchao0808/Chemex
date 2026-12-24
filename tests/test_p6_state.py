"""P6 reaction-graph state machine tests (isolated tmp workspaces only)."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pymupdf
import pytest
from PIL import Image

from chemex import skill_state
from chemex import p6_graph

PAPER = "W9100000001"


def _write_json(path: Path, obj) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _write_pdf(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    page = doc.new_page(width=612, height=792)
    y = 72
    for line in lines:
        page.insert_text((60, y), line, fontsize=9)
        y += 16
    doc.save(str(path)); doc.close()
    return path


def _png(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (120, 60), (240, 240, 240)).save(path)
    return path


def _p6_state_root(ws: Path) -> Path:
    return ws / "_scratch" / "chemex_v2_p6" / "skills"


def _state_dir(ws: Path) -> Path:
    return _p6_state_root(ws) / PAPER


def _init_p6(tmp_path: Path):
    ws = tmp_path / "ws"
    archive = ws / "data" / "literature" / "pipeline" / "archive" / f"2026_Test_{PAPER}"
    _write_pdf(archive / "paper.pdf", [
        "Scheme 1. A model two-step route from aldehyde to ester.",
        "Table 1. Scope of the model reaction.",
    ])
    inspect = {"tables": [], "schemes": [], "si_summary": {"provided": False, "page_count": 1}}
    out = skill_state.skill_init(PAPER, workspace=ws, state_root=_p6_state_root(ws), p6c=True,
                                 no_legacy_structure_cache=True, force=True, inspect_result=inspect)
    assert out["ok"] and out["engine_version"] == "p6" and out["m4_frozen"] is True
    assert out["units"]["units_total"] == 0
    return ws, out


def _graph_payload(ws: Path, task_id: str) -> dict:
    return {
        "kind": "reaction_graph", "paper_id": PAPER, "task_id": task_id,
        "graphs": [
            {
                "graph_id": "toc-001", "doc_id": f"{PAPER}-main", "page": 1,
                "caption": "Graphical abstract cartoon", "topology": "not_applicable", "applicable": False,
                "reason": "graphical_abstract cartoon; no single forward reaction",
                "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "Scheme 1. A model two-step route from aldehyde to ester."}],
                "nodes": [], "edges": [],
            },
            {
                "graph_id": "scheme-001", "doc_id": f"{PAPER}-main", "page": 1,
                "caption": "Scheme 1. A model two-step route from aldehyde to ester.",
                "topology": "multi_step_route", "applicable": True,
                "reason": "two arrows: aldehyde to alcohol, then alcohol to ester",
                "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "Scheme 1. A model two-step route from aldehyde to ester."}],
                "nodes": [
                    {"node_id": "nR", "label": "R", "drawn": True, "roles": ["reactant"], "is_anchor": True},
                    {"node_id": "nA", "label": "A", "drawn": True, "roles": ["product", "intermediate"], "anchor_hint": "ethanol"},
                    {"node_id": "nB", "label": "B", "drawn": True, "roles": ["product"], "anchor_hint": "acetic acid"},
                    {"node_id": "nI", "label": "I", "drawn": False, "roles": ["product", "intermediate"]},
                ],
                "edges": [
                    {"reaction_outcome": "formed", "arrow_id": "a1", "step_index": 1, "from": ["nR"], "to": ["nA"], "unit_label_hint": "A",
                     "reagents": ["NaBH4"], "solvent": "MeOH", "temperature": "0 C", "yield_raw": "90%", "yield_percent": 90,
                     "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "aldehyde to alcohol"}]},
                    {"reaction_outcome": "formed", "arrow_id": "a2", "step_index": 2, "from": ["nA"], "to": ["nB"], "unit_label_hint": "B",
                     "reagents": ["Jones"], "solvent": "acetone", "temperature": "rt", "yield_raw": "85%", "yield_percent": 85,
                     "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "alcohol to acid"}]},
                    {"reaction_outcome": "formed", "arrow_id": "a3", "step_index": 3, "from": ["nA"], "to": ["nI"], "unit_label_hint": "I",
                     "provenance_hint": "INFERRED_BRIDGED",
                     "reagents": ["Ac2O"], "yield_raw": None,
                     "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "one-pot acetylation"}]},
                ],
            },
        ],
    }


def _commit(ws: Path, payload: dict, name: str | None = None) -> dict:
    p = ws / "_tmp_payloads" / (name or f"{payload.get('task_id', 'payload')}.json")
    _write_json(p, payload)
    return skill_state.skill_commit(PAPER, p, workspace=ws, state_root=_p6_state_root(ws))


def _commit_err(ws: Path, payload: dict, name: str | None = None) -> skill_state.SkillError:
    with pytest.raises(skill_state.SkillError) as ei:
        _commit(ws, payload, name)
    return ei.value


def _text_prior(ws: Path, task_id: str) -> dict:
    return {"kind": "agent3_text_prior", "paper_id": PAPER, "task_id": task_id,
            "abbreviations": {}, "iupac": [], "hrms": []}


def _structure(ws: Path, task_id: str, label: str, product: str, reactants: list[str], **over) -> dict:
    d = {
        "kind": "agent2_structure_result", "paper_id": PAPER, "task_id": task_id, "label": label,
        "round_id": 1, "product_smiles": product, "reactant_smiles": reactants, "route_used": "anchor",
        "reaction_outcome": "formed", "crop_path": str(_png(ws / "_tmp_payloads" / f"{label}_crop.png")),
        "compare_renderer": "ketcher", "step_verify": {"passed": True, "layers": {"mass": {"passed": True}}},
        "compare_image": str(_png(ws / "_tmp_payloads" / f"{label}_compare.png")),
        "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "Scheme 1. A model two-step route from aldehyde to ester."}],
        "visual_review": {"verdict": "MATCH", "issues": [], "notes": "unit test"}, "provenance_tier": "VERIFIED_DRAWN",
    }
    d.update(over)
    return d


def _all_tasks(ws: Path) -> list[dict]:
    conn = sqlite3.connect(str(_state_dir(ws) / "state.sqlite3"))
    conn.row_factory = sqlite3.Row
    try:
        return [json.loads(r["data_json"]) for r in conn.execute("SELECT data_json FROM tasks ORDER BY seq")]
    finally:
        conn.close()


def _all_units(ws: Path) -> list[dict]:
    conn = sqlite3.connect(str(_state_dir(ws) / "state.sqlite3"))
    conn.row_factory = sqlite3.Row
    try:
        return [json.loads(r["data_json"]) for r in conn.execute("SELECT data_json FROM units")]
    finally:
        conn.close()


def test_graph_normalization_requires_arrow_units_and_topology_consistency():
    with pytest.raises(p6_graph.GraphValidationError) as ei:
        p6_graph.normalize_graph({"graph_id": "s1", "topology": "single_step", "nodes": [],
                                  "edges": []}, PAPER)
    assert ei.value.code in {"GRAPH_NODES_REQUIRED", "GRAPH_EDGES_REQUIRED"}
    base = {"graph_id": "s2", "topology": "not_applicable", "reason": "conceptual",
            "evidence_refs": [{"doc_id": "d", "page": 1, "quote": "caption"}]}
    with pytest.raises(p6_graph.GraphValidationError) as ei2:
        p6_graph.normalize_graph({**base, "edges": [{"reaction_outcome": "formed", "arrow_id": "a", "from": ["x"], "to": ["y"]}]}, PAPER)
    assert ei2.value.code == "NOT_APPLICABLE_HAS_EDGES"
    g = p6_graph.normalize_graph({"graph_id": "s3", "topology": "single_step", "nodes": [
        {"node_id": "a", "label": "1", "drawn": True}, {"node_id": "b", "label": "2", "drawn": True}],
        "edges": [{"reaction_outcome": "formed", "arrow_id": "a1", "from": ["a"], "to": ["b"], "yield_raw": "80%"}]}, PAPER)
    assert g["applicable"] and g["edges"][0]["provenance_hint"] == "VERIFIED_DRAWN"
    with pytest.raises(p6_graph.GraphValidationError) as ei3:
        p6_graph.normalize_graph({"graph_id": "s4", "topology": "single_step", "nodes": [
            {"node_id": "a", "label": "1"}, {"node_id": "b", "label": "2"}, {"node_id": "c", "label": "3"}],
            "edges": [{"reaction_outcome": "formed", "arrow_id": "a1", "from": ["a"], "to": ["b"]}, {"reaction_outcome": "formed", "arrow_id": "a2", "from": ["b"], "to": ["c"]}]}, PAPER)
    assert ei3.value.code == "SINGLE_STEP_MUST_HAVE_ONE_EDGE"


def test_p6_graph_survey_dynamic_units_and_not_applicable_exclusion(tmp_path):
    ws, out = _init_p6(tmp_path)
    task = out["tasks"]["created"][0]
    assert task.endswith("agent1_graph_survey.paper.r1")
    payload = _graph_payload(ws, task)
    res = _commit(ws, payload)
    created = res["result"]["units_created"]
    assert created == ["A", "B", "I"]
    assert res["result"]["graphs"]["not_applicable_graphs"] == 1
    assert res["result"]["graphs"]["excluded_graphs"] == ["toc-001"]
    assert res["result"]["graphs"]["edges"] == 3
    state = json.loads((_state_dir(ws) / "state.json").read_text(encoding="utf-8"))
    c = state["counts"]
    assert c["units_total"] == 3 and c["not_applicable_graphs"] == 1
    assert c["applicable_reaction_edges"] == 3
    units = {u["label"]: u for u in _all_units(ws)}
    assert units["I"]["drawn_product"] is False
    assert units["I"]["provenance_hint"] == "INFERRED_BRIDGED"
    assert units["A"]["scheme_topology"] == "multi_step_route"
    assert units["A"]["arrow_id"] == "a1" and units["A"]["step_index"] == 1
    assert units["B"]["conditions"]["reagents"] == ["Jones"]
    assert units["A"]["yield_raw"] == "90%"
    # A not_applicable graph is recorded but never becomes a gap unit.
    conn = sqlite3.connect(str(_state_dir(ws) / "state.sqlite3"))
    try:
        assert conn.execute("SELECT COUNT(*) FROM reaction_graphs WHERE topology='not_applicable'").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM units").fetchone()[0] == 3
        assert conn.execute("SELECT COUNT(*) FROM graph_edges").fetchone()[0] == 3
    finally:
        conn.close()


def test_p6_verified_drawn_requires_compare_image_and_visual_only_can_converge(tmp_path):
    ws, out = _init_p6(tmp_path)
    _commit(ws, _graph_payload(ws, out["tasks"]["created"][0]))
    tp = next(t for t in _all_tasks(ws) if t["kind"] == "agent3_text_prior")
    _commit(ws, _text_prior(ws, tp["task_id"]))
    task_a = next(t for t in _all_tasks(ws) if t["kind"] == "agent2_structure_plan" and t["label"] == "A")
    # No compare image -> rejected, status unchanged.
    bad = _structure(ws, task_a["task_id"], "A", "CCO", ["CC=O"])
    bad["compare_image"] = ""
    err = _commit_err(ws, bad)
    assert err.code == "COMPARE_IMAGE_REQUIRED"
    assert {u["label"]: u["status"] for u in _all_units(ws)}["A"] == "pending"
    # With compare + visual MATCH and no HRMS target, P6 uses the visual-only branch.
    ok = _commit(ws, _structure(ws, task_a["task_id"], "A", "CCO", ["CC=O"]))
    assert ok["result"]["provenance_tier"] == "VERIFIED_DRAWN"
    assert ok["result"]["status"] == "converged"
    unit = next(u for u in _all_units(ws) if u["label"] == "A")
    assert unit["verification_strength"] == "visual_only"
    assert unit["legacy_cache"] is False
    assert unit["provenance_tier"] == "VERIFIED_DRAWN"
    assert unit["reactant_smiles"] == ["CC=O"]


def test_p6_bridge_closed_passes_and_stereo_mismatch_is_rejected(tmp_path):
    ws, out = _init_p6(tmp_path)
    _commit(ws, _graph_payload(ws, out["tasks"]["created"][0]))
    tp = next(t for t in _all_tasks(ws) if t["kind"] == "agent3_text_prior")
    _commit(ws, _text_prior(ws, tp["task_id"]))
    tasks = {t["label"]: t for t in _all_tasks(ws) if t["kind"] == "agent2_structure_plan"}
    _commit(ws, _structure(ws, tasks["A"]["task_id"], "A", "CCO", ["CC=O"]))
    _commit(ws, _structure(ws, tasks["B"]["task_id"], "B", "CC(=O)O", ["CC=O"]))
    # bridge target is B; predicted terminal equals B -> closed; candidate is an ester intermediate
    payload = _structure(ws, tasks["I"]["task_id"], "I", "CC(=O)OC", ["CC(=O)O", "CO"],
                         provenance_tier="INFERRED_BRIDGED", compare_image="", visual_review=None,
                         derivation={"anchor_labels": ["A", "B"], "rationale": "alcohol -> acid -> ester; A and B anchor both ends",
                                     "method": "double_anchor_bridge", "steps": [{"step_index": 3, "conditions": {"reagents": ["Ac2O"]}}],
                                     "bridge_terminal_smiles": "CC(=O)O", "bridge_target_smiles": "CC(=O)O"})
    ok = _commit(ws, payload)
    assert ok["result"]["provenance_tier"] == "INFERRED_BRIDGED"
    assert ok["result"]["status"] == "converged"
    unit = next(u for u in _all_units(ws) if u["label"] == "I")
    assert unit["bridge_check"]["closed"] is True
    assert unit["visual_state"] == "not_applicable"
    assert unit["verification_strength"] == "bridge_closed"
    assert unit["compare_image"] is None
    # Now prove a stereo mismatch cannot pass bridge: build a second P6 paper state quickly is heavier;
    # instead call the same deterministic gate directly.
    b = skill_state._p6_bridge_check("C[C@H](O)CC", "C[C@@H](O)CC")
    assert b["closed"] is False and b["connectivity_match"] is True and b["verdict"] == "STEREO_MISMATCH"


def test_p6_inferred_single_stays_yellow_and_is_not_counted_correct(tmp_path):
    ws, out = _init_p6(tmp_path)
    _commit(ws, _graph_payload(ws, out["tasks"]["created"][0]))
    tp = next(t for t in _all_tasks(ws) if t["kind"] == "agent3_text_prior")
    _commit(ws, _text_prior(ws, tp["task_id"]))
    tasks = {t["label"]: t for t in _all_tasks(ws) if t["kind"] == "agent2_structure_plan"}
    _commit(ws, _structure(ws, tasks["A"]["task_id"], "A", "CCO", ["CC=O"]))
    payload = _structure(ws, tasks["I"]["task_id"], "I", "CC(=O)OC", ["CC(=O)O", "CO"],
                         provenance_tier="INFERRED_SINGLE", compare_image="", visual_review=None,
                         derivation={"anchor_labels": ["A"], "rationale": "single-anchor esterification guess"})
    ok = _commit(ws, payload)
    assert ok["result"]["status"] == "needs_review"
    unit = next(u for u in _all_units(ws) if u["label"] == "I")
    assert unit["provenance_tier"] == "INFERRED_SINGLE"
    assert unit["stop_reason"] == "INFERRED_SINGLE_PENDING_SAMPLING"
    assert unit["review_packet"]["kind"] == "inferred_single"
    assert unit["review_packet"]["can_be_auto_accepted"] is False


def test_p6_phase_is_frozen_m4_without_gate_and_audit_cannot_confirm(tmp_path):
    ws, out = _init_p6(tmp_path)
    _commit(ws, _graph_payload(ws, out["tasks"]["created"][0]))
    tp = next(t for t in _all_tasks(ws) if t["kind"] == "agent3_text_prior")
    _commit(ws, _text_prior(ws, tp["task_id"]))
    tasks = {t["label"]: t for t in _all_tasks(ws) if t["kind"] == "agent2_structure_plan"}
    for label, product, reactants in (("A", "CCO", ["CC=O"]), ("B", "CC(=O)O", ["CC=O"])):
        _commit(ws, _structure(ws, tasks[label]["task_id"], label, product, reactants))
    # I stays pending -> phase work. Give an honest gap for I.
    gap = {"kind": "agent2_structure_result", "paper_id": PAPER, "task_id": tasks["I"]["task_id"],
           "label": "I", "round_id": 1, "product_smiles": "", "reactant_smiles": [],
           "suggested_action": "NEEDS_ARROW_LEVEL_SPLIT", "gap_codes": ["MULTI_STEP"],
           "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "one-pot acetylation"}]}
    _commit(ws, gap)
    next_batch = skill_state.skill_next(PAPER, workspace=ws, state_root=_p6_state_root(ws))
    assert next_batch["phase"] in {"work", "frozen_m4"}
    assert next_batch["ready_for_human"] is False
    audit = next(t for t in _all_tasks(ws) if t["kind"] == "audit")
    _commit(ws, {"kind": "audit", "paper_id": PAPER, "task_id": audit["task_id"],
                 "findings": [{"label": "A", "kind": "ok", "detail": "model"}],
                 "dispatch": [{"label": "A", "action": "none", "reason": "model"}]})
    after = skill_state.skill_next(PAPER, workspace=ws, state_root=_p6_state_root(ws))
    assert after["phase"] == "frozen_m4"
    assert after["ready_for_human"] is False and after["m4_frozen"] is True
    assert "FROZEN" in after["next"] or "frozen" in after["next"]
    # audit/commit guard still refuses human confirmation payloads
    assert "confirm" in skill_state._guard_payload.__doc__.lower() if skill_state._guard_payload.__doc__ else True
    bad = {"kind": "audit", "paper_id": PAPER, "task_id": audit["task_id"], "human_confirmed": True}
    err = _commit_err(ws, bad)
    assert err.code == "HUMAN_CONFIRMATION_FORBIDDEN"

def test_p6_edge_alias_scoping_and_duplicate_graph_dedup(tmp_path):
    ws, out = _init_p6(tmp_path)
    payload = {
        "kind": "reaction_graph", "paper_id": PAPER, "task_id": out["tasks"]["created"][0],
        "graphs": [
            {"graph_id": "scheme-001", "doc_id": f"{PAPER}-main", "page": 1, "caption": "Scheme 1.",
             "topology": "scope_or_divergent", "applicable": True,
             "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "Scheme 1."}],
             "existing_p5_labels": ["A", "B"],
             "nodes": [{"node_id": "nR", "label": "R", "drawn": True}, {"node_id": "nA", "label": "A", "drawn": True},
                       {"node_id": "nB", "label": "B", "drawn": True}],
             "edges": [
                 {"reaction_outcome": "formed", "arrow_id": "a1", "step_index": 1, "from": ["nR"], "to": ["nA"], "old_p5_label": "A",
                  "conditions": {"solvent": "THF"}, "yield_raw": "80%"},
                 {"reaction_outcome": "formed", "arrow_id": "a2", "step_index": 1, "from": ["nR"], "to": ["nB"], "old_p5_label": "B",
                  "conditions": {"solvent": "THF"}, "yield_raw": "70%"}]},
            {"graph_id": "scheme-002", "doc_id": f"{PAPER}-main", "page": 1, "caption": "Scheme 2 general arrow.",
             "topology": "scope_or_divergent", "applicable": True, "duplicate_of": "scheme-001",
             "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "Scheme 2 general arrow."}],
             "nodes": [{"node_id": "xR", "label": "R", "drawn": False}, {"node_id": "xA", "label": "A", "drawn": False},
                       {"node_id": "xB", "label": "B", "drawn": False}],
             "edges": [
                 {"reaction_outcome": "formed", "arrow_id": "g1", "step_index": 1, "from": ["xR"], "to": ["xA"]},
                 {"reaction_outcome": "formed", "arrow_id": "g2", "step_index": 1, "from": ["xR"], "to": ["xB"]}]},
        ],
    }
    res = _commit(ws, payload)
    assert res["result"]["units_created"] == ["A", "B"]
    assert res["result"]["graphs"]["deduplicated_graphs"] == ["scheme-002"]
    units = {u["label"]: u for u in _all_units(ws)}
    assert units["A"]["aliases"] == ["A"]
    assert units["B"]["aliases"] == ["B"]  # not polluted by graph-level A/B list
    assert units["A"]["yield_raw"] == "80%"
    state = json.loads((_state_dir(ws) / "state.json").read_text(encoding="utf-8"))
    assert state["counts"]["units_total"] == 2
    assert state["counts"]["applicable_reaction_edges"] == 2
    assert state["counts"]["deduplicated_graphs"] == 1
    assert state["counts"]["not_applicable_graphs"] == 0

def test_p6_record_gate_only_unlocks_with_all_checks_and_blind_sample(tmp_path):
    ws, out = _init_p6(tmp_path)
    _commit(ws, _graph_payload(ws, out["tasks"]["created"][0]))
    tp = next(t for t in _all_tasks(ws) if t["kind"] == "agent3_text_prior")
    _commit(ws, _text_prior(ws, tp["task_id"]))
    tasks = {t["label"]: t for t in _all_tasks(ws) if t["kind"] == "agent2_structure_plan"}
    for label, product, reactants in (("A", "CCO", ["CC=O"]), ("B", "CC(=O)O", ["CC=O"])):
        _commit(ws, _structure(ws, tasks[label]["task_id"], label, product, reactants))
    gap = {"kind": "agent2_structure_result", "paper_id": PAPER, "task_id": tasks["I"]["task_id"],
           "label": "I", "round_id": 1, "product_smiles": "", "reactant_smiles": [],
           "suggested_action": "NEEDS_ARROW_LEVEL_SPLIT", "gap_codes": ["MULTI_STEP"],
           "evidence_refs": [{"doc_id": f"{PAPER}-main", "page": 1, "quote": "one-pot acetylation"}]}
    _commit(ws, gap)
    audit = next(t for t in _all_tasks(ws) if t["kind"] == "audit")
    _commit(ws, {"kind": "audit", "paper_id": PAPER, "task_id": audit["task_id"],
                 "findings": [{"label": "A", "kind": "ok", "detail": "model"}],
                 "dispatch": [{"label": "A", "action": "none", "reason": "model"}]})
    assert skill_state.skill_next(PAPER, workspace=ws, state_root=_p6_state_root(ws))["phase"] == "frozen_m4"
    req = ("extractable_reaction_coverage", "structure_accuracy", "complete_slot_rate", "false_pass_rate")
    # missing blind sample -> stays frozen even if flags claim success
    gate = {"all_gates_passed": True, "manual_review_unlocked": True, "human_confirmed": False,
            "sample_size": 0, "evaluated_at": "2026-12-20T00:00:00Z", "failures": [],
            "thresholds": {}, "checks": {k: {"passed": True, "value": 1.0, "status": "pass"} for k in req},
            "inputs": {"state_dirs": [str(_state_dir(ws))]}}
    res = skill_state.record_p6_gate(gate, workspace=ws)
    assert res["manual_review_unlocked"] is False
    assert skill_state.skill_next(PAPER, workspace=ws, state_root=_p6_state_root(ws))["phase"] == "frozen_m4"
    gate["sample_size"] = 20
    with pytest.raises(skill_state.SkillError, match="25"):
        skill_state.record_p6_gate(gate, workspace=ws)
    gate.update(sample_size=25, blind_review={"random":25,"highrisk":12,"precheck_passed":True,"packet_id":"fixture"})
    res = skill_state.record_p6_gate(gate, workspace=ws)
    assert res["manual_review_unlocked"] is True
    after = skill_state.skill_next(PAPER, workspace=ws, state_root=_p6_state_root(ws))
    assert after["phase"] == "ready_for_human" and after["ready_for_human"] is True
    assert after["m4_frozen"] is False
    with pytest.raises(skill_state.SkillError) as ei:
        skill_state.record_p6_gate({**gate, "human_confirmed": True}, workspace=ws)
    assert ei.value.code == "HUMAN_CONFIRMATION_FORBIDDEN"


