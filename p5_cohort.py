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


PRODUCTION_SNAPSHOT_PAPERS = frozenset({"W4401793206", "W2176528826"})
W440_HRMS_AUDIT = WORKSPACE / "60_reports" / "chemex_v2_phase1_20261218" / "w440_hrms_verification.json"


def _load_production_snapshot_data() -> dict[str, Any]:
    """Read-only snapshot of production docs/reactions/evidence + W440 phase1 HRMS audit."""
    out: dict[str, Any] = {"documents": {}, "reactions": {}, "evidence": {}, "hrms": {}, "hrms_by_label": {}}
    prod_db = WORKSPACE / "02_reactions" / "chemex.sqlite3"
    if prod_db.is_file():
        con = sqlite3.connect("file:" + str(prod_db) + "?mode=ro", uri=True)
        con.row_factory = sqlite3.Row
        try:
            for r in con.execute("SELECT * FROM documents"):
                out["documents"].setdefault(str(r["paper_id"]), []).append(dict(r))
            for r in con.execute("SELECT * FROM reactions"):
                rec = dict(r)
                for k in ("machine_payload", "reviewed_payload"):
                    if rec.get(k):
                        try: rec[k] = json.loads(rec[k])
                        except Exception: rec[k] = {}
                out["reactions"].setdefault(str(rec["paper_id"]), []).append(rec)
            for r in con.execute("SELECT * FROM evidence ORDER BY evidence_id"):
                rec = dict(r)
                try: rec["bbox"] = json.loads(rec["bbox"]) if rec.get("bbox") else None
                except Exception: rec["bbox"] = None
                out["evidence"].setdefault(str(rec["reaction_id"]), []).append(rec)
        finally:
            con.close()
    audit = _read_json(W440_HRMS_AUDIT) or {}
    for row in audit.get("rows") or []:
        if isinstance(row, dict) and row.get("reaction_id"):
            out["hrms"][str(row["reaction_id"])] = row
            if row.get("label"):
                out["hrms_by_label"][str(row["label"])] = row
    return out


def _prod_label(pid: str, payload: dict[str, Any], rid: str, hrms_row: dict[str, Any] | None) -> str:
    if hrms_row and hrms_row.get("label"):
        return str(hrms_row["label"])
    text = " ".join(str(x or "") for x in (payload.get("entry_label"), payload.get("reaction_title"), payload.get("reaction_smiles")))
    found = re.findall(r"(?<![A-Za-z0-9])(\d+[a-z]{1,2})(?![A-Za-z0-9])", text)
    if found:
        return found[0]
    return _slug(payload.get("entry_label") or rid, 24)


