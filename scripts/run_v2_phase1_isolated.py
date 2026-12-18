"""Run ChemEx V2 Phase 1 end-to-end on a completely separate ISOLATED copy.

It never connects writable to the production DB. Steps:
  1. Snapshot production DB with SQLite Backup API, copy 02_reactions cache/assets,
     create a read-only junction for 30_literature;
  2. run repair_v2 in the copy (2 stale flags, role taxonomy, 49 sidecar archive);
  3. point documents at the content-addressed Docling parse cache;
  4. apply W217 Docling Table-2 conditions, evidence, 4o clean-name OPSIN repair,
     LOW_RES_MS_ONLY audit;
  5. audit W440 HRMS (49 products) and W440 Table 1 + footnote proposal (read-only);
  6. write machine-readable diff report.
"""
from __future__ import annotations
import argparse, hashlib, json, shutil, sqlite3, subprocess, sys, time
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path: sys.path.insert(0, str(ROOT))
from chemex import cross_doc, table_conditions, v2_phase1  # noqa: E402
from chemex.scripts.repair_v2 import run_repair  # noqa: E402


def _h(path: Path) -> str:
    h = hashlib.sha256(); f = path.open("rb")
    try:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    finally: f.close()
    return h.hexdigest()


def _junction(link: Path, target: Path) -> None:
    if link.exists() or link.is_symlink(): return
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True, text=True)


def _ro(data_dir: Path):
    con = sqlite3.connect("file:" + str(data_dir / "chemex.sqlite3") + "?mode=ro", uri=True); con.row_factory = sqlite3.Row; return con


def _copy_isolated(src_data: Path, work_root: Path) -> tuple[Path, Path]:
    work_root.mkdir(parents=True, exist_ok=True); iso = work_root / "02_reactions"
    if iso.exists(): raise RuntimeError(f"refusing to reuse existing isolated copy: {iso}")
    iso.mkdir(parents=True)
    s = sqlite3.connect("file:" + str(src_data / "chemex.sqlite3") + "?mode=ro", uri=True); d = sqlite3.connect(str(iso / "chemex.sqlite3"))
    try: s.backup(d)
    finally: d.close(); s.close()
    shutil.copytree(src_data / "assets", iso / "assets"); shutil.copytree(src_data / "invalidations", iso / "invalidations")
    shutil.copytree(src_data / "parsed_raw", iso / "parsed_raw")
    _junction(work_root / "30_literature", src_data.parent / "30_literature")
    return iso, work_root


def _load_asset_maps(index: dict) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for rec in index.get("documents", []):
        if not rec.get("ok"): continue
        p = Path(rec["parse_dir"]) / "document_assets.json"
        if not p.is_file(): continue
        out.setdefault(rec["paper_id"], []).append(json.loads(p.read_text(encoding="utf-8")))
    return out


def _w217_checks(conn, plan: dict) -> dict:
    by = {r["label"]: r for r in plan.get("scope_rows") or []}; rows = [dict(r) for r in conn.execute("SELECT * FROM reactions WHERE paper_id=?", ("W2176528826",)).fetchall()]
    out = []; tm = []; tt = []; neg = 0; src = 0; low = 0; st = {}
    for row in rows:
        p = v2_phase1._active(row); lab = v2_phase1.reaction_label(p); c = p.get("conditions") or {}; tr = by.get(lab)
        t = c.get("temperature_c"); th = c.get("time_h"); neg += int(isinstance(t, (int, float)) and t < 0)
        if tr is not None and th != tr.get("time_h"): tm.append((row["reaction_id"], lab, th, tr.get("time_h")))
        if tr is not None and t != tr.get("temperature_c"): tt.append((row["reaction_id"], lab, t, tr.get("temperature_c")))
        has_src = bool(c.get("time_source")) and bool(c.get("temperature_source")); src += int(has_src)
        ms = (p.get("hrms_verification") or {}).get("status"); low += int(ms == "LOW_RES_MS_ONLY")
        ss = (p.get("structure") or {}).get("structure_status"); st[ss] = st.get(ss, 0) + 1
        out.append({"reaction_id": row["reaction_id"], "label": lab, "temperature_c": t, "time_h": th, "time_nitrone_min": c.get("time_nitrone_min"),
                    "time_source": c.get("time_source"), "temperature_source": c.get("temperature_source"), "ms_status": ms, "structure_status": ss})
    return {"rows": out, "negative_temperature_rows": neg, "time_mismatch_vs_table2": tm, "temperature_mismatch": tt,
            "with_temperature_and_time_provenance": src, "low_res_ms_only_rows": low, "structure_status": st,
            "all_time_match_table2": len(tm) == 0, "all_temperature_60": len(tt) == 0}


