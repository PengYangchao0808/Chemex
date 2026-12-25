from __future__ import annotations

import json
import re
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chemex import autostart, chem, editor, legacy, review, store
from test_core import draft_for, make_pdf

QUOTE = "Intramolecular nitrone cycloaddition gave product in 78% yield."


def _load_fixture(data, index):
    fixture = json.loads(Path(__file__).with_name("review_fixture.json").read_text("utf8"))
    conn = store.connect(data)
    try:
        with conn:
            for table, rows in fixture.items():
                if len(rows) <= index:
                    continue
                row = rows[index]
                conn.execute(f"INSERT INTO {table} ({','.join(row)}) VALUES ({','.join('?' for _ in row)})", tuple(row.values()))
    finally:
        conn.close()
    import pymupdf
    evidence = fixture["evidence"][index]
    image = data / evidence["crop_path"]
    image.parent.mkdir(parents=True, exist_ok=True)
    with pymupdf.open((data.parent.parent if data.parts[-2:] == ("data", "reactions") else data.parent) / fixture["documents"][0]["source_path"]) as pdf:
        pdf[0].get_pixmap(clip=pymupdf.Rect(json.loads(evidence["bbox"]))).save(image)
    return fixture["documents"]


def _seed(tmp_path):
    papers = tmp_path / "papers"
    make_pdf(papers / "p1" / "paper.pdf", QUOTE)
    data = tmp_path / "data" / "reactions"; vault = tmp_path / "vault"
    sources = _load_fixture(data, 0)
    provider, calls = None, {}
    conn = store.connect(data)
    try: rid = conn.execute("SELECT reaction_id FROM reactions").fetchone()[0]
    finally: conn.close()
    assert len(review.export_cards(data, vault)) == 1
    return data, vault, rid, sources, provider, calls


def _fake_legacy(root: Path) -> Path:
    assets = root / "assets"; assets.mkdir(parents=True, exist_ok=True)
    (assets / "ketcherCanvas-test.js").write_text("export const fixture = true;", encoding="utf-8")
    (assets / "ketcherCanvas-test.css").write_text("", encoding="utf-8")
    (assets / "index-small.css").write_text("", encoding="utf-8"); (assets / "index-big.css").write_text("", encoding="utf-8")
    (root / "ketcher").mkdir(parents=True, exist_ok=True); (root / "ketcher" / "manifest.json").write_text("{}", encoding="utf-8")
    return root


def _request(url, *, headers=None, data=None, opener=None, method=None):
    from urllib.parse import urlsplit
    from io import BytesIO
    from types import SimpleNamespace
    from email.parser import BytesParser
    parsed = urlsplit(url)
    server = editor_servers[parsed.port]
    body = data or b""
    if isinstance(body, str):
        body = body.encode()
    fields = {"Host": parsed.netloc, "Content-Length": len(body), **(headers or {})}
    target = parsed.path + ("?" + parsed.query if parsed.query else "")
    head = f"{method or ('POST' if data is not None else 'GET')} {target} HTTP/1.1\r\n"
    head += "".join(f"{k}: {v}\r\n" for k,v in fields.items())
    stream, reply = BytesIO(head.encode() + b"\r\n" + body), BytesIO()
    req = SimpleNamespace(makefile=lambda *args: stream, sendall=reply.write)
    server.RequestHandlerClass(req, ("127.0.0.1", 0), server)
    head, raw = reply.getvalue().split(b"\r\n\r\n", 1)
    return int(head.split()[1]), raw, dict(BytesParser().parsebytes(head.split(b"\r\n",1)[1]))


from chemex.tests.http_fixture import editor_servers


def _post(base, path, body, *, origin=True, headers=None):
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8"); hdrs = {"Content-Type": "application/json"}
    if origin is True: hdrs["Origin"] = base
    elif origin: hdrs["Origin"] = str(origin)
    hdrs.update(headers or {})
    return _request(base + path, data=raw, headers=hdrs)


