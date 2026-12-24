from __future__ import annotations

import base64
import hashlib
import json
import threading


from chemex import candidate_store as candidates, editor, legacy, review, store
from test_review_editor import _fake_legacy, _post, _request, _seed


def _server(tmp_path, monkeypatch=None):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    server, info = editor.make_server(
        data, vault, port=0, legacy_dir=_fake_legacy(tmp_path / "fake_legacy")
    )
    from chemex.tests.http_fixture import editor_servers
    editor_servers[server.server_port] = server
    thread = threading.Thread(
        target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
    )
    thread.start()
    return data, vault, rid, server, info, thread


def _stop(server, thread):
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_structure_candidates_route_is_read_only_and_tolerates_unmigrated_table(tmp_path):
    data, vault, rid, server, info, thread = _server(tmp_path)
    base = info["url"].rstrip("/")
    try:
        conn = store.connect(data)
        cid = candidates.seed_from_objects(
            conn, reaction_id=rid, paper_id="p1", doc_id="p1-main-1", page=2,
            bbox_norm=[0.1, 0.2, 0.4, 0.5], bbox_points=[10, 20, 40, 50], crop_path="assets/crops/x.png",
            provider="molparser", model_version="molparser-1.0.0", input_sha256="a" * 64,
            objects=[{"smi": "CCO", "confidence": 0.8}], reaction_smiles="CCO>>CC=O",
            mapping={"mapping_source": "rdkit_mcs"}, hrms_status="HRMS_MATCH", confidence=0.8,
        )
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)"); conn.close()
        db = data / "chemex.sqlite3"
        before = hashlib.sha256(db.read_bytes()).hexdigest()
        status, body, _ = _request(base + f"/api/reactions/{rid}/candidates")
        assert status == 200, body
        payload = json.loads(body)
        assert payload["readonly"] is True and payload["reaction_id"] == rid
        assert payload["count"] == 1 and payload["candidates"][0]["candidate_id"] == cid
        assert payload["candidates"][0]["objects"][0]["smi"] == "CCO"
        assert payload["candidates"][0]["bbox_norm"] == [0.1, 0.2, 0.4, 0.5]
        assert payload["summary"]["count"] == 1 and payload["summary"]["migrated"] is True
        assert hashlib.sha256(db.read_bytes()).hexdigest() == before

        assert _request(base + "/api/reactions/RXN-000000/candidates")[0] == 404

        # An un-migrated database (production before first candidate write) must
        # remain un-migrated: this GET is strictly read-only.
        conn = store.connect(data); conn.execute("DROP TABLE structure_candidates"); conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)"); conn.close()
        before2 = hashlib.sha256(db.read_bytes()).hexdigest()
        status, body, _ = _request(base + f"/api/reactions/{rid}/candidates")
        assert status == 200, body
        payload = json.loads(body)
        assert payload["count"] == 0 and payload["candidates"] == []
        assert payload["summary"]["migrated"] is False
        assert hashlib.sha256(db.read_bytes()).hexdigest() == before2
        c = store.connect(data)
        try:
            assert c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='structure_candidates'").fetchone() is None
        finally:
            c.close()
    finally:
        _stop(server, thread)


def test_structure_preview_is_read_only_and_uses_same_validation(tmp_path, monkeypatch):
    data, vault, rid, server, info, thread = _server(tmp_path)
    base = info["url"].rstrip("/")
    try:
        before = store.get_reaction(store.connect(data), rid)
        status, body, _ = _post(base, "/api/structure/preview", {
            "reaction_id": rid, "reaction_smiles": "C=C>>CC",
        })
        assert status == 200, body
        result = json.loads(body)
        assert result["ok"] is True
        assert result["structure"]["reaction_smiles"] == "C=C>>CC"
        assert result["structure_status"] in {"valid", "needs_review"}
        assert result["preview"].startswith("data:image/svg+xml;base64,")
        assert result["structure"]["reactants"] == ["C=C"]
        assert result["structure"]["products"] == ["CC"]

        after = store.get_reaction(store.connect(data), rid)
        assert after["revision"] == before["revision"]
        assert after["review_status"] == before["review_status"]
        assert after["reviewed_payload"] == before["reviewed_payload"]
        conn = store.connect(data)
        assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0
        conn.close()

        # Invalid chemistry is reported by the same validator and is never
        # silently coerced into a plausible placeholder.
        status, body, _ = _post(base, "/api/structure/preview", {
            "reaction_id": rid, "reaction_smiles": "C1CC>>CC",
        })
        assert status == 200, body
        invalid = json.loads(body)
        assert invalid["structure_status"] == "invalid"
        assert invalid["preview"] is None
        after_invalid = store.get_reaction(store.connect(data), rid)
        assert after_invalid["revision"] == before["revision"]
        assert _post(base, "/api/structure/preview", {"reaction_id": "RXN-000000", "reaction_smiles": "C=C>>CC"})[0] == 404
        assert _post(base, "/api/structure/preview", {"reaction_id": rid, "reaction_smiles": ""})[0] == 400
    finally:
        _stop(server, thread)


