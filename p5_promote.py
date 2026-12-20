"""Safely promote human-confirmed rows from an isolated P5 review DB into production.

This is the last-mile bridge for M4: a user must confirm rows in the loopback
review workbench first.  This module never confirms anything itself; it only
copies rows already marked human_confirmed by a trusted local review session.
It requires an explicit --apply, takes a SQLite backup first, copies referenced
documents/crops, preserves an audit row, and refuses revision conflicts unless
explicitly forced.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from . import store

WORKSPACE = Path(__file__).resolve().parent.parent


def _sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _ro(path: Path) -> sqlite3.Connection:
    con = sqlite3.connect("file:" + str(path) + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _db(data_dir: str | Path) -> Path:
    return Path(data_dir).resolve() / "chemex.sqlite3"


def plan_promotion(review_data_dir: str | Path, production_data_dir: str | Path) -> dict[str, Any]:
    review_data = Path(review_data_dir).resolve()
    prod_data = Path(production_data_dir).resolve()
    rdb = _db(review_data)
    pdb = _db(prod_data)
    if not rdb.is_file():
        raise FileNotFoundError(f"review DB not found: {rdb}")
    if not pdb.is_file():
        raise FileNotFoundError(f"production DB not found: {pdb}")
    rc = _ro(rdb)
    pc = _ro(pdb)
    try:
        rows = rc.execute("SELECT * FROM reactions WHERE review_status='human_confirmed' ORDER BY paper_id,reaction_id").fetchall()
        plan: list[dict[str, Any]] = []
        for r in rows:
            rid = str(r["reaction_id"])
            existing = pc.execute("SELECT reaction_id,revision,review_status FROM reactions WHERE reaction_id=?", (rid,)).fetchone()
            already = pc.execute("SELECT review_id FROM reviews WHERE reaction_id=? AND request_id=?", (rid, "p5-promote:" + rid)).fetchone()
            docs = rc.execute("SELECT * FROM documents WHERE paper_id=?", (r["paper_id"],)).fetchall()
            ev = rc.execute("SELECT COUNT(*) FROM evidence WHERE reaction_id=?", (rid,)).fetchone()[0]
            conflict = None
            if already is not None:
                conflict = "already_promoted"
            elif existing is not None:
                if existing["review_status"] == "human_confirmed":
                    conflict = "production_already_human_confirmed"
                elif int(existing["revision"] or 0) > int(r["revision"] or 0):
                    conflict = f"production_revision {existing['revision']} > review_revision {r['revision']}"
            plan.append({"reaction_id": rid, "paper_id": r["paper_id"], "review_revision": int(r["revision"] or 0),
                         "existing": bool(existing is not None), "existing_revision": int(existing["revision"]) if existing is not None else None,
                         "existing_status": existing["review_status"] if existing is not None else None,
                         "already_promoted": already is not None, "conflict": conflict,
                         "documents": [d["doc_id"] for d in docs], "evidence": int(ev)})
        return {"schema": "chemex.p5-promotion-plan.v1", "review_data_dir": str(review_data), "production_data_dir": str(prod_data),
                "confirmed": len(plan), "new_rows": sum(1 for x in plan if not x["existing"]),
                "update_rows": sum(1 for x in plan if x["existing"] and x["conflict"] is None),
                "conflicts": [x for x in plan if x["conflict"]], "rows": plan,
                "production_sha256": _sha(pdb)}
    finally:
        rc.close(); pc.close()


def _backup(prod_db: Path, backup_dir: Path | None) -> Path:
    bdir = (backup_dir or (prod_db.parent / "backups")).resolve()
    bdir.mkdir(parents=True, exist_ok=True)
    dest = bdir / ("chemex-before-p5-promotion-" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()) + ".sqlite3")
    src = sqlite3.connect("file:" + str(prod_db) + "?mode=ro", uri=True)
    dst = sqlite3.connect(str(dest))
    try:
        src.backup(dst)
    finally:
        dst.close(); src.close()
    return dest


def apply_promotion(review_data_dir: str | Path, production_data_dir: str | Path, *,
                    backup_dir: str | Path | None = None, allow_conflicts: bool = False) -> dict[str, Any]:
    """Copy human_confirmed rows to production.  Caller must have passed --apply."""
    review_data = Path(review_data_dir).resolve()
    prod_data = Path(production_data_dir).resolve()
    rdb = _db(review_data); pdb = _db(prod_data)
    plan = plan_promotion(review_data, prod_data)
    conflicts = [c for c in plan["rows"] if c["conflict"] and c["conflict"] != "already_promoted"]
    if conflicts and not allow_conflicts:
        raise RuntimeError("promotion conflicts: " + "; ".join(f"{c['reaction_id']}:{c['conflict']}" for c in conflicts))
    if plan["confirmed"] == 0:
        return {"schema": "chemex.p5-promotion-result.v1", "applied": 0, "skipped": 0, "conflicts": [],
                "note": "no human_confirmed rows in review DB", "production_sha256": plan["production_sha256"]}
    before = _sha(pdb)
    backup = _backup(pdb, Path(backup_dir) if backup_dir else None)
    rc = _ro(rdb)
    rc.row_factory = sqlite3.Row
    pc = sqlite3.connect(str(pdb))
    pc.row_factory = sqlite3.Row
    pc.execute("PRAGMA foreign_keys=ON")
    now = store.now_iso()
    applied = []; skipped = []; warnings = []
    try:
        for item in plan["rows"]:
            rid = item["reaction_id"]
            if item["conflict"] == "already_promoted":
                skipped.append({"reaction_id": rid, "reason": "already_promoted"}); continue
            if item["conflict"] and not allow_conflicts:
                skipped.append({"reaction_id": rid, "reason": item["conflict"]}); continue
            rrow = rc.execute("SELECT * FROM reactions WHERE reaction_id=?", (rid,)).fetchone()
            if rrow is None or rrow["review_status"] != "human_confirmed":
                skipped.append({"reaction_id": rid, "reason": "not_human_confirmed_at_apply_time"}); continue
            payload = rrow["reviewed_payload"] or rrow["machine_payload"]
            try:
                pj = json.loads(payload)
            except Exception:
                skipped.append({"reaction_id": rid, "reason": "invalid_reviewed_payload"}); continue
            # docs referenced by this paper (insert only when absent; never overwrite production docs).
            for d in rc.execute("SELECT * FROM documents WHERE paper_id=?", (rrow["paper_id"],)).fetchall():
                did = str(d["doc_id"])
                existing_doc = pc.execute("SELECT doc_id FROM documents WHERE doc_id=?", (did,)).fetchone()
                if existing_doc is None:
                    pc.execute("INSERT INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_key,parse_status,parser_version,error,parsed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (did, d["paper_id"], d["doi"], d["title"], d["doc_type"], d["source_path"], d["document_sha256"],
                                d["parse_key"], d["parse_status"], d["parser_version"], d["error"], d["parsed_at"], d["created_at"] or now))
            existing = pc.execute("SELECT revision,series_id FROM reactions WHERE reaction_id=?", (rid,)).fetchone()
            old_rev = int(existing["revision"]) if existing is not None else 0
            new_rev = (old_rev + 1) if existing is not None else max(1, int(rrow["revision"] or 1))
            # copy crop files from review data dir to production data dir (same relative path)
            for ev in rc.execute("SELECT * FROM evidence WHERE reaction_id=?", (rid,)).fetchall():
                if ev["crop_path"]:
                    rel = Path(str(ev["crop_path"]))
                    if not rel.is_absolute():
                        src = review_data / rel; dst = prod_data / rel
                        if src.is_file() and not dst.exists():
                            dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dst)
            doc_id = rrow["doc_id"]
            if doc_id and pc.execute("SELECT doc_id FROM documents WHERE doc_id=?", (doc_id,)).fetchone() is None:
                warnings.append({"reaction_id": rid, "warning": "doc_id missing after doc copy"})
                continue
            if existing is None:
                pc.execute("INSERT INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (rid, rrow["paper_id"], None, doc_id, rrow["machine_payload"], payload, "human_confirmed", new_rev,
                            rrow["outcome"], rrow["yield_value"], rrow["flags"], rrow["structure_hash"], now))
            else:
                pc.execute("UPDATE reactions SET paper_id=?,doc_id=?,machine_payload=?,reviewed_payload=?,review_status='human_confirmed',revision=?,outcome=?,yield_value=?,flags=?,structure_hash=?,updated_at=? WHERE reaction_id=?",
                           (rrow["paper_id"], doc_id, rrow["machine_payload"], payload, new_rev, rrow["outcome"], rrow["yield_value"], rrow["flags"], rrow["structure_hash"], now, rid))
            for ev in rc.execute("SELECT * FROM evidence WHERE reaction_id=?", (rid,)).fetchall():
                pc.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                           (rid, ev["doc_id"], ev["physical_page"], ev["bbox"], ev["evidence_type"], ev["source_text"], ev["crop_path"],
                            ev["field_path"], ev["quote_hash"], ev["created_at"] or now))
            latest = rc.execute("SELECT * FROM reviews WHERE reaction_id=? AND decision='confirm' ORDER BY review_id DESC LIMIT 1", (rid,)).fetchone()
            req_id = "p5-promote:" + rid
            if pc.execute("SELECT 1 FROM reviews WHERE request_id=?", (req_id,)).fetchone() is None:
                pc.execute("INSERT INTO reviews(reaction_id,base_revision,revision,decision,changes,reviewer,reviewed_at,source,request_id) VALUES(?,?,?,?,?,?,?,?,?)",
                           (rid, old_rev, new_rev, "confirm", latest["changes"] if latest is not None else "{}",
                            latest["reviewer"] if latest is not None else "unknown", latest["reviewed_at"] if latest is not None else now,
                            "p5-promote", req_id))
            applied.append({"reaction_id": rid, "old_revision": old_rev, "new_revision": new_rev,
                            "existing": existing is not None})
        pc.commit()
        after_counts = dict(pc.execute("SELECT review_status, COUNT(*) FROM reactions GROUP BY review_status").fetchall())
        after_total = int(pc.execute("SELECT COUNT(*) FROM reactions").fetchone()[0])
        after_hc = int(pc.execute("SELECT COUNT(*) FROM reactions WHERE review_status='human_confirmed'").fetchone()[0])
    finally:
        pc.close(); rc.close()
    return {"schema": "chemex.p5-promotion-result.v1", "applied": len(applied), "skipped": skipped,
            "applied_rows": applied, "warnings": warnings, "backup": str(backup),
            "production_sha256": {"before": before, "after": _sha(pdb)},
            "after": {"reactions": after_total, "human_confirmed": after_hc, "review_status": after_counts}}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Promote human_confirmed P5 review rows into production (explicit --apply; backup first).")
    ap.add_argument("--review-data-dir", required=True)
    ap.add_argument("--production-data-dir", default=str(WORKSPACE / "02_reactions"))
    ap.add_argument("--backup-dir", default=None)
    ap.add_argument("--apply", action="store_true", help="actually write production; without this only print the plan")
    ap.add_argument("--allow-conflicts", action="store_true")
    args = ap.parse_args(argv)
    if not args.apply:
        print(json.dumps(plan_promotion(args.review_data_dir, args.production_data_dir), ensure_ascii=False, indent=2, sort_keys=True)); return 0
    print(json.dumps(apply_promotion(args.review_data_dir, args.production_data_dir, backup_dir=args.backup_dir,
                                     allow_conflicts=args.allow_conflicts), ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
