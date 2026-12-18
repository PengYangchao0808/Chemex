from __future__ import annotations

import base64
import hashlib
import http.client
import json
import threading
from contextlib import contextmanager
from pathlib import Path

from chemex import editor, store, validate
from test_core import draft_for, make_pdf
from test_review_editor import _fake_legacy, _post, _request, _seed


@contextmanager
def _running_server(data, vault, tmp_path):
    server, info = editor.make_server(data, vault, port=0, legacy_dir=_fake_legacy(tmp_path / "fake_legacy"))
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    try:
        yield info
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


def _raw_http(port, method, path, *, headers=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=20)
    try:
        conn.request(method, path, body=body, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read(), dict(response.getheaders())
    finally:
        conn.close()


def _tree_digest(root):
    root = Path(root)
    return {str(path.relative_to(root)).replace("\\", "/"): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()}


def _db_rows(data):
    conn = store.connect(data)
    try:
        reactions = [tuple(row) for row in conn.execute("SELECT reaction_id, revision, review_status, machine_payload, reviewed_payload, flags, structure_hash, updated_at FROM reactions ORDER BY reaction_id")]
        reviews = [tuple(row) for row in conn.execute("SELECT review_id, reaction_id, base_revision, revision, decision, changes, reviewer, reviewed_at, source, request_id FROM reviews ORDER BY review_id")]
    finally:
        conn.close()
    return {"reactions": reactions, "reviews": reviews}


def _insert_doc(conn, doc_id, paper_id, doc_type, source_path, *, title="Fixture paper", doi="10.0/test"):
    conn.execute("INSERT INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_status,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                 (doc_id, paper_id, doi, title, doc_type, source_path, "0" * 64, "parsed", "2026-12-18T00:00:00Z"))


def _insert_reaction(conn, rid, paper_id, payload, *, status="draft", revision=0, reviewed_payload=None,
                     flags=(), doc_id=None):
    flag_list = list(flags)
    conn.execute("INSERT INTO reactions(reaction_id,paper_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                 (rid, paper_id, doc_id, json.dumps(payload, ensure_ascii=False, sort_keys=True),
                  json.dumps(reviewed_payload, ensure_ascii=False, sort_keys=True) if reviewed_payload is not None else None,
                  status, revision, payload.get("outcome") or "product", payload.get("yield_value"),
                  json.dumps(flag_list, ensure_ascii=False), (payload.get("structure") or {}).get("structure_hash"),
                  "2026-12-18T00:00:00Z"))


def _insert_review(conn, rid, *, base_revision, revision, decision="draft_edit", source="loopback-editor",
                   reviewer="obsidian-human", changes=None):
    conn.execute("INSERT INTO reviews(reaction_id,base_revision,revision,decision,changes,reviewer,reviewed_at,source,request_id) VALUES(?,?,?,?,?,?,?,?,?)",
                 (rid, base_revision, revision, decision, json.dumps(changes or {}, ensure_ascii=False), reviewer,
                  "2026-12-18T00:01:00Z", source, f"req-{rid}-{revision}-{source}"))


def _insert_evidence(conn, rid, doc_id, *, page=1, evidence_type="text", source_text="fixture quote",
                     crop_path=None, field_path="yield_raw"):
    cursor = conn.execute("INSERT INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                          (rid, doc_id, page, None, evidence_type, source_text, crop_path, field_path,
                           hashlib.sha256(f"{rid}-{source_text}".encode("utf-8")).hexdigest(), "2026-12-18T00:00:00Z"))
    return int(cursor.lastrowid)


def _payload(paper_id, *, title="Fixture reaction", tier=1, entry_label="fixture entry",
             yield_raw="78%", yield_value=78, outcome="product", status=None, flags=()):
    draft = draft_for(paper_id, f"{paper_id}-main-1", "fixture quote", smiles="C=C>>CC")
    draft["reaction_title"] = title; draft["tier"] = tier; draft["entry_label"] = entry_label
    draft["yield_raw"] = yield_raw; draft["yield_value"] = yield_value; draft["outcome"] = outcome
    if status is None:
        structure, _flags, _status = validate.validate_structure(draft["structure"])
        draft["structure"] = structure
    else:
        draft["structure"] = {"structure_status": status, "reaction_smiles": None, "products": [], "reactants": [],
                              "dipole_class": None, "dipolarophile_class": None, "formed_bonds": [], "broken_bonds": [],
                              "formed_ring_sizes": [], "target_carbocycle_sizes": [], "author_ring_description": None,
                              "ring_assignment": None}
    draft["flags"] = list(flags); draft.pop("evidence", None)
    return draft


