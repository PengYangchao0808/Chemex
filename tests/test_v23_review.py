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


def test_combined_editor_keeps_ledger_documents_and_blind_packet(tmp_path: Path, monkeypatch):
    import hashlib
    import sqlite3
    from contextlib import closing
    from chemex.tests.test_p6c_blind_review import _request
    from chemex.workbench import v23_adapter
    from chemex.workbench.assets import ledger_digests

    monkeypatch.delenv("CHEMEX_P6C_STATE_DIR", raising=False)
    store = _make_sample_store(tmp_path)
    data = tmp_path / "data/reactions"
    ledger = data / "p6c_state/skills/demo/state.sqlite3"
    ledger.parent.mkdir(parents=True)
    pdf = tmp_path / "main.pdf"
    pdf.write_bytes(b"%PDF-1.7 ledger")
    meta = {"p6c_mode": True, "documents": [
        {"doc_id": "demo__main", "pdf_path": pdf.name, "doc_type": "main"}
    ]}
    with closing(sqlite3.connect(ledger)) as conn:
        conn.execute("CREATE TABLE papers(paper_id TEXT, meta_json TEXT)")
        conn.execute("INSERT INTO papers VALUES (?, ?)", ("demo", json.dumps(meta)))
        conn.commit()
    packet = data / "p6c_state/blind_review_all10/blind_packet.json"
    packet.parent.mkdir()
    packet.write_text("{}", encoding="utf8")
    monkeypatch.setattr(v23_adapter, "_VAULT_LIT_DIR", tmp_path / "vault")
    vault = tmp_path / "vault/demo/main/main.pdf"
    vault.parent.mkdir(parents=True)
    vault.write_bytes(b"%PDF-1.7 independent vault")
    server, _ = editor.make_server(data, port=0, v23_dir=store)
    with server:
        status, body, mime = _request(server, "GET", "/blind")
        assert status == 200 and b"/api/packet" in body and "text/html" in mime
        assert b'@import url("/static/blind.css")' not in body
        status, body, mime = _request(server, "GET", "/static/p6c_blind_review.html")
        assert status == 200 and b'<base href="/">' in body and "text/html" in mime
        assert b'@import url("/static/blind.css")' in body
        assert _request(server, "GET", "/documents/demo__main")[:2] == (200, pdf.read_bytes())
        assert _request(server, "GET", "/documents/demo__main__main.pdf")[:2] == (200, vault.read_bytes())
        assert _request(server, "GET", "/documents/demo__si__main.pdf")[0] == 404
        assert _request(server, "GET", "/api/v23/stats")[0] == 200

    catalog = tmp_path / "data/literature/registry/cohorts/cohort73.jsonl"
    catalog.parent.mkdir(parents=True)
    digest = hashlib.sha256(pdf.read_bytes()).hexdigest()
    catalog.write_text(json.dumps({"paper_id": "demo", "documents": [
        {"role": "main", "sha256": digest}]}), encoding="utf8")
    assert ledger_digests(tmp_path) == {"demo__main": digest}
    pdf.write_bytes(vault.read_bytes())
    with pytest.raises(ValueError, match="Unverified"):
        ledger_digests(tmp_path)


def test_http_endpoints_on_ephemeral_port(tmp_path: Path):
    store = _make_sample_store(tmp_path)
    server, info = editor.make_server(tmp_path / "data" / "reactions", port=0, v23_dir=store)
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