def _import_production_paper(*, pid: str, pdir: Path, expected: dict[str, Any], prod: dict[str, Any], data_dir: Path,
                             review_root: Path, conn: sqlite3.Connection, p4_map: dict[tuple[str, str], dict[str, Any]],
                             p4_ctx: dict[str, dict[str, Any]], generated_at: str) -> dict[str, Any]:
    """Import all production rows for a paper as unreviewed candidate snapshots.

    W440 gets current electron-corrected HRMS recheck on every row (phase1
    inventory is the observed record source); W217 keeps its benchmark
    baseline structure status.  This is older extraction, not a fresh P5 solve.
    """
    from . import tool_cli
    stats = {"paper_id": pid, "units": 0, "candidate": 0, "needs_review": 0, "verified": 0, "rejected": 0,
             "candidate_units": [], "needs_review_units": [], "stage": "production_snapshot",
             "expected": (expected.get("expected_reaction_count") or {}).get("estimate"),
             "source": "production_snapshot", "hrms_audited": 0, "full_slot_units": []}
    docs = prod["documents"].get(pid, [])
    docs_by_id: dict[str, str] = {}
    for d in docs:
        doc_id = str(d.get("doc_id") or "")
        if not doc_id:
            continue
        src = WORKSPACE / str(d.get("source_path") or "")
        if not src.is_file():
            continue
        rel = p5_review._workspace_relative(src, f"30_literature/pipeline/archive/external/{pid}/{src.name}")
        p5_review._copy_or_link(src, review_root / rel)
        docs_by_id[doc_id] = rel
        conn.execute("INSERT OR REPLACE INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_key,parse_status,parser_version,error,parsed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (doc_id, pid, d.get("doi"), d.get("title"), d.get("doc_type"), rel, d.get("document_sha256") or "",
                      "p5-cohort-seed", "complete", "production-snapshot-import", None, d.get("parsed_at"), generated_at))
    rows = sorted(prod["reactions"].get(pid, []), key=lambda r: str(r.get("reaction_id")))
    for rec in rows:
        rid = str(rec["reaction_id"])
        payload = copy.deepcopy(rec.get("reviewed_payload") or rec.get("machine_payload") or {})
        if not isinstance(payload, dict):
            payload = {}
        hrms_row = prod["hrms"].get(rid) if pid == "W4401793206" else None
        label = _prod_label(pid, payload, rid, hrms_row)
        p4m = p4_map.get((pid, label)) or {}
        gate: dict[str, Any] = {}
        target: dict[str, Any] = {}
        hrms_status: str | None = None
        if hrms_row:
            try:
                gate = dict(tool_cli._check_hrms_one(hrms_row.get("smiles"), hrms_row.get("found"), hrms_row.get("ion_type") or "[M+H]+",
                                                       hrms_row.get("formula"), 5.0, True))
                hrms_status = gate.get("status")
            except Exception:
                gate = {}
            target = {"observed_mz": hrms_row.get("found"), "adduct": hrms_row.get("ion_type") or "[M+H]+",
                      "observed_formula": hrms_row.get("formula"), "ppm_tol": 5.0,
                      "doc_id": f"{pid}-si" if str(hrms_row.get("page")) else None,
                      "page": hrms_row.get("page"), "quote": hrms_row.get("raw_text"),
                      "source": "phase1 w440_hrms_verification + current electron-corrected check-hrms"}
            stats["hrms_audited"] += 1
        elif isinstance((p4m.get("structure_loop") or {}).get("hrms"), dict):
            gate = dict((p4m.get("structure_loop") or {})["hrms"])
            hrms_status = gate.get("status")
            target = dict(p4m.get("hrms_target") or {})
        packet = None
        if p4m:
            try:
                packet = p5_review._normalise_review_packet(p4m, gate, label)
            except Exception:
                packet = None
        if packet is None and gate and gate.get("status") not in {None, "MATCH"}:
            try:
                packet = p5_review._normalise_review_packet({}, gate, label)
            except Exception:
                packet = None
        if packet is not None and hrms_row and hrms_row.get("raw_text"):
            packet.setdefault("evidence_ref", {"doc_id": target.get("doc_id") or f"{pid}-si", "page": hrms_row.get("page"),
                                                "bbox": hrms_row.get("bbox_pdf_points"), "quote": hrms_row.get("raw_text"),
                                                "record_id": hrms_row.get("record_id")})
            packet.setdefault("evidence_refs", [packet["evidence_ref"]])
        structure = payload.get("structure") if isinstance(payload.get("structure"), dict) else {}
        flags = [str(x) for x in (payload.get("flags") or []) if str(x)]
        unresolved = str(structure.get("structure_status") or "") in {"unresolved", "invalid", "partial"} or not structure.get("reaction_smiles")
        if pid == "W4401793206":
            needs = bool(gate) and gate.get("status") != "MATCH"
        else:
            needs = unresolved
        if needs:
            review_status = "needs_review"
        else:
            review_status = "draft"
        reactants = [str(x) for x in (structure.get("reactants") or []) if str(x).strip()]
        missing: list[str] = []
        if not gate or (gate.get("status") != "MATCH"):
            missing.append("hrms")
        if not structure.get("products"):
            missing.append("product_structure")
        if not reactants:
            missing.append("reactant_structure")
        extra_audit = p5_review._audit_payload(p4_ctx.get(pid, {}), p4m) if p4m else {}
        extra_recrop = p5_review._recrop_history(p4m) if p4m else []
        visual = p5_review._visual_review(p4m) if p4m else None
        if p4m and p4m.get("structure_source"):
            source = str(p4m.get("structure_source"))
        elif pid == "W4401793206":
            source = "production P2/P3 snapshot (reactants>>products; phase1 HRMS audit recheck)"
        else:
            source = "production snapshot (W217 benchmark baseline; no fresh P5 solve)"
        compound_flags = set(flags) | {"P5_PRODUCTION_SNAPSHOT"}
        if packet and packet.get("formula_match") is False:
            compound_flags.add("HRMS_FORMULA_MISMATCH")
        if gate and gate.get("status") == "MISMATCH" and gate.get("mass_match") is False:
            compound_flags.add("HRMS_MASS_MISMATCH")
        if not gate:
            compound_flags.add("NO_HRMS_AUDIT")
        if not reactants:
            compound_flags.add("REACTANT_SMILES_MISSING")
        if extra_recrop:
            compound_flags.add("RECROP_HISTORY_PRESENT")
        payload["flags"] = sorted(compound_flags)
        payload.setdefault("tier", 2)
        payload["p5_review"] = {
            "schema": "chemex.p5-review.v1", "candidate_status": "needs_review" if needs else "candidate",
            "hrms_status": hrms_status, "hrms": gate, "hrms_target": target,
            "structure_source": source, "review_packet": packet, "audit": extra_audit or {},
            "visual_review": visual, "recrop_history": extra_recrop,
            "round_id": int(p4m.get("round_id") or 1), "repair_count": int(p4m.get("repair_count") or 0),
            "token_usage": {}, "missing_slots": missing, "warnings": [],
            "source_note": "M3-B production snapshot import: existing extraction (not a fresh P5 Skill solve). " +
                           ("W440 49-row phase1 HRMS audit rechecked electron-corrected; 3 formula conflicts remain needs_review." if pid == "W4401793206"
                            else "W217 26-row benchmark baseline; product-only/unresolved rows flagged."),
            "cohort": {"phase": "production_snapshot", "unit_status": "production_snapshot", "pending_action": None,
                       "source": "production_snapshot", "label": label},
            "imported_from": "02_reactions/chemex.sqlite3 snapshot", "imported_at": generated_at,
        }
        # Assets: reuse production evidence crops as original PDF evidence; no compare image.
        assets_dir = data_dir / "p5_assets" / pid
        ev_rows = prod["evidence"].get(rid, [])
        first_crop = None
        for ev in ev_rows:
            crop = ev.get("crop_path")
            if crop:
                src_crop = WORKSPACE / "02_reactions" / str(crop)
                dest_crop = data_dir / str(crop)
                if src_crop.is_file():
                    p5_review._copy_or_link(src_crop, dest_crop)
                    if first_crop is None:
                        first_crop = str(crop)
        payload["p5_review"].update({
            "compare_image": None, "compare_ketcher_image": None, "compare_missing": True,
            "original_crop": first_crop, "original_crop_kind": "production_evidence" if first_crop else None,
        })
        doc_id = str((rec.get("doc_id") or "") or next(iter(docs_by_id), ""))
        if doc_id not in docs_by_id:
            doc_id = next(iter(docs_by_id), "")
        conn.execute("INSERT OR REPLACE INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, pid, None, doc_id, json.dumps(payload, ensure_ascii=False, sort_keys=True), None,
                      review_status, 0, payload.get("outcome") or "product", payload.get("yield_value"),
                      json.dumps(payload["flags"], ensure_ascii=False), str(structure.get("structure_hash") or ""), generated_at))
        # Production evidence rows (verbatim, with original crop paths)
        for ev in ev_rows:
            did = str(ev.get("doc_id") or "")
            if did not in docs_by_id:
                continue
            bbox = ev.get("bbox")
            bbox_s = json.dumps(bbox, ensure_ascii=False) if isinstance(bbox, (list, tuple)) else (bbox if isinstance(bbox, str) else None)
            text = str(ev.get("source_text") or "")
            qh = str(ev.get("quote_hash") or "") or p5_review._sha(text)
            conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (rid, did, ev.get("physical_page"), bbox_s, ev.get("evidence_type") or "production_evidence", text,
                          ev.get("crop_path"), ev.get("field_path") or "", qh, ev.get("created_at") or generated_at))
        # Phase1 HRMS audit raw_text is the verbatim HRMS evidence for every W440 row (incl. 3am/3ao/3oi).
        if hrms_row and hrms_row.get("raw_text") and hrms_row.get("page"):
            did = f"{pid}-si"
            if did in docs_by_id:
                bbox = hrms_row.get("bbox_pdf_points")
                conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (rid, did, int(hrms_row["page"]), json.dumps(bbox, ensure_ascii=False) if isinstance(bbox, (list, tuple)) else None,
                              "hrms_record", str(hrms_row["raw_text"])[:6000], None, "hrms", p5_review._sha(str(hrms_row["raw_text"])), generated_at))
        # Add P4 evidence refs (HRMS/characterization) for 3ae/3oi focus rows.
        for e in (p4m.get("evidence_refs") or []):
            if not isinstance(e, dict):
                continue
            did = str(e.get("doc_id") or "")
            if did not in docs_by_id or not e.get("quote") or not e.get("page"):
                continue
            text = str(e.get("quote") or "")
            bbox = e.get("bbox_pdf_points") or e.get("bbox")
            bbox_s = json.dumps(bbox, ensure_ascii=False) if isinstance(bbox, (list, tuple)) else None
            conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (rid, did, int(e["page"]), bbox_s, "p4_evidence_ref", text[:6000], None,
                          p5_review._normalise_field_path(e.get("field_path"), text), p5_review._sha(text), generated_at))
        if not ev_rows and not p4m.get("evidence_refs") and doc_id:
            conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (rid, doc_id, 1, None, "state_placeholder", "生产快照行（尚无逐字引文）；请在 PDF 原文核对。", None, "entry", p5_review._sha("prod:" + rid), generated_at))
        stats["units"] += 1
        if needs:
            stats["needs_review"] += 1; stats["needs_review_units"].append(label)
        else:
            stats["candidate"] += 1; stats["candidate_units"].append(label)
        # full-slot check (same definition as baseline metrics)
        if payload.get("yield_raw") and (payload.get("conditions") or {}) and structure.get("reaction_smiles") and reactants and structure.get("products"):
            stats["full_slot_units"].append(label)
    conn.commit()
    return stats


