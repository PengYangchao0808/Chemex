"""Wire envelopes and exception handlers for ``/api/v2``.

Every JSON response is ``{ok:true,value}`` or ``{ok:false,error:{code,message,
current_version,claim_expires_at,conflict_event_ids}}`` (TASKBOOK 3.3). The
handlers below make *all* failures — including FastAPI's own validation errors
and 404s — use that envelope, so a client never has to parse two shapes.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from ..review.errors import ReviewError

__all__ = ["failure", "install_error_handlers", "ok", "ok_value"]

_HTTP_CODE_MAP = {
    400: "invalid_payload",
    401: "invalid_payload",
    403: "invalid_payload",
    404: "not_found",
    405: "invalid_payload",
    409: "version_conflict",
    413: "invalid_payload",
    415: "invalid_payload",
    422: "invalid_payload",
    423: "claim_held",
    501: "unsupported",
    503: "provider_unavailable",
}


def ok_value(value: Any) -> dict[str, Any]:
    """The success envelope as a plain dict."""
    return {"ok": True, "value": value}


def ok(value: Any, *, status_code: int = 200) -> JSONResponse:
    return JSONResponse(ok_value(value), status_code=status_code)


def failure(
    code: str,
    message: str,
    *,
    status: int | None = None,
    current_version: int | None = None,
    claim_expires_at: str | None = None,
    conflict_event_ids: list[str] | None = None,
) -> JSONResponse:
    error = ReviewError(
        code,
        message,
        status=status,
        current_version=current_version,
        claim_expires_at=claim_expires_at,
        conflict_event_ids=conflict_event_ids,
    )
    return JSONResponse(error.to_envelope(), status_code=error.status)


def install_error_handlers(app: FastAPI) -> None:
    """Register the envelope handlers once per app."""

    @app.exception_handler(ReviewError)
    async def _review_error(_request: Request, error: ReviewError) -> JSONResponse:
        return JSONResponse(error.to_envelope(), status_code=error.status)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(_request: Request, error: RequestValidationError) -> JSONResponse:
        details = "; ".join(
            f"{'/'.join(str(part) for part in item.get('loc', ()))}: {item.get('msg', '')}"
            for item in error.errors()[:3]
        )
        return failure("invalid_payload", f"request validation failed: {details}")

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(_request: Request, error: StarletteHTTPException) -> JSONResponse:
        code = _HTTP_CODE_MAP.get(error.status_code, "invalid_payload")
        detail = error.detail if isinstance(error.detail, str) else str(error.detail)
        return failure(code, detail or f"HTTP {error.status_code}", status=error.status_code)
