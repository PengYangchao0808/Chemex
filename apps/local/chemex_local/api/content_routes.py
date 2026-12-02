"""Import, media, source-page, export and patch routes (TASKBOOK 3.3).

Media and downloads use native HTTP bodies (``FileResponse`` / ZIP), everything
else uses the ``{ok:true,value}`` envelope. Export formats that need the V1
downstream exporters or RDKit (``xlsx``, ``verified-sdf``) answer
``501 unsupported`` instead of emitting a look-alike file.
"""

from __future__ import annotations

import io
import json
import zipfile
from typing import Any

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.responses import FileResponse, Response

from ..review.errors import ReviewError
from ..workspace import TransactionNoop, append_guarded, canonical_json, sha256_hex, utc_now
from ..workspace.import_v1 import ImportValidationError, import_v1_package_bytes
from ..workspace.paths import PathEscapeError, safe_segment
from .errors import ok
from .paging import paginate, parse_limit, parse_query
from .routes import API_PREFIX, _ref, _require_paper, _require_project

__all__ = ["SUPPORTED_EXPORTS", "UNSUPPORTED_EXPORTS", "export_archive", "register_content_routes"]

#: Export formats the local service can honestly produce today. The other two
#: are chemistry/V1-specific and owned by W2-A (SDF) and W3-C (xlsx exporter).
SUPPORTED_EXPORTS = ("review-package", "experiments", "ml-dataset", "rph")
UNSUPPORTED_EXPORTS = {
    "xlsx": "the xlsx export is produced by the V1 exporter (W3-C); the local service does not re-implement it",
    "verified-sdf": "verified SDF needs RDKit depiction (W2-A); the local service does not fabricate structures",
}

_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".json": "application/json",
    ".xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def register_content_routes(app: FastAPI, workspace) -> None:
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
    async def export_patch(project_id: str, paper_id: str):
        ref = _ref(project_id, paper_id)
        state = workspace.paper_state(ref)
        _require_paper(workspace, ref)
        events = [
            line["body"]["payload"]
            for line in state.journal_lines
            if (line.get("body") or {}).get("kind") == "review"
        ]
        snapshot = sha256_hex(canonical_json(_reactions_document(state)))
        return ok(
            {
                "project_id": ref["project_id"],
                "paper_id": ref["paper_id"],
                "schema_version": "2.0.0",
                "patch_id": f"pat_{snapshot[:16]}",
                "publication_id": "local-unpublished",
                "paper_snapshot_sha256": snapshot,
                "exported_at": utc_now(),
                "events": events,
            }
        )

    @app.post(f"{API_PREFIX}/projects/{{project_id}}/papers/{{paper_id}}/patch/import")
    async def import_patch(project_id: str, paper_id: str, request: Request):
        ref = _ref(project_id, paper_id)
        _require_paper(workspace, ref)
        patch = await request.json()
        if not isinstance(patch, dict):
            raise ReviewError("invalid_payload", "Patch must be a JSON object")
        events = patch.get("events")
        if not isinstance(events, list):
            raise ReviewError("invalid_payload", "Patch.events must be a list")
        if patch.get("project_id") not in (None, ref["project_id"]) or patch.get("paper_id") not in (
            None,
            ref["paper_id"],
        ):
            raise ReviewError("invalid_payload", "Patch does not belong to this project/paper")
        patch_id = patch.get("patch_id")
        if not isinstance(patch_id, str) or not patch_id:
            raise ReviewError("invalid_payload", "Patch.patch_id is required")

        holder: dict[str, Any] = {}

        def builder(state):
            conflicts: list[str] = []
            duplicates: list[str] = []
            to_apply: list[dict[str, Any]] = []
            versions = {rid: reaction.get("version") for rid, reaction in state.reactions.items()}
            for event in events:
                if not isinstance(event, dict):
                    raise ReviewError("invalid_payload", "Patch.events must contain ReviewEvent objects")
                event_id = event.get("event_id")
                reaction_id = event.get("reaction_id")
                if not isinstance(event_id, str) or not isinstance(reaction_id, str):
                    raise ReviewError("invalid_payload", "every patch event needs event_id and reaction_id")
                if event.get("project_id") != ref["project_id"] or event.get("paper_id") != ref["paper_id"]:
                    conflicts.append(event_id)
                    continue
                existing = state.events.get(event_id)
                if existing is not None:
                    if canonical_json(existing) == canonical_json(event):
                        duplicates.append(event_id)
                    else:
                        conflicts.append(event_id)
                    continue
                if reaction_id not in versions:
                    conflicts.append(event_id)
                    continue
                if event.get("base_version") != versions[reaction_id]:
                    conflicts.append(event_id)
                    continue
                before = event.get("before") or {}
                after = event.get("after") or {}
                if before.get("version") != event.get("base_version") or after.get("version") != event.get(
                    "next_version"
                ):
                    conflicts.append(event_id)
                    continue
                if after.get("reaction_id") != reaction_id:
                    conflicts.append(event_id)
                    continue
                versions[reaction_id] = after["version"]
                to_apply.append(event)
            if conflicts:
                raise ReviewError(
                    "patch_conflict",
                    "the patch cannot be applied as a whole; nothing was committed",
                    conflict_event_ids=conflicts,
                )
            holder["result"] = {
                "patch_id": patch_id,
                "committed_event_ids": [event["event_id"] for event in to_apply],
                "duplicate_event_ids": duplicates,
                "seq": state.seq,
            }
            if not to_apply:
                raise TransactionNoop(holder["result"])
            return {"kind": "apply_patch", "patch_id": patch_id, "events": to_apply}

        outcome = append_guarded(workspace, ref, builder)
        result = holder["result"]
        if outcome.line is not None:
            result["seq"] = outcome.line["seq"]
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