def test_v23_groups_batch_confirm_undo_and_ez(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    store = tmp_path / "v23_grp"
    store.mkdir()
    records = [
        {
            "record_key": "PX:S1-1", "paper_id": "PX", "unit_id": "S1-1", "group": "S1",
            "label": "S1-1 -> 2", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": "CCO", "conditions_raw": "DIBALH, toluene, -78 °C then Wittig, 0 °C",
            "selectivity_raw": "6:94 E:Z", "yield_raw": "79%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "PX:S1-2", "paper_id": "PX", "unit_id": "S1-2", "group": "S1",
            "label": "S1-2 -> 3", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": "CC=O", "conditions_raw": "Swern, -78 °C", "yield_raw": "85%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "PX:T1-1", "paper_id": "PX", "unit_id": "T1-1", "group": "T1",
            "label": "T1-1", "record_tier": "condition_screening", "light": "GREEN",
            "product_smiles": "CCC", "conditions_raw": "Pd(OAc)2, THF, 60 °C, 12 h", "yield_raw": "55%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "PX:T1-2", "paper_id": "PX", "unit_id": "T1-2", "group": "T1",
            "label": "T1-2", "record_tier": "condition_screening", "light": "YELLOW",
            "product_smiles": "CCC", "conditions_raw": "PdCl2, dioxane, 80 °C, 6 h", "yield_raw": "91%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
        {
            "record_key": "PX:T2-1", "paper_id": "PX", "unit_id": "T2-1", "group": "T2",
            "label": "T2-1", "record_tier": "primary_scope", "light": "GREEN",
            "product_smiles": "CCCC", "conditions_raw": "toluene, 60 °C, 6 h", "yield_raw": "88%", "outcome": "formed",
            "visual_review": {"status": "PASS", "stereo_scope": "relative"},
        },
    ]
    (store / v23_review.RECORDS_FILENAME).write_text(json.dumps(records), encoding="utf-8")
    (store / v23_review.BLIND_FILENAME).write_text(json.dumps({"record_keys": ["PX:S1-1"]}), encoding="utf-8")
    (store / v23_review.VERDICTS_FILENAME).write_text("{}\n", encoding="utf-8")

    # Provide synthetic pilot items so S1-1 (step 1) & S1-2 (step 2) form a route_chain
    # and T1-1/T1-2 share identical reactants & product to form a screening_group.
    from chemex.workbench import compound_registry, v23_adapter
    pilot_map = {
        "S1-1": {"id": "S1-1", "step": 1, "reactants": [{"smiles": "CC=O"}]},
        "S1-2": {"id": "S1-2", "step": 2, "reactants": [{"smiles": "CCO"}]},
        "T1-1": {"id": "T1-1", "step": 1, "reactants": [{"smiles": "CC=C"}]},
        "T1-2": {"id": "T1-2", "step": 1, "reactants": [{"smiles": "CC=C"}]},
        "T2-1": {"id": "T2-1", "step": 1, "reactants": [{"smiles": "CCC=C"}]},
    }
    monkeypatch.setattr(compound_registry, "_load_pilot_items", lambda _pid: pilot_map)
    monkeypatch.setattr(v23_adapter, "_load_pilot_items", lambda _pid: pilot_map)

    server, info = editor.make_server(tmp_path / "data" / "reactions", port=0, v23_dir=store)
    port = info["port"]
    t = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    t.start()
    try:
        base = f"http://127.0.0.1:{port}"
        grp = json.loads(urllib.request.urlopen(f"{base}/api/v23/groups?subset=all", timeout=5).read())
        assert grp["total_records"] == 5
        assert grp["total_cards"] == 3
        assert grp["saved_cards"] == 2
        assert grp["kind_counts"] == {"route_chain": 1, "screening_group": 1, "single": 1}

        detail = json.loads(urllib.request.urlopen(f"{base}/api/reaction?rxn=PX%3AS1-1", timeout=5).read())
        assert detail["payload"]["selectivity"]["ez"] == "6:94 E:Z"

        # Confirm PX:T2-1 via apply-review-patch with ez edit -> returns previous_entry=None
        patch_req = urllib.request.Request(
            f"{base}/api/apply-review-patch",
            data=json.dumps({
                "reaction_id": "PX:T2-1",
                "expected_revision": 0,
                "decision": "confirm",
                "changes": {"ez": "95:5 E:Z"},
                "reviewer": "test-human",
            }).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        patched = json.loads(urllib.request.urlopen(patch_req, timeout=5).read())
        assert patched["ok"] is True and patched["previous_entry"] is None
        assert "ez" in patched["edited_fields"] and "selectivity" in patched["error_tags"]

        # Undo removes PX:T2-1 cleanly
        undo_req = urllib.request.Request(
            f"{base}/api/v23/undo",
            data=json.dumps({"reaction_id": "PX:T2-1", "previous_entry": None}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        undone = json.loads(urllib.request.urlopen(undo_req, timeout=5).read())
        assert undone["ok"] is True and undone["restored"] is False
        assert json.loads((store / v23_review.VERDICTS_FILENAME).read_text(encoding="utf-8")) == {}

        # Mark PX:T1-2 as needs_fix, then batch-confirm screening group with skip_errors=True
        v23_review.save_v23_verdict(store, {"record_key": "PX:T1-2", "error_code": 2, "note": "bad"})
        bc_req = urllib.request.Request(
            f"{base}/api/v23/batch-confirm",
            data=json.dumps({"reaction_ids": ["PX:T1-1", "PX:T1-2"], "skip_errors": True}).encode("utf-8"),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        bc = json.loads(urllib.request.urlopen(bc_req, timeout=5).read())
        assert bc["ok"] is True
        assert bc["confirmed_ids"] == ["PX:T1-1"]
        assert bc["skipped_ids"] == ["PX:T1-2"]
        persisted = json.loads((store / v23_review.VERDICTS_FILENAME).read_text(encoding="utf-8"))
        assert persisted["PX:T1-1"]["decision"] == "confirm"
        assert persisted["PX:T1-2"]["error_code"] == 2
    finally:
        server.shutdown()
        server.server_close()
        t.join(timeout=2)
