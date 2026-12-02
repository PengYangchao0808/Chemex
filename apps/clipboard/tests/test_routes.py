"""Gate: HTTP surface for clipboard/parse (W2-C deliverable 6).

The app is built from a bare ``FastAPI`` + ``register_clipboard_routes`` exactly
the way the Lead will mount it in ``api/routes.py``, so these tests exercise the
real envelope, real multipart parsing and the real provider stack. The native
routes are driven with the fake backend (never the live clipboard).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from chemex_local.clipboard import native
from chemex_local.clipboard import win32_backend
from chemex_local.clipboard.routes import register_clipboard_routes
from fake_clipboard import CDX_ID, MDLCT_ID, TEXT_ID, FakeClipboardBackend

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads(
    (REPO_ROOT / "contracts" / "v2" / "schemas" / "api.structure-candidate.schema.json").read_text(
        encoding="utf-8"
    )
)
ERROR_SCHEMA = json.loads(
    (REPO_ROOT / "contracts" / "v2" / "schemas" / "api.error.schema.json").read_text(encoding="utf-8")
)
EXPECTED_SMILES = "C[C@H](N)C(=O)O"

ERROR_FIELDS = {
    "code",
    "message",
    "current_version",
    "claim_expires_at",
    "conflict_event_ids",
}


def _requires_indigo() -> bool:
    try:  # pragma: no cover
        import indigo  # noqa: F401
    except Exception:  # pragma: no cover
        return False
    return True


requires_indigo = pytest.mark.skipif(not _requires_indigo(), reason="epam.indigo is not installed")


@pytest.fixture()
def client() -> TestClient:
    app = FastAPI()
    register_clipboard_routes(app)
    return TestClient(app)


@pytest.fixture()
def client_with_fake_backend():
    def _make(backend: FakeClipboardBackend) -> TestClient:
        app = FastAPI()
        register_clipboard_routes(app, backend=backend)
        return TestClient(app)

    return _make


def _parse_multipart(client: TestClient, format_name: str, payload: bytes, filename: str = "content.bin"):
    return client.post(
        "/api/v2/chem/parse",
        files={"content": (filename, payload, "application/octet-stream")},
        data={"format": format_name},
    )


# --------------------------------------------------------------------------- #
# POST /chem/parse
# --------------------------------------------------------------------------- #


def test_parse_molfile_returns_candidate_envelope(client, fixture_bytes) -> None:
    response = _parse_multipart(client, "molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    candidate = body["value"]
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["provider"] == "rdkit"
    import jsonschema

    jsonschema.validate(candidate, SCHEMA)


@requires_indigo
def test_parse_cdx_returns_indigo_candidate(client, fixture_bytes) -> None:
    response = _parse_multipart(client, "cdx", fixture_bytes("indigo.alanine.cdx"), "s.cdx")
    assert response.status_code == 200
    candidate = response.json()["value"]
    assert candidate["provider"] == "indigo"
    assert candidate["structure"]["coordinate_origin"] == "chemdraw"


def test_parse_accepts_auto_format(client, fixture_bytes) -> None:
    response = _parse_multipart(client, "auto", fixture_bytes("alanine.stereo.smi"))
    assert response.status_code == 200
    candidate = response.json()["value"]
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES


def test_parse_unknown_format_is_400_envelope(client, fixture_bytes) -> None:
    response = _parse_multipart(client, "mol2", fixture_bytes("alanine.stereo.v2000.mol"))
    assert response.status_code == 400
    body = response.json()
    assert body["ok"] is False
    assert set(body["error"]) == ERROR_FIELDS
    assert body["error"]["code"] == "invalid_payload"


def test_parse_empty_content_is_400_envelope(client) -> None:
    response = _parse_multipart(client, "molfile", b"")
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"


def test_parse_garbage_content_is_400_envelope(client) -> None:
    response = _parse_multipart(client, "smiles", b"not a molecule")
    assert response.status_code == 400
    assert set(response.json()["error"]) == ERROR_FIELDS


# --------------------------------------------------------------------------- #
# Native routes (fake clipboard; the live one is opt-in under -m native)
# --------------------------------------------------------------------------- #


def test_native_read_returns_candidate(client_with_fake_backend, fixture_bytes) -> None:
    backend = FakeClipboardBackend({CDX_ID: fixture_bytes("indigo.alanine.cdx")})
    client = client_with_fake_backend(backend)
    response = client.post("/api/v2/clipboard/native/read")
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    assert body["value"]["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert body["value"]["warnings"][0].startswith("native:")
    assert backend.open_calls == 1 and backend.close_calls == 1


def test_native_read_unavailable_is_503_envelope(client, monkeypatch) -> None:
    monkeypatch.setattr(win32_backend, "native_available", lambda: False)
    monkeypatch.setattr(
        win32_backend,
        "native_probe",
        lambda: win32_backend.NativeProbe(
            available=False,
            reason="pywin32 (win32clipboard/win32con) is not installed in this Python environment",
            platform="win32",
            python="3.12.14",
            pywin32=False,
        ),
    )
    response = client.post("/api/v2/clipboard/native/read")
    assert response.status_code == 503
    body = response.json()
    assert body["ok"] is False
    assert set(body["error"]) == ERROR_FIELDS
    assert body["error"]["code"] == "provider_unavailable"
    assert "pywin32" in body["error"]["message"]


def test_native_write_returns_204_with_verification_headers(
    client_with_fake_backend, fixture_bytes
) -> None:
    backend = FakeClipboardBackend()
    client = client_with_fake_backend(backend)
    parse = _parse_multipart(client, "molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    structure = parse.json()["value"]["structure"]

    response = client.post("/api/v2/clipboard/native/write", json={"structure": structure})
    assert response.status_code == 204
    assert response.content == b""
    assert response.headers["x-chemex-text-channel"] == "CF_UNICODETEXT"
    formats = response.headers["x-chemex-native-formats"].split(",")
    assert "MDLCT" in formats
    assert backend.empty_calls == 1
    assert TEXT_ID in backend.contents
    assert CDX_ID in backend.contents


def test_native_write_rejects_missing_structure(client) -> None:
    response = client.post("/api/v2/clipboard/native/write", json={})
    assert response.status_code == 400
    assert response.json()["ok"] is False


def test_native_write_rejects_non_object_body(client) -> None:
    response = client.post("/api/v2/clipboard/native/write", json={"structure": "CCO"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"


def test_native_formats_lists_structure_formats(client_with_fake_backend, fixture_bytes) -> None:
    backend = FakeClipboardBackend(
        {CDX_ID: fixture_bytes("indigo.alanine.cdx"), MDLCT_ID: fixture_bytes("indigo.alanine.mdlct")}
    )
    client = client_with_fake_backend(backend)
    response = client.get("/api/v2/clipboard/native/formats")
    assert response.status_code == 200
    value = response.json()["value"]
    assert value["available"] is True
    names = {entry["name"] for entry in value["formats"]}
    assert {"CDX", "MDLCT"} <= names


def test_native_formats_reports_unavailable_without_backend(client, monkeypatch) -> None:
    monkeypatch.setattr(
        native,
        "native_probe",
        lambda: win32_backend.NativeProbe(
            available=False,
            reason="pywin32 (win32clipboard/win32con) is not installed in this Python environment",
            platform="win32",
            python="3.12.14",
            pywin32=False,
        ),
    )
    response = client.get("/api/v2/clipboard/native/formats")
    assert response.status_code == 200
    value = response.json()["value"]
    assert value["available"] is False
    assert value["formats"] == []
    assert "pywin32" in value["probe"]["reason"]


def test_route_prefix_is_the_frozen_api_prefix(client) -> None:
    paths = {route.path for route in client.app.routes}
    assert "/api/v2/chem/parse" in paths
    assert "/api/v2/clipboard/native/read" in paths
    assert "/api/v2/clipboard/native/write" in paths
    assert "/api/v2/clipboard/native/formats" in paths
