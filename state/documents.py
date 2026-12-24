from __future__ import annotations
import os
import re
import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state import graph_types as p6_graph
from chemex import paths
from chemex.state.db import (
    PAGE_DPI_ZOOM,
    _connect_ro,
    _write_json_atomic,
)


# ---------------------------------------------------------------------------
# PDF / image / text helpers
# ---------------------------------------------------------------------------
def _pdf_page_count(pdf: str | Path) -> int:
    try:
        import pymupdf
        doc = pymupdf.open(str(pdf))
        try:
            return int(doc.page_count)
        finally:
            doc.close()
    except Exception:
        return 0


def _render_page_png(pdf_path: str | Path, page_no: int, out_path: str | Path, zoom: float = PAGE_DPI_ZOOM) -> str | None:
    out = Path(out_path)
    if out.is_file() and out.stat().st_size > 0:
        return str(out.resolve())
    try:
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        try:
            page = doc[int(page_no) - 1]
            pix = page.get_pixmap(matrix=pymupdf.Matrix(float(zoom), float(zoom)), alpha=False)
            out.parent.mkdir(parents=True, exist_ok=True)
            tmp = out.with_name(out.name + f".{uuid.uuid4().hex[:8]}.tmp.png")
            pix.save(str(tmp))
            os.replace(tmp, out)
        finally:
            doc.close()
        return str(out.resolve())
    except Exception:
        return None


def _render_crop_png(pdf_path: str | Path, page_no: int, bbox: Sequence[float], out_path: str | Path,
                     zoom: float = 2.5, padding: float = 5.0) -> str:
    import pymupdf
    out = Path(out_path)
    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[int(page_no) - 1]
        rect = pymupdf.Rect([float(x) for x in bbox])
        rect.x0 -= padding; rect.y0 -= padding; rect.x1 += padding; rect.y1 += padding
        rect &= page.rect
        if rect.is_empty or rect.width <= 0 or rect.height <= 0:
            raise ValueError(f"empty crop bbox on page {page_no}: {list(bbox)}")
        pix = page.get_pixmap(matrix=pymupdf.Matrix(float(zoom), float(zoom)), clip=rect, alpha=False)
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(out.name + f".{uuid.uuid4().hex[:8]}.tmp.png")
        pix.save(str(tmp))
        os.replace(tmp, out)
    finally:
        doc.close()
    return str(out.resolve())


def _extract_documents(paper: str, workspace: Path) -> list[dict[str, Any]]:
    prod_docs: list[tuple[str, str, Path]] = []
    prod_db = paths.prod_db(workspace)
    if prod_db.is_file():
        conn = _connect_ro(prod_db)
        if conn is not None:
            try:
                rows = conn.execute("SELECT doc_id, doc_type, source_path FROM documents WHERE paper_id=? ORDER BY doc_type DESC, doc_id", (paper,)).fetchall()
                for r in rows:
                    sp = Path(str(r["source_path"]))
                    if not sp.is_absolute():
                        sp = workspace / sp
                    if sp.is_file():
                        prod_docs.append((str(r["doc_id"]), str(r["doc_type"]), sp))
            except Exception:
                pass
            finally:
                conn.close()
    arch_main: Path | None = None
    arch_si: list[Path] = []
    archive = workspace / "data" / "literature" / "pipeline" / "archive"
    if archive.is_dir():
        for d in sorted(archive.iterdir()):
            if not d.is_dir():
                continue
            if not (d.name == paper or d.name.endswith("_" + paper) or ("_" + paper + "_") in d.name):
                continue
            pm = d / "paper.pdf"
            if pm.is_file() and arch_main is None:
                arch_main = pm
            sid = d / "si"
            if sid.is_dir():
                arch_si.extend(sorted(sid.glob("*.pdf")))
    docs: list[dict[str, Any]] = []
    used_paths: set[str] = set()
    used_ids: set[str] = set()

    def add(doc_id: str, doc_type: str, pdf_path: str | Path | None, *, page_count: int | None = None, source: str = "") -> dict[str, Any] | None:
        if pdf_path is None:
            return None
        try:
            pdf = Path(pdf_path).resolve()
        except OSError:
            return None
        if not pdf.is_file():
            return None
        key = str(pdf).casefold()
        if key in used_paths:
            return None
        dtype = "si" if str(doc_type).casefold() == "si" else "main"
        did = doc_id or f"{paper}-{dtype}"
        n = 2
        base = did
        while did in used_ids:
            did = f"{base}-{n}"
            n += 1
        used_paths.add(key)
        used_ids.add(did)
        pc = _pdf_page_count(pdf) or int(page_count or 0)
        entry = {"doc_id": did, "doc_type": dtype, "pdf_path": str(pdf), "page_count": int(pc), "source": source}
        docs.append(entry)
        return entry


    for did, dtype, sp in prod_docs:
        add(did, dtype, sp, source="production_documents")
    if arch_main is not None:
        add(f"{paper}-main", "main", arch_main, source="archive")
    for i, sp in enumerate(arch_si):
        add(f"{paper}-si" if i == 0 else f"{paper}-si-{i + 1}", "si", sp, source="archive")
    docs.sort(key=lambda d: (0 if d["doc_type"] == "main" else 1, d["doc_id"]))
    return docs


