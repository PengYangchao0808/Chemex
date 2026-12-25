"""Tests for the isolated v2.3 review store and :8765/blind?v23=1 endpoints."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chemex import paths
from chemex.workbench import editor, v23_review


def _make_sample_store(tmp_path: Path) -> Path:
    store = tmp_path / "v23_store"
    store.mkdir()
    crop = store / "sample_crop.png"
    cmp_img = store / "sample_cmp.png"
    # Minimal valid 1x1 PNG bytes
    png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc\xf8\x0f\x00"
        b"\x00\x01\x01\x00\x05\x18\xd8N\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    crop.write_bytes(png)
    cmp_img.write_bytes(png)

    records = [
        {
            "record_key": "P1:S1-1",
            "paper_id": "P1",
            "unit_id": "S1-1",
            "group": "S1",
            "label": "S1-1 -> 2a",
            "record_tier": "primary_scope",
            "light": "GREEN",
            "product_smiles": "CCO",
            "crop_path": str(crop),
            "compare_image": str(cmp_img),
            "hrms_status": "MATCH",
            "hrms_isotope_peak": "81Br_M+2",
            "hrms_delta_ppm": 1.2,
            "conflicts": [],
            "gap_codes": [],
            "multi_product": False,
            "visual_review": {"status": "PASS", "stereo_scope": "relative", "repair_rounds": 0},
        },
        {
            "record_key": "P1:T1-1",
            "paper_id": "P1",
            "unit_id": "T1-1",
            "group": "T1",
            "label": "T1-1 -> 2a",
            "record_tier": "condition_screening",
            "light": "YELLOW",
            "product_smiles": "C[C@H](O)F",
            "crop_path": str(crop),
            "compare_image": str(cmp_img),
            "hrms_status": "MARGINAL_MASS",
            "hrms_delta_ppm": 7.4,
            "conflicts": [{"field": "yield"}],
            "gap_codes": [],
            "multi_product": False,
            "visual_review": {"status": "REPAIRED", "stereo_scope": "absolute", "repair_rounds": 2},
        },
        {
            "record_key": "P2:T2-1",
            "paper_id": "P2",
            "unit_id": "T2-1",
            "group": "T2",
            "label": "T2-1 -> 3a",
            "record_tier": "primary_scope",
            "light": "RED",
            "product_smiles": "c1ccccc1",
            "crop_path": str(crop),
            "compare_image": str(cmp_img),
            "hrms_status": "MISMATCH",
            "conflicts": [],
            "gap_codes": ["FORMULA_RULE_MISMATCH"],
            "multi_product": True,
            "isomer_split": {"components": [{"role": "major", "label": "3a"}], "ratio_raw": "6:1"},
            "visual_review": {
                "status": "UNRESOLVED",
                "stereo_scope": "relative",
                "repair_rounds": 0,
                "unresolved_reason": "multi_product_isomer_pair_pending_visual_review",
            },
        },
    ]
    blind = {
        "schema": "chemex.v23-blind-queue.v1",
        "seed": 42,
        "total": 2,
        "strata": {"GREEN": 1, "RED": 1},
        "record_keys": ["P1:S1-1", "P2:T2-1"],
    }
    (store / v23_review.RECORDS_FILENAME).write_text(json.dumps(records), encoding="utf-8")
    (store / v23_review.BLIND_FILENAME).write_text(json.dumps(blind), encoding="utf-8")
    (store / v23_review.VERDICTS_FILENAME).write_text("{}\n", encoding="utf-8")
    return store


def test_guard_rejects_production_and_legacy_blind_dirs():
    prod = paths.ROOT / "data" / "reactions"
    legacy = prod / "p6c_state" / "blind_review_all10"
    with pytest.raises(v23_review.V23StoreError) as exc1:
        v23_review.guard_v23_dir(prod)
    assert exc1.value.status == 403
    with pytest.raises(v23_review.V23StoreError) as exc2:
        v23_review.guard_v23_dir(legacy)
    assert exc2.value.status == 403


def test_filtering_persistence_and_accuracy_stats(tmp_path: Path):
    store = _make_sample_store(tmp_path)

    d_blind = v23_review.query_v23_data(store, mode="blind60")
    assert [c["record_key"] for c in d_blind["cards"]] == ["P1:S1-1", "P2:T2-1"]

    d_all = v23_review.query_v23_data(store, mode="all373")
    assert len(d_all["cards"]) == 3

    d_p1_primary = v23_review.query_v23_data(store, mode="all373", paper="P1", tier="primary_scope")
    assert [c["record_key"] for c in d_p1_primary["cards"]] == ["P1:S1-1"]

    d_red_unres = v23_review.query_v23_data(store, mode="all373", light="RED", status="UNRESOLVED")
    assert [c["record_key"] for c in d_red_unres["cards"]] == ["P2:T2-1"]

    # Code 1 (all correct): 2D ok, stereo ok
    v23_review.save_v23_verdict(store, {"record_key": "P1:S1-1", "error_code": 1, "note": "clean"})
    # Code 3 (stereo wrong): 2D ok, stereo WRONG
    v23_review.save_v23_verdict(store, {"record_key": "P2:T2-1", "error_code": 3, "note": "inverted"})
    # Code 2 (skeleton wrong): 2D WRONG, stereo WRONG
    res = v23_review.save_v23_verdict(store, {"record_key": "P1:T1-1", "error_code": 2, "note": "wrong ring"})

    st = res["stats"]
    assert st["blind60"]["answered"] == 2
    assert st["blind60"]["accuracy_2d_pct"] == 100.0
    assert st["blind60"]["accuracy_stereo_pct"] == 50.0
    assert st["all373"]["answered"] == 3
    assert st["all373"]["correct_2d"] == 2
    assert st["all373"]["correct_stereo"] == 1
    assert st["all373"]["error_code_counts"] == {"1": 1, "2": 1, "3": 1}

    persisted = json.loads((store / v23_review.VERDICTS_FILENAME).read_text(encoding="utf-8"))
    assert set(persisted.keys()) == {"P1:S1-1", "P1:T1-1", "P2:T2-1"}


def test_http_endpoints_on_ephemeral_port(tmp_path: Path):
    store = _make_sample_store(tmp_path)
    server, info = editor.make_server(paths.ROOT / "data" / "reactions", port=0, v23_dir=store)
    port = info["port"]
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        html = urllib.request.urlopen(f"{base}/?review=0&v23=1", timeout=5).read().decode("utf-8")
        assert "cxApp" in html and "v23MetaStrip" in html and "errorSetDialog" in html
        assert "v23_panel.js" not in html

        # /blind redirects cleanly to pure Figure-3 workbench.html when v23_dir is mounted
        class _NoRedir(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers, newurl):
                return None

        opener = urllib.request.build_opener(_NoRedir)
        with pytest.raises(urllib.error.HTTPError) as redir_exc:
            opener.open(f"{base}/blind", timeout=5)
        assert redir_exc.value.code == 302
        assert redir_exc.value.headers["Location"] == "/?review=0&v23=1&mode=blind60"

        # Original Figure-3 API routes served from isolated v2.3 adapter
        wb_data = json.loads(urllib.request.urlopen(f"{base}/api/workbench?subset=all", timeout=5).read())
        assert wb_data["mode"] == "v23" and wb_data["total"] == 3
        wb_blind = json.loads(urllib.request.urlopen(f"{base}/api/workbench?subset=blind60", timeout=5).read())
        assert wb_blind["total"] == 2

        detail = json.loads(urllib.request.urlopen(f"{base}/api/reaction?rxn=P1%3AS1-1", timeout=5).read())
        assert detail["reaction_id"] == "P1:S1-1"
        assert detail["v23_meta"]["record_tier"] == "primary_scope"
        assert detail["structure_image"].startswith("data:image/svg+xml;base64,")

        # Inline edit via /api/apply-review-patch logs exact field diff to error set
        patch_req = urllib.request.Request(
            f"{base}/api/apply-review-patch",
            data=json.dumps({
                "reaction_id": "P1:T1-1",
                "expected_revision": 0,
                "decision": "confirm",
                "changes": {"yield_raw": "88%", "solvent": "THF"},
                "reviewer": "test-human",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        patched = json.loads(urllib.request.urlopen(patch_req, timeout=5).read())
        assert patched["ok"] is True
        assert "yield_raw" in patched["edited_fields"]
        assert "solvent" in patched["edited_fields"]

        err_set = json.loads(urllib.request.urlopen(f"{base}/api/v23/error-set", timeout=5).read())
        assert err_set["summary"]["edited_and_confirmed"] == 1
        assert err_set["field_error_counts"]["solvent"] == 1
        assert len(err_set["items"]) == 1
        assert err_set["items"][0]["diffs"]["solvent"]["human"] == "THF"

        data = json.loads(urllib.request.urlopen(f"{base}/api/v23/data?mode=all373&status=UNRESOLVED", timeout=5).read())
        assert len(data["cards"]) == 1
        assert data["cards"][0]["record_key"] == "P2:T2-1"

        img = urllib.request.urlopen(f"{base}/api/v23/image?kind=compare&key=P1%3AS1-1", timeout=5).read()
        assert img.startswith(b"\x89PNG")

        req = urllib.request.Request(
            f"{base}/api/v23/save",
            data=json.dumps({"record_key": "P1:S1-1", "error_code": 1, "note": "ok"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        saved = json.loads(urllib.request.urlopen(req, timeout=5).read())
        assert saved["ok"] is True
        assert saved["stats"]["blind60"]["answered"] == 1

        # Reject invalid error_code
        bad_req = urllib.request.Request(
            f"{base}/api/v23/save",
            data=json.dumps({"record_key": "P1:S1-1", "error_code": 9}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(bad_req, timeout=5)
        assert exc.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)
