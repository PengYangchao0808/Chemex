"""ChemEx V2 Phase 1 enrichment and audit helpers (Docling -> ReactionSeek/HRMS).

All functions are explicit about write scope:
* ``apply_w217_enrichment`` only updates W217 revision-0 / unreviewed rows;
* ``verify_w440_hrms`` is audit-only (reads the protected reviewed_payload);
* ``w440_table1_proposal`` is audit-only (does not overwrite reviewed_payload);
* ``apply_docling_document_keys`` only points documents at the new content-addressed
  Docling cache entries.
"""
from __future__ import annotations
import copy, json, re, sqlite3
from collections import Counter
from pathlib import Path
from typing import Any

from . import cache, chem, cross_doc, gates, hrms, legacy, store, table_conditions, validate
from .util import now_iso, sha256_text


def reaction_label(payload: dict[str, Any]) -> str | None:
    for field in ("entry_label", "reaction_title"):
        s = str(payload.get(field) or "")
        m = re.search(r"(?<![A-Za-z0-9])(\d{1,2}[a-z]{1,2})(?![A-Za-z0-9])", s)
        if m: return m.group(1)
    return None


def _active(row: dict[str, Any]) -> dict[str, Any]:
    return json.loads(row["reviewed_payload"] if row.get("reviewed_payload") else row["machine_payload"])


def _pdf_path(data_dir: Path, source_path: str) -> Path:
    p = Path(source_path)
    return p if p.is_absolute() else (data_dir.parent / p).resolve()


def insert_v2_evidence(conn: sqlite3.Connection, data_dir: str | Path, *, reaction_id: str, doc_id: str,
                       pdf_path: str | Path, page: int, bbox: list[float], quote: str, field_path: str,
                       evidence_type: str, now: str, tag: str = "") -> int:
    """Insert one top-left-point bbox evidence row + crop; returns 1 if newly inserted."""
    data_dir = Path(data_dir); quote = str(quote or "").strip()
    if not quote or not bbox or len(bbox) != 4: return 0
    qh = sha256_text(quote); suffix = re.sub(r"[^a-z0-9]+", "-", (tag or field_path).lower()).strip("-")[:40]
    crop_rel = f"assets/crops/{reaction_id}/v2-{doc_id}-p{int(page)}-{qh[:8]}" + (f"-{suffix}" if suffix else "") + ".png"
    crop_abs = data_dir / crop_rel
    if not crop_abs.is_file():
        try: cache.crop_region(Path(pdf_path), int(page), [float(x) for x in bbox], crop_abs, padding=4.0, zoom=2.0)
        except Exception: crop_rel = None
    cur = conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (reaction_id, doc_id, int(page), json.dumps([float(x) for x in bbox]), evidence_type, quote, crop_rel, field_path, qh, now))
    return int(cur.rowcount or 0)


def _as_dicts(rows):
    return [dict(r) for r in rows]


