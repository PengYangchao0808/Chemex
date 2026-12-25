from __future__ import annotations

import json
import re
import threading
import pytest
from chemex import p6_gate
from chemex.engine import blind_sample
from chemex.scripts import p6c_blind_review as br
from chemex.tests.test_p6c_blind_review import (
    PNG_SIG,
    make_unit,
    _scenario_a,
    _scenario_short,
    _snapshot_tree,
    _read_json,
    _request,
)


def test_summarize_hrms_status_delta_and_formula_delta_variants():
    base = make_unit("P1", "u1")
    # No HRMS at all -> nulls, formula_delta None (not {}).
    no_hrms = dict(base, hrms_status=None, hrms_result={}, hrms_target={})
    h = br.summarize_hrms(no_hrms)
    assert h["available"] is False and h["status"] is None and h["delta_ppm"] is None and h["formula_delta"] is None
    # Explicit MISMATCH with p6_tools-style formula_delta payload.
    mism = dict(base, hrms_status="MISMATCH", hrms_result={
        "status": "MISMATCH", "delta_ppm": -12.5, "delta_da": -0.006,
        "formula_delta": {"delta": {"C": 2}, "delta_formula": "+C2", "hint_codes": ["HRMS_FORMULA_MISMATCH"]},
    })
    h = br.summarize_hrms(mism)
    assert h["status"] == "MISMATCH"
    assert h["delta_ppm"] == pytest.approx(-12.5) and h["delta_da"] == pytest.approx(-0.006)
    assert h["formula_delta"] == {"C": 2}
    assert h["formula_delta_detail"]["delta_formula"] == "+C2"
    # No raw formula_delta, but observed/calc formulas differ: compute observed - calc.
    computed = dict(base, hrms_status="MISMATCH", hrms_result={
        "status": "MISMATCH", "delta_ppm": 8.0, "observed_formula": "C20H20N2O", "calc_formula": "C19H18N2O",
    })
    h = br.summarize_hrms(computed)
    assert h["formula_delta"] == {"C": 1, "H": 2}
    assert h["observed_formula"] == "C20H20N2O" and h["calc_formula"] == "C19H18N2O"
    # MATCH with equal formulas -> empty diff {}, not None.
    equal = dict(base, hrms_status="MATCH", hrms_result={
        "status": "MATCH", "delta_ppm": 1.25, "observed_formula": "C2H4O", "calc_formula": "C2H4O",
        "observed_mz": 45.0335, "calc_mz": 45.0335, "adduct": "[M+H]+",
    })
    h = br.summarize_hrms(equal)
    assert h["formula_delta"] == {} and h["status"] == "MATCH" and h["delta_ppm"] == pytest.approx(1.25)
    assert h["observed_mz"] == pytest.approx(45.0335) and h["adduct"] == "[M+H]+"
    # Target fallback for observed m/z and observed formula when hrms_result is sparse.
    sparse = dict(base, hrms_status="MATCH", hrms_result={"status": "MATCH"},
                  hrms_target={"observed_mz": 46.04, "observed_formula": "C2H6O"})
    h = br.summarize_hrms(sparse)
    assert h["observed_mz"] == pytest.approx(46.04) and h["observed_formula"] == "C2H6O"
    # Formula unparsable -> formula_delta None, no crash.
    weird = dict(base, hrms_status="MISMATCH", hrms_result={"status": "MISMATCH", "observed_formula": "not-a-formula", "calc_formula": "C2H4O"})
    assert br.summarize_hrms(weird)["formula_delta"] is None


def test_untouched_answers_are_not_exported(tmp_path):
    root = _scenario_short(tmp_path)
    out = tmp_path / "out"
    br.build_review([root], out, seed=3)
    manifest = _read_json(out / "manifest.json")
    hr = next(c for c in manifest["cards"] if c["layer"] == "highrisk")
    br.save_answer(out, {"reaction_id": hr["reaction_id"], "error_code": 3, "verdict": "wrong"})
    assert _read_json(out / "sample.json") == []
    sample_hr = _read_json(out / "highrisk_sample.json")
    assert len(sample_hr) == 1 and sample_hr[0]["human_blind_result"] == "incorrect" and sample_hr[0]["layer"] == "highrisk"
    assert sample_hr[0]["machine_pass"] is False
    gold = _read_json(out / "gold.json")
    assert len(gold) == 2 and all(r["correct"] is False for r in gold) and gold[0]["layer"] == "highrisk"


