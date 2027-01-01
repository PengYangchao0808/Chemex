"""Unit and HTTP tests for opt-in collaborator auth, reviewer stamping, and paper claim leases."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

from chemex.workbench import collab, editor


def _http(url: str, *, method: str = "GET", body: dict | None = None, cookie: str | None = None):
    headers = {}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if cookie:
        headers["Cookie"] = cookie
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status, resp.read().decode("utf-8"), dict(resp.headers)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode("utf-8"), dict(exc.headers)


def test_validate_bind_host_refuses_non_loopback_without_strong_token():
    assert collab.validate_bind_host("127.0.0.1", None) == "127.0.0.1"
    with pytest.raises(ValueError):
        collab.validate_bind_host("0.0.0.0", "")
    with pytest.raises(ValueError):
        collab.validate_bind_host("0.0.0.0", "short")
    assert collab.validate_bind_host("0.0.0.0", "a-strong-token-1234") == "0.0.0.0"


def test_claim_exclusivity_release_and_write_guard(tmp_path: Path):
    cs = collab.CollabState(token="super-secret-token-1", claims_path=tmp_path / "claims.json")
    c1 = cs.claim("W12345", "Alice")
    assert c1["reviewer"] == "Alice"
    cs.check_write_allowed("W12345", "Alice")
    with pytest.raises(collab.ClaimConflict):
        cs.claim("W12345", "Bob")
    with pytest.raises(collab.ClaimConflict):
        cs.check_write_allowed("W12345", "Bob")
    with pytest.raises(collab.ClaimConflict):
        cs.release("W12345", "Bob")
    assert cs.release("W12345", "Alice") is True
    assert cs.claim("W12345", "Bob")["reviewer"] == "Bob"


def test_collab_http_auth_flow_and_default_loopback(tmp_path: Path):
    data_dir = tmp_path / "reactions"
    data_dir.mkdir()
    token = "test-collab-token-9999"
    server, info = editor.make_server(data_dir, port=0, collab_token=token)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = info["url"].rstrip("/")
    try:
        st, body, _ = _http(f"{base}/health")
        assert st == 200 and json.loads(body)["collab"] is True

        st, _, _ = _http(f"{base}/api/collab/me")
        assert st == 401

        st, _, _ = _http(f"{base}/api/collab/login", method="POST", body={"reviewer": "Alice", "token": "wrong"})
        assert st == 403

        st, body, headers = _http(f"{base}/api/collab/login", method="POST", body={"reviewer": "Alice", "token": token})
        assert st == 200 and json.loads(body)["reviewer"] == "Alice"
        cookie = headers.get("Set-Cookie", "").split(";", 1)[0]
        assert cookie.startswith("cx_collab=")

        st, body, _ = _http(f"{base}/api/collab/me", cookie=cookie)
        assert st == 200 and json.loads(body)["reviewer"] == "Alice"

        st, _, _ = _http(f"{base}/api/collab/claim", method="POST", body={"paper_id": "W999"}, cookie=cookie)
        assert st == 200

        _, _, h_bob = _http(f"{base}/api/collab/login", method="POST", body={"reviewer": "Bob", "token": token})
        bob_cookie = h_bob.get("Set-Cookie", "").split(";", 1)[0]
        st, _, _ = _http(f"{base}/api/collab/claim", method="POST", body={"paper_id": "W999"}, cookie=bob_cookie)
        assert st == 409

        st, _, _ = _http(f"{base}/api/collab/release", method="POST", body={"paper_id": "W999"}, cookie=cookie)
        assert st == 200
        st, _, _ = _http(f"{base}/api/collab/claim", method="POST", body={"paper_id": "W999"}, cookie=bob_cookie)
        assert st == 200
    finally:
        server.shutdown()
        server.server_close()
