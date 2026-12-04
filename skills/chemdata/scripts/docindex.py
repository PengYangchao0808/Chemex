"""docindex -- deterministic Chemical Document Index for one PDF (zero model calls).

Why this module exists
----------------------
The V0.1.5 document agents re-read whole PDFs on every turn (dev recall 50.3%, blind recall
21.6%, roughly 5M tokens per paper).  The failure was not comprehension but *location*: ChemEx
can use context when it finds it, yet it cannot reliably find every scheme, table, caption or
experimental paragraph that mentions a compound, a set of conditions or a yield.  This module
builds the missing index once per PDF -- page texts, section ranges, scheme/figure/table
captions, compound labels, procedure paragraphs and citation markers -- so a later agent can ask
"where is 3a", "which scheme reports these conditions", "what is the caption of Figure 2" and
"which page mentions 78%" and receive a bounded pointer instead of the whole paper.

Guarantees
----------
* No model call, no OCR, no network.  Pure text/layout extraction (pymupdf, pypdf fallback).
* Deterministic: rebuilding the same PDF yields byte-identical JSON.  ``producedAt`` is a
  reproducible-build stamp (``SOURCE_DATE_EPOCH`` or the Unix epoch), never wall-clock time.
* Bounded answers: ``lookup``/``section`` return snippets (<= 300 chars each), never the whole
  document text; the stored index is the only place the full text lives.
* Honest: a heuristic that cannot recover a value is ``null``/``[]`` plus a warning.  The index
  never invents a figure bbox, a caption, a page or an instance count.

CLI::

    python docindex.py build --pdf paper.pdf [--out index.json] --json
    python docindex.py lookup --index index.json --label 3a --json
    python docindex.py section --index index.json --page 7 --json
    python docindex.py coverage --index index.json --package package.json --json
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from typing import Any

from _common import (
    ChemDataError,
    dumps,
    main,
    parse_argv,
    read_bytes,
    read_text,
    require_option,
    sha256_bytes,
    write_bytes,
)

# Agent C's optional shared cache module.  Contract (agreed with the V0.1.6 lead):
#   get_or_compute(namespace: str, version: str, key: object, builder) -> (value, is_hit)
# It is imported defensively: the module may not exist yet, and a different signature must never
# break the index builder.  The local deterministic disk cache below always works on its own.
try:  # pragma: no cover - exercised only when the module is present
    from cache import get_or_compute as _shared_cache  # type: ignore
except Exception:  # noqa: BLE001 - ImportError or a partially written module
    _shared_cache = None  # type: ignore[assignment]

TOOL = "docindex"
INDEX_SCHEMA = "chemdata.document-index/1"
PARSER_NAME = "chemdata-docindex"
PARSER_VERSION = "0.1.6"
SUBCOMMANDS = ("build", "lookup", "section", "coverage")

_SNIPPET_LIMIT = 300
_TABLE_BODY_LIMIT = 1400
_CAPTION_LIMIT = 700
_CONTEXT_LIMIT = 400
_PARSER_SOURCE_SHA256: str | None = None


def parser_source_sha256() -> str:
    """SHA-256 of this module's source file.

    Cached indices are keyed on the PDF plus this digest: editing the parser invalidates every
    stale index even if the human-readable version string was not bumped, so a cache hit can
    never serve an index built by different code.
    """
    global _PARSER_SOURCE_SHA256
    if _PARSER_SOURCE_SHA256 is None:
        try:
            with open(os.path.abspath(__file__), "rb") as handle:
                _PARSER_SOURCE_SHA256 = hashlib.sha256(handle.read()).hexdigest()
        except OSError:  # pragma: no cover - defensive: a missing source file still runs
            _PARSER_SOURCE_SHA256 = "unknown"
    return _PARSER_SOURCE_SHA256


def cache_key_version() -> str:
    """Cache version string: parser version plus the source digest."""
    return "{}:{}".format(PARSER_VERSION, parser_source_sha256()[:16])

# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
_WS = re.compile(r"\s+")


def _norm(text: str) -> str:
    """Collapse every whitespace run (newlines included) to one space."""
    return _WS.sub(" ", text or "").strip()


def _clip(text: str, limit: int) -> str:
    text = text or ""
    return text if len(text) <= limit else text[:limit]


def _round_bbox(bbox: Any) -> list[float] | None:
    if not bbox:
        return None
    try:
        values = [round(float(value), 2) for value in bbox]
    except (TypeError, ValueError):
        return None
    if len(values) != 4:
        return None
    return values


def _repo_root() -> str | None:
    """Walk up from this file until a directory containing skills/chemdata/scripts is seen."""
    path = os.path.dirname(os.path.abspath(__file__))
    for _ in range(8):
        if os.path.isdir(os.path.join(path, "skills", "chemdata", "scripts")):
            return path
        parent = os.path.dirname(path)
        if parent == path:
            break
        path = parent
    return None


def cache_root() -> str:
    """Cache root: CHEMDATA_CACHE override, else <repo>/_data/v016/cache."""
    override = os.environ.get("CHEMDATA_CACHE")
    if override:
        return os.path.abspath(override)
    repo = _repo_root()
    if repo:
        return os.path.join(repo, "_data", "v016", "cache")
    return os.path.join(os.path.expanduser("~"), ".cache", "chemdata")


def cache_index_path(pdf_sha256: str, cache_dir: str | None = None) -> str:
    root = os.path.abspath(cache_dir) if cache_dir else cache_root()
    return os.path.join(root, "doc", pdf_sha256, "document_index.json")


def produced_at() -> str:
    """Reproducible-build timestamp: SOURCE_DATE_EPOCH or the Unix epoch, never wall clock."""
    raw = os.environ.get("SOURCE_DATE_EPOCH")
    if raw and str(raw).strip().isdigit():
        stamp = datetime.fromtimestamp(int(str(raw).strip()), timezone.utc)
        return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")
    return "1970-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# PDF engines: pymupdf preferred, pypdf fallback (text only, no layout)
# ---------------------------------------------------------------------------
def _load_engine() -> tuple[str | None, Any]:
    try:
        import pymupdf  # noqa: PLC0415

        return "pymupdf", pymupdf
    except Exception:  # noqa: BLE001 - try the legacy import name next
        pass
    try:
        import warnings

        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import fitz  # noqa: PLC0415

        return "fitz", fitz
    except Exception:  # noqa: BLE001
        return None, None


def engine_status() -> dict[str, Any]:
    status: dict[str, Any] = {"pymupdf": None, "pypdf": None}
    try:
        import pymupdf  # noqa: PLC0415

        status["pymupdf"] = str(getattr(pymupdf, "__version__", "unknown"))
    except Exception:  # noqa: BLE001
        status["pymupdf"] = None
    try:
        import pypdf  # noqa: PLC0415

        status["pypdf"] = str(getattr(pypdf, "__version__", "unknown"))
    except Exception:  # noqa: BLE001
        status["pypdf"] = None
    return status


def _extract_pymupdf(module: Any, pdf_path: str, data: bytes) -> dict[str, Any]:
    try:
        document = module.open(stream=data, filetype="pdf")
    except Exception:  # noqa: BLE001 - fall back to a path open (stream API differences)
        try:
            document = module.open(pdf_path)
        except Exception as exc:  # noqa: BLE001
            raise ChemDataError(
                "missing_input",
                f"cannot parse PDF {pdf_path}: {exc}",
                hint="check that the file is a valid, unencrypted PDF",
            ) from exc
    try:
        if getattr(document, "needs_pass", False):
            raise ChemDataError(
                "missing_input",
                f"PDF {pdf_path} is encrypted",
                hint="decrypt the PDF before indexing it (docindex performs no decryption)",
            )
        metadata = {}
        try:
            raw_meta = document.metadata or {}
            metadata = {str(key): str(value) for key, value in raw_meta.items() if value}
        except Exception:  # noqa: BLE001 - metadata is best effort
            metadata = {}
        pages: list[dict[str, Any]] = []
        for index in range(document.page_count):
            page = document.load_page(index)
            rect = page.rect
            blocks: list[dict[str, Any]] = []
            try:
                raw_blocks = page.get_text("blocks")
            except Exception:  # noqa: BLE001
                raw_blocks = []
            for block in raw_blocks:
                if len(block) < 5:
                    continue
                text = str(block[4] or "")
                if not text.strip():
                    continue
                try:
                    box = [float(block[0]), float(block[1]), float(block[2]), float(block[3])]
                except (TypeError, ValueError):
                    box = None
                blocks.append({"bbox": box, "text": text})
            pages.append(
                {
                    "page": index + 1,
                    "width": float(rect.width),
                    "height": float(rect.height),
                    "blocks": blocks,
                    "images": None,
                    "drawings": None,
                    "loaded": page,
                }
            )
        return {
            "engine": "pymupdf",
            "engineVersion": str(getattr(module, "__version__", "unknown")),
            "metadata": metadata,
            "pages": pages,
            "document": document,
        }
    except BaseException:
        try:
            document.close()
        except Exception:  # noqa: BLE001
            pass
        raise


def _extract_pypdf(pdf_path: str, data: bytes) -> dict[str, Any]:
    try:
        import io

        from pypdf import PdfReader  # noqa: PLC0415
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "provider_not_configured",
            "neither pymupdf nor pypdf is installed, so PDF text extraction is unavailable",
            hint="install pymupdf (pip install pymupdf); no OCR fallback is offered",
        ) from exc
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "missing_input",
            f"cannot parse PDF {pdf_path}: {exc}",
            hint="check that the file is a valid, unencrypted PDF",
        ) from exc
    if getattr(reader, "is_encrypted", False):
        raise ChemDataError(
            "missing_input",
            f"PDF {pdf_path} is encrypted",
            hint="decrypt the PDF before indexing it (docindex performs no decryption)",
        )
    pages: list[dict[str, Any]] = []
    for index, page in enumerate(reader.pages):
        try:
            text = page.extract_text() or ""
        except Exception:  # noqa: BLE001 - one bad page never kills the index
            text = ""
        blocks = [{"bbox": None, "text": text}] if text.strip() else []
        pages.append(
            {"page": index + 1, "width": 0.0, "height": 0.0, "blocks": blocks,
             "images": None, "drawings": None, "loaded": None}
        )
    metadata: dict[str, str] = {}
    try:
        for key, value in (reader.metadata or {}).items():
            if value is not None:
                metadata[str(key).lstrip("/")] = str(value)
    except Exception:  # noqa: BLE001
        metadata = {}
    return {
        "engine": "pypdf",
        "engineVersion": str(getattr(__import__("pypdf"), "__version__", "unknown")),
        "metadata": metadata,
        "pages": pages,
    }


def extract_pdf(pdf_path: str, data: bytes | None = None) -> dict[str, Any]:
    payload = read_bytes(pdf_path, what="PDF") if data is None else data
    engine, module = _load_engine()
    if engine is not None and module is not None:
        return _extract_pymupdf(module, pdf_path, payload)
    return _extract_pypdf(pdf_path, payload)


# ---------------------------------------------------------------------------
# Page assembly: deterministic reading order, canonical page text and block offsets
# ---------------------------------------------------------------------------
def _reading_order(blocks: list[dict[str, Any]], width: float) -> list[dict[str, Any]]:
    """Deterministic two-column-aware reading order.

    Full-width blocks act as horizontal dividers; between dividers the left column is read
    before the right column.  A single-column page is sorted top-to-bottom, left-to-right.
    """
    if not blocks:
        return []
    if width <= 0:
        return sorted(blocks, key=lambda b: (b["bbox"] or [0, 0])[1] if b["bbox"] else 0)

    def kind_of(block: dict[str, Any]) -> str:
        box = block.get("bbox")
        if not box:
            return "full"
        x0, _, x1, _ = box
        span = x1 - x0
        if span >= 0.62 * width:
            return "full"
        if x0 < 0.46 * width and x1 <= 0.60 * width:
            return "left"
        if x0 >= 0.44 * width and x1 > 0.48 * width:
            return "right"
        return "full"

    tagged = [(kind_of(block), block) for block in blocks]
    left = [block for kind, block in tagged if kind == "left"]
    right = [block for kind, block in tagged if kind == "right"]
    if not left or not right:
        return sorted(
            blocks,
            key=lambda b: ((b.get("bbox") or [0, 0, 0, 0])[1], (b.get("bbox") or [0, 0, 0, 0])[0]),
        )

    ordered = sorted(
        blocks,
        key=lambda b: ((b.get("bbox") or [0, 0, 0, 0])[1], (b.get("bbox") or [0, 0, 0, 0])[0]),
    )
    result: list[dict[str, Any]] = []
    band_left: list[dict[str, Any]] = []
    band_right: list[dict[str, Any]] = []

    def flush() -> None:
        for group in (band_left, band_right):
            group.sort(key=lambda b: ((b.get("bbox") or [0, 0, 0, 0])[1],
                                      (b.get("bbox") or [0, 0, 0, 0])[0]))
            result.extend(group)
            group.clear()

    for block in ordered:
        kind = kind_of(block)
        if kind == "full":
            flush()
            result.append(block)
        elif kind == "left":
            band_left.append(block)
        else:
            band_right.append(block)
    flush()
    return result


def _block_text(raw_text: str) -> str:
    """Keep internal line breaks (headings/captions need them); collapse runs of spaces."""
    text = str(raw_text or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    lines = [_WS.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line)


def _page_model(raw_page: dict[str, Any]) -> dict[str, Any]:
    blocks = _reading_order(raw_page.get("blocks") or [], raw_page.get("width") or 0.0)
    parts: list[str] = []
    cursor = 0
    kept: list[dict[str, Any]] = []
    for block in blocks:
        text = _block_text(block.get("text") or "")
        if not text:
            continue
        start = cursor
        parts.append(text)
        cursor += len(text) + 1
        kept.append({"bbox": block.get("bbox"), "text": text, "start": start, "end": start + len(text)})
    page_text = "\n".join(parts)
    return {
        "page": raw_page["page"],
        "width": raw_page.get("width") or 0.0,
        "height": raw_page.get("height") or 0.0,
        "text": page_text,
        "blocks": kept,
        "images": raw_page.get("images"),
        "drawings": raw_page.get("drawings"),
        "loaded": raw_page.get("loaded"),
    }


def _page_images(page: dict[str, Any]) -> list[list[float]]:
    if page.get("images") is not None:
        return page["images"]
    rects: list[list[float]] = []
    loaded = page.get("loaded")
    if loaded is not None:
        try:
            for info in loaded.get_image_info(xrefs=True):
                box = info.get("bbox")
                if not box:
                    continue
                values = [float(box[0]), float(box[1]), float(box[2]), float(box[3])]
                if values[2] - values[0] >= 20 and values[3] - values[1] >= 20:
                    rects.append(values)
        except Exception:  # noqa: BLE001 - bbox recovery is best effort
            rects = []
    page["images"] = rects
    return rects


def _page_drawings(page: dict[str, Any]) -> list[list[float]]:
    if page.get("drawings") is not None:
        return page["drawings"]
    rects: list[list[float]] = []
    loaded = page.get("loaded")
    if loaded is not None:
        try:
            for drawing in loaded.get_drawings():
                box = drawing.get("rect")
                if box is None:
                    continue
                values = [float(box.x0), float(box.y0), float(box.x1), float(box.y1)]
                width = values[2] - values[0]
                height = values[3] - values[1]
                if width < 1 and height < 1:
                    continue
                # Drop page-wide rules / column separators; keep the glyph-sized vector shapes.
                if width >= 0.8 * (page.get("width") or 1) and height < 6:
                    continue
                if height >= 0.8 * (page.get("height") or 1) and width < 6:
                    continue
                rects.append(values)
        except Exception:  # noqa: BLE001
            rects = []
    page["drawings"] = rects
    return rects


def _union(rects: list[list[float]]) -> list[float] | None:
    if not rects:
        return None
    return [
        min(rect[0] for rect in rects),
        min(rect[1] for rect in rects),
        max(rect[2] for rect in rects),
        max(rect[3] for rect in rects),
    ]


def _graphic_bbox(
    page: dict[str, Any], caption_bbox: list[float] | None, kind: str
) -> tuple[list[float] | None, str | None]:
    """Best-effort bbox of the scheme/figure graphic next to its caption.

    Raster images are exact.  Vector schemes are the union of the vector shapes on the
    preferred side of the caption (figures: above, schemes/charts: below; the other side is
    tried when the preferred side has too few shapes).  That union is an approximation, so
    the result is labelled ``vector_drawings_approx`` and never presented as pixel-perfect.
    """
    if not caption_bbox:
        return None, None
    cap_x0, cap_y0, cap_x1, cap_y1 = caption_bbox
    def overlaps(candidate: list[float]) -> bool:
        return candidate[2] >= cap_x0 - 20 and candidate[0] <= cap_x1 + 20

    images_above = [rect for rect in _page_images(page) if overlaps(rect) and rect[3] <= cap_y0 + 8]
    if images_above:
        return _round_bbox(_union(images_above)), "raster_images"

    all_drawings = [rect for rect in _page_drawings(page) if overlaps(rect)]
    above = [rect for rect in all_drawings if rect[3] <= cap_y0 + 8 and rect[1] >= cap_y0 - 460]
    below = [rect for rect in all_drawings if rect[1] >= cap_y1 - 8 and rect[3] <= cap_y1 + 500]
    preferred = below if kind in ("scheme", "chart") else above
    fallback = above if preferred is below else below
    for group, source in ((preferred, "vector_drawings_approx"), (fallback, "vector_drawings_approx")):
        if len(group) >= 3:
            return _round_bbox(_union(group)), source
    return _round_bbox(caption_bbox), "caption_block"


# ---------------------------------------------------------------------------
# Sections
# ---------------------------------------------------------------------------
_KNOWN_HEADINGS = {
    "ABSTRACT": "abstract",
    "INTRODUCTION": "introduction",
    "RESULTS AND DISCUSSION": "results and discussion",
    "RESULTS": "results",
    "DISCUSSION": "discussion",
    "EXPERIMENTAL SECTION": "experimental section",
    "EXPERIMENTAL": "experimental",
    "CONCLUSION": "conclusion",
    "CONCLUSIONS": "conclusions",
    "ASSOCIATED CONTENT": "associated content",
    "SUPPORTING INFORMATION": "supporting information",
    "AUTHOR INFORMATION": "author information",
    "ACKNOWLEDGMENTS": "acknowledgments",
    "ACKNOWLEDGEMENTS": "acknowledgments",
    "REFERENCES": "references",
    "REFERENCES AND NOTES": "references",
    "NOTES": "notes",
    "BIBLIOGRAPHY": "bibliography",
}
_HEADING_PREFIX_RE = re.compile(
    r"^\s*[\u25a0\u25a1#>*]?\s*(ABSTRACT|INTRODUCTION|RESULTS AND DISCUSSION|EXPERIMENTAL SECTION|"
    r"ASSOCIATED CONTENT|AUTHOR INFORMATION|ACKNOWLEDGMENTS?|REFERENCES AND NOTES|BIBLIOGRAPHY)\b\s*:?\s*",
    re.IGNORECASE,
)
_NUMBERED_HEADING_RE = re.compile(r"^(\d+(?:\.\d+)*)\.?\s+([A-Z][^\n]{2,90})$")
_NUMBERED_HEADING_BAD = (
    "Hz", "NMR", "ppm", "\u03b4", " J ", "(d,", "(s,", "(m,", "(t,", "(q,", "(dd,",
    "mg", "mmol", "mL", "equiv", "%", "\u00b0C", "calcd", "found", "MS", "IR",
)


def _heading_from_line(line: str) -> tuple[str, str] | None:
    """Return (heading, kind) when a line is a section heading, else None."""
    stripped = line.strip().lstrip("\u25a0\u25a1#*>").strip()
    if not stripped or len(stripped) > 100:
        return None
    upper = _WS.sub(" ", stripped.upper()).rstrip(":").strip()
    if upper in _KNOWN_HEADINGS:
        return upper, "uppercase"
    prefix = _HEADING_PREFIX_RE.match(stripped)
    if prefix and len(stripped) > len(prefix.group(0)) + 1:
        word = _WS.sub(" ", prefix.group(1).upper()).strip()
        if word in _KNOWN_HEADINGS:
            return word, "uppercase_inline"
    numbered = _NUMBERED_HEADING_RE.match(stripped)
    if numbered:
        body = numbered.group(2)
        if any(token in body for token in _NUMBERED_HEADING_BAD):
            return None
        if body.count(",") > 3 or body.endswith((".", ":")):
            return None
        if len(body.split()) > 12:
            return None
        return stripped.rstrip(".:"), "numbered"
    return None


def _find_headings(pages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for page in pages:
        for block in page["blocks"]:
            line_start = block["start"]
            for line in block["text"].split("\n"):
                found = _heading_from_line(line)
                if found is not None:
                    heading, kind = found
                    normalized = _KNOWN_HEADINGS.get(
                        heading.rstrip(":").upper(), _WS.sub(" ", heading.lower())
                    )
                    # On page 1 "Supporting Information" is the ACS sidebar link, not a heading.
                    if not (page["page"] == 1 and normalized == "supporting information"):
                        events.append(
                            {
                                "heading": heading,
                                "normalized": normalized,
                                "kind": kind,
                                "page": page["page"],
                                "charStart": line_start,
                            }
                        )
                line_start += len(line) + 1
    events.sort(key=lambda event: (event["page"], event["charStart"]))
    # Collapse repeated headings (running headers / continuation pages): keep the first.
    collapsed: list[dict[str, Any]] = []
    seen: set[str] = set()
    for event in events:
        key = event["normalized"]
        if key in seen and event["kind"] == "uppercase":
            continue
        if collapsed and collapsed[-1]["normalized"] == key and event["page"] == collapsed[-1]["page"]:
            continue
        seen.add(key)
        collapsed.append(event)
    return collapsed


def _build_sections(pages: list[dict[str, Any]], events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    page_count = len(pages)
    sections: list[dict[str, Any]] = []
    if not events:
        return [
            {
                "id": "sec-1",
                "heading": "BODY",
                "normalized": "body",
                "kind": "fallback",
                "pageStart": 1,
                "pageEnd": page_count,
                "charStart": 0,
            }
        ]
    if events[0]["page"] > 1:
        sections.append(
            {
                "id": "sec-1",
                "heading": "FRONT MATTER",
                "normalized": "front matter",
                "kind": "fallback",
                "pageStart": 1,
                "pageEnd": events[0]["page"] - 1,
                "charStart": 0,
            }
        )
    for index, event in enumerate(events):
        next_page = events[index + 1]["page"] if index + 1 < len(events) else page_count
        sections.append(
            {
                "id": "sec-{}".format(index + 1),
                "heading": event["heading"],
                "normalized": event["normalized"],
                "kind": event["kind"],
                "pageStart": event["page"],
                "pageEnd": max(event["page"], next_page),
                "charStart": event["charStart"],
            }
        )
    # A heading on the same page as the previous section must not shrink the previous range.
    for index in range(len(sections) - 1):
        if sections[index]["pageEnd"] < sections[index]["pageStart"]:
            sections[index]["pageEnd"] = sections[index]["pageStart"]
    return sections


def _section_for_page(sections: list[dict[str, Any]], page: int) -> dict[str, Any] | None:
    for section in sections:
        if section["pageStart"] <= page <= section["pageEnd"]:
            return section
    return None


# ---------------------------------------------------------------------------
# Captions: schemes, figures, charts and tables
# ---------------------------------------------------------------------------
_CAPTION_RE = re.compile(
    r"(?P<kind>Scheme|Figure|Chart|Table)\s+(?P<label>(?:S)?\d{1,3}[A-Z]?)\.",
    re.IGNORECASE,
)


def _caption_candidates(block_text: str) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for match in _CAPTION_RE.finditer(block_text):
        at_line_start = match.start() == 0 or block_text[match.start() - 1] == "\n"
        kind = match.group("kind").capitalize()
        if kind == "Chart":
            kind = "chart"
        else:
            kind = kind.lower()
        candidates.append(
            {
                "kind": kind,
                "label": "{} {}".format(match.group("kind").capitalize(), match.group("label")),
                "labelPart": match.group("label"),
                "start": match.start(),
                "end": match.end(),
                "atLineStart": at_line_start,
            }
        )
    return candidates


def _dedupe_captions(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep one entry per printed label; prefer the block-initial, longest caption."""
    grouped: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        grouped.setdefault(entry["label"].lower(), []).append(entry)
    kept: list[dict[str, Any]] = []
    for label in sorted(grouped):
        options = grouped[label]
        options.sort(
            key=lambda entry: (
                0 if entry.get("captionAtBlockStart") else 1,
                -len(entry.get("caption") or ""),
                entry["page"],
                entry.get("charStart", 0),
            )
        )
        kept.append(options[0])
    kept.sort(key=lambda entry: (entry["page"], entry.get("charStart", 0), entry["label"]))
    used: set[str] = set()
    for entry in kept:
        base = entry["id"]
        if base in used:
            entry["id"] = "{}-p{}".format(base, entry["page"])
        used.add(entry["id"])
    return kept


