"""Deterministic fixtures for the W3-C publication round-trip gate.

The chemistry is *real*: p05 is the public baseline package and the synthetic
main/SI paper is W0-A's frozen v2 fixture. The only things these helpers
fabricate are the **media bytes** (a hand-built PDF and PNG crops) because the
repository stores no binary attachments; the fixtures then carry the SHA-256 of
exactly those bytes, so publish/asset verification is a real digest check.
"""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[4]
CONTRACTS_FIXTURES = REPO_ROOT / "contracts" / "v2" / "fixtures"
P05_PACKAGE = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"
PROJECT_ID = "proj_w3c_media"
PAPER_ID = "paper_w3c_media"
RUN_ID = "SYN-run-01"


def load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def minimal_pdf(page_count: int = 4) -> bytes:
    """A tiny but genuinely valid PDF (A4 pages with one filled rectangle)."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>"]
    kids = " ".join(f"{3 + 2 * index} 0 R" for index in range(page_count))
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {page_count} >>")
    content = b"0.2 0.2 0.6 rg 40 700 240 120 re f\n"
    for index in range(page_count):
        objects.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            f"/Resources << >> /Contents {4 + 2 * index} 0 R >>"
        )
        objects.append(f"<< /Length {len(content)} >>\nstream\n{content.decode('latin-1')}endstream")
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode("latin-1"))
    out.write(b"0000000000 65535 f \n")
    for offset in offsets:
        out.write(f"{offset:010d} 00000 n \n".encode("latin-1"))
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("latin-1"))
    return out.getvalue()


def crop_png(colour: tuple[int, int, int] = (200, 40, 40)) -> bytes:
    """A real PNG rendered by Pillow (the crop bytes a reviewer would see)."""
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (24, 16), colour).save(buffer, format="PNG")
    return buffer.getvalue()


def synthetic_project() -> dict[str, Any]:
    """W0-A's synthetic main/SI paper renamed to this project with real media."""
    import sys

    sys.path.insert(0, str(REPO_ROOT / "apps" / "local"))
    from chemex_local.workspace.hashing import encode_reaction_id, sha256_hex

    paper = load_json(CONTRACTS_FIXTURES / "synthetic-main-si.paper.json")
    document = load_json(CONTRACTS_FIXTURES / "synthetic-main-si.reactions.json")

    pdf = minimal_pdf(4)
    si_pdf = minimal_pdf(2)
    crop = crop_png()
    media: dict[str, bytes] = {"source:src_main": pdf, "source:src_si": si_pdf, "crop:crop_syn_s01": crop}

    paper["project_id"] = PROJECT_ID
    paper["paper_id"] = PAPER_ID
    for source in paper["sources"]:
        key = f"source:{source['source_id']}"
        if key in media:
            source["sha256"] = sha256_hex(media[key])

    reactions: list[dict[str, Any]] = []
    for reaction in document["reactions"]:
        decoded = decode_reaction_id(reaction["reaction_id"])
        reaction["project_id"] = PROJECT_ID
        reaction["paper_id"] = PAPER_ID
        reaction["reaction_id"] = encode_reaction_id(
            {
                "project_id": PROJECT_ID,
                "paper_id": PAPER_ID,
                "run_id": decoded["run_id"],
                "experiment_id": decoded["experiment_id"],
            }
        )
        for crop_entry in reaction.get("source_crops") or []:
            key = f"crop:{crop_entry['crop_id']}"
            if key in media:
                crop_entry["sha256"] = sha256_hex(media[key])
        reactions.append(reaction)

    return {"project_id": PROJECT_ID, "paper_id": PAPER_ID, "paper": paper, "reactions": reactions, "media": media}


def decode_reaction_id(reaction_id: str) -> dict[str, str]:
    import sys

    sys.path.insert(0, str(REPO_ROOT / "apps" / "local"))
    from chemex_local.workspace.hashing import decode_reaction_id as decode

    return decode(reaction_id)


def ingest_synthetic(workspace: Any, *, project_id: str = PROJECT_ID) -> dict[str, Any]:
    """Create the project, install its media bytes and ingest the v2 paper."""
    import jsonschema
    import sys

    sys.path.insert(0, str(REPO_ROOT / "apps" / "local"))
    from chemex_local.workspace.hashing import sha256_hex
    from chemex_local.workspace.store import append_transaction_ex

    bundle = synthetic_project()
    paper = bundle["paper"]
    paper_id = bundle["paper_id"]
    workspace.ensure_project(project_id, title="W3-C media fixture")

    for key, payload in bundle["media"].items():
        kind, _name = key.split(":", 1)
        directory = "source" if kind == "source" else "crops"
        path = workspace.content_path(project_id, paper_id, directory, sha256_hex(payload))
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)

    def _validate(schema_name: str, items: list[dict[str, Any]]) -> None:
        schema = load_json(REPO_ROOT / "contracts" / "v2" / "schemas" / f"{schema_name}.schema.json")
        validator = jsonschema.Draft202012Validator(schema)
        for item in items:
            errors = list(validator.iter_errors(item))
            assert not errors, f"{schema_name}: {errors[0].message}"

    _validate("model.paper", [paper])
    _validate("model.reaction", bundle["reactions"])

    body = {
        "kind": "ingest",
        "payload": {
            "import_id": "imp_w3c_synthetic",
            "package_sha256": sha256_hex(b"synthetic-w3c-package"),
            "paper": paper,
            "candidates": bundle["reactions"],
        },
    }
    outcome = append_transaction_ex(
        workspace, {"project_id": project_id, "paper_id": paper_id}, body, dedupe_key="ingest:imp_w3c_synthetic"
    )
    assert outcome.created, "the synthetic ingest should create a journal line"
    return bundle


def verify_checks(reaction: dict[str, Any]) -> dict[str, Any]:
    """Build the four ``verify`` checks from the reaction's own evidence."""
    evidence_ids = [item["evidence_id"] for item in reaction.get("evidence") or []]
    if not evidence_ids:
        raise AssertionError("the fixture reaction carries no evidence to verify against")
    return {
        name: {
            "result": "matched",
            "evidence_ids": evidence_ids,
            "reason": "verified from the published source by the reviewer",
        }
        for name in ("structures", "conditions", "outcomes", "provenance")
    }


def review_verify(
    cloud: Any,
    publication_id: str,
    paper_id: str,
    *,
    actor: dict[str, str],
    reaction_id: str,
) -> dict[str, Any]:
    """One reviewer verifies one reaction under a fresh claim."""
    claim = cloud.acquire_claim(publication_id, paper_id, actor)
    reaction = cloud.reaction(publication_id, paper_id, reaction_id)
    command = {"reaction_id": reaction_id, "operation": {"kind": "verify", "checks": verify_checks(reaction)}}
    try:
        return cloud.submit_review(
            publication_id,
            paper_id,
            actor=actor,
            command=command,
            expected_version=reaction["version"],
            client_op_id=f"op_{actor['actor_id']}_{reaction_id[-6:]}",
        )
    finally:
        cloud.release_claim(publication_id, paper_id, claim.claim_id)
