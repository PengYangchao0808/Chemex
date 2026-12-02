"""Structured clipboard errors (W2-C).

Every failure path in this package raises :class:`ClipboardError` instead of
leaking ``ValueError`` / ``xml.etree.ParseError`` / RDKit ``ValueError`` /
``IndigoException`` to the caller. The route layer turns it into the frozen
five-field envelope (``contracts/v2/schemas/api.error.schema.json``), so a
client never receives an uncaught traceback.

Codes are restricted to the wire enum; anything unknown is normalised to
``invalid_payload`` rather than inventing a code the schema rejects.
"""

from __future__ import annotations

from typing import Any

__all__ = [
    "ClipboardError",
    "ProviderUnavailable",
    "UnsupportedContent",
    "WIRE_CODES",
]

#: Complete ``error.code`` enum from contracts/v2/schemas/api.error.schema.json.
WIRE_CODES = frozenset(
    {
        "version_conflict",
        "claim_held",
        "claim_expired",
        "claim_required",
        "not_found",
        "invalid_payload",
        "import_conflict",
        "patch_conflict",
        "unsupported",
        "provider_unavailable",
    }
)

#: Default HTTP status per wire code. 400 is the fallback, never 500: a bad
#: clipboard payload is a client error, not a server fault.
_DEFAULT_STATUS = {
    "invalid_payload": 400,
    "unsupported": 501,
    "provider_unavailable": 503,
    "not_found": 404,
}


class ClipboardError(Exception):
    """A clipboard failure with a wire-safe code, message and evidence.

    ``details`` is diagnostic only (never echoed as the envelope's ``message``);
    it is not part of the frozen error body. ``to_envelope`` emits exactly the
    five required fields so it can be returned verbatim.
    """

    def __init__(
        self,
        code: str,
        message: str,
        *,
        details: dict[str, Any] | None = None,
        status: int | None = None,
    ) -> None:
        normalised = code if code in WIRE_CODES else "invalid_payload"
        super().__init__(message)
        self.code = normalised
        self.message = message
        self.details = dict(details or {})
        self.status = int(status or _DEFAULT_STATUS.get(normalised, 400))

    def to_dict(self) -> dict[str, Any]:
        """``{code, message, details}`` — for JSON bodies and test assertions."""
        body: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.details:
            body["details"] = self.details
        return body

    def to_envelope(self) -> dict[str, Any]:
        """The frozen error envelope; irrelevant fields are explicitly null."""
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "current_version": None,
                "claim_expires_at": None,
                "conflict_event_ids": [],
            },
        }

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"ClipboardError(code={self.code!r}, message={self.message!r})"


class UnsupportedContent(ClipboardError):
    """The bytes are a structure format this build cannot decode."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__("invalid_payload", message, details=details)


class ProviderUnavailable(ClipboardError):
    """A required optional provider (pywin32 / Indigo / ChemDraw) is absent.

    ``status`` is 503 and the code is ``provider_unavailable``: the request was
    well formed, the machine simply cannot serve it. This is the honest answer
    for the native bridge on a machine without pywin32 — never a fake success.
    """

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__("provider_unavailable", message, details=details, status=503)
