"""Build Docling DocumentAssets for every document registered in ChemEx (read-only DB).

Usage (single .venv interpreter; Docling runs in-process by default):
  python code/chemex/scripts/build_docling_assets.py --data-dir data/reactions \
      --index docs/reports/chemex_v2_phase1_20261218/docling_assets_index.json --workers 4 --threads 8

No SQLite row or reaction is modified.  Only content-addressed parse cache entries
under parsed_raw/<docling_parse_key>/ are written.
"""
from __future__ import annotations
import argparse, json, sys, time, traceback
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
from chemex import cache, store  # noqa: E402
from chemex.parsers import docling_adapter as da  # noqa: E402


def _one(job: dict) -> dict:
    data_dir = Path(job["data_dir"]); pdf = Path(job["pdf_path"]); t0 = time.perf_counter()
    try:
        fn = da.make_docling_parser(doc_id=job["doc_id"], paper_id=job["paper_id"], doc_type=job["doc_type"],
                                    legacy_docindex_path=job.get("legacy_docindex_path"), threads=job.get("threads"))
        meta = cache.parse_document(pdf, data_dir, parser=fn, parser_version=da.DOCLING_PARSER_VERSION,
                                    config_hash=da.DOCLING_PARSER_CONFIG_HASH)
        assets_path = Path(meta["parse_dir"]) / "document_assets.json"
        a = json.loads(assets_path.read_text(encoding="utf-8"))
        return {"doc_id": job["doc_id"], "paper_id": job["paper_id"], "doc_type": job["doc_type"],
                "source_path": job["source_path"], "pdf_path": str(pdf), "document_sha256": meta["document_sha256"],
                "parse_key": meta["parse_key"], "parse_dir": meta["parse_dir"], "parser_version": meta["parser_version"],
                "from_cache": meta.get("from_cache"), "pages": a.get("page_count"), "text_blocks": len(a.get("blocks", [])),
                "tables": len(a.get("tables", [])), "schemes": len(a.get("schemes", [])), "pictures": len(a.get("pictures", [])),
                "sections": len(a.get("sections", [])), "si_compounds": len(a.get("si_compounds", [])),
                "coordinate_checks": a.get("coordinate_checks"), "legacy_comparison": a.get("legacy_comparison"),
                "warnings": a.get("warnings") or [], "seconds": round(time.perf_counter() - t0, 2), "ok": True}
    except Exception as exc:
        return {"doc_id": job["doc_id"], "paper_id": job["paper_id"], "doc_type": job["doc_type"], "ok": False,
                "error": f"{type(exc).__name__}: {exc}", "traceback": traceback.format_exc()[-2500:],
                "seconds": round(time.perf_counter() - t0, 2)}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Build Docling DocumentAssets for ChemEx documents")
    ap.add_argument("--data-dir", default=str(ROOT / "data" / "reactions"))
    ap.add_argument("--index", default=str(ROOT / "docs" / "reports" / "chemex_v2_phase1_20261218" / "docling_assets_index.json"))
    ap.add_argument("--workers", type=int, default=4); ap.add_argument("--threads", type=int, default=8)
    ap.add_argument("--doc-id", action="append", default=[]); ap.add_argument("--paper-id", action="append", default=[])
    ap.add_argument("--only-missing", action="store_true"); ap.add_argument("--no-progress", action="store_true")
    a = ap.parse_args(argv); data_dir = Path(a.data_dir).resolve(); index_path = Path(a.index).resolve()
    conn = store.connect(data_dir)
    try: rows = store.get_documents(conn)
    finally: conn.close()
    jobs = []
    for d in rows:
        if a.doc_id and d["doc_id"] not in a.doc_id: continue
        if a.paper_id and d["paper_id"] not in a.paper_id: continue
        pdf = ((data_dir.parent.parent if data_dir.parts[-2:] == ("data", "reactions") else data_dir.parent) / d["source_path"]).resolve(); legacy = data_dir / "parsed_raw" / str(d.get("parse_key") or "") / "legacy_docindex.json"
        key = da.docling_parse_key(d["document_sha256"])
        if a.only_missing and (data_dir / "parsed_raw" / key / "document_assets.json").is_file(): continue
        jobs.append({"doc_id": d["doc_id"], "paper_id": d["paper_id"], "doc_type": d["doc_type"], "source_path": d["source_path"],
                     "pdf_path": str(pdf), "legacy_docindex_path": str(legacy) if legacy.is_file() else None,
                     "data_dir": str(data_dir), "threads": a.threads})
    started = time.time(); results = []
    if a.workers <= 1:
        for j in jobs:
            r = _one(j); results.append(r); print(json.dumps({k: r.get(k) for k in ("doc_id", "ok", "pages", "tables", "schemes", "seconds", "error")}, ensure_ascii=False), flush=True)
    else:
        with ProcessPoolExecutor(max_workers=a.workers) as ex:
            futs = {ex.submit(_one, j): j for j in jobs}
            for f in as_completed(futs):
                r = f.result(); results.append(r); print(json.dumps({k: r.get(k) for k in ("doc_id", "ok", "pages", "tables", "schemes", "seconds", "error")}, ensure_ascii=False), flush=True)
    results.sort(key=lambda r: (r.get("paper_id") or "", r.get("doc_type") or "", r.get("doc_id") or ""))
    out = {"schema": "chemex.docling-assets-index.v1", "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "data_dir": str(data_dir), "docling_version": da.DOCLING_VERSION, "parser_version": da.DOCLING_PARSER_VERSION,
           "config_hash": da.DOCLING_PARSER_CONFIG_HASH, "count": len(results), "ok": sum(1 for r in results if r.get("ok")),
           "failed": [r for r in results if not r.get("ok")], "elapsed_seconds": round(time.time() - started, 1),
           "papers": sorted({r.get("paper_id") for r in results if r.get("ok")}), "documents": results}
    index_path.parent.mkdir(parents=True, exist_ok=True); index_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("INDEX", index_path, "ok", out["ok"], "/", out["count"], "elapsed", out["elapsed_seconds"], flush=True)
    return 0 if out["ok"] == out["count"] and out["count"] > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
