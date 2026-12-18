"""Page-level context bundles for the ChemEx ledger (P0).

A Docling page is the natural co-location unit for a Scheme, its caption, the
footnote definitions and nearby prose.  The bundle keeps those together; the
ledger and Pass-2 tools can then bind a table cell or a compound label back to
the same page without guessing from a flattened corpus.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping
import re

from .state import EvidenceRef, to_jsonable, utc_now
from .. import cross_doc
from .. import table_conditions as tc


@dataclass
class PageContextBundle:
    paper_id: str | None
    doc_id: str | None
    doc_type: str
    page: int
    width: float | None = None
    height: float | None = None
    blocks: list[dict[str, Any]] = field(default_factory=list)
    schemes: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    captions: list[dict[str, Any]] = field(default_factory=list)
    footnotes: list[dict[str, Any]] = field(default_factory=list)
    footnote_dict: dict[str, str] = field(default_factory=dict)
    general_procedures: list[dict[str, Any]] = field(default_factory=list)
    page_text: str = ""

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)

    def label_anchors(self, labels: Iterable[str] | None = None) -> list[EvidenceRef]:
        """Return anchor evidence for labels on this page (used by the ledger)."""
        from .anchors import extract_label_mentions, make_anchor_evidence
        known = list(labels) if labels is not None else None
        out: list[EvidenceRef] = []
        for block in self.blocks:
            text = str(block.get("text") or "")
            for mention in extract_label_mentions(text, known_labels=known):
                out.append(make_anchor_evidence(text, mention, doc_id=self.doc_id, page=self.page,
                                                block_id=block.get("block_id"),
                                                bbox_pdf_points=block.get("bbox_pdf_points")))
        return out


def _markers_from_table(table: Mapping[str, Any]) -> list[str]:
    """Collect superscript markers from a table caption/headers."""
    markers: list[str] = []
    texts = [str(table.get("caption") or "")]
    for h in table.get("headers") or (table.get("grid") or [None])[0] or []:
        texts.append(str(h))
    for text in texts:
        for token in text.strip().split():
            token = token.strip(".;,")
            marker = None
            if re.fullmatch(r"[A-Za-z]", token):
                marker = token
            elif re.fullmatch(r"\[[A-Za-z]\]", token):
                marker = token[1:-1]
            if marker and marker not in markers:
                markers.append(marker)
    return markers


def _parse_marked_footnote(text: str, markers: Iterable[str]) -> dict[str, str]:
    """Split a Docling footnote string into marker -> text using known markers."""
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    if not s:
        return {}
    hits: list[tuple[int, int, str]] = []
    for marker in markers:
        if not marker:
            continue
        # A marker is only a marker at the start of the footnote or right after
        # a sentence terminator; a bare " a " inside prose ("on a sand bath")
        # must not be mistaken for footnote marker a.
        pat = re.compile(r"(?:^|(?<=[.;])\s+)\[?" + re.escape(marker) + r"\]?[.):]?\s+")
        for m in pat.finditer(s):
            token_start = m.start()
            # Use the marker position itself rather than the leading whitespace.
            marker_pos = s.find(marker, token_start, m.end())
            if marker_pos >= 0 and not any(abs(marker_pos - h[0]) < len(marker) for h in hits):
                hits.append((marker_pos, m.end(), marker))
    hits.sort()
    if not hits:
        return {"*": s}
    out: dict[str, str] = {}
    for i, (_, end, marker) in enumerate(hits):
        stop = hits[i + 1][0] if i + 1 < len(hits) else len(s)
        value = s[end:stop].strip(" .;")
        if value:
            out[marker] = value
    return out


def footnote_dict_for_table(table: Mapping[str, Any]) -> dict[str, str]:
    """Parse a table's footnotes into a marker -> definition dictionary."""
    markers = _markers_from_table(table)
    out: dict[str, str] = {}
    for fn in table.get("footnotes") or []:
        text = fn.get("text") if isinstance(fn, Mapping) else str(fn)
        if not text:
            continue
        parts = _parse_marked_footnote(str(text), markers)
        if markers and len(parts) == 1 and "*" in parts and len(markers) == 1:
            parts = {markers[0]: parts["*"]}
        out.update(parts)
    return out


