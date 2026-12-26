"""Content-addressed PDF page cache and paper-scoped FTS5 evidence retrieval."""

from __future__ import annotations
from concurrent.futures import ProcessPoolExecutor
from contextlib import closing, nullcontext
from hashlib import sha256
import json
import multiprocessing
from pathlib import Path
import re
import sqlite3
from chemex.tools.util import sha256_file, write_json_atomic


def _pdf():
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    return pymupdf


def _digest(value):
    return sha256(json.dumps(value, ensure_ascii=True, sort_keys=True).encode()).hexdigest()


def _page_cache(args):
    root, doc, ocr, profile = args
    if sha256_file(doc["pdf_path"]) != doc["sha256"]:
        raise ValueError("DOCUMENT_CHANGED")
    # SI and main papers can share identical bytes, but only main papers have OCR enabled.
    key = _digest((doc["sha256"], profile, doc["doc_type"]))
    path = Path(root) / "pages" / f"{key}.json"
    if path.is_file():
        try:
            raw = json.loads(path.read_text("utf8"))
            if (
                raw["key"] == key
                and raw["digest"] == _digest(raw["pages"])
                and len(raw["pages"]) == doc["page_count"]
            ):
                return raw["pages"], True
        except (ValueError, KeyError, OSError, TypeError):
            pass
    pages = []
    with _pdf().open(doc["pdf_path"]) as pdf:
        for p in pdf:
            text = p.get_text()
            method = "pdf"
            if len(re.findall("[a-zA-Z]", text)) < 160 and ocr and doc["doc_type"] == "main":
                try:
                    layer = p.get_textpage_ocr(full=True, dpi=190, tessdata=str(ocr))
                    candidate = p.get_text(textpage=layer)
                    if len(candidate.strip()) > len(text.strip()):
                        text, method = candidate, "ocr"
                except RuntimeError:
                    method = "ocr_failed"
            pages.append(
                [
                    p.number + 1,
                    method,
                    " ".join(text.replace("\x00", " ").split()),
                    [0, 0, float(p.rect.width), float(p.rect.height)],
                ]
            )
    if len(pages) != doc["page_count"] or sha256_file(doc["pdf_path"]) != doc["sha256"]:
        raise ValueError("DOCUMENT_CHANGED")
    write_json_atomic(path, dict(key=key, pages=pages, digest=_digest(pages)))
    return pages, False


def build(root, documents, workers=6, tessdata=None):
    """One writer and a bounded number of independent native PDF processes."""
    root = Path(root)
    (root / "pages").mkdir(exist_ok=True, parents=True)
    profile = [
        "page-v3",
        _pdf().VersionBind,
        sha256_file(Path(tessdata) / "eng.traineddata") if tessdata else None,
    ]
    documents = list(documents)
    jobs = [(str(root), doc, tessdata, profile) for paper, doc in documents]
    stats = dict(documents=len(jobs), pages=0, ocr=0, thin=0, hits=0)
    with (
        closing(sqlite3.connect(root / "pages.sqlite3")) as conn,
        conn,
        (ProcessPoolExecutor(
            max_workers=workers, mp_context=multiprocessing.get_context("spawn")
        ) if workers > 1 else nullcontext()) as pool,
    ):
        conn.execute(
            "CREATE VIRTUAL TABLE IF NOT EXISTS pages USING fts5(paper UNINDEXED,doc UNINDEXED,digest UNINDEXED,page UNINDEXED,mode UNINDEXED,box UNINDEXED,body)"
        )
        conn.execute("DELETE FROM pages")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS locations(paper TEXT PRIMARY KEY,lo INTEGER,hi INTEGER)"
        )
        conn.execute("DELETE FROM locations")
        results = (pool.map if pool else map)(_page_cache, jobs)
        for (paper, doc), (rows, hit) in zip(documents, results, strict=True):
            stats["hits"] += hit
            stats["pages"] += len(rows)
            stats["thin"] += sum(len(r[2]) < 120 for r in rows)
            stats["ocr"] += sum(r[1] == "ocr" for r in rows)
            conn.executemany(
                "INSERT INTO pages VALUES(?,?,?,?,?,?,?)",
                [(paper, doc["doc_id"], doc["sha256"], p, m, json.dumps(b), t) for p, m, t, b in rows],
            )
        conn.execute(
            "INSERT INTO locations SELECT paper,min(rowid),max(rowid) FROM pages GROUP BY paper"
        )
    return stats


def lookup(root, paper, terms=None, limit=10):
    with closing(
        sqlite3.connect((Path(root) / "pages.sqlite3").resolve().as_uri() + "?mode=ro", uri=True)
    ) as c:
        c.row_factory = sqlite3.Row
        bounds = c.execute("SELECT lo,hi FROM locations WHERE paper=?", (paper,)).fetchone()
        if not bounds:
            return []
        lo, hi = bounds
        if terms is None:
            rows = c.execute(
                "SELECT * FROM pages WHERE rowid BETWEEN ? AND ? AND paper=? ORDER BY doc,cast(page AS integer)",
                (lo, hi, paper),
            )
        else:
            tokens = re.findall(r"[\w]+", terms)
            if not tokens:
                return []
            query = " AND ".join('"' + t + '"' for t in tokens[:20])
            rows = c.execute(
                "SELECT *,snippet(pages,6,'[',']','...',28) AS excerpt FROM pages WHERE pages MATCH ? AND rowid BETWEEN ? AND ? AND paper=? ORDER BY rank LIMIT ?",
                (query, lo, hi, paper, min(max(1, limit), 100)),
            )
        return [dict(r) for r in rows]


def main():
    import argparse

    p = argparse.ArgumentParser()
    p.add_argument("root")
    p.add_argument("paper")
    p.add_argument("terms")
    for row in lookup(**vars(p.parse_args())):
        row.pop("body")
        print(json.dumps(row, ensure_ascii=False))


if __name__ == "__main__":
    main()