def _captions_on_pages(
    pages: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    *,
    kinds: tuple[str, ...],
    source_kind: str,
) -> list[dict[str, Any]]:
    """Extract one caption record per printed label for the requested caption kinds."""
    entries: list[dict[str, Any]] = []
    for page in pages:
        caption_blocks = [block for block in page["blocks"] if _CAPTION_RE.search(block["text"])]
        if not caption_blocks:
            continue
        section = _section_for_page(sections, page["page"])
        section_hint = section["normalized"] if section else None
        for block_index, block in enumerate(page["blocks"]):
            candidates = _caption_candidates(block["text"])
            if not candidates:
                continue
            for position, candidate in enumerate(candidates):
                if not candidate["atLineStart"] or candidate["kind"] not in kinds:
                    continue
                next_start = (
                    candidates[position + 1]["start"]
                    if position + 1 < len(candidates)
                    else len(block["text"])
                )
                caption_raw = block["text"][candidate["start"]:next_start]
                caption = _clip(_norm(caption_raw), _CAPTION_LIMIT)
                remainder = _norm(block["text"][next_start:]) if next_start < len(block["text"]) else ""
                context_parts = [remainder] if remainder else []
                if len(_norm(" ".join(context_parts))) < 60 and block_index + 1 < len(page["blocks"]):
                    following = page["blocks"][block_index + 1]["text"]
                    if not _CAPTION_RE.match(following):
                        context_parts.append(_norm(following))
                context = _clip(_norm(" ".join(context_parts)), _CONTEXT_LIMIT)
                bbox = block.get("bbox")
                entry: dict[str, Any] = {
                    "id": "{}-{}".format(candidate["kind"], candidate["labelPart"].lower()),
                    "kind": source_kind if source_kind != "figure" else candidate["kind"],
                    "captionKind": candidate["kind"],
                    "label": candidate["label"],
                    "page": page["page"],
                    "charStart": block["start"] + candidate["start"],
                    "caption": caption,
                    "context": context,
                    "captionAtBlockStart": candidate["start"] == 0,
                    "section": section_hint,
                    "bbox": _round_bbox(bbox),
                }
                if source_kind == "figure":
                    graphic, graphic_source = _graphic_bbox(page, entry["bbox"], candidate["kind"])
                    entry["bbox"] = graphic if graphic is not None else entry["bbox"]
                    entry["bboxSource"] = graphic_source
                else:
                    entry["bboxSource"] = "caption_block" if bbox else None
                entries.append(entry)
    return _dedupe_captions(entries)


