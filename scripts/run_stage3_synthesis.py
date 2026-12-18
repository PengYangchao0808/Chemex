#!/usr/bin/env python
"""Stage 3: blind visual smoke on the five total-synthesis papers.

Reads the Phase 1 Docling assets (read-only) + scheme_filter summary, runs
in-process MolParser (rec_only=False) on the explicit Scheme crops, runs
analyze_reaction_general on the recognised objects, audits HRMS by formula and
writes ONLY to the isolated Stage 3 directory plus 60_reports/.
"""
from __future__ import annotations
import argparse, gc, json, shutil, sqlite3, sys, time
from datetime import datetime, timezone
from pathlib import Path

from rdkit import Chem
from rdkit import rdBase

from chemex import candidates, chem, hrms, vision_molparser

ROOT = Path(__file__).resolve().parents[2]
REPORT_DIR = ROOT / "60_reports" / "chemex_v2_phase2_20261218"
FILTER = REPORT_DIR / "scheme_filter_summary.json"
PAPERS = ["W2942533607", "W3014483157", "W4362736944", "W2951154017", "W3091539140"]
BASE = ROOT / "_scratch" / "chemex_v2_phase2_eval"


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _copy_db(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    s = sqlite3.connect("file:" + str(src) + "?mode=ro", uri=True)
    d = sqlite3.connect(str(dest))
    try: s.backup(d)
    finally: d.close(); s.close()


def _rdkit_ok(smiles: str) -> bool:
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


def _hrms_for_paper(assets: dict) -> tuple[list[dict], int]:
    text = "\n".join((b.get("text") or "") for b in assets.get("blocks") or [])
    try: recs = hrms.parse_hrms_records(text, doc_id=assets.get("doc_id"), paper_id=assets.get("paper_id"))
    except Exception: recs = []
    return recs, len(text)


def _parse_hrms_objects(objects: list[dict], recs: list[dict]) -> tuple[int, int, int, list[dict]]:
    match = mismatch = evaluated = 0; out: list[dict] = []
    for o in objects:
        smi = str(o.get("smiles") or "")
        row = {"object_index": o.get("object_index"), "smiles": smi, "role_hint": o.get("role_hint")}
        if not recs or "*" in smi or not _rdkit_ok(smi):
            row["hrms_status"] = "MS_MISSING" if not recs else "NOT_EVALUATED"
            out.append(row); continue
        try:
            v = hrms.verify_hrms(smi, recs)
            st = str(v.get("status") or "MS_MISSING")
            evaluated += 1; match += int(st == "HRMS_MATCH"); mismatch += int(st == "HRMS_MISMATCH")
            row["hrms_status"] = st; row["hrms_formula"] = v.get("formula"); row["expected_formula"] = v.get("expected_formula")
        except Exception as exc:
            row["hrms_status"] = "ERROR"; row["error"] = f"{type(exc).__name__}: {exc}"
        out.append(row)
    return match, mismatch, evaluated, out


def run(eval_dir: Path) -> dict:
    eval_dir = eval_dir.resolve(); data_dir = eval_dir / "02_reactions"; data_dir.mkdir(parents=True, exist_ok=True)
    prod = ROOT / "02_reactions" / "chemex.sqlite3"
    iso = data_dir / "chemex.sqlite3"
    if not iso.is_file(): _copy_db(prod, iso)
    conn = sqlite3.connect(str(iso)); candidates.ensure_candidate_schema(conn)
    filt = json.loads(FILTER.read_text(encoding="utf-8"))
    docs = filt["documents"]
    out = {"schema": "chemex.stage3-total-synthesis.v1", "generated_at": _now(), "eval_dir": str(eval_dir),
           "input": "production Docling assets read-only; candidates only in isolated DB", "papers": [], "totals": {}}
    all_objects = all_valid = all_markush = all_match = all_mismatch = all_evaluated = 0
    for pid in PAPERS:
        row = conn.execute("SELECT reaction_id FROM reactions WHERE paper_id=? ORDER BY reaction_id", (pid,)).fetchone()
        reaction_id = row[0] if row else f"EVAL-{pid}"
        p_rec = {"paper_id": pid, "reaction_id": reaction_id, "schemes_selected": 0, "schemes_analyzed": 0, "schemes_failed": 0,
                 "objects": 0, "rdkit_valid": 0, "rdkit_valid_rate": 0.0, "markush_objects": 0, "hrms_records": 0,
                 "hrms_evaluated_objects": 0, "hrms_match_objects": 0, "hrms_mismatch_objects": 0, "candidates_written": 0,
                 "elapsed_seconds": 0.0, "schemes": [], "errors": []}
        t_paper = time.perf_counter()
        # HRMS records are usually in the SI, while the explicit Scheme crops are
        # in the main paper.  Evaluate recognised objects against all HRMS records
        # of the paper (read-only), not only the document that owned the image.
        paper_recs: list[dict] = []
        for d0 in docs:
            if d0.get("paper_id") != pid: continue
            try:
                a0 = json.loads(Path(d0["assets_path"]).read_text(encoding="utf-8"))
                rr0, _ = _hrms_for_paper(a0)
                paper_recs.extend(rr0)
            except Exception:
                pass
        seen_ids = set(); unique_recs = []
        for rr0 in paper_recs:
            rid0 = rr0.get("record_id") or str((rr0.get("raw_text"), rr0.get("page")))
            if rid0 not in seen_ids: seen_ids.add(rid0); unique_recs.append(rr0)
        paper_recs = unique_recs
        p_rec["hrms_records"] = len(paper_recs)
        for d in docs:
            if d.get("paper_id") != pid: continue
            assets_path = Path(d["assets_path"])
            if not assets_path.is_file(): p_rec["errors"].append(f"missing assets: {assets_path}"); continue
            assets = json.loads(assets_path.read_text(encoding="utf-8")); doc_dir = assets_path.parent
            recs = paper_recs
            for kept in d.get("kept", []):
                if kept.get("reason") != "explicit_scheme_caption": continue
                p_rec["schemes_selected"] += 1
                sid = kept.get("scheme_id")
                scheme = next((x for x in assets.get("schemes") or [] if x.get("scheme_id") == sid), None)
                if scheme is None: p_rec["errors"].append(f"scheme not in assets: {sid}"); continue
                srec = {"scheme_id": sid, "page": scheme.get("page"), "caption": (scheme.get("caption") or "")[:250]}
                try:
                    t0 = time.perf_counter()
                    env = vision_molparser.recognize_scheme(scheme, page_meta={"doc_dir": str(doc_dir), "pages": assets.get("pages") or []})
                    objs = env.get("objects") or []
                    srec["seconds"] = round(time.perf_counter() - t0, 3)
                except Exception as exc:
                    srec["error"] = f"{type(exc).__name__}: {exc}"
                    p_rec["schemes_failed"] += 1; p_rec["errors"].append(f"{sid}: {srec["error"]}")
                    p_rec["schemes"].append(srec); continue
                p_rec["schemes_analyzed"] += 1
                p_rec["objects"] += len(objs)
                v = sum(1 for o in objs if _rdkit_ok(str(o.get("smiles") or "")))
                m = sum(1 for o in objs if o.get("markush"))
                match, mismatch, evaluated, hrms_rows = _parse_hrms_objects(objs, recs)
                p_rec["rdkit_valid"] += v; p_rec["markush_objects"] += m; p_rec["hrms_match_objects"] += match; p_rec["hrms_mismatch_objects"] += mismatch; p_rec["hrms_evaluated_objects"] += evaluated
                # General MCS analysis on role-hinted reactants -> products; heuristic role hints remain labelled.
                reactants, products = _smiles_of(objs, "reactant"), _smiles_of(objs, "product")
                mcs = None; warnings = list(env.get("warnings") or [])
                if reactants and products:
                    try: mcs = chem.analyze_reaction_general(reactants, products)
                    except Exception as exc: warnings.append(f"mcs_error: {type(exc).__name__}: {exc}")
                # Copy the crop into the eval tree (never a production write).
                rel = Path("assets") / "crops" / "stage3_synthesis" / pid / (Path(env.get("image_path", "scheme.png")).stem + "_" + str(sid) + ".png")
                dst = data_dir / rel; dst.parent.mkdir(parents=True, exist_ok=True); shutil.copy2(env["image_path"], dst)
                if mcs and not mcs.get("ok"): warnings.append("mcs_not_ok: " + str(mcs.get("status") or mcs.get("error")))
                if recs and any(h.get("hrms_status") == "HRMS_MISMATCH" for h in hrms_rows): warnings.append("HRMS_MISMATCH_OBJECT")
                if match: hstatus = "HRMS_MATCH"
                elif recs and mismatch: hstatus = "HRMS_MISMATCH"
                elif recs: hstatus = "NOT_EVALUATED"
                else: hstatus = "MS_MISSING"
                status = "needs_review" if hstatus == "HRMS_MISMATCH" else "candidate"
                confs = [float(o["confidence"]) for o in objs if o.get("confidence") is not None]
                reaction_smiles = mcs.get("reaction_smiles") if isinstance(mcs, dict) and mcs.get("ok") else None
                cid = candidates.insert_candidate(conn, {
                    "reaction_id": reaction_id, "paper_id": pid, "doc_id": assets.get("doc_id"), "page": scheme.get("page"),
                    "bbox_norm": scheme.get("bbox_norm"), "bbox_points": scheme.get("bbox_pdf_points"), "crop_path": rel.as_posix(),
                    "provider": "molparser", "model_version": env.get("model_version"), "input_sha256": env.get("input_sha256"),
                    "objects": objs, "reaction_smiles": reaction_smiles,
                    "mapping": {"mcs_analysis": {k: mcs.get(k) for k in ("ok", "status", "mapping_source", "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "mcs_smarts", "mcs_coverage", "atom_balance_ok", "warnings", "flags") if mcs and k in mcs} if mcs else None, "role_hints": {str(i): o.get("role_hint") for i, o in enumerate(objs)}, "role_hint_source": "heuristic_bbox_layout_v1", "hrms_object_rows": hrms_rows},
                    "hrms_status": hstatus, "confidence": (sum(confs) / len(confs)) if confs else None,
                    "status": status, "warnings": sorted(set(warnings)),
                })
                p_rec["candidates_written"] += 1
                srec.update({"objects": len(objs), "rdkit_valid": v, "markush_objects": m, "candidate_id": cid,
                             "hrms_match_objects": match, "hrms_mismatch_objects": mismatch, "hrms_evaluated_objects": evaluated,
                             "mapping_source": (mcs or {}).get("mapping_source"), "reaction_smiles": reaction_smiles})
                p_rec["schemes"].append(srec)
                if "torch" in sys.modules:
                    try: sys.modules["torch"].cuda.empty_cache()
                    except Exception: pass
                gc.collect()
        p_rec["elapsed_seconds"] = round(time.perf_counter() - t_paper, 2)
        p_rec["rdkit_valid_rate"] = round(p_rec["rdkit_valid"] / p_rec["objects"], 4) if p_rec["objects"] else 0.0
        all_objects += p_rec["objects"]; all_valid += p_rec["rdkit_valid"]; all_markush += p_rec["markush_objects"]; all_match += p_rec["hrms_match_objects"]; all_mismatch += p_rec["hrms_mismatch_objects"]; all_evaluated += p_rec["hrms_evaluated_objects"]
        out["papers"].append(p_rec)
    out["totals"] = {"papers": len(PAPERS), "schemes_selected": sum(p["schemes_selected"] for p in out["papers"]),
                     "schemes_analyzed": sum(p["schemes_analyzed"] for p in out["papers"]), "schemes_failed": sum(p["schemes_failed"] for p in out["papers"]),
                     "objects": all_objects, "rdkit_valid": all_valid, "rdkit_valid_rate": round(all_valid / all_objects, 4) if all_objects else 0.0,
                     "markush_objects": all_markush, "hrms_match_objects": all_match, "hrms_mismatch_objects": all_mismatch,
                     "hrms_evaluated_objects": all_evaluated, "candidates_written": sum(p["candidates_written"] for p in out["papers"]),
                     "elapsed_seconds": round(sum(p["elapsed_seconds"] for p in out["papers"]), 2)}
    conn.close()
    (REPORT_DIR / "stage3_total_synthesis.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--eval-dir", default=str(BASE / "20261218T125100Z"))
    args = ap.parse_args()
    res = run(Path(args.eval_dir))
    print(json.dumps({"totals": res["totals"], "papers": [{k:p[k] for k in ("paper_id","schemes_selected","schemes_analyzed","objects","rdkit_valid","rdkit_valid_rate","markush_objects","hrms_match_objects","elapsed_seconds")} for p in res["papers"]]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