def test_structure_only_save_preserves_other_draft_fields_and_refreshes_baseline(tmp_path):
    data, vault, rid, server, info, thread = _server(tmp_path)
    base = info["url"].rstrip("/")
    try:
        # Seed an unsubmitted field draft on the server (simulating unrelated
        # human edits that a structure-only write must not confirm or discard).
        draft = {
            "yield_raw": "80%", "yield_value": 80, "yield_lower": 80, "yield_upper": 80,
            "outcome": "product", "solvent": "THF", "temperature_c": 25, "time_h": 1.5,
            "dr": "10:1", "ee": 92, "yield_type": "isolated", "yield_scope": "single_step",
            "notes": "保持未提交的字段草稿",
        }
        status, body, _ = _post(base, "/api/apply-review-patch", {
            "reaction_id": rid, "expected_revision": 0, "decision": "draft_edit",
            "changes": draft, "reviewer": "obsidian-human", "request_id": "fields-before-structure",
        })
        assert status == 200, body
        old = store.get_reaction(store.connect(data), rid)
        assert old["revision"] == 1 and old["review_status"] == "draft"
        old_fields = {k: old["reviewed_payload"][k] for k in draft}

        request = {
            "reaction_id": rid, "expected_revision": 1, "reaction_smiles": "C=C>>CC",
            "reviewer": "obsidian-human", "request_id": "structure-only-1",
        }
        status, body, _ = _post(base, "/api/reaction-structure", request)
        assert status == 200, body
        result = json.loads(body)
        assert result["ok"] is True and result["decision"] == "draft_edit"
        assert result["revision"] == 2 and result["review_status"] == "draft"
        assert result["preview_failed"] is False
        fresh = result["reaction"]
        assert fresh["revision"] == 2
        assert fresh["payload"]["structure"]["reaction_smiles"] == "C=C>>CC"
        assert fresh["structure_image"].startswith("data:image/svg+xml;base64,")
        for key, value in old_fields.items():
            assert fresh["payload"][key] == value, key
        # Structure-only path never confirms, never adds a second review, and
        # returns a refreshed authoritative version baseline.
        assert fresh["review_status"] == "draft"
        conn = store.connect(data)
        assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 2
        assert conn.execute("SELECT COUNT(*) FROM reviews WHERE decision='confirm'").fetchone()[0] == 0
        conn.close()
        # Same request id is idempotently rejected without another write.
        duplicate = dict(request, expected_revision=2)
        status, body, _ = _post(base, "/api/reaction-structure", duplicate)
        assert status == 409 and b"duplicate review request" in body
        assert store.get_reaction(store.connect(data), rid)["revision"] == 2
        # Stale revision conflict leaves the structure untouched and returns 409.
        stale = dict(request, request_id="structure-stale", expected_revision=1)
        status, body, _ = _post(base, "/api/reaction-structure", stale)
        assert status == 409 and b"revision conflict" in body
        assert store.active_payload(store.get_reaction(store.connect(data), rid))["structure"]["reaction_smiles"] == "C=C>>CC"
    finally:
        _stop(server, thread)


def test_structure_save_marks_preview_failure_without_faking_svg(tmp_path, monkeypatch):
    data, vault, rid, server, info, thread = _server(tmp_path)
    base = info["url"].rstrip("/")
    try:
        monkeypatch.setattr(review, "ensure_structure_image", lambda *_a, **_k: None)
        status, body, _ = _post(base, "/api/reaction-structure", {
            "reaction_id": rid, "expected_revision": 0, "reaction_smiles": "C=C>>CC",
            "reviewer": "human", "request_id": "structure-preview-fail-1",
        })
        assert status == 200, body
        result = json.loads(body)
        assert result["ok"] is True and result["preview_failed"] is True
        assert result["reaction"]["structure_image"] is None
        row = store.get_reaction(store.connect(data), rid)
        assert row["revision"] == 1 and store.active_payload(row)["structure"]["reaction_smiles"] == "C=C>>CC"
        # A preview retry is just a read; it must not write another structure.
        status, body, _ = _request(base + "/api/reaction?rxn=" + rid)
        assert status == 200 and json.loads(body)["revision"] == 1
    finally:
        _stop(server, thread)


