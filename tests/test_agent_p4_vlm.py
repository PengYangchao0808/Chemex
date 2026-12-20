from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from chemex.agent import candidate_bridge, vlm_loop
from chemex.agent.state import (
    EvidenceRef, PaperLedger, ReactionFamily, ReactionUnit, SlotName, SlotState,
)
from chemex.agent.vlm import (
    VLMGateway, VLMResponseInvalid, VLMResponsePending, OpenAICompatClient,
)


def _png(path: Path, size=(64, 40), color=(255, 255, 255)) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", size, color).save(path, format="PNG")
    return path


def _ledger(tmp_path: Path, *, smiles: str = "CCO", with_hrms: bool = True) -> tuple[PaperLedger, ReactionUnit]:
    fam = ReactionFamily(family_uid="fam-1", paper_id="P1", kind="scope_table", anchor="P1-main:table-001",
                         doc_id="P1-main", page=3, expected_units=1, count_confidence="exact")
    u = ReactionUnit(unit_uid="unit-1", paper_id="P1", family_uid="fam-1", labels=["12a"],
                     row_anchor="row:1", context={"doc_id": "P1-main", "page": 3, "product_label": "12a",
                                                  "table_id": "table-001", "entry_raw": "a"})
    u.evidence.append(EvidenceRef(doc_id="P1-main", page=3, quote="a | 77 | 12a", field_path="product_label"))
    u.ensure_slot(SlotName.ANCHOR, required=True).state = SlotState.VERIFIED
    u.ensure_slot(SlotName.ANCHOR).value = {"labels": ["12a"]}
    u.ensure_slot(SlotName.PRODUCT_STRUCTURE, required=True)
    u.ensure_slot(SlotName.HRMS, required=True)
    if with_hrms:
        u.hrms_target = {"observed_mz": 392.148, "adduct": "[M+H]+", "observed_formula": "C19H17N7O3",
                         "ppm_tol": 5.0}
    led = PaperLedger(ledger_id="led-1", paper_id="P1", families=[fam], units=[u])
    return led, u


class FakeTools:
    def __init__(self, tmp_path: Path, *, verify_data=None, hrms_data=None, opsin_data=None):
        self.tmp = tmp_path
        self.verify_data = verify_data if verify_data is not None else {
            "valid": True, "canonical_smiles": "CCO", "formula": "C2H6O", "has_dummy": False,
            "abbreviations_applied": 0}
        self.hrms_data = hrms_data if hrms_data is not None else {
            "status": "MATCH", "calc_formula": "C2H7O", "calc_mz": 47.049, "delta_da": 0.0001,
            "delta_ppm": 1.2, "observed_mz": 47.0491, "observed_formula": "C2H6O",
            "formula_match": True, "formula_relation": "neutral", "mass_match": True, "adduct": "[M+H]+"}
        self.opsin_data = opsin_data if opsin_data is not None else {"status": "OK", "smiles": "CCO"}
        self.calls = {"opsin": 0, "ocsr": 0, "verify": 0, "check_hrms": 0, "render_mol": 0}

    def _rows(self, items, data_fn):
        rows = []
        for i, it in enumerate(items):
            try:
                data = data_fn(it)
                if data is None:
                    rows.append({"index": i, "id": it.get("id"), "ok": False, "error_code": "NOT_FOUND", "message": "none"})
                else:
                    rows.append({"index": i, "id": it.get("id"), "ok": True, "data": data})
            except Exception as exc:
                rows.append({"index": i, "id": it.get("id"), "ok": False, "error_code": "ERROR", "message": str(exc)})
        return {"batch": True, "total": len(rows), "succeeded": sum(1 for r in rows if r["ok"]),
                "failed": sum(1 for r in rows if not r["ok"]), "results": rows}

    def opsin(self, items):
        self.calls["opsin"] += 1
        return self._rows(items, lambda it: dict(self.opsin_data))

    def ocsr(self, items):
        self.calls["ocsr"] += 1
        return self._rows(items, lambda it: {"objects": [{"smiles": "*C(*)*", "confidence": 0.9}], "cache_hit": True})

    def verify(self, items):
        self.calls["verify"] += 1
        return self._rows(items, lambda it: dict(self.verify_data))

    def check_hrms(self, items):
        self.calls["check_hrms"] += 1
        return self._rows(items, lambda it: dict(self.hrms_data))

    def render_mol(self, items, *, renderer="ketcher"):
        self.calls["render_mol"] += 1
        def one(it):
            _png(Path(it["out"]))
            return {"out_path": str(Path(it["out"]).resolve()), "renderer": renderer,
                    "aligned": bool(it.get("align_template")), "compared": bool(it.get("compare_crop")),
                    "width": 64, "height": 40, "sha256": "abc", "canonical_smiles": it.get("smiles"),
                    "label": it.get("label")}
        return self._rows(items, one)


