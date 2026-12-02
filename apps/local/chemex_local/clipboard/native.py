"""Native Windows clipboard bridge — orchestration (W2-C deliverable 4).

This module is the *only* place that opens the OS clipboard, and it does so only
when an explicit call reaches :class:`NativeClipboard`: the UI's "Import from
ChemDraw" / "Copy to ChemDraw" buttons. Importing this module never touches the
clipboard, and nothing here runs on a timer or during rendering.

Flow and honesty rules:

* pywin32 is optional. Availability is probed without raising
  (:func:`native_available` / :func:`native_probe`); when it is missing every
  entry point raises ``provider_unavailable`` (HTTP 503) with the precise reason
  instead of pretending a clipboard round-trip happened.
* Read priority is CDX -> MDLCT -> ChemDraw Interchange Format -> Unicode text:
  richest fidelity first. A format named ``MDLCT`` that is not Pascal-framed is
  retried as text with a recorded warning rather than discarded.
* Writes are **verified in process before the clipboard is touched**: CDX is
  round-tripped through Indigo, MDLCT through :func:`.mdlct.unpack_mdlct`, and
  both must reproduce the same RDKit canonical SMILES. Payloads that fail
  verification are dropped with a warning; the standard text channel is always
  written.
"""

from __future__ import annotations

import contextlib
from dataclasses import dataclass, field
from typing import Any, Iterator

from . import providers
from .errors import ClipboardError, UnsupportedContent
from .mdlct import pack_mdlct, unpack_mdlct_detail
from .parse import parse_clipboard_payload, parse_mdlct_content
from .win32_backend import (
    ClipboardBackend,
    NativeProbe,
    clipboard_backend_available,
    native_available,
    native_probe,
    require_native_backend,
)

__all__ = [
    "CDX_FORMAT",
    "CDF_FORMAT",
    "DISPLAY_NAMES",
    "MDLCT_FORMAT",
    "NativeClipboard",
    "NativePayload",
    "NativeWritePlan",
    "TEXT_FORMAT",
    "build_write_plan",
    "clipboard_backend_available",
    "native_available",
    "native_probe",
    "read_native_candidate",
    "read_native_payload",
    "write_native_structure",
]

CDX_FORMAT = "CDX"
MDLCT_FORMAT = "MDLCT"
CDF_FORMAT = "ChemDraw Interchange Format"
TEXT_FORMAT = "CF_UNICODETEXT"

DISPLAY_NAMES = {
    CDX_FORMAT: "ChemDraw CDX (tagged binary)",
    MDLCT_FORMAT: "MDL Connection Table clipboard container",
    CDF_FORMAT: "ChemDraw Interchange Format (text)",
    TEXT_FORMAT: "Windows Unicode text",
}

#: Read priority: (registered format name, payload kind).
_READ_PRIORITY: tuple[tuple[str, str], ...] = (
    (CDX_FORMAT, "cdx"),
    (MDLCT_FORMAT, "mdlct"),
    (CDF_FORMAT, "text"),
    (TEXT_FORMAT, "text"),
)


@dataclass(frozen=True)
class NativePayload:
    """One clipboard read: which native formats existed and what was chosen."""

    format_kind: str  # "cdx" | "mdlct" | "text"
    format_name: str
    data: bytes
    available_formats: tuple[str, ...] = field(default_factory=tuple)
    warnings: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class NativeWritePlan:
    """Verified payloads ready for the clipboard; ``formats`` maps name -> bytes."""

    text: str
    formats: dict[str, bytes]
    verified: dict[str, str]
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def as_report(self, written_native: list[str]) -> dict[str, Any]:
        return {
            "text_channel": TEXT_FORMAT,
            "native_formats": written_native,
            "verified": dict(self.verified),
            "warnings": list(self.warnings),
        }