_RGROUP_FAMILIES = (
    ("rgroup", re.compile(r"\bR\s?[1-4]\b")),
    ("yield", re.compile(r"\byields?\b", re.IGNORECASE)),
    ("entry", re.compile(r"\bentr(?:y|ies)\b", re.IGNORECASE)),
    ("substrate", re.compile(r"\bsubstrates?\b", re.IGNORECASE)),
)


def _scope_signals(text: str) -> list[str]:
    return [name for name, pattern in _RGROUP_FAMILIES if pattern.search(text or "")]


def _table_body(pages: list[dict[str, Any]], page_index: int, block_index: int) -> str:
    page = pages[page_index]
    parts: list[str] = []
    length = 0
    following = page["blocks"][block_index + 1:]
    for block in following:
        if _CAPTION_RE.search(block["text"]) and _caption_candidates(block["text"])[0]["atLineStart"]:
            break
        parts.append(_norm(block["text"]))
        length += len(parts[-1])
        if length >= _TABLE_BODY_LIMIT:
            break
    return _clip(_norm(" ".join(parts)), _TABLE_BODY_LIMIT)


def _find_tables(pages: list[dict[str, Any]], sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for page_index, page in enumerate(pages):
        section = _section_for_page(sections, page["page"])
        section_hint = section["normalized"] if section else None
        for block_index, block in enumerate(page["blocks"]):
            candidates = _caption_candidates(block["text"])
            for position, candidate in enumerate(candidates):
                if candidate["kind"] != "table" or not candidate["atLineStart"]:
                    continue
                next_start = (
                    candidates[position + 1]["start"]
                    if position + 1 < len(candidates)
                    else len(block["text"])
                )
                caption = _clip(_norm(block["text"][candidate["start"]:next_start]), _CAPTION_LIMIT)
                body = _table_body(pages, page_index, block_index)
                scope_text = caption + " " + body
                signals = _scope_signals(scope_text)
                entries.append(
                    {
                        "id": "table-{}".format(candidate["labelPart"].lower()),
                        "kind": "table",
                        "label": candidate["label"],
                        "page": page["page"],
                        "charStart": block["start"] + candidate["start"],
                        "caption": caption,
                        "context": body,
                        "isRgroupScope": len(signals) >= 2,
                        "scopeSignals": signals,
                        "section": section_hint,
                        "bbox": _round_bbox(block.get("bbox")),
                        "bboxSource": "caption_block" if block.get("bbox") else None,
                        "candidateInstances": None,
                        "candidateInstancesReason": "not determinable from the text layer alone",
                    }
                )
    return _dedupe_captions(entries)


# ---------------------------------------------------------------------------
# Compounds
# ---------------------------------------------------------------------------
_COMPOUND_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?P<num>\d{1,3})(?P<suffix>[a-g]{1,3})(?P<prime>[\u2032']?)(?![A-Za-z0-9])"
)
_CHEM_CONTEXT_RE = re.compile(
    r"(compound|product|yield|equiv|mmol|\bmg\b|prepared|purified|isolated|synthesized|"
    r"chromatograph|substrate|analog|HRMS|recrystalli|eluting|derivative|reaction)",
    re.IGNORECASE,
)
_NAME_BOUNDARY_RE = re.compile(r"(?:\.\s+|[;]\s+|\u2022\s+)")


def _name_hint_before(text: str, start: int) -> str | None:
    """Recover the printed chemical name that precedes a ``(3a)`` style label.

    Experimental sections print ``Full chemical name (3a). Purified by ...``; the name is the
    text between the previous sentence boundary and the opening parenthesis of the label.
    Line wraps are not sentence boundaries: PDF extraction breaks names across lines.
    """
    before = text[max(0, start - 320):start]
    if not before.rstrip().endswith("("):
        return None
    candidate = before.rstrip()[:-1].strip()
    boundary = 0
    for match in _NAME_BOUNDARY_RE.finditer(candidate):
        boundary = match.end()
    candidate = candidate[boundary:].strip(" ,;:\u2013\u2014-")
    if len(candidate) < 6 or len(candidate) > 230:
        return None
    if not re.search(r"[A-Za-z]{3}", candidate):
        return None
    if candidate.count("(") != candidate.count(")"):
        return None
    if not re.search(r"[a-z]", candidate):
        return None
    return _norm(candidate)


def _compound_label(match: re.Match[str]) -> str:
    return "{}{}{}".format(match.group("num"), match.group("suffix"), match.group("prime") or "")


def _compound_occurrences(page_text: str) -> list[tuple[str, int]]:
    found: list[tuple[str, int]] = []
    for match in _COMPOUND_RE.finditer(page_text):
        end = match.end()
        # "1e-3" is scientific notation, not compound 1e.
        if end < len(page_text) and page_text[end] == "-" and end + 1 < len(page_text) \
                and page_text[end + 1].isdigit():
            continue
        found.append((_compound_label(match), match.start()))
    return found


def _find_compounds(
    pages: list[dict[str, Any]],
    sections: list[dict[str, Any]],
    source_pages: set[int],
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    aggregated: dict[str, dict[str, Any]] = {}
    for page in pages:
        section = _section_for_page(sections, page["page"])
        section_hint = section["normalized"] if section else None
        for label, start in _compound_occurrences(page["text"]):
            record = aggregated.setdefault(
                label,
                {
                    "label": label,
                    "firstPage": page["page"],
                    "pages": [],
                    "occurrences": [],
                    "contextSnippets": [],
                    "nameHints": [],
                    "chemContext": False,
                    "occurrenceCount": 0,
                    "sectionHint": section_hint,
                },
            )
            record["occurrenceCount"] += 1
            if page["page"] not in record["pages"]:
                record["pages"].append(page["page"])
            if len(record["occurrences"]) < 120:
                record["occurrences"].append({"page": page["page"], "charStart": start})
            else:
                record["occurrencesTruncated"] = True
            context = page["text"][max(0, start - 120):min(len(page["text"]), start + 160)]
            if _CHEM_CONTEXT_RE.search(context):
                record["chemContext"] = True
            if len(record["contextSnippets"]) < 6:
                snippet = _clip(_norm(context), _SNIPPET_LIMIT)
                if snippet and snippet not in {item["text"] for item in record["contextSnippets"]}:
                    record["contextSnippets"].append({"page": page["page"], "text": snippet})
            if len(record["nameHints"]) < 3:
                name = _name_hint_before(page["text"], start)
                if name and name not in {item["name"] for item in record["nameHints"]}:
                    record["nameHints"].append({"name": name, "page": page["page"]})
    compounds: list[dict[str, Any]] = []
    dropped = 0
    for label in sorted(aggregated):
        record = aggregated[label]
        strong = (
            record["occurrenceCount"] >= 2
            or record["chemContext"]
            or record["firstPage"] in source_pages
        )
        if not strong:
            dropped += 1
            continue
        record["pages"] = sorted(record["pages"])
        record["occurrences"].sort(key=lambda item: (item["page"], item["charStart"]))
        confidence = "high" if record["chemContext"] else ("medium" if record["occurrenceCount"] >= 2 else "low")
        compounds.append(
            {
                "label": label,
                "firstPage": record["firstPage"],
                "pages": record["pages"],
                "occurrenceCount": record["occurrenceCount"],
                "occurrences": record["occurrences"],
                "occurrencesTruncated": bool(record.get("occurrencesTruncated")),
                "contextSnippets": record["contextSnippets"],
                "nameHints": record["nameHints"],
                "confidence": confidence,
                "section": record["sectionHint"],
            }
        )
    compounds.sort(key=lambda entry: (entry["firstPage"], _natural_label_key(entry["label"])))
    return compounds, {"droppedLowConfidenceLabels": dropped}


def _natural_label_key(label: str) -> tuple[int, str]:
    match = re.match(r"(\d+)(.*)", label)
    if match:
        return int(match.group(1)), match.group(2)
    return 10 ** 6, label


# ---------------------------------------------------------------------------
# Procedures
# ---------------------------------------------------------------------------
_YIELD_RE = re.compile(r"\d{1,3}(?:\.\d+)?(?:\s*[-\u2013\u2014\u2212]\s*\d{1,3}(?:\.\d+)?)?\s*%")
_EXPERIMENT_RE = re.compile(
    r"(to a solution|to a mixture|was added|were added|are added|stirred|purified|chromatograph|"
    r"general procedure|the residue|was obtained|were obtained|recrystallized|recrystalli|elut|"
    r"quenched|concentrated under reduced pressure|dried over|isolated|synthesized|charged with)",
    re.IGNORECASE,
)
_PRODUCT_LABEL_RE = re.compile(
    r"\(\s*(?P<label>\d{1,3}[a-g]{1,3}[\u2032']?)\s*\)\s*[.:]"
)
_CONDITION_TYPES = ("temperature", "time", "pressure", "concentration", "equivalents", "amount")


def _condition_candidates(text: str) -> list[dict[str, Any]]:
    try:
        import normalize  # noqa: PLC0415 - lazy: the tool must exist even if normalize changes
    except Exception:  # noqa: BLE001
        return []
    try:
        scanned = normalize.scan_text(text)
    except Exception:  # noqa: BLE001 - candidate extraction is best effort
        return []
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for candidate in scanned.get("candidates") or []:
        kind = candidate.get("type")
        if kind not in _CONDITION_TYPES:
            continue
        raw = _norm(str(candidate.get("raw") or ""))
        key = (str(kind), raw)
        if not raw or key in seen:
            continue
        seen.add(key)
        candidates.append(
            {
                "type": kind,
                "raw": raw,
                "context": _clip(_norm(str(candidate.get("context") or "")), 80),
            }
        )
        if len(candidates) >= 16:
            break
    return candidates


def _find_procedures(pages: list[dict[str, Any]], sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    for page in pages:
        section = _section_for_page(sections, page["page"])
        section_hint = section["normalized"] if section else None
        blocks = page["blocks"]
        for block_index, block in enumerate(blocks):
            window = block["text"]
            extended = False
            if not (_YIELD_RE.search(window) and _EXPERIMENT_RE.search(window)):
                if block_index + 1 < len(blocks):
                    combined = window + " " + blocks[block_index + 1]["text"]
                    if (_YIELD_RE.search(combined) and _EXPERIMENT_RE.search(combined)):
                        window = combined
                        extended = True
                    else:
                        continue
                else:
                    continue
            if not (_YIELD_RE.search(window) and _EXPERIMENT_RE.search(window)):
                continue
            yields: list[str] = []
            for match in _YIELD_RE.finditer(window):
                raw = _norm(match.group(0))
                if raw not in yields:
                    yields.append(raw)
            product = _PRODUCT_LABEL_RE.search(window)
            labels: list[str] = []
            for match in _COMPOUND_RE.finditer(window):
                label = _compound_label(match)
                if label not in labels and len(labels) < 12:
                    labels.append(label)
            snippet = _clip(_norm(window), 400)
            candidates.append(
                {
                    "id": "",
                    "page": page["page"],
                    "charStart": block["start"],
                    "charEnd": block["start"] + len(_norm(window)),
                    "snippet": snippet,
                    "yields": yields[:8],
                    "conditions": _condition_candidates(window),
                    "compoundLabels": labels,
                    "productLabel": product.group("label") if product else None,
                    "extended": extended,
                    "section": section_hint,
                }
            )
    # Overlapping windows: keep the earliest, drop windows contained in a previous one.
    candidates.sort(key=lambda entry: (entry["page"], entry["charStart"]))
    kept: list[dict[str, Any]] = []
    for candidate in candidates:
        if kept and candidate["page"] == kept[-1]["page"] and candidate["charStart"] < kept[-1]["charEnd"]:
            continue
        kept.append(candidate)
    for index, candidate in enumerate(kept, start=1):
        candidate["id"] = "proc-{}".format(index)
    return kept


# ---------------------------------------------------------------------------
# References
# ---------------------------------------------------------------------------
_BRACKET_CITATION_RE = re.compile(r"\[(?P<numbers>\d{1,3}(?:\s*[,;\u2013-]\s*\d{1,3})*)\]")
_REF_CITATION_RE = re.compile(r"\bref(?:erence)?s?\.?\s*(?P<number>\d{1,3})\b", re.IGNORECASE)
_PAREN_CITATION_RE = re.compile(r"\((?P<number>\d{1,3})\)")
_BIB_ENTRY_RE = re.compile(r"(?:^|\n)\s*[\[(]?(?P<number>\d{1,3})[\])]?[.)]\s+")


def _split_numbers(blob: str) -> list[int]:
    numbers: list[int] = []
    for token in re.split(r"[,;\u2013-]", blob):
        token = token.strip()
        if token.isdigit():
            numbers.append(int(token))
    return numbers


def _bibliography(pages: list[dict[str, Any]], sections: list[dict[str, Any]]) -> dict[str, Any]:
    ref_sections = [
        section
        for section in sections
        if section["normalized"] in ("references", "bibliography", "notes")
    ]
    if not ref_sections:
        return {"found": False, "entries": [], "sequential": None}
    first = ref_sections[0]
    page_texts: list[tuple[int, str]] = []
    for page in pages:
        if first["pageStart"] <= page["page"] <= first["pageEnd"]:
            page_texts.append((page["page"], page["text"]))
    text = "\n".join(chunk for _, chunk in page_texts)
    starts: list[tuple[int, int, int]] = []  # (char position, number, page)
    cursor = 0
    page_bounds: list[tuple[int, int, int]] = []
    for page_number, chunk in page_texts:
        page_bounds.append((cursor, cursor + len(chunk), page_number))
        cursor += len(chunk) + 1
    def page_at(offset: int) -> int:
        for start, end, page_number in page_bounds:
            if start <= offset <= end:
                return page_number
        return page_bounds[0][2] if page_bounds else 1
    for match in _BIB_ENTRY_RE.finditer(text):
        starts.append((match.start(), int(match.group("number")), page_at(match.start())))
    entries: list[dict[str, Any]] = []
    for index, (position, number, page_number) in enumerate(starts):
        end = starts[index + 1][0] if index + 1 < len(starts) else len(text)
        entry_text = _clip(_norm(text[position:end]), 260)
        entries.append({"number": number, "page": page_number, "text": entry_text})
    numbers = [entry["number"] for entry in entries]
    sequential = bool(numbers) and numbers[0] == 1 and all(
        numbers[index] <= numbers[index + 1] for index in range(len(numbers) - 1)
    )
    return {"found": True, "entries": entries, "sequential": sequential}


def _find_references(pages: list[dict[str, Any]], sections: list[dict[str, Any]]) -> dict[str, Any]:
    in_text: list[dict[str, Any]] = []
    ambiguous = 0
    for page in pages:
        text = page["text"]
        for match in _BRACKET_CITATION_RE.finditer(text):
            in_text.append(
                {
                    "page": page["page"],
                    "charStart": match.start(),
                    "marker": match.group(0),
                    "numbers": _split_numbers(match.group("numbers")),
                    "style": "bracket",
                    "ambiguous": False,
                }
            )
        for match in _REF_CITATION_RE.finditer(text):
            in_text.append(
                {
                    "page": page["page"],
                    "charStart": match.start(),
                    "marker": match.group(0),
                    "numbers": [int(match.group("number"))],
                    "style": "ref",
                    "ambiguous": False,
                }
            )
        for match in _PAREN_CITATION_RE.finditer(text):
            ambiguous += 1
            if ambiguous <= 120:
                in_text.append(
                    {
                        "page": page["page"],
                        "charStart": match.start(),
                        "marker": match.group(0),
                        "numbers": [int(match.group("number"))],
                        "style": "paren",
                        "ambiguous": True,
                    }
                )
    in_text.sort(key=lambda entry: (entry["page"], entry["charStart"], entry["style"]))
    if len(in_text) > 200:
        in_text = in_text[:200]
        truncated = True
    else:
        truncated = False
    bibliography = _bibliography(pages, sections)
    resolved_numbers = {entry["number"] for entry in bibliography.get("entries") or []}
    unresolved = sorted(
        {
            number
            for entry in in_text
            for number in entry["numbers"]
            if number not in resolved_numbers
        }
    )
    return {
        "inText": in_text,
        "inTextTruncated": truncated,
        "bibliography": bibliography,
        "totals": {
            "inTextMarkers": len(in_text),
            "ambiguousParenMarkers": ambiguous,
            "bibliographyEntries": len(bibliography.get("entries") or []),
            "unresolvedNumbers": unresolved[:100],
            "unresolvedCount": len(unresolved),
        },
    }


# ---------------------------------------------------------------------------
# Title
# ---------------------------------------------------------------------------
_TITLE_SKIP_RE = re.compile(
    r"^(the journal of|pubs\.acs\.org|article|read online|access|metrics|article recommendations|"
    r"supporting information|cite this|https?://|doi:|copyright|\u00a9|downloaded|open access|"
    r"this article|special issue|published|received|accepted|abstract$)",
    re.IGNORECASE,
)


def _derive_title(pages: list[dict[str, Any]], metadata: dict[str, str]) -> tuple[str | None, str | None]:
    meta_title = _norm(metadata.get("title") or "")
    if len(meta_title) >= 8 and not meta_title.lower().endswith(".pdf"):
        return _clip(meta_title, 300), "pdf_metadata"
    if not pages:
        return None, None
    for block in pages[0]["blocks"][:6]:
        lines = [line.strip() for line in block["text"].split("\n") if line.strip()]
        if not lines:
            continue
        if any(_TITLE_SKIP_RE.match(line) for line in lines):
            continue
        candidate = _clip(_norm(" ".join(lines)), 300)
        if len(candidate) >= 20:
            return candidate, "page1_text"
    first = _clip(_norm(pages[0]["text"]), 300)
    return (first or None), ("page1_text" if first else None)


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
def _build_payload(pdf_path: str, data: bytes, sha256: str) -> dict[str, Any]:
    """Extract the PDF, assemble the index, and always release the engine handle."""
    extracted = extract_pdf(pdf_path, data)
    try:
        return _build_payload_inner(pdf_path, data, sha256, extracted)
    finally:
        document = extracted.get("document")
        if document is not None:
            try:
                document.close()
            except Exception:  # noqa: BLE001
                pass


def _build_payload_inner(
    pdf_path: str, data: bytes, sha256: str, extracted: dict[str, Any]
) -> dict[str, Any]:
    warnings: list[str] = []
    if extracted.get("engine") != "pymupdf":
        warnings.append("pypdf_fallback_no_layout_bboxes")
    raw_pages = extracted["pages"]
    page_models = [_page_model(page) for page in raw_pages]
    sections_events = _find_headings(page_models)
    sections = _build_sections(page_models, sections_events)
    if len(sections) == 1 and sections[0]["kind"] == "fallback" and sections[0]["normalized"] == "body":
        warnings.append("sections_not_detected")
    section_hints: dict[int, str | None] = {}
    for page in page_models:
        section = _section_for_page(sections, page["page"])
        section_hints[page["page"]] = section["normalized"] if section else None
    figures = _captions_on_pages(page_models, sections, kinds=("scheme", "figure", "chart"), source_kind="figure")
    tables = _find_tables(page_models, sections)
    procedures = _find_procedures(page_models, sections)
    source_pages: set[int] = {entry["page"] for entry in figures + tables}
    source_pages.update(entry["page"] for entry in procedures)
    compounds, compound_stats = _find_compounds(page_models, sections, source_pages)
    references = _find_references(page_models, sections)
    title, title_source = _derive_title(page_models, extracted.get("metadata") or {})

    pages_payload = [
        {
            "page": page["page"],
            "charCount": len(page["text"]),
            "sectionHint": section_hints.get(page["page"]),
            "textSha256": sha256_bytes(page["text"].encode("utf-8")),
            "text": page["text"],
        }
        for page in page_models
    ]
    text_chars = sum(page["charCount"] for page in pages_payload)
    if text_chars < 200:
        warnings.append("little_or_no_extractable_text")
    if not figures:
        warnings.append("no_scheme_or_figure_captions_detected")
    if not tables:
        warnings.append("no_table_captions_detected")
    if not procedures:
        warnings.append("no_procedure_paragraphs_detected")
    kind_counts = {"scheme": 0, "figure": 0, "chart": 0}
    for entry in figures:
        kind_counts[entry["kind"]] = kind_counts.get(entry["kind"], 0) + 1
    payload: dict[str, Any] = {
        "schema": INDEX_SCHEMA,
        "generator": {
            "name": PARSER_NAME,
            "version": PARSER_VERSION,
            "sourceSha256": parser_source_sha256(),
            "engine": extracted.get("engine"),
            "engineVersion": extracted.get("engineVersion"),
        },
        "pdf": {
            "path": os.path.abspath(pdf_path),
            "sha256": sha256,
            "bytes": len(data),
            "pageCount": len(page_models),
            "title": title,
            "titleSource": title_source,
            "producedAt": produced_at(),
        },
        "pages": pages_payload,
        "sections": sections,
        "figures": figures,
        "tables": tables,
        "compounds": compounds,
        "procedures": procedures,
        "references": references,
        "stats": {
            "pages": len(page_models),
            "textChars": text_chars,
            "sections": len(sections),
            "figures": kind_counts.get("figure", 0),
            "schemes": kind_counts.get("scheme", 0),
            "charts": kind_counts.get("chart", 0),
            "tables": len(tables),
            "rgroupScopeTables": sum(1 for table in tables if table.get("isRgroupScope")),
            "compoundLabels": len(compounds),
            "procedures": len(procedures),
            "referencesInText": references["totals"]["inTextMarkers"],
            "bibliographyEntries": len(references["bibliography"].get("entries") or []),
            **compound_stats,
        },
        "warnings": sorted(warnings),
    }
    return payload


def build_index(pdf_path: str) -> dict[str, Any]:
    """Build the index payload for one PDF (no cache involved)."""
    data = read_bytes(pdf_path, what="PDF")
    return _build_payload(pdf_path, data, sha256_bytes(data))


def _index_bytes(payload: dict[str, Any]) -> bytes:
    return (dumps(payload) + "\n").encode("utf-8")


def build(
    pdf_path: str,
    *,
    out: str | None = None,
    cache_dir: str | None = None,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Build (or reuse) the document index; write the cache and the requested output."""
    data = read_bytes(pdf_path, what="PDF")
    sha256 = sha256_bytes(data)
    cache_path = cache_index_path(sha256, cache_dir)
    payload: dict[str, Any] | None = None
    from_cache = False

    def _builder() -> dict[str, Any]:
        return _build_payload(pdf_path, data, sha256)

    if use_cache and _shared_cache is not None:
        # Optional Agent C cache layer.  Version key: parser version + source digest, so a stale
        # entry can never be served after the parser changes.
        try:
            shared_value, shared_hit = _shared_cache(
                "docindex", cache_key_version(), sha256, _builder
            )
            if isinstance(shared_value, dict) and shared_value.get("schema") == INDEX_SCHEMA:
                payload = shared_value
                from_cache = bool(shared_hit)
        except Exception:  # noqa: BLE001 - the shared cache is an optimisation, never a dependency
            payload = None
    if payload is None and use_cache and os.path.isfile(cache_path):
        try:
            candidate = json.loads(read_text(cache_path, what="cached document index"))
            generator = candidate.get("generator") or {} if isinstance(candidate, dict) else {}
            if (
                isinstance(candidate, dict)
                and candidate.get("schema") == INDEX_SCHEMA
                and (candidate.get("pdf") or {}).get("sha256") == sha256
                and generator.get("version") == PARSER_VERSION
                and generator.get("sourceSha256") == parser_source_sha256()
            ):
                payload = candidate
                from_cache = True
        except Exception:  # noqa: BLE001 - a broken cache entry is rebuilt, never trusted
            payload = None
    if payload is None:
        payload = _builder()
    if use_cache:
        # The task-mandated cache path always exists, whichever cache layer produced the payload.
        try:
            if not os.path.isfile(cache_path):
                write_bytes(cache_path, _index_bytes(payload))
        except ChemDataError:  # pragma: no cover - unwritable cache is not fatal
            pass
    body = _index_bytes(payload)
    destination = cache_path if out is None else os.path.abspath(out)
    if out is not None or not from_cache:
        write_bytes(destination, body)
    return {
        "index": destination,
        "cachePath": os.path.abspath(cache_path),
        "fromCache": from_cache,
        "indexSha256": sha256_bytes(body),
        "bytes": len(body),
        "pdf": payload["pdf"],
        "stats": payload["stats"],
        "warnings": payload["warnings"],
        "engine": payload["generator"],
    }


# ---------------------------------------------------------------------------
# Index loading and lookup
# ---------------------------------------------------------------------------
def load_index(path: str) -> dict[str, Any]:
    if not path:
        raise ChemDataError("missing_input", "missing --index", hint="build one first: index-build --pdf paper.pdf")
    if not os.path.isfile(path):
        raise ChemDataError(
            "missing_input",
            "document index not found: {}".format(path),
            hint="build it first with: index-build --pdf paper.pdf --out index.json",
        )
    try:
        payload = json.loads(read_text(path, what="document index"))
    except json.JSONDecodeError as exc:
        raise ChemDataError(
            "missing_input",
            "document index {} is not valid JSON: {}".format(path, exc),
            hint="rebuild the index; a partial write is never repaired silently",
        ) from exc
    if not isinstance(payload, dict) or payload.get("schema") != INDEX_SCHEMA:
        raise ChemDataError(
            "missing_input",
            "file {} is not a {} document index".format(path, INDEX_SCHEMA),
            hint="rebuild with index-build",
        )
    return payload


def _page_texts(index: dict[str, Any]) -> dict[int, str]:
    return {int(page["page"]): page["text"] for page in index.get("pages") or []}


def _snippet_at(text: str, start: int, snippet_chars: int) -> str:
    window = text[max(0, start - snippet_chars // 2): min(len(text), start + snippet_chars // 2 + 20)]
    return _clip(_norm(window), min(snippet_chars, _SNIPPET_LIMIT))


def _source_hits(index: dict[str, Any], kinds: set[str], page_filter: int | None) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []
    for figure in index.get("figures") or []:
        if figure.get("kind") not in kinds:
            continue
        if page_filter is not None and figure.get("page") != page_filter:
            continue
        hits.append(
            {
                "kind": figure.get("kind"),
                "id": figure.get("id"),
                "evidenceId": "ev-{}".format(figure.get("id")),
                "label": figure.get("label"),
                "page": figure.get("page"),
                "snippet": _clip(figure.get("caption") or "", _SNIPPET_LIMIT),
                "context": _clip(figure.get("context") or "", _SNIPPET_LIMIT),
                "bbox": figure.get("bbox"),
                "bboxSource": figure.get("bboxSource"),
                "section": figure.get("section"),
            }
        )
    if "table" in kinds:
        for table in index.get("tables") or []:
            if page_filter is not None and table.get("page") != page_filter:
                continue
            hits.append(
                {
                    "kind": "table",
                    "id": table.get("id"),
                    "evidenceId": "ev-{}".format(table.get("id")),
                    "label": table.get("label"),
                    "page": table.get("page"),
                    "snippet": _clip(table.get("caption") or "", _SNIPPET_LIMIT),
                    "context": _clip(table.get("context") or "", _SNIPPET_LIMIT),
                    "bbox": table.get("bbox"),
                    "bboxSource": table.get("bboxSource"),
                    "isRgroupScope": table.get("isRgroupScope"),
                    "section": table.get("section"),
                }
            )
    if "procedure" in kinds:
        for procedure in index.get("procedures") or []:
            if page_filter is not None and procedure.get("page") != page_filter:
                continue
            hits.append(
                {
                    "kind": "procedure",
                    "id": procedure.get("id"),
                    "evidenceId": "ev-{}".format(procedure.get("id")),
                    "page": procedure.get("page"),
                    "snippet": _clip(procedure.get("snippet") or "", _SNIPPET_LIMIT),
                    "yields": procedure.get("yields") or [],
                    "productLabel": procedure.get("productLabel"),
                    "section": procedure.get("section"),
                }
            )
    if "section" in kinds:
        for section in index.get("sections") or []:
            if page_filter is not None and not (
                section.get("pageStart", 1) <= page_filter <= section.get("pageEnd", 1)
            ):
                continue
            hits.append(
                {
                    "kind": "section",
                    "id": section.get("id"),
                    "evidenceId": "ev-{}".format(section.get("id")),
                    "label": section.get("heading"),
                    "page": section.get("pageStart"),
                    "pageStart": section.get("pageStart"),
                    "pageEnd": section.get("pageEnd"),
                    "snippet": _clip(section.get("heading") or "", _SNIPPET_LIMIT),
                    "section": section.get("normalized"),
                }
            )
    return hits


_ALLOWED_KINDS = frozenset(
    {"scheme", "figure", "chart", "table", "procedure", "compound", "section", "reference", "text"}
)


def lookup(
    index_path: str,
    *,
    label: str | None = None,
    kind: str | None = None,
    scheme: str | None = None,
    text: str | None = None,
    page: int | None = None,
    max_hits: int = 10,
    snippet_chars: int = 240,
) -> dict[str, Any]:
    """Return bounded pointer hits for one question; never the whole document text."""
    if not any(value not in (None, "") for value in (label, kind, scheme, text, page)):
        raise ChemDataError(
            "missing_input",
            "lookup needs at least one selector",
            hint="pass one of --label 3a, --kind scheme, --scheme 'Scheme 1', --text '78%', --page 7",
        )
    if max_hits < 1 or max_hits > 50:
        raise ChemDataError("missing_input", "--max-hits must be between 1 and 50", hint="e.g. --max-hits 10")
    if snippet_chars < 40 or snippet_chars > _SNIPPET_LIMIT:
        raise ChemDataError(
            "missing_input",
            "--snippet-chars must be between 40 and {}".format(_SNIPPET_LIMIT),
            hint="e.g. --snippet-chars 240",
        )
    if kind is not None and kind not in _ALLOWED_KINDS:
        raise ChemDataError(
            "missing_input",
            "unknown lookup kind {!r}".format(kind),
            hint="kind must be one of: " + ", ".join(sorted(_ALLOWED_KINDS)),
        )
    index = load_index(index_path)
    pages = _page_texts(index)
    if page is not None and page not in pages:
        raise ChemDataError(
            "missing_input",
            "page {} does not exist; the PDF has {} pages".format(page, len(pages)),
            hint="pages are 1-based",
        )
    hits: list[dict[str, Any]] = []
    total_candidates = 0

    if label:
        wanted = str(label).strip()
        for compound in index.get("compounds") or []:
            if compound.get("label") != wanted:
                continue
            total_candidates += len(compound.get("occurrences") or [])
            for occurrence in compound.get("occurrences") or []:
                page_number = int(occurrence["page"])
                if page is not None and page_number != page:
                    continue
                page_text = pages.get(page_number, "")
                snippet = _snippet_at(page_text, int(occurrence["charStart"]), snippet_chars)
                hits.append(
                    {
                        "kind": "compound",
                        "id": "compound-{}".format(wanted),
                        "evidenceId": "ev-compound-{}-p{}-{}".format(
                            wanted, page_number, occurrence["charStart"]
                        ),
                        "label": wanted,
                        "page": page_number,
                        "charStart": occurrence["charStart"],
                        "snippet": snippet,
                        "confidence": compound.get("confidence"),
                        "section": compound.get("section"),
                    }
                )

    if kind in ("scheme", "figure", "chart", "table", "procedure", "section"):
        kind_hits = _source_hits(index, {kind}, page)
        total_candidates += len(kind_hits)
        hits.extend(kind_hits)

    if scheme:
        wanted = _norm(str(scheme)).lower()
        for entry in list(index.get("figures") or []) + list(index.get("tables") or []):
            entry_label = _norm(str(entry.get("label") or "")).lower()
            if entry_label == wanted or entry_label.startswith(wanted + " "):
                if page is not None and entry.get("page") != page:
                    continue
                total_candidates += 1
                hits.append(
                    {
                        "kind": entry.get("kind") or "table",
                        "id": entry.get("id"),
                        "evidenceId": "ev-{}".format(entry.get("id")),
                        "label": entry.get("label"),
                        "page": entry.get("page"),
                        "snippet": _clip(entry.get("caption") or "", _SNIPPET_LIMIT),
                        "context": _clip(entry.get("context") or "", snippet_chars),
                        "bbox": entry.get("bbox"),
                        "bboxSource": entry.get("bboxSource"),
                        "section": entry.get("section"),
                    }
                )

    if text:
        needle = str(text)
        haystack_needle = needle.lower()
        if not haystack_needle.strip():
            raise ChemDataError("missing_input", "empty --text", hint='example: --text "78%"')
        sources_by_page: dict[int, list[str]] = {}
        for entry in list(index.get("figures") or []) + list(index.get("tables") or []) + list(index.get("procedures") or []):
            sources_by_page.setdefault(int(entry.get("page") or 0), []).append(str(entry.get("id")))
        text_hits = 0
        for page_number in sorted(pages):
            if page is not None and page_number != page:
                continue
            if text_hits >= 10:
                break
            page_text = pages[page_number]
            haystack = page_text.lower()
            cursor = 0
            while text_hits < 10:
                position = haystack.find(haystack_needle, cursor)
                if position < 0:
                    break
                total_candidates += 1
                text_hits += 1
                hits.append(
                    {
                        "kind": "text",
                        "evidenceId": "ev-text-p{}-{}".format(page_number, position),
                        "page": page_number,
                        "charStart": position,
                        "snippet": _snippet_at(page_text, position, snippet_chars),
                        "sourceIds": sorted(sources_by_page.get(page_number, []))[:8],
                        "section": next(
                            (
                                page_record.get("sectionHint")
                                for page_record in index.get("pages") or []
                                if int(page_record.get("page")) == page_number
                            ),
                            None,
                        ),
                    }
                )
                cursor = position + max(1, len(haystack_needle))

    if page is not None and not any(value not in (None, "") for value in (label, kind, scheme, text)):
        record = next(
            (item for item in index.get("pages") or [] if int(item.get("page")) == page), None
        )
        section = _section_for_page(index.get("sections") or [], page)
        total_candidates += 1
        hits.append(
            {
                "kind": "text",
                "evidenceId": "ev-page-{}".format(page),
                "page": page,
                "snippet": _clip(_norm((record or {}).get("text") or ""), snippet_chars),
                "section": (record or {}).get("sectionHint"),
                "sectionHeading": (section or {}).get("heading"),
                "sourceIds": sorted(
                    str(entry.get("id"))
                    for entry in list(index.get("figures") or [])
                    + list(index.get("tables") or [])
                    + list(index.get("procedures") or [])
                    if int(entry.get("page") or 0) == page
                )[:12],
            }
        )

    def sort_key(hit: dict[str, Any]) -> tuple[Any, ...]:
        return (
            int(hit.get("page") or 0),
            str(hit.get("kind") or ""),
            str(hit.get("id") or hit.get("label") or ""),
            str(hit.get("snippet") or ""),
        )

    hits.sort(key=sort_key)
    truncated = len(hits) > max_hits
    hits = hits[:max_hits]
    response_chars = sum(len(hit.get("snippet") or "") for hit in hits)
    return {
        "index": os.path.abspath(index_path),
        "pdf": (index.get("pdf") or {}).get("path"),
        "pageCount": len(pages),
        "query": {
            "label": label,
            "kind": kind,
            "scheme": scheme,
            "text": text,
            "page": page,
            "maxHits": max_hits,
        },
        "hits": hits,
        "hitCount": len(hits),
        "totalCandidates": total_candidates,
        "truncated": truncated,
        "snippetCharsReturned": response_chars,
    }


def section_text(index_path: str, *, page: int, max_chars: int = 6000) -> dict[str, Any]:
    """Return the bounded page text plus its section context."""
    if max_chars < 200 or max_chars > 20000:
        raise ChemDataError(
            "missing_input", "--max-chars must be between 200 and 20000", hint="e.g. --max-chars 6000"
        )
    index = load_index(index_path)
    pages = _page_texts(index)
    if page not in pages:
        raise ChemDataError(
            "missing_input",
            "page {} does not exist; the PDF has {} pages".format(page, len(pages)),
            hint="pages are 1-based",
        )
    page_record = next(item for item in index.get("pages") or [] if int(item.get("page")) == page)
    section = _section_for_page(index.get("sections") or [], page)
    text = pages[page]
    bounded = text[:max_chars]
    sources = [
        {"kind": entry.get("kind"), "id": entry.get("id"), "label": entry.get("label")}
        for entry in list(index.get("figures") or []) + list(index.get("tables") or [])
        if int(entry.get("page") or 0) == page
    ]
    return {
        "index": os.path.abspath(index_path),
        "page": page,
        "pageCount": len(pages),
        "sectionHint": page_record.get("sectionHint"),
        "section": section,
        "text": bounded,
        "charCount": len(bounded),
        "pageCharCount": len(text),
        "truncated": len(text) > len(bounded),
        "sourcesOnPage": sources,
        "compoundLabelsOnPage": [
            compound.get("label")
            for compound in index.get("compounds") or []
            if page in (compound.get("pages") or [])
        ][:80],
    }


# ---------------------------------------------------------------------------
# Coverage: Reaction Coverage Manifest against a ReviewPackage
# ---------------------------------------------------------------------------
def _package_records(package: dict[str, Any]) -> dict[str, Any]:
    evidence = [record for record in package.get("evidence") or [] if isinstance(record, dict)]
    experiments = [record for record in package.get("experiments") or [] if isinstance(record, dict)]
    outcomes = [record for record in package.get("outcomes") or [] if isinstance(record, dict)]
    return {"evidence": evidence, "experiments": experiments, "outcomes": outcomes}


def _normalised_quote(record: dict[str, Any]) -> str:
    quote = record.get("quote") or record.get("text") or ""
    return _norm(str(quote))


def _coverage_source_entries(index: dict[str, Any]) -> list[dict[str, Any]]:
    sources: list[dict[str, Any]] = []
    for figure in index.get("figures") or []:
        sources.append(
            {
                "id": figure.get("id"),
                "kind": figure.get("kind"),
                "label": figure.get("label"),
                "page": figure.get("page"),
                "text": " ".join(
                    part for part in (figure.get("caption"), figure.get("context")) if part
                ),
            }
        )
    for table in index.get("tables") or []:
        sources.append(
            {
                "id": table.get("id"),
                "kind": "table",
                "label": table.get("label"),
                "page": table.get("page"),
                "text": " ".join(part for part in (table.get("caption"), table.get("context")) if part),
            }
        )
    for procedure in index.get("procedures") or []:
        sources.append(
            {
                "id": procedure.get("id"),
                "kind": "procedure",
                "label": procedure.get("id"),
                "page": procedure.get("page"),
                "text": procedure.get("snippet") or "",
            }
        )
    return sources


_EVIDENCE_KIND_FOR_SOURCE = {
    "scheme": {"scheme", "caption"},
    "figure": {"figure", "caption"},
    "chart": {"figure", "caption"},
    "table": {"table", "caption"},
    "procedure": {"text", "si_page"},
}


def coverage(
    index_path: str,
    *,
    package_path: str,
    out: str | None = None,
) -> dict[str, Any]:
    """Reaction Coverage Manifest: every candidate source covered/partial/unprocessed."""
    index = load_index(index_path)
    if not package_path:
        raise ChemDataError("missing_input", "missing --package", hint="pass a ReviewPackage JSON file")
    if not os.path.isfile(package_path):
        raise ChemDataError(
            "missing_input",
            "review package not found: {}".format(package_path),
            hint="pass the ReviewPackage JSON written by the extraction run",
        )
    try:
        package = json.loads(read_text(package_path, what="review package"))
    except json.JSONDecodeError as exc:
        raise ChemDataError(
            "missing_input", "review package is not valid JSON: {}".format(exc), hint="fix the package JSON"
        ) from exc
    if not isinstance(package, dict):
        raise ChemDataError("missing_input", "review package must be a JSON object", hint="pass a ReviewPackage")
    records = _package_records(package)
    sources = _coverage_source_entries(index)
    manifest: list[dict[str, Any]] = []
    matched_record_ids: set[tuple[str, str]] = set()
    for source in sources:
        page = int(source.get("page") or 0)
        source_text = _norm(source.get("text") or "")
        allowed_kinds = _EVIDENCE_KIND_FOR_SOURCE.get(str(source.get("kind")), {"text"})
        exact_matches: list[str] = []
        page_matches: list[str] = []
        for evidence in records["evidence"]:
            anchor = evidence.get("anchor") or {}
            evidence_page = anchor.get("page")
            if evidence_page == page:
                record_id = str(evidence.get("evidenceId") or "ev?")
                page_matches.append(record_id)
                quote = _normalised_quote(evidence)
                kind_ok = str(evidence.get("kind")) in allowed_kinds
                quote_ok = bool(quote) and len(quote) >= 12 and quote in source_text
                if kind_ok or quote_ok:
                    exact_matches.append(record_id)
                matched_record_ids.add(("evidence", record_id))
        for experiment in records["experiments"]:
            if experiment.get("page") == page:
                record_id = str(experiment.get("experimentId") or "exp?")
                page_matches.append(record_id)
                matched_record_ids.add(("experiment", record_id))
        extracted = len(exact_matches)
        if exact_matches:
            status = "covered"
        elif page_matches:
            status = "partial"
        else:
            status = "unprocessed"
        entry: dict[str, Any] = {
            "id": source.get("id"),
            "kind": source.get("kind"),
            "label": source.get("label"),
            "page": page,
            "candidateInstances": None,
            "candidateInstancesBasis": "not determinable from the text layer alone",
            "extracted": extracted,
            "status": status,
            "matchedRecords": sorted(exact_matches)[:20],
        }
        manifest.append(entry)
    manifest.sort(key=lambda item: (item["page"], str(item["kind"]), str(item["id"])))
    totals = {
        "sources": len(manifest),
        "covered": sum(1 for item in manifest if item["status"] == "covered"),
        "partial": sum(1 for item in manifest if item["status"] == "partial"),
        "unprocessed": sum(1 for item in manifest if item["status"] == "unprocessed"),
        "packageEvidence": len(records["evidence"]),
        "packageExperiments": len(records["experiments"]),
        "packageOutcomes": len(records["outcomes"]),
        "matchedRecords": len(matched_record_ids),
        "coveredRate": round(
            sum(1 for item in manifest if item["status"] == "covered") / len(manifest), 4
        ) if manifest else 0.0,
        "byKind": {
            kind: {
                "sources": sum(1 for item in manifest if item["kind"] == kind),
                "covered": sum(1 for item in manifest if item["kind"] == kind and item["status"] == "covered"),
                "partial": sum(1 for item in manifest if item["kind"] == kind and item["status"] == "partial"),
                "unprocessed": sum(
                    1 for item in manifest if item["kind"] == kind and item["status"] == "unprocessed"
                ),
            }
            for kind in sorted({str(item["kind"]) for item in manifest})
        },
    }
    payload = {
        "schema": "chemdata.reaction-coverage-manifest/1",
        "index": os.path.abspath(index_path),
        "pdf": (index.get("pdf") or {}).get("path"),
        "package": os.path.abspath(package_path),
        "paperId": package.get("paperId"),
        "runId": package.get("runId"),
        "sources": manifest,
        "totals": totals,
        "notes": [
            "candidateInstances is null wherever the text layer cannot determine how many reaction "
            "instances a source holds; the index never invents a count",
            "status is a mechanical match of package page/quote anchors to indexed sources, not a "
            "quality judgement of the extraction",
            "a 'covered' source only means the package cites it; it does not prove the extraction is correct",
        ],
    }
    if out:
        payload["out"] = os.path.abspath(out)
        write_bytes(out, (dumps(payload) + "\n").encode("utf-8"))
    return payload


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = (
    "--pdf",
    "--out",
    "--index",
    "--label",
    "--kind",
    "--scheme",
    "--text",
    "--page",
    "--max-hits",
    "--snippet-chars",
    "--max-chars",
    "--package",
    "--cache-dir",
)


def _int_option(options: dict[str, Any], flag: str, default: int | None = None) -> int | None:
    value = options.get(flag)
    if value is None or value == "":
        return default
    try:
        return int(str(value).strip())
    except ValueError as exc:
        raise ChemDataError(
            "missing_input",
            "{} must be an integer, got {!r}".format(flag, value),
            hint="pass a 1-based page number or a small integer",
        ) from exc


def _require_index(options: dict[str, Any]) -> str:
    value = options.get("--index")
    if not value:
        raise ChemDataError(
            "missing_input", "missing --index", hint="build one first: index-build --pdf paper.pdf"
        )
    return str(value)


def _handle_build(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    pdf = options.get("--pdf")
    if not pdf:
        raise ChemDataError("missing_input", "missing --pdf", hint="pass --pdf path/to/paper.pdf")
    return build(
        str(pdf),
        out=str(options["--out"]) if options.get("--out") else None,
        cache_dir=str(options["--cache-dir"]) if options.get("--cache-dir") else None,
        use_cache=not bool(options.get("--no-cache")),
    )


def _handle_lookup(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    max_hits = _int_option(options, "--max-hits", 10)
    snippet_chars = _int_option(options, "--snippet-chars", 240)
    return lookup(
        _require_index(options),
        label=str(options["--label"]) if options.get("--label") else None,
        kind=str(options["--kind"]) if options.get("--kind") else None,
        scheme=str(options["--scheme"]) if options.get("--scheme") else None,
        text=str(options["--text"]) if options.get("--text") else None,
        page=_int_option(options, "--page"),
        max_hits=10 if max_hits is None else max_hits,
        snippet_chars=240 if snippet_chars is None else snippet_chars,
    )


def _handle_section(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    page = _int_option(options, "--page")
    if page is None:
        raise ChemDataError("missing_input", "missing --page", hint="e.g. index-section --index idx.json --page 7")
    return section_text(
        _require_index(options), page=page, max_chars=_int_option(options, "--max-chars", 6000) or 6000
    )


def _handle_coverage(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    package = options.get("--package")
    if not package:
        raise ChemDataError("missing_input", "missing --package", hint="pass --package package.json")
    return coverage(
        _require_index(options),
        package_path=str(package),
        out=str(options["--out"]) if options.get("--out") else None,
    )


_HANDLERS = {
    "build": _handle_build,
    "lookup": _handle_lookup,
    "section": _handle_section,
    "coverage": _handle_coverage,
}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(
        argv,
        value_flags=_VALUE_FLAGS,
        bool_flags={"--json", "--no-cache"},
    )
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing docindex subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            "unknown docindex subcommand {!r}".format(command),
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](positionals[1:], options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
