from __future__ import annotations
import json, os, re, shutil, tempfile, unicodedata, uuid
from pathlib import Path
from typing import Any, Callable
from chemex.tools import database as store
from chemex.tools.util import now_iso, sha256_file, sha256_text, write_json_atomic
# Changing parser behaviour that can change content/layout requires bumping this
# value (or PARSER_CONFIG). Kept unchanged by the refactor so existing caches stay valid.
PARSER_VERSION = "chemex-pymupdf-block-2"
PARSER_CONFIG = {"tools": ["text", "blocks", "embedded_images"], "sort": True}
PARSER_CONFIG_HASH = sha256_text(json.dumps(PARSER_CONFIG, sort_keys=True, separators=(",", ":")))
ParserFn = Callable[[Path, Path], None]
def parse_key(document_sha256: str, parser_version: str = PARSER_VERSION, config_hash: str = PARSER_CONFIG_HASH) -> str:
    return sha256_text(document_sha256 + parser_version + config_hash)
def _builtin_parse(pdf_path: Path, out_dir: Path) -> None:
    import pymupdf  # PyMuPDF (``fitz`` is the deprecated alias); lazy so cache hits avoid the import
    doc = pymupdf.open(str(pdf_path)); pages = []; md = [f"# {pdf_path.name}", ""]
    images_dir = out_dir / "images"; images_dir.mkdir(parents=True, exist_ok=True)
    for index, page in enumerate(doc, 1):
        blocks = []
        for item in page.get_text("blocks", sort=False):
            if len(item) < 7 or int(item[6]) != 0: continue
            text = str(item[4]).strip()
            if text: blocks.append({"bbox": [round(float(x), 3) for x in item[:4]], "text": text})
        text = page.get_text("text", sort=False).strip()
        pages.append({"page": index, "width": float(page.rect.width), "height": float(page.rect.height), "text": text, "blocks": blocks})
        md.extend([f"<!-- page {index} -->", "", text, ""])
        for image_index, info in enumerate(page.get_images(full=True), 1):
            try:
                image = doc.extract_image(info[0]); ext = image.get("ext", "png")
                if ext not in {"png", "jpeg", "jpg", "webp"}: ext = "png"
                (images_dir / f"p{index:04d}_{image_index:02d}.{ext}").write_bytes(image["image"])
            except Exception: continue  # a damaged embedded image must not erase page text
    doc.close()
    (out_dir / "content.md").write_text("\n".join(md).rstrip() + "\n", encoding="utf-8")
    (out_dir / "layout.json").write_text(json.dumps({"schema": 1, "parser_version": PARSER_VERSION, "pages": pages}, ensure_ascii=False, sort_keys=True), encoding="utf-8")
def _valid_cache(parse_dir: Path, key: str, document_sha256: str, parser_version: str, config_hash: str) -> tuple[bool, dict[str, Any] | None, str]:
    try:
        marker = json.loads((parse_dir / "complete.json").read_text(encoding="utf-8"))
        expected = {"complete": True, "parse_key": key, "document_sha256": document_sha256,
                    "parser_version": parser_version, "parser_config_hash": config_hash}
        for field, value in expected.items():
            if marker.get(field) != value: return False, None, f"marker mismatch: {field}"
        content = parse_dir / "content.md"; layout = parse_dir / "layout.json"
        if not content.is_file() or not layout.is_file() or not (parse_dir / "images").is_dir(): return False, None, "missing cached artifact"
        if sha256_file(content) != marker.get("content_sha256"): return False, None, "content hash mismatch"
        if sha256_file(layout) != marker.get("layout_sha256"): return False, None, "layout hash mismatch"
        return True, marker, ""
    except Exception as exc:
        return False, None, f"unreadable cache: {exc}"
def parse_document(pdf_path: str | Path, data_dir: str | Path, *, parser: ParserFn | None = None,
                   parser_version: str = PARSER_VERSION, config_hash: str = PARSER_CONFIG_HASH, conn=None) -> dict[str, Any]:
    """Content-addressed parse cache; SQLite documents state is consulted first.
    SQLite complete rows are reused after re-checking file hashes; pending/error rows
    force a rebuild. Without a row, a valid filesystem cache is still reusable.
    Corrupt caches are quarantined and atomically replaced by a rebuilt sibling.
    """
    pdf_path = Path(pdf_path).resolve(); data_dir = Path(data_dir).resolve()
    if not pdf_path.is_file(): raise FileNotFoundError(pdf_path)
    document_sha = sha256_file(pdf_path); key = parse_key(document_sha, parser_version, config_hash)
    root = data_dir / "parsed_raw"; parse_dir = root / key
    owned = conn is None
    if owned: conn = store.connect(data_dir)
    try:
        record = conn.execute("SELECT parse_status FROM documents WHERE parse_key=? AND document_sha256=? LIMIT 1", (key, document_sha)).fetchone()
    finally:
        if owned: conn.close()
    db_status = str(record[0]) if record is not None else None
    recovered = False; corrupt_reason = ""; marker = None
    if db_status is not None and db_status != "complete": recovered = True; corrupt_reason = f"sqlite documents.parse_status={db_status}"
    elif parse_dir.exists() or db_status == "complete":
        valid, marker, reason = _valid_cache(parse_dir, key, document_sha, parser_version, config_hash)
        if valid and marker is not None:
            result = dict(marker); source = "sqlite" if db_status == "complete" else "filesystem"
            result.update({"parse_dir": str(parse_dir), "from_cache": True, "cache_source": source,
                           "cache_recovered": False, "corrupt_reason": "", "pdf_path": str(pdf_path)}); return result
        recovered = True; corrupt_reason = reason
    root.mkdir(parents=True, exist_ok=True); tmp = Path(tempfile.mkdtemp(prefix=f".parse-{key[:12]}-", dir=str(root)))
    try:
        (tmp / "images").mkdir(exist_ok=True); (parser or _builtin_parse)(pdf_path, tmp)
        content = tmp / "content.md"; layout = tmp / "layout.json"
        if not content.is_file() or not layout.is_file(): raise ValueError("parser did not produce content.md and layout.json")
        try: page_count = len(json.loads(layout.read_text(encoding="utf-8")).get("pages", []))
        except Exception: page_count = 0
        marker = {"schema": 1, "complete": True, "parse_key": key, "document_sha256": document_sha,
                  "parser_version": parser_version, "parser_config_hash": config_hash,
                  "content_sha256": sha256_file(content), "layout_sha256": sha256_file(layout),
                  "page_count": page_count, "created_at": now_iso(), "source_name": pdf_path.name}
        write_json_atomic(tmp / "complete.json", marker)
        if parse_dir.exists():
            quarantine = root / "corrupt" / f"{key}-{uuid.uuid4().hex[:8]}"; quarantine.parent.mkdir(parents=True, exist_ok=True)
            try: os.replace(parse_dir, quarantine)
            except OSError: shutil.rmtree(parse_dir)
        os.replace(tmp, parse_dir)
    except Exception:
        shutil.rmtree(tmp, ignore_errors=True); raise
    result = dict(marker)
    result.update({"parse_dir": str(parse_dir), "from_cache": False, "cache_source": "rebuilt",
                   "cache_recovered": recovered, "corrupt_reason": corrupt_reason, "pdf_path": str(pdf_path)}); return result