# ---------------------------------------------------------------------------
# HTML template
# ---------------------------------------------------------------------------

def test_html_template_has_keyboard_1_to_5_progress_and_endpoints():
    from chemex.workbench.assets import asset_text
    html = asset_text(br.TEMPLATE_PATH.name)
    for literal in (
        "全对", "骨架或官能团错", "立体构型错", "跳步中间体错", "条件产率错",
        "data-code=\"1\"", "data-code=\"2\"", "data-code=\"3\"", "data-code=\"4\"", "data-code=\"5\"",
        "/api/packet", "/api/save", "keydown", "ArrowLeft", "ArrowRight",
        "上一张", "下一张", "跳过", "progressBar", "progressLabel",
        "localStorage", "acceptanceCmd", "p6_acceptance", "highrisk_sample.json",
        "gold.json", "sample.json", "answers.json",
    ):
        assert literal in html, literal
    assert "src=\"http" not in html and "href=\"http" not in html and "url(http" not in html, "page must be self-contained (no external assets)"
    assert "<script src" not in html and "<link" not in html
    # No machine triage vocabulary baked into the page.
    for banned in ("machine_pass", "triage_light", "triage", "selection_reasons"):
        assert banned not in html, banned
    assert not re.search(r"\b(?:GREEN|YELLOW|RED)\b", html)


# ---------------------------------------------------------------------------
# Server: loopback bind, endpoints, persistence, state untouched, invalid inputs
# ---------------------------------------------------------------------------

