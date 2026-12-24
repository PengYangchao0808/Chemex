"""Re-materialize Docling assets/layout from already-saved docling_document.json (no Docling rerun).

Used after adapter logic changes (reading-order layout, caption/footnote linking,
compound slicing).  Keeps the content-addressed parse key stable and refreshes the
complete.json hashes so cache hit validation remains green.
"""
from __future__ import annotations
import argparse, hashlib, json, sys, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
from chemex.parsers.docling_adapter import build_document_assets  # noqa: E402


def _sha(path: Path) -> str: return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=str(ROOT / "data" / "reactions"))
    ap.add_argument("--index", default=str(ROOT / "docs" / "reports" / "chemex_v2_phase1_20261218" / "docling_assets_index.json"))
    ap.add_argument("--doc-id", action="append", default=[])
    a = ap.parse_args(argv); data_dir = Path(a.data_dir).resolve(); ip = Path(a.index).resolve()
    idx = json.loads(ip.read_text(encoding="utf-8")); changed = []
    for rec in idx.get("documents", []):
        if not rec.get("ok"): continue
        if a.doc_id and rec["doc_id"] not in a.doc_id: continue
        out = Path(rec["parse_dir"]); asset_path = out / "document_assets.json"; doc_path = out / "docling_document.json"
        if not asset_path.is_file() or not doc_path.is_file(): continue
        old = json.loads(asset_path.read_text(encoding="utf-8")); doc = json.loads(doc_path.read_text(encoding="utf-8"))
        pdf = ((data_dir.parent.parent if data_dir.parts[-2:] == ("data", "reactions") else data_dir.parent) / rec["source_path"]).resolve()
        legacy = data_dir / "parsed_raw" / str(rec.get("old_parse_key") or "") / "legacy_docindex.json"
        # The old parse key is the production documents row in this workspace (build script does not change DB).
        if not legacy.is_file():
            import sqlite3
            con = sqlite3.connect("file:" + str(data_dir / "chemex.sqlite3") + "?mode=ro", uri=True)
            try: row = con.execute("SELECT parse_key FROM documents WHERE doc_id=?", (rec["doc_id"],)).fetchone()
            finally: con.close()
            if row and row[0]: legacy = data_dir / "parsed_raw" / str(row[0]) / "legacy_docindex.json"
        legacy_obj = json.loads(legacy.read_text(encoding="utf-8")) if legacy.is_file() else None
        assets = build_document_assets(doc, out, pdf_path=pdf, doc_id=rec["doc_id"], paper_id=rec.get("paper_id"),
                                       doc_type=rec.get("doc_type"), legacy_docindex=legacy_obj, source_pdf=rec.get("source_path"),
                                       created_at=old.get("created_at"))
        if old.get("docling_run") is not None:
            assets["docling_run"] = old["docling_run"]
            asset_path.write_text(json.dumps(assets, ensure_ascii=False, indent=1), encoding="utf-8")
        marker_path = out / "complete.json"
        marker = json.loads(marker_path.read_text(encoding="utf-8"))
        marker["content_sha256"] = _sha(out / "content.md"); marker["layout_sha256"] = _sha(out / "layout.json")
        marker_path.write_text(json.dumps(marker, ensure_ascii=False, sort_keys=True), encoding="utf-8")
        rec.update({"pages": assets.get("page_count"), "text_blocks": len(assets.get("blocks", [])), "tables": len(assets.get("tables", [])),
                    "schemes": len(assets.get("schemes", [])), "pictures": len(assets.get("pictures", [])),
                    "sections": len(assets.get("sections", [])), "si_compounds": len(assets.get("si_compounds", [])),
                    "coordinate_checks": assets.get("coordinate_checks"), "legacy_comparison": assets.get("legacy_comparison")})
        changed.append(rec["doc_id"]); print("rebuilt", rec["doc_id"], "blocks", len(assets.get("blocks", [])), "schemes", len(assets.get("schemes", [])), flush=True)
    idx["reprocessed_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()); idx["reprocessed_docs"] = changed
    ip.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    print("reprocessed", len(changed)); return 0


if __name__ == "__main__":
    raise SystemExit(main())