class FakeGateway:
    def __init__(self, *, review=None, repair=None):
        self.review = review or {"reviews": [{"label": "12a", "verdict": "MATCH", "confidence": 0.95, "issues": []}]}
        self.repair = repair or {"label": "12a", "proposal": {"route": "vlm_smiles", "smiles": "CCO"}}
        self.requests = []

    def ask(self, request_id, *, role, prompt, images=None, expect_json=True, schema=None, metadata=None, model=None):
        self.requests.append({"request_id": request_id, "role": role, "images": list(images or [])})
        data = self.repair if role == "agent2_repair" else self.review
        return SimpleNamespace(data=data, provider="fake-vlm", model="fake", cache_hit=False)


def test_gateway_pending_recorded_cache_and_usage(tmp_path):
    img = _png(tmp_path / "crop.png")
    gw = VLMGateway(tmp_path / "vlm")
    with pytest.raises(VLMResponsePending) as ei:
        gw.ask("P1:agent1:global", role="agent1_global", prompt="scan pages", images=[img])
    req = json.loads(Path(ei.value.request_path).read_text(encoding="utf-8"))
    assert req["schema"] == "chemex.vlm-agent-request.v1"
    assert req["images"][0]["sha256"] and req["images"][0]["width"] == 64
    assert req["request_digest"]
    resp = {"schema": "chemex.vlm-agent-response.v1", "request_id": "P1:agent1:global",
            "request_digest": req["request_digest"], "provider": "dsh-subagent", "model": "test-vlm",
            "data": {"families": [{"family_anchor": "x"}]},
            "usage": {"input_tokens": 100, "output_tokens": 20, "image_tokens": 5, "estimated": False}}
    (gw.responses_dir / "P1__agent1__global.json").write_text(json.dumps(resp), encoding="utf-8")
    r = gw.ask("P1:agent1:global", role="agent1_global", prompt="scan pages", images=[img])
    assert r.data["families"][0]["family_anchor"] == "x" and not r.cache_hit
    assert r.usage["total_tokens"] == 125
    r2 = gw.ask("P1:agent1:global", role="agent1_global", prompt="scan pages", images=[img])
    assert r2.cache_hit is True
    s = gw.summary()
    assert s["totals"]["calls"] == 1 and s["totals"]["input_tokens"] == 100
    assert s["totals"]["cache_hit_calls"] == 1
    assert s["by_role"]["agent1_global"]["calls"] == 1


def test_gateway_stale_digest_is_rejected(tmp_path):
    gw = VLMGateway(tmp_path / "vlm")
    (gw.responses_dir / "P1__bad.json").write_text(json.dumps({
        "request_id": "P1:bad", "request_digest": "deadbeef", "data": {}
    }), encoding="utf-8")
    with pytest.raises(VLMResponseInvalid) as ei:
        gw.ask("P1:bad", role="agent1_global", prompt="x")
    assert ei.value.code == "VLM_DIGEST_MISMATCH"


def test_gateway_with_no_provider_or_response_is_explicitly_unavailable(tmp_path, monkeypatch):
    gw = VLMGateway(tmp_path / "vlm")
    path = tmp_path / "crop.png"; _png(path)
    # A pending request is not a successful answer: second call still raises pending
    with pytest.raises(VLMResponsePending):
        gw.ask("P1:x", role="agent2_visual", prompt="x", images=[path])
    with pytest.raises(VLMResponsePending):
        gw.ask("P1:x", role="agent2_visual", prompt="x", images=[path])


