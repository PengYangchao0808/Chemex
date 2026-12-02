"""Import, media, source-page, export and patch routes (TASKBOOK 3.3).

Media and downloads use native HTTP bodies (``FileResponse`` / ZIP), everything
else uses the ``{ok:true,value}`` envelope. Every export format uses the same
V1 exporter / RDKit implementation as the CLI and DSH bridge; no route emits a
look-alike dataset or silently includes unreviewed proposals/journal entries.
"""

from __future__ import annotations

import io
import json
import tempfile
import zipfile
from pathlib import Path
from typing import Any

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response

from ..publication import PublicationError, apply_patch, export_reviewed, preview_patch
from ..publication.manifest import read_publication
from ..publication.snapshot import paper_digest
from ..review.errors import ReviewError
from ..workspace import canonical_json, sha256_hex, utc_now
from ..workspace.import_v1 import ImportValidationError, import_v1_package_bytes
from ..workspace.paths import PathEscapeError, safe_segment
from .errors import ok
from .paging import paginate, parse_limit, parse_query
from .routes import API_PREFIX, _ref, _require_paper, _require_project

__all__ = ["SUPPORTED_EXPORTS", "UNSUPPORTED_EXPORTS", "export_archive", "register_content_routes"]

#: The single frozen ExportFormat list shared by Web, CLI and the DSH bridge.
SUPPORTED_EXPORTS = ("review-package", "experiments", "ml-dataset", "rph", "xlsx", "verified-sdf")
#: Kept as a public compatibility name; no frozen format is rejected as unsupported.
UNSUPPORTED_EXPORTS: dict[str, str] = {}

