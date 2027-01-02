"""Build a single unified P6-C-compatible reaction library without modifying source archives.

Combines three previously isolated stores into one directory (default: ``data/unified_reactions``):
  1. Confirmed v2.3 pilot records + real human verdicts (written into ``human_reviews``).
  2. P6-C pilot ledgers (verbatim IDs preserved).
  3. Host-agent drafted papers (all new papers verbatim + non-overlapping extras on pilot papers).

The merged store is the single human-review workbench: all included ledgers are opened
for manual review (the standalone blind-review page and its M4 blind gate were retired).

Protected archives (``chemex.sqlite3``, ``p6c_state/``, ``v23_review/``, ``host-agent/``,
``dsh-plugin-chemdata/``) are read strictly read-only and never altered or deleted.
No paper IDs are hardcoded; everything is discovered dynamically from the input directories.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sqlite3
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from rdkit import Chem

from chemex import paths
from chemex.state import audit
from chemex.state.db import SCHEMA_SQL
from chemex.workbench import p6c_review_adapter as adapter
from chemex.workbench import v23_adapter

_FORBIDDEN_TARGETS = (
    Path("data/reactions/chemex.sqlite3"),
    Path("data/reactions/p6c_state"),
    Path(".cache/chemex/v23_review"),
    Path(".cache/chemex/host-agent"),
    Path("dsh-plugin-chemdata"),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canon_smi(smi: Any) -> str | None:
    if not isinstance(smi, str) or not smi.strip():
        return None
    mol = Chem.MolFromSmiles(smi.strip())
    if mol is None:
        return smi.strip()
    return Chem.MolToSmiles(mol, isomericSmiles=True)


def _unit_product_set(u: dict[str, Any]) -> frozenset[str]:
    raw = u.get("product_smiles_list") or ([u["product_smiles"]] if u.get("product_smiles") else [])
    vals = {_canon_smi(s) for s in raw if s}
    return frozenset(v for v in vals if v)


def _unit_product_ik14s(u: dict[str, Any]) -> frozenset[str]:
    raw = u.get("product_smiles_list") or ([u["product_smiles"]] if u.get("product_smiles") else [])
    iks = set()
    for s in raw:
        if not isinstance(s, str) or not s.strip():
            continue
        mol = Chem.MolFromSmiles(s.strip())
        if mol is not None:
            try:
                iks.add(Chem.MolToInchiKey(mol)[:14])
            except Exception:
                pass
    return frozenset(iks)


def _norm_yield_token(value: Any) -> str:
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", str(value or ""))
    return m.group(1) if m else ""


def _entry_keys_for_unit(u: dict[str, Any]) -> set[str]:
    out = set()
    for raw_k in (u.get("label"), u.get("arrow_id"), u.get("unit_uid")):
        nk = _norm_entry_key(raw_k)
        if _is_specific_entry_key(nk):
            out.add(nk)
    return out


def _is_ha_shadow_dup(
    hu: dict[str, Any],
    seen_prod: set[frozenset[str]],
    seen_ik14_yield: set[tuple[frozenset[str], str]],
    seen_neg_react: set[frozenset[str]],
    seen_entry_keys: set[str],
) -> bool:
    pset = _unit_product_set(hu)
    rset = _unit_reactant_set(hu)
    p_iks = _unit_product_ik14s(hu)
    ny = _norm_yield_token(hu.get("yield_raw"))
    hkeys = _entry_keys_for_unit(hu)
    return (
        (bool(pset) and pset in seen_prod)
        or (bool(p_iks) and bool(ny) and (p_iks, ny) in seen_ik14_yield)
        or (hu.get("reaction_outcome") == "not_formed" and bool(rset) and rset in seen_neg_react)
        or bool(hkeys & seen_entry_keys)
    )


def _unit_reactant_set(u: dict[str, Any]) -> frozenset[str]:
    raw = u.get("reactant_smiles") or []
    if isinstance(raw, str):
        raw = [x for x in raw.split(".") if x.strip()]
    vals = {_canon_smi(s) for s in raw if s}
    return frozenset(v for v in vals if v)


def _norm_entry_key(value: Any) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"^(?:ha-|v23:|scheme-\d+-)", "", text)
    text = text.split("→")[0].split("->")[0].strip()
    return re.sub(r"\s+", "", text)


def _is_specific_entry_key(key: str) -> bool:
    return len(key) >= 2 and bool(re.search(r"[\d-]", key))


def _guard_out_dir(out_dir: Path, ws_root: Path) -> Path:
    resolved = out_dir.resolve()
    for rel in _FORBIDDEN_TARGETS:
        bad = (ws_root / rel).resolve()
        if resolved == bad or resolved.is_relative_to(bad):
            raise ValueError(f"Refusing to write inside protected path: {bad}")
    return resolved


def _open_review_gate(meta: dict[str, Any]) -> dict[str, Any]:
    """Mark a unified ledger as open for the single human-review workbench."""
    meta["m4_state"] = "ready_for_review"
    meta["p6_gate"] = {
        "m4_state": "ready_for_review",
        "manual_review_unlocked": True,
        "m4_frozen": False,
        "status": "human_review_open",
    }
    return meta


def _existing_review_count(out_dir: Path) -> int:
    """Count human_reviews already stored in the current unified output (read-only)."""
    total = 0
    skills = out_dir / "skills"
    if not skills.is_dir():
        return 0
    for db in skills.glob("*/state.sqlite3"):
        try:
            with closing(sqlite3.connect(db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='human_reviews'").fetchone():
                    total += int(conn.execute("SELECT COUNT(*) FROM human_reviews").fetchone()[0])
        except sqlite3.Error:
            continue
    return total


def _read_sqlite_ro(db: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    with closing(sqlite3.connect(f"file:{db.resolve()}?mode=ro", uri=True)) as conn:
        conn.row_factory = sqlite3.Row
        paper_id = db.parent.name
        row = conn.execute("SELECT meta_json FROM papers WHERE paper_id=?", (paper_id,)).fetchone()
        meta = json.loads(row[0]) if row else {"paper_id": paper_id}
        units = [json.loads(r[0]) for r in conn.execute("SELECT data_json FROM units ORDER BY page, unit_uid").fetchall()]
        return meta, units


def _ensure_human_reviews_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """CREATE TABLE IF NOT EXISTS human_reviews(
          graph_edge_id TEXT, revision INTEGER, verdict TEXT, reviewer TEXT, reviewed_at TEXT,
          request_id TEXT UNIQUE, payload TEXT, diagnostics TEXT, changes TEXT, unit_hash TEXT, staging INTEGER,
          PRIMARY KEY(graph_edge_id,revision))"""
    )


def _write_new_ledger(db: Path, paper_id: str, meta: dict[str, Any], units: list[dict[str, Any]],
                      reviews: list[tuple[dict[str, Any], dict[str, Any]]] | None = None) -> None:
    db.parent.mkdir(parents=True, exist_ok=True)
    if db.exists():
        db.unlink()
    now = _utc_now()
    with closing(sqlite3.connect(str(db))) as conn, conn:
        conn.executescript(SCHEMA_SQL)
        _ensure_human_reviews_table(conn)
        conn.execute(
            "INSERT INTO papers(paper_id, created_at, updated_at, meta_json) VALUES(?,?,?,?)",
            (paper_id, meta.get("created_at") or now, now, json.dumps(meta, ensure_ascii=False)),
        )
        for u in units:
            conn.execute(
                "INSERT INTO units(unit_uid, paper_id, label, status, page, data_json, updated_at) VALUES(?,?,?,?,?,?,?)",
                (
                    str(u["unit_uid"]),
                    paper_id,
                    str(u.get("label") or u["unit_uid"]),
                    str(u.get("status") or "needs_review"),
                    int(u["page"]) if isinstance(u.get("page"), int) else None,
                    json.dumps(u, ensure_ascii=False),
                    u.get("updated_at") or now,
                ),
            )
        for u, rv in (reviews or []):
            conn.execute(
                "INSERT INTO human_reviews VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (
                    audit.edge(u),
                    int(rv["revision"]),
                    str(rv["verdict"]),
                    str(rv["reviewer"]),
                    str(rv["reviewed_at"]),
                    str(rv["request_id"]),
                    json.dumps(rv["payload"], ensure_ascii=False),
                    json.dumps(rv["diagnostics"], ensure_ascii=False),
                    json.dumps(rv["changes"], ensure_ascii=False),
                    audit.fingerprint(u),
                    0,
                ),
            )


def _normalize_ha_extra(u: dict[str, Any], existing_uids: set[str], existing_edges: set[str]) -> dict[str, Any]:
    copy = dict(u)
    raw_uid = str(copy.get("unit_uid") or copy.get("label") or "item")
    uid = f"ha-{raw_uid}"
    n = 1
    while uid in existing_uids:
        n += 1
        uid = f"ha-{raw_uid}-{n}"
    existing_uids.add(uid)
    arrow = raw_uid
    m = 1
    while f"ha:{arrow}" in existing_edges:
        m += 1
        arrow = f"{raw_uid}-{m}"
    existing_edges.add(f"ha:{arrow}")
    copy["unit_uid"] = uid
    copy["graph_id"] = "ha"
    copy["arrow_id"] = arrow
    copy["source_store"] = "host_agent_extra"
    copy.setdefault("extraction_tier", "tier_b")
    copy.setdefault("provenance_tier", "UNRESOLVED_GAP")
    return copy


def _v23_unit_and_review(
    v23_root: Path,
    rec: dict[str, Any],
    verdict_row: dict[str, Any] | None,
    doc_ids: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any] | None]:
    pid = str(rec["paper_id"])
    uid = str(rec["unit_id"])
    key = str(rec["record_key"])
    det = v23_adapter.build_v23_reaction_detail(v23_root, key) or {}
    pl = det.get("payload") or {}
    mp = det.get("machine_payload") or {}
    st = pl.get("structure") or {}
    mst = mp.get("structure") or {}
    rs = [s for s in (st.get("reactants") or []) if s]
    ps = [s for s in (st.get("products") or ([rec["product_smiles"]] if rec.get("product_smiles") else [])) if s]
    mps = [s for s in (mst.get("products") or []) if s]
    if len(ps) >= 2 and len(set(ps)) < len(ps) and len(mps) >= 2 and len(set(mps)) == len(mps):
        ps = mps
    conds = dict(pl.get("conditions") or {})
    if not conds.get("conditions_raw") and rec.get("conditions_raw"):
        conds["conditions_raw"] = rec["conditions_raw"]
    raw_outcome = rec.get("outcome") or "formed"
    outcome = "formed" if raw_outcome in ("formed", "product") else (
        "not_formed" if raw_outcome in ("not_formed", "no_reaction") else (
            "trace" if raw_outcome == "trace" else "formed"
        )
    )
    has_products = bool(ps)
    provenance_tier = "VERIFIED_DRAWN" if has_products else "UNRESOLVED_GAP"
    raw_hrms = rec.get("hrms_status")
    hrms_norm = (
        "HRMS_MATCH" if raw_hrms in ("MATCH", "HRMS_MATCH")
        else ("HRMS_MISMATCH" if raw_hrms == "MISMATCH" else ("HRMS_UNBOUND" if not raw_hrms else str(raw_hrms)))
    )
    ev_list = []
    for ev in (det.get("evidence") or []):
        doc_id = ev.get("doc_id")
        if doc_ids and doc_id not in {d["doc_id"] for d in doc_ids}:
            doc_id = doc_ids[0]["doc_id"]
        ev_list.append({
            "doc_id": doc_id,
            "page": ev.get("physical_page") or ev.get("page") or rec.get("page") or 1,
            "quote": ev.get("source_text") or ev.get("quote") or "",
            "source": "v23_migrated",
        })
    if not ev_list and doc_ids:
        ev_list.append({"doc_id": doc_ids[0]["doc_id"], "page": rec.get("page") or 1, "quote": "", "source": "v23_migrated"})

    unit: dict[str, Any] = {
        "unit_uid": uid,
        "paper_id": pid,
        "graph_id": "v23",
        "arrow_id": uid,
        "step_index": 0,
        "label": str(pl.get("entry_label") or rec.get("label") or uid),
        "product_label": str(pl.get("reaction_title") or rec.get("label") or uid),
        "status": "converged" if verdict_row else "needs_review",
        "page": int(rec["page"]) if isinstance(rec.get("page"), int) else 1,
        "doc_id": doc_ids[0]["doc_id"] if doc_ids else None,
        "reactant_smiles": rs,
        "product_smiles": ps[0] if ps else None,
        "product_smiles_list": ps,
        "reaction_outcome": outcome,
        "yield_raw": pl.get("yield_raw") if pl.get("yield_raw") is not None else rec.get("yield_raw"),
        "yield_percent": pl.get("yield_value"),
        "conditions": conds,
        "notes": str(pl.get("notes") or (verdict_row or {}).get("note") or ""),
        "evidence": ev_list,
        "provenance_tier": provenance_tier,
        "v23_record_tier": rec.get("record_tier"),
        "triage_light": rec.get("light") or "GREEN",
        "hrms_status": "MATCH" if raw_hrms in ("MATCH", "HRMS_MATCH") else raw_hrms,
        "si_hrms_status": hrms_norm,
        "gap_codes": list(rec.get("gap_codes") or []),
        "source_store": "v23_review",
        "extraction_tier": "tier_a",
        "participants": [],
        "derivation": {"reaction_type": rec.get("reaction_type")},
        "step_verify": ((det.get("review_p6c") or {}).get("step_verify") or {}),
    }

    rv_obj: dict[str, Any] | None = None
    if verdict_row and verdict_row.get("decision") == "confirm":
        edited = list(verdict_row.get("edited_fields") or [])
        verdict_code = "EDITED_CONFIRMED" if edited else "CONFIRMED"
        rev = max(1, int(verdict_row.get("revision") or 1))
        req_id = hashlib.sha256(f"v23_migrated:{key}:{rev}".encode("utf-8")).hexdigest()[:32]
        rv_obj = {
            "revision": rev,
            "verdict": verdict_code,
            "reviewer": str(verdict_row.get("reviewer") or "local-human"),
            "reviewed_at": str(verdict_row.get("ts") or _utc_now()),
            "request_id": req_id,
            "payload": adapter.payload(unit),
            "diagnostics": {
                "migrated_from": "v23_human_verdicts.json",
                "record_key": key,
                "v23_verdict": verdict_row.get("verdict"),
                "error_code": verdict_row.get("error_code"),
                "in_blind_60": bool(verdict_row.get("in_blind_60")),
                "structure_2d_correct": verdict_row.get("structure_2d_correct"),
                "stereo_correct": verdict_row.get("stereo_correct"),
                "hrms_status": hrms_norm,
            },
            "changes": {
                "edited_fields": edited,
                "error_tags": list(verdict_row.get("error_tags") or []),
                "note": str(verdict_row.get("note") or ""),
            },
        }
    return unit, rv_obj


def _copy_png_assets(src_dir: Path, dst_dir: Path) -> int:
    copied = 0
    for fp in src_dir.rglob("*.png"):
        rel = fp.relative_to(src_dir)
        target = dst_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(fp, target)
        copied += 1
    return copied


def build_unified_library(
    *,
    v23_dir: Path,
    p6c_dir: Path,
    host_dir: Path,
    out_dir: Path,
    ws_root: Path = paths.ROOT,
    cohort_additions: Path | None = None,
    allow_rebuild_reviews: bool = False,
) -> dict[str, Any]:
    out_dir = _guard_out_dir(out_dir, ws_root)
    existing_reviews = _existing_review_count(out_dir)
    if existing_reviews and not allow_rebuild_reviews:
        raise ValueError(
            f"Refusing to rebuild: {out_dir} holds {existing_reviews} human_reviews. "
            "Back up the reviewed library and rerun with --allow-rebuild-reviews to rebuild from sources."
        )
    skills_out = out_dir / "skills"
    staging_out = out_dir.parent / f".{out_dir.name}.staging"
    if staging_out.exists():
        shutil.rmtree(staging_out)
    staging_skills = staging_out / "skills"
    staging_skills.mkdir(parents=True, exist_ok=True)

    v23_records = json.loads((v23_dir / "v23_records_373.json").read_text(encoding="utf-8"))
    v23_verdicts = json.loads((v23_dir / "v23_human_verdicts.json").read_text(encoding="utf-8"))
    v23_by_paper: dict[str, list[dict[str, Any]]] = {}
    for rec in v23_records:
        v23_by_paper.setdefault(str(rec["paper_id"]), []).append(rec)

    p6c_skills = p6c_dir / "skills"
    host_skills = host_dir / "skills"
    p6c_papers = {p.name for p in p6c_skills.iterdir() if p.is_dir() and (p / "state.sqlite3").is_file()}
    host_papers = {p.name for p in host_skills.iterdir() if p.is_dir() and (p / "state.sqlite3").is_file()}
    v23_papers = set(v23_by_paper)

    all_papers = sorted(v23_papers | p6c_papers | host_papers)
    summary: dict[str, Any] = {
        "schema": "chemex.unified-library.v1",
        "built_at": _utc_now(),
        "total_extracted_papers": len(all_papers),
        "groups": {
            "v23_pilot": len(v23_papers),
            "p6c_pilot": len(p6c_papers - v23_papers),
            "host_agent_only": len(host_papers - v23_papers - p6c_papers),
        },
        "counts": {
            "total_units": 0,
            "v23_units": 0,
            "v23_human_confirmed": 0,
            "p6c_units": 0,
            "host_agent_only_units": 0,
            "host_agent_extra_units": 0,
            "deduped_host_agent_overlaps": 0,
            "png_assets_copied": 0,
        },
        "protected_archives_untouched": [str(p) for p in _FORBIDDEN_TARGETS],
        "papers": {},
    }

    for pid in all_papers:
        dst_dir = staging_skills / pid
        dst_db = dst_dir / "state.sqlite3"
        ha_db = host_skills / pid / "state.sqlite3"
        ha_meta, ha_units = _read_sqlite_ro(ha_db) if ha_db.is_file() else ({}, [])

        if pid in v23_papers:
            docs = list(ha_meta.get("documents") or [])
            if not docs:
                docs = [
                    {
                        "doc_id": d["doc_id"],
                        "doc_type": d["doc_type"],
                        "pdf_path": d["abs_path"],
                    }
                    for d in v23_adapter.paper_documents(pid)
                ]
            units: list[dict[str, Any]] = []
            reviews: list[tuple[dict[str, Any], dict[str, Any]]] = []
            seen_prod: set[frozenset[str]] = set()
            seen_ik14_yield: set[tuple[frozenset[str], str]] = set()
            seen_neg_react: set[frozenset[str]] = set()
            seen_entry_keys: set[str] = set()
            existing_uids: set[str] = set()
            existing_edges: set[str] = set()

            for rec in v23_by_paper[pid]:
                vr = v23_verdicts.get(rec["record_key"])
                unit, rv_obj = _v23_unit_and_review(v23_dir, rec, vr, docs)
                units.append(unit)
                existing_uids.add(str(unit["unit_uid"]))
                existing_edges.add(audit.edge(unit))
                seen_entry_keys.update(_entry_keys_for_unit(unit))
                pset = _unit_product_set(unit)
                p_iks = _unit_product_ik14s(unit)
                ny = _norm_yield_token(unit.get("yield_raw"))
                if p_iks and ny:
                    seen_ik14_yield.add((p_iks, ny))
                if pset:
                    seen_prod.add(pset)
                elif unit.get("reaction_outcome") == "not_formed":
                    seen_neg_react.add(_unit_reactant_set(unit))
                if rv_obj is not None:
                    reviews.append((unit, rv_obj))

            extras = 0
            deduped = 0
            for hu in ha_units:
                if _is_ha_shadow_dup(hu, seen_prod, seen_ik14_yield, seen_neg_react, seen_entry_keys):
                    deduped += 1
                    continue
                units.append(_normalize_ha_extra(hu, existing_uids, existing_edges))
                extras += 1

            meta = {
                "paper_id": pid,
                "p6c_mode": True,
                "extraction_tier": "tier_a",
                "source_store": "v23_review+host_agent" if extras else "v23_review",
                "documents": docs,
                "migrated_from": "v23_human_verdicts.json",
                "created_at": ha_meta.get("created_at") or _utc_now(),
            }
            _open_review_gate(meta)
            _write_new_ledger(dst_db, pid, meta, units, reviews)
            summary["counts"]["v23_units"] += len(v23_by_paper[pid])
            summary["counts"]["v23_human_confirmed"] += len(reviews)
            summary["counts"]["host_agent_extra_units"] += extras
            summary["counts"]["deduped_host_agent_overlaps"] += deduped
            summary["counts"]["total_units"] += len(units)
            summary["papers"][pid] = {
                "group": "v23_pilot",
                "tier": "tier_a",
                "units": len(units),
                "human_confirmed": len(reviews),
                "extras_from_host_agent": extras,
                "deduped_host_agent": deduped,
            }

        elif pid in p6c_papers:
            src_dir = p6c_skills / pid
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_dir / "state.sqlite3", dst_db)
            copied_png = _copy_png_assets(src_dir, dst_dir)
            summary["counts"]["png_assets_copied"] += copied_png

            with closing(sqlite3.connect(str(dst_db))) as conn, conn:
                conn.row_factory = sqlite3.Row
                _ensure_human_reviews_table(conn)
                meta = json.loads(conn.execute("SELECT meta_json FROM papers WHERE paper_id=?", (pid,)).fetchone()[0])
                p6c_units = [json.loads(r[0]) for r in conn.execute("SELECT data_json FROM units").fetchall()]
                seen_prod = {ps for u in p6c_units if (ps := _unit_product_set(u))}
                seen_ik14_yield = {
                    (iks, ny)
                    for u in p6c_units
                    if (iks := _unit_product_ik14s(u)) and (ny := _norm_yield_token(u.get("yield_raw")))
                }
                seen_neg_react = {_unit_reactant_set(u) for u in p6c_units if u.get("reaction_outcome") == "not_formed"}
                seen_entry_keys = {k for u in p6c_units for k in _entry_keys_for_unit(u)}
                existing_uids = {str(u["unit_uid"]) for u in p6c_units}
                existing_edges = {audit.edge(u) for u in p6c_units}
                extras = 0
                deduped = 0
                now = _utc_now()
                for hu in ha_units:
                    if _is_ha_shadow_dup(hu, seen_prod, seen_ik14_yield, seen_neg_react, seen_entry_keys):
                        deduped += 1
                        continue
                    eu = _normalize_ha_extra(hu, existing_uids, existing_edges)
                    conn.execute(
                        "INSERT INTO units(unit_uid, paper_id, label, status, page, data_json, updated_at) VALUES(?,?,?,?,?,?,?)",
                        (eu["unit_uid"], pid, str(eu.get("label") or eu["unit_uid"]),
                         str(eu.get("status") or "needs_review"),
                         int(eu["page"]) if isinstance(eu.get("page"), int) else None,
                         json.dumps(eu, ensure_ascii=False), now),
                    )
                    extras += 1
                meta["extraction_tier"] = "tier_a"
                meta["source_store"] = "p6c_state+host_agent" if extras else "p6c_state"
                _open_review_gate(meta)
                conn.execute("UPDATE papers SET meta_json=?, updated_at=? WHERE paper_id=?",
                             (json.dumps(meta, ensure_ascii=False), now, pid))

            summary["counts"]["p6c_units"] += len(p6c_units)
            summary["counts"]["host_agent_extra_units"] += extras
            summary["counts"]["deduped_host_agent_overlaps"] += deduped
            summary["counts"]["total_units"] += len(p6c_units) + extras
            summary["papers"][pid] = {
                "group": "p6c_pilot",
                "tier": "tier_a",
                "units": len(p6c_units) + extras,
                "p6c_original_units": len(p6c_units),
                "human_confirmed": 0,
                "extras_from_host_agent": extras,
                "deduped_host_agent": deduped,
            }

        else:
            src_dir = host_skills / pid
            dst_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_dir / "state.sqlite3", dst_db)
            copied_png = _copy_png_assets(src_dir, dst_dir)
            summary["counts"]["png_assets_copied"] += copied_png
            with closing(sqlite3.connect(str(dst_db))) as conn, conn:
                _ensure_human_reviews_table(conn)
                meta = json.loads(conn.execute("SELECT meta_json FROM papers WHERE paper_id=?", (pid,)).fetchone()[0])
                n_units = conn.execute("SELECT COUNT(*) FROM units").fetchone()[0]
                meta["extraction_tier"] = meta.get("extraction_tier") or "tier_b"
                meta["source_store"] = "host_agent"
                _open_review_gate(meta)
                conn.execute("UPDATE papers SET meta_json=?, updated_at=? WHERE paper_id=?",
                             (json.dumps(meta, ensure_ascii=False), _utc_now(), pid))
            summary["counts"]["host_agent_only_units"] += n_units
            summary["counts"]["total_units"] += n_units
            summary["papers"][pid] = {
                "group": "host_agent_only",
                "tier": meta["extraction_tier"],
                "units": n_units,
                "human_confirmed": 0,
            }

    if cohort_additions and cohort_additions.is_file():
        extracted_set = set(all_papers)
        unextracted = [
            pid for ln in cohort_additions.read_text(encoding="utf-8").splitlines()
            if ln.strip() and (pid := json.loads(ln)["paper_id"]) not in extracted_set
        ]
        summary["unextracted_matched_papers"] = len(unextracted)
        summary["unextracted_paper_ids"] = unextracted

    (staging_out / "unified_manifest.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")

    # Atomically swap staging directory into out_dir (remove previous unified build only, never protected dirs).
    if out_dir.exists():
        backup = out_dir.parent / f".{out_dir.name}.prev"
        if backup.exists():
            shutil.rmtree(backup)
        out_dir.rename(backup)
        staging_out.rename(out_dir)
        shutil.rmtree(backup)
    else:
        staging_out.rename(out_dir)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge v23 confirmed verdicts, P6-C pilot, and host-agent drafts into one unified library.")
    parser.add_argument("--v23-dir", default=".cache/chemex/v23_review")
    parser.add_argument("--p6c-dir", default="data/reactions/p6c_state")
    parser.add_argument("--host-dir", default=".cache/chemex/host-agent")
    parser.add_argument("--out-dir", default="data/unified_reactions")
    parser.add_argument("--cohort-additions", default=".cache/chemex/scale/cohort104_proposed_additions.jsonl")
    parser.add_argument("--allow-rebuild-reviews", action="store_true",
                        help="allow rebuilding when the unified output already holds human_reviews (back it up first)")
    args = parser.parse_args(argv)
    ws = paths.ROOT
    res = build_unified_library(
        v23_dir=(ws / args.v23_dir).resolve(),
        p6c_dir=(ws / args.p6c_dir).resolve(),
        host_dir=(ws / args.host_dir).resolve(),
        out_dir=(ws / args.out_dir).resolve(),
        ws_root=ws,
        cohort_additions=(ws / args.cohort_additions).resolve() if args.cohort_additions else None,
        allow_rebuild_reviews=args.allow_rebuild_reviews,
    )
    print(json.dumps({k: v for k, v in res.items() if k != "papers"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