def test_human_confirmation_requires_trusted_capability(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    with pytest.raises(review.ReviewPermissionError):
        review.apply_review_patch(data, rid, 0, "confirm", reviewer="agent", trusted=False, source="cli")
    conn = store.connect(data); row = store.get_reaction(conn, rid)
    assert row["review_status"] == "draft" and row["revision"] == 0 and conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0; conn.close()
    result = review.apply_review_patch(data, rid, 0, "confirm", reviewer="test-human", trusted=True, source="editor", request_id="human-request-1")
    assert result["review_status"] == "human_confirmed" and result["revision"] == 1
    conn = store.connect(data); row = store.get_reaction(conn, rid); review_row = conn.execute("SELECT * FROM reviews").fetchone()
    assert row["review_status"] == "human_confirmed" and row["revision"] == 1 and row["reviewed_payload"]["yield_value"] == 78
    assert review_row["decision"] == "confirm" and review_row["base_revision"] == 0 and review_row["revision"] == 1; conn.close()
    with pytest.raises(review.ReviewConflict):
        review.apply_review_patch(data, rid, 1, "confirm", reviewer="test-human", trusted=True, source="editor", request_id="human-request-1")
    with pytest.raises(review.ReviewConflict):
        review.apply_review_patch(data, rid, 0, "confirm", reviewer="test-human", trusted=True, source="editor", request_id="other")


def test_structure_edit_rerenders_invalidates_and_hashes_change(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    conn = store.connect(data); old = store.get_reaction(conn, rid); old_hash = old["structure_hash"]
    old_images = {p.name for p in (data / "assets" / "structures").glob(rid + "-*.svg")}; conn.close()
    assert old_images
    result = review.apply_review_patch(data, rid, 0, "confirm", changes={"reaction_smiles": "C=C>>CC"}, reviewer="test-human", trusted=True, source="editor", request_id="structure-edit-1")
    assert result["structure_changed"] is True and result["invalidation"]
    conn = store.connect(data); new = store.get_reaction(conn, rid); conn.close()
    assert new["revision"] == 1 and new["review_status"] == "human_confirmed" and new["structure_hash"] != old_hash
    assert new["reviewed_payload"]["structure"]["reaction_smiles"] == "C=C>>CC" and "CALCULATION_INPUT_INVALIDATED" in new["flags"]
    assert (data / result["invalidation"]).is_file()
    new_images = {p.name for p in (data / "assets" / "structures").glob(rid + "-*.svg")}
    assert len(new_images) >= 2 and new_images != old_images and new["reviewed_payload"]["structure"]["structure_hash"] == new["structure_hash"]
    assert list((vault / "90_Assets" / "Reactions" / rid).glob("structure-*.svg"))
    card = (vault / "30_Reactions" / f"{rid}.md").read_text(encoding="utf-8")
    assert f"structure-{new['structure_hash'][:12]}.svg" in card and not re.search(r"structure-[0-9a-f]+\.png", card)


def test_verified_only_export_is_atomic_and_never_includes_drafts(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    target = data / "exports" / "verified.jsonl"
    empty = review.export_verified(data, target); assert empty["count"] == 0 and target.read_text(encoding="utf-8") == ""
    review.apply_review_patch(data, rid, 0, "confirm", reviewer="test-human", trusted=True, source="editor", request_id="export-confirm-1")
    exported = review.export_verified(data, target); rows = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
    assert exported["count"] == 1 and len(rows) == 1 and rows[0]["reaction_id"] == rid and rows[0]["review_status"] == "human_confirmed"
    assert rows[0]["reviewer"] == "test-human" and rows[0]["payload"]["yield_value"] == 78 and rows[0]["evidence"]
    assert not list(target.parent.glob(target.name + ".tmp"))


def test_loopback_workbench_no_auth_readonly_assets_and_legacy_endpoints(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    server, info = editor.make_server(data, vault, port=0, legacy_dir=_fake_legacy(tmp_path / "fake_legacy"))
    from chemex.tests.http_fixture import editor_servers
    editor_servers[server.server_port] = server
    assert server.server_address[0] == "127.0.0.1"; base = info["url"].rstrip("/"); assert base == "http://127.0.0.1:" + str(info["port"])
    assert "passcode" not in info and "launch_token" not in info
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True); thread.start()
    try:
        status, body, _ = _request(base + "/health"); health = json.loads(body)
        assert status == 200 and health["service"] == "chemex-editor" and health["auth"] == "loopback-only"
        status, body, _ = _request(base + "/"); html = body.decode("utf-8")
        for absent in ("passcode", "unlockForm", "/api/unlock", "launch_token", "sessionStorage"): assert absent not in html
        assert status == 200 and "ChemEx" in html and "ketcherFrame" in html and "btnConfirm" in html and "btnChemDrawNative" in html
        status, body, _ = _request(base + "/api/reactions?status=pending&q=nitrone"); listing = json.loads(body)
        assert status == 200 and listing["count"] == 1 and listing["reactions"][0]["reaction_id"] == rid
        status, body, _ = _request(base + "/api/reaction?rxn=" + rid); detail = json.loads(body)
        assert status == 200 and detail["revision"] == 0 and detail["structure_image"].startswith("data:image/svg+xml;base64,")
        assert detail["evidence"][0]["image"].startswith("data:image/png;base64,")
        status, body, _ = _request(base + "/ketcher_frame?block=")
        assert status == 200 and b"ketcherCanvas-test.js" in body and b"mountKetcher" in body and b"set-smiles" in body
        assert _request(base + "/legacy/ketcher/manifest.json")[0] == 200 and _request(base + "/assets/ketcherCanvas-test.js")[0] == 200
        assert _request(base + "/legacy/%2e%2e/secret.txt")[0] == 404

        apply_body = {"reaction_id": rid, "expected_revision": 0, "decision": "confirm", "changes": {}, "reviewer": "http-human", "request_id": "http-confirm-1"}
        assert _post(base, "/api/apply-review-patch", apply_body, origin=False)[0] == 403
        assert _post(base, "/api/apply-review-patch", apply_body, origin="http://evil.example")[0] == 403
        status, body, _ = _post(base, "/api/apply-review-patch", apply_body); assert status == 200, body
        result = json.loads(body); assert result["review_status"] == "human_confirmed" and result["revision"] == 1
        conn = store.connect(data); row = store.get_reaction(conn, rid)
        assert row["review_status"] == "human_confirmed" and conn.execute("SELECT source FROM reviews").fetchone()[0] == "loopback-editor"; conn.close()

        # Legacy ChemDraw text parser endpoint (RDKit/SMILES branch) and same-origin enforcement.
        status, body, _ = _post(base, "/api/chemdraw/paste", {"text": "C[C@H](N)C(=O)O"}); candidate = json.loads(body)["candidate"]
        assert status == 200 and candidate["provider"] == "rdkit" and candidate["structure"]["canonical_smiles"] == "C[C@H](N)C(=O)O"
        assert "V3000" in candidate["structure"]["molblock_v3000"]
        assert _post(base, "/api/chemdraw/paste", {"text": "CCO"}, origin=False)[0] == 403
        # OCSR entry must never return the legacy stub as if it were a real recognition.
        ocsr_body = {"reaction_id": rid, "evidence_index": 0}
        status, body, _ = _post(base, "/api/ocsr", ocsr_body); payload = json.loads(body)
        if legacy.ocsr_status().get("molscribe"):
            assert status == 200 and payload.get("provider") == "molscribe"
        else:
            assert status == 503 and "structure" not in payload and payload["provider"]["molscribe"] is False
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


def test_readonly_cards_and_workbench_edit_confirm_refresh_export(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    _load_fixture(data, 1)
    cards = review.export_cards(data, vault); assert len(cards) == 2
    card1 = vault / "30_Reactions" / f"{rid}.md"; card2 = next(p for p in sorted((vault / "30_Reactions").glob("RXN-*.md")) if p.name != f"{rid}.md"); rid2 = card2.stem
    assert rid2 != rid
    for card in (card1, card2):
        text = card.read_text(encoding="utf-8")
        for banned in ("meta-bind", "INPUT[", "review_decision", "sync-reviews"): assert banned not in text
        assert "只读展示卡" in text and "打开审核工作台" in text and "http://127.0.0.1:8765/?rxn=" in text
        assert "## 原文证据" in text and "![[90_Assets/Reactions/" in text and ".svg|520]]" in text and 'review_status: "draft"' in text
        assert f"![[90_Assets/Reactions/{card.stem}/evidence-01.png|520]]" in text
    assert not hasattr(review, "sync_reviews") and not hasattr(review, "card_changes") and not hasattr(review, "parse_card")
    old_card1_text = card1.read_text(encoding="utf-8"); old_card2_bytes = card2.read_bytes(); old_card2_mtime = card2.stat().st_mtime_ns
    conn = store.connect(data); old_row = store.get_reaction(conn, rid); old_hash = old_row["structure_hash"]; conn.close()
    old_svgs = {p.name for p in (data / "assets" / "structures").glob(rid + "-*.svg")}; assert old_svgs
    server, info = editor.make_server(data, vault, port=0, legacy_dir=_fake_legacy(tmp_path / "fake_legacy")); base = info["url"].rstrip("/")
    from chemex.tests.http_fixture import editor_servers
    editor_servers[server.server_port] = server
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True); thread.start()
    try:
        changes = {"yield_raw": "80%", "solvent": "THF", "temperature_c": 25, "time_h": 1.5, "dr": "10:1", "ee": 92, "notes": "人工草稿：已核对 SI p.1", "reaction_smiles": "C=C>>CC"}
        status, body, _ = _post(base, "/api/apply-review-patch", {"reaction_id": rid, "expected_revision": 0, "decision": "draft_edit", "changes": changes, "reviewer": "obsidian-human", "request_id": "wb-draft-1"})
        assert status == 200, body; result = json.loads(body)
        assert (result["decision"], result["review_status"], result["revision"]) == ("draft_edit", "draft", 1) and result["structure_changed"] is True and result["invalidation"]
        conn = store.connect(data); row = store.get_reaction(conn, rid)
        assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 1 and conn.execute("SELECT decision FROM reviews").fetchone()[0] == "draft_edit"; conn.close()
        payload = row["reviewed_payload"]
        assert row["revision"] == 1 and row["review_status"] == "draft" and row["machine_payload"]["yield_raw"] == "78%" and row["machine_payload"]["yield_value"] == 78
        assert payload["yield_raw"] == "80%" and payload["yield_value"] == 80 and payload["outcome"] == "product" and payload["solvent"] == "THF" and payload["conditions"]["solvent"] == "THF"
        assert payload["temperature_c"] == 25 and payload["time_h"] == 1.5 and payload["dr"] == "10:1" and payload["ee"] == 92 and payload["selectivity"]["dr"] == "10:1"
        assert payload["notes"] == "人工草稿：已核对 SI p.1" and payload["structure"]["reaction_smiles"] == "C=C>>CC"
        assert row["structure_hash"] == payload["structure"]["structure_hash"] != old_hash and "CALCULATION_INPUT_INVALIDATED" in row["flags"] and (data / result["invalidation"]).is_file()
        new_card1 = card1.read_text(encoding="utf-8"); assert new_card1 != old_card1_text
        assert 'yield_raw: "80%"' in new_card1 and "base_revision: 1" in new_card1 and 'review_status: "draft"' in new_card1 and 'reaction_smiles: "C=C>>CC"' in new_card1 and "人工草稿：已核对 SI p.1" in new_card1
        assert f"structure-{row['structure_hash'][:12]}.svg" in new_card1 and (vault / "90_Assets" / "Reactions" / rid / f"structure-{row['structure_hash'][:12]}.svg").is_file()
        assert old_svgs < {p.name for p in (data / "assets" / "structures").glob(rid + "-*.svg")}
        assert card2.read_bytes() == old_card2_bytes and card2.stat().st_mtime_ns == old_card2_mtime
        target = data / "exports" / "verified.jsonl"; assert review.export_verified(data, target)["count"] == 0
        status, body, _ = _post(base, "/api/apply-review-patch", {"reaction_id": rid, "expected_revision": 1, "decision": "confirm", "changes": {}, "reviewer": "obsidian-human", "request_id": "wb-confirm-1"})
        assert status == 200, body; confirmed = json.loads(body); assert confirmed["review_status"] == "human_confirmed" and confirmed["revision"] == 2
        conn = store.connect(data); row = store.get_reaction(conn, rid); decisions = [r[0] for r in conn.execute("SELECT decision FROM reviews ORDER BY review_id")]
        assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 2; conn.close(); assert decisions == ["draft_edit", "confirm"]
        assert row["revision"] == 2 and row["review_status"] == "human_confirmed" and row["reviewed_payload"]["yield_value"] == 80 and row["reviewed_payload"]["solvent"] == "THF" and row["machine_payload"]["yield_raw"] == "78%"
        final_card = card1.read_text(encoding="utf-8"); assert "base_revision: 2" in final_card and 'review_status: "human_confirmed"' in final_card and 'yield_raw: "80%"' in final_card and "C=C>>CC" in final_card
        assert card2.read_bytes() == old_card2_bytes and card2.stat().st_mtime_ns == old_card2_mtime
        exported = review.export_verified(data, target); rows = [json.loads(line) for line in target.read_text(encoding="utf-8").splitlines()]
        assert exported["count"] == 1 and len(rows) == 1; rec = rows[0]
        assert rec["reaction_id"] == rid and rec["review_status"] == "human_confirmed" and rec["reviewer"] == "obsidian-human" and rec["revision"] == 2
        assert rec["payload"]["yield_value"] == 80 and rec["payload"]["solvent"] == "THF" and rec["payload"]["structure"]["reaction_smiles"] == "C=C>>CC"
        assert len(rec["evidence"]) == 1 and rid2 not in target.read_text(encoding="utf-8")
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


def test_workbench_reject_reason_reextract_request_and_conflicts(tmp_path):
    data, vault, rid, sources, provider, calls = _seed(tmp_path)
    server, info = editor.make_server(data, vault, port=0, legacy_dir=_fake_legacy(tmp_path / "fake_legacy")); base = info["url"].rstrip("/")
    from chemex.tests.http_fixture import editor_servers
    editor_servers[server.server_port] = server
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True); thread.start()
    try:
        def post(body): return _post(base, "/api/apply-review-patch", body)
        status, body, _ = post({"reaction_id": rid, "expected_revision": 0, "decision": "reject", "changes": {}, "reviewer": "human", "request_id": "reject-no-reason"})
        assert status == 400 and b"rejection reason" in body
        conn = store.connect(data); assert conn.execute("SELECT COUNT(*) FROM reviews").fetchone()[0] == 0; conn.close()
        status, body, _ = post({"reaction_id": rid, "expected_revision": 0, "decision": "reject", "changes": {"notes": "非目标环加成"}, "reviewer": "human", "request_id": "reject-1"})
        assert status == 200, body; result = json.loads(body); assert (result["decision"], result["review_status"], result["revision"]) == ("reject", "rejected", 1)
        conn = store.connect(data); assert store.get_reaction(conn, rid)["reviewed_payload"]["notes"] == "非目标环加成"; conn.close()
        status, body, _ = post({"reaction_id": rid, "expected_revision": 1, "decision": "reextract", "changes": {}, "reviewer": "human", "request_id": "reextract-1"})
        assert status == 200, body; result = json.loads(body); assert (result["review_status"], result["revision"]) == ("needs_review", 2)
        req = data / "reextract_requests" / f"{rid}-rev2.json"; assert req.is_file() and json.loads(req.read_text(encoding="utf-8"))["decision"] == "reextract"
        status, body, _ = post({"reaction_id": rid, "expected_revision": 1, "decision": "needs_fix", "changes": {}, "reviewer": "human", "request_id": "stale-1"})
        assert status == 409 and "revision conflict" in json.loads(body)["error"]
        status, body, _ = post({"reaction_id": rid, "expected_revision": 2, "decision": "draft_edit", "changes": {"notes": "x"}, "reviewer": "human", "request_id": "reextract-1"})
        assert status == 409 and "duplicate review request" in json.loads(body)["error"]
    finally:
        server.shutdown(); server.server_close(); thread.join(timeout=5)


def test_ketcher_dir_resolution_uses_shared_assets_and_env(tmp_path, monkeypatch):
    workspace = tmp_path / "workspace"; data = workspace / "data" / "reactions"; monkeypatch.delenv("CHEMEX_KETCHER_DIR", raising=False)
    assert editor.resolve_legacy_dir(data) == (workspace / "data" / "assets" / "chemex" / "legacy_ketcher").resolve()
    custom = tmp_path / "custom-ketcher"; monkeypatch.setenv("CHEMEX_KETCHER_DIR", str(custom)); assert editor.resolve_legacy_dir(data) == custom.resolve()
    assert editor.resolve_legacy_dir(data, tmp_path / "arg-ketcher") == (tmp_path / "arg-ketcher").resolve()


def test_chem_retro_template_legacy_clipboard_fixture_and_autostart_command():
    product = "CC(C)(C)C[C@H]1C(C(=O)N2CCOC2=O)=C(c2ccccc2)ON1Cc1ccccc1"
    completed = chem.complete_isoxazoline(product)
    assert completed and completed["partner"] == "alkyne" and completed["ambiguous"] is False
    structure = completed["structure"]
    assert len(structure["reactants"]) == 2 and ">>" in structure["reaction_smiles"]
    assert len(completed["analysis"]["formed_bonds"]) == 2 and len(completed["analysis"]["broken_bonds"]) == 2
    assert completed["analysis"]["formed_ring_sizes"] == [5] and "RING_ASSIGNMENT_AUTO_DERIVED" in completed["flags"]
    assert legacy.clipboard_probe()["platform"] == sys.platform
    command = autostart.registration_command()
    exe = Path(sys.executable).resolve()
    expected = exe.with_name("pythonw.exe") if sys.platform == "win32" else exe
    assert command.startswith(f'"{expected}" -m chemex editor ') and "--no-browser" in command
