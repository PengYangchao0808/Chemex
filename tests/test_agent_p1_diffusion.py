from __future__ import annotations

import json
import sqlite3
import subprocess
from pathlib import Path

import pytest

from chemex import candidates, cross_doc
from chemex.agent import candidate_bridge, planner, tools
from chemex.agent.diffusion import (
    DiffusionEngine, footnote_safety_check, resolve_condition_inheritance,
)
from chemex.agent.navigator import (
    FakeNavigator, Navigator, validate_l1_text_proposal, validate_l2_crop_proposal,
)
from chemex.agent.observer import ActionObserver
from chemex.agent.state import (
    CompoundIndex, EvidenceRef, LayoutComplexity, PaperLedger, ReactionFamily, ReactionUnit,
    SlotName, SlotState, digest_of, make_unit_uid,
)
from chemex.agent.tools import ToolBelt, opsin_single_cached


ROOT = Path(__file__).resolve().parents[2]
PROD_PARSE = ROOT / "02_reactions" / "parsed_raw"
W440_SMI_3OI = "CC1=C(C(=O)N2CCOC2=O)[C@@H](CC(C)(C)C)N(Cc2ccccc2)O1"
W440_SMI_3AE = "CCCCC[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1"


def _w440_assets() -> list[dict]:
    out = []
    for p in PROD_PARSE.glob("*/document_assets.json"):
        try:
            a = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if a.get("paper_id") == "W4401793206":
            a["_doc_dir"] = str(p.parent.resolve())
            out.append(a)
    return sorted(out, key=lambda a: (0 if a.get("doc_type") == "main" else 1, a.get("doc_id")))


def _minimal_unit(*, unit_uid="unit-3oi", label="3oi", smiles=W440_SMI_3OI) -> tuple[PaperLedger, ReactionUnit]:
    fam = ReactionFamily(family_uid="fam-test-" + label, paper_id="W4401793206", kind="step",
                         anchor=f"W4401793206-si:characterization:{label}", doc_id="W4401793206-si",
                         page=16 if label == "3oi" else 4, layout_complexity=LayoutComplexity.SLS.value,
                         expected_units=1, count_confidence="exact")
    u = ReactionUnit(unit_uid=unit_uid, paper_id="W4401793206", family_uid=fam.family_uid,
                     labels=[label], row_anchor=f"characterization:{label}")
    ev = EvidenceRef(doc_id="W4401793206-si", page=fam.page, quote="SI characterization block",
                     field_path="characterization", source="test")
    u.add_evidence(ev)
    u.context.update({"doc_id": "W4401793206-si", "page": fam.page, "has_si": True,
                      "production_snapshot": True, "legacy_reaction_id": "RXN-481013" if label == "3oi" else "RXN-189090"})
    u.set_slot(SlotName.ANCHOR, {"labels": [label]}, state=SlotState.VERIFIED, required=True, evidence_ids=[ev.evidence_id])
    u.set_slot(SlotName.PRODUCT_STRUCTURE, [smiles], state=SlotState.VERIFIED, required=True, evidence_ids=[ev.evidence_id])
    u.set_slot(SlotName.CONDITIONS, {"solvent": "CH2Cl2"}, state=SlotState.VERIFIED, required=False)
    u.set_slot(SlotName.YIELD, {"value": 96.0}, state=SlotState.VERIFIED, required=False)
    u.set_slot(SlotName.SI_EXPERIMENT, {"label": label}, state=SlotState.VERIFIED, required=True, evidence_ids=[ev.evidence_id])
    u.ensure_slot(SlotName.HRMS, required=True)
    u.slots[SlotName.HRMS.value].state = SlotState.MISSING
    led = PaperLedger(ledger_id="ldg-test", paper_id="W4401793206", families=[fam], units=[u],
                      compound_index=CompoundIndex(), table_expectations=[],
                      coverage={"units_total": 1, "silent_zero": 0, "tables_total": 0})
    return led, u


