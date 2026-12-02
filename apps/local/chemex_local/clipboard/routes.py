"""Clipboard + structure-parse routes (W2-C deliverable 6).

Integration is a single line in ``apps/local/chemex_local/api/routes.py`` (owned
by the Lead)::

    from ..clipboard.routes import register_clipboard_routes
    ...
    register_clipboard_routes(app, workspace)

``register_clipboard_routes(app, workspace, *, backend=None)`` registers:

* ``POST /api/v2/chem/parse`` — multipart ``format`` + ``content`` ->
  ``StructureCandidate`` (contract 3.3). ``format`` is one of the frozen four or
  ``auto``/empty for signature-based detection. Public deployment safe: text and
  file paths only, never the native bridge.
* ``POST /api/v2/clipboard/native/read`` — -> ``StructureCandidate`` from the
  Windows clipboard. Returns ``provider_unavailable`` (503) with the exact reason
  when pywin32/ChemDraw is missing; it never fabricates a candidate.
* ``POST /api/v2/clipboard/native/write`` — ``{structure: Mol}`` -> ``204`` after
  in-process verification of every native payload.
* ``GET /api/v2/clipboard/native/formats`` — availability probe + format list
  (W2-C extension, used by the UI to enable/disable the native buttons; not part
  of the frozen contract).

``backend`` is the test seam: production passes nothing (real pywin32 backend,
probed); tests inject a fake clipboard so the full read/write HTTP path is
exercised on this machine, which has no pywin32.

Envelopes: success ``{ok:true,value}``; failure the frozen five-field body. The
response construction lives here rather than importing ``..api.errors`` at module
import time, so ``api`` -> ``clipboard.routes`` cannot form an import cycle.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, File, Form, UploadFile
from fastapi.responses import JSONResponse, Response

from . import native
from .errors import ClipboardError, UnsupportedContent
from .parse import MAX_CONTENT_BYTES, parse_clipboard_payload
from .win32_backend import ClipboardBackend

__all__ = ["register_clipboard_routes"]

_DEFAULT_PREFIX = "/api/v2"


def register_clipboard_routes(
    app: FastAPI,
    workspace: Any = None,
    *,
    backend: ClipboardBackend | None = None,
) -> None:
    """Mount the clipboard/parse endpoints. ``workspace`` is accepted for symmetry
    with the other ``register_*`` functions; these endpoints read no workspace
    data (the clipboard is process-local, parse is stateless)."""
    del workspace  # documented above: intentional
    prefix = _api_prefix()

    @app.post(f"{prefix}/chem/parse")
    def chem_parse(format: str = Form("auto"), content: UploadFile = File(...)) -> JSONResponse:
        try:
            payload = _read_upload(content)
            return _ok(parse_clipboard_payload(format, payload))
        except ClipboardError as error:
            return _failure(error)

    @app.post(f"{prefix}/clipboard/native/read")
    def clipboard_native_read() -> JSONResponse:
        try:
            return _ok(native.read_native_candidate(backend))
        except ClipboardError as error:
            return _failure(error)

    @app.post(f"{prefix}/clipboard/native/write")
    def clipboard_native_write(body: dict[str, Any]) -> Response:
        structure = body.get("structure") if isinstance(body, dict) else None
        if not isinstance(structure, dict):
            return _failure(
                UnsupportedContent(
                    "request body must be {structure: Mol}",
                    details={"received_keys": sorted(body) if isinstance(body, dict) else None},
                )
            )
        try:
            report = native.write_native_structure(structure, backend)
        except ClipboardError as error:
            return _failure(error)
        return Response(
            status_code=204,
            headers={
                "X-Chemex-Text-Channel": str(report["text_channel"]),
                "X-Chemex-Native-Formats": ",".join(report["native_formats"]) or "none",
                "X-Chemex-Verified": ";".join(
                    f"{name}={value}" for name, value in sorted(report["verified"].items())
                )
                or "none",
            },
        )

    @app.get(f"{prefix}/clipboard/native/formats")
    def clipboard_native_formats() -> JSONResponse:
        probe = native.native_probe()
        if backend is None and not probe.available:
            return _ok({"available": False, "probe": probe.as_dict(), "formats": []})
        try:
            formats = native.NativeClipboard(backend).list_formats()
        except ClipboardError as error:
            return _failure(error)
        return _ok({"available": True, "probe": probe.as_dict(), "formats": formats})


# --------------------------------------------------------------------------- #
# Envelope helpers (kept local to avoid an api <-> clipboard import cycle)
# --------------------------------------------------------------------------- #


def _api_prefix() -> str:
    try:  # deferred: api.routes is fully imported by the time we register
        from ..api.routes import API_PREFIX

        return API_PREFIX
    except Exception:  # pragma: no cover - the frozen value is the fallback
        return _DEFAULT_PREFIX


def _ok(value: Any, *, status_code: int = 200) -> JSONResponse:
    return JSONResponse({"ok": True, "value": value}, status_code=status_code)


def _failure(error: ClipboardError) -> JSONResponse:
    return JSONResponse(error.to_envelope(), status_code=error.status)


def _read_upload(content: UploadFile) -> bytes:
    stream = getattr(content, "file", None)
    if stream is None:  # pragma: no cover - FastAPI always provides .file
        raise UnsupportedContent("multipart content could not be read")
    data = stream.read(MAX_CONTENT_BYTES + 1)
    if len(data) > MAX_CONTENT_BYTES:
        raise UnsupportedContent(
            "clipboard payload exceeds the 32 MiB clipboard limit",
            details={"limit": MAX_CONTENT_BYTES},
        )
    if not data:
        raise UnsupportedContent("multipart content is empty")
    return data