def footnote_refs_for_table(table: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Evidence-bearing footnote references for one table."""
    refs: list[dict[str, Any]] = []
    markers = _markers_from_table(table)
    d = footnote_dict_for_table(table)
    for fn in table.get("footnotes") or []:
        if not isinstance(fn, Mapping):
            fn = {"text": str(fn)}
        text = str(fn.get("text") or "")
        for marker, value in _parse_marked_footnote(text, markers).items():
            refs.append({"marker": marker, "text": value, "raw_text": text, "table_id": table.get("table_id"),
                         "page": fn.get("page", table.get("page")), "bbox_pdf_points": fn.get("bbox_pdf_points"),
                         "block_id": fn.get("block_id"), "evidence": EvidenceRef(
                             doc_id=fn.get("doc_id"), page=fn.get("page", table.get("page")),
                             bbox_pdf_points=fn.get("bbox_pdf_points"),
                             quote=text, block_id=fn.get("block_id"),
                             table_id=table.get("table_id"), field_path="footnote").to_dict()})
    return refs


def _page_footnote_blocks(blocks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [b for b in blocks if str(b.get("label") or "").casefold() in {"footnote", "table_footnote"}]


def build_page_context_bundles(assets: Mapping[str, Any]) -> list[PageContextBundle]:
    """Build one bundle per Docling page, preserving co-located context."""
    pages_meta = {int(p.get("page")): p for p in (assets.get("pages") or []) if p.get("page") is not None}
    blocks_by_page: dict[int, list[dict[str, Any]]] = {}
    for b in assets.get("blocks") or []:
        try:
            pg = int(b.get("page"))
        except (TypeError, ValueError):
            continue
        blocks_by_page.setdefault(pg, []).append(b)
    schemes_by_page: dict[int, list[dict[str, Any]]] = {}
    for s in assets.get("schemes") or []:
        try:
            pg = int(s.get("page"))
        except (TypeError, ValueError):
            continue
        schemes_by_page.setdefault(pg, []).append(s)
    tables_by_page: dict[int, list[dict[str, Any]]] = {}
    for t in assets.get("tables") or []:
        try:
            pg = int(t.get("page"))
        except (TypeError, ValueError):
            continue
        tables_by_page.setdefault(pg, []).append(t)
    gp_result = cross_doc.extract_general_procedures(assets)
    gps_by_page: dict[int, list[dict[str, Any]]] = {}
    for gp in gp_result.get("procedures") or []:
        try:
            gps_by_page.setdefault(int(gp.get("page")), []).append(gp)
        except (TypeError, ValueError):
            pass

    page_numbers = sorted(set(pages_meta) | set(blocks_by_page) | set(schemes_by_page) | set(tables_by_page))
    out: list[PageContextBundle] = []
    for pg in page_numbers:
        blocks = blocks_by_page.get(pg, [])
        schemes = schemes_by_page.get(pg, [])
        tables = tables_by_page.get(pg, [])
        meta = pages_meta.get(pg, {})
        fdict: dict[str, str] = {}
        frefs: list[dict[str, Any]] = []
        for t in tables:
            fdict.update(footnote_dict_for_table(t))
            frefs.extend(footnote_refs_for_table(t))
            # Some footnotes also have a separate block; avoid duplicate text.
        for b in _page_footnote_blocks(blocks):
            txt = str(b.get("text") or "").strip()
            if not txt:
                continue
            markers = []
            for t in tables:
                markers.extend(_markers_from_table(t))
            parsed = _parse_marked_footnote(txt, list(dict.fromkeys(markers)))
            if "*" in parsed and markers:
                parsed = {markers[0]: parsed["*"]}
            fdict.update({k: v for k, v in parsed.items() if k not in fdict})
            frefs.append({"marker": next(iter(parsed), "*"), "text": parsed.get(next(iter(parsed), "*"), txt),
                          "raw_text": txt, "table_id": None, "page": pg, "block_id": b.get("block_id"),
                          "bbox_pdf_points": b.get("bbox_pdf_points"),
                          "evidence": EvidenceRef(doc_id=assets.get("doc_id"), page=pg,
                                                  bbox_pdf_points=b.get("bbox_pdf_points"), quote=txt,
                                                  block_id=b.get("block_id"), field_path="footnote").to_dict()})
        captions = [b for b in blocks if str(b.get("label") or "").casefold() == "caption"]
        # Keep a compact table summary in the bundle, not the huge raw cells.
        table_summaries = []
        for t in tables:
            ci = tc.classify_table(t)
            table_summaries.append({"table_id": t.get("table_id"), "page": pg, "caption": t.get("caption") or "",
                                    "intent": ci.get("intent"), "read_status": ci.get("read_status"),
                                    "num_rows": t.get("num_rows"), "num_cols": t.get("num_cols"),
                                    "bbox_pdf_points": t.get("bbox_pdf_points"),
                                    "bbox_norm": t.get("bbox_norm"), "headers": t.get("headers") or [],
                                    "footnote_dict": footnote_dict_for_table(t)})
        scheme_summaries = [{"scheme_id": s.get("scheme_id"), "page": pg, "caption": s.get("caption") or "",
                             "image_path": s.get("image_path"), "bbox_pdf_points": s.get("bbox_pdf_points"),
                             "bbox_norm": s.get("bbox_norm"), "kind": s.get("kind")} for s in schemes]
        out.append(PageContextBundle(
            paper_id=assets.get("paper_id"), doc_id=assets.get("doc_id"), doc_type=str(assets.get("doc_type") or ""),
            page=pg, width=meta.get("width"), height=meta.get("height"), blocks=blocks,
            schemes=scheme_summaries, tables=table_summaries, captions=captions, footnotes=frefs,
            footnote_dict=fdict, general_procedures=list(gps_by_page.get(pg, [])),
            page_text="\n".join(str(b.get("text") or "") for b in blocks),
        ))
    return out


def build_paper_page_context(assets_list: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """All page bundles for one paper plus merged footnote/GP indexes."""
    bundles: list[PageContextBundle] = []
    for assets in assets_list:
        bundles.extend(build_page_context_bundles(assets))
    return {
        "schema": "chemex.agent.page-context.v1",
        "generated_at": utc_now(),
        "pages": [b.to_dict() for b in bundles],
        "page_count": len(bundles),
        "footnote_dict": {f"{b.doc_id}:{b.page}": b.footnote_dict for b in bundles if b.footnote_dict},
        "general_procedures": [gp for b in bundles for gp in b.general_procedures],
    }


__all__ = ["PageContextBundle", "build_page_context_bundles", "build_paper_page_context",
           "footnote_dict_for_table", "footnote_refs_for_table"]