def test_five_level_condition_inheritance_and_footnote_safety():
    u = ReactionUnit(unit_uid="u-cond", paper_id="P", family_uid="f", labels=["4a"])
    u.footnote_refs = [
        {"marker": "a", "text": "The reaction was heated at 50 °C for 4 h.",
         "evidence": {"doc_id": "P", "page": 2, "quote": "heated at 50 °C for 4 h",
                      "field_path": "footnote", "evidence_id": "ev-fn"}}
    ]
    fs = footnote_safety_check(u, None)
    assert fs["checked"] == 1 and fs["accepted"]
    u.context["footnote_safety"] = fs
    u.context["condition_levels"] = {
        "family_shared": {"conditions": {"solvent": "THF", "temperature_c": 20, "time_h": 1.0}},
        "si_general_procedure": {"conditions": {"temperature_c": 30, "time_h": 2.0}},
        "si_specific_step": {"conditions": {"temperature_c": 40}},
        "table_row": {"conditions": {"temperature_c": 60}},
    }
    res = resolve_condition_inheritance(u, None)
    cond = u.slots["conditions"].value
    assert cond["solvent"] == "THF" and cond["temperature_c"] == 60 and cond["time_h"] == 4
    prov = res["provenance"]
    assert prov["solvent"]["level"] == "family_shared"
    assert prov["temperature_c"]["level"] == "table_row"
    assert prov["time_h"]["level"] == "table_footnote"
    assert u.slots["conditions"].state == SlotState.VERIFIED

    u2 = ReactionUnit(unit_uid="u-guard", paper_id="P", family_uid="f", labels=["4b"])
    u2.footnote_refs = [
        {"marker": "a", "text": "1H NMR (400 MHz, CDCl3) δ 7.2; the sample was kept at -78 °C.",
         "evidence": {"doc_id": "P", "page": 3, "quote": "1H NMR ... -78 °C", "field_path": "footnote"}}
    ]
    fs2 = footnote_safety_check(u2, None)
    assert fs2["blocked_characterisation_artefacts"] >= 1
    assert "temperature_c" not in fs2["conditions"]
    u2.context["footnote_safety"] = fs2
    u2.context["condition_levels"] = {"family_shared": {"conditions": {"solvent": "THF"}}}
    resolve_condition_inheritance(u2, None)
    assert (u2.slots["conditions"].value or {}).get("temperature_c") is None


def test_l1_l2_contract_and_fake_navigator(tmp_path):
    text = "The reaction mixture was heated at 60 °C for 4 h. Then it was cooled."
    good = {"doc_id": "d1", "page": 2, "quote": "heated at 60 °C for 4 h"}
    v = validate_l1_text_proposal(good, {"d1:2": text})
    assert v.ok and v.level == "L1_TEXT"
    bad = validate_l1_text_proposal({"doc_id": "d1", "page": 2, "quote": "not in the page"}, {"d1:2": text})
    assert not bad.ok and "quote_not_found_in_source_text" in bad.reasons
    banned = validate_l1_text_proposal({**good, "smiles": "CCO"}, {"d1:2": text})
    assert not banned.ok and any("disallowed_chemistry_field" in x for x in banned.reasons)

    from PIL import Image
    img = tmp_path / "crop.png"
    Image.new("RGB", (120, 80), "white").save(img)
    p = {"crop_path": str(img), "rows": [{"label": "a", "bbox_norm": [0.1, 0.1, 0.5, 0.5]}]}
    v2 = validate_l2_crop_proposal(p, allowed_root=tmp_path)
    assert v2.ok and v2.level == "L2_IMAGE_CROP"
    assert not validate_l2_crop_proposal({**p, "rows": [{"bbox_norm": [0.8, 0.1, 1.5, 0.5]}]}, allowed_root=tmp_path).ok
    outside = tmp_path.parent / "outside.png"
    Image.new("RGB", (10, 10), "white").save(outside)
    assert not validate_l2_crop_proposal({"crop_path": str(outside), "rows": []}, allowed_root=tmp_path).ok
    assert not validate_l2_crop_proposal({**p, "formula": "C2H6O"}, allowed_root=tmp_path).ok

    nav = FakeNavigator()
    assert isinstance(nav, Navigator)
    r = nav.read_table(str(img), "Table 1", ["4a"])
    assert r["status"] == "UNAVAILABLE" and r["reason"] == "VLM_UNAVAILABLE"
    assert len(nav.requests) == 1