def test_generic_ocsr_image_available_and_unavailable_is_explicit(tmp_path, monkeypatch):
    from chemex import vision_molparser

    data, vault, rid, server, info, thread = _server(tmp_path)
    base = info["url"].rstrip("/")
    try:
        # Legacy MolScribe provider, when explicitly configured, still wins and is testable.
        monkeypatch.setattr(legacy, "ocsr_status", lambda: {"molscribe": True, "provider": "molscribe-test"})
        monkeypatch.setattr(legacy, "ocsr_recognize", lambda image: {
            "structure": {"canonical_smiles": "CCO", "molblock_v3000": "fixture"},
            "provider": "molscribe", "confidence": 0.9, "warnings": ["fixture-test"],
        })
        before = store.get_reaction(store.connect(data), rid)
        status, body, _ = _post(base, "/api/ocsr/image", {
            "image_base64": "data:image/png;base64," + base64.b64encode(b"FAKE-PNG").decode(),
        })
        assert status == 200, body
        result = json.loads(body)
        assert result["provider"] == "molscribe-test"
        assert result["result"]["structure"]["canonical_smiles"] == "CCO"
        assert result["capabilities"]["single_molecule"] is True
        after = store.get_reaction(store.connect(data), rid)
        assert after["revision"] == before["revision"] and after["reviewed_payload"] == before["reviewed_payload"]
        assert _post(base, "/api/ocsr/image", {"image_base64": "not-base64!!"})[0] == 400

        # Stage 2 default path: in-process MolParser. Missing weights/inference errors
        # must surface as explicit 503 MODEL_UNAVAILABLE with no fake structure.
        monkeypatch.setattr(legacy, "ocsr_status", lambda: {"molscribe": False, "fallback": "stub"})
        monkeypatch.setattr(vision_molparser, "provider_status", lambda: {"available": False, "provider": "molparser", "reason": "weights missing in test"})
        def _no_weights(image):
            raise vision_molparser.VisionUnavailable("MolParser weights missing in test; no stub structure was returned", detail={"stage": "weights"})
        monkeypatch.setattr(vision_molparser, "recognize_molecule", _no_weights)
        status, body, _ = _post(base, "/api/ocsr/image", {"image_base64": base64.b64encode(b"FAKE-PNG").decode()})
        assert status == 503, body
        payload = json.loads(body)
        assert payload["code"] == "MODEL_UNAVAILABLE" and "structure" not in payload
        assert payload["provider"]["molscribe"] is False
        assert payload["provider"]["molparser"]["available"] is False

        # In-process MolParser success contract (no HTTP service, no write to the reaction).
        monkeypatch.setattr(vision_molparser, "provider_status", lambda: {"available": True, "provider": "molparser", "model_version": "molparser-test"})
        monkeypatch.setattr(vision_molparser, "recognize_molecule", lambda image: {
            "provider": "molparser", "model_version": "molparser-test", "smiles": "CCO", "esmiles": "CCO",
            "confidence": 0.91, "input_sha256": "0" * 64, "stub": False,
            "capabilities": {"single_molecule": True, "whole_reaction": False, "stub": False},
        })
        before2 = store.get_reaction(store.connect(data), rid)
        status, body, _ = _post(base, "/api/ocsr/image", {"image_base64": base64.b64encode(b"FAKE-PNG").decode()})
        assert status == 200, body
        payload = json.loads(body)
        assert payload["provider"] == "molparser"
        assert payload["result"]["smiles"] == "CCO" and payload["result"]["confidence"] == 0.91
        assert payload["capabilities"]["single_molecule"] is True
        after2 = store.get_reaction(store.connect(data), rid)
        assert after2["revision"] == before2["revision"] and after2["reviewed_payload"] == before2["reviewed_payload"]
    finally:
        _stop(server, thread)

def test_workbench_static_assets_source_document_and_loopback_guards(tmp_path):
    data, vault, rid, server, info, thread = _server(tmp_path)
    base = info["url"].rstrip("/")
    try:
        assert _request(base + "/static/workbench.css")[0] == 200
        status, body, _ = _request(base + "/static/js/app.js")
        assert status == 200 and b"getState" in body
        assert _request(base + "/static/%2e%2e/review.py")[0] == 404
        status, body, _ = _request(base + "/")
        html = body.decode("utf-8")
        assert 'id="ketcherFrame"' in html and 'id="btnConfirm"' in html and 'id="btnChemDrawNative"' in html
        assert 'type="module" src="/static/js/app.js"' in html
        assert "passcode" not in html and "unlockForm" not in html
        # The source PDF route only serves documents registered in this data dir.
        status, body, headers = _request(base + "/documents/p1-main-1")
        assert status == 200
        assert body.startswith(b"%PDF") and "pdf" in headers.get("Content-Type", "").lower()
        assert _request(base + "/documents/%2e%2e%2fsecret")[0] == 404
        # Method origin checks still guard every new write endpoint.
        assert _post(base, "/api/structure/preview", {"reaction_id": rid, "reaction_smiles": "C=C>>CC"}, origin=False)[0] == 403
        assert _post(base, "/api/reaction-structure", {"reaction_id": rid, "expected_revision": 0, "reaction_smiles": "C=C>>CC"}, origin="http://evil.example")[0] == 403
        assert _post(base, "/api/ocsr/image", {"image_base64": "AA=="}, origin=False)[0] == 403
    finally:
        _stop(server, thread)