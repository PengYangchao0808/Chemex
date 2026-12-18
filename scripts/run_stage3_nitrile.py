#!/usr/bin/env python
"""Stage 3: blind evaluation on 10 nitrile-oxide papers (5 with SI + 5 without SI).

Deterministic sample: eligible non-pilot nitrile_oxide cohort papers from
cohort73.jsonl, sorted by paper_id: all 5 with SI available + first 5 without SI.
Docling parsing and every candidate/data write occur only under the isolated
--eval-dir tree; the production 02_reactions DB is opened read-only for cohort/
metadata only and is never modified.
"""
from __future__ import annotations
import argparse, gc, json, shutil, sqlite3, time
from datetime import datetime, timezone
from pathlib import Path

from rdkit import Chem
from rdkit import rdBase

from chemex import auto_extract, cache, candidates, chem, conditions, cross_doc, hrms, store, table_conditions, vision_molparser
from chemex.parsers import docling_adapter as da
from chemex.parsers import scheme_filter

ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = ROOT / "60_reports" / "chemex_v2_phase2_20261218"
COHORT = ROOT / "00_registry" / "cohorts" / "cohort73.jsonl"
BASE = ROOT / "_scratch" / "chemex_v2_phase2_eval"


def _now(): return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def select_sample():
    rows = [json.loads(x) for x in COHORT.read_text(encoding="utf-8").splitlines() if x.strip()]
    rem = [r for r in rows if r.get("scope_v2_category") == "nitrile_oxide" and not r.get("in_pilot6") and r.get("extraction_eligible")]
    avail = sorted([r for r in rem if r.get("si_status") == "available"], key=lambda r: r["paper_id"])
    missing = sorted([r for r in rem if r.get("si_status") == "missing"], key=lambda r: r["paper_id"])
    assert len(rem) == 25, len(rem)
    assert len(avail) == 5 and len(missing) >= 5, (len(avail), len(missing))
    chosen = avail[:5] + missing[:5]
    picked = [{"paper_id": r["paper_id"], "title": r.get("title"), "si_status": r.get("si_status"), "has_si": r.get("si_status") == "available",
               "doi": r.get("doi"), "year": r.get("year"), "main_pages": r.get("main_pages"),
               "documents": [{"role": d.get("role"), "path": d.get("path"), "sha256": d.get("sha256")} for d in r.get("documents", [])]} for r in chosen]
    meta = {"eligible_remaining": len(rem), "eligible_with_si": len(avail), "eligible_without_si": len(missing), "sample_si": [r["paper_id"] for r in avail[:5]], "sample_no_si": [r["paper_id"] for r in missing[:5]]}
    return picked, meta


def _rdkit_ok(smiles):
    if not smiles: return False
    blocker = rdBase.BlockLogs()
    try:
        if hasattr(blocker, "__enter__"): blocker.__enter__()
        return Chem.MolFromSmiles(smiles) is not None
    except Exception: return False
    finally:
        if hasattr(blocker, "__exit__"): blocker.__exit__(None, None, None)


def _smiles_of(objs, role):
    out = []
    for o in objs:
        if o.get("role_hint") == role and o.get("smiles") and o["smiles"] not in out: out.append(o["smiles"])
    return out


def _hrms_rows(objects, recs):
    match = mismatch = evaluated = 0; rows = []
    for o in objects:
        smi = str(o.get("smiles") or "")
        row = {"object_index": o.get("object_index"), "smiles": smi, "role_hint": o.get("role_hint")}
        if not recs or "*" in smi or not _rdkit_ok(smi):
            row["hrms_status"] = "MS_MISSING" if not recs else "NOT_EVALUATED"; rows.append(row); continue
        try:
            v = hrms.verify_hrms(smi, recs); st = str(v.get("status") or "MS_MISSING")
            evaluated += 1; match += int(st == "HRMS_MATCH"); mismatch += int(st == "HRMS_MISMATCH")
            row.update({"hrms_status": st, "hrms_formula": v.get("formula"), "expected_formula": v.get("expected_formula")})
        except Exception as exc:
            row["hrms_status"] = "ERROR"; row["error"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)
    return match, mismatch, evaluated, rows


