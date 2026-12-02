"""Consistent snapshots of a local workspace for publication (W3-C).

A publication must represent *one* committed state of a paper, never a torn read
of ``paper.json`` / ``reactions.json`` that a concurrent review command wrote
between two file reads. The workspace's writer lock is the single writer
serialisation point (TASKBOOK §3.1), so the snapshot is captured while holding
that lock and then materialised into immutable bytes.

Snapshot digest convention: ``paper_snapshot_sha256 = sha256(canonicalJson(paper))``
(RFC 8785 JCS), which is what W3-A's Durable Object recomputes and enforces at
``POST /publications/{id}/commit``. W0-A's frozen ``patch-conflict.json`` used the
pretty-printed ``ReactionFile`` file digest instead; see
``docs/chemex-v2/status/W3-C.md`` for the reconciliation request.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..workspace.hashing import canonical_json, sha256_hex, utc_now
from ..workspace.paths import safe_segment
from .errors import PublicationError

SCHEMA_VERSION = "2.0.0"

#: Default raster DPI for context pages published next to a crop.
PAGE_DPI = 150


def json_text(value: Any) -> str:
    """The one serialiser used for every published/snapshot document."""
    return json.dumps(value, ensure_ascii=False, indent=2) + "\n"


def reactions_document(state: Any) -> dict[str, Any]:
    """The ReactionFile document of one paper projection.

    Key order matters: it is the order ``serialize_projection`` writes and the
    order the W0-A fixture used, so the digest is reproducible across
    Python/Node.
    """
    return {
        "project_id": state.project_id,
        "paper_id": state.paper_id,
        "schema_version": SCHEMA_VERSION,
        "seq": state.seq,
        "reactions": list(state.reactions.values()),
        "proposals": list(state.proposals.values()),
    }


def paper_digest(paper: dict[str, Any]) -> str:
    """``paper_snapshot_sha256`` — the wire convention: ``sha256(JCS(paper))``.

    W3-A's DO validates exactly this at publication commit and echoes it as the
    patch baseline, so the local side must use the same function.
    """
    return sha256_hex(canonical_json(paper))


def snapshot_digest(document: dict[str, Any]) -> str:
    """SHA-256 of the pretty ReactionFile text (audit digest, not the wire one).

    Kept because it makes the stored ``<paper>.reactions.json`` byte-reproducible
    (the same convention W0-A used for its frozen fixtures).
    """
    return sha256_hex(json_text(document).encode("utf-8"))


@dataclass
class MediaAsset:
    """One content-addressed bytes object a publication references."""

    media_id: str
    kind: str
    sha256: str
    payload: bytes
    source_id: str | None = None
    page: int | None = None
    crop_id: str | None = None
    #: ``True`` when the wire model references this media id (Source/SourceCrop),
    #: which is exactly the set the cloud accepts in ``media_ids``.
    declared: bool = True

    def descriptor(self) -> dict[str, Any]:
        return {
            "media_id": self.media_id,
            "kind": self.kind,
            "sha256": self.sha256,
            "bytes": len(self.payload),
            "source_id": self.source_id,
            "page": self.page,
            "crop_id": self.crop_id,
            "declared": self.declared,
        }


@dataclass
class SnapshotPaper:
    """Immutable view of one paper at publication time."""

    paper: dict[str, Any]
    reactions: list[dict[str, Any]]
    document: dict[str, Any]
    seq: int
    paper_snapshot_sha256: str
    media_ids: list[str] = field(default_factory=list)
    #: audit digest of the pretty ReactionFile text stored next to the record
    document_sha256: str = ""

    @property
    def paper_id(self) -> str:
        return self.paper["paper_id"]

    def commit_entry(self) -> dict[str, Any]:
        return {
            "paper": self.paper,
            "reactions": self.reactions,
            "seq": self.seq,
            "paper_snapshot_sha256": self.paper_snapshot_sha256,
            "media_ids": list(self.media_ids),
        }

    def snapshot_files(self) -> dict[str, bytes]:
        """The bytes that make the digest re-checkable after the fact."""
        return {
            f"{self.paper_id}.reactions.json": json_text(self.document).encode("utf-8"),
            f"{self.paper_id}.paper.json": json_text(self.paper).encode("utf-8"),
        }


@dataclass
class WorkspaceSnapshot:
    project: dict[str, Any]
    papers: list[SnapshotPaper]
    assets: list[MediaAsset]
    warnings: list[str] = field(default_factory=list)
    captured_at: str = ""
    seq_by_paper: dict[str, int] = field(default_factory=dict)


def _paper_ids(workspace: Any, project_id: str) -> list[str]:
    directory = workspace.project_dir(project_id) / "papers"
    if not directory.is_dir():
        return []
    return sorted(child.name for child in directory.iterdir() if child.is_dir())


def _asset_bytes(path: Path) -> bytes | None:
    return path.read_bytes() if path.is_file() else None


def _page_assets(
    workspace: Any,
    ref: dict[str, str],
    paper: dict[str, Any],
    reactions: list[dict[str, Any]],
    warnings: list[str],
    *,
    dpi: int,
    page_renderer: Any,
) -> list[MediaAsset]:
    """Render the context pages the crops/anchors of this paper point at."""
    sources = {source.get("source_id"): source for source in paper.get("sources") or []}
    wanted: dict[tuple[str, int], str] = {}
    for reaction in reactions:
        anchors: list[tuple[str | None, int | None, str | None]] = []
        for crop in reaction.get("source_crops") or []:
            anchors.append((crop.get("source_id"), crop.get("page"), crop.get("crop_id")))
        for evidence in reaction.get("evidence") or []:
            anchor = evidence.get("anchor") or {}
            if anchor.get("kind") == "page":
                anchors.append((evidence.get("source_id"), anchor.get("page"), None))
        for source_id, page, crop_id in anchors:
            if not isinstance(page, int) or page < 1:
                continue
            if source_id is None:
                # A page anchor without a resolved source cannot be rendered
                # honestly; the crop itself is still published.
                warnings.append(f"page anchor without source on {reaction.get('reaction_id')}")
                continue
            wanted[(source_id, page)] = crop_id or wanted.get((source_id, page), "")

    assets: list[MediaAsset] = []
    for (source_id, page), _crop_id in sorted(wanted.items()):
        source = sources.get(source_id) or {}
        digest = source.get("sha256")
        if not isinstance(digest, str):
            warnings.append(f"context page {source_id}#{page}: source carries no sha256")
            continue
        pdf = workspace.content_path(ref["project_id"], ref["paper_id"], "source", digest)
        if not pdf.is_file():
            warnings.append(f"context page {source_id}#{page}: source bytes missing at {pdf.name}")
            continue
        try:
            payload, _width, _height = page_renderer(pdf, page, dpi=dpi)
        except Exception as error:  # noqa: BLE001 - reported, never fabricated
            warnings.append(f"context page {source_id}#{page}: render failed ({type(error).__name__})")
            continue
        assets.append(
            MediaAsset(
                media_id=f"page__{source_id}__{page}",
                kind="context_page",
                sha256=hashlib.sha256(payload).hexdigest(),
                payload=payload,
                source_id=source_id,
                page=page,
                declared=False,
            )
        )
    return assets


def _default_page_renderer(pdf: Path, page: int, *, dpi: int = PAGE_DPI) -> tuple[bytes, int, int]:
    from ..document.pdf import page_png

    return page_png(pdf, page, dpi=dpi)


def collect_media(
    workspace: Any,
    project_id: str,
    papers: list[SnapshotPaper],
    *,
    page_dpi: int = PAGE_DPI,
    page_renderer: Any = None,
) -> tuple[list[MediaAsset], list[str]]:
    """Collect crop bytes, attached source bytes and context pages per paper.

    Only bytes that actually exist in the workspace are published: a declared
    sha256 without stored bytes is a warning, never an invented asset.
    """
    renderer = page_renderer or _default_page_renderer
    assets: list[MediaAsset] = []
    warnings: list[str] = []
    for snapshot_paper in papers:
        ref = {"project_id": project_id, "paper_id": snapshot_paper.paper_id}
        paper = snapshot_paper.paper
        per_paper: list[MediaAsset] = []

        for source in paper.get("sources") or []:
            digest = source.get("sha256")
            media_id = source.get("media_id")
            if media_id is None:
                # The wire model can only reference media through Source.media_id;
                # an anonymous source (e.g. the p05 workbook) is not publishable
                # and W3-A's commit would refuse to declare it.
                continue
            if not isinstance(digest, str):
                raise PublicationError(
                    "invalid_payload",
                    f"source {source.get('source_id')!r} has a media_id but no sha256, so it cannot be published",
                    paper_id=snapshot_paper.paper_id,
                )
            payload = _asset_bytes(workspace.content_path(project_id, snapshot_paper.paper_id, "source", digest))
            if payload is None:
                raise PublicationError(
                    "invalid_payload",
                    f"source {source.get('source_id')!r} references media that is not stored in the workspace",
                    paper_id=snapshot_paper.paper_id,
                    media_id=media_id,
                    sha256=digest,
                )
            per_paper.append(
                MediaAsset(
                    media_id=str(media_id),
                    kind=f"source:{source.get('kind') or 'file'}",
                    sha256=digest,
                    payload=payload,
                    source_id=source.get("source_id"),
                )
            )

        for reaction in snapshot_paper.reactions:
            for crop in reaction.get("source_crops") or []:
                digest = crop.get("sha256")
                media_id = crop.get("media_id")
                if media_id is None:
                    continue
                if not isinstance(digest, str):
                    raise PublicationError(
                        "invalid_payload",
                        f"crop {crop.get('crop_id')!r} has a media_id but no sha256, so it cannot be published",
                        paper_id=snapshot_paper.paper_id,
                    )
                payload = _asset_bytes(workspace.content_path(project_id, snapshot_paper.paper_id, "crops", digest))
                if payload is None:
                    raise PublicationError(
                        "invalid_payload",
                        f"crop {crop.get('crop_id')!r} references media that is not stored in the workspace",
                        paper_id=snapshot_paper.paper_id,
                        media_id=media_id,
                        sha256=digest,
                    )
                per_paper.append(
                    MediaAsset(
                        media_id=str(media_id),
                        kind="crop",
                        sha256=digest,
                        payload=payload,
                        crop_id=crop.get("crop_id"),
                        source_id=crop.get("source_id"),
                        page=crop.get("page"),
                    )
                )

        per_paper.extend(
            _page_assets(
                workspace,
                ref,
                paper,
                snapshot_paper.reactions,
                warnings,
                dpi=page_dpi,
                page_renderer=renderer,
            )
        )

        by_digest: dict[str, MediaAsset] = {}
        for asset in per_paper:
            by_digest.setdefault(f"{asset.kind}:{asset.sha256}", asset)
        unique = sorted(by_digest.values(), key=lambda asset: (asset.media_id, asset.sha256))
        snapshot_paper.media_ids = [asset.media_id for asset in unique if asset.declared]
        assets.extend(unique)
    return assets, warnings


def capture_snapshot(
    workspace: Any,
    project_id: str,
    paper_ids: list[str] | None = None,
    *,
    page_dpi: int = PAGE_DPI,
    page_renderer: Any = None,
    include_media: bool = True,
) -> WorkspaceSnapshot:
    """Capture one consistent view of a project's papers under the writer lock."""
    project_id = safe_segment(project_id, kind="project_id")
    project = workspace.read_project(project_id)
    if project is None:
        raise PublicationError("invalid_payload", f"project {project_id!r} does not exist")

    requested = None if paper_ids is None else [safe_segment(item, kind="paper_id") for item in paper_ids]
    available = _paper_ids(workspace, project_id)
    if requested is None:
        requested = available
    missing = [paper_id for paper_id in requested if paper_id not in available]
    if missing:
        raise PublicationError("invalid_payload", f"paper(s) not found in project {project_id!r}", missing=missing)
    if not requested:
        raise PublicationError("invalid_payload", f"project {project_id!r} has no papers to publish")

    papers: list[SnapshotPaper] = []
    seq_by_paper: dict[str, int] = {}
    with workspace.lock:
        # ``_state_locked`` is the lock-free variant of ``paper_state``; calling
        # the public accessor here would re-enter the non-reentrant writer lock.
        for paper_id in requested:
            state = workspace._state_locked(project_id, paper_id)  # noqa: SLF001
            if state.paper is None:
                raise PublicationError("invalid_payload", f"paper {paper_id!r} has no committed snapshot")
            document = reactions_document(state)
            paper = json.loads(json_text(state.paper))
            papers.append(
                SnapshotPaper(
                    paper=paper,
                    reactions=json.loads(json_text(list(state.reactions.values()))),
                    document=document,
                    seq=state.seq,
                    paper_snapshot_sha256=paper_digest(paper),
                    document_sha256=snapshot_digest(document),
                )
            )
            seq_by_paper[paper_id] = state.seq

    warnings: list[str] = []
    assets: list[MediaAsset] = []
    if include_media:
        assets, warnings = collect_media(
            workspace, project_id, papers, page_dpi=page_dpi, page_renderer=page_renderer
        )
    return WorkspaceSnapshot(
        project=project,
        papers=papers,
        assets=assets,
        warnings=warnings,
        captured_at=utc_now(),
        seq_by_paper=seq_by_paper,
    )
