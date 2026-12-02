"""Clipboard payload classification (W2-C deliverable 1).

Priority is fixed and structural — **CDXML -> V2000/V3000 Molfile -> SMILES** —
and every decision carries written evidence, so a caller can explain *why* a
payload was classified. It is deliberately not "try each parser and keep the
first that works": a SMILES that happens to contain the literal ``V3000`` must
never be mistaken for a Molfile.

A binary CDX stream is a separate branch (``format == "cdx"``) because CDX is
the ChemDraw tagged-binary container, not text; it is handed to Indigo.

Definitions used here (see ``docs/chemex-v2/status/W2-C.md``):

* CDXML — an XML document whose root element is ``CDXML`` or whose namespace
  carries the cdxml name. The XML-first check makes CDXML win over any embedded
  Molfile-looking text.
* Molfile — a counts line occurs at the header depth (``lines[offset + 3]``,
  offset 0..3) and names ``V2000`` or ``V3000``; for V3000 the body must also
  contain a ``M  V30`` CTAB record. A bare occurrence of ``V3000`` anywhere in
  arbitrary text is not enough.
* SMILES — RDKit parses the first non-empty line into at least one atom.
* anything else — a structured :class:`~.errors.ClipboardError`, never an
  uncaught parser exception.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import Literal

from .errors import ClipboardError, UnsupportedContent

__all__ = [
    "CDX",
    "CDXML",
    "CDX_MAGIC",
    "CLIPBOARD_FORMATS",
    "ClassifyResult",
    "ClipboardFormat",
    "MOLFILE",
    "SMILES",
    "TEXT_FORMATS",
    "classify_clipboard",
    "classify_clipboard_text",
    "detect_content_format",
]

ClipboardFormat = Literal["cdx", "cdxml", "molfile", "smiles"]

#: Canonical order, identical to ``contracts/v2/model.ts`` CLIPBOARD_FORMATS.
CLIPBOARD_FORMATS: tuple[ClipboardFormat, ...] = ("cdx", "cdxml", "molfile", "smiles")
TEXT_FORMATS: tuple[ClipboardFormat, ...] = ("cdxml", "molfile", "smiles")

CDX: ClipboardFormat = "cdx"
CDXML: ClipboardFormat = "cdxml"
MOLFILE: ClipboardFormat = "molfile"
SMILES: ClipboardFormat = "smiles"

#: 8-byte signature of every CDX stream: ``VjCD0100`` (ChemDraw CDX spec header).
CDX_MAGIC = b"VjCD0100"

#: Counts line: atom count, bond count, ..., optional ``V2000``/``V3000`` token.
_COUNTS_LINE = re.compile(r"^\s*\d+\s+\d+\b.*\bV(2000|3000)\s*$")
_V3000_CTAB = re.compile(r"^M\s+V30\b")
_BOM = "\ufeff"


@dataclass(frozen=True)
class ClassifyResult:
    """Outcome of :func:`classify_clipboard`.

    ``format`` is ``None`` only when ``error`` is set; exactly one of the two is
    populated. ``evidence`` is a short machine-readable reason
    (``xml_root_cdxml``, ``counts_line_v3000``, ``rdkit_parsed_smiles``, ...).
    """

    format: ClipboardFormat | None
    evidence: str
    error: ClipboardError | None = None

    @property
    def ok(self) -> bool:
        return self.format is not None


def classify_clipboard_text(text: str | bytes) -> ClipboardFormat:
    """Classify clipboard text, returning the frozen format literal.

    Raises :class:`~.errors.ClipboardError` (structured: ``code``, ``message``,
    ``details.evidence``) when no format matches — the function never lets a
    parser exception escape. Use :func:`classify_clipboard` for a non-raising
    result object.
    """
    result = classify_clipboard(text)
    if result.format is None:
        assert result.error is not None  # invariant of classify_clipboard
        raise result.error
    return result.format


def classify_clipboard(content: str | bytes) -> ClassifyResult:
    """Never-raising classification with evidence. Accepts text or raw bytes."""
    try:
        return _classify(content)
    except ClipboardError as error:  # already structured
        return ClassifyResult(None, _evidence_of(error), error)
    except Exception as error:  # pragma: no cover - defensive, must not leak
        wrapped = UnsupportedContent(
            f"clipboard classification failed unexpectedly: {type(error).__name__}",
            details={"exception": str(error)[:200]},
        )
        return ClassifyResult(None, "unexpected_error", wrapped)


def detect_content_format(content: bytes) -> ClassifyResult:
    """Classify raw uploaded bytes (used by ``POST /chem/parse`` with ``auto``).

    CDX is recognised by its 8-byte signature; everything else must decode as
    UTF-8 text and go through the text classifier.
    """
    if not isinstance(content, (bytes, bytearray)):
        return ClassifyResult(
            None,
            "not_bytes",
            UnsupportedContent("content must be bytes", details={"type": type(content).__name__}),
        )
    data = bytes(content)
    if data.startswith(CDX_MAGIC):
        return ClassifyResult(CDX, "cdx_signature")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        return ClassifyResult(
            None,
            "undecodable_binary",
            UnsupportedContent(
                "content is neither a CDX stream (VjCD0100 signature) nor UTF-8 text",
                details={"byte_offset": error.start, "reason": error.reason},
            ),
        )
    return classify_clipboard(text)


# --------------------------------------------------------------------------- #
# Internals
# --------------------------------------------------------------------------- #


def _classify(content: str | bytes) -> ClassifyResult:
    if isinstance(content, (bytes, bytearray)):
        return detect_content_format(bytes(content))
    if not isinstance(content, str):
        raise UnsupportedContent(
            "clipboard content must be str or bytes", details={"type": type(content).__name__}
        )

    text = content.lstrip(_BOM)
    if not text.strip():
        raise UnsupportedContent("clipboard content is empty or whitespace only")

    # 1. CDXML wins: a ChemDraw XML document may embed a Molfile-looking text
    #    object, so XML is inspected before any line-oriented heuristic.
    xml_evidence = _cdxml_evidence(text)
    if xml_evidence is not None:
        return ClassifyResult(CDXML, xml_evidence)

    # 2. Molfile: counts line at the header depth, and V3000 needs its CTAB.
    molfile_evidence = _molfile_evidence(text)
    if molfile_evidence is not None:
        return ClassifyResult(MOLFILE, molfile_evidence)

    # 3. SMILES: RDKit is the authority; the first non-empty line is the candidate
    #    because clipboards routinely append a trailing newline or metadata line.
    smiles_evidence = _smiles_evidence(text)
    if smiles_evidence is not None:
        return ClassifyResult(SMILES, smiles_evidence)

    raise UnsupportedContent(
        "content is not CDXML, a V2000/V3000 Molfile, SMILES or a CDX stream",
        details={
            "evidence": ["no_cdxml_root", "no_counts_line_at_header_depth", "rdkit_smiles_parse_failed"],
            "preview": _preview(text),
            "line_count": len(text.splitlines()),
        },
    )


def _cdxml_evidence(text: str) -> str | None:
    """Return evidence for CDXML, ``None`` if this is not CDXML.

    Raises :class:`UnsupportedContent` for well-formed XML that is *not* CDXML:
    that is a definitive negative, not something to re-test as Molfile/SMILES.
    """
    head = text.lstrip()
    if not head.startswith("<"):
        return None
    if "<CDXML" in text or "<cdxml" in text:
        return "xml_cdxml_element"
    try:
        root = ET.fromstring(head)
    except ET.ParseError:
        return None  # "<" starts the text but it is not XML; fall through
    tag = root.tag
    local = tag.rsplit("}", 1)[-1] if "}" in tag else tag
    namespace = tag[1:].split("}", 1)[0] if tag.startswith("{") else ""
    if local.upper() == "CDXML" or "cdxml" in namespace.lower():
        return "xml_root_cdxml"
    raise UnsupportedContent(
        "XML document is well formed but its root is not CDXML",
        details={"root_local_name": local, "root_namespace": namespace},
    )


def _molfile_evidence(text: str) -> str | None:
    """Return evidence for a V2000/V3000 Molfile, else ``None``.

    ``offset`` absorbs clipboard padding: a Molfile's first line (molecule name)
    may itself be blank, and some clipboards prepend a blank line. The counts
    line must still sit exactly three lines below the header start.
    """
    lines = text.splitlines()
    for offset in range(0, 4):
        # Clipboard padding is the only tolerated prefix: a blank line may be
        # prepended, but prose lines must never push a counts line into range
        # (that would make "some text ... V3000" look like a Molfile).
        if any(lines[index].strip() for index in range(offset)):
            continue
        index = offset + 3
        if index >= len(lines):
            break
        match = _COUNTS_LINE.match(lines[index])
        if match is None:
            continue
        version = match.group(1)
        if version == "2000":
            return "counts_line_v2000"
        body = "\n".join(lines[offset:])
        if any(_V3000_CTAB.match(line) for line in body.splitlines()):
            return "counts_line_v3000_with_m_v30"
        # A V3000 counts line without a CTAB block is broken, not a Molfile:
        # keep looking (and eventually report an unsupported payload).
        continue
    return None


def _smiles_evidence(text: str) -> str | None:
    candidate = _smiles_candidate(text)
    if not candidate:
        return None
    from rdkit import Chem  # local import: keeps classification importable alone

    molecule = Chem.MolFromSmiles(candidate)
    if molecule is None or molecule.GetNumAtoms() == 0:
        return None
    return "rdkit_parsed_smiles"


def _smiles_candidate(text: str) -> str | None:
    for line in text.splitlines():
        candidate = line.strip()
        if candidate:
            return candidate
    return None


def _preview(text: str, limit: int = 80) -> str:
    collapsed = " ".join(text.split())
    return collapsed[:limit]


def _evidence_of(error: ClipboardError) -> str:
    raw = error.details.get("evidence")
    if isinstance(raw, list) and raw:
        return str(raw[0])
    return "unclassified"
