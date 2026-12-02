"""HTTP layer: both entries, structured errors, and "a candidate is not a write"."""

from __future__ import annotations

import hashlib
import io
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from apps.ocsr.imaging import canonical_png, decode_image

REF = {"project_id": "proj-ocsr", "paper_id": "paper-ocsr"}
CROP_ID = "crop-1"


def _png(image, **options) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", **options)
    return buffer.getvalue()


def _validate(candidate: dict, schema: dict) -> None:
    import jsonschema

    jsonschema.validate(instance=candidate, schema=schema)


@pytest.fixture()
def stored_crop(tmp_path, quadrant_image):
    """A real workspace holding one reaction with one stored crop (real bytes)."""
    from chemex_local.workspace import append_guarded, open_workspace, sha256_hex

    payload = _png(quadrant_image)
    digest = sha256_hex(payload)
    workspace = open_workspace(tmp_path / "ws")
    path = workspace.content_path(REF["project_id"], REF["paper_id"], "crops", digest)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    paper = {
        "project_id": REF["project_id"],
        "paper_id": REF["paper_id"],
        "title": "OCSR route fixture",
        "sources": [],
        "templates": [],
    }
    reaction = {
        "reaction_id": "rx-1",
        "version": 1,
        "status": "pending",
        "source_crops": [
            {
                "crop_id": CROP_ID,
                "evidence_id": "ev-1",
                "source_id": "src-1",
                "page": 1,
                "bbox": [0.0, 0.0, 1.0, 1.0],
                "media_id": "media-1",
                "sha256": digest,
                "width_px": quadrant_image.width,
                "height_px": quadrant_image.height,
            }
        ],
    }
    append_guarded(
        workspace,
        REF,
        lambda state: {
            "kind": "ingest",
            "payload": {
                "paper": paper,
                "candidates": [reaction],
                "import_id": "imp-ocsr",
                "package_sha256": digest,
            },
        },
    )
    return workspace, payload


@pytest.fixture()
def client(stored_crop):
    from chemex_local.api.errors import install_error_handlers
    from chemex_local.ocsr import register_ocsr_routes

    app = FastAPI()
    install_error_handlers(app)
    register_ocsr_routes(app, stored_crop[0])
    return TestClient(app)


@pytest.fixture()
def bare_client():
    """No workspace at all: the multipart entry must still work."""
    from chemex_local.api.errors import install_error_handlers
    from chemex_local.ocsr import register_ocsr_routes

    app = FastAPI()
    install_error_handlers(app)
    register_ocsr_routes(app, None)
    return TestClient(app)


def test_multipart_image_returns_a_candidate(client, candidate_schema) -> None:
    from PIL import Image, ImageDraw

    image = Image.new("RGB", (80, 60), "white")
    ImageDraw.Draw(image).line([(5, 5), (60, 40)], fill="black", width=2)
    payload = _png(image)

    response = client.post("/api/v2/chem/ocsr", files={"image": ("crop.png", payload, "image/png")})
    assert response.status_code == 200
    body = response.json()
    assert body["ok"] is True
    candidate = body["value"]
    _validate(candidate, candidate_schema)
    assert candidate["structure"]["source_crop_id"] is None
    assert candidate["structure"]["coordinate_origin"] == "ocsr"
    assert candidate["input_sha256"] == hashlib.sha256(canonical_png(decode_image(payload))).hexdigest()


def test_same_pixels_through_both_entries_share_the_digest(client, stored_crop, candidate_schema) -> None:
    """The hard requirement, exercised through HTTP exactly as the UI does it."""
    _workspace, crop_png = stored_crop
    bbox = [0.5, 0.0, 1.0, 0.5]
    selected = decode_image(crop_png).crop((100, 0, 200, 50))

    crop_response = client.post(
        "/api/v2/chem/ocsr",
        json={"paper": REF, "crop_id": CROP_ID, "bbox_in_crop": bbox},
    )
    assert crop_response.status_code == 200, crop_response.text
    crop_candidate = crop_response.json()["value"]
    _validate(crop_candidate, candidate_schema)
    assert crop_candidate["structure"]["source_crop_id"] == CROP_ID

    paste_response = client.post(
        "/api/v2/chem/ocsr",
        files={"image": ("screenshot.png", _png(selected, compress_level=9), "image/png")},
    )
    assert paste_response.status_code == 200, paste_response.text
    paste_candidate = paste_response.json()["value"]

    assert crop_candidate["input_sha256"] == paste_candidate["input_sha256"]
    assert crop_candidate["structure"]["molblock_v3000"] == paste_candidate["structure"]["molblock_v3000"]