def _reactions_document(state) -> dict[str, Any]:
    return {
        "project_id": state.project_id,
        "paper_id": state.paper_id,
        "schema_version": "2.0.0",
        "seq": state.seq,
        "reactions": list(state.reactions.values()),
        "proposals": list(state.proposals.values()),
    }


def export_archive(
    workspace,
    project_id: str,
    format: str,
    *,
    verified_only: bool = True,
    cursor: str | None = None,
    limit: str | None = None,
) -> bytes:
    """Reviewed-projection snapshot ZIP for a project (used by the HTTP route and CLI).

    Raises :class:`ReviewError` for an unknown format (``invalid_payload``) or a
    format owned by another wave (``unsupported``).
    """
    try:
        project_id = safe_segment(project_id, kind="project_id")
    except PathEscapeError as error:
        raise ReviewError("invalid_payload", str(error)) from None
    project = _require_project(workspace, project_id)
    if format in UNSUPPORTED_EXPORTS:
        raise ReviewError("unsupported", UNSUPPORTED_EXPORTS[format])
    if format not in SUPPORTED_EXPORTS:
        raise ReviewError("invalid_payload", f"unknown export format {format!r}")
    return _export_archive(workspace, project, format, verified_only, cursor, limit)


def _export_archive(workspace, project: dict[str, Any], format: str, verified_only: bool, cursor, limit) -> bytes:
    """Reviewed-projection snapshot ZIP with a SHA-256 manifest.

    This is deliberately *not* a look-alike of the V1 exporters: it contains the
    V2 documents as they are committed locally, so a consumer can verify the
    digest of exactly what was reviewed.
    """
    project_id = project["project_id"]
    papers = paginate(workspace.list_papers(project_id), cursor, parse_limit(limit))["items"]
    files: dict[str, bytes] = {}
    for paper in papers:
        ref = {"project_id": project_id, "paper_id": paper["paper_id"]}
        state = workspace.paper_state(ref)
        base = f"papers/{paper['paper_id']}"
        files[f"{base}/paper.json"] = _json_bytes(paper)
        reactions = list(state.reactions.values())
        if verified_only:
            reactions = [reaction for reaction in reactions if reaction.get("status") == "verified"]
        document = {
            "project_id": project_id,
            "paper_id": paper["paper_id"],
            "schema_version": "2.0.0",
            "seq": state.seq,
            "reactions": reactions,
            "proposals": list(state.proposals.values()),
        }
        files[f"{base}/reactions.json"] = _json_bytes(document)
        journal = workspace.journal_path(project_id, paper["paper_id"])
        if journal.is_file():
            files[f"{base}/review_log.jsonl"] = journal.read_bytes()
    manifest = {
        "schema_version": "2.0.0",
        "format": format,
        "project_id": project_id,
        "verified_only": verified_only,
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
