"""Structured failures for the OCSR pipeline (W2-D).

The provider layer never raises bare exceptions: every failure mode that a
reviewer can act on is an :class:`OcsrError` with a stable ``code``. The HTTP
layer (``apps/local/chemex_local/ocsr/routes.py``) maps those codes onto the
frozen ``/api/v2`` error envelope, and the V1 CLI adapter maps them onto the V1
``ChemDataError`` codes, so no caller has to parse free text.

``OCSR_ERROR_HTTP`` is the *only* place the mapping is declared.
"""

from __future__ import annotations

__all__ = ["OCSR_ERROR_HTTP", "OcsrError"]

#: Stable OCSR failure codes and the HTTP status the local service answers.
#: ``invalid_payload`` (400) means "the picture cannot be recognized as drawn";
#: ``provider_unavailable`` (503) means "the model/checkpoint is not deployed".
OCSR_ERROR_HTTP: dict[str, int] = {
    "invalid_bbox": 400,
    "blank_image": 400,
    "corrupt_image": 400,
    "no_structure": 400,
    "unknown_provider": 400,
    "model_unavailable": 503,
    "decode_error": 503,
}

#: V1 ``ChemDataError`` code per OCSR code (``skills/chemdata/scripts/ocsr.py``).
OCSR_ERROR_V1: dict[str, str] = {
    "invalid_bbox": "missing_input",
    "blank_image": "missing_input",
    "corrupt_image": "missing_input",
    "no_structure": "internal_error",
    "unknown_provider": "provider_not_configured",
    "model_unavailable": "provider_not_configured",
    "decode_error": "internal_error",
}


class OcsrError(Exception):
    """A recognition failure with a stable code and an actionable hint."""

    def __init__(self, code: str, message: str, *, hint: str | None = None) -> None:
        if code not in OCSR_ERROR_HTTP:
            raise ValueError(f"unknown OCSR error code {code!r}")
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.hint = hint

    @property
    def status(self) -> int:
        return OCSR_ERROR_HTTP[self.code]

    @property
    def v1_code(self) -> str:
        return OCSR_ERROR_V1[self.code]

    def to_dict(self) -> dict[str, str | None]:
        return {"code": self.code, "message": self.message, "hint": self.hint}
