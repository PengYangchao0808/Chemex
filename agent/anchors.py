"""Compound-label normalization, range expansion and anchor helpers (P0).

The ledger must never lose a second occurrence of the same label.  These helpers
return *all* matches with spans and raw text; the ledger decides how to merge
them into :class:`CompoundRecord.anchors` / `merged_from`.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Sequence
import re
import unicodedata

from .state import EvidenceRef


_SUB = str.maketrans("₀₁₂₃₄₅₆₇₈₉", "0123456789")
_SUP = str.maketrans("⁰¹²³⁴⁵⁶⁷⁸⁹", "0123456789")
_PRIME = str.maketrans({"′": "'", "’": "'", "‘": "'", "‵": "'", "ʹ": "'", "＇": "'"})
_DASH = str.maketrans({"—": "-", "–": "-", "−": "-", "‐": "-", "‑": "-", "‒": "-", "―": "-", "－": "-"})
# A one-for-one character mapping keeps offsets valid for evidence quotes.
_SCAN = str.maketrans({**_SUB, **_SUP, **_PRIME, **_DASH})

_LABEL_RE = re.compile(r"(?<![A-Za-z0-9])(\d{1,2}[a-z]{1,3}'{0,2})(?![A-Za-z0-9])", re.I)
_PLAIN_RE = re.compile(r"(?<![A-Za-z0-9])(\d{1,2})(?![A-Za-z0-9])")
_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d{1,2})([a-z]{1,3})('{0,2})\s*[-]\s*(?:\1\s*)?([a-z]{1,3})('{0,2})(?![A-Za-z0-9])",
    re.I,
)
_COMMON_UNIT_WORDS = {"min", "mins", "hr", "hrs", "hour", "hours", "eq", "equiv", "mol", "mmol", "ml", "mg", "deg", "nm", "cm"}


def _alpha_index(s: str) -> int:
    n = 0
    for ch in s:
        n = n * 26 + (ord(ch) - 96)
    return n


def _alpha_from_index(n: int, width: int = 1) -> str:
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(97 + rem) + out
    return out.zfill(width)


def normalize_label(raw: Any) -> str | None:
    """Return a canonical label (lower-case, ASCII primes) or None.

    Accepted: `3a`, `3oi`, `3aza`, `3a'`, `3a''`, Unicode subscript digits
    and prime variants.  Plain numeric labels (`4`) are accepted; headings are
    responsible for deciding whether a bare number is a compound or a page/scheme
    number.
    """
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    s = unicodedata.normalize("NFKC", s)
    s = s.translate(_SUB).translate(_SUP).translate(_PRIME).translate(_DASH)
    s = s.strip().strip("()[]{}<> \t\r\n,.;:")
    s = s.replace(" ", "").lower()
    if re.fullmatch(r"\d{1,2}", s):
        return s
    m = re.fullmatch(r"(\d{1,2})([a-z]{1,3})('{0,2})", s)
    if not m:
        return None
    return m.group(1) + m.group(2) + m.group(3)


def label_sort_key(label: str) -> tuple[int, str, str]:
    m = re.match(r"^(\d+)([a-z]*)([']*)$", str(label or "").casefold())
    if not m:
        return (999, str(label or ""), "")
    return (int(m.group(1)), m.group(2), m.group(3))


def expand_range_text(text: str) -> list[str]:
    """Expand every same-prefix label range in *text* (e.g. 11a–11g, 3a–3l)."""
    scan = str(text or "").translate(_SCAN)
    out: list[str] = []
    for m in _RANGE_RE.finditer(scan):
        prefix, start, p1, end, p2 = m.group(1), m.group(2).lower(), m.group(3), m.group(4).lower(), m.group(5)
        if p1 != p2 or len(start) != len(end):
            continue
        a, b = _alpha_index(start), _alpha_index(end)
        if b < a or b - a > 80:
            continue
        for n in range(a, b + 1):
            lab = prefix + _alpha_from_index(n, len(start)) + p1
            if lab not in out:
                out.append(lab)
    return out


def extract_label_ranges(text: str) -> list[dict[str, Any]]:
    """Return all range occurrences with spans and expanded labels."""
    scan = str(text or "").translate(_SCAN)
    out: list[dict[str, Any]] = []
    for m in _RANGE_RE.finditer(scan):
        p1, p2 = m.group(3), m.group(5)
        if p1 != p2:
            continue
        labels = expand_range_text(m.group(0))
        if not labels:
            continue
        out.append({"raw": text[m.start():m.end()], "start": m.start(), "end": m.end(),
                    "labels": labels, "prefix": m.group(1), "count": len(labels)})
    return out


def extract_label_mentions(text: str, *, known_labels: Iterable[str] | None = None,
                           include_plain_numbers: bool = False) -> list[dict[str, Any]]:
    """Return direct label mentions plus expanded ranges, preserving spans.

    `known_labels` (when supplied) is an allow-list.  Without it, compound-like
    tokens such as `3oi` are accepted but common unit words (`5min`) and bare
    numeric tokens are excluded by default.
    """
    scan = str(text or "").translate(_SCAN)
    known: set[str] | None = None
    if known_labels is not None:
        known = {normalize_label(x) for x in known_labels}
        known.discard(None)
    out: list[dict[str, Any]] = []
    covered: list[tuple[int, int]] = []
    for rg in extract_label_ranges(scan):
        covered.append((rg["start"], rg["end"]))
        for lab in rg["labels"]:
            if known is not None and lab not in known:
                continue
            out.append({"label": lab, "raw": text[rg["start"]:rg["end"]], "start": rg["start"], "end": rg["end"],
                        "source": "range", "span_text": text[rg["start"]:rg["end"]]})
    for m in _LABEL_RE.finditer(scan):
        if any(a <= m.start() < b for a, b in covered):
            continue
        lab = normalize_label(m.group(1))
        if lab is None:
            continue
        suffix = re.sub(r"^\d+", "", lab).rstrip("'")
        if known is None and suffix in _COMMON_UNIT_WORDS:
            continue
        if known is not None and lab not in known:
            continue
        out.append({"label": lab, "raw": m.group(0), "start": m.start(), "end": m.end(),
                    "source": "direct", "span_text": text[m.start():m.end()]})
    if include_plain_numbers or known is not None:
        for m in _PLAIN_RE.finditer(scan):
            if any(a <= m.start() < b for a, b in covered):
                continue
            raw = m.group(1)
            if not include_plain_numbers and (known is None or raw not in known):
                continue
            out.append({"label": raw, "raw": raw, "start": m.start(), "end": m.end(),
                        "source": "direct", "span_text": text[m.start():m.end()]})
    out.sort(key=lambda x: (x["start"], x["label"]))
    return out


def make_anchor_evidence(text: str, mention: dict[str, Any], *, doc_id: str | None = None,
                         page: int | None = None, block_id: str | None = None,
                         bbox_pdf_points: list[float] | None = None,
                         source: str = "text") -> EvidenceRef:
    """Build an EvidenceRef from a mention and its owning block metadata."""
    quote = str(text or "")[max(0, int(mention.get("start", 0)) - 80): int(mention.get("end", 0)) + 80].strip()
    return EvidenceRef(doc_id=doc_id, page=page, bbox_pdf_points=bbox_pdf_points, quote=quote,
                       block_id=block_id, field_path="anchor", source=source)


__all__ = ["normalize_label", "label_sort_key", "expand_range_text", "extract_label_ranges",
           "extract_label_mentions", "make_anchor_evidence"]
