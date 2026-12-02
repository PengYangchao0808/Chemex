"""Immutable publication manifests (W3-C).

A publication commit is the object the cloud stores and the reader lists. It is
validated against the frozen v2 schema ``api.publish-commit.schema.json``
*before* any asset is uploaded, and it is written locally as an immutable record
so a later patch can prove which snapshot it was exported from.

Layout under the workspace root (never inside ``projects/`` so a reader can
enumerate publications without replaying journals)::

    publications/<publication_id>/publication.json
    publications/<publication_id>/snapshots/<paper>.reactions.json
    publications/<publication_id>/snapshots/<paper>.paper.json
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..workspace.hashing import sha256_hex
from ..workspace.paths import resolve_under, safe_segment
from .errors import PublicationError
from .snapshot import WorkspaceSnapshot, json_text

SCHEMA_VERSION = "2.0.0"
PUBLICATIONS_DIR = "publications"
COMMIT_SCHEMA = "api.publish-commit.schema.json"


def schemas_dir() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "contracts" / "v2" / "schemas"
        if (candidate / COMMIT_SCHEMA).is_file():
            return candidate
    raise FileNotFoundError(f"contracts/v2/schemas/{COMMIT_SCHEMA} not found above {Path(__file__).resolve()}")


def load_schema(name: str) -> dict[str, Any]:
    return json.loads((schemas_dir() / name).read_text(encoding="utf-8"))


def validate_commit(commit: object) -> None:
    """Validate a ``PublishCommit`` request against the frozen schema."""
    import jsonschema

    validator = jsonschema.Draft202012Validator(load_schema(COMMIT_SCHEMA))
    errors = sorted(validator.iter_errors(commit), key=lambda error: list(error.absolute_path))
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "$"
        raise PublicationError(
            "invalid_payload",
            f"publication commit is not contract-valid ({len(errors)} error(s)); first at {location}: {first.message}",
        )


def build_publication(snapshot: WorkspaceSnapshot) -> tuple[str, dict[str, Any]]:
    """Derive the deterministic publication id and the commit document.

    The id is content-addressed over the project, the committed paper entries and
    the media digests, so re-publishing an unchanged state is idempotent while a
    single reviewed byte yields a new publication.
    """
    papers = sorted(snapshot.papers, key=lambda item: item.paper_id)
    payload = {
        "schema_version": SCHEMA_VERSION,
        "project": snapshot.project,
        "papers": [paper.commit_entry() for paper in papers],
        "media": [
            {"media_id": asset.media_id, "sha256": asset.sha256, "kind": asset.kind}
            for asset in sorted(snapshot.assets, key=lambda item: (item.media_id, item.sha256))
        ],
    }
    publication_id = f"pub_{sha256_hex(json_text(payload).encode('utf-8'))[:16]}"
    commit = {
        "publication_id": publication_id,
        "project": snapshot.project,
        "papers": [paper.commit_entry() for paper in papers],
    }
    validate_commit(commit)
    return publication_id, commit


def publications_root(workspace: Any) -> Path:
    return resolve_under(Path(workspace.root), PUBLICATIONS_DIR)


def publication_dir(workspace: Any, publication_id: str) -> Path:
    return resolve_under(
        Path(workspace.root), PUBLICATIONS_DIR, safe_segment(publication_id, kind="publication_id")
    )


@dataclass
class PublishedRecord:
    """What the local workspace remembers about one publication."""

    publication_id: str
    commit: dict[str, Any]
    status: str
    committed_at: str | None
    assets: list[dict[str, Any]]
    warnings: list[str]
    captured_at: str
    directory: Path
    manifest_sha256: str
    undeclared_media: dict[str, str] = field(default_factory=dict)

    def paper_entry(self, paper_id: str) -> dict[str, Any]:
        for entry in self.commit.get("papers") or []:
            if (entry.get("paper") or {}).get("paper_id") == paper_id:
                return entry
        raise PublicationError(
            "invalid_payload",
            f"publication {self.publication_id!r} does not contain paper {paper_id!r}",
        )

    def paper_snapshot_sha256(self, paper_id: str) -> str:
        return self.paper_entry(paper_id)["paper_snapshot_sha256"]


def _record_path(directory: Path) -> Path:
    return directory / "publication.json"


def _write_immutable(path: Path, payload: bytes) -> None:
    if path.is_file() and path.read_bytes() == payload:
        return
    if path.is_file():
        raise PublicationError(
            "publication_conflict",
            f"{path.name} already exists with different bytes; a publication is immutable",
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def write_pending_publication(
    workspace: Any,
    snapshot: WorkspaceSnapshot,
    publication_id: str,
    commit: dict[str, Any],
) -> PublishedRecord:
    """Persist the publication record (status ``pending``) and its snapshot bytes.

    Written *before* the network commit so a lost commit response cannot make the
    local side unaware of the snapshot digest; ``mark_committed`` flips the
    status only after the cloud acknowledged the commit.
    """
    directory = publication_dir(workspace, publication_id)
    manifest_text = json_text(commit)
    record = {
        "publication_id": publication_id,
        "status": "pending",
        "captured_at": snapshot.captured_at,
        "committed_at": None,
        "commit": commit,
        "assets": [asset.descriptor() for asset in sorted(snapshot.assets, key=lambda a: (a.media_id, a.sha256))],
        "media_digests": {
            asset.media_id: asset.sha256 for asset in sorted(snapshot.assets, key=lambda a: (a.media_id, a.sha256))
        },
        # Context pages are uploaded content-addressed but are *not* part of the
        # v2 media model (Source/SourceCrop), so the cloud cannot declare them;
        # the mapping lives here until W3-A serves page media.
        "page_media": {
            asset.media_id: asset.sha256
            for asset in sorted(snapshot.assets, key=lambda a: (a.media_id, a.sha256))
            if not asset.declared
        },
        "warnings": list(snapshot.warnings),
        "manifest_sha256": sha256_hex(manifest_text.encode("utf-8")),
        # Audit digests of the stored ReactionFile texts (pretty JSON convention),
        # so a reader can re-verify the bytes next to the record.
        "document_sha256": {
            paper.paper_id: paper.document_sha256 for paper in snapshot.papers
        },
        "receipt": None,
    }
    directory.mkdir(parents=True, exist_ok=True)
    snapshots = directory / "snapshots"
    snapshots.mkdir(parents=True, exist_ok=True)
    for paper in snapshot.papers:
        for name, payload in paper.snapshot_files().items():
            _write_immutable(snapshots / safe_segment(name, kind="paper_id"), payload)
    _write_immutable(_record_path(directory), json_text(record).encode("utf-8"))
    return _record_from(directory, record)


def mark_committed(
    workspace: Any,
    publication_id: str,
    *,
    committed_at: str,
    receipt: dict[str, Any] | None = None,
) -> PublishedRecord:
    """Flip a pending publication to ``committed`` with the server receipt."""
    directory = publication_dir(workspace, publication_id)
    path = _record_path(directory)
    if not path.is_file():
        raise PublicationError("publication_unknown", f"publication {publication_id!r} has no local record")
    record = json.loads(path.read_text(encoding="utf-8"))
    record["status"] = "committed"
    record["committed_at"] = committed_at
    record["receipt"] = receipt or {}
    path.write_bytes(json_text(record).encode("utf-8"))
    return _record_from(directory, record)


def read_publication(workspace: Any, publication_id: str, *, require_committed: bool = True) -> PublishedRecord:
    """Load the local record of a publication (committed by default)."""
    directory = publication_dir(workspace, publication_id)
    path = _record_path(directory)
    if not path.is_file():
        raise PublicationError(
            "publication_unknown",
            f"publication {publication_id!r} was never published from this workspace",
        )
    record = json.loads(path.read_text(encoding="utf-8"))
    published = _record_from(directory, record)
    if require_committed and published.status != "committed":
        raise PublicationError(
            "publication_unknown",
            f"publication {publication_id!r} exists locally but was never committed",
            status=published.status,
        )
    return published


def _record_from(directory: Path, record: dict[str, Any]) -> PublishedRecord:
    return PublishedRecord(
        publication_id=record["publication_id"],
        commit=record["commit"],
        status=record.get("status", "pending"),
        committed_at=record.get("committed_at"),
        assets=list(record.get("assets") or []),
        warnings=list(record.get("warnings") or []),
        captured_at=record.get("captured_at") or "",
        directory=directory,
        manifest_sha256=record.get("manifest_sha256") or "",
        undeclared_media=dict(record.get("page_media") or {}),
    )