def test_action_key_is_depth_free_and_planner_order_is_stable():
    a = planner.PlannedAction("VISION_SCHEME", SlotName.PRODUCT_STRUCTURE.value, {"scheme_id": "scheme-1"})
    k1 = a.action_key("uid-x")
    k2 = planner.PlannedAction("VISION_SCHEME", SlotName.PRODUCT_STRUCTURE.value, {"scheme_id": "scheme-1"}).action_key("uid-x")
    assert k1 == k2
    assert planner.PlannedAction("VISION_SCHEME", SlotName.PRODUCT_STRUCTURE.value, {"scheme_id": "scheme-2"}).action_key("uid-x") != k1
    u = ReactionUnit(unit_uid="uid-x", paper_id="P", family_uid="f")
    u.context.update({"scheme_id": "scheme-1", "scheme": {"scheme_id": "scheme-1"}})
    u.set_slot(SlotName.PRODUCT_STRUCTURE, None, state=SlotState.MISSING, required=True)
    u.set_slot(SlotName.HRMS, None, state=SlotState.MISSING, required=True)
    u.labels = ["4a"]
    acts = planner.plan_actions(u)
    assert acts and acts[0].kind == "VISION_SCHEME"
    assert ACTION_ORDER.index("VISION_SCHEME") < ACTION_ORDER.index("HRMS_VERIFY")


ACTION_ORDER = planner.ACTION_ORDER


def test_opsin_single_timeout_cache_and_per_paper_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(tools, "_opsin_runtime", lambda: ("java", Path("fake-opsin.jar"), "jar-sha"))
    calls = {"n": 0}

    def fake_ok(*args, **kwargs):
        calls["n"] += 1
        return subprocess.CompletedProcess(args, 0, stdout=b"CCO\n", stderr=b"")

    monkeypatch.setattr(tools.subprocess, "run", fake_ok)
    cp = tmp_path / "cache.sqlite3"
    r1 = opsin_single_cached("ethanol test name", cache_path=cp)
    r2 = opsin_single_cached("ethanol test name", cache_path=cp)
    assert r1["status"] == "OK" and r1["cached"] is False
    assert r2["status"] == "OK" and r2["cached"] is True
    assert calls["n"] == 1

    def fake_timeout(*args, **kwargs):
        calls["n"] += 1
        raise subprocess.TimeoutExpired(args[0], kwargs.get("timeout", 5))

    monkeypatch.setattr(tools.subprocess, "run", fake_timeout)
    rt = opsin_single_cached("another timeout name", cache_path=cp)
    assert rt["status"] == "TIMEOUT"
    # A timeout must not be cached as a successful parse.
    monkeypatch.setattr(tools.subprocess, "run", fake_ok)
    rt2 = opsin_single_cached("another timeout name", cache_path=cp)
    assert rt2["status"] == "OK" and rt2["cached"] is False

    cp2 = tmp_path / "cap.sqlite3"
    counter = {"P": 0}
    a = opsin_single_cached("first capped name", cache_path=cp2, paper_id="P", max_per_paper=1, counter=counter)
    b = opsin_single_cached("second capped name", cache_path=cp2, paper_id="P", max_per_paper=1, counter=counter)
    assert a["status"] == "OK" and b["status"] == "LIMIT"


def test_vision_tool_cache_keyed_by_crop_and_weights(tmp_path, monkeypatch):
    from PIL import Image
    img = tmp_path / "scheme.png"
    Image.new("RGB", (40, 20), "white").save(img)
    scheme = {"scheme_id": "s1", "image_path": "scheme.png", "page": 1}
    monkeypatch.setattr(tools.vm, "provider_status", lambda: {"provider": "molparser", "available": True,
        "model_version": "m1", "weights_digest": "w1", "device": "cuda", "cuda": True})
    calls = {"n": 0}
    def fake_recognize(sch, page_meta=None):
        calls["n"] += 1
        return {"objects": [{"index": 0}], "model_version": "m1", "input_sha256": "abc" * 20, "warnings": []}
    monkeypatch.setattr(tools.vm, "recognize_scheme", fake_recognize)
    tb = ToolBelt(tmp_path)
    o1 = tb.vision_scheme(scheme, tmp_path, [])
    o2 = tb.vision_scheme(scheme, tmp_path, [])
    assert o1.ok and o2.ok and o1.cache_hit is False and o2.cache_hit is True
    assert calls["n"] == 1
    assert tb.metrics["vision_inferences"] == 1 and tb.metrics["vision_cache_hits"] == 1
    tb.close()


