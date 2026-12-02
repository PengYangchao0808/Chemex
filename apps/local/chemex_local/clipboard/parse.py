"""Clipboard payload -> ``StructureCandidate`` (W2-C deliverable 2).

The only entry points the service needs:

* :func:`parse_clipboard_payload` — ``(format, content_bytes)`` -> candidate dict
  matching ``contracts/v2/schemas/api.structure-candidate.schema.json``.
* :func:`parse_clipboard_payload_safe` — same, but returns the wire envelope
  ``{ok:true,value}`` / ``{ok:false,error}`` instead of raising, so an endpoint
  can never leak an uncaught exception.
* :func:`parse_mdlct_content` — the native clipboard container (MDLCT) reduced to
  the same candidate shape.

Invariants for every successful parse (asserted by the gate):

* ``structure.molblock_v3000`` is a real V3000 CTAB ending in ``M  END``;
* ``structure.canonical_smiles`` is RDKit-canonical (isomeric);
* ``input_sha256`` is ``sha256`` of the **original bytes**, before any decoding;
* coordinates and stereo identity survive the provider round-trip.
"""

from __future__ import annotations

import codecs
from typing import Any

from . import providers
from .errors import ClipboardError, UnsupportedContent
from .formats import (
    CDX,
    CDXML,
    CLIPBOARD_FORMATS,
    MOLFILE,
    SMILES,
    ClipboardFormat,
    detect_content_format,
)
from .mdlct import unpack_mdlct_detail

__all__ = [
    "MAX_CONTENT_BYTES",
    "parse_clipboard_payload",
    "parse_clipboard_payload_safe",
    "parse_mdlct_content",
]

#: 32 MiB: a clipboard Molfile/CDXML is kilobytes; anything larger is not a
#: structure paste and should be rejected before a parser sees it.
MAX_CONTENT_BYTES = 32 * 1024 * 1024

_NAME = "chemex-clipboard"


def parse_clipboard_payload(format: str, content_bytes: bytes) -> dict[str, Any]:
    """Parse one clipboard payload into a ``StructureCandidate``.

    Raises a structured :class:`~.errors.ClipboardError` on every failure path.
    ``format`` may be one of the four contract literals, or ``"auto"``/empty to
    let :func:`~.formats.detect_content_format` decide from the bytes.
    """
    payload = _normalise_bytes(content_bytes)
    input_sha256 = providers.sha256_hex(payload)
    resolved = _resolve_format(format, payload)
    warnings: list[str] = []

    if resolved == CDX:
        return _parse_cdx(payload, input_sha256, warnings)
    if resolved == CDXML:
        return _parse_cdxml(payload, input_sha256, warnings)
    if resolved == MOLFILE:
        return _parse_molfile(payload, input_sha256, warnings)
    if resolved == SMILES:
        return _parse_smiles(payload, input_sha256, warnings)
    raise UnsupportedContent(  # pragma: no cover - _resolve_format is exhaustive
        f"unsupported clipboard format {resolved!r}",
        details={"allowed": list(CLIPBOARD_FORMATS)},
    )


def parse_clipboard_payload_safe(format: str, content_bytes: bytes) -> dict[str, Any]:
    """Non-raising variant: always the frozen success/failure envelope."""
    try:
        return {"ok": True, "value": parse_clipboard_payload(format, content_bytes)}
    except ClipboardError as error:
        return error.to_envelope()
    except Exception as error:  # pragma: no cover - defensive, must not leak
        return {
            "ok": False,
            "error": {
                "code": "invalid_payload",
                "message": f"clipboard parse failed unexpectedly: {type(error).__name__}",
                "current_version": None,
                "claim_expires_at": None,
                "conflict_event_ids": [],
            },
        }


def parse_mdlct_content(data: bytes, *, name: str = _NAME) -> dict[str, Any]:
    """Unpack an MDLCT container and parse its first CTAB.

    Multi-molecule MDLCT payloads are legal; the contract carries one ``Mol``, so
    the first document wins and the rest are named in ``warnings`` rather than
    silently dropped.
    """
    payload = _normalise_bytes(data)
    input_sha256 = providers.sha256_hex(payload)
    detail = unpack_mdlct_detail(payload)
    warnings: list[str] = [f"mdlct:{note}" for note in detail.warnings]
    keys = list(detail.documents)
    if len(keys) > 1:
        warnings.append(f"mdlct:multiple-ctabs:{','.join(keys)} (only the first is parsed)")
    if detail.header_stripped:
        warnings.append("mdlct:literal-MDLCT-header-stripped")
    block = detail.documents[keys[0]].decode("utf-8", errors="replace")
    molecule = providers.rdkit_from_molblock(block)
    return providers.structure_candidate(
        molecule,
        provider="rdkit",
        input_sha256=input_sha256,
        coordinate_origin="document" if providers.coordinates_present(molecule) else "none",
        warnings=warnings,
        name=name,
    )


# --------------------------------------------------------------------------- #
# Per-format branches
# --------------------------------------------------------------------------- #


