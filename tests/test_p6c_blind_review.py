"""Tests for the P6-C single-page blind review tool.

Synthetic P6-C states only (tmp_path); no production DB, no real P6-C state is
written or required. The formal classifier is used unless explicitly patched.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import re
import threading
from pathlib import Path

import pytest

from chemex import p6_gate
from chemex.engine import blind_sample
from chemex.scripts import p6_acceptance
from chemex.scripts import p6c_blind_review as br

PNG_SIG = b"\x89PNG\r\n\x1a\n" + b"synthetic-blind-review-image"



def _write_png(path: Path, tag: bytes = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PNG_SIG + tag)
    return path


def _uid(paper: str, label: str) -> str:
    return hashlib.sha1(f"{paper}|{label}".encode("utf-8")).hexdigest()[:16]


def make_unit(paper: str, label: str, *, compare_path=None, crop_path=None, **over):
    """A conservative GREEN-looking unit; triage_light can be overridden."""
    uid = _uid(paper, label)
    unit = {
        "unit_uid": uid,
        "label": label,
        "product_label": label,
        "aliases": [label],
        "labels": [label],
        "status": "converged",
        "stop_reason": "no_action",
        "kind": "reaction_edge",
        "scheme_topology": "single_step",
        "graph_id": f"g-{paper}",
        "arrow_id": "a1",
        "step_index": 1,
        "reactant_labels": ["1"],
        "reactant_smiles": ["CCO"],
        "product_smiles": "CC=O",
        "conditions": {
            "conditions_raw": "DMP; DCM; rt; 2 h",
            "reagents": ["DMP"],
            "solvent": "DCM",
            "temperature": "rt",
            "time": "2 h",
            "notes": "test conditions",
        },
        "yield_raw": "80%",
        "yield_percent": 80.0,
        "reaction_outcome": "formed",
        "provenance_tier": "VERIFIED_DRAWN",
        "provenance": {"source": "test"},
        "legacy_cache": False,
        "hrms_status": "MATCH",
        "hrms_result": {
            "status": "MATCH",
            "delta_ppm": 1.25,
            "delta_da": 0.0004,
            "calc_formula": "C2H4O",
            "observed_formula": "C2H4O",
            "observed_mz": 45.0335,
            "calc_mz": 45.0335,
            "formula_match": True,
            "mass_match": True,
            "adduct": "[M+H]+",
        },
        "step_verify": {
            "ok": True,
            "schema": "chemex.p6c.step-verify.v1",
            "passed": True,
            "layers": {
                "valence": {"passed": True, "status": "pass", "detail": "SanitizeMol ok"},
                "stereo_lock": {"passed": True, "status": "pass", "locked_tetrahedral_centers": 0, "mcs_atoms": 3},
                "formula_rule": {
                    "passed": True, "status": "pass", "reaction_type": "oxidation",
                    "delta": {"H": -2}, "delta_formula": "-H2", "detail": "matched",
                },
                "stereo_audit": {
                    "passed": True, "status": "pass", "stereo_flag": False,
                    "unspecified_centers": [], "unspecified_double_bonds": [], "text_stereo_hint": False,
                    "detail": "unspecified stereo without a textual stereo cue is recorded as YELLOW sampling flag, not a hard fail",
                },
                "closure": {"passed": True, "status": "not_requested", "detail": "endpoint closure not requested on this step"},
            },
            "failures": [],
            "stereo_flag": False,
            "warnings": [],
        },
        "stereo_flag": False,
        "stereo_audit": {"stereo_flag": False},
        "triage_light": None,
        "visual_state": "verified",
        "visual_review": {"verdict": "MATCH", "notes": "match", "round_id": 1},
        "compare_image": str(compare_path) if compare_path is not None else None,
        "crop_path": str(crop_path) if crop_path is not None else None,
        "gap_codes": [],
        "via_node_ids": [],
        "derivation": {"via_node_ids": [], "skipped_steps": 0},
        "bridge_check": {},
    }
    unit.update(over)
    return unit


def write_papers(root: Path, papers: dict[str, list[dict]]) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for paper, units in papers.items():
        pdir = root / paper
        pdir.mkdir(parents=True, exist_ok=True)
        state = {
            "schema": "chemex.skill-state.v1",
            "engine_version": "p6",
            "paper_id": paper,
            "phase": "frozen_m4",
            "units": units,
            "meta": {
                "reaction_graphs": [
                    {
                        "graph_id": f"g-{paper}",
                        "caption": f"Test scheme for {paper}",
                        "topology": "multi_step_route",
                        "unit_labels": [u["label"] for u in units],
                    }
                ]
            },
        }
        (pdir / "state.json").write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    return root


def _unit_assets(tmp_path: Path):
    assets = tmp_path / "assets"
    assets.mkdir(exist_ok=True)

    def unit(paper: str, label: str, light: str | None = "GREEN", **over):
        compare = _write_png(assets / f"{paper}__{label}__compare.png", f"{paper}:{label}".encode("utf-8"))
        u = make_unit(paper, label, compare_path=str(compare), **over)
        u["triage_light"] = light
        # Sampling tests must exercise the formal classifier from real fields; a
        # persisted triage_light is only a compatibility echo and never drives colour.
        if light == "YELLOW":
            u.update(hrms_status=None, hrms_result={})
        elif light == "RED":
            u.update(hrms_status="MISMATCH", hrms_result={"status": "MISMATCH", "delta_ppm": 50.0})
        return u

    return unit, assets


def _scenario_a(tmp_path: Path):
    """35 GREEN + 13 YELLOW + 3 RED across W2023 and W309, with all risk flags."""
    root = tmp_path / "skills"
    unit, assets = _unit_assets(tmp_path)
    w2023: list[dict] = []
    for i in range(1, 12):
        label = f"T1-{i:02d}"
        light = "YELLOW" if label in {"T1-03", "T1-07", "T1-08"} else "GREEN"
        over = {}
        if label == "T1-04":
            crop = _write_png(assets / "T1-04__crop.png", b"crop")
            over["crop_path"] = str(crop)
        w2023.append(unit("W2023729038", label, light, **over))
    for i in range(1, 6):
        label = f"T2-{i:02d}"
        light = "GREEN" if i <= 3 else ("YELLOW" if i == 4 else "RED")
        w2023.append(unit("W2023729038", label, light))

    w309: list[dict] = []
    w309.append(unit("W3091539140", "scheme-007-a1", "GREEN", product_label="30e (R = H)"))
    w309.append(unit("W3091539140", "scheme-009-a3", "GREEN", product_label="39"))
    w309.append(unit("W3091539140", "scheme-009-a4", "GREEN", product_label="40 (R = Me)"))
    w309.append(unit("W3091539140", "scheme-010-a3", "GREEN", product_label="1"))
    w309.append(unit("W3091539140", "table-002-r5", "YELLOW", product_label="30e"))
    w309.append(unit("W3091539140", "table-002-r6", "YELLOW", product_label="30f"))
    w309.append(unit("W3091539140", "x-stereo-1", "YELLOW", stereo_flag=True))
    w309.append(unit("W3091539140", "x-stereo-2", "YELLOW", stereo_flag=True))
    w309.append(unit("W3091539140", "x-bridged-1", "GREEN", provenance_tier="INFERRED_BRIDGED",
                     bridge_check={"closed": True, "verdict": "closed"}, hrms_status=None, hrms_result={}))
    w309.append(unit("W3091539140", "x-bridged-2", "YELLOW", provenance_tier="INFERRED_BRIDGED",
                     bridge_check={"closed": True, "verdict": "closed"}, reaction_outcome="trace"))
    w309.append(unit("W3091539140", "x-via-1", "GREEN", scheme_topology="multi_step_route", via_node_ids=["n_u_a"]))
    w309.append(unit("W3091539140", "x-via-2", "GREEN", scheme_topology="multi_step_route",
                     via_node_ids=["n_u_b"], derivation={"via_node_ids": ["n_u_b"], "skipped_steps": 1}))
    w309.append(unit("W3091539140", "x-via-3", "GREEN", scheme_topology="multi_step_route", via_node_ids=["n_u_c"]))
    for i in range(1, 16):
        w309.append(unit("W3091539140", f"plain-g{i:02d}", "GREEN"))
    for i in range(1, 5):
        w309.append(unit("W3091539140", f"plain-y{i:02d}", "YELLOW"))
    for i in range(1, 3):
        w309.append(unit("W3091539140", f"plain-r{i:02d}", "RED"))

    # A relative compare_image + crop_path resolved against the paper state dir.
    rel_state = root / "W3091539140"
    _write_png(rel_state / "p6_work" / "compare" / "rel_1.png", b"rel-compare")
    _write_png(rel_state / "p6_work" / "crops" / "rel_1_crop.png", b"rel-crop")
    rel_unit = make_unit("W3091539140", "rel-1", compare_path="p6_work/compare/rel_1.png",
                         crop_path="p6_work/crops/rel_1_crop.png", product_label="41")
    rel_unit["triage_light"] = "GREEN"
    w309.append(rel_unit)

    write_papers(root, {"W2023729038": w2023, "W3091539140": w309})
    return root


def _scenario_short(tmp_path: Path):
    root = tmp_path / "skills"
    unit, _ = _unit_assets(tmp_path)
    units = [unit("W9000000001", f"g{i:02d}", "GREEN") for i in range(1, 8)]
    units += [unit("W9000000001", f"y{i:02d}", "YELLOW") for i in range(1, 16)]
    units += [unit("W9000000001", f"r{i:02d}", "RED") for i in range(1, 3)]
    write_papers(root, {"W9000000001": units})
    return root


def _snapshot_tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*")) if p.is_file()
    }


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def _request(server, method, path, body=None, headers=None):
    """Exercise HTTP parsing and responses without requiring a socket client."""
    from io import BytesIO
    from types import SimpleNamespace

    data = body if isinstance(body, bytes) else (
        (body if isinstance(body, str) else json.dumps(body)).encode() if body is not None else b"")
    fields = {"Origin": f"http://127.0.0.1:{server.server_port}", "Host": f"127.0.0.1:{server.server_port}", "Content-Type": "application/json",
              "Content-Length": len(data), **(headers or {})}
    head = f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k,v in fields.items())
    stream, reply = BytesIO(head.encode() + b"\r\n" + data), BytesIO()
    req = SimpleNamespace(makefile=lambda *args: stream, sendall=reply.write)
    server.RequestHandlerClass(req, ("127.0.0.1", 0), server)
    headers, raw = reply.getvalue().split(b"\r\n\r\n", 1)
    mime = next(x.split(": ", 1)[1] for x in headers.decode().splitlines() if x.startswith("Content-Type:"))
    return int(headers.split()[1]), raw, mime


# ---------------------------------------------------------------------------
# Defaults, loopback-only, output guards
# ---------------------------------------------------------------------------

def test_defaults_and_loopback_validation():
    assert br.DEFAULT_HOST == "127.0.0.1"
    assert br.DEFAULT_PORT == 8765
    assert br.DEFAULT_RANDOM_N == 25
    assert br.DEFAULT_HIGHRISK_N == 12
    assert br.DEFAULT_STATE_ROOT.name == "skills" and br.DEFAULT_STATE_ROOT.parent.name == "p6c_state"
    assert br.DEFAULT_OUT_DIR.name == "blind_review_all10" and br.DEFAULT_OUT_DIR.parent.name == "p6c_state"
    args = br.build_parser().parse_args(["--serve"])
    assert args.host == "127.0.0.1" and args.port == 8765
    args = br.build_parser().parse_args(["--build"])
    assert args.seed == br.DEFAULT_SEED and args.random_n == 25 and args.highrisk_n == 12

    assert br.validate_loopback_host("127.0.0.1") == "127.0.0.1"
    assert br.validate_loopback_host("localhost") == "127.0.0.1"
    assert br.validate_loopback_host("::1") == "::1"
    assert br.validate_loopback_host("127.0.0.2") == "127.0.0.2"
    for bad in ("0.0.0.0", "::", "192.168.1.10", "example.com", "", "   "):
        with pytest.raises(ValueError):
            br.validate_loopback_host(bad)

    assert br._host_header_allowed("127.0.0.1:8765")
    assert br._host_header_allowed("localhost:8765")
    assert br._host_header_allowed("[::1]:8765")
    assert not br._host_header_allowed("evil.example:8765")
    assert not br._origin_allowed("http://evil.example")
    assert br._origin_allowed("http://127.0.0.1:8765")


def test_out_guard_refuses_state_and_production(tmp_path):
    state_root = tmp_path / "skills"
    (state_root / "P1").mkdir(parents=True)
    (state_root / "P1" / "state.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError):
        br.guard_out_dir(state_root / "blind_review", [state_root])
    with pytest.raises(ValueError):
        br.guard_out_dir(state_root / "P1" / "x", [state_root])
    for protected in ("data/reactions", "data/literature/registry", "data/exports", "code/chemex"):
        with pytest.raises(ValueError):
            br.guard_out_dir(br.ROOT / protected / "blind_review_tmp", [state_root])
    ok = br.guard_out_dir(tmp_path / "blind_review", [state_root])
    assert ok == (tmp_path / "blind_review").resolve()
    # CLI: non-loopback --serve fails before building/serving anything.
    out = tmp_path / "cli_out"
    rc = br.main(["--serve", "--host", "0.0.0.0", "--port", "0", "--state-root", str(state_root), "--out", str(out)])
    assert rc == 2
    assert not out.exists()


# ---------------------------------------------------------------------------
# Formal classifier integration (engine.classification.classify_unit)
# ---------------------------------------------------------------------------

def test_formal_classifier_layers_and_persisted_light_never_overrides():
    base = make_unit("P1", "u1")
    cls = br._classify_unit(base, {})
    assert cls["light"] == "GREEN" and cls["source"] == "p6c_triage" and cls["positive"] is True

    def cls_for(**over):
        u = make_unit("P1", "u1", **over)
        return br._classify_unit(u, {})

    assert cls_for(stereo_flag=True)["light"] == "YELLOW"
    sv_stereo = make_unit("P1", "u1")["step_verify"]
    sv_stereo = json.loads(json.dumps(sv_stereo))
    sv_stereo["stereo_flag"] = True
    sv_stereo["failures"] = ["STEREO_FLAG"]
    assert cls_for(step_verify=sv_stereo)["light"] == "YELLOW"
    assert cls_for(step_verify={})["light"] == "YELLOW"
    sv_fail = make_unit("P1", "u1")["step_verify"]
    sv_fail = json.loads(json.dumps(sv_fail))
    sv_fail["passed"] = False
    # A bare failed repairable step is YELLOW in the formal classifier; only an
    # exhausted budget makes it RED.
    assert cls_for(step_verify=sv_fail)["light"] == "YELLOW"
    assert cls_for(hrms_status="MISMATCH", hrms_result={"status": "MISMATCH", "delta_ppm": 50.0})["light"] == "RED"
    assert cls_for(provenance_tier="UNRESOLVED_GAP")["light"] == "RED"
    assert cls_for(provenance_tier="INFERRED_SINGLE")["light"] == "YELLOW"
    assert cls_for(reaction_outcome="trace")["light"] == "YELLOW"
    assert cls_for(reaction_outcome="not_formed")["light"] == "YELLOW"
    assert cls_for(hrms_status=None, hrms_result={})["light"] == "YELLOW"
    # Bridge rules apply to INFERRED_BRIDGED, not to a verified-drawn unit.
    bridged = make_unit("P1", "u1", provenance_tier="INFERRED_BRIDGED", bridge_check={"closed": True},
                        hrms_status=None, hrms_result={})
    assert br._classify_unit(bridged, {})["light"] == "GREEN"
    assert br._classify_unit(dict(bridged, bridge_check={"closed": False}), {})["light"] == "RED"
    assert br._classify_unit(dict(bridged, bridge_check={}), {})["light"] == "RED"
    # Historical missing fields are classified by the formal rule set (YELLOW/RED),
    # never silently recoloured from a persisted triage_light.
    legacy = {"label": "legacy", "unit_uid": "legacy", "triage_light": "GREEN"}
    legacy_cls = br._classify_unit(legacy, {})
    assert legacy_cls["light"] == "YELLOW"
    assert "persisted_triage_light_ignored:GREEN" in legacy_cls["reasons"]
    persisted = make_unit("P1", "u1", triage_light="GREEN", stereo_flag=True, hrms_status=None)
    persisted_cls = br._classify_unit(persisted, {})
    assert persisted_cls["light"] == "YELLOW"
    assert any("persisted_triage_light_ignored:GREEN" in r for r in persisted_cls["reasons"])


def test_formal_classifier_is_direct_and_failure_never_falls_back(monkeypatch):
    calls = []
    real = blind_sample.classify_unit

    def fake(unit, meta=None):
        calls.append((unit.get("label"), meta))
        return {"light": "YELLOW", "reasons": ["yellow:fake_rule"], "positive": False,
                "reaction_outcome": "formed"}

    monkeypatch.setattr(blind_sample, "classify_unit", fake)
    unit = make_unit("P1", "u1")
    cls = br._classify_unit(unit, {"m": 1})
    assert cls["light"] == "YELLOW" and cls["source"] == "p6c_triage"
    assert "yellow:fake_rule" in cls["reasons"] and cls["reaction_outcome"] == "formed"
    assert calls and calls[0][0] == "u1" and calls[0][1] == {"m": 1}
    assert not hasattr(br, "_load_triage_module")

    def broken(unit, meta=None):
        raise RuntimeError("classifier unavailable")

    monkeypatch.setattr(blind_sample, "classify_unit", broken)
    with pytest.raises(RuntimeError, match="classifier unavailable"):
        br._classify_unit(make_unit("P1", "u2"), {})


# ---------------------------------------------------------------------------
# High-risk priority, fill reasons, dedupe
# ---------------------------------------------------------------------------

def _rec(paper: str, label: str, order: int, **over):
    u = make_unit(paper, label, **over)
    return {"reaction_id": f"{paper}:{label}", "unit_uid": u["unit_uid"], "paper_id": paper,
            "label": label, "product_label": u.get("product_label"), "unit": u, "meta": {}, "order": order}


def test_highrisk_priority_flags_fill_reasons_and_dedupe():
    records = []
    cls = {}
    order = 0

    def add(paper, label, **over):
        nonlocal order
        r = _rec(paper, label, order, **over)
        records.append(r)
        cls[r["reaction_id"]] = {"light": "YELLOW", "reasons": [], "positive": False, "reaction_outcome": "formed"}
        order += 1
        return r

    # Explicit named targets.
    for lab in ("T1-03", "T1-07", "T1-08"):
        add("W2023729038", lab)
    add("W3729038", "T1-03")  # decoy: not W2023
    add("W2023729038", "T1-04")  # decoy: not in target list
    add("W3091539140", "table-002-r5", product_label="30e")
    add("W3091539140", "table-002-r6", product_label="30f")
    add("W3091539140", "scheme-009-a3", product_label="39")
    add("W3091539140", "scheme-009-a4", product_label="40 (R = Me)")
    add("W3091539140", "scheme-010-a3", product_label="1")
    add("W3091539140", "decoy-13", product_label="13")      # must not match "1" or "3"
    add("W3091539140", "decoy-310", product_label="310")    # must not match "30e"
    add("W3091539140", "x-via", scheme_topology="multi_step_route", via_node_ids=["n_u_1"])
    add("W3091539140", "x-bridged", provenance_tier="INFERRED_BRIDGED", bridge_check={"closed": True})
    add("W3091539140", "x-stereo", stereo_flag=True)
    add("P9", "plain-yellow")
    for i in range(6):
        r = _rec("P9", f"plain-g{i}", order)
        records.append(r)
        cls[r["reaction_id"]] = {"light": "GREEN", "reasons": [], "positive": True, "reaction_outcome": "formed"}
        order += 1

    random_sel, highrisk_sel, rinfo, hinfo = br.select_cards(records, cls, seed=11, random_n=3, highrisk_n=12)
    assert rinfo["sample_size"] == 3 and rinfo["green_population"] == 6 and rinfo["shortfall"] is False
    assert all(cls[r["reaction_id"]]["light"] == "GREEN" for r in random_sel)
    random_ids = {r["reaction_id"] for r in random_sel}
    assert len(random_ids) == 3

    reasons_by_id = {s["rec"]["reaction_id"]: s["reasons"] for s in highrisk_sel}
    assert len(highrisk_sel) == 12 and hinfo["sample_size"] == 12
    assert not (set(reasons_by_id) & random_ids), "high-risk layer must be disjoint from random layer"
    assert hinfo["shortfall"] is False

    def has(prefix):
        return [rid for rid, rs in reasons_by_id.items() if any(r.startswith(prefix) for r in rs)]

    named_w2023 = [rid for rid, rs in reasons_by_id.items() if any(r.startswith("named:W2023:") for r in rs)]
    assert len(named_w2023) == 3
    assert "W2023729038:T1-03" in reasons_by_id
    assert any(r.startswith("named:W2023:T1-07") for r in reasons_by_id["W2023729038:T1-07"])
    assert any(r.startswith("named:W2023:T1-08") for r in reasons_by_id["W2023729038:T1-08"])

    w309_expected = {
        "W3091539140:table-002-r5": "named:W309:30e",
        "W3091539140:table-002-r6": "named:W309:30f",
        "W3091539140:scheme-009-a3": "named:W309:39",
        "W3091539140:scheme-009-a4": "named:W309:40",
        "W3091539140:scheme-010-a3": "named:W309:1",
    }
    for rid, code in w309_expected.items():
        assert code in reasons_by_id[rid], (rid, reasons_by_id[rid])
    assert "named:W309:30e" not in reasons_by_id.get("W3091539140:decoy-13", [])
    assert "named:W309:39" not in reasons_by_id.get("W3091539140:decoy-13", [])
    for decoy in ("W3091539140:decoy-13", "W3091539140:decoy-310"):
        assert not any(r.startswith("named:") for r in reasons_by_id.get(decoy, []))
    for decoy in ("W3091539140:decoy-13", "W3091539140:decoy-310", "W3729038:T1-03"):
        if decoy in reasons_by_id:
            assert reasons_by_id[decoy] == ["fill:remaining_yellow"], (decoy, reasons_by_id[decoy])
    assert "stereo_flag" in reasons_by_id["W3091539140:x-stereo"]
    assert "inferred_bridged" in reasons_by_id["W3091539140:x-bridged"]
    assert "multi_step_via_intermediate" in reasons_by_id["W3091539140:x-via"]
    # derivation.skipped_steps with no via_node_ids is also detected as a skipped intermediate.
    skipped_rec = _rec("W3091539140", "x-skipped", 99, derivation={"via_node_ids": [], "skipped_steps": 2})
    skipped_flags = br._highrisk_flags(skipped_rec, {"light": "YELLOW", "reasons": []})
    assert any(f["code"] == "multi_step_via_intermediate" for f in skipped_flags)
    # Fillers only come from remaining GREEN/YELLOW and are explicitly labelled.
    filler_entries = [s for s in highrisk_sel if any(r.startswith("fill:") for r in s["reasons"])]
    assert filler_entries and all(set(s["reasons"]) <= {"fill:remaining_yellow", "fill:remaining_green"} for s in filler_entries)
    assert all(cls[s["rec"]["reaction_id"]]["light"] in {"GREEN", "YELLOW"} for s in filler_entries)
    assert hinfo["fillers_selected"] == len(filler_entries)
    # Higher-weight flagged entries come before fillers.
    flags = list(reasons_by_id.values())
    first_fill = next(i for i, rs in enumerate(flags) if any(r.startswith("fill:") for r in rs))
    assert all(not any(r.startswith("fill:") for r in rs) for rs in flags[:first_fill])
    # Explicit named targets are selected first (8 of them here); the remaining slots go
    # round-robin across stereo_flag -> inferred_bridged -> multi_step_via_intermediate so
    # one risk category cannot crowd out the others; fillers always come last.
    named_positions = [i for i, rs in enumerate(flags) if any(r.startswith("named:") for r in rs)]
    assert named_positions == list(range(len(named_positions)))
    assert len(named_positions) == 8
    idx_stereo = next(i for i, rs in enumerate(flags) if "stereo_flag" in rs)
    idx_bridged = next(i for i, rs in enumerate(flags) if "inferred_bridged" in rs)
    idx_via = next(i for i, rs in enumerate(flags) if "multi_step_via_intermediate" in rs)
    assert idx_stereo < idx_bridged < idx_via < first_fill
    assert hinfo["selected_flag_categories"] == {
        "named": 8, "stereo_flag": 1, "inferred_bridged": 1, "multi_step_via_intermediate": 1,
    }


def test_stereo_flag_sources_and_red_not_used_as_filler():
    records, cls = [], {}
    for i, (label, over) in enumerate([
        ("sv-flag", {"step_verify": {"passed": True, "stereo_flag": True, "layers": {"valence": {"passed": True}}}}),
        ("gap-flag", {"gap_codes": ["STEREO_FLAG"]}),
        ("sa-flag", {"stereo_audit": {"text_stereo_hint": True}}),
    ]):
        r = _rec("P1", label, i, **over)
        records.append(r)
        cls[r["reaction_id"]] = {"light": "YELLOW", "reasons": ["yellow:stereo_flag"], "positive": False, "reaction_outcome": "formed"}
    # RED unit without any risk flag must never be used as a filler.
    red = _rec("P1", "red-plain", 10)
    records.append(red)
    cls[red["reaction_id"]] = {"light": "RED", "reasons": ["hrms_mismatch"], "positive": False, "reaction_outcome": "formed"}

    for rec in records[:3]:
        flags = br._highrisk_flags(rec, cls[rec["reaction_id"]])
        assert any(f["code"] == "stereo_flag" for f in flags), rec["label"]
    assert br._highrisk_flags(red, cls[red["reaction_id"]]) == []

    _, highrisk, _, hinfo = br.select_cards(records, cls, seed=5, random_n=0, highrisk_n=12)
    ids = [s["rec"]["reaction_id"] for s in highrisk]
    assert set(ids) == {r["reaction_id"] for r in records[:3]}
    assert "P1:red-plain" not in ids
    assert hinfo["sample_size"] == 3 and hinfo["shortfall"] is True


# ---------------------------------------------------------------------------
# Build: sampling layers, images, idempotence, answers preservation
# ---------------------------------------------------------------------------

def test_build_sampling_layers_images_idempotence_and_answers_preserved(tmp_path, capsys):
    root = _scenario_a(tmp_path)
    state_before = _snapshot_tree(root)
    out = tmp_path / "blind_review"

    summary = br.build_review([root], out, seed=20261220)
    assert summary["ok"] is True and summary["total"] == 37
    assert summary["random"]["sample_size"] == 25
    assert summary["random"]["green_population"] == 35
    assert summary["random"]["shortfall"] is False
    assert summary["highrisk"]["sample_size"] == 12
    assert summary["highrisk"]["flagged_population"] >= 8
    assert summary["counts"]["by_triage"] == {"GREEN": 35, "YELLOW": 13, "RED": 3}

    manifest = _read_json(out / "manifest.json")
    packet = _read_json(out / "blind_packet.json")
    index_text = (out / "index.html").read_text(encoding="utf-8")
    assert manifest["seed"] == 20261220 and manifest["packet_id"] == packet["packet_id"]
    assert manifest["random"]["sample_size"] == 25 and manifest["highrisk"]["sample_size"] == 12
    assert manifest["highrisk"]["fillers_selected"] == summary["highrisk"]["fillers_selected"]
    cards = manifest["cards"]
    assert len(cards) == 37 and len(packet["cards"]) == 37
    random_cards = [c for c in cards if c["layer"] == "random"]
    hr_cards = [c for c in cards if c["layer"] == "highrisk"]
    assert len(random_cards) == 25 and len(hr_cards) == 12
    assert {c["reaction_id"] for c in random_cards}.isdisjoint({c["reaction_id"] for c in hr_cards})
    assert all(c["triage"] == "GREEN" and c["machine_pass"] is True for c in random_cards)
    assert all(c["selection_reasons"] == ["random_green_sample"] for c in random_cards)
    for c in hr_cards:
        assert c["selection_reasons"]
        if c["selection_reasons"][0].startswith("fill:"):
            assert c["selection_reasons"][0] in {"fill:remaining_green", "fill:remaining_yellow"}
            assert c["triage"] in {"GREEN", "YELLOW"}
        else:
            assert any(r.startswith(("stereo_flag", "inferred_bridged", "multi_step_via_intermediate", "named:")) for r in c["selection_reasons"])
    # All W2023 named targets are guaranteed in the high-risk layer here because they are YELLOW
    # (random layer samples GREEN only) and W309 named yellow targets likewise.
    hr_by_reason = {c["reaction_id"]: c["selection_reasons"] for c in hr_cards}
    for rid in ("W2023729038:T1-03", "W2023729038:T1-07", "W2023729038:T1-08"):
        assert rid in hr_by_reason and any(r.startswith("named:W2023:") for r in hr_by_reason[rid])
    assert "W3091539140:table-002-r5" in hr_by_reason and "named:W309:30e" in hr_by_reason["W3091539140:table-002-r5"]
    assert "W3091539140:table-002-r6" in hr_by_reason and "named:W309:30f" in hr_by_reason["W3091539140:table-002-r6"]
    # The random layer may absorb flagged GREEN units; those must never be duplicated in high-risk.
    assert not (set(hr_by_reason) & {c["reaction_id"] for c in random_cards})
    assert "highrisk" not in {r for c in random_cards for r in c["selection_reasons"]}

    # Images copied to images/; relative state-dir paths resolved too.
    images_dir = out / "images"
    copied = sorted(p.name for p in images_dir.glob("*"))
    assert copied, "expected copied compare/crop images"
    assert any("compare" in n for n in copied)
    assert any("__crop" in n for n in copied)
    for c in packet["cards"]:
        if c["reaction_id"] == "W3091539140:rel-1":
            assert c["compare_image"].startswith("images/") and c["crop_image"].startswith("images/")
            assert (out / c["compare_image"]).read_bytes() == PNG_SIG + b"rel-compare"
            assert (out / c["crop_image"]).read_bytes() == PNG_SIG + b"rel-crop"
        if c["reaction_id"] == "W2023729038:T1-04":
            assert c["crop_image"].startswith("images/")
            assert c["compare_image"].startswith("images/")
    # Every card with compare_image in manifest got an existing image.
    for c in cards:
        if c["compare_image"]:
            assert (out / c["compare_image"]).is_file()
        if c["crop_image"]:
            assert (out / c["crop_image"]).is_file()

    # Packet is sanitised: no layer/triage/machine conclusions and no triage colour words.
    allowed_card_keys = {
        "index", "reaction_id", "paper_id", "label", "product_label", "compare_image", "crop_image",
        "reaction_path", "step_verify", "hrms", "provenance_tier", "review_status", "renderer",
    }
    for pc in packet["cards"]:
        assert set(pc.keys()) <= allowed_card_keys
        blob = json.dumps(pc, ensure_ascii=False)
        for banned in ("machine_pass", "triage", "selection_reasons", "priority_score", "highrisk", "\"layer\""):
            assert banned not in blob, (pc["reaction_id"], banned)
        assert not re.search(r"\b(?:GREEN|YELLOW|RED)\b", blob), pc["reaction_id"]
        assert pc["review_status"] == "待盲检"
        assert pc["reaction_path"]["unit_label"] == pc["label"]
        assert pc["reaction_path"]["graph_id"] and pc["reaction_path"]["graph_caption"]
        assert pc["step_verify"]["available"] is True and pc["step_verify"]["passed"] is True
        assert [l["name"] for l in pc["step_verify"]["layers"]] == ["valence", "stereo_lock", "formula_rule", "stereo_audit", "closure"]
        # The raw stereo_audit detail contains "YELLOW"; it must have been sanitised out.
        assert all("YELLOW" not in (l.get("detail") or "") for l in pc["step_verify"]["layers"])
        if pc["provenance_tier"] == "VERIFIED_DRAWN" and pc["hrms"]["available"]:
            assert pc["hrms"]["status"] == "MATCH"
            assert pc["hrms"]["delta_ppm"] == pytest.approx(1.25)
            assert pc["hrms"]["formula_delta"] == {}
        assert pc["provenance_tier"] in {"VERIFIED_DRAWN", "INFERRED_BRIDGED"}
    # A bridged YELLOW unit is guaranteed to be in the high-risk layer here.
    bridged = next(pc for pc in packet["cards"] if pc["reaction_id"] == "W3091539140:x-bridged-2")
    assert bridged["provenance_tier"] == "INFERRED_BRIDGED"
    assert bridged["step_verify"]["passed"] is True and bridged["step_verify"]["available"] is True
    # Acceptance command present in packet.
    cmd = packet["acceptance"]["command"]
    assert "chemex.scripts.p6_acceptance" in cmd and "--gold" in cmd and "--sample" in cmd
    assert "gold.json" in cmd and "sample.json" in cmd and "--state-root" in cmd

    # Idempotence: rebuild with identical state/options is byte-identical; state untouched.
    before = {n: (out / n).read_bytes() for n in ("manifest.json", "blind_packet.json", "index.html")}
    summary2 = br.build_review([root], out, seed=20261220)
    after = {n: (out / n).read_bytes() for n in ("manifest.json", "blind_packet.json", "index.html")}
    assert before == after
    assert summary2["packet_id"] == summary["packet_id"]
    assert not any(summary2["changed"].values())
    assert _snapshot_tree(root) == state_before

    # Different seed yields a different random draw (still 25) with a different packet id.
    summary3 = br.build_review([root], out, seed=7)
    assert summary3["packet_id"] != summary["packet_id"]
    assert summary3["random"]["sample_size"] == 25

    # Save one answer; rebuild preserves answers and refreshes exports idempotently.
    manifest = _read_json(out / "manifest.json")
    first = manifest["cards"][0]
    res = br.save_answer(out, {"reaction_id": first["reaction_id"], "verdict": "wrong", "error_code": 2, "note": "骨架错"})
    assert res["ok"] is True and res["answers_count"] == 1
    answers_before = (out / "answers.json").read_bytes()
    gold_before = (out / "gold.json").read_bytes()
    summary4 = br.build_review([root], out, seed=7)
    assert summary4["answers_loaded"] == 1 and summary4["exports_refreshed"] is True
    assert (out / "answers.json").read_bytes() == answers_before
    assert (out / "gold.json").read_bytes() == gold_before
    loaded = _read_json(out / "answers.json")
    assert len(loaded) == 1 and loaded[0]["reaction_id"] == first["reaction_id"]
    assert loaded[0]["note"] == "骨架错"
    packet_after = br.packet_for_client(out)
    assert packet_after["answered_count"] == 1
    assert first["reaction_id"] in packet_after["answers"]
    assert _snapshot_tree(root) == state_before
    with pytest.raises(br.SaveError, match="Stale answers"):
        br.build_review([root], out, seed=8)
    assert (out / "answers.json").read_bytes() == answers_before
    assert br.packet_for_client(out)["packet_id"] == summary4["packet_id"]

    # CLI --build works and reports counts.
    out_cli = tmp_path / "blind_cli"
    rc = br.main(["--build", "--state-root", str(root), "--out", str(out_cli), "--seed", "20261220"])
    captured = capsys.readouterr().out
    assert rc == 0
    assert "随机层 25/25" in captured and "高危层 12/12" in captured
    assert "shortfall=False" in captured
    assert (out_cli / "blind_packet.json").is_file()


def test_random_shortfall_no_padding_and_sample_threshold(tmp_path):
    root = _scenario_short(tmp_path)
    state_before = _snapshot_tree(root)
    out = tmp_path / "blind_short"
    summary = br.build_review([root], out, seed=1)
    assert summary["random"]["green_population"] == 7
    assert summary["random"]["sample_size"] == 7
    assert summary["random"]["shortfall"] is True
    assert summary["random"]["sample_size_lt_25"] is True
    assert summary["highrisk"]["sample_size"] == 12
    assert summary["highrisk"]["fillers_selected"] == 12
    assert summary["highrisk"]["flagged_selected"] == 0

    manifest = _read_json(out / "manifest.json")
    random_cards = [c for c in manifest["cards"] if c["layer"] == "random"]
    hr_cards = [c for c in manifest["cards"] if c["layer"] == "highrisk"]
    assert len(random_cards) == 7 and len(hr_cards) == 12
    assert all(c["triage"] == "GREEN" for c in random_cards)
    assert {c["reaction_id"] for c in random_cards}.isdisjoint({c["reaction_id"] for c in hr_cards})
    assert all(c["selection_reasons"] == ["fill:remaining_yellow"] for c in hr_cards)
    assert all(c["triage"] == "YELLOW" for c in hr_cards)
    # RED entries are never used as fillers.
    red_ids = {c["reaction_id"] for c in manifest["cards"]} & {"W9000000001:r01", "W9000000001:r02"}
    assert not red_ids

    # Answer all 7 random cards: sample_size stays 7 (<20) -> p6_gate fails closed.
    answers = []
    for i, c in enumerate(random_cards):
        code = 1 if i else 2
        answers.append({"reaction_id": c["reaction_id"], "verdict": br.VERDICT_BY_CODE[code], "error_code": code})
    br.save_answer(out, answers, now="2026-12-20T00:00:00Z")
    sample = _read_json(out / "sample.json")
    assert len(sample) == 7
    norm = p6_gate.normalize_sample(sample)
    assert norm["counts"]["sample_size"] == 7
    assert norm["counts"]["false_pass_count"] == 1
    assert "false_pass_sample_insufficient" in norm["errors"]
    assert norm["errors"] == ["false_pass_sample_insufficient"]
    assert norm["warnings"] == []
    gold = _read_json(out / "gold.json")
    g = p6_gate.compute_structure_accuracy_from_gold(gold)
    assert g["errors"] == [] and g["structures_expected"] == 14 and g["structures_correct"] == 12
    # High-risk sample only contains answered high-risk cards (none answered here).
    assert _read_json(out / "highrisk_sample.json") == []
    assert _snapshot_tree(root) == state_before


# ---------------------------------------------------------------------------
# Answer mapping, gold/sample schema compatibility with p6_gate + p6_acceptance
# ---------------------------------------------------------------------------

def test_answer_mapping_1_to_5():
    assert br.VERDICT_BY_CODE == {1: "correct", 2: "wrong", 3: "wrong", 4: "wrong", 5: "wrong"}
    assert br.HUMAN_RESULT_BY_CODE == {1: "correct", 2: "incorrect", 3: "incorrect", 4: "incorrect", 5: "unsure"}
    assert br.STRUCTURE_CORRECT_BY_CODE == {1: True, 2: False, 3: False, 4: False, 5: True}
    assert br.ERROR_CODE_LABELS[1] == "全对"
    assert br.ERROR_CODE_LABELS[5] == "条件产率错"


def test_exports_compatible_with_p6_gate_and_acceptance_cli(tmp_path, capsys):
    root = _scenario_a(tmp_path)
    state_before = _snapshot_tree(root)
    out = tmp_path / "blind_review"
    br.build_review([root], out, seed=20261220)
    manifest = _read_json(out / "manifest.json")
    cards = manifest["cards"]

    # Deterministic mix of codes covering all five options.
    pattern = [1, 1, 1, 2, 3, 4, 5]
    answers = []
    for i, c in enumerate(cards):
        code = pattern[i % len(pattern)]
        ans = {"reaction_id": c["reaction_id"], "verdict": br.VERDICT_BY_CODE[code], "error_code": code}
        if i < 4:
            ans["note"] = f"note-{i}"
        answers.append(ans)
    res = br.save_answer(out, {"answers": answers}, now="2026-12-20T12:00:00Z")
    assert res["ok"] is True and res["answers_count"] == 37
    assert res["gold_records"] == 74
    assert res["sample_size"] == 25
    assert res["highrisk_sample_size"] == 12

    answers_json = _read_json(out / "answers.json")
    sample = _read_json(out / "sample.json")
    hr_sample = _read_json(out / "highrisk_sample.json")
    gold = _read_json(out / "gold.json")
    assert len(answers_json) == 37
    assert [a["reaction_id"] for a in answers_json] == [c["reaction_id"] for c in cards]
    for a in answers_json:
        assert set(a.keys()) == {"reaction_id", "label", "paper_id", "layer", "verdict", "error_code", "note", "ts"}
        assert a["verdict"] in {"correct", "wrong"}
        assert a["error_code"] in {1, 2, 3, 4, 5}
        assert a["layer"] in {"random", "highrisk"}
        assert a["ts"] == "2026-12-20T12:00:00Z"
        assert (a["verdict"] == "correct") == (a["error_code"] == 1)
    by_rid = {a["reaction_id"]: a for a in answers_json}
    card_by_rid = {c["reaction_id"]: c for c in cards}
    for a in answers_json:
        assert a["layer"] == card_by_rid[a["reaction_id"]]["layer"]
        assert a["paper_id"] == card_by_rid[a["reaction_id"]]["paper_id"]

    # sample.json: answered random-layer machine-pass GREEN only; high-risk separate.
    assert len(sample) == 25 and len(hr_sample) == 12
    assert {e["reaction_id"] for e in sample} == {c["reaction_id"] for c in cards if c["layer"] == "random"}
    assert {e["reaction_id"] for e in hr_sample} == {c["reaction_id"] for c in cards if c["layer"] == "highrisk"}
    assert {e["reaction_id"] for e in sample}.isdisjoint({e["reaction_id"] for e in hr_sample})
    assert all(e["machine_pass"] is True and e["layer"] == "random" for e in sample)
    for e in sample + hr_sample:
        code = by_rid[e["reaction_id"]]["error_code"]
        assert e["human_blind_result"] == br.HUMAN_RESULT_BY_CODE[code]
        assert e["error_code"] == code and e["verdict"] == br.VERDICT_BY_CODE[code]
    # Code 5 is "unsure" in sample, not "incorrect"; 2/3/4 are "incorrect"; 1 is "correct".
    for e in sample:
        code = e["error_code"]
        if code == 1:
            assert e["human_blind_result"] == "correct"
        elif code in (2, 3, 4):
            assert e["human_blind_result"] == "incorrect"
        else:
            assert e["human_blind_result"] == "unsure"

    # p6_gate.normalize_sample must accept sample.json.
    norm = p6_gate.normalize_sample(sample)
    assert norm["errors"] == [] and norm["warnings"] == []
    assert norm["counts"]["sample_size"] == 25
    counts = {c: 0 for c in range(1, 6)}
    for e in sample:
        counts[e["error_code"]] += 1
    assert norm["counts"]["false_pass_count"] == counts[2] + counts[3] + counts[4]
    assert norm["counts"]["unsure_count"] == counts[5]
    assert norm["counts"]["effective_false_pass_count"] == counts[2] + counts[3] + counts[4] + counts[5]
    assert norm["value"] == pytest.approx((counts[2] + counts[3] + counts[4] + counts[5]) / 25)
    assert norm["counts"]["excluded_non_machine_pass"] == 0

    # gold.json: two records per answered card; parsed by p6_gate.
    assert len(gold) == 74
    assert {r["role"] for r in gold} == {"reactant", "product"}
    required = {"reaction_id", "unit_uid", "paper_id", "role", "verdict", "expected", "correct"}
    for r in gold:
        assert required <= set(r.keys())
        assert r["role"] in {"reactant", "product"}
        assert r["expected"]
        code = r["error_code"]
        assert r["correct"] is br.STRUCTURE_CORRECT_BY_CODE[code]
        if code in (1, 5):
            assert r["correct"] is True
        else:
            assert r["correct"] is False
    gold_summary = p6_gate.compute_structure_accuracy_from_gold(gold)
    assert gold_summary["errors"] == []
    assert gold_summary["warnings"] == []
    assert gold_summary["structures_expected"] == 74
    assert gold_summary["structures_correct"] == 2 * (counts_all := [sum(1 for a in answers_json if a["error_code"] == c) for c in range(1, 6)])[0] + 2 * counts_all[4]
    assert gold_summary["structures_correct_eligible"] == gold_summary["structures_correct"]
    assert gold_summary["legacy_cache_used"] == 0
    assert gold_summary["by_role"] == {"reactant": 37, "product": 37}
    assert gold_summary["basis"] == "gold_records"
    # Also accepted when wrapped as {"records": [...]} (p6_acceptance --gold file shape).
    wrapped = p6_gate.compute_structure_accuracy_from_gold({"records": gold})
    assert wrapped["errors"] == [] and wrapped["structures_expected"] == 74

    # evaluate_gates accepts the explicit gold + sample.
    metrics = {
        "extractable_reaction_coverage": {"applicable_reactions": 20, "extracted_reactions": 20},
        "complete_slot_rate": {"eligible_reactions": 20, "complete_reactions": 20},
    }
    gate = p6_gate.evaluate_gates(metrics, sample=sample, gold=gold)
    assert gate["checks"]["structure_accuracy"]["basis"] == "gold_records"
    assert "structure_accuracy_invalid_gold" not in gate["failures"]
    assert gate["checks"]["structure_accuracy"]["value"] == pytest.approx(gold_summary["structures_correct_eligible"] / 74)
    fp = gate["checks"]["false_pass_rate"]
    assert fp["counts"]["sample_size"] == 25
    assert fp["counts"]["false_pass_count"] == counts[2] + counts[3] + counts[4]
    assert fp["counts"]["unsure_count"] == counts[5]
    assert fp["value"] == pytest.approx((counts[2] + counts[3] + counts[4] + counts[5]) / 25)
    assert gate["human_confirmed"] is False

    # p6_acceptance CLI consumes --gold/--sample directly (read-only report).
    rc = p6_acceptance.main([
        "--state-root", str(root), "--gold", str(out / "gold.json"),
        "--sample", str(out / "sample.json"), "--format", "json",
    ])
    cli_out = capsys.readouterr().out
    assert rc == 0
    report = json.loads(cli_out)
    assert report["inputs"]["gold_source"] == "file"
    assert report["inputs"]["sample_source"] == "file"
    assert report["checks"]["structure_accuracy"]["basis"] == "gold_records"
    assert report["checks"]["structure_accuracy"]["counts"]["structures_expected"] == 74
    assert report["checks"]["false_pass_rate"]["counts"]["sample_size"] == 25
    assert report["human_confirmed"] is False
    assert report["manual_review_unlocked"] is False
    assert _snapshot_tree(root) == state_before

    # Code-5-only on one random card: structure gold stays correct, sample records unsure.
    out5 = tmp_path / "blind_code5"
    br.build_review([root], out5, seed=20261220)
    m5 = _read_json(out5 / "manifest.json")
    rcard = next(c for c in m5["cards"] if c["layer"] == "random")
    br.save_answer(out5, {"reaction_id": rcard["reaction_id"], "error_code": 5, "note": "yield typo"})
    g5 = _read_json(out5 / "gold.json")
    s5 = _read_json(out5 / "sample.json")
    assert len(g5) == 2 and all(r["correct"] is True for r in g5)
    assert g5[0]["verdict"] == "wrong" and g5[0]["error_code"] == 5
    assert len(s5) == 1 and s5[0]["human_blind_result"] == "unsure"
    n5 = p6_gate.normalize_sample(s5)
    assert n5["counts"]["sample_size"] == 1 and n5["counts"]["false_pass_count"] == 0
    assert n5["counts"]["unsure_count"] == 1 and n5["counts"]["effective_false_pass_count"] == 1
