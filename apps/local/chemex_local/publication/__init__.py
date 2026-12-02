"""Publication bridge (W3-C): publish, patch round-trip and reviewed exports.

Public surface — the Lead wires these into ``chemex_local/api`` (see
``docs/chemex-v2/status/W3-C.md`` §集成请求):

* :func:`publish` — consistent snapshot → content-addressed assets → commit.
* :func:`preview_patch` / :func:`apply_patch` — paper-level patch replay
  (``POST R/patch/import``) with whole-patch validation.
* :func:`export_reviewed` — ``rph`` / ``ml-dataset`` / ``verified-sdf`` export of
  the post-patch snapshot through W1-C's V2→V1 bridge and the V1 exporter.
* :class:`StubCloud` — a DO-equivalent stub used until W3-A's ``apps/cloud``
  implementation is available; it is **not** the production cloud.
"""

from __future__ import annotations

from .cloud_stub import Claim, StubCloud, StubCloudError
from .errors import PublicationError
from .export import export_reviewed, verify_export_manifest
from .manifest import (
    PublishedRecord,
    build_publication,
    read_publication,
    validate_commit,
)
from .patch import PatchConflict, PatchPlan, apply_patch, plan_patch, preview_patch, validate_patch
from .publish import PublicationClient, publication_status, publish
from .snapshot import (
    MediaAsset,
    SnapshotPaper,
    WorkspaceSnapshot,
    capture_snapshot,
    json_text,
    paper_digest,
    reactions_document,
    snapshot_digest,
)

__all__ = [
    "Claim",
    "MediaAsset",
    "PatchConflict",
    "PatchPlan",
    "PublicationClient",
    "PublicationError",
    "PublishedRecord",
    "SnapshotPaper",
    "StubCloud",
    "StubCloudError",
    "WorkspaceSnapshot",
    "apply_patch",
    "build_publication",
    "capture_snapshot",
    "export_reviewed",
    "json_text",
    "paper_digest",
    "plan_patch",
    "preview_patch",
    "publication_status",
    "publish",
    "reactions_document",
    "read_publication",
    "snapshot_digest",
    "validate_commit",
    "validate_patch",
    "verify_export_manifest",
]
