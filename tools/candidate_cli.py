from __future__ import annotations
from chemex.tools import candidate_store as candidates
import argparse, base64, hashlib, json, math, mimetypes, os, re, shutil, socket, sqlite3, subprocess, tempfile, threading, time, uuid
from pathlib import Path
from rdkit import Chem
from chemex.tools.tool_cli import (
    CliError,
    PROD_DB,
    _batch_summary,
    _error_result,
    _in_prod_tree,
    _load_batch,
    _ok_result,
)


# 7. save-candidate: hard-gated idempotent write to an isolated database
def _isolated_db(path):
    target = Path(path).resolve(); prod = PROD_DB.resolve(); same = _in_prod_tree(target)
    if not same and target.exists() and prod.exists():
        try: same = os.path.samefile(target, prod)
        except OSError: pass
    if same: raise CliError("PRODUCTION_DB_FORBIDDEN", f"refusing to write production database tree: {prod.parent}", {"db": str(target)})
    return target
def _check_smiles(field, value):
    if value is None or value == "": return []
    values = [value] if isinstance(value, str) else value
    if not isinstance(values, list): raise CliError("INVALID_SMILES", f"{field} must be a string or list", {"field": field})
    out = []
    for s in values:
        if not isinstance(s, str) or not s.strip(): raise CliError("INVALID_SMILES", f"{field} contains an empty/non-string SMILES", {"field": field})
        if Chem.MolFromSmiles(s) is None: raise CliError("INVALID_SMILES", f"RDKit rejected {field}: {s}", {"field": field, "value": s})
        out.append(s)
    return out
def _check_evidence(data):
    ev = data.get("evidence_refs")
    def valid(e):
        if not isinstance(e, dict) or not str(e.get("doc_id") or "").strip(): return False
        try: return int(e.get("page")) >= 1
        except (TypeError, ValueError): return False
    if not isinstance(ev, list) or not any(valid(e) for e in ev): raise CliError("EVIDENCE_REQUIRED", "at least one evidence_ref with doc_id and positive page is required")
    return ev
def _prepare_candidate(data):
    if not isinstance(data, dict): raise CliError("INVALID_INPUT_JSON", "input must be a JSON object")
    product = _check_smiles("product_smiles", data.get("product_smiles")); reactant = _check_smiles("reactant_smiles", data.get("reactant_smiles")); ev = _check_evidence(data)
    reaction_id = str(data.get("reaction_id") or "").strip()
    if not reaction_id: raise CliError("REACTION_ID_REQUIRED", "reaction_id is required")
    status = str(data.get("status") or "candidate"); wraw = data.get("warnings") or []; warnings = list(wraw) if isinstance(wraw, list) else [wraw]; hm = data.get("hrms_status"); hm_txt = str(hm).strip() if hm is not None else None
    if (hm_txt or "").upper() in {"MISMATCH", "HRMS_MISMATCH"}:
        status = "needs_review"
        if "HRMS_MISMATCH_LOCKED_NEEDS_REVIEW" not in warnings: warnings.append("HRMS_MISMATCH_LOCKED_NEEDS_REVIEW")
    if status not in candidates.CANDIDATE_STATUSES: raise CliError("INVALID_STATUS", f"invalid candidate status: {status}")
    mapping = data.get("mapping") or {}
    if not isinstance(mapping, dict): raise CliError("INVALID_MAPPING", "mapping must be a JSON object")
    mapping = dict(mapping); mapping["evidence_refs"] = ev
    if data.get("product_smiles") not in (None, ""): mapping["product_smiles"] = data.get("product_smiles")
    if data.get("reactant_smiles") not in (None, ""): mapping["reactant_smiles"] = data.get("reactant_smiles")
    objects = data.get("objects")
    if objects is None: objects = [{"smiles": s, "role": "product"} for s in product]
    if not isinstance(objects, list): raise CliError("INVALID_OBJECTS", "objects must be a JSON list")
    reaction_smiles = data.get("reaction_smiles")
    if not reaction_smiles and product and reactant: reaction_smiles = ".".join(reactant) + ">>" + ".".join(product)
    ev0 = next(e for e in ev if isinstance(e, dict) and str(e.get("doc_id") or "").strip() and str(e.get("page") or "").strip())
    page = data.get("page") if data.get("page") is not None else ev0.get("page")
    confidence = data.get("confidence")
    try:
        page = int(page) if page is not None else None
        confidence = float(confidence) if confidence is not None else None
    except (TypeError, ValueError): raise CliError("INVALID_CANDIDATE", "page must be an integer and confidence numeric")
    record = {"candidate_id": data.get("candidate_id") or None, "reaction_id": reaction_id, "paper_id": data.get("paper_id"), "doc_id": data.get("doc_id") or ev0.get("doc_id"), "page": page, "bbox_norm": data.get("bbox_norm"), "bbox_points": data.get("bbox_points"), "crop_path": data.get("crop_path"), "provider": data.get("provider") or "dsh-skill", "model_version": data.get("model_version"), "input_sha256": data.get("input_sha256"), "objects": objects, "reaction_smiles": reaction_smiles, "mapping": mapping, "hrms_status": hm_txt, "confidence": confidence, "status": status, "warnings": warnings}
    return record, ev