def test_openai_client_multimodal_payload_and_usage():
    seen = {}
    class Resp:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self):
            return json.dumps({"choices": [{"message": {"content": '```json\n{"ok":true}\n```'}}],
                               "usage": {"prompt_tokens": 11, "completion_tokens": 2}}).encode()
    def opener(req, timeout=120):
        seen["url"] = req.full_url; seen["headers"] = dict(req.headers); seen["body"] = json.loads(req.data)
        return Resp()
    tmp = Path(__file__).parent / "_p4_probe.png"
    try:
        _png(tmp)
        client = OpenAICompatClient("http://localhost:9/v1", "secret", "m1", opener=opener)
        out = client({"request_id": "r", "prompt": "look", "images": [{"path": str(tmp)}], "expect_json": True})
        assert out["data"] == {"ok": True}
        assert out["usage"]["input_tokens"] == 11 and out["usage"]["estimated"] is False
        assert seen["url"].endswith("/v1/chat/completions")
        assert seen["headers"]["Authorization"] == "Bearer secret"
        assert any(c.get("type") == "image_url" for c in seen["body"]["messages"][0]["content"])
    finally:
        tmp.unlink(missing_ok=True)


def test_apply_agent1_global_and_audit(tmp_path):
    led, u = _ledger(tmp_path)
    out = vlm_loop.apply_agent1_global(led, {"families": [
        {"family_anchor": "P1-main:table-001", "page": 3, "bbox_pdf_points": [0, 0, 100, 100],
         "strategy": "template_graft", "route_by_label": {"12a": "template_graft"}, "notes": "same core"},
        {"family_anchor": "nope", "strategy": "x"}]}, pages_by_doc={"P1-main": 5})
    assert out["families_applied"] == 1 and out["warnings"] == ["UNKNOWN_FAMILY_ANCHOR:nope"]
    assert led.families[0].shared_context["agent1"]["strategy"] == "template_graft"
    assert u.context["route_hint"] == "template_graft"
    assert u.anchor_map["table_id"] == "table-001"
    aud = vlm_loop.apply_agent1_audit(led, {"findings": [{"label": "12a", "kind": "gap"}],
                                                "dispatch": [{"label": "12a", "action": "repair_structure"}]})
    assert aud["dispatch"] == 1 and u.context["agent1_audit_dispatch"]["action"] == "repair_structure"
    assert led.metadata["agent1_audit"]["findings"][0]["kind"] == "gap"


def test_apply_agent3_prior_grounding_and_fields(tmp_path):
    led, u = _ledger(tmp_path)
    excerpts = [{"doc_id": "P1-main", "page": 3, "text": "A Bt = Benzotriazol-1-yl. 3-phenylisoxazole 12a (77%). [M + H] + 392.148. C19H17N7O3."}]
    out = vlm_loop.apply_agent3_prior(led, {
        "abbreviations": {"Bt": {"expansion": "benzotriazol-1-yl", "quote": "A Bt = Benzotriazol-1-yl.",
                                   "doc_id": "P1-main", "page": 3}},
        "iupac": [{"label": "12a", "name": "3-phenylisoxazole", "quote": "3-phenylisoxazole 12a", "doc_id": "P1-main", "page": 3}],
        "hrms": [{"label": "12a", "observed_mz": 392.148, "adduct": "[M+H]+", "observed_formula": "C19H17N7O3",
                  "quote": "[M + H] + 392.148", "doc_id": "P1-main", "page": 3},
                 {"label": "12a", "observed_mz": 1, "adduct": "[M+H]+", "quote": "NOT IN SOURCE"}]}, text_excerpts=excerpts)
    assert out["abbreviations"] == 1 and out["iupac"] == 1 and out["hrms"] == 1
    assert u.abbreviations["Bt"] == "benzotriazol-1-yl"
    assert u.context["iupac_names"] == ["3-phenylisoxazole"]
    assert u.hrms_target["observed_mz"] == 392.148 and u.hrms_target["adduct"] == "[M+H]+"
    assert any("HRMS_QUOTE_NOT_GROUNDED" in w for w in out["warnings"])
    assert any(e.field_path == "agent3_prior" for e in u.evidence)