_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".json": "application/json",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def register_content_routes(app: FastAPI, workspace) -> None:
    @app.exception_handler(PublicationError)
    async def _publication_error(_request: Request, error: PublicationError) -> JSONResponse:
        return JSONResponse({"ok": False, "error": error.to_body()}, status_code=error.status)

    @app.post(f"{API_PREFIX}/projects/{{project_id}}/imports")
    async def import_package(project_id: str, package: UploadFile = File(...)):
        try:
            project_id = safe_segment(project_id, kind="project_id")
        except PathEscapeError as error:
            raise ReviewError("invalid_payload", str(error)) from None
        _require_project(workspace, project_id)
        data = await package.read()
        try:
            result = import_v1_package_bytes(
                workspace,
                data,
                project_id,
                filename=package.filename or "package.json",
            )
        except ImportValidationError as error:
            raise ReviewError("invalid_payload", str(error)) from None
        return ok(
            {
                "import_id": result["import_id"],
                "paper_id": result["paper_id"],
                "seq": result["seq"],
            }
        )

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/media/{{media_id}}")
    async def read_media(project_id: str, paper_id: str, media_id: str):
        ref = _ref(project_id, paper_id)
        path = _media_path(workspace, ref, media_id)
        return FileResponse(
            path,
            media_type=_MEDIA_TYPES.get(path.suffix, "application/octet-stream"),
            filename=path.name,
        )

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/sources/{{source_id}}/pages/{{page}}")
    async def read_source_page(project_id: str, paper_id: str, source_id: str, page: int):
        from ..document.pdf import page_png

        ref = _ref(project_id, paper_id)
        source = _source(workspace, ref, source_id)
        if not source.get("sha256"):
            raise ReviewError("not_found", f"source {source_id!r} has no attached bytes")
        pdf = workspace.content_path(ref["project_id"], ref["paper_id"], "source", source["sha256"])
        if not pdf.is_file():
            raise ReviewError("not_found", f"source file for {source_id!r} is not attached")
        png, _width, _height = page_png(pdf, page)
        return Response(content=png, media_type="image/png")

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/exports/{{format}}")
    async def export_project(
        project_id: str,
        format: str,
        verified_only: bool = True,
        cursor: str | None = None,
        limit: str | None = None,
    ):
        parse_query(
            {"cursor": cursor, "limit": limit, "verified_only": verified_only},
            ("cursor", "limit", "verified_only"),
        )
        try:
            project_id = safe_segment(project_id, kind="project_id")
        except PathEscapeError as error:
            raise ReviewError("invalid_payload", str(error)) from None
        _require_project(workspace, project_id)
        archive = export_archive(
            workspace,
            project_id,
            format,
            verified_only=verified_only,
            cursor=cursor,
            limit=limit,
        )
        return Response(
            content=archive,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{project_id}-{format}.zip"'},
        )

    @app.post(f"{API_PREFIX}/chem/render")
    async def chem_render(body: dict[str, Any]):
        from ..document.render import render_request

        return ok(render_request(body))

    @app.get(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/patch")
    async def export_patch(project_id: str, paper_id: str, publication_id: str | None = None):
        """Export local decisions against a real published JCS paper baseline."""
        ref = _ref(project_id, paper_id)
        state = workspace.paper_state(ref)
        _require_paper(workspace, ref)
        publication = _resolve_patch_publication(workspace, paper_id, publication_id)
        entry = publication.paper_entry(paper_id)
        snapshot = entry["paper_snapshot_sha256"]
        stored_paper = publication.directory / "snapshots" / f"{paper_id}.paper.json"
        if not stored_paper.is_file() or paper_digest(json.loads(stored_paper.read_text(encoding="utf-8"))) != snapshot:
            raise PublicationError("baseline_mismatch", "the local publication snapshot digest cannot be verified")
        events = list(state.events.values())
        patch_identity = canonical_json(
            {"publication_id": publication.publication_id, "paper_snapshot_sha256": snapshot, "events": events}
        )
        return ok(
            {
                "project_id": ref["project_id"],
                "paper_id": ref["paper_id"],
                "schema_version": "2.0.0",
                "patch_id": f"pat_{sha256_hex(patch_identity)[:16]}",
                "publication_id": publication.publication_id,
                "paper_snapshot_sha256": snapshot,
                "exported_at": utc_now(),
                "events": events,
            }
        )

    @app.post(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/patch/import")
    async def import_patch(project_id: str, paper_id: str, request: Request, dry_run: bool = False):
        """Preview or atomically apply exactly the CLI publication.patch path."""
        ref = _ref(project_id, paper_id)
        _require_paper(workspace, ref)
        try:
            patch = await request.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            raise PublicationError("invalid_payload", "Patch must be a JSON object") from None
        operation = preview_patch if dry_run else apply_patch
        result = operation(workspace, patch, project_id=ref["project_id"], paper_id=ref["paper_id"])
        return ok(result)


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _source(workspace, ref: dict[str, str], source_id: str) -> dict[str, Any]:
    paper = _require_paper(workspace, ref)
    for source in paper.get("sources") or []:
        if source.get("source_id") == source_id:
            return source
    raise ReviewError("not_found", f"source {source_id!r} does not exist on this paper")


def _media_path(workspace, ref: dict[str, str], media_id: str):
    state = workspace.paper_state(ref)
    paper = state.paper or {}
    for source in paper.get("sources") or []:
        if source.get("media_id") == media_id and source.get("sha256"):
            path = workspace.content_path(ref["project_id"], ref["paper_id"], "source", source["sha256"])
            if path.is_file():
                return path
    for reaction in state.reactions.values():
        for crop in reaction.get("source_crops") or []:
            if crop.get("media_id") == media_id and crop.get("sha256"):
                path = workspace.content_path(ref["project_id"], ref["paper_id"], "crops", crop["sha256"])
                if path.is_file():
                    return path
    raise ReviewError("not_found", f"media {media_id!r} is not attached to this paper")


def _resolve_patch_publication(workspace, paper_id: str, publication_id: str | None):
    """Resolve one committed publication that actually contains this paper."""
    if publication_id:
        publication = read_publication(workspace, publication_id)
        publication.paper_entry(paper_id)
        return publication
    candidates = []
    root = Path(workspace.root) / "publications"
    if root.is_dir():
        for record_path in root.glob("*/publication.json"):
            try:
                publication = read_publication(workspace, record_path.parent.name)
                publication.paper_entry(paper_id)
            except PublicationError:
                continue
            candidates.append(publication)
    if not candidates:
        raise PublicationError(
            "baseline_mismatch",
            "no committed publication contains this paper; publish before exporting a patch",
        )
    return max(candidates, key=lambda item: (item.committed_at or item.captured_at, item.publication_id))


def export_archive(
    workspace,
    project_id: str,
    format: str,
    *,
    verified_only: bool = True,
    cursor: str | None = None,
    limit: str | None = None,
    archive_journal: bool = False,
) -> bytes:
    """ZIP the real downstream export for Web and ``chemex-local export``.

    Full journals are never implicit provenance. They are archived only when an
    internal caller explicitly requests ``archive_journal=True``; proposals are
    not part of any downstream dataset export.
    """
    try:
        project_id = safe_segment(project_id, kind="project_id")
    except PathEscapeError as error:
        raise ReviewError("invalid_payload", str(error)) from None
    project = _require_project(workspace, project_id)
    if format not in SUPPORTED_EXPORTS:
        raise PublicationError(
            "invalid_payload", f"unknown export format {format!r}", supported=list(SUPPORTED_EXPORTS)
        )
    return _export_archive(
        workspace, project, format, verified_only, cursor, limit, archive_journal=archive_journal
    )


def _export_archive(
    workspace,
    project: dict[str, Any],
    format: str,
    verified_only: bool,
    cursor,
    limit,
    *,
    archive_journal: bool = False,
) -> bytes:
    project_id = project["project_id"]
    papers = paginate(workspace.list_papers(project_id), cursor, parse_limit(limit))["items"]
    files: dict[str, bytes] = {}
    exports_root = Path(workspace.root) / "exports"
    exports_root.mkdir(parents=True, exist_ok=True)
    # Keep the real V1 output beside the ZIP so absolute paths in its native
    # manifests remain valid after the HTTP response has been sent.
    archive_root = Path(tempfile.mkdtemp(prefix=f"archive-{format}-", dir=exports_root))
    for paper in papers:
        paper_id = paper["paper_id"]
        exported = export_reviewed(
            workspace,
            project_id,
            paper_id,
            formats=(format,),
            verified_only=verified_only,
            out_dir=str(archive_root / paper_id),
        )
        output = Path(exported["out_dir"])
        for path in sorted(output.rglob("*")):
            if path.is_file():
                files[f"papers/{paper_id}/{path.relative_to(output).as_posix()}"] = path.read_bytes()
        if archive_journal:
            journal = workspace.journal_path(project_id, paper_id)
            if journal.is_file():
                files[f"papers/{paper_id}/review_log.jsonl"] = journal.read_bytes()
    manifest = {
        "schema_version": "2.0.0",
        "format": format,
        "project_id": project_id,
        "verified_only": verified_only,
        "journal_archive": "full" if archive_journal else "excluded",
        "exported_at": utc_now(),
        "files": [
            {"path": path, "sha256": sha256_hex(payload), "bytes": len(payload)}
            for path, payload in sorted(files.items())
        ],
    }
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", _json_bytes(manifest))
        for path, payload in sorted(files.items()):
            archive.writestr(path, payload)
    return buffer.getvalue()


def _json_bytes(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