def _doc_specs(sel):
    out = []; counts = {}
    for d in sel["documents"]:
        role = d.get("role") or "main"; n = counts.get(role, 0) + 1; counts[role] = n
        doc_id = f"{sel['paper_id']}-{role}" + ("" if n == 1 else f"-{n}")
        out.append({"doc_id": doc_id, "doc_type": role if role in {"main", "si"} else "main", "role": role, "pdf": ROOT / d["path"], "declared_sha256": d.get("sha256")})
    return out


def _conditions_metrics(assets):
    n_blocks = 0; n_cond = 0; guarded_neg = 0; false_neg_removed = 0; false_time_removed = 0
    false_neg_after_guard = 0; false_time_after_guard = 0
    for b in assets.get("blocks") or []:
        text = b.get("text") or ""
        if not text.strip(): continue
        n_blocks += 1
        try: raw = conditions.parse_conditions(text)
        except Exception: raw = {}
        try: guarded = auto_extract._conditions(text)
        except Exception: guarded = {}
        is_char = conditions.is_characterization_text(text)
        gt = guarded.get("temperature_c"); rt = raw.get("temperature_c")
        if gt is not None: n_cond += 1
        elif guarded.get("time_h") is not None or guarded.get("solvent"): n_cond += 1
        if isinstance(gt, (int, float)) and gt < 0: guarded_neg += 1
        if is_char and isinstance(rt, (int, float)) and rt < 0: false_neg_removed += 1
        if is_char and isinstance(gt, (int, float)) and gt < 0: false_neg_after_guard += 1
        if is_char and raw.get("time_h") is not None: false_time_removed += 1
        if is_char and guarded.get("time_h") is not None: false_time_after_guard += 1
    return {"blocks": n_blocks, "blocks_with_conditions": n_cond, "negative_temperature_blocks": guarded_neg,
            "false_negative_temperature_blocks_removed": false_neg_removed, "false_time_blocks_removed": false_time_removed,
            "characterization_negative_temperature_false_positive_blocks": false_neg_after_guard,
            "characterization_time_false_positive_blocks": false_time_after_guard}