class NativeClipboard:
    """Explicit clipboard session. Construct, then ``read()`` or ``write(plan)``."""

    def __init__(self, backend: ClipboardBackend | None = None) -> None:
        self._backend = require_native_backend(backend)

    @contextlib.contextmanager
    def opened(self, *, empty: bool = False) -> Iterator[ClipboardBackend]:
        backend = self._backend
        backend.open()
        try:
            if empty:
                backend.empty()
            yield backend
        finally:
            backend.close()

    def list_formats(self) -> list[dict[str, Any]]:
        """Enumerate clipboard format names without reading any payload."""
        with self.opened() as backend:
            names = self._names(backend)
        return [
            {
                "index": fmt,
                "name": name,
                "display_name": DISPLAY_NAMES.get(name or "", None),
                "structure_format": name in DISPLAY_NAMES,
            }
            for fmt, name in names.items()
        ]

    def read(self) -> NativePayload:
        available: tuple[str, ...] = ()
        with self.opened() as backend:
            names = self._names(backend)
            available = tuple(sorted({name for name in names.values() if name}))
            for target, kind in _READ_PRIORITY:
                fmt = _find(names, target)
                if fmt is None:
                    continue
                warnings: list[str] = [f"native:clipboard-formats={','.join(available) or 'none'}"]
                if kind == "text":
                    if target == TEXT_FORMAT:
                        text = backend.get_text()
                        data = text.encode("utf-8")
                    else:
                        data = _decode_text_bytes(backend.get_bytes(fmt))
                else:
                    data = backend.get_bytes(fmt)
                payload, extra = _coerce_payload(kind, target, data)
                warnings.extend(extra)
                return NativePayload(
                    format_kind=payload[0],
                    format_name=payload[1],
                    data=payload[2],
                    available_formats=available,
                    warnings=tuple(warnings),
                )
        raise UnsupportedContent(
            "clipboard holds no structure format (no CDX, MDLCT, ChemDraw "
            "Interchange Format or Unicode text)",
            details={"available_formats": list(available)},
        )

    def write(self, plan: NativeWritePlan) -> dict[str, Any]:
        written: list[str] = []
        with self.opened(empty=True) as backend:
            backend.set_text(plan.text)
            for name, data in plan.formats.items():
                fmt = backend.find_format(name)
                if fmt is None:
                    fmt = backend.register_format(name)
                backend.set_bytes(fmt, data)
                written.append(name)
        return plan.as_report(written)

    @staticmethod
    def _names(backend: ClipboardBackend) -> dict[int, str | None]:
        return {fmt: backend.format_name(fmt) for fmt in backend.enum_formats()}


# --------------------------------------------------------------------------- #
# Module-level entry points used by the routes
# --------------------------------------------------------------------------- #


def read_native_payload(backend: ClipboardBackend | None = None) -> NativePayload:
    return NativeClipboard(backend).read()


def read_native_candidate(backend: ClipboardBackend | None = None) -> dict[str, Any]:
    """Read the clipboard and return a ``StructureCandidate`` (never a fake one)."""
    payload = read_native_payload(backend)
    try:
        if payload.format_kind == "cdx":
            candidate = parse_clipboard_payload("cdx", payload.data)
        elif payload.format_kind == "mdlct":
            candidate = parse_mdlct_content(payload.data)
        else:
            candidate = parse_clipboard_payload("auto", payload.data)
    except ClipboardError as error:
        error.details.setdefault("native_format", payload.format_name)
        raise
    candidate["warnings"] = list(payload.warnings) + list(candidate.get("warnings") or [])
    return candidate


