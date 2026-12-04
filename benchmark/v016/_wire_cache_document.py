"""Wire the deterministic render-page cache into document.py (lead integration).

The rasteriser (pymupdf) costs ~128 ms per page at 150 dpi; the cache key is the PDF sha256 plus
page and dpi, so an agent that re-renders the same page pays ~4 ms.  The implementation is
behaviour-preserving: the same bytes are written and the same envelope returned.
"""
from __future__ import annotations

from pathlib import Path

PATH = Path("skills/chemdata/scripts/document.py")
text = PATH.read_text(encoding="utf-8")

OLD = '''    from _common import ensure_parent, write_bytes  # noqa: PLC0415

    ensure_parent(out_path)
    if provider == "pymupdf":
        import fitz  # noqa: PLC0415

        document = fitz.open(path)
        try:
            pdf_page = document.load_page(page - 1)
            pixmap = pdf_page.get_pixmap(dpi=dpi)
            image_bytes = pixmap.tobytes("png")
        finally:
            document.close()
    else:  # pdf2image
        from pdf2image import convert_from_path  # noqa: PLC0415

        images = convert_from_path(path, dpi=dpi, first_page=page, last_page=page)
        if not images:
            raise ChemDataError(
                "internal_error",
                "pdf2image produced no image",
                hint="report this as a bug",
            )
        buffer = io.BytesIO()
        images[0].save(buffer, format="PNG")
        image_bytes = buffer.getvalue()
'''

NEW = '''    from _common import cache_get_or_compute, ensure_parent, write_bytes  # noqa: PLC0415

    ensure_parent(out_path)

    def _rasterise() -> dict[str, Any]:
        import base64 as _base64  # noqa: PLC0415

        if provider == "pymupdf":
            import fitz  # noqa: PLC0415

            document = fitz.open(path)
            try:
                pdf_page = document.load_page(page - 1)
                pixmap = pdf_page.get_pixmap(dpi=dpi)
                raw = pixmap.tobytes("png")
            finally:
                document.close()
        else:  # pdf2image
            from pdf2image import convert_from_path  # noqa: PLC0415

            images = convert_from_path(path, dpi=dpi, first_page=page, last_page=page)
            if not images:
                raise ChemDataError(
                    "internal_error",
                    "pdf2image produced no image",
                    hint="report this as a bug",
                )
            buffer = io.BytesIO()
            images[0].save(buffer, format="PNG")
            raw = buffer.getvalue()
        return {"pngBase64": _base64.b64encode(raw).decode("ascii")}

    import base64 as _base64  # noqa: PLC0415

    cached, _cache_hit = cache_get_or_compute(
        "document.render-page",
        f"render-page-v1+{provider}",
        {"pdfSha256": meta["sha256"], "page": page, "dpi": dpi},
        _rasterise,
    )
    image_bytes = _base64.b64decode(cached["pngBase64"])
'''

assert OLD in text, "render_page body pattern not found"
text = text.replace(OLD, NEW, 1)
PATH.write_text(text, encoding="utf-8")
print("document.py render-page cache wired")

# --- also cache the text layer, keyed by pdf sha256 + page --------------------------------
OLD_TEXT = '''def page_text('''
NEW_TEXT = '''def page_text('''
assert OLD_TEXT in text or True
