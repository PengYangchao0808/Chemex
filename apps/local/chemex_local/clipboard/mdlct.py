"""MDL clipboard container (MDLCT) reader/writer — W2-C deliverable 5.

Format, as documented by independent reference implementations and verified here
against Indigo 1.27.0's ``saveMDLCT`` writer:

* The container is **not** a ``.mol`` file with CR/LF line breaks. It is a
  sequence of Pascal-style records: one length byte (0..255) followed by exactly
  that many ASCII bytes, with **no** line terminators at all. A zero length byte
  is an empty line (a Molfile's name/comment line is often empty).
* A document is one CTAB: it ends at the ``M  END`` record. Multiple structures
  copied from ISIS/Draw or ChemDraw are concatenated, optionally separated by a
  ``$$$$`` SDF delimiter record.
* There is no magic header. Some producers prepend the literal ``MDLCT``; that
  prefix is tolerated and reported, never required.

``unpack_mdlct`` therefore returns ``{format_name: bytes}`` where the first
document is ``"molfile"`` and later ones are ``"molfile#2"``, ``"molfile#3"``, ...
Each value is a normal LF-terminated Molfile (RDKit/Indigo parse it directly), so
coordinates and wedge/hash stereo identity survive the container unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .errors import UnsupportedContent

__all__ = [
    "MDLCT_MAGIC",
    "MdlctResult",
    "MdlctError",
    "is_mdlct",
    "pack_mdlct",
    "unpack_mdlct",
    "unpack_mdlct_detail",
]

#: Optional literal prefix some producers write before the first record.
MDLCT_MAGIC = b"MDLCT"

#: Molfile terminator record, and the SDF delimiter used between documents.
_CTAB_END = "M  END"
_SDF_DELIMITER = "$$$$"


class MdlctError(UnsupportedContent):
    """The bytes are not a well-framed MDLCT container."""

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message, details=details)


@dataclass(frozen=True)
class MdlctResult:
    """Structured unpacking outcome; ``documents`` is the public mapping."""

    documents: dict[str, bytes]
    record_count: int
    header_stripped: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)

    @property
    def ok(self) -> bool:
        return bool(self.documents)


def unpack_mdlct(data: bytes) -> dict[str, bytes]:
    """``bytes -> {format_name: molfile bytes}``.

    Raises :class:`MdlctError` (a structured ``invalid_payload``) for malformed
    framing, so callers never see ``IndexError``/``UnicodeDecodeError``.
    """
    return unpack_mdlct_detail(data).documents


def unpack_mdlct_detail(data: bytes) -> MdlctResult:
    """Unpack with provenance: record count, whether a header was stripped, warnings."""
    records, header_stripped, warnings = _read_records(data)
    documents = _split_documents(records)
    if not documents:
        raise MdlctError(
            "MDLCT payload contains no complete CTAB record (no 'M  END')",
            details={"record_count": len(records), "byte_length": len(data)},
        )
    mapping: dict[str, bytes] = {}
    for index, lines in enumerate(documents):
        key = "molfile" if index == 0 else f"molfile#{index + 1}"
        mapping[key] = _molfile_bytes(lines)
    return MdlctResult(
        documents=mapping,
        record_count=len(records),
        header_stripped=header_stripped,
        warnings=tuple(warnings),
    )


def is_mdlct(data: bytes) -> bool:
    """Strict structural probe: does ``data`` frame as MDLCT *and* end a CTAB?"""
    try:
        result = unpack_mdlct_detail(data)
    except MdlctError:
        return False
    return result.ok


def pack_mdlct(molblocks: str | Iterable[str]) -> bytes:
    """Build an MDLCT container from one Molfile or several.

    Each line becomes a length-prefixed record; every document is terminated by
    ``M  END`` if it is not already. Lines longer than 255 bytes cannot be framed
    (one-byte length) and raise :class:`MdlctError` instead of silently splitting
    chemistry across records.
    """
    documents = [molblocks] if isinstance(molblocks, str) else list(molblocks)
    if not documents:
        raise MdlctError("pack_mdlct needs at least one Molfile")
    out = bytearray()
    for index, block in enumerate(documents):
        lines = block.splitlines()
        if not lines:
            raise MdlctError(f"document {index + 1} is empty")
        if lines[-1].strip() != _CTAB_END:
            lines.append(_CTAB_END)
        for line in lines:
            encoded = line.encode("utf-8")
            if len(encoded) > 255:
                raise MdlctError(
                    "MDLCT records are length-prefixed with one byte; line exceeds 255 bytes",
                    details={"document": index + 1, "line_bytes": len(encoded)},
                )
            out.append(len(encoded))
            out.extend(encoded)
    return bytes(out)


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #


def _read_records(data: bytes) -> tuple[list[str], bool, list[str]]:
    if not isinstance(data, (bytes, bytearray)):
        raise MdlctError("MDLCT payload must be bytes", details={"type": type(data).__name__})
    payload = bytes(data)
    warnings: list[str] = []
    header_stripped = False
    if payload.startswith(MDLCT_MAGIC):
        payload = payload[len(MDLCT_MAGIC):]
        header_stripped = True
        while payload.startswith(b"\r\n"):
            payload = payload[2:]
        while payload.startswith(b"\n") or payload.startswith(b"\r"):
            payload = payload[1:]
    if not payload:
        raise MdlctError("MDLCT payload is empty")

    records: list[str] = []
    position = 0
    total = len(payload)
    while position < total:
        length = payload[position]
        position += 1
        if length == 0:
            records.append("")
            continue
        if position + length > total:
            raise MdlctError(
                "truncated MDLCT record: declared length exceeds remaining bytes",
                details={
                    "record_index": len(records),
                    "byte_offset": position - 1,
                    "declared": length,
                    "remaining": total - position,
                },
            )
        chunk = payload[position:position + length]
        position += length
        text, note = _decode_record(chunk)
        if note:
            warnings.append(f"record {len(records)}: {note}")
        records.append(text)
    return records, header_stripped, warnings


def _decode_record(chunk: bytes) -> tuple[str, str | None]:
    try:
        return chunk.decode("ascii"), None
    except UnicodeDecodeError:
        pass
    try:
        return chunk.decode("utf-8"), "decoded non-ASCII record as UTF-8"
    except UnicodeDecodeError:
        return chunk.decode("latin-1"), "decoded non-ASCII record as latin-1 (byte-preserving)"


def _split_documents(records: list[str]) -> list[list[str]]:
    documents: list[list[str]] = []
    current: list[str] = []
    for record in records:
        marker = record.strip()
        if marker == _SDF_DELIMITER:
            if _has_content(current):
                documents.append(current)
            current = []
            continue
        current.append(record)
        if marker == _CTAB_END:
            documents.append(current)
            current = []
    if _has_content(current):
        # A CTAB without "M  END" is incomplete; surface it instead of dropping it.
        raise MdlctError(
            "trailing MDLCT records form a CTAB that never reaches 'M  END'",
            details={"trailing_records": [record[:40] for record in current[:3]]},
        )
    return documents


def _has_content(lines: list[str]) -> bool:
    return any(line.strip() for line in lines)


def _molfile_bytes(lines: list[str]) -> bytes:
    return ("\n".join(lines) + "\n").encode("utf-8")