def test_unknown_crop_is_not_found(client) -> None:
    response = client.post(
        "/api/v2/chem/ocsr",
        json={"paper": REF, "crop_id": "crop-nope", "bbox_in_crop": [0, 0, 1, 1]},
    )
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["conflict_event_ids"] == []


def test_invalid_bbox_is_a_400(client) -> None:
    response = client.post(
        "/api/v2/chem/ocsr",
        json={"paper": REF, "crop_id": CROP_ID, "bbox_in_crop": [0.9, 0.9, 0.1, 0.1]},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"
    assert "invalid_bbox" in response.json()["error"]["message"]


def test_blank_and_corrupt_images_are_structured_errors(client, blank_png, corrupt_bytes) -> None:
    blank = client.post("/api/v2/chem/ocsr", files={"image": ("blank.png", blank_png, "image/png")})
    assert blank.status_code == 400
    assert blank.json()["error"]["code"] == "invalid_payload"
    assert "blank_image" in blank.json()["error"]["message"]

    corrupt = client.post("/api/v2/chem/ocsr", files={"image": ("bad.png", corrupt_bytes, "image/png")})
    assert corrupt.status_code == 400
    assert corrupt.json()["error"]["code"] == "invalid_payload"
    assert "corrupt_image" in corrupt.json()["error"]["message"]


def test_missing_multipart_field_is_rejected(client) -> None:
    response = client.post("/api/v2/chem/ocsr", data={"other": "x"})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_payload"


def test_json_body_validation(client) -> None:
    no_keys = client.post("/api/v2/chem/ocsr", json={})
    assert no_keys.status_code == 400
    assert "missing body keys" in no_keys.json()["error"]["message"]

    unknown = client.post(
        "/api/v2/chem/ocsr",
        json={"paper": REF, "crop_id": CROP_ID, "bbox_in_crop": [0, 0, 1, 1], "extra": 1},
    )
    assert unknown.status_code == 400
    assert "unknown body keys" in unknown.json()["error"]["message"]

    bad_paper = client.post(
        "/api/v2/chem/ocsr",
        json={"paper": {"project_id": REF["project_id"]}, "crop_id": CROP_ID, "bbox_in_crop": [0, 0, 1, 1]},
    )
    assert bad_paper.status_code == 400

    bad_json = client.post(
        "/api/v2/chem/ocsr", content=b"not json", headers={"content-type": "application/json"}
    )
    assert bad_json.status_code == 400


def test_crop_entry_needs_a_workspace(bare_client) -> None:
    response = bare_client.post(
        "/api/v2/chem/ocsr",
        json={"paper": REF, "crop_id": CROP_ID, "bbox_in_crop": [0, 0, 1, 1]},
    )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "provider_unavailable"


def test_recognizing_never_writes_to_the_workspace(client, stored_crop) -> None:
    """A candidate is not a structure edit: versions, seq and journal stay put."""
    workspace, crop_png = stored_crop
    journal = workspace.journal_path(REF["project_id"], REF["paper_id"])
    before_bytes = journal.read_bytes()
    before_state = workspace.paper_state(REF)
    before_versions = {rid: reaction["version"] for rid, reaction in before_state.reactions.items()}
    before_seq = before_state.seq

    assert client.post(
        "/api/v2/chem/ocsr", files={"image": ("screenshot.png", crop_png, "image/png")}
    ).status_code == 200
    assert client.post(
        "/api/v2/chem/ocsr",
        json={"paper": REF, "crop_id": CROP_ID, "bbox_in_crop": [0.0, 0.0, 1.0, 1.0]},
    ).status_code == 200

    after_state = workspace.paper_state(REF)
    assert journal.read_bytes() == before_bytes
    assert after_state.seq == before_seq
    assert {rid: reaction["version"] for rid, reaction in after_state.reactions.items()} == before_versions