P3_W2029_DIR = WORKSPACE / "_scratch" / "chemex_v2_p3_slim" / "e2e" / "W2029042971" / "units"


def _import_p3_w2029(*, pid: str, pdir: Path, st: dict[str, Any], expected: dict[str, Any], data_dir: Path,
                     review_root: Path, conn: sqlite3.Connection, generated_at: str) -> dict[str, Any]:
    """Import the 31 P3 e2e W2029 units (OPSIN/OCSR P3 ledger, not fresh P5).

    P3 units carry products, partial reactants, conditions text and verbatim
    evidence; they are imported as candidate/needs_review snapshots so W2029 is
    reviewable in the unified workbench.  They are clearly marked P3 cache.
    """
    units = []
    for fp in sorted(P3_W2029_DIR.glob("*.json")):
        try:
            u = json.loads(fp.read_text(encoding="utf-8"))
            if isinstance(u, dict) and u.get("reaction_id"):
                units.append(u)
        except Exception:
            continue
    stats = {"paper_id": pid, "units": 0, "candidate": 0, "needs_review": 0, "verified": 0, "rejected": 0,
             "candidate_units": [], "needs_review_units": [], "stage": "p3_e2e_snapshot",
             "expected": (expected.get("expected_reaction_count") or {}).get("estimate"),
             "source": "p3_e2e_snapshot", "full_slot_units": []}
    docs = (st.get("meta") or {}).get("documents") or []
    docs_by_id: dict[str, str] = {}
    for d in docs:
        if not isinstance(d, dict):
            continue
        doc_id = str(d.get("doc_id") or "")
        if not doc_id:
            continue
        pdf = Path(str(d.get("pdf_path") or d.get("source_pdf") or d.get("source_path") or ""))
        if not pdf.is_absolute():
            pdf = (WORKSPACE / pdf).resolve()
        if not pdf.is_file():
            continue
        rel = p5_review._workspace_relative(pdf, f"30_literature/pipeline/archive/external/{pid}/{pdf.name}")
        p5_review._copy_or_link(pdf, review_root / rel)
        docs_by_id[doc_id] = rel
        conn.execute("INSERT OR REPLACE INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_key,parse_status,parser_version,error,parsed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (doc_id, pid, None, expected.get("title"), d.get("doc_type") or ("si" if "-si" in doc_id else "main"), rel,
                      hashlib.sha256(pdf.read_bytes()).hexdigest(), "p5-cohort-seed", "complete", "p3-e2e-import", None, None, generated_at))
    for u in units:
        rid = str(u["reaction_id"])
        m = u.get("mapping") or {}
        label = str(m.get("product_label") or m.get("entry") or rid)
        product = str(u.get("product_smiles") or "").strip() or None
        reactants = [str(x).strip() for x in (u.get("reactant_smiles") or []) if str(x).strip()]
        required_keys = ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes",
                         "target_carbocycle_sizes", "author_ring_description", "ring_assignment")
        if product and reactants:
            structure = {"reaction_smiles": ".".join(reactants) + ">>" + product, "reactants": reactants, "products": [product]}
        elif product:
            structure = {"reaction_smiles": None, "reactants": [], "products": [product]}
        elif reactants:
            structure = {"reaction_smiles": None, "reactants": reactants, "products": []}
        else:
            structure = {"reaction_smiles": None, "reactants": [], "products": []}
        for k in required_keys:
            structure[k] = None
        structure, sflags, _ = validate.validate_structure(structure)
        cond_raw = m.get("conditions") if isinstance(m.get("conditions"), dict) else {}
        cond = {
            "solvent": cond_raw.get("solvent"),
            "temperature_c": None, "time_h": None,
            "temperature_text": cond_raw.get("temperature"), "time_text": cond_raw.get("time"),
            "atmosphere": cond_raw.get("atmosphere"),
            "reagents": [str(x) for x in (cond_raw.get("reagents") or []) if str(x).strip()],
            "catalyst": cond_raw.get("catalyst"),
            "quantities": cond_raw.get("quantities"),
            "workup": cond_raw.get("workup"),
            "notes": m.get("scheme_key_raw") or cond_raw.get("experimentalBasis"),
        }
        hraw = m.get("hrms") if isinstance(m.get("hrms"), dict) else {}
        gate = dict(hraw.get("check_result") or {}) if isinstance(hraw.get("check_result"), dict) else dict(hraw or {})
        hrms_status = gate.get("status") or u.get("hrms_status")
        if str(hrms_status or "").lower() in {"not_applicable", "unverified_no_smiles", "no_hrms", "missing"}:
            gate = {}; hrms_status = None
        if hrms_status and not gate.get("status"):
            gate["status"] = hrms_status
        target = {"observed_mz": hraw.get("observed_mz"), "adduct": hraw.get("adduct") or "[M+H]+",
                  "observed_formula": hraw.get("observed_formula"), "ppm_tol": hraw.get("ppm_tol") or 5.0,
                  "quote": hraw.get("raw"), "source": "p3_e2e mapping.hrms"}
        packet = None
        if gate and gate.get("status") not in {None, "MATCH"}:
            try:
                packet = p5_review._normalise_review_packet({}, gate, label)
                if hraw.get("raw"):
                    packet.setdefault("evidence_ref", {"doc_id": str(u.get("doc_id") or ""), "page": u.get("page"),
                                                       "bbox": u.get("bbox_points"), "quote": hraw.get("raw")})
            except Exception:
                packet = None
        needs = str(u.get("status") or "") != "candidate" or not product
        flags = list(sflags) + [str(x) for x in (u.get("warnings") or []) if str(x)] + ["P5_P3_E2E_SNAPSHOT"]
        if not product:
            flags.append("PRODUCT_STRUCTURE_MISSING")
        if not reactants:
            flags.append("REACTANT_SMILES_MISSING")
        if gate and gate.get("status") == "MISMATCH":
            flags.append("HRMS_MISMATCH")
        if packet and packet.get("formula_match") is False:
            flags.append("HRMS_FORMULA_MISMATCH")
        flags = sorted(set(flags))
        missing = []
        if not gate or gate.get("status") != "MATCH":
            missing.append("hrms")
        if not product:
            missing.append("product_structure")
        if not reactants:
            missing.append("reactant_structure")
        obj0 = (u.get("objects") or [{}])[0] if isinstance(u.get("objects"), list) and u.get("objects") else {}
        payload = {
            "schema": "chemex.reaction.v1.1", "tier": 1, "entry_label": label,
            "reaction_title": obj0.get("name") or m.get("entry") or label,
            "outcome": "product" if product else "not_reported",
            "yield_raw": m.get("yield_raw"), "yield_value": m.get("yield_percent"),
            "yield_type": "isolated" if m.get("yield_percent") is not None else None,
            "yield_scope": "single_step" if m.get("yield_percent") is not None else None,
            "conditions": cond, "selectivity": {"ee": None, "dr": None, "er": None, "regioselectivity": None},
            "structure": structure, "flags": flags, "notes": "; ".join(str(x) for x in (m.get("notes") or []) if str(x)),
            "reaction_role": "scope",
        }
        # evidence + crop
        assets_dir = data_dir / "p5_assets" / pid
        safe = _slug(label)
        crop_src = u.get("crop_path")
        crop_dest = assets_dir / f"{safe}_original.png"
        crop_ok = _copy_asset(crop_src, crop_dest)
        payload["p5_review"] = {
            "schema": "chemex.p5-review.v1", "candidate_status": "needs_review" if needs else "candidate",
            "hrms_status": hrms_status, "hrms": gate, "hrms_target": target,
            "structure_source": "p3_e2e_snapshot (P3 OPSIN/OCSR ledger; not fresh P5 solve)",
            "review_packet": packet, "audit": {}, "visual_review": None, "recrop_history": [],
            "round_id": 1, "repair_count": 0, "token_usage": {}, "missing_slots": missing,
            "warnings": [str(x) for x in (m.get("gap_codes") or [])],
            "source_note": "M3-B P3 e2e W2029 snapshot import: older P3 OPSIN/OCSR ledger; some HRMS mismatches require review; not fresh P5 Ketcher re-solve.",
            "cohort": {"phase": "p3_e2e_snapshot", "unit_status": u.get("status"), "pending_action": None,
                       "source": "p3_e2e_snapshot", "label": label},
            "imported_from": str(P3_W2029_DIR), "imported_at": generated_at,
            "compare_image": None, "compare_ketcher_image": None, "compare_missing": True,
            "original_crop": crop_dest.relative_to(data_dir).as_posix() if crop_ok else None,
            "original_crop_kind": "p3_e2e_crop" if crop_ok else None,
        }
        doc_id = str(u.get("doc_id") or (next(iter(docs_by_id), "")))
        if doc_id not in docs_by_id:
            doc_id = next(iter(docs_by_id), "")
        conn.execute("INSERT OR REPLACE INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                     (rid, pid, None, doc_id, json.dumps(payload, ensure_ascii=False, sort_keys=True), None,
                      "needs_review" if needs else "draft", 0, payload["outcome"], payload.get("yield_value"),
                      json.dumps(flags, ensure_ascii=False), str(structure.get("structure_hash") or ""), generated_at))
        evrows = list(u.get("evidence_refs") or [])
        if hraw.get("raw") and not any(str(e.get("quote") or "") == str(hraw.get("raw")) for e in evrows if isinstance(e, dict)):
            evrows.append({"doc_id": doc_id, "page": u.get("page"), "bbox": u.get("bbox_points"), "quote": hraw.get("raw"), "field_path": "hrms"})
        for e in evrows:
            if not isinstance(e, dict):
                continue
            did = str(e.get("doc_id") or doc_id)
            if did not in docs_by_id or not e.get("page") or not e.get("quote"):
                continue
            text = str(e.get("quote") or "")
            bbox = e.get("bbox") or e.get("bbox_pdf_points")
            bbox_s = json.dumps(bbox, ensure_ascii=False) if isinstance(bbox, (list, tuple)) else None
            conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                         (rid, did, int(e["page"]), bbox_s, "p3_e2e_evidence", text[:6000], None,
                          p5_review._normalise_field_path(e.get("field_path"), text), p5_review._sha(text), generated_at))
        stats["units"] += 1
        if needs:
            stats["needs_review"] += 1; stats["needs_review_units"].append(label)
        else:
            stats["candidate"] += 1; stats["candidate_units"].append(label)
        if payload.get("yield_raw") and cond and structure.get("reaction_smiles") and reactants and product:
            stats["full_slot_units"].append(label)
    conn.commit()
    return stats