def _cmd_save(args):
    if args.batch is not None: return _cmd_save_batch(args)
    db = _isolated_db(args.db)
    if not args.input: raise CliError("BAD_ARGS", "--input is required")
    src = Path(args.input).resolve()
    if not src.is_file(): raise CliError("INPUT_NOT_FOUND", f"input not found: {src}")
    try: data = json.loads(src.read_text(encoding="utf-8"))
    except Exception as exc: raise CliError("INVALID_INPUT_JSON", f"{type(exc).__name__}: {exc}")
    record, ev = _prepare_candidate(data)
    try:
        db.parent.mkdir(parents=True, exist_ok=True); conn = sqlite3.connect(str(db)); conn.row_factory = sqlite3.Row
    except Exception as exc: raise CliError("DB_OPEN_FAILED", f"{type(exc).__name__}: {exc}")
    try:
        has_table = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='structure_candidates'").fetchone()[0] > 0
        before = conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] if has_table else 0
        try: cid = candidates.insert_candidate(conn, record)
        except ValueError as exc: raise CliError("INVALID_CANDIDATE", str(exc))
        after = conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0]; row = conn.execute("SELECT status, hrms_status FROM structure_candidates WHERE candidate_id=?", (cid,)).fetchone()
    finally: conn.close()
    return {"candidate_id": cid, "status": row["status"], "hrms_status": row["hrms_status"], "created": after > before, "db": str(db), "evidence_count": len(ev)}
def _cmd_save_batch(args):
    db = _isolated_db(args.db); items = _load_batch(args.batch); results = [None] * len(items); prepared = []
    for i, item in enumerate(items):
        try: prepared.append((i, item, *_prepare_candidate(item)))
        except Exception as exc: results[i] = _error_result(i, item, exc)
    if not prepared: return _batch_summary(results)
    try:
        db.parent.mkdir(parents=True, exist_ok=True); conn = sqlite3.connect(str(db)); conn.row_factory = sqlite3.Row
    except Exception as exc: raise CliError("DB_OPEN_FAILED", f"{type(exc).__name__}: {exc}")
    try:
        try:
            candidates.ensure_candidate_schema(conn); conn.execute("BEGIN IMMEDIATE")
        except Exception as exc: raise CliError("DB_OPEN_FAILED", f"{type(exc).__name__}: {exc}")
        for i, item, record, ev in prepared:
            conn.execute("SAVEPOINT cand_item")
            try:
                before = conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0]
                try: cid = candidates.insert_candidate(conn, record, commit=False)
                except ValueError as exc: raise CliError("INVALID_CANDIDATE", str(exc))
                after = conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0]
                row = conn.execute("SELECT status, hrms_status FROM structure_candidates WHERE candidate_id=?", (cid,)).fetchone()
                conn.execute("RELEASE SAVEPOINT cand_item")
                results[i] = _ok_result(i, item, {"candidate_id": cid, "status": row["status"], "hrms_status": row["hrms_status"], "created": after > before, "db": str(db), "evidence_count": len(ev)})
            except Exception as exc:
                try: conn.execute("ROLLBACK TO SAVEPOINT cand_item"); conn.execute("RELEASE SAVEPOINT cand_item")
                except Exception: pass
                results[i] = _error_result(i, item, exc)
        conn.commit()
    except CliError: raise
    except Exception as exc:
        try: conn.rollback()
        except Exception: pass
        raise CliError("DB_WRITE_FAILED", f"{type(exc).__name__}: {exc}")
    finally: conn.close()
    return _batch_summary(results)