def _make_dataset(tmp_path):
    data = tmp_path / "02_reactions"; vault = tmp_path / "03_obsidian_vault"; papers = tmp_path / "papers"
    for rel in ("W4401793206/paper.pdf", "W4401793206/si.pdf", "W2176528826/paper.pdf",
                "W2809666754/paper.pdf", "W3014483157/paper.pdf"):
        make_pdf(papers / rel, "fixture " + rel)
    crop_rel = "assets/crops/RXN-W440-A/crop.png"
    crop_bytes = b"\x89PNG\r\n\x1a\nW440-A-evidence-crop"
    crop_abs = data / crop_rel; crop_abs.parent.mkdir(parents=True, exist_ok=True); crop_abs.write_bytes(crop_bytes)
    conn = store.connect(data)
    try:
        _insert_doc(conn, "W4401793206-main-1", "W4401793206", "main", "papers/W4401793206/paper.pdf", title="W440 main title")
        _insert_doc(conn, "W4401793206-si-1", "W4401793206", "si", "papers/W4401793206/si.pdf", title="W440 si title")
        _insert_doc(conn, "W2176528826-main-1", "W2176528826", "main", "papers/W2176528826/paper.pdf", title="W217 main title")
        _insert_doc(conn, "W2809666754-main-1", "W2809666754", "main", "papers/W2809666754/paper.pdf", title="W280 main title")
        _insert_doc(conn, "W3014483157-main-1", "W3014483157", "main", "papers/W3014483157/paper.pdf", title="W301 main title")

        # W440: one untouched machine draft with two evidence rows, one machine template completion.
        machine_a = _payload("W4401793206", title="Machine draft entry", entry_label="A")
        _insert_reaction(conn, "RXN-W440-A", "W4401793206", machine_a, doc_id="W4401793206-main-1")
        ev_crop = _insert_evidence(conn, "RXN-W440-A", "W4401793206-main-1", page=2, source_text="A crop quote", crop_path=crop_rel, field_path="yield_raw")
        ev_nocrop = _insert_evidence(conn, "RXN-W440-A", "W4401793206-main-1", page=3, source_text="A plain quote", crop_path=None, field_path="notes")
        machine_b = _payload("W4401793206", title="Machine completed entry", entry_label="B", yield_raw="78%", yield_value=78)
        reviewed_b = _payload("W4401793206", title="Machine completed entry", entry_label="B", yield_raw="82%", yield_value=82, flags=["RING_ASSIGNMENT_AUTO_DERIVED"])
        _insert_reaction(conn, "RXN-W440-B", "W4401793206", machine_b, reviewed_payload=reviewed_b, revision=1,
                         flags=["RING_ASSIGNMENT_AUTO_DERIVED"], doc_id="W4401793206-main-1")
        _insert_review(conn, "RXN-W440-B", base_revision=0, revision=1, decision="draft_edit",
                       source="w440-structure-completion", reviewer="chemex-rdkit-retro-template")
        _insert_evidence(conn, "RXN-W440-B", "W4401793206-si-1", page=1, source_text="B si quote", field_path="yield_raw")

        # W217: human draft, human confirmed, needs_fix, rejected and needs_review states.
        human_a = _payload("W2176528826", title="Human draft entry", flags=["ENTRY_TEMP_TIME_NOT_RESOLVED"])
        _insert_reaction(conn, "RXN-W217-A", "W2176528826", human_a, reviewed_payload=human_a, revision=1,
                         flags=["ENTRY_TEMP_TIME_NOT_RESOLVED"], doc_id="W2176528826-main-1")
        _insert_review(conn, "RXN-W217-A", base_revision=0, revision=1, decision="draft_edit")
        _insert_evidence(conn, "RXN-W217-A", "W2176528826-main-1", page=1, source_text="W217-A quote", field_path="notes")
        human_b_machine = _payload("W2176528826", title="Human confirmed entry", yield_raw="78%", yield_value=78)
        human_b = _payload("W2176528826", title="Human confirmed entry", yield_raw="80%", yield_value=80)
        _insert_reaction(conn, "RXN-W217-B", "W2176528826", human_b_machine, reviewed_payload=human_b, status="human_confirmed",
                         revision=2, doc_id="W2176528826-main-1")
        _insert_review(conn, "RXN-W217-B", base_revision=0, revision=1, decision="draft_edit")
        _insert_review(conn, "RXN-W217-B", base_revision=1, revision=2, decision="confirm")
        _insert_evidence(conn, "RXN-W217-B", "W2176528826-main-1", page=1, source_text="W217-B quote", field_path="yield_raw")
        missing_c = _payload("W2176528826", title="Needs fix entry", status="unresolved", yield_raw="", yield_value=None,
                             outcome="not_reported", flags=["STRUCTURE_INCOMPLETE", "STRUCTURE_UNRESOLVED_NO_SMILES"])
        _insert_reaction(conn, "RXN-W217-C", "W2176528826", missing_c, reviewed_payload=missing_c, status="needs_fix", revision=1,
                         flags=["STRUCTURE_INCOMPLETE", "STRUCTURE_UNRESOLVED_NO_SMILES"], doc_id="W2176528826-main-1")
        _insert_review(conn, "RXN-W217-C", base_revision=0, revision=1, decision="needs_fix")
        rejected_d = _payload("W2176528826", title="Rejected entry")
        _insert_reaction(conn, "RXN-W217-D", "W2176528826", rejected_d, reviewed_payload=rejected_d, status="rejected", revision=1,
                         doc_id="W2176528826-main-1")
        _insert_review(conn, "RXN-W217-D", base_revision=0, revision=1, decision="reject")
        review_e = _payload("W2176528826", title="Needs review entry", status="invalid", flags=["STRUCTURE_INVALID"])
        _insert_reaction(conn, "RXN-W217-E", "W2176528826", review_e, reviewed_payload=review_e, status="needs_review", revision=2,
                         flags=["STRUCTURE_INVALID"], doc_id="W2176528826-main-1")
        _insert_review(conn, "RXN-W217-E", base_revision=0, revision=1, decision="draft_edit")
        _insert_review(conn, "RXN-W217-E", base_revision=1, revision=2, decision="reextract")
        _insert_evidence(conn, "RXN-W217-E", "W2176528826-main-1", page=1, source_text="W217-E quote 1", field_path="notes")
        _insert_evidence(conn, "RXN-W217-E", "W2176528826-main-1", page=2, source_text="W217-E quote 2", field_path="notes")

        # W280: unresolved machine draft. W301: clean machine draft.
        missing_280 = _payload("W2809666754", title="Unresolved machine entry", status="unresolved", yield_raw="", yield_value=None,
                               outcome="not_reported", flags=["STRUCTURE_INCOMPLETE", "STRUCTURE_UNRESOLVED_NO_SMILES"])
        _insert_reaction(conn, "RXN-W280-A", "W2809666754", missing_280, doc_id="W2809666754-main-1",
                         flags=["STRUCTURE_INCOMPLETE", "STRUCTURE_UNRESOLVED_NO_SMILES"])
        _insert_evidence(conn, "RXN-W280-A", "W2809666754-main-1", page=1, source_text="W280 quote", field_path="yield_raw")
        clean_301 = _payload("W3014483157", title="Clean machine entry")
        _insert_reaction(conn, "RXN-W301-A", "W3014483157", clean_301, doc_id="W3014483157-main-1")
        conn.commit()
    finally:
        conn.close()
    return {"data": data, "vault": vault, "papers": papers, "crop_rel": crop_rel, "crop_bytes": crop_bytes,
            "crop_abs": crop_abs, "ev_crop": ev_crop, "ev_nocrop": ev_nocrop}