def build_cohort_review_database(state_root: str | Path | None = None, review_root: str | Path | None = None,
                                 *, cohort_json: str | Path | None = None, force: bool = True,
                                 include_production: bool = False, include_p3_w2029: bool = False) -> dict[str, Any]:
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

    prod: dict[str, Any] = {"documents": {}, "reactions": {}, "evidence": {}, "hrms": {}, "hrms_by_label": {}}
    if include_production:
        prod = _load_production_snapshot_data()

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
            if include_production and pid in PRODUCTION_SNAPSHOT_PAPERS and prod["reactions"].get(pid):
                paper_stats[pid] = _import_production_paper(
                    pid=pid, pdir=pdir, expected=expected_by_pid.get(pid) or {}, prod=prod, data_dir=data_dir,
                    review_root=review_root, conn=conn, p4_map=p4_map, p4_ctx=p4_ctx, generated_at=generated_at)
                continue
            if include_p3_w2029 and pid == "W2029042971" and P3_W2029_DIR.is_dir():
                paper_stats[pid] = _import_p3_w2029(
                    pid=pid, pdir=pdir, st=st, expected=expected_by_pid.get(pid) or {}, data_dir=data_dir,
                    review_root=review_root, conn=conn, generated_at=generated_at)
                continue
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
                unit_gap = None
                if isinstance(packet, dict) and packet.get("kind") == "unit_gap":
                    unit_gap = packet; packet = None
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
                        "review_packet": packet, "unit_gap": unit_gap, "audit": extra_audit or {}, "visual_review": visual,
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
              "include_production_snapshots": bool(include_production), "include_p3_w2029": bool(include_p3_w2029),
              "production_untouched": True}
    (review_root / "cohort_import_manifest.json").write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build the 10-paper P5 cohort review library from skill-state ledgers.")
    ap.add_argument("--state-root", default=str(DEFAULT_STATE_ROOT))
    ap.add_argument("--review-root", default=str(DEFAULT_REVIEW_ROOT))
    ap.add_argument("--cohort-json", default=str(DEFAULT_COHORT_JSON))
    ap.add_argument("--no-force", action="store_true")
    ap.add_argument("--include-production-snapshots", action="store_true",
                    help="replace W440/W217 state placeholders with all existing production rows (unreviewed snapshots)")
    ap.add_argument("--include-p3-w2029", action="store_true",
                    help="replace W2029 state placeholders with the 31 P3 e2e ledger snapshots")
    args = ap.parse_args(argv)
    res = build_cohort_review_database(args.state_root, args.review_root, cohort_json=args.cohort_json,
                                       force=not args.no_force, include_production=args.include_production_snapshots,
                                       include_p3_w2029=args.include_p3_w2029)
    print(json.dumps(res, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