def build_write_plan(structure: dict[str, Any]) -> NativeWritePlan:
    """Build and verify the native write payloads from a contract ``Mol``.

    Verification happens in process (no clipboard): a payload is only eligible if
    its round-trip reproduces the same RDKit canonical SMILES. This is how the
    reverse direction can be trusted on a machine where ChemDraw cannot be
    launched to confirm the paste.
    """
    molblock = structure.get("molblock_v3000")
    smiles = structure.get("canonical_smiles")
    if not isinstance(molblock, str) and not isinstance(smiles, str):
        raise UnsupportedContent(
            "structure must carry canonical_smiles and/or molblock_v3000",
            details={"keys": sorted(structure) if isinstance(structure, dict) else []},
        )
    warnings: list[str] = []
    verified: dict[str, str] = {}
    formats: dict[str, bytes] = {}

    reference: str | None = None
    if isinstance(molblock, str) and molblock.strip():
        try:
            molecule = providers.rdkit_from_molblock(molblock)
            reference = providers.canonical_smiles(molecule)
        except ClipboardError as error:
            warnings.append(f"molblock:unusable:{error.message}")
            molecule = None
    else:
        molecule = None
        warnings.append("molblock:missing:native-formats-skipped")

    if molecule is not None:
        if isinstance(smiles, str) and smiles.strip():
            normalized = _canonical_from_smiles(smiles, warnings)
            if normalized is not None and normalized != reference:
                warnings.append(f"structure:canonical-smiles-disagrees-with-molblock({normalized}!={reference})")
        text = molblock if isinstance(molblock, str) else (smiles or "")
        formats, verified = _native_payloads(molecule, reference, warnings)
        return NativeWritePlan(text=text, formats=formats, verified=verified, warnings=tuple(warnings))

    # No usable Molblock: text channel only, and say so.
    text = smiles.strip() if isinstance(smiles, str) else ""
    if not text:
        raise UnsupportedContent("structure carries neither a Molblock nor SMILES")
    return NativeWritePlan(text=text, formats={}, verified={}, warnings=tuple(warnings))


def write_native_structure(
    structure: dict[str, Any], backend: ClipboardBackend | None = None
) -> dict[str, Any]:
    """Verify then write: standard text plus every verified native format."""
    plan = build_write_plan(structure)
    return NativeClipboard(backend).write(plan)


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _find(names: dict[int, str | None], target: str) -> int | None:
    wanted = target.lower()
    for fmt, name in names.items():
        if (name or "").lower() == wanted:
            return fmt
    return None


def _decode_text_bytes(data: bytes) -> bytes:
    for encoding in ("utf-8", "utf-16", "latin-1"):
        try:
            return data.decode(encoding).encode("utf-8")
        except UnicodeDecodeError:
            continue
    return data


def _coerce_payload(kind: str, format_name: str, data: bytes) -> tuple[tuple[str, str, bytes], list[str]]:
    """Validate framing; 'MDLCT' that is really text is retried as text."""
    if kind != "mdlct":
        return (kind, format_name, data), []
    try:
        unpack_mdlct_detail(data)
    except ClipboardError as error:
        fallback = _decode_text_bytes(data)
        return (
            ("text", f"{format_name}(not-pascal-framed)", fallback),
            [f"mdlct:not-pascal-framed:{error.message}:retried-as-text"],
        )
    return (kind, format_name, data), []


def _canonical_from_smiles(smiles: str, warnings: list[str]) -> str | None:
    try:
        return providers.canonical_smiles(providers.rdkit_from_smiles(smiles))
    except ClipboardError as error:
        warnings.append(f"smiles:unusable:{error.message}")
        return None


def _native_payloads(
    molecule: Any, reference: str | None, warnings: list[str]
) -> tuple[dict[str, bytes], dict[str, str]]:
    formats: dict[str, bytes] = {}
    verified: dict[str, str] = {}
    block = providers.v3000_molblock(molecule)

    try:
        mdlct = pack_mdlct(block)
        roundtrip = providers.rdkit_from_molblock(
            unpack_mdlct_detail(mdlct).documents["molfile"].decode("utf-8")
        )
        if providers.canonical_smiles(roundtrip) == reference:
            formats[MDLCT_FORMAT] = mdlct
            verified[MDLCT_FORMAT] = "mdlct-roundtrip-canonical-smiles-match"
        else:
            warnings.append("mdlct:verification-failed:canonical-smiles-mismatch")
    except ClipboardError as error:
        warnings.append(f"mdlct:not-written:{error.message}")

    try:
        cdx = providers.indigo_to_cdx(providers.indigo_from_text(block, label="Molfile"))
        reloaded = providers.indigo_from_bytes(cdx)
        if providers.canonical_smiles(
            providers.rdkit_from_molblock(providers.indigo_to_molfile(reloaded))
        ) == reference:
            formats[CDX_FORMAT] = cdx
            verified[CDX_FORMAT] = "cdx-roundtrip-canonical-smiles-match"
        else:
            warnings.append("cdx:verification-failed:canonical-smiles-mismatch")
    except ClipboardError as error:
        warnings.append(f"cdx:not-written:{error.message}")

    return formats, verified