def compute_metrics(conn: sqlite3.Connection) -> dict[str, Any]:
    """Read-only gate/evidence/condition metrics over the current reactions table."""
    reactions = _as_dicts(conn.execute("SELECT * FROM reactions ORDER BY paper_id, reaction_id").fetchall())
    doc_count = int(conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0])
    docling_docs = int(conn.execute("SELECT COUNT(*) FROM documents WHERE parser_version LIKE ?", ("chemex-docling-%",)).fetchone()[0])
    review: Counter = Counter(); structure: Counter = Counter(); roles: Counter = Counter(); flags: Counter = Counter()
    ready = verified = 0; sev = cev = 0; srows = crows = 0; negt = 0; temps = times = solvents = all3 = 0
    time_source_missing = 0
    by_paper = {}
    for row in reactions:
        p = _active(row); st = (p.get("structure") or {}).get("structure_status") or "unresolved"
        ev = store.get_evidence(conn, row["reaction_id"]); fl = json.loads(row.get("flags") or "[]")
        rec = {"reaction_id": row["reaction_id"], "paper_id": row["paper_id"], "review_status": row["review_status"],
               "outcome": row["outcome"], "yield_value": row["yield_value"], "yield_scope": p.get("yield_scope"),
               "structure_status": st, "flags": fl, "payload": p}
        gd = gates.gate_details(rec, ev)
        review[row["review_status"]] += 1; structure[st] += 1; roles[gates.normalize_role(p.get("reaction_role")) or "unset"] += 1
        for f in fl: flags[str(f)] += 1
        ready += int(gd["structure_yield_ready"]); verified += int(gd["evidence_verified_computable"])
        sev += int(gd["structure_evidence"]); cev += int(gd["conditions_evidence"])
        srows += gd["structure_evidence_rows"]; crows += gd["conditions_evidence_rows"]
        c = p.get("conditions") or {}; t = c.get("temperature_c", p.get("temperature_c")); th = c.get("time_h", p.get("time_h")); so = c.get("solvent", p.get("solvent"))
        if isinstance(t, (int, float)): temps += 1; negt += int(t < 0)
        if isinstance(th, (int, float)): times += 1
        if so: solvents += 1
        if isinstance(t, (int, float)) and isinstance(th, (int, float)) and so: all3 += 1
        if th is not None and not c.get("time_source"): time_source_missing += 1
        b = by_paper.setdefault(row["paper_id"], {"reactions": 0, "structure_valid": 0, "structure_unresolved": 0,
                                                   "structure_yield_ready": 0, "evidence_verified_computable": 0,
                                                   "conditions_evidence_reactions": 0, "structure_evidence_reactions": 0, "negative_temperature_rows": 0})
        b["reactions"] += 1; b["structure_valid"] += int(st == "valid"); b["structure_unresolved"] += int(st == "unresolved")
        b["structure_yield_ready"] += int(gd["structure_yield_ready"]); b["evidence_verified_computable"] += int(gd["evidence_verified_computable"])
        b["conditions_evidence_reactions"] += int(gd["conditions_evidence"]); b["structure_evidence_reactions"] += int(gd["structure_evidence"])
        b["negative_temperature_rows"] += int(isinstance(t, (int, float)) and t < 0)
    ms = Counter(str((_active(r).get("hrms_verification") or {}).get("status") or "NOT_RECORDED") for r in reactions if (_active(r).get("hrms_verification") or {}).get("status"))
    return {"papers": len({r["paper_id"] for r in reactions}), "documents": doc_count, "documents_with_docling_parse_key": docling_docs,
            "reactions": len(reactions), "review_status": dict(review), "structure_status": dict(structure),
            "structure_yield_ready": ready, "evidence_verified_computable": verified,
            "structure_yield_ready_by_role": {k: sum(1 for r in reactions if gates.normalize_role(_active(r).get("reaction_role")) == k and gates.structure_yield_ready({"outcome": r["outcome"], "yield_value": r["yield_value"], "yield_scope": _active(r).get("yield_scope"), "structure_status": (_active(r).get("structure") or {}).get("structure_status"), "flags": json.loads(r.get("flags") or "[]"), "payload": _active(r)})) for k in roles},
            "reactions_with_structure_evidence": sev, "reactions_with_conditions_evidence": cev,
            "structure_evidence_rows": srows, "conditions_evidence_rows": crows,
            "condition_coverage": {"solvent": solvents, "temperature_c": temps, "time_h": times, "all_three": all3, "negative_temperature_rows": negt, "time_h_without_time_source": time_source_missing},
            "flag_counts": dict(flags.most_common()), "roles": dict(roles), "hrms_status_counts": dict(ms), "by_paper": by_paper}


def apply_docling_document_keys(conn: sqlite3.Connection, index: dict[str, Any], *, now: str | None = None) -> dict[str, Any]:
    now = now or now_iso(); changed = 0; skipped = []
    for rec in index.get("documents", []):
        if not rec.get("ok"): continue
        cur = conn.execute("UPDATE documents SET parse_key=?, parser_version=?, parsed_at=? WHERE doc_id=? AND document_sha256=?",
                           (rec["parse_key"], rec["parser_version"], now, rec["doc_id"], rec["document_sha256"]))
        changed += int(cur.rowcount or 0)
        if not cur.rowcount: skipped.append(rec["doc_id"])
    return {"documents_updated": changed, "skipped": skipped, "parser_version": next((r.get("parser_version") for r in index.get("documents", []) if r.get("ok")), None)}


