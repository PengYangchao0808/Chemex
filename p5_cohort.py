"""P5 M3 cohort review-library importer (from DSH skill-state ledgers).

This is deliberately separate from the M1 P4-artifact review DB: it turns the
ten skill_state.py ledgers under _scratch/chemex_v2_p5/skills/ into one
read-only-review-compatible ChemEx store, so the unified workbench can triage
all ten stratified papers in one queue.  It never invents structures: units
that have not been extracted yet are imported as needs_review placeholders with
their paper page/evidence anchors.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import re
import shutil
import sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from . import p5_review, store, validate

WORKSPACE = p5_review.WORKSPACE_ROOT
DEFAULT_STATE_ROOT = WORKSPACE / "_scratch" / "chemex_v2_p5" / "skills"
DEFAULT_REVIEW_ROOT = WORKSPACE / "_scratch" / "chemex_v2_p5" / "cohort_review"
DEFAULT_COHORT_JSON = WORKSPACE / "_scratch" / "chemex_v2_p5" / "cohort" / "cohort.json"


def _slug(value: str, limit: int = 36) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]+", "-", str(value or "")).strip("-_.")
    return (s or "unit")[:limit]


def _read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def _copy_asset(src: Any, dest: Path) -> bool:
    if not src:
        return False
    p = Path(str(src))
    if not p.is_file():
        return False
    dest.parent.mkdir(parents=True, exist_ok=True)
    if not dest.exists():
        try:
            p5_review._copy_or_link(p, dest)
        except Exception:
            try:
                shutil.copy2(p, dest)
            except Exception:
                return False
    return dest.is_file()


def _unit_rid(pid: str, label: str) -> str:
    return "P5-" + pid + "-" + _slug(label, 32)


def _missing_slots(u: dict[str, Any]) -> list[str]:
    out: list[str] = []
    if not u.get("hrms_result") or u.get("hrms_status") != "MATCH":
        out.append("hrms")
    if not u.get("product_smiles"):
        out.append("product_structure")
    if not u.get("reactant_smiles"):
        out.append("reactant_structure")
    return out


def _cohort_status(u: dict[str, Any]) -> tuple[str, str]:
    status = str(u.get("status") or "pending")
    if status == "converged" and not u.get("refresh_required"):
        return "draft", "candidate"
    return "needs_review", "needs_review"


def build_cohort_review_database(state_root: str | Path | None = None, review_root: str | Path | None = None,
                                 *, cohort_json: str | Path | None = None, force: bool = True) -> dict[str, Any]:
    state_root = Path(state_root or DEFAULT_STATE_ROOT).resolve()
    review_root = Path(review_root or DEFAULT_REVIEW_ROOT).resolve()
    p5_review._assert_review_root_safe(review_root)
    if not state_root.is_dir():
        raise FileNotFoundError(f"skill state root not found: {state_root}")
    if review_root.exists():
        if not force:
            raise FileExistsError(f"review root exists: {review_root}")
        shutil.rmtree(review_root)
    data_dir = review_root / "02_reactions"
    data_dir.mkdir(parents=True, exist_ok=True)
    cohort = _read_json(Path(cohort_json or DEFAULT_COHORT_JSON)) or {}
    expected_by_pid = {str(p.get("paper_id")): p for p in cohort.get("papers") or [] if isinstance(p, dict)}
    # Enrich state-ledger units with P4 audit findings, recrop history and (when
    # absent in state) review packets; the ledgers intentionally keep only the
    # compact state, while the M1 review DB has the full audit context.
    p4_out = WORKSPACE / "_scratch" / "chemex_v2_p4_vlm" / "out"
    p4_map: dict[tuple[str, str], dict[str, Any]] = {}
    p4_ctx: dict[str, dict[str, Any]] = {}
    if (p4_out / "p4_vlm.sqlite3").is_file():
        try:
            for cand in p5_review._load_p4_candidates(p4_out / "p4_vlm.sqlite3"):
                mm = cand.get("mapping") or {}
                p4_map[(str(cand.get("paper_id")), p5_review._label_text(mm))] = mm
            p4_ctx = p5_review._load_ledger_context(p4_out)
        except Exception:
            p4_map = {}; p4_ctx = {}

    states: list[tuple[Path, dict[str, Any]]] = []
    for pdir in sorted(state_root.iterdir()):
        sf = pdir / "state.json"
        if not sf.is_file():
            continue
        st = _read_json(sf)
        if isinstance(st, dict) and st.get("paper_id"):
            states.append((pdir, st))

    conn = store.connect(data_dir)
    generated_at = store.now_iso()
    paper_stats: dict[str, dict[str, Any]] = {}
    try:
        for pdir, st in states:
            pid = str(st.get("paper_id"))
            meta = st.get("meta") or {}
            units = st.get("units") or []
            docs = meta.get("documents") or []
            doc_meta: dict[str, dict[str, Any]] = {}
            # documents + PDFs
            for d in docs:
                if not isinstance(d, dict):
                    continue
                doc_id = str(d.get("doc_id") or "")
                if not doc_id:
                    continue
                pdf = d.get("pdf_path") or d.get("source_pdf") or d.get("source_path")
                p = Path(str(pdf or ""))
                if not p.is_absolute():
                    p = (WORKSPACE / p).resolve()
                if p.is_file():
                    rel = p5_review._workspace_relative(p, f"30_literature/pipeline/archive/external/{pid}/{p.name}")
                    p5_review._copy_or_link(p, review_root / rel)
                else:
                    continue
                sha = hashlib.sha256(p.read_bytes()).hexdigest()
                doc_meta[doc_id] = {"doc_id": doc_id, "doc_type": d.get("doc_type") or ("si" if "-si" in doc_id else "main"),
                                    "source_path": rel, "sha256": sha, "page_count": d.get("page_count")}
                conn.execute("INSERT OR REPLACE INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_key,parse_status,parser_version,error,parsed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (doc_id, pid, None, (expected_by_pid.get(pid) or {}).get("title"), doc_meta[doc_id]["doc_type"], rel, sha,
                              "p5-cohort-seed", "complete", "skill-state-import", None, None, generated_at))
            stats = {"paper_id": pid, "units": len(units), "candidate": 0, "needs_review": 0, "verified": 0, "rejected": 0,
                     "candidate_units": [], "needs_review_units": [], "stage": str(st.get("phase") or ""),
                     "expected": ((expected_by_pid.get(pid) or {}).get("expected_reaction_count") or {}).get("estimate")}
            for u in units:
                if not isinstance(u, dict):
                    continue
                label = str(u.get("label") or (u.get("aliases") or ["unit"])[0] or "unit")
                rid = _unit_rid(pid, label)
                review_status, seed_status = _cohort_status(u)
                p4m = p4_map.get((pid, label)) or {}
                extra_recrop = p5_review._recrop_history(p4m) if p4m else []
                extra_audit = p5_review._audit_payload(p4_ctx.get(pid, {}), p4m) if p4m else {}
                product = str(u.get("product_smiles") or "").strip() or None
                reactants = [str(x).strip() for x in (u.get("reactant_smiles") or []) if str(x).strip()]
                required_keys = ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes",
                                 "target_carbocycle_sizes", "author_ring_description", "ring_assignment")
                if product and reactants:
                    structure = {"reaction_smiles": ".".join(reactants) + ">>" + product,
                                 "reactants": reactants, "products": [product]}
                elif product:
                    structure = {"reaction_smiles": None, "reactants": [], "products": [product]}
                elif reactants:
                    structure = {"reaction_smiles": None, "reactants": reactants, "products": []}
                else:
                    structure = {"reaction_smiles": None, "reactants": [], "products": []}
                for k in required_keys:
                    structure[k] = None
                structure, sflags, sstatus = validate.validate_structure(structure)

                cond = dict(u.get("conditions") or {}) if isinstance(u.get("conditions"), dict) else {}
                hrms = dict(u.get("hrms_result") or {}) if isinstance(u.get("hrms_result"), dict) else {}
                if isinstance(hrms.get("deterministic_gate"), dict) and (hrms.get("formula_match") is None or hrms.get("calc_formula") is None):
                    hrms = dict(hrms["deterministic_gate"])
                if hrms.get("formula_match") is None and product:
                    target = (p4m.get("hrms_target") if p4m else None) or u.get("hrms_target") or {}
                    if target.get("observed_mz") is not None:
                        try:
                            from . import tool_cli
                            hrms = dict(tool_cli._check_hrms_one(product, target.get("observed_mz"), target.get("adduct") or "[M+H]+",
                                                              target.get("observed_formula"), target.get("ppm_tol") or 5.0, True))
                        except Exception:
                            pass
                visual = p5_review._visual_review(p4m) if p4m else None
                if not visual:
                    vr = dict(u.get("visual_review") or {}) if isinstance(u.get("visual_review"), dict) else None
                    if vr:
                        vr.setdefault("round", u.get("round_id"))
                    visual = vr
                hrms_status = u.get("hrms_status") or hrms.get("status")
                packet = u.get("review_packet") if isinstance(u.get("review_packet"), dict) else None
                if packet is None and p4m:
                    try:
                        packet = p5_review._normalise_review_packet(p4m, hrms, label)
                    except Exception:
                        packet = None
                if packet is not None and isinstance(hrms, dict):
                    packet = dict(packet)
                    packet.setdefault("mass_match", hrms.get("mass_match"))
                    packet.setdefault("formula_match", hrms.get("formula_match"))
                    packet.setdefault("delta_ppm", hrms.get("delta_ppm"))
                    packet.setdefault("formula_delta", p5_review._formula_delta(hrms.get("observed_formula"), hrms.get("calc_formula")) if hrms.get("formula_match") is False else {})
                missing = _missing_slots(u)
                flags = list(sflags) + [f"P5_COHORT_{str(u.get('status') or 'pending').upper()}"]
                if not reactants:
                    flags.append("REACTANT_SMILES_MISSING")
                if packet and packet.get("formula_match") is False:
                    flags.append("HRMS_FORMULA_MISMATCH")
                if u.get("refresh_required"):
                    flags.append("STRUCTURE_REFRESH_REQUIRED")
                if u.get("recrop_history"):
                    flags.append("RECROP_HISTORY_PRESENT")
                flags = sorted(set(flags))

                yield_raw = u.get("yield_raw")
                yield_value = u.get("yield_percent")
                payload = {
                    "schema": "chemex.reaction.v1.1", "tier": 1,
                    "entry_label": label, "reaction_title": (u.get("iupac_names") or [None])[0] or label,
                    "outcome": "product" if product else "not_reported",
                    "yield_raw": yield_raw, "yield_value": yield_value,
                    "yield_type": "isolated" if yield_value is not None else None,
                    "yield_scope": "single_step" if yield_value is not None else None,
                    "yield_lower": yield_value, "yield_upper": yield_value,
                    "conditions": cond, "selectivity": {"ee": None, "dr": None, "er": None, "regioselectivity": None},
                    "structure": structure, "flags": flags, "notes": "",
                    "reaction_role": "scope", "p5_review": {
                        "schema": "chemex.p5-review.v1", "candidate_status": seed_status,
                        "hrms_status": hrms_status, "hrms": hrms, "hrms_target": u.get("hrms_target") or {},
                        "structure_source": u.get("structure_source") or u.get("route_used") or ("pending" if not product else "skill state"),
                        "review_packet": packet, "audit": extra_audit or {}, "visual_review": visual,
                        "recrop_history": (u.get("recrop_history") or extra_recrop or []),
                        "round_id": int(u.get("round_id") or 1), "repair_count": int(u.get("repair_count") or 0),
                        "token_usage": {}, "missing_slots": missing,
                        "warnings": [str(x) for x in (u.get("gap_codes") or [])],
                        "source_note": "M3 cohort state-ledger import (skill_state.py): " + str(u.get("status") or "pending") + " / phase " + str(st.get("phase") or ""),
                        "cohort": {"phase": st.get("phase"), "unit_status": u.get("status"), "pending_action": u.get("pending_action"),
                                   "route": u.get("route_used"), "provenance": u.get("provenance"),
                                   "aliases": u.get("aliases") or [], "refresh_required": bool(u.get("refresh_required"))},
                        "imported_from": str(pdir / "state.json"), "imported_at": generated_at,
                    },
                }

                # assets
                assets_dir = data_dir / "p5_assets" / pid
                safe = _slug(label)
                cmp_src = u.get("compare_image")
                cmp_dest = assets_dir / f"{safe}_compare.png"
                compare_ok = _copy_asset(cmp_src, cmp_dest)
                ketcher_rel = p5_review._split_ketcher_panel(cmp_dest, assets_dir, safe, data_dir) if compare_ok else None
                crop_src = u.get("crop_path")
                if not crop_src:
                    # Pending scheme units carry their page crop (or 90-DPI page image) as visual anchor.
                    crop_src = u.get("page_image")
                crop_dest = assets_dir / f"{safe}_original.png"
                crop_ok = _copy_asset(crop_src, crop_dest)
                payload["p5_review"].update({
                    "compare_image": cmp_dest.relative_to(data_dir).as_posix() if compare_ok else None,
                    "compare_ketcher_image": ketcher_rel,
                    "original_crop": crop_dest.relative_to(data_dir).as_posix() if crop_ok else None,
                    "compare_missing": not compare_ok,
                    "original_crop_kind": "state_crop" if crop_ok else None,
                })

                doc_id = str(u.get("doc_id") or (next(iter(doc_meta), "")))
                if doc_id not in doc_meta:
                    doc_id = next(iter(doc_meta), "")
                conn.execute("INSERT OR REPLACE INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (rid, pid, None, doc_id, json.dumps(payload, ensure_ascii=False, sort_keys=True), None,
                              review_status, 0, payload["outcome"], yield_value, json.dumps(flags, ensure_ascii=False),
                              structure.get("structure_hash") or "", generated_at))

                # evidence rows (quotes + PDF anchors); no fabricated quote.
                ev_out: list[dict[str, Any]] = []
                for e in (u.get("evidence") or []):
                    if not isinstance(e, dict):
                        continue
                    quote = str(e.get("quote") or e.get("source_text") or "").strip()
                    page = e.get("page") or e.get("physical_page")
                    if not quote or not page:
                        continue
                    did = str(e.get("doc_id") or doc_id)
                    if did not in doc_meta:
                        continue
                    bbox = e.get("bbox") or e.get("bbox_pdf_points")
                    try:
                        bbox = [round(float(x), 3) for x in bbox] if isinstance(bbox, (list, tuple)) and len(bbox) == 4 else None
                    except Exception:
                        bbox = None
                    fp = p5_review._normalise_field_path(e.get("field_path"), quote)
                    ev_out.append({"doc_id": did, "physical_page": int(page), "bbox": json.dumps(bbox) if bbox else None,
                                   "evidence_type": str(e.get("source") or e.get("evidence_type") or "skill_state_evidence"),
                                   "source_text": quote[:6000], "crop_path": None, "field_path": fp,
                                   "quote_hash": p5_review._sha(quote), "created_at": generated_at})
                if not ev_out and doc_id and doc_meta.get(doc_id):
                    page = int(u.get("page") or 1)
                    quote = str(u.get("row_text") or u.get("stop_reason") or "待审单元：尚无逐字引文；请查看 PDF 原文页。")
                    ev_out.append({"doc_id": doc_id, "physical_page": page, "bbox": None, "evidence_type": "state_placeholder",
                                   "source_text": quote[:2000], "crop_path": None, "field_path": "entry",
                                   "quote_hash": p5_review._sha(quote + rid), "created_at": generated_at})
                for ev in ev_out:
                    conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                                 (rid, ev["doc_id"], ev["physical_page"], ev["bbox"], ev["evidence_type"], ev["source_text"],
                                  ev["crop_path"], ev["field_path"], ev["quote_hash"], ev["created_at"]))

                if review_status == "draft":
                    stats["candidate"] += 1; stats["candidate_units"].append(label)
                else:
                    stats["needs_review"] += 1; stats["needs_review_units"].append(label)
            conn.commit()
            paper_stats[pid] = stats
    finally:
        conn.close()

    review_root.joinpath("03_obsidian_vault").mkdir(parents=True, exist_ok=True)
    totals = Counter()
    for s in paper_stats.values():
        totals["units"] += s["units"]; totals["candidate"] += s["candidate"]; totals["needs_review"] += s["needs_review"]
    result = {"schema": "chemex.p5-cohort-review-import.v1", "generated_at": generated_at,
              "state_root": str(state_root), "review_root": str(review_root), "data_dir": str(data_dir),
              "papers": paper_stats, "papers_count": len(paper_stats), "totals": dict(totals),
              "production_untouched": True}
    (review_root / "cohort_import_manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the 10-paper P5 cohort review library from skill-state ledgers.")
    ap.add_argument("--state-root", default=str(DEFAULT_STATE_ROOT))
    ap.add_argument("--review-root", default=str(DEFAULT_REVIEW_ROOT))
    ap.add_argument("--cohort-json", default=str(DEFAULT_COHORT_JSON))
    ap.add_argument("--no-force", action="store_true")
    args = ap.parse_args(argv)
    res = build_cohort_review_database(args.state_root, args.review_root, cohort_json=args.cohort_json, force=not args.no_force)
    print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