def _prepare_assets(paper: str, state_dir: Path, docs: list[dict[str, Any]]) -> dict[str, Any]:
    """Render 90-DPI main-page thumbnails, export per-page text, build SI number index."""
    warnings: list[str] = []


    texts_dir = state_dir / "texts"
    texts_dir.mkdir(parents=True, exist_ok=True)


    agent1_pages: list[str] = []
    text_index: list[dict[str, Any]] = []
    si_docs: list[dict[str, Any]] = []
    for doc in docs:
        did = doc["doc_id"]
        dtype = doc["doc_type"]
        pdf = doc.get("pdf_path")
        pc = int(doc.get("page_count") or 0)
        if not pc and pdf:
            pc = _pdf_page_count(pdf)
            doc["page_count"] = pc
        page_images: list[str] = []
        img_dir = state_dir / ("agent1_pages" if dtype == "main" else "si_pages")
        page_entries: list[dict[str, Any]] = []
        for pno in range(1, pc + 1):
            stem = f"{did}__p{pno:02d}"
            target = img_dir / f"{stem}.png"
            img_path: str | None = None
            if target.is_file() and target.stat().st_size > 0:
                img_path = str(target.resolve())


            elif pdf and dtype == "main":
                img_path = _render_page_png(pdf, pno, target, zoom=PAGE_DPI_ZOOM)
            if img_path:
                page_images.append(img_path)
                if dtype == "main":
                    agent1_pages.append(img_path)
            txt = ""
            if pdf:
                try:
                    import pymupdf
                    d = pymupdf.open(str(pdf))
                    try:
                        txt = d[pno - 1].get_text("text") or ""
                    finally:
                        d.close()
                except Exception:
                    txt = ""


            text_path = texts_dir / f"{stem}.txt"
            if txt or not text_path.exists():
                text_path.write_text(txt, encoding="utf-8", newline="\n")
            page_entries.append({"page": pno, "text_path": str(text_path.resolve()), "chars": len(txt),
                                 "image_path": img_path, "stem": stem})
            text_index.append({"doc_id": did, "doc_type": dtype, "page": pno, "text_path": str(text_path.resolve()),
                               "chars": len(txt), "image_path": img_path})
        doc["page_images"] = page_images
        doc["text_pages"] = [{"page": e["page"], "text_path": e["text_path"], "chars": e["chars"]} for e in page_entries]
        if dtype == "si":
            numbers: list[dict[str, Any]] = []
            mz_re = re.compile(r"(?<![\d.])(\d{2,4}\.\d{3,5})(?![\d])")
            for e in page_entries:
                try:
                    t = Path(e["text_path"]).read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                for m in mz_re.finditer(t):
                    numbers.append({"value": float(m.group(1)), "raw": m.group(1), "doc_id": did, "page": e["page"], "kind": "decimal"})
            si_docs.append({"doc_id": did, "pdf_path": pdf, "page_count": pc,
                            "pages": [{"page": e["page"], "text_path": e["text_path"], "chars": e["chars"]} for e in page_entries],
                            "numbers": numbers[:400]})
    si_index = {"schema": "chemex.p5-si-index.v1", "paper_id": paper, "docs": si_docs,
                "numbers": [n for d in si_docs for n in d["numbers"]][:800],
                "note": "SI page text index + m/z-like decimal numbers; SI page thumbnails render lazily via task image_paths."}
    _write_json_atomic(state_dir / "text_index.json", {"paper_id": paper, "pages": text_index})
    _write_json_atomic(state_dir / "si_index.json", si_index)
    return {"agent1_page_images": agent1_pages, "text_pages": text_index, "si_index": si_index,
            "warnings": warnings}


def _text_paths_from_meta(meta: Mapping[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for doc in meta.get("documents") or []:
        for tp in doc.get("text_pages") or []:
            if int(tp.get("chars") or 0) >= 20:
                out.append({"doc_id": doc["doc_id"], "doc_type": doc["doc_type"], "page": tp["page"],
                            "text_path": tp["text_path"], "chars": tp["chars"]})
    return out


def _ensure_page_image(meta: dict[str, Any], state_dir: Path, doc_id: str | None, page: int | None, *, zoom: float = 2.0) -> str | None:
    if not doc_id or page is None:
        return None
    doc = next((d for d in meta.get("documents") or [] if d.get("doc_id") == doc_id), None)
    if doc is None or not doc.get("pdf_path"):
        return None
    pno = int(page)
    if pno < 1 or (doc.get("page_count") and pno > int(doc["page_count"])):
        return None
    for img in doc.get("page_images") or []:
        if Path(img).name == f"{doc_id}__p{pno:02d}.png" and Path(img).is_file():
            return img
    out = state_dir / "ref_pages" / f"{doc_id}__p{pno:02d}_z{str(zoom).replace('.', '_')}.png"
    return _render_page_png(doc["pdf_path"], pno, out, zoom=zoom)
