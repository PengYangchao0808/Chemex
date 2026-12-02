"""Publication bridge errors (W3-C).

Every failure mode of ``publish`` / ``apply-patch`` / export is expressed as a
:class:`PublicationError` with a frozen ``code`` so the HTTP layer (owned by the
Lead) can map it to an ``ApiErrorBody`` without parsing prose. The codes are the
ones the TASKBOOK §3.3 wire contract already uses where they exist
(``patch_conflict``, ``version_conflict``, ``invalid_payload``).
"""

from __future__ import annotations

from typing import Any

#: code -> (http status, human readable meaning)
ERROR_STATUS: dict[str, int] = {
    "invalid_payload": 400,
    "publication_unknown": 404,
    "publication_conflict": 409,
    "asset_upload_failed": 502,
    "commit_failed": 502,
    "baseline_mismatch": 409,
    "patch_conflict": 409,
    "version_conflict": 409,
    "event_content_conflict": 409,
    "unknown_reaction": 409,
    "dependency_missing": 409,
    "nothing_verified": 409,
    "run_ambiguous": 409,
    "export_failed": 502,
    "checksum_mismatch": 500,
}


class PublicationError(RuntimeError):
    """One failed publication-bridge operation.

    ``details`` carries machine-readable context: the conflict list for a
    rejected patch, the failing asset digest, the export directory, ... A caller
    must never have to parse ``str(error)``.
    """

    def __init__(self, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details: dict[str, Any] = details

    @property
    def status(self) -> int:
        return ERROR_STATUS.get(self.code, 500)

    def to_body(self) -> dict[str, Any]:
        """The ``error`` object of the local ``{ok:false}`` envelope."""
        conflict_ids = [item.get("event_id") for item in self.details.get("conflicts") or []]
        return {
            "code": self.code,
            "message": self.message,
            "current_version": self.details.get("current_version"),
            "claim_expires_at": None,
            "conflict_event_ids": [item for item in conflict_ids if isinstance(item, str)],
            "details": self.details,
        }

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"PublicationError({self.code!r}, {self.message!r})"