def test_documents_range_200_206_416_and_head(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    doc_id = sources[0]["doc_id"]; pdf_path = tmp_path / "papers" / "p1" / "paper.pdf"
    pdf_bytes = pdf_path.read_bytes(); size = len(pdf_bytes); mtime = pdf_path.stat().st_mtime_ns
    db_before = _db_rows(data); papers_before = _tree_digest(tmp_path / "papers")
    assert size > 120 and pdf_bytes.startswith(b"%PDF")
    with _running_server(data, vault, tmp_path) as info:
        base = info["url"].rstrip("/"); port = info["port"]; url = f"{base}/documents/{doc_id}"
        # Full GET: 200 + Accept-Ranges + existing attachment/security headers.
        status, body, headers = _request(url)
        assert status == 200 and body == pdf_bytes
        assert headers.get("Accept-Ranges") == "bytes" and headers.get("Content-Length") == str(size)
        assert headers.get("Content-Type") == "application/pdf" and "inline" in headers.get("Content-Disposition", "")
        assert headers.get("Cache-Control") == "no-store" and headers.get("X-Content-Type-Options") == "nosniff" and headers.get("Referrer-Policy") == "no-referrer"
        assert "Content-Range" not in headers
        # Legal single ranges -> 206 with exact bytes and Content-Range/Content-Length.
        status, body, headers = _request(url, headers={"Range": "bytes=0-9"})
        assert status == 206 and body == pdf_bytes[:10]
        assert headers.get("Content-Range") == f"bytes 0-9/{size}" and headers.get("Content-Length") == "10" and headers.get("Accept-Ranges") == "bytes"
        status, body, headers = _request(url, headers={"Range": "bytes=10-"})
        assert status == 206 and body == pdf_bytes[10:]
        assert headers.get("Content-Range") == f"bytes 10-{size - 1}/{size}" and headers.get("Content-Length") == str(size - 10)
        status, body, headers = _request(url, headers={"Range": "bytes=-25"})
        assert status == 206 and body == pdf_bytes[-25:]
        assert headers.get("Content-Range") == f"bytes {size - 25}-{size - 1}/{size}" and headers.get("Content-Length") == "25"
        status, body, headers = _request(url, headers={"Range": "bytes=0-0"})
        assert status == 206 and body == pdf_bytes[:1] and headers.get("Content-Range") == f"bytes 0-0/{size}"
        # End past EOF is clamped per RFC 7233; suffix longer than the file yields the whole file.
        for header in (f"bytes=0-{size + 500}", f"bytes=-{size + 500}"):
            status, body, headers = _request(url, headers={"Range": header})
            assert status == 206 and body == pdf_bytes, header
            assert headers.get("Content-Range") == f"bytes 0-{size - 1}/{size}" and headers.get("Content-Length") == str(size), header
        # Illegal / unsatisfiable single ranges -> 416 with bytes */size and no file bytes.
        for header in (f"bytes={size}-", f"bytes={size + 10}-", "bytes=50-10", "bytes=abc", "bytes=0-1,4-5",
                       "bytes=-0", "bytes=-", "items=0-1", "bytes=0", "bytes=--5"):
            status, body, headers = _request(url, headers={"Range": header})
            assert status == 416, (header, status, body)
            assert headers.get("Content-Range") == f"bytes */{size}", (header, headers)
            assert headers.get("Content-Length") == str(len(body)) and pdf_bytes[:40] not in body
            assert headers.get("Accept-Ranges") == "bytes" and headers.get("Cache-Control") == "no-store"
        # HEAD: same headers/status as GET, never any body.
        status, body, headers = _raw_http(port, "HEAD", f"/documents/{doc_id}")
        assert status == 200 and body == b"" and headers.get("Content-Length") == str(size) and headers.get("Accept-Ranges") == "bytes"
        assert headers.get("Content-Type") == "application/pdf" and headers.get("X-Content-Type-Options") == "nosniff"
        status, body, headers = _raw_http(port, "HEAD", f"/documents/{doc_id}", headers={"Range": "bytes=0-9"})
        assert status == 206 and body == b"" and headers.get("Content-Range") == f"bytes 0-9/{size}" and headers.get("Content-Length") == "10"
        status, body, headers = _raw_http(port, "HEAD", f"/documents/{doc_id}", headers={"Range": f"bytes={size}-"})
        assert status == 416 and body == b"" and headers.get("Content-Range") == f"bytes */{size}"
    assert pdf_path.read_bytes() == pdf_bytes and pdf_path.stat().st_mtime_ns == mtime
    assert _tree_digest(tmp_path / "papers") == papers_before
    assert _db_rows(data) == db_before


def test_documents_reject_unregistered_traversal_and_non_pdf(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    doc_id = sources[0]["doc_id"]; pdf_path = tmp_path / "papers" / "p1" / "paper.pdf"
    pdf_bytes = pdf_path.read_bytes()
    outside = tmp_path.parent / f"{tmp_path.name}-outside-secret.pdf"
    outside_bytes = b"%PDF-1.4 TOP-SECRET-OUTSIDE"
    outside.write_bytes(outside_bytes)
    notes = tmp_path / "papers" / "p1" / "notes.txt"; notes.write_bytes(b"not a pdf")
    db_before = _db_rows(data)
    try:
        conn = store.connect(data)
        try:
            _insert_doc(conn, "evil-relative", "p1", "main", f"../{outside.name}")
            _insert_doc(conn, "evil-absolute", "p1", "main", str(outside.resolve()))
            _insert_doc(conn, "evil-txt", "p1", "main", "papers/p1/notes.txt")
            _insert_doc(conn, "evil-missing", "p1", "main", "papers/p1/missing.pdf")
            _insert_doc(conn, "evil-dir", "p1", "main", "papers/p1")
            _insert_doc(conn, "evil-traversal", "p1", "main", "../../" + outside.name)
            conn.commit()
        finally:
            conn.close()
        with _running_server(data, vault, tmp_path) as info:
            base = info["url"].rstrip("/"); port = info["port"]
            for name in ("evil-relative", "evil-absolute", "evil-txt", "evil-missing", "evil-dir", "evil-traversal"):
                status, body, _headers = _request(f"{base}/documents/{name}")
                assert status == 404 and body == b"document not found", (name, status, body)
                assert outside_bytes[:20] not in body and b"not a pdf" not in body
                status, body, _headers = _raw_http(port, "HEAD", f"/documents/{name}")
                assert status == 404 and body == b""
            for raw_path in ("/documents/unknown-doc", "/documents/..%2f..%2f" + outside.name,
                             f"/documents/%2e%2e%2f{outside.name}", "/documents/%2e%2e%2fsecret",
                             "/documents/../" + outside.name, "/documents/%2e%2e", "/documents/",
                             "/documents/" + doc_id + "%00.pdf"):
                status, body, _headers = _raw_http(port, "GET", raw_path)
                assert status == 404, (raw_path, status, body)
                assert outside_bytes[:20] not in body
            status, body, _headers = _request(f"{base}/documents/{doc_id}")
            assert status == 200 and body == pdf_bytes
            # Host guard applies to the document route and to HEAD as well.
            status, body, _headers = _raw_http(port, "GET", f"/documents/{doc_id}", headers={"Host": "evil.example"})
            assert status == 403 and pdf_bytes[:20] not in body
            status, body, _headers = _raw_http(port, "HEAD", f"/documents/{doc_id}", headers={"Host": "evil.example"})
            assert status == 403 and body == b""
            status, body, _headers = _raw_http(port, "GET", f"/documents/{doc_id}", headers={"Host": f"127.0.0.1:{port + 1}"})
            assert status == 403
            status, body, _headers = _raw_http(port, "GET", f"/documents/{doc_id}", headers={"Host": f"localhost:{port}"})
            assert status == 200 and body == pdf_bytes
        assert pdf_path.read_bytes() == pdf_bytes
        assert _db_rows(data) == db_before
    finally:
        outside.unlink(missing_ok=True)


def test_evidence_crop_serves_png_and_blocks_traversal(tmp_path):
    fx = _make_dataset(tmp_path); data = fx["data"]
    secret = tmp_path / "secret.png"; secret_bytes = b"\x89PNG\r\n\x1a\nTOP-SECRET-OUTSIDE"; secret.write_bytes(secret_bytes)
    inside_txt = data / "assets" / "note.txt"; inside_txt.parent.mkdir(parents=True, exist_ok=True); inside_txt.write_bytes(b"not an image")
    conn = store.connect(data)
    try:
        traversal_id = _insert_evidence(conn, "RXN-W440-A", "W4401793206-main-1", page=9, source_text="traversal relative", crop_path="../secret.png", field_path="trav1")
        absolute_id = _insert_evidence(conn, "RXN-W440-A", "W4401793206-main-1", page=10, source_text="traversal absolute", crop_path=str(secret.resolve()), field_path="trav2")
        nonpng_id = _insert_evidence(conn, "RXN-W440-A", "W4401793206-main-1", page=11, source_text="non png", crop_path="assets/note.txt", field_path="trav3")
        missing_id = _insert_evidence(conn, "RXN-W440-A", "W4401793206-main-1", page=12, source_text="missing png", crop_path="assets/crops/missing.png", field_path="trav4")
        empty_id = _insert_evidence(conn, "RXN-W440-A", "W4401793206-main-1", page=13, source_text="empty path", crop_path=None, field_path="trav5")
        conn.commit()
    finally:
        conn.close()
    db_before = _db_rows(data); files_before = {p: p.stat().st_mtime_ns for p in (fx["crop_abs"], secret)}
    with _running_server(data, fx["vault"], tmp_path) as info:
        base = info["url"].rstrip("/")
        status, body, headers = _request(f"{base}/api/evidence/{fx['ev_crop']}/crop")
        assert status == 200 and body == fx["crop_bytes"]
        assert headers.get("Content-Type") == "image/png" and headers.get("Content-Length") == str(len(fx["crop_bytes"]))
        assert headers.get("Cache-Control") == "no-store" and headers.get("X-Content-Type-Options") == "nosniff" and headers.get("Referrer-Policy") == "no-referrer"
        for eid in (fx["ev_nocrop"], traversal_id, absolute_id, nonpng_id, missing_id, empty_id, 999999, 0):
            status, body, headers = _request(f"{base}/api/evidence/{eid}/crop")
            assert status == 404, (eid, status, body)
            assert body == b"crop not found" and secret_bytes not in body and b"not an image" not in body
        assert _request(f"{base}/api/evidence/not-an-int/crop")[0] == 404
        assert _request(f"{base}/api/evidence/-1/crop")[0] == 404
        assert _request(f"{base}/api/evidence/{fx['ev_crop']}/crop/extra")[0] == 404
    assert fx["crop_abs"].read_bytes() == fx["crop_bytes"] and {p: p.stat().st_mtime_ns for p in (fx["crop_abs"], secret)} == files_before
    assert _db_rows(data) == db_before


def test_workbench_aggregation_filters_states_and_papers(tmp_path):
    fx = _make_dataset(tmp_path); data = fx["data"]
    db_before = _db_rows(data)
    with _running_server(data, fx["vault"], tmp_path) as info:
        base = info["url"].rstrip("/")
        # /health keeps identity/auth and advertises additive v2 features.
        status, body, _ = _request(f"{base}/health")
        health = json.loads(body)
        assert status == 200 and health["ok"] is True and health["service"] == "chemex-editor" and health["auth"] == "loopback-only"
        assert health["version"] and {"document-range", "workbench-v2", "evidence-crop", "smiles-validate", "structure-preview", "structure-save", "generic-ocsr"} <= set(health["features"])
        status, body, _ = _request(f"{base}/api/workbench")
        assert status == 200
        payload = json.loads(body)
        assert set(payload) == {"count", "total", "papers", "paper", "status", "status_counts", "reactions"}
        assert payload["count"] == 9 and payload["total"] == 9 and payload["paper"] == "" and payload["status"] == "all"
        assert payload["status_counts"] == {"all": 9, "pending": 7, "flagged": 5, "missing": 3, "confirmed": 1}
        assert payload["papers"] == [
            {"paper_id": "W2176528826", "short": "W217", "count": 5},
            {"paper_id": "W4401793206", "short": "W440", "count": 2},
            {"paper_id": "W2809666754", "short": "W280", "count": 1},
            {"paper_id": "W3014483157", "short": "W301", "count": 1},
        ]
        items = payload["reactions"]
        assert [item["reaction_id"] for item in items] == ["RXN-W217-A", "RXN-W217-B", "RXN-W217-C", "RXN-W217-D", "RXN-W217-E", "RXN-W280-A", "RXN-W301-A", "RXN-W440-A", "RXN-W440-B"]
        legacy_keys = {"reaction_id", "paper_id", "revision", "review_status", "tier", "entry_label", "reaction_title", "yield_raw", "outcome", "structure_status", "updated_at"}
        new_keys = {"flags", "flag_count", "has_flag", "structure_missing", "evidence_count", "state_kind", "state_label", "paper_short"}
        for item in items:
            assert legacy_keys | new_keys <= set(item), item
            assert isinstance(item["flags"], list) and item["flag_count"] == len(item["flags"]) and item["has_flag"] is bool(item["flags"])
            assert isinstance(item["structure_missing"], bool) and isinstance(item["evidence_count"], int)
        by_id = {item["reaction_id"]: item for item in items}
        expected_states = {
            "RXN-W217-A": ("human_draft", "人工草稿 rev1 (未人审)"),
            "RXN-W217-B": ("human_confirmed", "已人工确认"),
            "RXN-W217-C": ("needs_fix", "需修正"),
            "RXN-W217-D": ("rejected", "已排除"),
            "RXN-W217-E": ("needs_review", "待复核"),
            "RXN-W280-A": ("machine_draft", "机器草稿"),
            "RXN-W301-A": ("machine_draft", "机器草稿"),
            "RXN-W440-A": ("machine_draft", "机器草稿"),
            "RXN-W440-B": ("machine_edit", "机器模板补全 rev1 (未人审)"),
        }
        for rid, (kind, label) in expected_states.items():
            assert (by_id[rid]["state_kind"], by_id[rid]["state_label"]) == (kind, label), rid
        b = by_id["RXN-W440-B"]
        assert b["flags"] == ["RING_ASSIGNMENT_AUTO_DERIVED"] and b["flag_count"] == 1 and b["has_flag"] is True and b["structure_missing"] is False and b["evidence_count"] == 1 and b["paper_short"] == "W440" and b["revision"] == 1 and b["structure_status"] == "valid"
        assert by_id["RXN-W440-A"]["evidence_count"] == 2 and by_id["RXN-W440-A"]["has_flag"] is False and by_id["RXN-W440-A"]["structure_missing"] is False
        assert by_id["RXN-W217-B"]["evidence_count"] == 1 and by_id["RXN-W217-B"]["has_flag"] is False and by_id["RXN-W217-B"]["structure_missing"] is False
        assert by_id["RXN-W217-C"]["structure_missing"] is True and by_id["RXN-W217-C"]["evidence_count"] == 0 and by_id["RXN-W217-C"]["structure_status"] == "unresolved"
        assert by_id["RXN-W217-D"]["structure_missing"] is False and by_id["RXN-W217-D"]["has_flag"] is False
        assert by_id["RXN-W217-E"]["structure_missing"] is True and by_id["RXN-W217-E"]["evidence_count"] == 2 and by_id["RXN-W217-E"]["structure_status"] == "invalid" and by_id["RXN-W217-E"]["flag_count"] == 1
        assert by_id["RXN-W280-A"]["structure_missing"] is True and by_id["RXN-W280-A"]["flag_count"] == 2 and by_id["RXN-W280-A"]["evidence_count"] == 1
        assert by_id["RXN-W301-A"]["structure_missing"] is False and by_id["RXN-W301-A"]["has_flag"] is False and by_id["RXN-W301-A"]["evidence_count"] == 0

        def get(query):
            status, body, _ = _request(f"{base}/api/workbench?{query}")
            assert status == 200, (query, status, body)
            return json.loads(body)

        flagged = get("status=flagged")
        assert flagged["status"] == "flagged" and flagged["count"] == 5 and flagged["total"] == 9
        assert [i["reaction_id"] for i in flagged["reactions"]] == ["RXN-W217-A", "RXN-W217-C", "RXN-W217-E", "RXN-W280-A", "RXN-W440-B"]
        assert all(i["has_flag"] for i in flagged["reactions"])
        assert flagged["status_counts"] == {"all": 9, "pending": 7, "flagged": 5, "missing": 3, "confirmed": 1}
        pending = get("status=pending")
        assert pending["count"] == 7 and [i["reaction_id"] for i in pending["reactions"]] == ["RXN-W217-A", "RXN-W217-C", "RXN-W217-E", "RXN-W280-A", "RXN-W301-A", "RXN-W440-A", "RXN-W440-B"]
        assert all(i["review_status"] in {"draft", "needs_review", "needs_fix"} for i in pending["reactions"])
        missing = get("status=missing")
        assert missing["count"] == 3 and [i["reaction_id"] for i in missing["reactions"]] == ["RXN-W217-C", "RXN-W217-E", "RXN-W280-A"]
        assert all(i["structure_missing"] for i in missing["reactions"])
        confirmed = get("status=confirmed")
        assert confirmed["count"] == 1 and [i["reaction_id"] for i in confirmed["reactions"]] == ["RXN-W217-B"] and all(i["review_status"] == "human_confirmed" for i in confirmed["reactions"])

        for paper in ("W440", "W4401793206", "w440"):
            scoped = get(f"paper={paper}")
            assert scoped["paper"] == "W4401793206" and scoped["count"] == 2 and scoped["total"] == 2, paper
            assert [i["reaction_id"] for i in scoped["reactions"]] == ["RXN-W440-A", "RXN-W440-B"]
            assert scoped["status_counts"] == {"all": 2, "pending": 2, "flagged": 1, "missing": 0, "confirmed": 0}, paper
            assert scoped["papers"] == payload["papers"]
        scoped_flag = get("paper=W440&status=flagged")
        assert scoped_flag["count"] == 1 and scoped_flag["total"] == 2 and [i["reaction_id"] for i in scoped_flag["reactions"]] == ["RXN-W440-B"]
        assert scoped_flag["status_counts"] == {"all": 2, "pending": 2, "flagged": 1, "missing": 0, "confirmed": 0}
        w217 = get("paper=W217")
        assert w217["paper"] == "W2176528826" and w217["count"] == 5 and w217["total"] == 5
        assert w217["status_counts"] == {"all": 5, "pending": 3, "flagged": 3, "missing": 2, "confirmed": 1}
        w217_confirm = get("paper=W217&status=confirmed")
        assert w217_confirm["count"] == 1 and w217_confirm["total"] == 5 and [i["reaction_id"] for i in w217_confirm["reactions"]] == ["RXN-W217-B"]
        w217_missing = get("paper=W217&status=missing")
        assert w217_missing["count"] == 2 and w217_missing["total"] == 5 and [i["reaction_id"] for i in w217_missing["reactions"]] == ["RXN-W217-C", "RXN-W217-E"]
        w280 = get("paper=W280")
        assert w280["paper"] == "W2809666754" and w280["count"] == 1 and w280["total"] == 1
        assert w280["status_counts"] == {"all": 1, "pending": 1, "flagged": 1, "missing": 1, "confirmed": 0}
        w301 = get("paper=W301")
        assert w301["paper"] == "W3014483157" and w301["count"] == 1 and w301["total"] == 1
        assert w301["status_counts"] == {"all": 1, "pending": 1, "flagged": 0, "missing": 0, "confirmed": 0}
        empty = get("paper=W999")
        assert empty["paper"] == "W999" and empty["count"] == 0 and empty["total"] == 0 and empty["reactions"] == []
        assert empty["status_counts"] == {"all": 0, "pending": 0, "flagged": 0, "missing": 0, "confirmed": 0}
        assert empty["papers"] == payload["papers"]
        bogus = get("status=bogus")
        assert bogus["status"] == "bogus" and bogus["count"] == 0 and bogus["total"] == 9 and bogus["reactions"] == []
        assert bogus["status_counts"] == payload["status_counts"]
    assert _db_rows(data) == db_before


def test_reaction_detail_v2_fields_documents_crops_and_state(tmp_path):
    fx = _make_dataset(tmp_path); data = fx["data"]
    db_before = _db_rows(data)
    with _running_server(data, fx["vault"], tmp_path) as info:
        base = info["url"].rstrip("/")

        def detail(rid):
            status, body, _ = _request(f"{base}/api/reaction?rxn={rid}")
            assert status == 200, (rid, status, body)
            return json.loads(body)

        b = detail("RXN-W440-B")
        assert b["reaction_id"] == "RXN-W440-B" and b["revision"] == 1 and b["review_status"] == "draft"
        assert b["reviewed"] is True and b["review_count"] == 1 and b["last_review"]["decision"] == "draft_edit" and b["last_review"]["source"] == "w440-structure-completion"
        assert b["payload"]["yield_value"] == 82 and b["machine_payload"]["yield_value"] == 78
        assert b["flags"] == ["RING_ASSIGNMENT_AUTO_DERIVED"] and b["flag_count"] == 1 and b["structure_status"] == "valid"
        assert b["paper_short"] == "W440" and b["state_kind"] == "machine_edit" and b["state_label"] == "机器模板补全 rev1 (未人审)"
        assert b["structure_image"].startswith("data:image/svg+xml;base64,")
        assert b"<svg" in base64.b64decode(b["structure_image"].split(",", 1)[1])
        assert b["documents"] == [
            {"doc_id": "W4401793206-main-1", "doc_type": "main", "source_url": "/documents/W4401793206-main-1", "filename": "paper.pdf", "title": "W440 main title"},
            {"doc_id": "W4401793206-si-1", "doc_type": "si", "source_url": "/documents/W4401793206-si-1", "filename": "si.pdf", "title": "W440 si title"},
        ]
        assert len(b["evidence"]) == 1
        ev = b["evidence"][0]
        assert ev["crop_url"] is None and "image" not in ev and ev["doc_type"] == "si"
        assert ev["source_url"] == "/documents/W4401793206-si-1?page=1" and len(ev["quote_hash"]) == 16

        a = detail("RXN-W440-A")
        assert a["revision"] == 0 and a["reviewed"] is False and a["last_review"] is None
        assert a["flags"] == [] and a["flag_count"] == 0 and a["paper_short"] == "W440"
        assert a["state_kind"] == "machine_draft" and a["state_label"] == "机器草稿" and a["structure_status"] == "valid"
        assert a["structure_image"].startswith("data:image/svg+xml;base64,")
        assert [doc["doc_id"] for doc in a["documents"]] == ["W4401793206-main-1", "W4401793206-si-1"]
        assert len(a["evidence"]) == 2
        crop_ev = next(item for item in a["evidence"] if item["evidence_id"] == fx["ev_crop"])
        plain_ev = next(item for item in a["evidence"] if item["evidence_id"] == fx["ev_nocrop"])
        assert crop_ev["crop_url"] == f"/api/evidence/{fx['ev_crop']}/crop"
        assert crop_ev["image"] == "data:image/png;base64," + base64.b64encode(fx["crop_bytes"]).decode("ascii")
        assert crop_ev["source_url"] == "/documents/W4401793206-main-1?page=2" and crop_ev["doc_type"] == "main"
        assert plain_ev["crop_url"] is None and "image" not in plain_ev
        status, body, headers = _request(base + crop_ev["crop_url"])
        assert status == 200 and body == fx["crop_bytes"] and headers.get("Content-Type") == "image/png"

        confirmed = detail("RXN-W217-B")
        assert confirmed["state_kind"] == "human_confirmed" and confirmed["state_label"] == "已人工确认"
        assert confirmed["review_count"] == 2 and confirmed["last_review"]["decision"] == "confirm" and confirmed["last_review"]["source"] == "loopback-editor"
        assert confirmed["flags"] == [] and confirmed["flag_count"] == 0 and confirmed["payload"]["yield_value"] == 80 and confirmed["machine_payload"]["yield_value"] == 78
        assert confirmed["documents"] == [{"doc_id": "W2176528826-main-1", "doc_type": "main", "source_url": "/documents/W2176528826-main-1", "filename": "paper.pdf", "title": "W217 main title"}]
        assert confirmed["evidence"][0]["crop_url"] is None and "image" not in confirmed["evidence"][0]

        needs_fix = detail("RXN-W217-C")
        assert needs_fix["state_kind"] == "needs_fix" and needs_fix["state_label"] == "需修正"
        assert needs_fix["structure_status"] == "unresolved" and needs_fix["structure_image"] is None and needs_fix["evidence"] == []
        assert needs_fix["flags"] == ["STRUCTURE_INCOMPLETE", "STRUCTURE_UNRESOLVED_NO_SMILES"] and needs_fix["flag_count"] == 2
        needs_review = detail("RXN-W217-E")
        assert needs_review["state_kind"] == "needs_review" and needs_review["state_label"] == "待复核"
        assert needs_review["structure_status"] == "invalid" and needs_review["structure_image"] is None
        assert len(needs_review["evidence"]) == 2 and all(item["crop_url"] is None and "image" not in item for item in needs_review["evidence"])
        rejected = detail("RXN-W217-D")
        assert rejected["state_kind"] == "rejected" and rejected["state_label"] == "已排除"
        assert _request(f"{base}/api/reaction?rxn=RXN-UNKNOWN")[0] == 404
    assert _db_rows(data) == db_before


def test_smiles_validate_valid_single_and_reaction_are_readonly(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    with _running_server(data, vault, tmp_path) as info:
        base = info["url"].rstrip("/")
        before = _tree_digest(data)
        status, body, headers = _post(base, "/api/smiles/validate", {"smiles": "OCC"})
        assert status == 200 and "application/json" in headers.get("Content-Type", "")
        payload = json.loads(body)
        assert payload["ok"] is True and payload["valid"] is True and payload["is_reaction"] is False
        assert payload["canonical_smiles"] == "CCO"
        assert "<svg" in payload["svg"] and "MolDraw2DSVG" not in payload["svg"]
        assert isinstance(payload["message"], str) and payload["message"]
        assert "error" not in payload and "Traceback" not in body.decode("utf-8")
        assert "partial" not in payload

        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "C[C@H](N)C(=O)O"})
        payload = json.loads(body)
        assert status == 200 and payload["valid"] is True and payload["is_reaction"] is False and payload["canonical_smiles"] == "C[C@H](N)C(=O)O" and "<svg" in payload["svg"]
        assert "partial" not in payload

        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "OCC>>CCO"})
        payload = json.loads(body)
        assert status == 200 and payload["ok"] is True and payload["valid"] is True and payload["is_reaction"] is True
        assert payload["canonical_smiles"] == "CCO>>CCO" and "<svg" in payload["svg"] and payload["message"]
        assert "partial" not in payload
        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "C=C>>CC"})
        payload = json.loads(body)
        assert status == 200 and payload["valid"] is True and payload["is_reaction"] is True and payload["canonical_smiles"] == "C=C>>CC" and "<svg" in payload["svg"]
        assert "partial" not in payload
        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "CC.OCC>>CCO"})
        payload = json.loads(body)
        assert status == 200 and payload["valid"] is True and payload["is_reaction"] is True and payload["canonical_smiles"] == "CC.CCO>>CCO" and "<svg" in payload["svg"]
        assert "partial" not in payload
        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "  CCO \n"})
        payload = json.loads(body)
        assert status == 200 and payload["valid"] is True and payload["canonical_smiles"] == "CCO"
        # One-sided reaction SMILES (ChemLasso single-molecule paste into an unresolved card):
        # exactly one side empty, the present side valid and rendered; partial: true.
        partial_cases = (
            (">>CC", ">>CC", "产物"), (">>OCC", ">>CCO", "产物"),
            ("CC>>", "CC>>", "底物"), ("OCC>>", "CCO>>", "底物"),
            (">>CC.OCC", ">>CC.CCO", "产物"), ("C=C>>", "C=C>>", "底物"),
            ("CC.OCC>>", "CC.CCO>>", "底物"), (" >>CCO ", ">>CCO", "产物"),
        )
        for raw, expected, side in partial_cases:
            status, body, _ = _post(base, "/api/smiles/validate", {"smiles": raw})
            payload = json.loads(body)
            assert status == 200, (raw, status, body)
            assert payload["ok"] is True and payload["valid"] is True and payload["is_reaction"] is True and payload["partial"] is True, (raw, payload)
            assert payload["canonical_smiles"] == expected, (raw, payload)
            assert "<svg" in payload["svg"] and payload["message"].startswith("SMILES 合法（单边部分结构"), (raw, payload)
            assert side in payload["message"], (raw, payload)
            assert "error" not in payload and "Traceback" not in body.decode("utf-8")
        assert _tree_digest(data) == before