def _proposal(**kw):
    p = {"label": "12a", "route": "opsin", "name": "ethanol", "compare_crop": "C:/tmp/placeholder.png",
         "align_template": None}
    p.update(kw)
    return p


def _loop(tmp_path, led, *, tools=None, gateway=None, compare=True):
    crop = _png(tmp_path / "crop.png")
    tools = tools or FakeTools(tmp_path)
    gateway = gateway or FakeGateway()
    out = tmp_path / "work"
    return vlm_loop.StructureLoop(led, gateway=gateway, tools=tools, out_dir=out), tools, gateway, crop


def test_structure_loop_opsin_pass_and_candidate_fields(tmp_path):
    led, u = _ledger(tmp_path)
    loop, tools, gw, crop = _loop(tmp_path, led)
    summ = loop.run([_proposal(compare_crop=str(crop), source_crop=str(crop))])
    assert summ["verified"] == 1 and summ["needs_review"] == 0
    assert u.status == "converged" and u.slots["product_structure"].state == SlotState.VERIFIED
    assert u.slots["hrms"].state == SlotState.VERIFIED and u.slots["hrms"].value["status"] == "MATCH"
    assert u.context["structure_source"] == "opsin+verify-chem+hrms+ketcher-review"
    assert u.context["compare_image"] and Path(u.context["compare_image"]).is_file()
    assert tools.calls == {"opsin": 1, "ocsr": 0, "verify": 1, "check_hrms": 1, "render_mol": 1}
    assert u.repair_count == 0 and u.round_id == 1
    assert u.anchor_map["table_id"] == "table-001" and u.hrms_target["adduct"] == "[M+H]+"
    payload = candidate_bridge.candidate_payload(u, ledger_id=led.ledger_id)
    mp = payload["mapping"]
    for key in ("anchor_map", "abbreviations", "hrms_target", "repair_count", "round_id", "token_usage"):
        assert key in mp
    assert payload["status"] == "candidate"


def test_opsin_not_found_falls_back_to_template(tmp_path):
    led, u = _ledger(tmp_path)
    ft = FakeTools(tmp_path, opsin_data={"status": "NOT_FOUND", "smiles": None})
    gw = FakeGateway()
    loop, tools, gw, crop = _loop(tmp_path, led, tools=ft, gateway=gw)
    p = _proposal(compare_crop=str(crop), source_crop=str(crop), fallback={"route": "template_graft", "smiles": "[*:1]C[*:2]", "abbrev": {"1": "*C", "2": "*C"}})
    summ = loop.run([p])
    assert summ["verified"] == 1 and u.context["structure_source"].startswith("template-graft")
    assert u.context["structure_loop"]["route_used"] == "template_graft"


def test_recrop_then_pass_and_repair_count(tmp_path, monkeypatch):
    led, u = _ledger(tmp_path)
    crop = _png(tmp_path / "clipped.png")
    gw = FakeGateway(review={"reviews": [{"label": "12a", "verdict": "MISMATCH", "confidence": 0.99,
                                           "issues": ["CROP_CLIPPED"], "suggested_action": "RECROP",
                                           "recrop_bbox_pdf_points": [10, 10, 100, 100]}]})
    calls = {"n": 0}
    def fake_crop(pdf, page, bbox, out, padding=2.0, zoom=4.5):
        calls["n"] += 1; _png(Path(out)); return str(out)
    monkeypatch.setattr(vlm_loop.cache, "crop_region", fake_crop)
    ft = FakeTools(tmp_path)
    loop = vlm_loop.StructureLoop(led, gateway=gw, tools=ft, out_dir=tmp_path / "work",
                                 pdf_paths={"P1-main": str(tmp_path / "fake.pdf")})
    # First review mismatches; after recrop the second review must MATCH.
    class SeqGateway(FakeGateway):
        def ask(self, request_id, **kw):
            self.requests.append({"request_id": request_id, "role": kw.get("role")})
            if kw.get("role") == "agent2_visual":
                data = gw.review if "round1" in request_id else {"reviews": [{"label": "12a", "verdict": "MATCH", "confidence": 0.95}]}
            else:
                data = self.repair
            return SimpleNamespace(data=data, provider="fake-vlm", model="fake", cache_hit=False)
    sg = SeqGateway()
    loop.gateway = sg
    summ = loop.run([_proposal(compare_crop=str(crop), source_crop=str(crop))])
    assert summ["verified"] == 1 and u.repair_count == 1 and u.round_id == 2
    assert calls["n"] == 1
    assert Path(u.context["compare_image"]).name.endswith("_a2_ketcher.png")