def test_server_loopback_endpoints_save_and_state_readonly(tmp_path):
    root = _scenario_a(tmp_path)
    state_before = _snapshot_tree(root)
    out = tmp_path / "blind_review"
    br.build_review([root], out, seed=20261220)
    manifest = _read_json(out / "manifest.json")
    cards = manifest["cards"]
    random_card = next(c for c in cards if c["layer"] == "random")
    highrisk_card = next(c for c in cards if c["layer"] == "highrisk")

    with pytest.raises(ValueError):
        br.make_server(out, "0.0.0.0", 0)
    with pytest.raises(ValueError):
        br.make_server(out, "192.168.0.5", 0)

    server = br.make_server(out, "127.0.0.1", 0)
    host, port = server.server_address[0], server.server_address[1]
    assert host == "127.0.0.1" and port > 0
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    try:
        # ---- GET / (single page) ----
        status, raw, ctype = _request(server, "GET", "/blind")
        assert status == 200 and "text/html" in ctype
        html = raw.decode("utf-8")
        assert html == (out / "index.html").read_text(encoding="utf-8")
        assert "/api/packet" in html and "/api/save" in html and "data-code=\"5\"" in html

        # ---- GET /api/packet (sanitised, existing answers merged) ----
        status, raw, ctype = _request(server, "GET", "/api/packet")
        assert status == 200 and "application/json" in ctype
        pkt = json.loads(raw.decode("utf-8"))
        assert pkt["total"] == 37 and pkt["answered_count"] == 0 and pkt["answers"] == {}
        assert len(pkt["cards"]) == 37
        assert pkt["progress"]["random_total"] == 25 and pkt["progress"]["highrisk_total"] == 12
        assert pkt["progress"]["answered"] == 0
        for pc in pkt["cards"]:
            assert not ({"triage", "machine_pass", "layer", "selection_reasons", "priority_score"} & set(pc.keys()))
        cards_blob = json.dumps(pkt["cards"], ensure_ascii=False)
        for banned in ("machine_pass", "triage", "selection_reasons", "highrisk", "\"layer\""):
            assert banned not in cards_blob, banned
        assert not re.search(r"\b(?:GREEN|YELLOW|RED)\b", cards_blob)

        assert "packet_id: PACKET.packet_id" in html
        stale = {"reaction_id": random_card["reaction_id"], "error_code": 1, "packet_id": "older"}
        status, _, _ = _request(server, "POST", "/api/save", stale)
        assert status == 409
        for data in (stale, [stale], {"answers": [stale]}, {"packet_id": "older", "answers": [stale]}):
            with pytest.raises(br.SaveError) as exc:
                br.save_answer(out, data)
            assert exc.value.status == 409
        assert not (out / "answers.json").exists()

        # ---- GET images ----
        pc0 = pkt["cards"][0]
        assert pc0["compare_image"] and pc0["compare_image"].startswith("images/")
        status, raw, ctype = _request(server, "GET", "/" + pc0["compare_image"])
        assert status == 200 and raw.startswith(PNG_SIG) and "image/png" in ctype
        status, _, _ = _request(server, "GET", "/images/does-not-exist.png")
        assert status == 404
        status, _, _ = _request(server, "GET", "/images/..%2Fmanifest.json")
        assert status == 404
        status, _, _ = _request(server, "GET", "/manifest.json")
        assert status == 404
        status, _, _ = _request(server, "GET", "/blind_packet.json")
        assert status == 404
        status, _, _ = _request(server, "GET", "/api/health")
        assert status == 200

        # ---- POST /api/save: valid random answer ----
        status, raw, _ = _request(server, "POST", "/api/save", {
            "reaction_id": random_card["reaction_id"], "verdict": "correct", "error_code": 1, "note": "全对 ✓",
            "packet_id": pkt["packet_id"],
        })
        assert status == 200, raw
        res = json.loads(raw.decode("utf-8"))
        assert res["ok"] is True and res["answer"]["layer"] == "random"
        assert res["answer"]["label"] == random_card["label"] and res["answer"]["paper_id"] == random_card["paper_id"]
        assert res["answer"]["verdict"] == "correct" and res["answer"]["error_code"] == 1
        assert res["answer"]["note"] == "全对 ✓" and res["answer"]["ts"].endswith("Z")
        assert res["answers_count"] == 1 and res["sample_size"] == 1 and res["highrisk_sample_size"] == 0
        for fname in ("answers.json", "gold.json", "sample.json", "highrisk_sample.json"):
            assert (out / fname).is_file(), fname

        # ---- POST /api/save: valid high-risk answer (must not enter sample.json) ----
        status, raw, _ = _request(server, "POST", "/api/save", {
            "reaction_id": highrisk_card["reaction_id"], "verdict": "wrong", "error_code": 2, "note": "骨架错",
        })
        assert status == 200
        res = json.loads(raw.decode("utf-8"))
        assert res["answer"]["layer"] == "highrisk"
        assert res["sample_size"] == 1 and res["highrisk_sample_size"] == 1
        assert _read_json(out / "sample.json")[0]["reaction_id"] == random_card["reaction_id"]
        assert _read_json(out / "highrisk_sample.json")[0]["reaction_id"] == highrisk_card["reaction_id"]
        assert _read_json(out / "highrisk_sample.json")[0]["human_blind_result"] == "incorrect"

        # ---- Update existing answer (code 5) and then answer all random cards for completion ----
        status, raw, _ = _request(server, "POST", "/api/save", {
            "reaction_id": random_card["reaction_id"], "verdict": "wrong", "error_code": 5, "note": "yield typo",
        })
        assert status == 200
        s = _read_json(out / "sample.json")
        assert len(s) == 1 and s[0]["human_blind_result"] == "unsure" and s[0]["error_code"] == 5
        assert len(_read_json(out / "answers.json")) == 2

        # ---- Invalid payloads -> 4xx and no changes to persisted answers ----
        answers_before = (out / "answers.json").read_bytes()
        bad_payloads = [
            ({"reaction_id": "nope", "verdict": "correct", "error_code": 1}, 400),
            ({"reaction_id": random_card["reaction_id"], "verdict": "correct", "error_code": 9}, 400),
            ({"reaction_id": random_card["reaction_id"], "verdict": "correct", "error_code": True}, 400),
            ({"reaction_id": random_card["reaction_id"], "verdict": "wrong", "error_code": 1}, 400),
            ({"reaction_id": random_card["reaction_id"], "verdict": "maybe", "error_code": 2}, 400),
            ({"reaction_id": random_card["reaction_id"], "verdict": "correct", "error_code": 1, "note": 123}, 400),
            ({"verdict": "correct", "error_code": 1}, 400),
            ({"reaction_id": random_card["reaction_id"], "verdict": "wrong", "error_code": 8}, 400),
        ]
        for payload, expected in bad_payloads:
            status, raw, _ = _request(server, "POST", "/api/save", payload)
            assert status == expected, (payload, status, raw)
            assert b"error" in raw
        status, raw, _ = _request(server, "POST", "/api/save", b"{not valid json", headers={"Content-Type": "application/json"})
        assert status == 400
        status, raw, _ = _request(server, "POST", "/api/save", {"reaction_id": random_card["reaction_id"], "error_code": 1},
                                  headers={"Origin": "http://evil.example"})
        assert status == 403
        status, raw, _ = _request(server, "GET", "/api/packet", headers={"Host": "evil.example"})
        assert status == 403
        assert (out / "answers.json").read_bytes() == answers_before
        status, _, _ = _request(server, "POST", "/api/unknown", {})
        assert status == 404

        # ---- GET /api/packet reflects persisted answers and progress ----
        status, raw, _ = _request(server, "GET", "/api/packet")
        pkt2 = json.loads(raw.decode("utf-8"))
        assert pkt2["answered_count"] == 2
        assert set(pkt2["answers"].keys()) == {random_card["reaction_id"], highrisk_card["reaction_id"]}
        assert pkt2["answers"][random_card["reaction_id"]]["error_code"] == 5
        assert pkt2["progress"]["answered"] == 2
        assert pkt2["progress"]["random_answered"] == 1 and pkt2["progress"]["highrisk_answered"] == 1
        assert pkt2["progress"]["sample_size"] == 1
        # Answers persisted on disk survive a server restart (new server instance).
        assert _read_json(out / "answers.json")[0]["reaction_id"] in {c["reaction_id"] for c in cards}

        assert _snapshot_tree(root) == state_before
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)

    # Restart: new packet_for_client loads persisted answers.
    pkt3 = br.packet_for_client(out)
    assert pkt3["answered_count"] == 2
    assert _read_json(out / "answers.json")[0]["note"] in {"全对 ✓", "yield typo"}
    assert _snapshot_tree(root) == state_before