def test_smiles_validate_invalid_is_clear_200_and_never_writes(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    with _running_server(data, vault, tmp_path) as info:
        base = info["url"].rstrip("/"); port = info["port"]
        before = _tree_digest(data)
        # CCO>> and >>CC are valid one-sided partial reactions now, not invalid cases.
        invalid_cases = ["", "   ", None, 123, ["CCO"], {"a": 1}, "not_a_smiles", "C1CC",
                         ">>", "  >>  ", ">>>", ">>>>CC", "CCO.>>", ">>.CC", "CCO.>>CC",
                         ">CC", "CC>", ">>CC>>", "CCO>>CC>>CC", "CCO>O>CC", "CCO>CC",
                         "C" * 5000, "CCO CC"]
        for case in invalid_cases:
            status, body, _ = _post(base, "/api/smiles/validate", {"smiles": case})
            payload = json.loads(body)
            assert status == 200, (case, status, body)
            assert payload["ok"] is False and payload["valid"] is False and payload["code"] == "INVALID_SMILES", (case, payload)
            assert isinstance(payload["error"], str) and payload["error"].strip(), (case, payload)
            text = body.decode("utf-8")
            for leak in ("Traceback (most recent call last)", "File \"", "rdkit.Chem", "RDKit ERROR"):
                assert leak not in text, (case, leak, text)
            assert "canonical_smiles" not in payload and "svg" not in payload
        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "C" * 5000})
        assert status == 200 and "过长" in json.loads(body)["error"]
        # Both sides empty remains an explicit clear error, never a valid partial reaction.
        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": ">>"})
        assert status == 200 and json.loads(body) == {"ok": False, "valid": False, "error": "反应 SMILES 的底物侧与产物侧不能同时为空", "code": "INVALID_SMILES"}
        status, body, _ = _post(base, "/api/smiles/validate", {})
        assert status == 200 and json.loads(body)["code"] == "INVALID_SMILES"
        # Malformed JSON / non-object JSON still yield 400, never a traceback.
        for raw in (b"{\"smiles\": ", b"[\"CCO\"]", b"[]", b"not json"):
            status, body, _ = _raw_http(port, "POST", "/api/smiles/validate", headers={"Origin": base, "Content-Type": "application/json"}, body=raw)
            assert status == 400, (raw, status, body)
            assert b"Traceback" not in body and b"File \"" not in body
        # Same Origin / loopback Host protections as every other POST.
        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "CCO"}, origin=False)
        assert status == 403 and b"same-origin required" in body
        status, body, _ = _post(base, "/api/smiles/validate", {"smiles": "CCO"}, origin="http://evil.example")
        assert status == 403
        raw = json.dumps({"smiles": "CCO"}).encode("utf-8")
        status, body, _ = _raw_http(port, "POST", "/api/smiles/validate", headers={"Host": "evil.example", "Origin": base, "Content-Type": "application/json"}, body=raw)
        assert status == 403, body
        status, body, _ = _raw_http(port, "POST", "/api/smiles/validate", headers={"Host": f"127.0.0.1:{port + 1}", "Origin": base, "Content-Type": "application/json"}, body=raw)
        assert status == 403, body
        assert _tree_digest(data) == before