def test_hrms_mismatch_requests_repair_and_limits_two_steps(tmp_path):
    led, u = _ledger(tmp_path)
    bad_hrms = {"status": "MISMATCH", "calc_formula": "C2H7O", "calc_mz": 47.049, "delta_da": 0.1,
                "delta_ppm": 212.0, "observed_mz": 47.149, "observed_formula": "C2H6O", "formula_match": True}
    ft = FakeTools(tmp_path, hrms_data=bad_hrms)
    gw = FakeGateway(review={"reviews": [{"label": "12a", "verdict": "MATCH", "confidence": 0.99}]},
                     repair={"label": "12a", "proposal": {"route": "vlm_smiles", "smiles": "CCO"}})
    loop, tools, gw, crop = _loop(tmp_path, led, tools=ft, gateway=gw)
    summ = loop.run([_proposal(compare_crop=str(crop), source_crop=str(crop))])
    assert summ["needs_review"] == 1 and summ["verified"] == 0
    assert u.repair_count == 2 and u.round_id == 3
    assert u.status == "needs_review" and u.slots["hrms"].state == SlotState.CONFLICT
    assert u.review_packet and u.review_packet["reason"] == "MISMATCH"
    assert Path(u.review_packet["compare_image"]).is_file()
    # Reading a candidate for a needs_review unit must stay needs_review.
    payload = candidate_bridge.candidate_payload(u)
    assert payload["status"] == "needs_review" and payload["hrms_status"] == "HRMS_MISMATCH"


def test_structure_loop_verify_invalid_no_hrms_or_render(tmp_path):
    led, u = _ledger(tmp_path)
    ft = FakeTools(tmp_path, verify_data={"valid": False, "canonical_smiles": "CCO", "has_dummy": True})
    gw = FakeGateway(repair={"label": "12a", "decline": True})
    loop, tools, gw, crop = _loop(tmp_path, led, tools=ft, gateway=gw)
    summ = loop.run([_proposal(compare_crop=str(crop), source_crop=str(crop))])
    assert summ["needs_review"] == 1 and summ["verified"] == 0
    assert tools.calls["check_hrms"] == 0 and tools.calls["render_mol"] == 0
    assert u.slots["product_structure"].value is None and u.slots["product_structure"].state == SlotState.MISSING


def test_formula_delta_and_abbrev_specs():
    assert vlm_loop.formula_delta("C20H27N2O4", "C22H27O4N2") == {"C": 2}
    assert vlm_loop._abbrev_specs({"Bt": "*n1nnc2ccccc12"}) == ["Bt=*n1nnc2ccccc12"]
    assert vlm_loop._abbrev_specs({"1": "*c1ccccc1", "2": "c1ccccc1"}) == ["1=*c1ccccc1", "2=*c1ccccc1"]
    assert vlm_loop._abbrev_specs(None) == []


def test_macro_round_cap_applies_before_repair(tmp_path):
    led, u = _ledger(tmp_path)
    bad_hrms = {"status": "MISMATCH", "calc_formula": "C2H7O", "calc_mz": 47.049, "delta_da": 0.1,
                "delta_ppm": 212.0, "observed_mz": 47.149, "observed_formula": "C2H6O", "formula_match": True}
    ft = FakeTools(tmp_path, hrms_data=bad_hrms)
    gw = FakeGateway(review={"reviews": [{"label": "12a", "verdict": "MATCH", "confidence": 0.99}]})
    crop = _png(tmp_path / "crop.png")
    loop = vlm_loop.StructureLoop(led, gateway=gw, tools=ft, out_dir=tmp_path / "work",
                                  max_repair_steps=2, max_macro_rounds=1)
    tools = ft
    summ = loop.run([_proposal(compare_crop=str(crop), source_crop=str(crop))])
    assert summ["needs_review"] == 1 and u.repair_count == 0
    assert tools.calls["check_hrms"] == 1 and tools.calls["render_mol"] == 1
