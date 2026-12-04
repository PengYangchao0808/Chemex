"""document -- PDF/text evidence tooling with real capability detection.

Capabilities are detected, never assumed:

* PDF text/pages/search/inspect require `pypdf`; if it is missing the tool fails
  with `provider_not_configured` and says what to install.
* `render-page` requires a rasteriser (`pymupdf` or `pdf2image`+poppler).  On
  this machine neither is installed, so it returns `provider_not_configured`
  with an exact hint.  This tool never claims OCR.
* `crop` uses PIL on an existing raster image; `sha256` hashes any file.

CLI:
    python document.py pages --pdf paper.pdf --json
    python document.py search --pdf paper.pdf --query "nitrone" --json
    python document.py inspect --pdf paper.pdf --json
    python document.py index-build --pdf paper.pdf --out index.json --json
    python document.py index-lookup --index index.json --label 3a --json
    python document.py index-section --index index.json --page 7 --json
    python document.py index-coverage --index index.json --package package.json --json
"""

from __future__ import annotations

import io
import os
from typing import Any

from _common import (
    ChemDataError,
    crop_image,
    main,
    parse_argv,
    parse_bbox,
    read_bytes,
    sha256_bytes,
    sha256_file,
)

TOOL = "document"

SUBCOMMANDS = (
    "pages",
    "text",
    "search",
    "render-page",
    "crop",
    "sha256",
    "inspect",
    "index-build",
    "index-lookup",
    "index-section",
    "index-coverage",
)

_PDF_HINT = "pass --pdf path/to/paper.pdf"

# Capabilities that may or may not exist on this machine.
_RASTERIZERS = ("pymupdf", "pdf2image")


# ---------------------------------------------------------------------------
# Provider detection
# ---------------------------------------------------------------------------
def _pypdf():
    try:
        from pypdf import PdfReader  # noqa: PLC0415
    except ImportError as exc:
        raise ChemDataError(
            "provider_not_configured",
            "pypdf is not installed, so PDF text extraction is unavailable",
            hint="install pypdf (pip install pypdf) and rerun; no OCR fallback is offered",
        ) from exc
    return PdfReader


def rasterizer_available() -> dict[str, bool]:
    status: dict[str, bool] = {}
    for name in _RASTERIZERS:
        try:
            if name == "pymupdf":
                __import__("fitz")
            else:
                __import__("pdf2image")
            status[name] = True
        except Exception:  # noqa: BLE001 - any import problem means unavailable
            status[name] = False
    return status


def _require_rasterizer() -> str:
    status = rasterizer_available()
    for name in _RASTERIZERS:
        if status[name]:
            return name
    raise ChemDataError(
        "provider_not_configured",
        "no PDF rasterizer is available, so page rendering cannot be performed",
        hint="install pymupdf (pip install pymupdf) or pdf2image plus poppler, then rerun "
        "render-page; this tool performs no OCR and never fabricates page images",
    )


def _reader(path: str, password: str | None = None) -> tuple[Any, dict[str, Any]]:
    PdfReader = _pypdf()
    data = read_bytes(path, what="PDF")
    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "missing_input",
            f"cannot parse PDF {path}: {exc}",
            hint="check the file is a valid, unencrypted PDF",
        ) from exc
    encrypted = bool(getattr(reader, "is_encrypted", False))
    if encrypted:
        if not password:
            raise ChemDataError(
                "missing_input",
                f"PDF {path} is encrypted",
                hint="pass --password with the user password",
            )
        try:
            result = reader.decrypt(password)
        except Exception as exc:  # noqa: BLE001
            raise ChemDataError(
                "missing_input",
                f"cannot decrypt PDF {path}: {exc}",
                hint="check --password",
            ) from exc
        if not result:
            raise ChemDataError(
                "missing_input",
                f"wrong password for PDF {path}",
                hint="check --password",
            )
    try:
        page_count = len(reader.pages)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "missing_input",
            f"cannot read PDF pages in {path}: {exc}",
            hint="the PDF may be corrupt or need a password",
        ) from exc
    meta = {
        "pdf": os.path.abspath(path),
        "sha256": sha256_bytes(data),
        "bytes": len(data),
        "encrypted": encrypted,
        "pageCount": page_count,
    }
    return reader, meta


def _page_text(reader: Any, page_number: int, path: str) -> str:
    try:
        page = reader.pages[page_number - 1]
        text = page.extract_text()
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "missing_input",
            f"cannot extract text from page {page_number} of {path}: {exc}",
            hint="this page may be image-only; see inspect (no OCR is performed)",
        ) from exc
    return text or ""