# ---------------------------------------------------------------------------
# Status CLI
# ---------------------------------------------------------------------------

def test_status_reports_answered_and_unanswered(tmp_path, capsys):
    root = _scenario_a(tmp_path)
    out = tmp_path / "blind_review"
    # Not built yet -> error code 2.
    assert br.status_main(out) == 2
    assert "error" in capsys.readouterr().err.lower()

    br.build_review([root], out, seed=20261220)
    manifest = _read_json(out / "manifest.json")
    cards = manifest["cards"]
    br.save_answer(out, [
        {"reaction_id": cards[0]["reaction_id"], "verdict": "correct", "error_code": 1},
        {"reaction_id": cards[1]["reaction_id"], "verdict": "wrong", "error_code": 2, "note": "骨架"},
    ], now="2026-12-20T00:00:00Z")

    info = br.status_info(out)
    assert info["total"] == 37 and info["answered"] == 2 and info["unanswered"] == 35
    assert info["answered_ids"] == [cards[0]["reaction_id"], cards[1]["reaction_id"]]
    assert len(info["unanswered_ids"]) == 35
    assert info["progress"]["error_code_counts"] == {"1": 1, "2": 1}
    assert info["acceptance_command"] and "p6_acceptance" in info["acceptance_command"]

    rc = br.main(["--status", "--out", str(out)])
    captured = capsys.readouterr().out
    assert rc == 0
    assert "已答: 2 / 37" in captured and "未答: 35" in captured
    assert "已答条目:" in captured and "未答条目:" in captured
    assert cards[0]["reaction_id"] in captured
    assert info["unanswered_ids"][0] in captured
    assert "验收命令:" in captured and "p6_acceptance" in captured


# ---------------------------------------------------------------------------
# Preexisting/corrupt answers are never overwritten
# ---------------------------------------------------------------------------