def run(eval_dir: Path, *, vision: bool = False, only: str | None = None):
    eval_dir = eval_dir.resolve(); data_dir = eval_dir / "02_reactions"; data_dir.mkdir(parents=True, exist_ok=True)
    sample, sample_meta = select_sample()
    if only: sample = [s for s in sample if s["paper_id"] == only]
    (REPORT_DIR / "stage3_nitrile_selection.json").write_text(json.dumps({"schema": "chemex.stage3-nitrile-selection.v1", "generated_at": _now(), **sample_meta, "sample": [{"paper_id": s["paper_id"], "title": s["title"], "has_si": s["has_si"], "si_status": s["si_status"], "doi": s["doi"]} for s in sample]}, ensure_ascii=False, indent=2), encoding="utf-8")
    out_path = REPORT_DIR / "stage3_nitrile_oxide.json"
    out = {"schema": "chemex.stage3-nitrile-oxide.v1", "generated_at": _now(), "eval_dir": str(eval_dir), "sample": sample_meta,
           "vision_enabled": vision, "papers": [], "totals": {}, "method": {"isolation": "all parses/crops/candidates under _scratch/chemex_v2_phase2_eval; production DB read-only", "docling_in_process": True}}
    conn = store.connect(data_dir); candidates.ensure_candidate_schema(conn)
    for sel in sample:
        pid = sel["paper_id"]; t_paper = time.perf_counter()
        p = {"paper_id": pid, "title": sel["title"], "has_si": sel["has_si"], "si_status": sel["si_status"], "documents": [], "docling_pages": 0,
             "docling_seconds": 0.0, "docling_errors": [], "scheme_filter": {"total": 0, "kept": 0, "filtered": 0, "blocked_spectra": 0, "reason_counts": {}},
             "objects": 0, "rdkit_valid": 0, "rdkit_valid_rate": 0.0, "markush_objects": 0, "hrms_records": 0, "hrms_evaluated_objects": 0,
             "hrms_match_objects": 0, "hrms_mismatch_objects": 0, "conditions": {"blocks": 0, "blocks_with_conditions": 0, "negative_temperature_blocks": 0, "false_negative_temperature_blocks_removed": 0, "false_time_blocks_removed": 0, "characterization_negative_temperature_false_positive_blocks": 0, "characterization_time_false_positive_blocks": 0},
             "table_rows": 0, "table_rows_with_temp": 0, "table_rows_with_time": 0, "cross_doc": {}, "markush_definition_rows": 0, "candidates_written": 0,
             "schemes_analyzed": 0, "schemes_failed": 0, "scheme_details": [], "errors": []}
        assets_list = []
        for spec in _doc_specs(sel):
            if not spec["pdf"].is_file():
                p["errors"].append(f"PDF missing: {spec['pdf']}"); continue
            doc_meta = {"doc_id": spec["doc_id"], "doc_type": spec["doc_type"], "pdf": str(spec["pdf"]), "from_cache": None, "seconds": 0.0, "pages": 0, "blocks": 0, "schemes": 0, "tables": 0}
            try:
                t0 = time.perf_counter()
                meta = cache.parse_document(spec["pdf"], data_dir, parser=da.make_docling_parser(doc_id=spec["doc_id"], paper_id=pid, doc_type=spec["doc_type"]),
                                            parser_version=da.DOCLING_PARSER_VERSION, config_hash=da.DOCLING_PARSER_CONFIG_HASH, conn=conn)
                sec = time.perf_counter() - t0
                assets = json.loads((Path(meta["parse_dir"]) / "document_assets.json").read_text(encoding="utf-8"))
                assets["_stage3_doc_id"] = spec["doc_id"]
                assets["_stage3_parse_dir"] = meta["parse_dir"]
                assets_list.append(assets)
                doc_meta.update({"from_cache": bool(meta.get("from_cache")), "seconds": round(sec, 2), "pages": int(assets.get("page_count") or 0), "blocks": len(assets.get("blocks") or []), "schemes": len(assets.get("schemes") or []), "tables": len(assets.get("tables") or []), "parse_dir": meta["parse_dir"]})
                p["docling_pages"] += int(assets.get("page_count") or 0); p["docling_seconds"] = round(p["docling_seconds"] + sec, 2)
                print(f"[nitrile] {pid} parsed {spec['doc_id']} pages={doc_meta['pages']} sec={doc_meta['seconds']} from_cache={doc_meta['from_cache']}", flush=True)
            except Exception as exc:
                p["docling_errors"].append(f"{spec['doc_id']}: {type(exc).__name__}: {exc}"); p["errors"].append(p["docling_errors"][-1]); print(f"[nitrile] {pid} PARSE ERROR {spec['doc_id']}: {exc}", flush=True)
            p["documents"].append(doc_meta)
        # Per-asset filter, conditions and tables.
        for a in assets_list:
            try: f = scheme_filter.filter_scheme_candidates(a)
            except Exception as exc: p["errors"].append(f"scheme_filter: {type(exc).__name__}: {exc}"); continue
            c = f.get("counts") or {}
            p["scheme_filter"]["total"] += int(c.get("total") or 0); p["scheme_filter"]["kept"] += int(c.get("kept") or 0); p["scheme_filter"]["filtered"] += int(c.get("filtered") or 0); p["scheme_filter"]["blocked_spectra"] += int(f.get("blocked_spectra") or 0)
            for k, v in (c.get("reason_counts") or {}).items(): p["scheme_filter"]["reason_counts"][k] = p["scheme_filter"]["reason_counts"].get(k, 0) + int(v)
            cm = _conditions_metrics(a)
            for k in ("blocks", "blocks_with_conditions", "negative_temperature_blocks", "false_negative_temperature_blocks_removed", "false_time_blocks_removed", "characterization_negative_temperature_false_positive_blocks", "characterization_time_false_positive_blocks"): p["conditions"][k] += int(cm.get(k) or 0)
            try: plan = table_conditions.extract_condition_plan(a)
            except Exception: plan = {}
            rows = list(plan.get("scope_rows") or []) + list(plan.get("optimization_rows") or [])
            p["table_rows"] += len(rows); p["table_rows_with_temp"] += sum(1 for r in rows if r.get("temperature_c") is not None); p["table_rows_with_time"] += sum(1 for r in rows if r.get("time_h") is not None)
        try: cmap = cross_doc.build_cross_doc_map(assets_list, paper_id=pid)
        except Exception as exc: cmap = {}; p["errors"].append(f"cross_doc: {type(exc).__name__}: {exc}")
        p["cross_doc"] = dict(cmap.get("counts") or {})
        recs_all = []
        try:
            text = "\n".join((b.get("text") or "") for a in assets_list for b in (a.get("blocks") or []))
            recs_all = hrms.parse_hrms_records(text, paper_id=pid)
        except Exception as exc: p["errors"].append(f"hrms parse: {type(exc).__name__}: {exc}")
        # prefer deduped HRMS records from the cross-doc map when available
        map_recs = []
        if cmap:
            for e in (cmap.get("labels") or {}).values(): map_recs.extend(e.get("hrms_records") or [])
        seen = set(); recs = []
        for r in (map_recs or recs_all):
            rid = r.get("record_id") or str((r.get("raw_text"), r.get("page")))
            if rid not in seen: seen.add(rid); recs.append(r)
        p["hrms_records"] = len(recs)
        # Markush table extraction (deterministic; even if no object is substituted).
        for a in assets_list:
            try: p["markush_definition_rows"] += len(__import__("chemex.markush_pipeline", fromlist=["extract_substituent_table_rows"]).extract_substituent_table_rows(a))
            except Exception: pass
        # Candidate generation: all filter-kept schemes, rec_only=False.
        if vision and assets_list:
            for a in assets_list:
                try: f = scheme_filter.filter_scheme_candidates(a)
                except Exception: continue
                doc_dir = Path(a.get("_stage3_parse_dir") or "")
                for rec in f.get("candidates") or []:
                    sid = rec.get("scheme_id")
                    scheme = next((x for x in a.get("schemes") or [] if x.get("scheme_id") == sid), None)
                    if scheme is None: continue
                    try:
                        t0 = time.perf_counter(); env = vision_molparser.recognize_scheme(scheme, page_meta={"doc_dir": str(doc_dir), "pages": a.get("pages") or []})
                        objs = env.get("objects") or []; sec = time.perf_counter() - t0
                    except Exception as exc:
                        p["schemes_failed"] += 1; p["errors"].append(f"vision {sid}: {type(exc).__name__}: {exc}"); p["scheme_details"].append({"scheme_id": sid, "error": str(exc)}); continue
                    p["schemes_analyzed"] += 1; p["objects"] += len(objs); p["markush_objects"] += sum(1 for o in objs if o.get("markush")); p["rdkit_valid"] += sum(1 for o in objs if _rdkit_ok(str(o.get("smiles") or "")))
                    match, mismatch, evaluated, hrows = _hrms_rows(objs, recs); p["hrms_match_objects"] += match; p["hrms_mismatch_objects"] += mismatch; p["hrms_evaluated_objects"] += evaluated
                    src = Path(env.get("image_path") or (Path(doc_dir) / scheme.get("image_path", ""))); rel = Path("assets") / "crops" / "stage3_nitrile" / pid / (src.stem + "_" + str(sid) + ".png"); dst = data_dir / rel; dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(src, dst) if src.is_file() else None
                    reactants, products = _smiles_of(objs, "reactant"), _smiles_of(objs, "product")
                    mcs = None
                    if reactants and products:
                        try: mcs = chem.analyze_reaction_general(reactants, products)
                        except Exception as exc: p["errors"].append(f"mcs {sid}: {exc}")
                    warnings = list(env.get("warnings") or [])
                    if recs and mismatch: warnings.append("HRMS_MISMATCH_OBJECT")
                    hstatus = "HRMS_MATCH" if match else ("HRMS_MISMATCH" if recs and mismatch else ("NOT_EVALUATED" if recs else "MS_MISSING"))
                    confs = [float(o["confidence"]) for o in objs if o.get("confidence") is not None]
                    cid = candidates.insert_candidate(conn, {
                        "reaction_id": f"EVAL-{pid}-{sid}", "paper_id": pid, "doc_id": a.get("doc_id"), "page": scheme.get("page"),
                        "bbox_norm": scheme.get("bbox_norm"), "bbox_points": scheme.get("bbox_pdf_points"), "crop_path": rel.as_posix(),
                        "provider": "molparser", "model_version": env.get("model_version"), "input_sha256": env.get("input_sha256"),
                        "objects": objs, "reaction_smiles": mcs.get("reaction_smiles") if isinstance(mcs, dict) and mcs.get("ok") else None,
                        "mapping": {"mcs_analysis": {k: mcs.get(k) for k in ("ok", "status", "mapping_source", "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "mcs_smarts", "mcs_coverage", "atom_balance_ok", "warnings", "flags") if mcs and k in mcs} if mcs else None, "hrms_object_rows": hrows, "role_hints": {str(i): o.get("role_hint") for i, o in enumerate(objs)}, "role_hint_source": "heuristic_bbox_layout_v1"},
                        "hrms_status": hstatus, "confidence": (sum(confs) / len(confs)) if confs else None, "status": "candidate", "warnings": warnings,
                    })
                    p["candidates_written"] += 1; p["scheme_details"].append({"scheme_id": sid, "page": scheme.get("page"), "objects": len(objs), "rdkit_valid": sum(1 for o in objs if _rdkit_ok(str(o.get("smiles") or ""))), "markush": sum(1 for o in objs if o.get("markush")), "candidate_id": cid, "seconds": round(sec, 2), "mapping_source": (mcs or {}).get("mapping_source"), "hrms_match_objects": match, "hrms_mismatch_objects": mismatch})
                    print(f"[nitrile] {pid} {sid} objects={len(objs)} rdkit={sum(1 for o in objs if _rdkit_ok(str(o.get('smiles') or '')))} sec={round(sec,1)}", flush=True)
                    if "torch" in __import__("sys").modules:
                        try: __import__("sys").modules["torch"].cuda.empty_cache()
                        except Exception: pass
                    gc.collect()
        p["rdkit_valid_rate"] = round(p["rdkit_valid"] / p["objects"], 4) if p["objects"] else 0.0
        p["condition_coverage"] = round(p["conditions"]["blocks_with_conditions"] / p["conditions"]["blocks"], 4) if p["conditions"]["blocks"] else 0.0
        p["elapsed_seconds"] = round(time.perf_counter() - t_paper, 2)
        out["papers"].append(p)
        # Persist after every paper so a long run is auditable/resumable.
        out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    out["totals"] = {"papers": len(out["papers"]), "docling_docs": sum(len(p["documents"]) for p in out["papers"]), "docling_pages": sum(p["docling_pages"] for p in out["papers"]),
                     "docling_errors": sum(len(p["docling_errors"]) for p in out["papers"]), "scheme_total": sum(p["scheme_filter"]["total"] for p in out["papers"]), "scheme_kept": sum(p["scheme_filter"]["kept"] for p in out["papers"]),
                     "blocked_spectra": sum(p["scheme_filter"]["blocked_spectra"] for p in out["papers"]), "objects": sum(p["objects"] for p in out["papers"]), "rdkit_valid": sum(p["rdkit_valid"] for p in out["papers"]),
                     "hrms_records": sum(p["hrms_records"] for p in out["papers"]), "hrms_match_objects": sum(p["hrms_match_objects"] for p in out["papers"]), "hrms_mismatch_objects": sum(p["hrms_mismatch_objects"] for p in out["papers"]),
                     "candidates_written": sum(p["candidates_written"] for p in out["papers"]), "negative_temperature_blocks": sum(p["conditions"]["negative_temperature_blocks"] for p in out["papers"]), "false_negative_temperature_blocks_removed": sum(p["conditions"]["false_negative_temperature_blocks_removed"] for p in out["papers"]), "false_time_blocks_removed": sum(p["conditions"]["false_time_blocks_removed"] for p in out["papers"]), "characterization_negative_temperature_false_positive_blocks": sum(p["conditions"]["characterization_negative_temperature_false_positive_blocks"] for p in out["papers"]), "characterization_time_false_positive_blocks": sum(p["conditions"]["characterization_time_false_positive_blocks"] for p in out["papers"]),
                     "elapsed_seconds": round(sum(p["elapsed_seconds"] for p in out["papers"]), 2)}
    out["generated_at"] = _now(); out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    conn.close(); return out


def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--eval-dir", default=str(BASE / "20261218T125100Z")); ap.add_argument("--vision", action="store_true"); ap.add_argument("--only", default=None)
    a = ap.parse_args(); res = run(Path(a.eval_dir), vision=a.vision, only=a.only)
    print(json.dumps({"totals": res["totals"], "papers": [{k: p.get(k) for k in ("paper_id","si_status","docling_pages","docling_seconds","docling_errors","scheme_filter","objects","rdkit_valid","rdkit_valid_rate","hrms_records","hrms_match_objects","candidates_written")} for p in res["papers"]]}, ensure_ascii=False, indent=2))


if __name__ == "__main__": main()