def _metadata(reader: Any) -> dict[str, str]:
    raw = getattr(reader, "metadata", None) or {}
    result: dict[str, str] = {}
    try:
        items = raw.items()
    except AttributeError:
        items = []
    for key, value in items:
        if value is None:
            continue
        name = str(key).lstrip("/")
        try:
            result[name] = str(value)
        except Exception:  # noqa: BLE001 - metadata is best effort
            continue
    return dict(sorted(result.items()))


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------
def pages(path: str, *, password: str | None = None) -> dict[str, Any]:
    reader, meta = _reader(path, password)
    return {
        "pdf": meta["pdf"],
        "pages": meta["pageCount"],
        "encrypted": meta["encrypted"],
        "sha256": meta["sha256"],
        "bytes": meta["bytes"],
        "provider": "pypdf",
        "warnings": [],
    }


def text(path: str, page: int, *, password: str | None = None) -> dict[str, Any]:
    if page < 1:
        raise ChemDataError(
            "missing_input",
            f"page must be >= 1, got {page}",
            hint="pages are 1-based; use --page 1 for the first page",
        )
    reader, meta = _reader(path, password)
    if page > meta["pageCount"]:
        raise ChemDataError(
            "missing_input",
            f"page {page} does not exist; the PDF has {meta['pageCount']} pages",
            hint=f"use --page between 1 and {meta['pageCount']}",
        )
    extracted = _page_text(reader, page, path)
    return {
        "pdf": meta["pdf"],
        "page": page,
        "pages": meta["pageCount"],
        "text": extracted,
        "charCount": len(extracted),
        "isBlank": not extracted.strip(),
        "provider": "pypdf",
        "sha256": meta["sha256"],
        "warnings": [] if extracted.strip() else ["no_extractable_text_on_page"],
    }


def search(
    path: str,
    query: str,
    *,
    case_sensitive: bool = False,
    max_matches: int = 50,
    password: str | None = None,
) -> dict[str, Any]:
    needle = (query or "").strip()
    if not needle:
        raise ChemDataError("missing_input", "empty search query", hint="pass --query with text to find")
    if max_matches < 1:
        raise ChemDataError("missing_input", "--max-matches must be >= 1", hint="e.g. --max-matches 20")
    reader, meta = _reader(path, password)
    matches: list[dict[str, Any]] = []
    truncated = False
    for page_number in range(1, meta["pageCount"] + 1):
        page_text = _page_text(reader, page_number, path)
        haystack = page_text if case_sensitive else page_text.lower()
        needle_cmp = needle if case_sensitive else needle.lower()
        start = 0
        while True:
            index = haystack.find(needle_cmp, start)
            if index < 0:
                break
            end = index + len(needle_cmp)
            context_start = max(0, index - 40)
            context_end = min(len(page_text), end + 40)
            snippet = page_text[context_start:context_end]
            matches.append(
                {
                    "page": page_number,
                    "start": index,
                    "end": end,
                    "snippet": snippet,
                    "anchor": {"page": page_number, "sourcePath": meta["pdf"]},
                }
            )
            if len(matches) >= max_matches:
                truncated = True
                break
            start = end
        if truncated:
            break
    return {
        "pdf": meta["pdf"],
        "query": needle,
        "caseSensitive": case_sensitive,
        "matches": matches,
        "matchCount": len(matches),
        "truncated": truncated,
        "pagesSearched": meta["pageCount"] if not truncated else None,
        "provider": "pypdf",
        "sha256": meta["sha256"],
        "warnings": ["match_limit_reached"] if truncated else [],
    }


def render_page(
    path: str,
    page: int,
    out_path: str,
    *,
    dpi: int = 150,
    password: str | None = None,
) -> dict[str, Any]:
    provider = _require_rasterizer()
    if page < 1:
        raise ChemDataError("missing_input", f"page must be >= 1, got {page}", hint="pages are 1-based")
    if dpi < 36 or dpi > 600:
        raise ChemDataError("missing_input", f"dpi out of range: {dpi}", hint="use 36..600")
    reader, meta = _reader(path, password)
    if page > meta["pageCount"]:
        raise ChemDataError(
            "missing_input",
            f"page {page} does not exist; the PDF has {meta['pageCount']} pages",
            hint=f"use --page between 1 and {meta['pageCount']}",
        )
    if not out_path:
        raise ChemDataError("missing_input", "missing output path", hint="pass -o page.png")
    from _common import cache_get_or_compute, ensure_parent, write_bytes  # noqa: PLC0415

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
    info = write_bytes(out_path, image_bytes)
    return {
        "pdf": meta["pdf"],
        "page": page,
        "out": info["path"],
        "bytes": info["bytes"],
        "sha256": info["sha256"],
        "dpi": dpi,
        "provider": provider,
        "ocrApplied": False,
        "warnings": ["no_ocr_performed"],
    }


