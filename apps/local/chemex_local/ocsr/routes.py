"""``POST /api/v2/chem/ocsr`` — the two OCSR entries (W2-D).

Wire contract (TASKBOOK 3.3):

* ``multipart/form-data`` with an ``image`` file — a pasted screenshot,
* ``application/json`` ``{paper, crop_id, bbox_in_crop}`` — a box selected on a
  crop stored in the workspace; the service cuts the **real crop pixels** and
  the resulting bytes are what gets hashed.

Both entries answer one ``StructureCandidate`` in the ``{ok:true,value}``
envelope. Nothing is persisted here: recognition produces a candidate, and only
a human saving it in Ketcher turns it into a structure edit, so a recognition
never increments a reaction version.

Registration is a single call from ``api/routes.py``::

    register_ocsr_routes(app, workspace)

``workspace`` may be ``None`` (the multipart entry still works; the crop entry
answers ``503`` because there are no stored crop bytes to cut).
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any, Callable

from fastapi import FastAPI, Request

from ..review.errors import ReviewError

__all__ = ["load_ocsr_core", "register_ocsr_routes"]

#: Frozen ``/api/v2`` prefix (duplicated locally so this module never imports
#: ``api.routes`` at import time and cannot create an import cycle).
API_PREFIX = "/api/v2"

_CORE: Any | None = None


def _repo_root() -> Path:
    for parent in Path(__file__).resolve().parents:
        if (parent / "apps" / "ocsr" / "__init__.py").is_file():
            return parent
    raise ReviewError(
        "provider_unavailable",
        "apps/ocsr was not found next to this service; the OCSR core is not installed",
    )


def load_ocsr_core() -> Any:
    """Import ``apps.ocsr`` from the repository checkout (once per process)."""
    global _CORE
    if _CORE is not None:
        return _CORE
    root = _repo_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    module = importlib.import_module("apps.ocsr")
    expected = (root / "apps" / "ocsr" / "__init__.py").resolve()
    actual = Path(getattr(module, "__file__", "")).resolve()
    if actual != expected:  # pragma: no cover - a shadowing package on sys.path
        raise ReviewError(
            "provider_unavailable",
            f"imported the wrong 'apps.ocsr' module ({actual}); expected {expected}",
        )
    _CORE = module
    return module


#: OCSR failure code -> frozen ``/api/v2`` error code.
_ERROR_CODES = {
    "invalid_bbox": "invalid_payload",
    "blank_image": "invalid_payload",
    "corrupt_image": "invalid_payload",
    "no_structure": "invalid_payload",
    "unknown_provider": "invalid_payload",
    "model_unavailable": "provider_unavailable",
    "decode_error": "provider_unavailable",
}


def _run(call: Callable[[Any], Any]) -> Any:
    """Run a core call, translating :class:`OcsrError` into the wire envelope."""
    core = load_ocsr_core()
    try:
        return call(core)
    except core.OcsrError as error:
        message = f"{error.code}: {error.message}"
        if error.hint:
            message = f"{message} ({error.hint})"
        raise ReviewError(
            _ERROR_CODES.get(error.code, "invalid_payload"), message, status=error.status
        ) from None


def _safe(value: Any, kind: str) -> str:
    from ..workspace.paths import PathEscapeError, safe_segment

    if not isinstance(value, str) or not value.strip():
        raise ReviewError("invalid_payload", f"{kind} must be a non-empty string")
    try:
        return safe_segment(value, kind=kind)
    except PathEscapeError as error:
        raise ReviewError("invalid_payload", str(error)) from None


def _paper_ref(body: dict[str, Any]) -> dict[str, str]:
    paper = body.get("paper")
    if not isinstance(paper, dict):
        raise ReviewError("invalid_payload", "paper must be an object {project_id, paper_id}")
    unknown = set(paper) - {"project_id", "paper_id"}
    if unknown:
        raise ReviewError("invalid_payload", f"paper has unknown keys: {sorted(unknown)}")
    return {
        "project_id": _safe(paper.get("project_id"), "paper.project_id"),
        "paper_id": _safe(paper.get("paper_id"), "paper.paper_id"),
    }


def _crop_bytes(workspace: Any, ref: dict[str, str], crop_id: str) -> bytes:
    """Read the stored crop bytes for *crop_id* (real pixels, digest verified)."""
    from ..workspace import sha256_hex

    state = workspace.paper_state(ref)
    if state.paper is None:
        raise ReviewError("not_found", f"paper {ref['paper_id']!r} does not exist")
    for reaction in state.reactions.values():
        for crop in reaction.get("source_crops") or []:
            if crop.get("crop_id") != crop_id:
                continue
            digest = crop.get("sha256")
            if not isinstance(digest, str) or not digest:
                raise ReviewError("not_found", f"crop {crop_id!r} has no attached bytes")
            path = workspace.content_path(ref["project_id"], ref["paper_id"], "crops", digest)
            if not path.is_file():
                raise ReviewError("not_found", f"crop {crop_id!r} bytes are not attached to this paper")
            payload = path.read_bytes()
            actual = sha256_hex(payload)
            if actual != digest:
                raise ReviewError(
                    "provider_unavailable",
                    f"stored crop {crop_id!r} does not match its recorded sha256 "
                    f"(recorded {digest}, on disk {actual}); refusing to recognize corrupt bytes",
                )
            return payload
    raise ReviewError("not_found", f"crop {crop_id!r} is not attached to this paper")


def register_ocsr_routes(app: FastAPI, workspace: Any | None = None) -> None:
    """Register ``POST /chem/ocsr`` on *app* (both content types)."""
    from ..api.errors import ok
    from ..api.routes import resolve_workspace

    @app.post(f"{API_PREFIX}/chem/ocsr")
    async def chem_ocsr(request: Request):
        content_type = (request.headers.get("content-type") or "").lower()
        if content_type.startswith("multipart/form-data"):
            return ok(await _recognize_upload(request))
        return ok(await _recognize_selection(request, resolve_workspace(request.app, workspace)))


async def _recognize_upload(request: Request) -> dict[str, Any]:
    try:
        form = await request.form()
    except Exception as error:  # noqa: BLE001 - malformed multipart body
        raise ReviewError("invalid_payload", f"the multipart body could not be parsed: {error}") from None
    upload = form.get("image")
    if upload is None or isinstance(upload, str):
        raise ReviewError(
            "invalid_payload",
            "multipart field 'image' is required (a PNG/JPEG screenshot of one structure)",
        )
    payload = await upload.read()
    return _run(lambda core: core.recognize_image(payload)).to_dict()


async def _recognize_selection(request: Request, workspace: Any | None) -> dict[str, Any]:
    try:
        body = await request.json()
    except Exception as error:  # noqa: BLE001 - empty or non-JSON body
        raise ReviewError(
            "invalid_payload",
            f"body must be JSON {{paper, crop_id, bbox_in_crop}}: {error}",
        ) from None
    if not isinstance(body, dict):
        raise ReviewError("invalid_payload", "body must be a JSON object")
    unknown = set(body) - {"paper", "crop_id", "bbox_in_crop"}
    if unknown:
        raise ReviewError("invalid_payload", f"unknown body keys: {sorted(unknown)}")
    missing = [key for key in ("paper", "crop_id", "bbox_in_crop") if key not in body]
    if missing:
        raise ReviewError("invalid_payload", f"missing body keys: {missing}")

    ref = _paper_ref(body)
    crop_id = _safe(body.get("crop_id"), "crop_id")
    if workspace is None:
        raise ReviewError(
            "provider_unavailable",
            "no workspace configured: the crop entry needs the stored crop bytes; "
            "use the multipart 'image' entry or configure CHEMEX_WORKSPACE",
        )
    payload = _crop_bytes(workspace, ref, crop_id)
    bbox = body.get("bbox_in_crop")
    return _run(lambda core: core.recognize_crop(payload, bbox, source_crop_id=crop_id)).to_dict()