def apply_w217_enrichment(conn: sqlite3.Connection, data_dir: str | Path, assets_list: list[dict[str, Any]],
                          label_map: dict[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Apply the W217 Docling conditions + 4o clean-name repair + LOW_RES_MS audit summary.

    Refuses anything except revision=0 machine drafts without reviewed_payload.
    Current caller supplies a writable connection to the isolated copy only.
    """
    now = now or now_iso(); data_dir = Path(data_dir).resolve()
    main_asset = next((a for a in assets_list if a.get("doc_id") == "W2176528826-main-1"), None) or next((a for a in assets_list if a.get("doc_type") == "main"), None)
    if main_asset is None: raise ValueError("W217 main asset not found")
    plan = table_conditions.extract_condition_plan(main_asset); by_label = {r["label"]: r for r in plan["scope_rows"]}
    docs = {r["doc_id"]: dict(r) for r in conn.execute("SELECT * FROM documents WHERE paper_id=?", ("W2176528826",)).fetchall()}
    main_doc_id = main_asset["doc_id"]; main_pdf = _pdf_path(data_dir, docs[main_doc_id]["source_path"])
    raw_rows = [dict(r) for r in conn.execute("SELECT * FROM reactions WHERE paper_id=? ORDER BY reaction_id", ("W2176528826",)).fetchall()]
    applied = 0; skipped = []; missing_plan = []; ev_added = 0; before_neg = 0; before_times = []
    repaired = None
    for row in raw_rows:
        rid = row["reaction_id"]; p0 = _active(row); label = reaction_label(p0); tr = by_label.get(label)
        c0 = p0.get("conditions") or {}; t0 = c0.get("temperature_c"); before_neg += int(isinstance(t0, (int, float)) and t0 < 0); before_times.append(c0.get("time_h"))
        if tr is None: missing_plan.append({"reaction_id": rid, "label": label}); continue
        if row["revision"] != 0 or row.get("reviewed_payload") is not None or row["review_status"] == "human_confirmed":
            skipped.append({"reaction_id": rid, "reason": "protected_revision_or_reviewed"}); continue
        if "4o" == label:
            repair = _repair_4o(p0, label_map, main_asset)
            if repair.get("ok"):
                payload = repair["payload"]; flags = repair["flags"]; structure = repair["structure"]; repaired = {"reaction_id": rid, "label": "4o", "ok": True, "name": repair["name"], "reaction_smiles": structure.get("reaction_smiles")}
            else:
                payload = copy.deepcopy(p0); flags = sorted(json.loads(row.get("flags") or "[]")); structure = payload.get("structure") or {}; repaired = {"reaction_id": rid, "label": "4o", "ok": False, "error": repair.get("error")}
        else:
            payload = copy.deepcopy(p0); flags = sorted(json.loads(row.get("flags") or "[]")); structure = payload.get("structure") or {}
        cond = dict(payload.get("conditions") or {})
        cond.update({"temperature_c": tr.get("temperature_c"), "time_h": tr.get("time_h"), "solvent": tr.get("solvent"),
                     "time_nitrone_min": tr.get("time_nitrone_min"), "time_product_h": tr.get("time_h"),
                     "temperature_source": tr.get("conditions", {}).get("temperature_source"), "time_source": "docling_table2.Timeb",
                     "temperature_provenance": {"doc_id": main_doc_id, "block_id": (tr.get("evidence") or [{}])[-1].get("block_id"), "page": (tr.get("evidence") or [{}])[-1].get("page")},
                     "time_provenance": {"doc_id": main_doc_id, "table_id": tr.get("table_id"), "table_page": tr.get("table_page"), "entry": tr.get("entry"), "field": "Time_b (h) product"}})
        payload["conditions"] = cond; payload["temperature_c"] = cond["temperature_c"]; payload["time_h"] = cond["time_h"]; payload["solvent"] = cond.get("solvent")
        payload["condition_extraction"] = {"provider": "chemex-table-conditions-v1", "table_id": tr.get("table_id"), "table_page": tr.get("table_page"), "entry": tr.get("entry"), "label": label}
        payload["flags"] = flags
        # MS / HRMS status (W217 is low-resolution ESI-MS only; never promoted to HRMS).
        mrecs = (label_map.get("labels", {}).get(label) or {}).get("low_res_records") or []
        smiles_list = (structure or {}).get("products") or []
        if mrecs:
            if smiles_list:
                try: mv = hrms.verify_hrms(smiles_list[0], mrecs)
                except Exception as exc: mv = {"status": "MS_MISSING", "flags": ["VERIFY_ERROR"], "error": str(exc)}
            else: mv = {"status": hrms.summarize_hrms_status(mrecs), "records": mrecs}
            payload["hrms_verification"] = _compact_ms(mv, mrecs)
        else:
            payload["hrms_verification"] = {"status": "MS_MISSING", "record_count": 0}
        ms_payload = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        cur = conn.execute("UPDATE reactions SET machine_payload=?, flags=?, structure_hash=?, updated_at=? WHERE reaction_id=? AND revision=0 AND reviewed_payload IS NULL",
                           (ms_payload, json.dumps(flags, ensure_ascii=False), structure.get("structure_hash"), now, rid))
        if not cur.rowcount: skipped.append({"reaction_id": rid, "reason": "protected_after_check"}); continue
        applied += 1
        # Evidence: per-field, real table row / prose block, crop from the Docling bbox.
        for ev in tr.get("evidence") or []:
            if not ev.get("bbox_pdf_points") or not ev.get("page"): continue
            ev_added += insert_v2_evidence(conn, data_dir, reaction_id=rid, doc_id=main_doc_id, pdf_path=main_pdf,
                page=int(ev["page"]), bbox=ev["bbox_pdf_points"], quote=ev.get("quote") or "", field_path=ev.get("field_path") or "conditions",
                evidence_type=ev.get("evidence_type") or "table_conditions", now=now, tag=(ev.get("field_path") or "").split(".")[-1])
        if "4o" == label and repaired and repaired.get("ok"):
            c = next((x for x in (label_map["labels"].get("4o", {}).get("characterization_blocks") or []) if len(x.get("name_text") or "") >= 30), None)
            if c and c.get("name_text"):
                ev_added += insert_v2_evidence(conn, data_dir, reaction_id=rid, doc_id=main_doc_id, pdf_path=main_pdf,
                    page=int(c.get("page") or 1), bbox=c["bbox_pdf_points"], quote=c["name_text"], field_path="structure",
                    evidence_type="docling_characterization_heading", now=now, tag="4o-structure")
    conn.commit()
    after = [_active(dict(r)) for r in conn.execute("SELECT * FROM reactions WHERE paper_id=?", ("W2176528826",)).fetchall()]
    return {"applied": applied, "skipped": skipped, "missing_plan": missing_plan, "evidence_added": ev_added,
            "before_negative_temperature_rows": before_neg, "before_time_values": before_times,
            "after_negative_temperature_rows": sum(1 for p in after if isinstance((p.get("conditions") or {}).get("temperature_c"), (int, float)) and p["conditions"]["temperature_c"] < 0),
            "after_time_h": {reaction_label(p): (p.get("conditions") or {}).get("time_h") for p in after},
            "after_temperature_c": {reaction_label(p): (p.get("conditions") or {}).get("temperature_c") for p in after},
            "table_rows": len(by_label), "repaired_4o": repaired, "plan_warnings": plan.get("warnings")}


def _compact_ms(v: dict[str, Any], recs: list[dict[str, Any]]) -> dict[str, Any]:
    keep = ("status", "status_reason", "ion_type", "formula", "calcd", "found", "delta_da", "delta_ppm", "raw_text",
            "page", "bbox", "bbox_pdf_points", "source_text", "flags", "neutral_formula", "neutral_exact_mass",
            "expected_formula", "expected_mz", "record_id", "source_text")
    out = {k: v.get(k) for k in keep if k in v}; out["record_count"] = len(recs); out["records"] = recs
    return out


def _repair_4o(payload: dict[str, Any], label_map: dict[str, Any], main_asset: dict[str, Any]) -> dict[str, Any]:
    from rdkit import Chem
    entry = (label_map.get("labels") or {}).get("4o") or {}; cands = cross_doc.cleaned_name_candidates(entry)
    if not cands: return {"ok": False, "error": "no clean 4o name candidate"}
    results = legacy.opsin_batch(cands[:5]); hit = next((r for r in results if r.get("status") == "ok" and r.get("smiles")), None)
    if not hit: return {"ok": False, "error": "OPSIN still cannot parse cleaned 4o names", "names": cands[:5]}
    mol = Chem.MolFromSmiles(hit["smiles"]); smi = Chem.MolToSmiles(mol, isomericSmiles=True) if mol is not None else None
    if not smi: return {"ok": False, "error": "OPSIN SMILES rejected by RDKit"}
    completed = chem.complete_isoxazoline(smi)
    if not completed or not completed.get("structure"): return {"ok": False, "error": "nitrone retro template did not match", "smiles": smi}
    structure, sflags, status = validate.validate_structure(completed["structure"])
    if status != "valid": return {"ok": False, "error": f"validate_structure={status}", "flags": sflags, "smiles": smi}
    old_flags = set(payload.get("flags") or [])
    stale = {"PRODUCT_NAME_OPSIN_UNPARSED", "STRUCTURE_INCOMPLETE", "STRUCTURE_NEEDS_REVIEW", "STRUCTURE_UNRESOLVED_NO_SMILES"}
    flags = sorted((old_flags - stale) | {"PRODUCT_NAME_TO_SMILES_OPSIN"} | set(completed.get("flags") or []) | set(sflags or []))
    newp = copy.deepcopy(payload); newp["structure"] = structure; newp["flags"] = flags; newp["reaction_title"] = hit["name"]
    for k in ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "author_ring_description", "ring_assignment"):
        newp[k] = structure.get(k)
    old_notes = str(payload.get("notes") or "")
    note = "v2-phase1: repaired from Docling clean compound heading via OPSIN + nitrone retro; requires human review."
    if note not in old_notes: newp["notes"] = (old_notes + " | " + note).strip(" |")
    return {"ok": True, "payload": newp, "flags": flags, "structure": structure, "name": hit["name"], "opsin_smiles": hit["smiles"]}


def add_w217_4y_candidate(conn: sqlite3.Connection, data_dir: str | Path, assets_list: list[dict[str, Any]],
                          label_map: dict[str, Any], plan: dict[str, Any], *, now: str | None = None) -> dict[str, Any]:
    """Backfill the W217 4y draft row that the old label scan missed (unresolved, no structure guess)."""
    now = now or now_iso(); data_dir = Path(data_dir).resolve()
    rows = [dict(r) for r in conn.execute("SELECT reaction_id, machine_payload FROM reactions WHERE paper_id=? ORDER BY reaction_id", ("W2176528826",)).fetchall()]
    existing = {reaction_label(_active(r)) for r in rows}
    if "4y" in existing: return {"added": False, "reason": "already_present"}
    tr = next((r for r in plan.get("scope_rows") or [] if r.get("label") == "4y"), None)
    if tr is None: return {"added": False, "reason": "no_table2_row"}
    main_asset = next((a for a in assets_list if a.get("doc_id") == "W2176528826-main-1"), None)
    if main_asset is None: return {"added": False, "reason": "no_main_asset"}
    entry = (label_map.get("labels") or {}).get("4y") or {}; cands = cross_doc.cleaned_name_candidates(entry)
    chars = [c for c in (entry.get("characterization_blocks") or []) if c.get("doc_id") == main_asset.get("doc_id") and c.get("name_text")]
    c = max(chars, key=lambda x: len(x.get("name_text") or ""), default=None)
    name = (c or {}).get("name_text") or (cands[0] if cands else "3,3a,4,9b-Tetrahydro-3,3-dimethyl-1-phenyl-1H-benzo[f]chromeno[4,3-c]isoxazole")
    base = next((_active(r) for r in rows if (json.loads(r["machine_payload"]).get("structure") or {}).get("structure_status") == "unresolved"), None)
    if base is None: base = _active(rows[0])
    payload = copy.deepcopy(base)
    req = ["dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "author_ring_description", "ring_assignment"]
    skeleton = {k: (base.get("structure") or {}).get(k) for k in req}; skeleton.update({"reaction_smiles": None, "products": [], "reactants": []})
    st, sflags, status = validate.validate_structure(skeleton)
    if status != "unresolved": raise RuntimeError("unexpected 4y structure state")
    entry_label = f"MAIN p.5 · named-4y · 4y · {tr.get('yield_raw') or '94%'}"
    from .extract import _reaction_id
    rid = _reaction_id("W2176528826", "legacy-auto-W2176528826-main-1", entry_label)
    if conn.execute("SELECT 1 FROM reactions WHERE reaction_id=?", (rid,)).fetchone(): return {"added": False, "reason": "id_collision", "reaction_id": rid}
    payload.update({"entry_label": entry_label, "reaction_title": name, "tier": 2, "reaction_role": "scope",
        "series_key": "legacy-auto-W2176528826-main-1", "yield_raw": tr.get("yield_raw"), "yield_value": tr.get("yield_value"),
        "yield_lower": tr.get("yield_value"), "yield_upper": tr.get("yield_value"), "yield_type": None, "yield_scope": "single_step",
        "outcome": "product", "selectivity": {"dr": None, "ee": None, "er": None, "regioselectivity": None}, "dr": None, "ee": None,
        "structure": st, "flags": sorted({"PRODUCT_NAME_OPSIN_UNPARSED"} | set(sflags or [])), "solvent": tr.get("solvent"),
        "temperature_c": tr.get("temperature_c"), "time_h": tr.get("time_h"), "_yield_warnings": []})
    for k in ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "author_ring_description", "ring_assignment"):
        payload[k] = st.get(k)
    tev = next((e for e in (tr.get("evidence") or []) if e.get("field_path") == "conditions.temperature_c"), {})
    cond = {"solvent": tr.get("solvent"), "temperature_c": tr.get("temperature_c"), "time_h": tr.get("time_h"), "time_nitrone_min": tr.get("time_nitrone_min"),
            "time_product_h": tr.get("time_h"), "temperature_source": "prose", "time_source": "docling_table2.Timeb",
            "temperature_provenance": {"doc_id": main_asset["doc_id"], "block_id": tev.get("block_id"), "page": tev.get("page")},
            "time_provenance": {"doc_id": main_asset["doc_id"], "table_id": tr.get("table_id"), "table_page": tr.get("table_page"), "entry": tr.get("entry"), "field": "Time_b (h) product"}}
    payload["conditions"] = cond; payload["condition_extraction"] = {"provider": "chemex-table-conditions-v1", "table_id": tr.get("table_id"), "table_page": tr.get("table_page"), "entry": tr.get("entry"), "label": "4y"}
    mrecs = entry.get("low_res_records") or []
    payload["hrms_verification"] = _compact_ms({"status": hrms.summarize_hrms_status(mrecs) if mrecs else "MS_MISSING"}, mrecs) if mrecs else {"status": "MS_MISSING", "record_count": 0}
    payload["notes"] = (str(payload.get("notes") or "") + " | v2-phase1: backfilled from Docling Table 2 row 25 and main p5 characterization; OPSIN cannot parse the benzo-fused name, left unresolved (no structure guess).").strip(" |")
    doc = next((dict(r) for r in conn.execute("SELECT * FROM documents WHERE paper_id=? AND doc_type='main' ORDER BY doc_id", ("W2176528826",)).fetchall()), None)
    if doc is None: raise RuntimeError("W217 main doc row missing")
    pdf = _pdf_path(data_dir, doc["source_path"])
    # Attach to the existing main series so the new draft is visible in the same scope block.
    sr = conn.execute("SELECT series_id FROM reactions WHERE paper_id=? AND json_extract(machine_payload, '$.series_key')=? LIMIT 1", ("W2176528826", "legacy-auto-W2176528826-main-1")).fetchone()
    series_id = sr[0] if sr else None
    conn.execute("INSERT INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                 (rid, "W2176528826", series_id, main_asset["doc_id"], json.dumps(payload, ensure_ascii=False, sort_keys=True), None, "draft", 0, "product", tr.get("yield_value"), json.dumps(payload["flags"], ensure_ascii=False), st.get("structure_hash"), now))
    added_ev = 0
    for ev in tr.get("evidence") or []:
        if ev.get("bbox_pdf_points") and ev.get("page"):
            added_ev += insert_v2_evidence(conn, data_dir, reaction_id=rid, doc_id=main_asset["doc_id"], pdf_path=pdf, page=int(ev["page"]),
                bbox=ev["bbox_pdf_points"], quote=ev.get("quote") or "", field_path=ev.get("field_path") or "conditions",
                evidence_type=ev.get("evidence_type") or "table_conditions", now=now, tag=(ev.get("field_path") or "").split(".")[-1])
    if c and c.get("bbox_pdf_points"):
        added_ev += insert_v2_evidence(conn, data_dir, reaction_id=rid, doc_id=main_asset["doc_id"], pdf_path=pdf, page=int(c.get("page") or 1),
            bbox=c["bbox_pdf_points"], quote=c["name_text"], field_path="structure", evidence_type="docling_characterization_heading", now=now, tag="4y-structure")
    if tr.get("row_bbox_pdf_points"):
        added_ev += insert_v2_evidence(conn, data_dir, reaction_id=rid, doc_id=main_asset["doc_id"], pdf_path=pdf, page=int(tr.get("table_page") or 3),
            bbox=tr["row_bbox_pdf_points"], quote=tr.get("row_text") or "", field_path="yield_raw", evidence_type="table_conditions", now=now, tag="4y-yield")
    conn.commit()
    return {"added": True, "reaction_id": rid, "label": "4y", "name": name, "evidence_added": added_ev, "status": st.get("structure_status"), "flags": payload["flags"],
            "reaction_smiles": st.get("reaction_smiles"), "reason": "was_missed_by_old_label_scan"}


def verify_w440_hrms(conn: sqlite3.Connection, label_map: dict[str, Any]) -> dict[str, Any]:
    """Audit-only HRMS verification for the 49 W440 products (never edits reviewed_payload)."""
    rows = [dict(r) for r in conn.execute("SELECT * FROM reactions WHERE paper_id=? ORDER BY reaction_id", ("W4401793206",)).fetchall()]
    results = []; counter: Counter = Counter(); source_counter: Counter = Counter(); per_record: Counter = Counter(); formula_labels: set[str] = set(); mixed: list[dict[str, Any]] = []
    for row in rows:
        p = _active(row); lab = reaction_label(p); entry = (label_map.get("labels") or {}).get(lab) or {}
        recs = entry.get("hrms_records") or []; smiles = ((p.get("structure") or {}).get("products") or [None])[0]
        if not smiles:
            v = {"status": "MS_MISSING", "flags": ["NO_PRODUCT_SMILES"]}
        else:
            try: v = hrms.verify_hrms(smiles, recs)
            except Exception as exc: v = {"status": "MS_MISSING", "flags": ["VERIFY_ERROR"], "error": str(exc)}
        status = str(v.get("status") or ("HRMS_MISMATCH" if recs else "MS_MISSING")); counter[status] += 1
        for f in v.get("flags") or []: source_counter[str(f)] += 1
        evaluated = v.get("records") or []
        for er in evaluated:
            per_record[str(er.get("status"))] += 1
            if "FORMULA_MISMATCH" in (er.get("flags") or []): formula_labels.add(str(lab))
        if len(evaluated) > 1:
            sts = Counter(str(er.get("status")) for er in evaluated)
            mixed.append({"reaction_id": row["reaction_id"], "label": lab, "records": len(evaluated), "record_status_counts": dict(sts), "row_status": status, "flags": v.get("flags") or []})
        results.append({"reaction_id": row["reaction_id"], "label": lab, "review_status": row["review_status"], "revision": row["revision"],
                        "protected_reviewed_payload": bool(row.get("reviewed_payload") is not None), "smiles": smiles,
                        "status": status, "hrms_record_count": len(recs), "ion_type": v.get("ion_type"), "formula": v.get("formula"),
                        "calcd": v.get("calcd"), "found": v.get("found"), "delta_da": v.get("delta_da"), "delta_ppm": v.get("delta_ppm"),
                        "expected_formula": v.get("expected_formula"), "expected_mz": v.get("expected_mz"), "neutral_formula": v.get("neutral_formula"),
                        "neutral_exact_mass": v.get("neutral_exact_mass"), "flags": v.get("flags") or [], "raw_text": v.get("raw_text"),
                        "page": v.get("page"), "bbox_pdf_points": v.get("bbox_pdf_points") or v.get("bbox"), "record_id": v.get("record_id"),
                        "verification": v})
    return {"schema": "chemex.w440-hrms-verification.v1", "generated_at": now_iso(), "reactions": len(rows),
            "status_counts": dict(counter), "flag_counts": dict(source_counter), "per_record_status_counts": dict(per_record),
            "mixed_record_rows": mixed, "labels_with_formula_mismatch": sorted(formula_labels), "any_record_wins": True, "rows": results,
            "abnormal": [{k: r.get(k) for k in ("reaction_id", "label", "status", "flags", "formula", "expected_formula", "delta_da", "delta_ppm")} for r in results if r["status"] != "HRMS_MATCH"],
            "warning": "Audit only: reviewed_payload is protected. HRMS_MISMATCH flags are recommendations for human review, not applied."}


def w440_table1_proposal(conn: sqlite3.Connection, main_asset: dict[str, Any]) -> dict[str, Any]:
    """Compare Docling W440 Table 1 + footnote default with the two optimization rows; read-only."""
    plan = table_conditions.extract_condition_plan(main_asset); by_entry = {r["entry"]: r for r in plan.get("optimization_rows") or []}
    rows = [dict(r) for r in conn.execute("SELECT * FROM reactions WHERE paper_id=? AND json_extract(machine_payload, '$.reaction_role')='optimisation'", ("W4401793206",)).fetchall()]
    out = []
    for row in rows:
        p = _active(row); m = re.search(r"\bentry\s*(\d+)", str(p.get("entry_label") or ""), re.I)
        entry = int(m.group(1)) if m else None; tr = by_entry.get(entry) if entry is not None else None
        cur = p.get("conditions") or {}
        out.append({"reaction_id": row["reaction_id"], "entry": entry, "label": reaction_label(p), "current": {"temperature_c": cur.get("temperature_c"), "time_h": cur.get("time_h"), "solvent": cur.get("solvent")},
                    "proposed": None if tr is None else {"temperature_c": tr.get("temperature_c"), "time_h": tr.get("time_h"), "solvent": tr.get("solvent"), "metal_salt": tr.get("metal_salt"), "ligand": tr.get("ligand"), "conditions": tr.get("conditions")},
                    "evidence": [] if tr is None else tr.get("evidence") or [], "diff": None if tr is None else {"temperature_changed": cur.get("temperature_c") != tr.get("temperature_c"), "time_changed": cur.get("time_h") != tr.get("time_h")}} )
    return {"schema": "chemex.w440-table1-proposal.v1", "table_plan": {k: plan.get(k) for k in ("counts", "warnings", "scope_tables", "optimization_tables")},
            "rows": out, "applied": False, "note": "Reviewed W440 payloads are not overwritten; table evidence is attached in the diff report for human confirmation."}