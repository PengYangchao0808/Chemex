"""``publish`` — consistent snapshot → content-addressed assets → commit (W3-C).

Order of operations is the whole point of this module:

1. capture one consistent snapshot under the workspace writer lock,
2. build + contract-validate the immutable publication manifest,
3. upload **every** media byte by its SHA-256 (any failure aborts the publish),
4. only then ``commit`` the publication.

If step 3 raises, ``commit`` is never sent: an unreferenced content-addressed
object is harmless, a committed publication with a missing crop is not.
"""

from __future__ import annotations

from typing import Any, Protocol

from ..workspace.hashing import sha256_hex, utc_now
from .errors import PublicationError
from .manifest import (
    PublishedRecord,
    build_publication,
    mark_committed,
    read_publication,
    write_pending_publication,
)
from .snapshot import PAGE_DPI, capture_snapshot, json_text


class PublicationClient(Protocol):
    """The cloud side of a publish (W3-A's Worker, or the test stub).

    ``put_asset`` is content-addressed: the callee must reject a payload whose
    SHA-256 is not *digest*. ``commit`` must only accept a manifest whose
    ``media_ids`` were all uploaded for that publication.
    """

    def put_asset(self, publication_id: str, media_id: str, digest: str, payload: bytes) -> dict[str, Any]:
        ...

    def commit(self, publication_id: str, commit: dict[str, Any]) -> dict[str, Any]:
        ...


def publish(
    workspace: Any,
    project_id: str,
    *,
    paper_ids: list[str] | None = None,
    client: PublicationClient | None = None,
    dry_run: bool = False,
    page_dpi: int = PAGE_DPI,
    page_renderer: Any = None,
) -> dict[str, Any]:
    """Publish a project (or a subset of its papers) and return a JSON-safe result."""
    snapshot = capture_snapshot(
        workspace,
        project_id,
        paper_ids,
        page_dpi=page_dpi,
        page_renderer=page_renderer,
    )
    publication_id, commit = build_publication(snapshot)
    commit_sha256 = sha256_hex(json_text(commit).encode("utf-8"))
    assets = sorted(snapshot.assets, key=lambda asset: (asset.media_id, asset.sha256))
    asset_bytes = sum(len(asset.payload) for asset in assets)
    result: dict[str, Any] = {
        "publication_id": publication_id,
        "dry_run": dry_run,
        "project_id": snapshot.project["project_id"],
        "paper_ids": [paper.paper_id for paper in snapshot.papers],
        "snapshot_sha256": {
            paper.paper_id: paper.paper_snapshot_sha256 for paper in snapshot.papers
        },
        "seq": snapshot.seq_by_paper,
        "asset_count": len(assets),
        "asset_bytes": asset_bytes,
        "assets": [asset.descriptor() for asset in assets],
        "commit_sha256": commit_sha256,
        "warnings": list(snapshot.warnings),
        "committed": False,
        "committed_at": None,
        "already_published": False,
    }
    if dry_run:
        result["manifest"] = commit
        return result

    if client is None:
        raise PublicationError("invalid_payload", "publishing needs a cloud client (or dry_run=True)")

    try:
        existing = read_publication(workspace, publication_id, require_committed=False)
    except PublicationError as error:
        if error.code != "publication_unknown":
            raise
        existing = None
    else:
        if existing.manifest_sha256 and existing.manifest_sha256 != commit_sha256:
            raise PublicationError(
                "publication_conflict",
                f"publication {publication_id!r} already has a different local manifest",
                expected=existing.manifest_sha256,
                actual=commit_sha256,
            )
        if existing.status == "committed":
            result.update(
                committed=True,
                committed_at=existing.committed_at,
                already_published=True,
                asset_count=len(existing.assets),
            )
            return result

    uploaded: dict[str, str] = {}
    for asset in assets:
        try:
            receipt = client.put_asset(publication_id, asset.media_id, asset.sha256, asset.payload)
        except Exception as error:  # noqa: BLE001 - any transport failure aborts the publish
            raise PublicationError(
                "asset_upload_failed",
                f"asset {asset.media_id} ({asset.sha256[:12]}…) could not be uploaded: {error}",
                publication_id=publication_id,
                media_id=asset.media_id,
                sha256=asset.sha256,
                uploaded=len(uploaded),
                total=len(assets),
            ) from error
        stored = (receipt or {}).get("sha256")
        if stored is not None and stored != asset.sha256:
            raise PublicationError(
                "asset_upload_failed",
                f"cloud stored {asset.media_id} under a different digest",
                media_id=asset.media_id,
                expected=asset.sha256,
                actual=stored,
                uploaded=len(uploaded),
                total=len(assets),
            )
        uploaded[asset.media_id] = asset.sha256

    missing = [asset.media_id for asset in assets if asset.media_id not in uploaded]
    if missing:  # pragma: no cover - defensive: the loop above raises first
        raise PublicationError("asset_upload_failed", "not every asset was uploaded", missing=missing)

    write_pending_publication(workspace, snapshot, publication_id, commit)

    try:
        receipt = client.commit(publication_id, commit)
    except Exception as error:  # noqa: BLE001 - commit failure must not look like success
        raise PublicationError(
            "commit_failed",
            f"publication {publication_id!r} was uploaded but not committed: {error}",
            publication_id=publication_id,
            uploaded=len(uploaded),
            total=len(assets),
        ) from error

    receipt = receipt or {}
    if receipt.get("publication_id") not in (None, publication_id):
        raise PublicationError(
            "commit_failed",
            "the cloud acknowledged a different publication id",
            expected=publication_id,
            actual=receipt.get("publication_id"),
        )
    committed_at = receipt.get("committed_at") or utc_now()
    record: PublishedRecord = mark_committed(
        workspace, publication_id, committed_at=committed_at, receipt=receipt
    )
    result.update(
        committed=True,
        committed_at=record.committed_at,
        local_record=str(record.directory),
    )
    return result


def publication_status(workspace: Any, publication_id: str) -> dict[str, Any]:
    """Return the local record of a publication (used by the CLI/tests)."""
    record = read_publication(workspace, publication_id, require_committed=False)
    return {
        "publication_id": record.publication_id,
        "status": record.status,
        "committed_at": record.committed_at,
        "captured_at": record.captured_at,
        "manifest_sha256": record.manifest_sha256,
        "asset_count": len(record.assets),
        "papers": [
            {
                "paper_id": (entry.get("paper") or {}).get("paper_id"),
                "seq": entry.get("seq"),
                "paper_snapshot_sha256": entry.get("paper_snapshot_sha256"),
                "media_ids": entry.get("media_ids") or [],
            }
            for entry in record.commit.get("papers") or []
        ],
        "warnings": record.warnings,
        "directory": str(record.directory),
    }
