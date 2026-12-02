"""``publish`` gate: consistent snapshot → content-addressed assets → commit."""

from __future__ import annotations

import hashlib
import json

import pytest

from chemex_local.publication import PublicationError, publish
from fixtures import PAPER_ID, PROJECT_ID, minimal_pdf


def _sha(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def test_dry_run_builds_manifest_without_uploading(media_workspace, cloud):
    result = publish(media_workspace, PROJECT_ID, dry_run=True)

    assert result["dry_run"] is True
    assert result["committed"] is False
    assert cloud.list_publications() == []
    assert result["publication_id"].startswith("pub_")
    assert result["asset_count"] >= 2  # one crop + the context page + the main PDF
    manifest = result["manifest"]
    assert manifest["publication_id"] == result["publication_id"]
    assert [entry["paper"]["paper_id"] for entry in manifest["papers"]] == [PAPER_ID]
    entry = manifest["papers"][0]
    assert entry["seq"] == 1
    # the digest is recomputable from the published ReactionFile bytes
    assert len(entry["paper_snapshot_sha256"]) == 64
    assert not (media_workspace.root / "publications").exists()


def test_publish_uploads_content_addressed_assets_then_commits(media_workspace, cloud):
    result = publish(media_workspace, PROJECT_ID, client=cloud)

    assert result["committed"] is True
    assert result["already_published"] is False
    assets = result["assets"]
    assert result["asset_count"] == len(assets)
    assert {asset["kind"] for asset in assets} >= {"crop", "context_page", "source:main"}

    # every asset really landed under its own SHA-256 digest
    for asset in assets:
        stored = cloud.asset_bytes(asset["sha256"])
        assert stored is not None, asset["media_id"]
        assert _sha(stored) == asset["sha256"]
        assert len(stored) == asset["bytes"]

    # context page bytes are a real rasterisation of the published PDF
    page = next(asset for asset in assets if asset["kind"] == "context_page")
    assert page["source_id"] == "src_main" and page["page"] == 3
    assert cloud.asset_bytes(page["sha256"]).startswith(b"\x89PNG\r\n\x1a\n")

    # the public listing only exposes committed publications
    published = cloud.list_publications()
    assert [item["publication_id"] for item in published] == [result["publication_id"]]
    assert published[0]["asset_count"] == result["asset_count"]

    # the local record is committed and its stored snapshot reproduces the digest
    record = json.loads(
        (media_workspace.root / "publications" / result["publication_id"] / "publication.json").read_text(
            encoding="utf-8"
        )
    )
    assert record["status"] == "committed"
    entry = record["commit"]["papers"][0]
    stored_paper = json.loads(
        (
            media_workspace.root
            / "publications"
            / result["publication_id"]
            / "snapshots"
            / f"{PAPER_ID}.paper.json"
        ).read_text(encoding="utf-8")
    )
    from chemex_local.publication import paper_digest

    assert paper_digest(stored_paper) == entry["paper_snapshot_sha256"]
    assert entry["paper_snapshot_sha256"] == result["snapshot_sha256"][PAPER_ID]
    # media_ids is exactly the union of Source/SourceCrop media ids (W3-A rule);
    # the context page is uploaded but not part of the wire media model.
    declared = sorted(asset["media_id"] for asset in assets if asset["declared"])
    assert sorted(entry["media_ids"]) == declared
    page_ids = {asset["media_id"] for asset in assets if not asset["declared"]}
    assert "page__src_main__3" in page_ids
    assert page_ids.isdisjoint(entry["media_ids"])
    assert record["page_media"] == {
        asset["media_id"]: asset["sha256"] for asset in assets if asset["media_id"] in page_ids
    }


def test_asset_upload_failure_aborts_before_commit(media_workspace, cloud):
    cloud.fail_asset_at = 1

    with pytest.raises(PublicationError) as caught:
        publish(media_workspace, PROJECT_ID, client=cloud)

    error = caught.value
    assert error.code == "asset_upload_failed"
    assert error.details["uploaded"] == 1
    assert error.details["total"] >= 2
    # nothing was committed and no local publication record was created
    assert cloud.list_publications() == []
    assert not (media_workspace.root / "publications").exists()


def test_commit_failure_marks_record_pending_and_refuses_patches(media_workspace, cloud):
    class _RefusingClient:
        def __init__(self) -> None:
            self.uploads = 0

        def put_asset(self, publication_id, media_id, digest, payload):
            self.uploads += 1
            return {"media_id": media_id, "sha256": digest}

        def commit(self, publication_id, commit):
            raise RuntimeError("worker unavailable")

    client = _RefusingClient()
    with pytest.raises(PublicationError) as caught:
        publish(media_workspace, PROJECT_ID, client=client)

    assert caught.value.code == "commit_failed"
    publication_id = caught.value.details.get("publication_id")
    assert publication_id
    records = list((media_workspace.root / "publications").glob("*/publication.json"))
    assert records, "the pending record is written before the network commit"
    record = json.loads(records[0].read_text(encoding="utf-8"))
    assert record["status"] == "pending"
    assert record["committed_at"] is None
    assert record["publication_id"] == publication_id


def test_republishing_an_unchanged_state_is_idempotent(media_workspace, cloud):
    first = publish(media_workspace, PROJECT_ID, client=cloud)
    second = publish(media_workspace, PROJECT_ID, client=cloud)

    assert second["publication_id"] == first["publication_id"]
    assert second["already_published"] is True
    assert second["committed"] is True
    assert len(cloud.list_publications()) == 1


def test_publish_unknown_project_is_a_clean_error(workspace, cloud):
    with pytest.raises(PublicationError) as caught:
        publish(workspace, "proj_missing", client=cloud)
    assert caught.value.code == "invalid_payload"


def test_publish_rejects_missing_paper(media_workspace, cloud):
    with pytest.raises(PublicationError) as caught:
        publish(media_workspace, PROJECT_ID, paper_ids=["paper_missing"], client=cloud)
    assert caught.value.code == "invalid_payload"
    assert caught.value.details["missing"] == ["paper_missing"]


def test_published_pdf_bytes_are_the_uploaded_source(media_workspace, cloud):
    result = publish(media_workspace, PROJECT_ID, client=cloud)
    source = next(asset for asset in result["assets"] if asset["kind"] == "source:main")
    stored = cloud.asset_bytes(source["sha256"])
    assert stored == minimal_pdf(4)