def load_layout(parse_dir: str | Path) -> dict[str, Any]:
    return json.loads((Path(parse_dir) / "layout.json").read_text(encoding="utf-8"))
def _normalise_with_blocks(text: str) -> tuple[str, list[int]]:
    """NFKC + whitespace-collapse with a char-to-offset map for block lookup."""
    out: list[str] = []; mapping: list[int] = []
    for i, ch in enumerate(text):
        for nch in unicodedata.normalize("NFKC", ch):
            if nch.isspace():
                if out and out[-1] == " ": continue
                out.append(" "); mapping.append(i)
            elif nch not in {"\u200b", "\ufeff", "\u00ad"}: out.append(nch); mapping.append(i)
    while out and out[-1] == " ": out.pop(); mapping.pop()
    return "".join(out), mapping
def _normalise_query(text: str) -> str:
    value = re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text))
    return value.replace("\u200b", "").replace("\ufeff", "").replace("\u00ad", "").strip()
def locate_quote(layout: dict[str, Any], quote: str, page: int | None = None) -> dict[str, Any] | None:
    """Find a quote in parsed page blocks; return physical page, bbox and exact text."""
    query = _normalise_query(quote)
    if not query: return None
    for page_obj in layout.get("pages", []):
        if page is not None and int(page_obj.get("page", 0)) != int(page): continue
        blocks = page_obj.get("blocks", [])
        if not blocks: continue
        parts: list[str] = []; owner: list[int] = []
        for bi, block in enumerate(blocks):
            txt = str(block.get("text", "")); parts.append(txt); owner.extend([bi] * len(txt)); parts.append("\n"); owner.append(bi)
        norm, mapping = _normalise_with_blocks("".join(parts)); pos = norm.find(query)
        if pos >= 0: begin_orig, end_orig = mapping[pos], mapping[min(pos + len(query) - 1, len(mapping) - 1)]
        else:
            # A whitespace-insensitive second pass handles PDF line-wrap hyphenation.
            compact_chars = [ch for ch in norm if not ch.isspace()]
            compact_map = [mapping[i] for i, ch in enumerate(norm) if not ch.isspace()]
            compact_query = re.sub(r"\s+", "", query); cpos = "".join(compact_chars).find(compact_query)
            if cpos < 0: continue
            begin_orig = compact_map[cpos]; end_orig = compact_map[min(cpos + len(compact_query) - 1, len(compact_map) - 1)]
        hit_blocks = sorted({owner[i] for i in range(begin_orig, end_orig + 1) if 0 <= i < len(owner)})
        if not hit_blocks: continue
        boxes = [blocks[bi]["bbox"] for bi in hit_blocks if bi < len(blocks)]
        bbox = [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]
        return {"physical_page": int(page_obj["page"]), "bbox": [round(v, 3) for v in bbox], "source_text": quote}
    return None
def crop_region(pdf_path: str | Path, page_number: int, bbox: list[float], out_path: str | Path,
                *, padding: float = 5.0, zoom: float = 2.0) -> str:
    import pymupdf
    out = Path(out_path); out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists(): return str(out)
    doc = pymupdf.open(str(pdf_path))
    try:
        page = doc[int(page_number) - 1]; rect = pymupdf.Rect(bbox)
        rect.x0 -= padding; rect.y0 -= padding; rect.x1 += padding; rect.y1 += padding; rect &= page.rect
        if rect.is_empty or rect.width <= 0 or rect.height <= 0: raise ValueError(f"empty crop bbox on page {page_number}: {bbox}")
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect, alpha=False)
        tmp = out.with_name(out.stem + f".{uuid.uuid4().hex[:8]}.tmp.png"); pix.save(str(tmp)); os.replace(tmp, out)
    finally: doc.close()
    return str(out)