def test_observer_hrms_is_read_only_and_review_packet_is_complete():
    assets = _w440_assets()
    if not assets:
        pytest.skip("W440 Docling assets not present")
    obs = ActionObserver()
    u = ReactionUnit(unit_uid="observe-3oi", paper_id="W4401793206", family_uid="f", labels=["3oi"],
                     context={"production_snapshot": True})
    before = u.state_digest()
    finding = obs.assess_hrms(u, si_assets=assets, label="3oi", smiles=W440_SMI_3OI)
    assert u.state_digest() == before and u.review_packet is None and not u.hypotheses
    assert not finding.ok and finding.review_packet is not None
    rp = finding.review_packet
    assert rp["observed_hrms_formula"] == "C22H27O4N2"
    assert rp["candidate_ion_formula"] == "C20H27N2O4"
    assert rp["candidate_neutral_formula"] == "C20H26N2O4"
    assert abs(rp["delta_da"] - (-0.000682357350001439)) < 1e-12
    assert abs(rp["delta_ppm"] - (-1.899673977091469)) < 1e-9
    assert rp["label_assignment_confidence"] == 1.0
    assert rp["can_be_auto_accepted"] is False and rp["hypotheses"]
    assert finding.hypotheses[0].status == "hrms_mismatch"
    ok = obs.assess_hrms(u, si_assets=assets, label="3ae", smiles=W440_SMI_3AE)
    assert ok.ok and ok.review_packet is None


def test_3oi_diffusion_branch_keeps_structure_and_produces_review_packet(tmp_path):
    assets = _w440_assets()
    if not assets:
        pytest.skip("W440 Docling assets not present")
    led, u = _minimal_unit()
    tb = ToolBelt(tmp_path)
    try:
        eng = DiffusionEngine(led, assets, toolbelt=tb, navigator=FakeNavigator())
        res = eng.run()
    finally:
        tb.close()
    assert u.status == "needs_review" and u.stop_reason.startswith("needs_review")
    assert u.slots["hrms"].state == SlotState.CONFLICT
    assert u.slots["product_structure"].state == SlotState.VERIFIED
    assert u.slots["product_structure"].value == [W440_SMI_3OI]
    assert u.review_packet is not None
    assert u.review_packet["observed_hrms_formula"] == "C22H27O4N2"
    assert u.review_packet["candidate_ion_formula"] == "C20H27N2O4"
    assert len(u.review_packet["hypotheses"]) == len(u.hypotheses) >= 1
    assert any(t["action"] == "HRMS_VERIFY" for t in u.trace)
    assert res.status == "needs_review"


def test_candidate_bridge_is_idempotent_and_preserves_agent_fields(tmp_path):
    led, u = _minimal_unit(unit_uid="bridge-3ae", label="3ae", smiles=W440_SMI_3AE)
    u.status = "converged"; u.stop_reason = "no_action"
    u.slots[SlotName.HRMS].state = SlotState.VERIFIED
    u.slots[SlotName.HRMS].value = {"label": "3ae", "status": "MATCH"}
    db = tmp_path / "agents.sqlite3"
    c = sqlite3.connect(str(db)); c.row_factory = sqlite3.Row
    try:
        b1 = candidate_bridge.write_ledger_candidates(c, led)
        b2 = candidate_bridge.write_ledger_candidates(c, led)
        rows = candidates.list_candidates(c)
    finally:
        c.close()
    assert b1["count"] == 1 and b2["count"] == 1 and len(rows) == 1
    assert b1["written"][0]["candidate_id"] == b2["written"][0]["candidate_id"]
    row = rows[0]
    m = row["mapping"]
    assert m["granularity"] == "reaction_unit" and m["unit_uid"] == "bridge-3ae"
    assert m["stop_reason"] == "no_action" and "missing_slots" in m
    assert "hypotheses" in m and "review_packet" in m and "trace_digest" in m
    assert row["status"] == "candidate" and row["reaction_id"] == "RXN-189090"
