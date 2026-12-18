"""Deterministic screening of Docling document_assets picture pools for OCSR.

Why this module exists
----------------------
Phase 1 produced 753 schemes[] regions for 8 papers / 15 documents.  Only 34
have an explicit Scheme caption and 23 a Figure caption: the other 696 are
unlabelled Docling picture regions, and many of them are SI NMR / HPLC
spectra, crystal figures, publisher artefacts, or chemical structures.
Sending all 753 to an OCSR model would waste compute and would treat spectra
as "chemical schemes".  This module is the single deterministic gate in front
of OCSR.

Contract
--------
filter_scheme_candidates(document_assets) -> dict accepts one parsed
document_assets.json payload (doc_id, paper_id, doc_type, schemes[], blocks[],
plus optional sections[]) and returns::

    {
      "schema": "chemex.scheme-filter.v1",
      "doc_id": ..., "paper_id": ..., "doc_type": ...,
      "counts": {"total": N, "kept": K, "filtered": F,
                 "reason_counts": {reason: n, ...}},
      "kept_schemes": K,              # OCSR-eligible candidates
      "blocked_spectra": S,           # subset of filtered: spectrum_or_chromatogram
      "reason_distribution": {...},   # same mapping as counts.reason_counts
      "candidates": [...],            # kept only, each with "reason"/"context"
      "filtered": [...],              # rejected items, each with "reason"
    }

The function is pure/deterministic: it never mutates its argument and
repeated calls return equal payloads (json.dumps(..., sort_keys=True) stable).

Decision policy (priority order)
--------------------------------
1. source == "legacy_docindex_fallback" (or missing width/height): the Phase 1
   fallback crops are caption strips / unverified regions (all 10 have
   legacy_match.iou == 0.0) -> filtered "legacy_fallback_unverified".
2. Spectral caption -> filtered "spectrum_or_chromatogram".  Matches NMR
   (1H/13C/19F NMR, ppm, MHz), HPLC/mAU/retention time, m/z, HRMS, ESI, FTMS,
   IR studies.  Applies to main and SI alike (e.g. the main-text ESI-HRMS
   figure).
3. Explicit Scheme / Chart / Entry caption (or caption_kind == "scheme") ->
   kept "explicit_scheme_caption".  Explicit Table caption (including
   "Table1 ...") -> kept "explicit_table_caption".
4. Main document (doc_type == "main"): any remaining captioned picture is kept
   ("main_body_caption"); uncaptioned pictures are kept as main-body images
   ("main_body_picture") unless they are front-matter logos/strips (filtered
   "front_matter_artifact") or their local text is dominated by spectrum-axis
   labels (>= 3 blocks with m/z / FTMS / Relative Abundance ... -> filtered
   "spectrum_or_chromatogram").
5. SI document (doc_type == "si"):
   * captioned Figure/Fig. -> filtered "si_figure_not_scheme" (crystal
     structures, reaction setups, NOESY etc. are supporting figures, not
     Schemes);
   * publisher watermark caption ("Downloaded from ...") -> filtered
     "publisher_watermark";
   * any other non-spectral caption (NOESY correlations, caption noise) ->
     filtered "si_nonscheme_caption";
   * uncaptioned: spectral evidence -> filtered "spectrum_or_chromatogram",
     otherwise filtered "unlabeled_si_picture" (the conservative default: an
     unlabelled SI picture is NOT counted as a chemical Scheme and is not
     sent to OCSR without human review).

Spectral evidence for uncaptioned SI pictures combines text and layout:
  * spectral section title (NMR / spectra / HPLC chromatograms / ...);
  * page-filling layout (normalised bbox area >= 0.30) plus spectral text
    keywords in the same section/page (SI NMR charts are reproduced full-page);
  * tall large layout (aspect <= 0.85 and height >= 1000 px) plus spectral
    text keywords;
  * HPLC/mAU/retention-time keywords on a wide image (aspect >= 2.0).
The recognised text keywords are: 1H NMR, 13C NMR, 19F NMR, NMR, ppm, MHz,
HPLC, mAU, retention time, m/z, HRMS, ESI, FTMS, IR (plus "parts per million",
"Carbon13", "Proton", "abundance" for OCR'd axis labels).

Batch helper
------------
filter_assets_index(index_path, summary_path=None) reads
docling_assets_index.json, loads each record's
<parse_dir>/document_assets.json, filters it and aggregates per-document and
per-paper kept_schemes / blocked_spectra / reason_distribution.  main() is the
CLI entry point (python -m chemex.parsers.scheme_filter).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "chemex.scheme-filter.v1"
SUMMARY_SCHEMA = "chemex.scheme-filter-summary.v1"

#: kept reasons (OCSR eligible)
KEEP_REASONS: tuple[str, ...] = (
    "explicit_scheme_caption",
    "explicit_table_caption",
    "main_body_caption",
    "main_body_picture",
)

#: filtered reasons (not OCSR eligible)
FILTER_REASONS: tuple[str, ...] = (
    "spectrum_or_chromatogram",
    "unlabeled_si_picture",
    "si_figure_not_scheme",
    "si_nonscheme_caption",
    "publisher_watermark",
    "front_matter_artifact",
    "legacy_fallback_unverified",
)

REASON_LABELS: dict[str, str] = {
    "explicit_scheme_caption": "explicit Scheme/Chart/Entry caption",
    "explicit_table_caption": "explicit Table caption",
    "main_body_caption": "main-body figure/picture with non-spectral caption",
    "main_body_picture": "main-body picture (uncaptioned, non-spectral)",
    "spectrum_or_chromatogram": "spectrum or chromatogram (OCSR skipped)",
    "unlabeled_si_picture": "unlabelled SI picture (not counted as a chemical Scheme; review required)",
    "si_figure_not_scheme": "SI Figure caption is a supporting/non-Scheme figure",
    "si_nonscheme_caption": "SI picture caption is not a Scheme caption",
    "publisher_watermark": "publisher download watermark / artefact",
    "front_matter_artifact": "front-matter logo/strip (not a chemical Scheme)",
    "legacy_fallback_unverified": "legacy docindex fallback crop without verified geometry",
}

# ---------------------------------------------------------------------------
# text patterns
# ---------------------------------------------------------------------------

#: keyword labels reported in context.evidence; order is stable.
_SPECTRAL_KEYWORD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("1H NMR", re.compile(r"\b1\s*H[\s\-\u2013]*(?:NMR|n\s*m\s*r)\b", re.I)),
    ("13C NMR", re.compile(r"\b13\s*C[\s\-\u2013]*(?:NMR|n\s*m\s*r)\b", re.I)),
    ("19F NMR", re.compile(r"\b19\s*F[\s\-\u2013]*(?:NMR|n\s*m\s*r)\b", re.I)),
    ("NMR", re.compile(r"\bNMR\b|\bn\s*m\s*r\b", re.I)),
    ("ppm", re.compile(r"\bppm\b|parts\s+per\s+million", re.I)),
    ("MHz", re.compile(r"\bMHz\b", re.I)),
    ("HPLC", re.compile(r"\bHPLC\b", re.I)),
    ("mAU", re.compile(r"\bmAU\b", re.I)),
    ("retention time", re.compile(r"retention\s+times?", re.I)),
    ("m/z", re.compile(r"\bm/z\b", re.I)),
    ("HRMS", re.compile(r"\bHRMS\b", re.I)),
    ("ESI", re.compile(r"\bESI\b", re.I)),
    ("FTMS", re.compile(r"\bFTMS\b", re.I)),
    ("IR", re.compile(r"\bFTIR\b|\binfrared\b|\bIR\s+(?:studies|spectr)", re.I)),
    ("chromatogram", re.compile(r"\bchromatogram\b|\bchromatographic\b", re.I)),
    ("Carbon13", re.compile(r"carbon\s*13", re.I)),
    ("abundance", re.compile(r"\babundance\b", re.I)),
)

#: combined spectral regex used for captions and context text.
_SPECTRAL_RE = re.compile(
    "(?i)(?:"
    r"\b1\s*H[\s\-\u2013]*(?:NMR|n\s*m\s*r)\b"
    r"|\b13\s*C[\s\-\u2013]*(?:NMR|n\s*m\s*r)\b"
    r"|\b19\s*F[\s\-\u2013]*(?:NMR|n\s*m\s*r)\b"
    r"|\bNMR\b|\bn\s*m\s*r\b"
    r"|\bppm\b|\bMHz\b|parts\s+per\s+million"
    r"|\bHPLC\b|\bmAU\b|retention\s+times?|\bchromatogram\b|\bchromatographic\b"
    r"|\bm/z\b|\bHRMS\b|\bFTMS\b|\bESI\b|\bAPCI\b|\bMALDI\b"
    r"|\bFTIR\b|\binfrared\b|\bIR\s+(?:studies|spectr)"
    r"|carbon\s*13|\babundance\b"
    r")"
)

#: section titles that mark a spectral reproduction section.  "spectral" is
#: accepted here only (not in free text) because headings such as
#: "III 1H and 13C NMR Spectra" / "Selected spectral data" are unambiguous.
_TITLE_SPECTRAL_RE = re.compile(
    r"(?i)(?:\bNMR\b|n\s*m\s*r\b|\bHPLC\b|chromatogram|\bppm\b|\bMHz\b|"
    r"\bspectr(?:al|um|a)\b|\bspectroscop|\bcopies\s+of\b)"
)

#: spectrum-axis tokens (MS charts / NMR axis labels).  Used only for MAIN
#: uncaptioned pictures, where a dense local cluster of these tokens is a
#: reliable mass-spectrum signature (e.g. W440 main scheme-010).
_SPECTRUM_AXIS_RE = re.compile(
    r"(?i)(?:relative\s+abundance|\bm/z\b|\bFTMS\b|\bESI\b|full\s+ms|"
    r"\bz\s*=\s*\d|abundance|parts\s+per\s+million|\bppm\b|\bMHz\b|\bNMR\b|"
    r"f1\s*\(ppm\)|retention\s+times?|\bmAU\b|\bHPLC\b)"
)

_EXPLICIT_SCHEME_RE = re.compile(r"^\s*(?:scheme|chart|entry)\b", re.I)
_EXPLICIT_TABLE_RE = re.compile(r"^\s*table\b|^\s*table\s*\d", re.I)
_WATERMARK_RE = re.compile(r"(?i)^\s*downloaded\s+from\b|pubs\.acs\.org|article-supplement")
_NOESY_RE = re.compile(r"(?i)\bnoesy\b|\bnoe\s+correlation")
#: front-matter licence / access badges that Docling sometimes emits as a
#: caption-less picture on page 1 (e.g. W440 main scheme-002 "OPEN ACCESS").
_ARTIFACT_TEXT_RE = re.compile(
    r"(?i)\bopen\s+access\b|\baccess\s+open\b|\bcreative\s+commons\b|"
    r"\blicen[cs]e\b|\btake\s*down\s+policy\b"
)

#: local text proximity thresholds, in normalised page units (0..1).
_LOCAL_GAP = 0.06
_INSIDE_OVERLAP = 0.25
#: layout thresholds (fraction of page bbox area / pixel aspect).
_FULL_PAGE_COVERAGE = 0.30
_TALL_ASPECT = 0.85
_TALL_MIN_HEIGHT = 1000
#: minimum number of nearby spectrum-axis text blocks for a main uncaptioned
#: picture to be treated as a spectrum.
_MAIN_AXIS_MIN_HITS = 3


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def _norm_text(value: Any) -> str:
    """Collapse whitespace so captions/OCR fragments compare deterministically."""
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def _as_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _bbox(candidate: dict[str, Any]) -> list[float]:
    raw = candidate.get("bbox_norm") or [0.0, 0.0, 0.0, 0.0]
    try:
        b = [_as_float(x) for x in raw]
    except TypeError:
        b = [0.0, 0.0, 0.0, 0.0]
    if len(b) != 4:
        b = [0.0, 0.0, 0.0, 0.0]
    return b


def _area(b: list[float]) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _intersection(a: list[float], b: list[float]) -> float:
    return max(0.0, min(a[2], b[2]) - max(a[0], b[0])) * max(
        0.0, min(a[3], b[3]) - max(a[1], b[1])
    )


def _gap(a: list[float], b: list[float]) -> float:
    dx = max(a[0] - b[2], b[0] - a[2], 0.0)
    dy = max(a[1] - b[3], b[1] - a[3], 0.0)
    return math.hypot(dx, dy)


def _match_keywords(text: str) -> list[str]:
    return [label for label, rx in _SPECTRAL_KEYWORD_PATTERNS if rx.search(text or "")]


def _layout(candidate: dict[str, Any]) -> dict[str, Any]:
    w = candidate.get("width_px")
    h = candidate.get("height_px")
    b = _bbox(candidate)
    coverage = _area(b)
    if w and h:
        wf, hf = _as_float(w), _as_float(h)
        aspect = wf / hf if hf else 0.0
    else:
        wf = hf = None
        aspect = 0.0
    return {
        "width_px": int(wf) if wf else None,
        "height_px": int(hf) if hf else None,
        "aspect": round(aspect, 3) if aspect else None,
        "coverage": round(coverage, 4),
        "full_page": bool(wf and hf and coverage >= _FULL_PAGE_COVERAGE),
        "tall_large": bool(wf and hf and aspect <= _TALL_ASPECT and hf >= _TALL_MIN_HEIGHT),
    }


class _DocIndex:
    """Pre-computed block/section indexes for one document_assets payload."""

    def __init__(self, assets: dict[str, Any]):
        self.assets = assets
        self.sections: dict[str, dict[str, Any]] = {}
        for sec in assets.get("sections") or []:
            if isinstance(sec, dict) and sec.get("section_id"):
                self.sections[str(sec["section_id"])] = sec
        self.blocks_by_page: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        self.blocks_by_section: dict[Any, list[dict[str, Any]]] = defaultdict(list)
        for blk in assets.get("blocks") or []:
            if not isinstance(blk, dict):
                continue
            self.blocks_by_page[blk.get("page")].append(blk)
            if blk.get("section_id") is not None:
                self.blocks_by_section[blk.get("section_id")].append(blk)
        self._section_text_cache: dict[Any, str] = {}

    def section_title(self, candidate: dict[str, Any]) -> str:
        sec = self.sections.get(str(candidate.get("section_id") or ""))
        return _norm_text(sec.get("title")) if sec else ""

    def section_text(self, candidate: dict[str, Any]) -> str:
        sid = candidate.get("section_id")
        if sid is None:
            return ""
        key = str(sid)
        if key not in self._section_text_cache:
            sec = self.sections.get(key) or {}
            text = sec.get("text")
            if not text:
                text = " ".join(
                    _norm_text(b.get("text"))
                    for b in self.blocks_by_section.get(sid, [])
                )
            self._section_text_cache[key] = text or ""
        return self._section_text_cache[key]

    def nearby(self, candidate: dict[str, Any]) -> list[dict[str, Any]]:
        """Same-page blocks sorted by bbox distance, each annotated with relation."""
        page = candidate.get("page")
        cb = _bbox(candidate)
        out: list[dict[str, Any]] = []
        for blk in self.blocks_by_page.get(page, []):
            text = _norm_text(blk.get("text"))
            if not text:
                continue
            bb = _bbox(blk)
            inter = _intersection(cb, bb)
            ba = _area(bb)
            inside = ba > 0 and inter / ba >= _INSIDE_OVERLAP
            d = _gap(cb, bb)
            if inside or d <= _LOCAL_GAP:
                out.append(
                    {
                        "distance": round(0.0 if inside else d, 4),
                        "text": text,
                        "block_id": blk.get("block_id"),
                        "inside": inside,
                    }
                )
        out.sort(key=lambda x: (x["distance"], x["text"]))
        return out


def _base_record(candidate: dict[str, Any]) -> dict[str, Any]:
    """Copy the identity/geometry fields required by downstream consumers."""
    keys = (
        "scheme_id",
        "picture_id",
        "page",
        "image_path",
        "bbox_norm",
        "bbox_pdf_points",
        "width_px",
        "height_px",
        "dpi",
        "caption",
        "caption_kind",
        "kind",
        "label",
        "section_id",
        "section_type",
        "source",
        "docling_ref",
        "legacy_match",
    )
    rec = {k: candidate.get(k) for k in keys if k in candidate}
    rec["caption"] = _norm_text(candidate.get("caption"))
    rec["bbox_norm"] = _bbox(candidate)
    return rec


def _context(
    candidate: dict[str, Any],
    index: _DocIndex,
    nearby: list[dict[str, Any]],
    *,
    keywords: Iterable[str] = (),
    basis: Iterable[str] = (),
    layout: dict[str, Any] | None = None,
) -> dict[str, Any]:
    local_texts = [n["text"][:240] for n in nearby[:2]]
    return {
        "caption": _norm_text(candidate.get("caption")),
        "section_id": candidate.get("section_id"),
        "section_type": candidate.get("section_type"),
        "section_title": index.section_title(candidate)[:240],
        "nearest_text": local_texts[0] if local_texts else "",
        "local_text": local_texts,
        "spectral_keywords": sorted(set(keywords)),
        "spectral_basis": list(dict.fromkeys(basis)),
        "layout": layout or _layout(candidate),
    }


def _record(
    candidate: dict[str, Any],
    *,
    kept: bool,
    reason: str,
    context: dict[str, Any],
) -> dict[str, Any]:
    rec = _base_record(candidate)
    rec.update(
        {
            "kept": bool(kept),
            "ocsr_eligible": bool(kept),
            "reason": reason,
            "reason_label": REASON_LABELS.get(reason, reason),
            "context": context,
        }
    )
    return rec


# ---------------------------------------------------------------------------
# core classifier
# ---------------------------------------------------------------------------

def _classify_si_uncaptioned(
    candidate: dict[str, Any],
    index: _DocIndex,
    nearby: list[dict[str, Any]],
    layout: dict[str, Any],
) -> tuple[bool, list[str], list[str]]:
    """Return (is_spectral, basis, keywords) for an uncaptioned SI picture.

    Text + layout evidence, per the module policy.  A non-spectral picture is
    never kept (default quarantine).
    """
    title = index.section_title(candidate)
    section_text = index.section_text(candidate)
    local_text = " ".join(n["text"] for n in nearby)
    section_keywords = _match_keywords(section_text) if section_text else []
    local_keywords = _match_keywords(local_text)
    keywords = sorted(set(section_keywords) | set(local_keywords))
    basis: list[str] = []
    spectral = False

    if _TITLE_SPECTRAL_RE.search(title):
        spectral = True
        basis.append("spectral_section_title")

    flow = layout.get("full_page")
    tall = layout.get("tall_large")
    aspect = layout.get("aspect") or 0.0
    has_text = bool(keywords)

    if flow and (has_text or tall):
        spectral = True
        basis.append("full_page_layout+spectral_text" if has_text else "full_page_layout")
    if tall and has_text:
        spectral = True
        basis.append("tall_large_layout+spectral_text")
    if aspect and aspect >= 2.0 and local_keywords and any(
        k in local_keywords for k in ("HPLC", "mAU", "retention time", "chromatogram")
    ):
        spectral = True
        basis.append("wide_chromatogram_layout+spectral_text")

    return spectral, basis, keywords


def filter_scheme_candidates(document_assets: dict[str, Any]) -> dict[str, Any]:
    """Screen one document's schemes[] pool for OCSR eligibility.

    Parameters
    ----------
    document_assets:
        A parsed document_assets.json dict: doc_id, paper_id, doc_type
        ("main" | "si"), schemes[], blocks[] and optionally sections[].  Not
        mutated.

    Returns
    -------
    dict
        candidates (kept, OCSR-eligible), filtered (rejected, with the exact
        reason), counts (total / kept / filtered / reason_counts), plus
        per-document kept_schemes, blocked_spectra and reason_distribution.

    Notes
    -----
    Every returned record carries scheme_id / page / image_path / bbox_norm /
    reason / reason_label / kept / ocsr_eligible / context.  context includes
    section title, nearest local text, matched spectral keywords/basis, and
    layout metrics (aspect, coverage, full_page, tall_large).
    blocked_spectra counts only records whose reason is spectrum_or_chromatogram.
    """
    assets = document_assets if isinstance(document_assets, dict) else {}
    doc_id = assets.get("doc_id")
    paper_id = assets.get("paper_id")
    doc_type = str(assets.get("doc_type") or "").lower()
    schemes = assets.get("schemes") or []
    index = _DocIndex(assets)

    candidates: list[dict[str, Any]] = []
    filtered: list[dict[str, Any]] = []

    for raw in schemes:
        if not isinstance(raw, dict):
            continue
        candidate = raw
        nearby = index.nearby(candidate)
        layout = _layout(candidate)
        caption = _norm_text(candidate.get("caption"))
        caption_kind = str(candidate.get("caption_kind") or "").lower()
        source = str(candidate.get("source") or "")

        # -- 1. legacy fallback / missing geometry -------------------------
        if source == "legacy_docindex_fallback" or not candidate.get("width_px") or not candidate.get("height_px"):
            filtered.append(
                _record(
                    candidate,
                    kept=False,
                    reason="legacy_fallback_unverified",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        keywords=_match_keywords(caption),
                        basis=["legacy_docindex_fallback", "missing_width_height"],
                        layout=layout,
                    ),
                )
            )
            continue

        # -- 2. explicit spectral caption ----------------------------------
        cap_keywords = _match_keywords(caption)
        if caption and cap_keywords:
            filtered.append(
                _record(
                    candidate,
                    kept=False,
                    reason="spectrum_or_chromatogram",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        keywords=cap_keywords,
                        basis=["spectral_caption"],
                        layout=layout,
                    ),
                )
            )
            continue

        # -- 3. explicit Scheme / Chart / Entry / Table caption ------------
        if (caption and _EXPLICIT_SCHEME_RE.match(caption)) or caption_kind == "scheme":
            candidates.append(
                _record(
                    candidate,
                    kept=True,
                    reason="explicit_scheme_caption",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        keywords=cap_keywords,
                        basis=["explicit_scheme_caption"],
                        layout=layout,
                    ),
                )
            )
            continue
        if (caption and _EXPLICIT_TABLE_RE.match(caption)) or caption_kind == "table":
            candidates.append(
                _record(
                    candidate,
                    kept=True,
                    reason="explicit_table_caption",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        keywords=cap_keywords,
                        basis=["explicit_table_caption"],
                        layout=layout,
                    ),
                )
            )
            continue

        if doc_type == "main":
            if caption:
                candidates.append(
                    _record(
                        candidate,
                        kept=True,
                        reason="main_body_caption",
                        context=_context(
                            candidate,
                            index,
                            nearby,
                            keywords=cap_keywords,
                            basis=["main_body_caption"],
                            layout=layout,
                        ),
                    )
                )
                continue
            # uncaptioned main-body picture: local spectrum-axis text may still
            # identify a mass spectrum chart (e.g. W440 main scheme-010).
            axis_hits = sum(1 for n in nearby if _SPECTRUM_AXIS_RE.search(n["text"]))
            if axis_hits >= _MAIN_AXIS_MIN_HITS:
                filtered.append(
                    _record(
                        candidate,
                        kept=False,
                        reason="spectrum_or_chromatogram",
                        context=_context(
                            candidate,
                            index,
                            nearby,
                            keywords=_match_keywords(" ".join(n["text"] for n in nearby)),
                            basis=["local_spectrum_axis_text"],
                            layout=layout,
                        ),
                    )
                )
                continue
            local_artifact = _ARTIFACT_TEXT_RE.search(
                " ".join(n["text"] for n in nearby[:4])
            )
            if (
                str(candidate.get("section_type") or "").lower() == "front_matter"
                or local_artifact
            ):
                filtered.append(
                    _record(
                        candidate,
                        kept=False,
                        reason="front_matter_artifact",
                        context=_context(
                            candidate,
                            index,
                            nearby,
                            basis=["front_matter_uncaptioned"],
                            layout=layout,
                        ),
                    )
                )
                continue
            candidates.append(
                _record(
                    candidate,
                    kept=True,
                    reason="main_body_picture",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        basis=["main_body_uncaptioned_picture"],
                        layout=layout,
                    ),
                )
            )
            continue

        # -- 5. SI document ------------------------------------------------
        if caption:
            if caption_kind == "figure":
                filtered.append(
                    _record(
                        candidate,
                        kept=False,
                        reason="si_figure_not_scheme",
                        context=_context(
                            candidate,
                            index,
                            nearby,
                            basis=["si_figure_caption"],
                            layout=layout,
                        ),
                    )
                )
                continue
            if _WATERMARK_RE.search(caption):
                filtered.append(
                    _record(
                        candidate,
                        kept=False,
                        reason="publisher_watermark",
                        context=_context(
                            candidate,
                            index,
                            nearby,
                            basis=["publisher_watermark_caption"],
                            layout=layout,
                        ),
                    )
                )
                continue
            # NOESY correlations, caption noise, any other non-Scheme caption
            filtered.append(
                _record(
                    candidate,
                    kept=False,
                    reason="si_nonscheme_caption",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        keywords=cap_keywords,
                        basis=["si_non_scheme_caption"],
                        layout=layout,
                    ),
                )
            )
            continue

        # uncaptioned SI picture: spectral evidence or conservative default
        is_spectral, basis, keywords = _classify_si_uncaptioned(
            candidate, index, nearby, layout
        )
        if is_spectral:
            filtered.append(
                _record(
                    candidate,
                    kept=False,
                    reason="spectrum_or_chromatogram",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        keywords=keywords,
                        basis=basis,
                        layout=layout,
                    ),
                )
            )
        else:
            filtered.append(
                _record(
                    candidate,
                    kept=False,
                    reason="unlabeled_si_picture",
                    context=_context(
                        candidate,
                        index,
                        nearby,
                        keywords=keywords,
                        basis=["no_spectral_evidence_default_quarantine"],
                        layout=layout,
                    ),
                )
            )

    reason_counts = Counter(rec["reason"] for rec in (candidates + filtered))
    reason_counts = dict(sorted(reason_counts.items(), key=lambda kv: (-kv[1], kv[0])))
    blocked_spectra = reason_counts.get("spectrum_or_chromatogram", 0)

    return {
        "schema": SCHEMA,
        "doc_id": doc_id,
        "paper_id": paper_id,
        "doc_type": doc_type,
        "counts": {
            "total": len(candidates) + len(filtered),
            "kept": len(candidates),
            "filtered": len(filtered),
            "reason_counts": reason_counts,
        },
        "kept_schemes": len(candidates),
        "blocked_spectra": blocked_spectra,
        "reason_distribution": reason_counts,
        "candidates": candidates,
        "filtered": filtered,
    }


# ---------------------------------------------------------------------------
# batch helper over docling_assets_index.json
# ---------------------------------------------------------------------------

def _today_utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _aggregate_reasons(results: Iterable[dict[str, Any]]) -> dict[str, int]:
    total: Counter[str] = Counter()
    for res in results:
        total.update(res.get("reason_distribution") or {})
    return dict(sorted(total.items(), key=lambda kv: (-kv[1], kv[0])))


def _compact_records(records: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for rec in records:
        item = {
            "scheme_id": rec.get("scheme_id"),
            "page": rec.get("page"),
            "image_path": rec.get("image_path"),
            "bbox_norm": rec.get("bbox_norm"),
            "reason": rec.get("reason"),
        }
        if rec.get("caption"):
            item["caption"] = rec["caption"][:160]
        if rec.get("context", {}).get("spectral_basis"):
            item["spectral_basis"] = rec["context"]["spectral_basis"]
        out.append(item)
    return out


def filter_assets_index(
    index_path: str | Path,
    summary_path: str | Path | None = None,
) -> dict[str, Any]:
    """Filter every document listed in docling_assets_index.json.

    Reads each record's parse_dir/document_assets.json, calls
    filter_scheme_candidates, and aggregates per document and per paper.  The
    returned summary contains:

    * totals / top-level kept_schemes and blocked_spectra plus
      reason_distribution;
    * per_paper: paper_id -> {docs, kept_schemes, blocked_spectra,
      reason_distribution};
    * documents: one entry per doc with counts, kept_schemes, blocked_spectra,
      reason_distribution and compact kept / filtered lists
      (scheme_id/page/image_path/bbox_norm/reason).

    If summary_path is given the JSON is written there (parents created).
    The full per-candidate records (with context) remain available by calling
    filter_scheme_candidates on the individual assets payload.
    """
    index_path = Path(index_path)
    index = json.loads(index_path.read_text(encoding="utf-8"))
    records: list[dict[str, Any]] = list(index.get("documents") or [])

    documents: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for rec in records:
        doc_id = rec.get("doc_id")
        parse_dir = rec.get("parse_dir")
        if not parse_dir:
            errors.append({"doc_id": doc_id, "error": "missing parse_dir"})
            continue
        assets_path = Path(parse_dir) / "document_assets.json"
        if not assets_path.exists():
            errors.append({"doc_id": doc_id, "error": f"missing {assets_path}"})
            continue
        try:
            assets = json.loads(assets_path.read_text(encoding="utf-8"))
            res = filter_scheme_candidates(assets)
        except Exception as exc:  # pragma: no cover - defensive batch boundary
            errors.append({"doc_id": doc_id, "error": repr(exc)[:300]})
            continue
        documents.append(
            {
                "doc_id": res["doc_id"] or doc_id,
                "paper_id": res["paper_id"] or rec.get("paper_id"),
                "doc_type": res["doc_type"] or rec.get("doc_type"),
                "parse_dir": str(parse_dir),
                "assets_path": str(assets_path),
                "counts": res["counts"],
                "kept_schemes": res["kept_schemes"],
                "blocked_spectra": res["blocked_spectra"],
                "reason_distribution": res["reason_distribution"],
                "kept": _compact_records(res["candidates"]),
                "filtered": _compact_records(res["filtered"]),
            }
        )

    # per-paper aggregation
    by_paper: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for doc in documents:
        by_paper[str(doc.get("paper_id") or "")].append(doc)
    per_paper: dict[str, Any] = {}
    for paper_id in sorted(by_paper):
        docs = by_paper[paper_id]
        reasons = _aggregate_reasons(docs)
        per_paper[paper_id] = {
            "docs": len(docs),
            "total": sum(d["counts"]["total"] for d in docs),
            "kept_schemes": sum(d["kept_schemes"] for d in docs),
            "blocked_spectra": sum(d["blocked_spectra"] for d in docs),
            "filtered": sum(d["counts"]["filtered"] for d in docs),
            "reason_distribution": reasons,
            "doc_ids": [d["doc_id"] for d in docs],
        }

    reasons = _aggregate_reasons(documents)
    total = sum(d["counts"]["total"] for d in documents)
    kept = sum(d["kept_schemes"] for d in documents)
    filtered_total = sum(d["counts"]["filtered"] for d in documents)
    blocked = reasons.get("spectrum_or_chromatogram", 0)

    summary = {
        "schema": SUMMARY_SCHEMA,
        "generated_at": _today_utc(),
        "source_index": str(index_path),
        "index_schema": index.get("schema"),
        "index_generated_at": index.get("generated_at"),
        "document_count": len(documents),
        "paper_count": len(per_paper),
        "totals": {
            "total": total,
            "kept": kept,
            "filtered": filtered_total,
            "blocked_spectra": blocked,
            "reason_counts": reasons,
        },
        "kept_schemes": kept,
        "blocked_spectra": blocked,
        "filtered": filtered_total,
        "reason_distribution": reasons,
        "per_paper": per_paper,
        "documents": documents,
        "errors": errors,
    }
    # stable content fingerprint of the classification payload
    digest_src = json.dumps(
        {"per_paper": per_paper, "documents": documents, "totals": summary["totals"]},
        ensure_ascii=False,
        sort_keys=True,
    ).encode("utf-8")
    summary["content_sha256"] = hashlib.sha256(digest_src).hexdigest()
    summary["summary_path"] = str(summary_path) if summary_path else None

    if summary_path is not None:
        out = Path(summary_path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m chemex.parsers.scheme_filter",
        description="Deterministic OCSR gate: screen Docling scheme candidates.",
    )
    parser.add_argument("--index", required=True, help="path to docling_assets_index.json")
    parser.add_argument("--output", default=None, help="write summary JSON here")
    args = parser.parse_args(argv)
    summary = filter_assets_index(args.index, args.output)
    print(
        json.dumps(
            {
                "documents": summary["document_count"],
                "papers": summary["paper_count"],
                "total": summary["totals"]["total"],
                "kept": summary["kept_schemes"],
                "filtered": summary["filtered"],
                "blocked_spectra": summary["blocked_spectra"],
                "reason_distribution": summary["reason_distribution"],
                "errors": summary["errors"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if not summary["errors"] else 1


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