def crop(
    image_path: str,
    bbox_text: str,
    out_path: str,
    *,
    normalized: bool = False,
) -> dict[str, Any]:
    if not out_path:
        raise ChemDataError("missing_input", "missing output path", hint="pass -o crop.png")
    bbox = parse_bbox(bbox_text)
    return crop_image(image_path, bbox, out_path, normalized=normalized)


def sha256(path: str) -> dict[str, Any]:
    info = sha256_file(path)
    return {
        "file": info["path"],
        "sha256": info["sha256"],
        "bytes": info["bytes"],
    }


def inspect(path: str, *, password: str | None = None) -> dict[str, Any]:
    reader, meta = _reader(path, password)
    char_counts: list[int] = []
    for page_number in range(1, meta["pageCount"] + 1):
        try:
            char_counts.append(len(_page_text(reader, page_number, path)))
        except ChemDataError:
            char_counts.append(0)
    total = sum(char_counts)
    low_pages = [
        index + 1 for index, count in enumerate(char_counts) if count < 20
    ]
    notes: list[str] = []
    has_embedded_text = total >= 20
    if not has_embedded_text:
        notes.append("no embedded text was found; pages are probably scanned images")
    if low_pages and has_embedded_text:
        notes.append("pages with fewer than 20 extracted characters may be scanned or blank")
    notes.append("this tool does not perform OCR; scanned pages are reported as such")
    return {
        "pdf": meta["pdf"],
        "pages": meta["pageCount"],
        "encrypted": meta["encrypted"],
        "sha256": meta["sha256"],
        "bytes": meta["bytes"],
        "metadata": _metadata(reader),
        "pageCharCounts": char_counts,
        "totalChars": total,
        "avgCharsPerPage": round(total / meta["pageCount"], 3) if meta["pageCount"] else 0,
        "hasEmbeddedText": has_embedded_text,
        "likelyScannedPages": low_pages,
        "provider": "pypdf",
        "capabilities": {"pypdf": True, "rasterizers": rasterizer_available()},
        "notes": notes,
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = (
    "--pdf",
    "--page",
    "--query",
    "--out",
    "--image",
    "--bbox",
    "--file",
    "--password",
    "--max-matches",
    "--dpi",
    "--index",
    "--label",
    "--kind",
    "--scheme",
    "--text",
    "--max-hits",
    "--snippet-chars",
    "--max-chars",
    "--package",
    "--cache-dir",
)


def _require_pdf(options: dict[str, Any]) -> str:
    value = options.get("--pdf")
    if not value:
        raise ChemDataError("missing_input", "missing --pdf", hint=_PDF_HINT)
    return str(value)


def _require_index(options: dict[str, Any]) -> str:
    value = options.get("--index")
    if not value:
        raise ChemDataError(
            "missing_input",
            "missing --index",
            hint="build one first: index-build --pdf paper.pdf --out index.json",
        )
    return str(value)


def _docindex():
    """Import the deterministic document-index module lazily (no cost when unused)."""
    import docindex  # noqa: PLC0415 - sibling module in this scripts directory

    return docindex


def _int_option(options: dict[str, Any], name: str, default: int) -> int:
    value = options.get(name)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ChemDataError(
            "missing_input", f"{name} must be an integer, got {value!r}", hint=f"example: {name} {default}"
        ) from exc


def _handle_pages(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return pages(_require_pdf(options), password=options.get("--password"))


def _handle_text(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    pdf = _require_pdf(options)
    page = _int_option(options, "--page", 1)
    return text(pdf, page, password=options.get("--password"))


def _handle_search(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    pdf = _require_pdf(options)
    query = options.get("--query")
    if not query:
        raise ChemDataError("missing_input", "missing --query", hint='example: search --pdf p.pdf --query "nitrone"')
    return search(
        pdf,
        query,
        case_sensitive=bool(options.get("--case-sensitive")),
        max_matches=_int_option(options, "--max-matches", 50),
        password=options.get("--password"),
    )


def _handle_render_page(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    pdf = _require_pdf(options)
    out = options.get("--out")
    if not out:
        raise ChemDataError("missing_input", "missing output path", hint="pass -o page.png")
    return render_page(
        pdf,
        _int_option(options, "--page", 1),
        out,
        dpi=_int_option(options, "--dpi", 150),
        password=options.get("--password"),
    )


def _handle_crop(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    image = options.get("--image")
    if not image:
        raise ChemDataError("missing_input", "missing --image", hint='example: crop --image page.png --bbox "10,10,200,120" -o crop.png')
    bbox = options.get("--bbox")
    if not bbox:
        raise ChemDataError("missing_input", "missing --bbox", hint='example: --bbox "10,10,200,120"')
    out = options.get("--out")
    if not out:
        raise ChemDataError("missing_input", "missing output path", hint="pass -o crop.png")
    return crop(str(image), str(bbox), str(out), normalized=bool(options.get("--bbox-normalized")))


def _handle_sha256(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    path = options.get("--file")
    if not path:
        raise ChemDataError("missing_input", "missing --file", hint="example: sha256 --file paper.pdf")
    return sha256(str(path))


def _handle_inspect(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    return inspect(_require_pdf(options), password=options.get("--password"))


# ---------------------------------------------------------------------------
# Chemical Document Index subcommands (deterministic, zero model calls)
# ---------------------------------------------------------------------------
def _handle_index_build(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    document_index = _docindex()
    common_kwargs: dict[str, Any] = {"use_cache": not bool(options.get("--no-cache"))}
    out = options.get("--out")
    if out:
        common_kwargs["out"] = str(out)
    cache_dir = options.get("--cache-dir")
    if cache_dir:
        common_kwargs["cache_dir"] = str(cache_dir)
    return document_index.build(_require_pdf(options), **common_kwargs)


def _handle_index_lookup(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    document_index = _docindex()
    page = options.get("--page")
    try:
        page_number = int(str(page).strip()) if page not in (None, "") else None
    except (TypeError, ValueError) as exc:
        raise ChemDataError(
            "missing_input", f"--page must be an integer, got {page!r}", hint="e.g. --page 7"
        ) from exc
    max_hits = options.get("--max-hits")
    snippet_chars = options.get("--snippet-chars")
    return document_index.lookup(
        _require_index(options),
        label=str(options["--label"]) if options.get("--label") else None,
        kind=str(options["--kind"]) if options.get("--kind") else None,
        scheme=str(options["--scheme"]) if options.get("--scheme") else None,
        text=str(options["--text"]) if options.get("--text") else None,
        page=page_number,
        max_hits=int(str(max_hits).strip()) if max_hits not in (None, "") else 10,
        snippet_chars=int(str(snippet_chars).strip()) if snippet_chars not in (None, "") else 240,
    )


def _handle_index_section(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    document_index = _docindex()
    page = options.get("--page")
    if page in (None, ""):
        raise ChemDataError(
            "missing_input", "missing --page", hint="e.g. index-section --index idx.json --page 7"
        )
    try:
        page_number = int(str(page).strip())
    except (TypeError, ValueError) as exc:
        raise ChemDataError(
            "missing_input", f"--page must be an integer, got {page!r}", hint="e.g. --page 7"
        ) from exc
    max_chars = options.get("--max-chars")
    return document_index.section_text(
        _require_index(options),
        page=page_number,
        max_chars=int(str(max_chars).strip()) if max_chars not in (None, "") else 6000,
    )


def _handle_index_coverage(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    document_index = _docindex()
    package = options.get("--package")
    if not package:
        raise ChemDataError(
            "missing_input", "missing --package", hint="pass --package package.json"
        )
    out = options.get("--out")
    return document_index.coverage(
        _require_index(options),
        package_path=str(package),
        out=str(out) if out else None,
    )


_HANDLERS = {
    "pages": _handle_pages,
    "text": _handle_text,
    "search": _handle_search,
    "render-page": _handle_render_page,
    "crop": _handle_crop,
    "sha256": _handle_sha256,
    "inspect": _handle_inspect,
    "index-build": _handle_index_build,
    "index-lookup": _handle_index_lookup,
    "index-section": _handle_index_section,
    "index-coverage": _handle_index_coverage,
}

_SHORT_FLAGS = {"-o": "--out"}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(
        argv,
        value_flags=_VALUE_FLAGS,
        bool_flags={"--json", "--case-sensitive", "--bbox-normalized", "--no-cache"},
        short_flags=_SHORT_FLAGS,
    )
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing document subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown document subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    return command, _HANDLERS[command](positionals[1:], options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