def _w217_baseline_checks(src_data: Path, plan: dict) -> dict:
    c = _ro(src_data); by = {r["label"]: r for r in plan.get("scope_rows") or []}; out = []; neg = 0
    try: rows = [dict(r) for r in c.execute("SELECT * FROM reactions WHERE paper_id=?", ("W2176528826",)).fetchall()]
    finally: c.close()
    for row in rows:
        p = v2_phase1._active(row); lab = v2_phase1.reaction_label(p); c0 = p.get("conditions") or {}; t = c0.get("temperature_c"); th = c0.get("time_h"); tr = by.get(lab)
        neg += int(isinstance(t, (int, float)) and t < 0)
        out.append({"reaction_id": row["reaction_id"], "label": lab, "temperature_c": t, "time_h": th, "expected_time_h": (tr or {}).get("time_h"), "expected_temperature_c": (tr or {}).get("temperature_c"), "matches_table2_time": tr is not None and th == tr.get("time_h")})
    return {"negative_temperature_rows": neg, "rows_with_time_h_in_1_or_3": sum(1 for r in out if r["time_h"] in (1, 3.0, 1.0)),
            "time_h_matches_table2": sum(1 for r in out if r["matches_table2_time"]), "rows": out,
            "table_labels_missing_rows": sorted(set(by) - {r["label"] for r in out})}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="ChemEx V2 Phase 1 isolated acceptance run")
    ap.add_argument("--source-data-dir", default=str(ROOT / "02_reactions")); ap.add_argument("--work-root", default=str(ROOT / "_scratch" / "chemex_v2_phase1_isolated"))
    ap.add_argument("--index", default=str(ROOT / "60_reports" / "chemex_v2_phase1_20261218" / "docling_assets_index.json"))
    ap.add_argument("--out-dir", default=str(ROOT / "60_reports" / "chemex_v2_phase1_20261218"))
    a = ap.parse_args(argv); src = Path(a.source_data_dir).resolve(); out = Path(a.out_dir).resolve(); out.mkdir(parents=True, exist_ok=True)
    index = json.loads(Path(a.index).read_text(encoding="utf-8")); assets = _load_asset_maps(index)
    src_db_sha_before = _h(src / "chemex.sqlite3")
    before_conn = _ro(src); baseline = v2_phase1.compute_metrics(before_conn); before_conn.close()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"); work = Path(a.work_root) / stamp
    t0 = time.time(); iso, work_root = _copy_isolated(src, work); iso_db = iso / "chemex.sqlite3"
    print("isolated copy", iso, flush=True)
    repair = run_repair(iso, iso_db, apply=True)
    conn = sqlite3.connect(str(iso_db)); conn.row_factory = sqlite3.Row
    try:
        dkeys = v2_phase1.apply_docling_document_keys(conn, index)
        assets_w217 = assets.get("W2176528826", []); map_w217 = cross_doc.build_cross_doc_map(assets_w217, paper_id="W2176528826")
        plan_w217 = table_conditions.extract_condition_plan(next(a0 for a0 in assets_w217 if a0.get("doc_id") == "W2176528826-main-1"))
        baseline_w217 = _w217_baseline_checks(src, plan_w217)
        applied = v2_phase1.apply_w217_enrichment(conn, iso, assets_w217, map_w217)
        added_4y = v2_phase1.add_w217_4y_candidate(conn, iso, assets_w217, map_w217, plan_w217)
        checks_w217 = _w217_checks(conn, plan_w217)
        assets_w440 = assets.get("W4401793206", []); map_w440 = cross_doc.build_cross_doc_map(assets_w440, paper_id="W4401793206")
        hrms_audit = v2_phase1.verify_w440_hrms(conn, map_w440)
        main440 = next(a0 for a0 in assets_w440 if a0.get("doc_id") == "W4401793206-main")
        table1 = v2_phase1.w440_table1_proposal(conn, main440)
        for tr in table1.get("rows") or []:
            lab = tr.get("label")
            if lab and lab in map_w440.get("labels", {}):
                map_w440["labels"][lab].setdefault("optimization_rows", []).append(tr)
        map_w440.setdefault("counts", {})["labels_with_optimization_rows"] = sum(1 for e in map_w440.get("labels", {}).values() if e.get("optimization_rows"))
        after = v2_phase1.compute_metrics(conn)
        flags_after = {r["reaction_id"]: json.loads(r["flags"]) for r in conn.execute("SELECT reaction_id,flags FROM reactions WHERE paper_id=?", ("W4401793206",)).fetchall()}
        stale_left = {rid: f for rid, f in flags_after.items() if "PRODUCT_ONLY_STRUCTURE" in f}
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally: conn.close()
    src_db_sha_after = _h(src / "chemex.sqlite3")
    generated = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    (out / "w217_condition_plan.json").write_text(json.dumps(plan_w217, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "cross_doc_w217.json").write_text(json.dumps(map_w217, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "cross_doc_w440.json").write_text(json.dumps(map_w440, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "w440_hrms_verification.json").write_text(json.dumps(hrms_audit, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "w440_table1_proposal.json").write_text(json.dumps(table1, ensure_ascii=False, indent=2), encoding="utf-8")
    (out / "repair_v2_report.json").write_text(json.dumps(repair, ensure_ascii=False, indent=2), encoding="utf-8")
    diff = {"schema": "chemex.v2-phase1-diff.v1", "generated_at": generated, "isolated_data_dir": str(iso), "isolated_db": str(iso_db),
            "production_db_sha256_before": src_db_sha_before, "production_db_sha256_after": src_db_sha_after,
            "production_db_unchanged": src_db_sha_before == src_db_sha_after, "elapsed_seconds": round(time.time() - t0, 1),
            "baseline": baseline, "after": after, "docling_document_keys": dkeys, "repair": {"summary": repair.get("summary"), "stale_flags": repair.get("stale_flags"), "invalidation_archive": repair.get("invalidation_archive"), "invariants": repair.get("invariants")},
            "w217": {"baseline": baseline_w217, "checks": checks_w217, "applied": applied, "added_4y": added_4y, "label_map_counts": map_w217.get("counts")},
            "w440": {"hrms_status_counts": hrms_audit["status_counts"], "hrms_per_record_status_counts": hrms_audit.get("per_record_status_counts"), "hrms_mixed_record_rows": hrms_audit.get("mixed_record_rows"), "hrms_labels_with_formula_mismatch": hrms_audit.get("labels_with_formula_mismatch"), "hrms_abnormal": hrms_audit["abnormal"], "hrms_record_count": sum(len(e["hrms_records"]) for e in map_w440["labels"].values()), "stale_product_only_rows_after": stale_left, "table1": table1, "label_map_counts": map_w440.get("counts")},
            "artifacts": {"w217_condition_plan": "w217_condition_plan.json", "cross_doc_w217": "cross_doc_w217.json", "cross_doc_w440": "cross_doc_w440.json", "w440_hrms_verification": "w440_hrms_verification.json", "w440_table1_proposal": "w440_table1_proposal.json", "repair_v2_report": "repair_v2_report.json"}}
    (out / "v2_phase1_diff.json").write_text(json.dumps(diff, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"isolated": str(iso), "baseline_ready": baseline["structure_yield_ready"], "after_ready": after["structure_yield_ready"], "after_verified": after["evidence_verified_computable"], "w217_checks": {k: checks_w217[k] for k in ("negative_temperature_rows", "all_time_match_table2", "all_temperature_60", "with_temperature_and_time_provenance", "low_res_ms_only_rows")}, "w440_hrms": hrms_audit["status_counts"], "stale_left": len(stale_left), "prod_unchanged": src_db_sha_before == src_db_sha_after}, ensure_ascii=False, indent=2), flush=True)
    return 0 if src_db_sha_before == src_db_sha_after else 1


if __name__ == "__main__":
    raise SystemExit(main())