def _parse_cdx(payload: bytes, input_sha256: str, warnings: list[str]) -> dict[str, Any]:
    indigo_molecule = providers.indigo_from_bytes(payload)
    block = providers.indigo_to_molfile(indigo_molecule)
    molecule = providers.rdkit_from_molblock(block)
    warnings.append("cdx:decoded-by-indigo")
    if not providers.coordinates_present(molecule):
        warnings.append("cdx:no-2d-coordinates")
    return providers.structure_candidate(
        molecule,
        provider="indigo",
        input_sha256=input_sha256,
        coordinate_origin="chemdraw",
        warnings=warnings,
        name=_NAME,
    )


def _parse_cdxml(payload: bytes, input_sha256: str, warnings: list[str]) -> dict[str, Any]:
    text = _decode_text(payload, "CDXML")
    stripped = text.lstrip("\ufeff")
    if "<CDXML" not in stripped and "<cdxml" not in stripped:
        raise UnsupportedContent(
            "CDXML payload has no CDXML element",
            details={"preview": " ".join(stripped.split())[:80]},
        )
    indigo_molecule = providers.indigo_from_text(stripped, label="CDXML")
    block = providers.indigo_to_molfile(indigo_molecule)
    molecule = providers.rdkit_from_molblock(block)
    warnings.append("cdxml:decoded-by-indigo")
    if not providers.coordinates_present(molecule):
        warnings.append("cdxml:no-2d-coordinates")
    return providers.structure_candidate(
        molecule,
        provider="indigo",
        input_sha256=input_sha256,
        coordinate_origin="chemdraw",
        warnings=warnings,
        name=_NAME,
    )


def _parse_molfile(payload: bytes, input_sha256: str, warnings: list[str]) -> dict[str, Any]:
    block = _decode_text(payload, "Molfile")
    try:
        molecule = providers.rdkit_from_molblock(block)
    except UnsupportedContent as rdkit_error:
        # Legacy CTfiles that RDKit rejects (old charge conventions, aliases) are
        # still readable by Indigo. Record that the primary provider said no.
        warnings.append(f"molfile:rdkit-failed:{rdkit_error.message}")
        indigo_molecule = providers.indigo_from_text(block, label="Molfile")
        molecule = providers.rdkit_from_molblock(providers.indigo_to_molfile(indigo_molecule))
        warnings.append("molfile:indigo-fallback-used")
    return providers.structure_candidate(
        molecule,
        provider="rdkit",
        input_sha256=input_sha256,
        coordinate_origin="document" if providers.coordinates_present(molecule) else "none",
        warnings=warnings,
        name=_NAME,
    )


def _parse_smiles(payload: bytes, input_sha256: str, warnings: list[str]) -> dict[str, Any]:
    text = _decode_text(payload, "SMILES")
    molecule = providers.rdkit_from_smiles(text)
    had_coordinates = providers.coordinates_present(molecule)
    if had_coordinates:
        origin = "document"
    else:
        providers.generate_2d_coordinates(molecule)
        origin = "generated"
        warnings.append("smiles:2d-coordinates-generated")
    return providers.structure_candidate(
        molecule,
        provider="rdkit",
        input_sha256=input_sha256,
        coordinate_origin=origin,
        warnings=warnings,
        name=_NAME,
    )


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _normalise_bytes(content_bytes: Any) -> bytes:
    if isinstance(content_bytes, str):
        return content_bytes.encode("utf-8")
    if isinstance(content_bytes, (bytes, bytearray, memoryview)):
        return bytes(content_bytes)
    raise UnsupportedContent(
        "clipboard content must be bytes", details={"type": type(content_bytes).__name__}
    )


def _resolve_format(format: Any, payload: bytes) -> ClipboardFormat:
    if payload == b"":
        raise UnsupportedContent("clipboard content is empty")
    if len(payload) > MAX_CONTENT_BYTES:
        raise UnsupportedContent(
            "clipboard payload exceeds the 32 MiB clipboard limit",
            details={"bytes": len(payload), "limit": MAX_CONTENT_BYTES},
        )
    normalised = format.strip().lower() if isinstance(format, str) else ""
    if normalised in ("", "auto", "detect"):
        detected = detect_content_format(payload)
        if detected.format is None:
            assert detected.error is not None
            raise detected.error
        return detected.format
    if normalised not in CLIPBOARD_FORMATS:
        raise UnsupportedContent(
            f"unknown clipboard format {format!r}",
            details={"allowed": list(CLIPBOARD_FORMATS), "auto": ["auto", ""]},
        )
    return normalised  # type: ignore[return-value]


def _decode_text(payload: bytes, label: str) -> str:
    for bom, encoding in (
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF8, "utf-8-sig"),
    ):
        if payload.startswith(bom):
            try:
                return payload[len(bom):].decode(encoding)
            except UnicodeDecodeError as error:
                raise UnsupportedContent(
                    f"{label} payload declares {encoding} but does not decode",
                    details={"byte_offset": error.start, "reason": error.reason},
                )
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError as error:
        raise UnsupportedContent(
            f"{label} payload is not UTF-8 text",
            details={"byte_offset": error.start, "reason": error.reason},
        )