def test_existing_answers_preserved_and_corrupt_answers_refused(tmp_path):
    root = _scenario_a(tmp_path)
    out = tmp_path / "blind_review"
    br.build_review([root], out, seed=20261220)
    manifest = _read_json(out / "manifest.json")
    cards = manifest["cards"]
    # Simulate an orphan answer (old manifest) plus a valid current answer.
    prior = [
        {"reaction_id": cards[0]["reaction_id"], "label": cards[0]["label"], "paper_id": cards[0]["paper_id"],
         "layer": cards[0]["layer"], "verdict": "correct", "error_code": 1, "note": "kept", "ts": "2026-12-19T00:00:00Z"},
        {"reaction_id": "OLD:gone", "label": "gone", "paper_id": "OLD", "layer": "random",
         "verdict": "wrong", "error_code": 2, "note": "orphan", "ts": "2026-12-19T00:00:00Z"},
    ]
    (out / "answers.json").write_text(json.dumps(prior, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    prior_bytes = (out / "answers.json").read_bytes()

    # Build must preserve answers.json untouched and export only current-manifest answers.
    s = br.build_review([root], out, seed=20261220)
    assert s["answers_loaded"] == 2 and s["exports_refreshed"] is True
    assert (out / "answers.json").read_bytes() == prior_bytes
    assert _read_json(out / "sample.json")[0]["note"] == "kept"
    assert len(_read_json(out / "gold.json")) == 2

    # Save another answer: orphan retained in answers.json but not exported.
    br.save_answer(out, {"reaction_id": cards[1]["reaction_id"], "error_code": 3, "verdict": "wrong"})
    saved = _read_json(out / "answers.json")
    assert {a["reaction_id"] for a in saved} == {cards[0]["reaction_id"], cards[1]["reaction_id"], "OLD:gone"}
    assert saved[0]["note"] == "kept" and saved[0]["ts"] == "2026-12-19T00:00:00Z"
    assert len(_read_json(out / "sample.json")) <= 2
    assert "OLD:gone" not in {e["reaction_id"] for e in _read_json(out / "sample.json")}
    gi = br.status_info(out)
    assert gi["progress"]["orphans"] == 1

    # Corrupt answers.json: build and save refuse to overwrite it.
    (out / "answers.json").write_text("{broken", encoding="utf-8")
    with pytest.raises(ValueError):
        br.build_review([root], out, seed=20261220)
    with pytest.raises(br.SaveError):
        br.save_answer(out, {"reaction_id": cards[0]["reaction_id"], "error_code": 1, "verdict": "correct"})
    assert (out / "answers.json").read_text(encoding="utf-8") == "{broken"

    # answers.json not a list -> refused.
    (out / "answers.json").write_text(json.dumps({"reaction_id": cards[0]["reaction_id"]}), encoding="utf-8")
    with pytest.raises(ValueError):
        br.build_review([root], out, seed=20261220)
    with pytest.raises(br.SaveError):
        br.save_answer(out, {"reaction_id": cards[0]["reaction_id"], "error_code": 1, "verdict": "correct"})


def test_finalization_rejects_duplicates_missing_highrisk_and_stale_units(tmp_path):
    from chemex.scripts.p6c_finalize import checked_exports
    root = _scenario_a(tmp_path)
    out = tmp_path / "blind_review"
    br.build_review([root], out)
    manifest = br._load_manifest(out)
    units = {(x["paper_id"], x["unit_uid"]): dict(x) for x in manifest["cards"]}
    answers = [{"reaction_id": x["reaction_id"], "error_code": 1} for x in manifest["cards"]]
    for partial in (answers[:-1], answers[:-1] + answers[:1], answers[:25]):
        with pytest.raises(ValueError):
            checked_exports(manifest, partial, units)
    with pytest.raises(ValueError, match="Stale blind-review answer"):
        checked_exports(manifest, [dict(answers[0], packet_id="old"), *answers[1:]], units)
    exports = checked_exports(manifest, answers, units)
    assert len(exports["sample"]) == 25 and len(exports["highrisk_sample"]) == 12
    from chemex import p6_gate
    summary = p6_gate.gate_from_state_dirs([root])
    gate = p6_gate.evaluate_gates(p6_gate.metrics_from_state_summary(summary),
                                  sample=exports["sample"], gold=exports["gold"])
    assert gate["all_gates_passed"] and gate["sample_size"] == 25
    next(iter(units.values()))["product_smiles"] = "changed"
    with pytest.raises(ValueError, match="Stale"):
        checked_exports(manifest, answers, units)


def test_blind_risk_uses_formal_reasons_and_strict_historical_booleans():
    rec = {"paper_id": "P", "unit": {"stereo_flag": "pending review"}}
    assert not blind_sample.highrisk_flags(rec, {})
    flags = blind_sample.highrisk_flags(rec, {"reasons": ["stereo_flag"]})
    assert [f["code"] for f in flags] == ["stereo_flag"]


@pytest.mark.parametrize(("text", "expected"), [
    ("C2 H4 O+2", {"C": 2, "H": 4, "O": 1}),
    ("NH4+", {"N": 1, "H": 4}),
    ("Xx2", {"Xx": 2}),
    ("C3H6[+]", None),
    ("[13C]H4", None),
])
def test_blind_formula_notation_preserved(text, expected):
    assert blind_sample.formula_counts(text) == expected
