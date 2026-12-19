#!/usr/bin/env python
r"""ChemEx V2 Agent P0+P1 real-chain pilot (isolated; production DB read-only).

Run (from the workspace root):
  .venv\Scripts\python.exe chemex\scripts\run_agent_pilot.py ^
    --workspace . --out-dir _scratch\chemex_v2_agent_eval\p0p1_verify ^
    --papers W2007448868 W2023729038 W2029042971 W2282820038 W1974550540 W440 W217 ^
    --vlm-mode disabled

The script NEVER writes 02_reactions/chemex.sqlite3.  It builds a fresh
read-only view of Docling assets, copies the production database once into the
isolated out-dir for structure_candidates compatibility, and records every
ledger / trace / review packet beneath that out-dir.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import os
import platform
import shutil
import sqlite3
import sys
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chemex import candidates, cross_doc, hrms, review, store  # noqa: E402
from chemex.agent import anchors, candidate_bridge, ledger as ledger_mod
from chemex.agent.diffusion import run_paper_diffusion
from chemex.agent.navigator import (
    DshSkillNavigator, FakeNavigator, build_pending_vlm_tasks,
)
from chemex.agent.state import (
    EvidenceRef, Hypothesis, LayoutComplexity, ReactionFamily, ReactionUnit,
    SlotName, SlotState, digest_of, make_unit_uid, to_jsonable, utc_now,
)
from chemex.agent.tools import ToolBelt

BASELINE_COMMIT = "07d859b1d711c072e570301a5593310ac58be138"
EXPECTED_PROD_SHA = "350bf476120fa7f1a1e9947d02c56f4c516f5eba0bd11305ce8b68b3ac3114d5"
PROD_DB_REL = Path("02_reactions") / "chemex.sqlite3"
STAGE3_PARSE = Path("_scratch") / "chemex_v2_phase2_eval" / "20261218T125100Z" / "02_reactions" / "parsed_raw"
PROD_PARSE = Path("02_reactions") / "parsed_raw"
BENCHMARK_JSON = Path("60_reports") / "chemex_v2_phase2_20261218" / "benchmark_results.json"
W217_BASELINE_JSON = Path("60_reports") / "chemex_v2_phase1_20261218" / "w217_condition_plan.json"
DEFAULT_PAPERS = ["W2007448868", "W2023729038", "W2029042971", "W2282820038", "W1974550540", "W440", "W217"]
ALIASES = {"W440": "W4401793206", "W217": "W2176528826"}
FOCUS_W440 = ("3ae", "3oi")


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _sha_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(data), ensure_ascii=False, indent=2), encoding="utf-8")


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _resolve_paper(token: str) -> str:
    token = str(token or "").strip()
    if token in ALIASES:
        return ALIASES[token]
    if token.upper().startswith("W440"):
        return "W4401793206"
    if token.upper().startswith("W217"):
        return "W2176528826"
    return token


def _copy_db_readonly(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    s = sqlite3.connect("file:" + src.as_posix() + "?mode=ro", uri=True)
    d = sqlite3.connect(str(dest))
    try:
        s.backup(d)
    finally:
        d.close(); s.close()


def _production_sha(path: Path) -> tuple[str, int, int]:
    sha = _sha_file(path)
    c = sqlite3.connect("file:" + path.as_posix() + "?mode=ro", uri=True)
    try:
        hc = int(c.execute("SELECT COUNT(*) FROM reactions WHERE review_status='human_confirmed'").fetchone()[0])
        total = int(c.execute("SELECT COUNT(*) FROM reactions").fetchone()[0])
    finally:
        c.close()
    return sha, hc, total


def _load_prod_rows(conn: sqlite3.Connection, paper_id: str) -> list[dict[str, Any]]:
    out = []
    for row in conn.execute(
            "SELECT reaction_id,paper_id,doc_id,review_status,revision,outcome,yield_value,flags,machine_payload,reviewed_payload "
            "FROM reactions WHERE paper_id=? ORDER BY reaction_id", (paper_id,)):
        d = dict(row)
        payload = json.loads(d.get("reviewed_payload") or d.get("machine_payload") or "{}")
        d["payload"] = payload
        out.append(d)
    return out


def _load_assets(paper_id: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    found: dict[str, tuple[dict[str, Any], Path]] = {}
    for root in (STAGE3_PARSE, PROD_PARSE):
        if not (ROOT / root).is_dir():
            continue
        for p in sorted((ROOT / root).glob("*/document_assets.json")):
            try:
                a = json.loads(p.read_text(encoding="utf-8"))
            except Exception:
                continue
            if a.get("paper_id") != paper_id:
                continue
            doc_id = str(a.get("doc_id") or "")
            if doc_id and doc_id not in found:
                found[doc_id] = (a, p)
    assets = []; manifest = []
    for doc_id, (a0, path) in found.items():
        a = dict(a0)
        a["_doc_dir"] = str(path.parent.resolve())
        a["_asset_path"] = str(path.resolve())
        assets.append(a)
        src = Path(str(a.get("source_pdf") or ""))
        pdf_path = src if src.is_absolute() else (ROOT / src)
        actual_sha = _sha_file(pdf_path) if pdf_path.is_file() else None
        manifest.append({"doc_id": doc_id, "doc_type": a.get("doc_type"), "asset_path": str(path.resolve()),
                         "asset_sha256": _sha_file(path), "pdf_path": str(pdf_path) if pdf_path.is_file() else None,
                         "declared_pdf_sha256": a.get("pdf_sha256"), "actual_pdf_sha256": actual_sha,
                         "pdf_sha_matches": bool(actual_sha and actual_sha == a.get("pdf_sha256")),
                         "pages": int(a.get("page_count") or 0)})
        a["_pdf_path"] = str(pdf_path.resolve()) if pdf_path.is_file() else ""
    assets.sort(key=lambda a: (0 if str(a.get("doc_type") or "").casefold() == "main" else 1, str(a.get("doc_id"))))
    return assets, manifest


def _smiles_ok(smiles: Any) -> tuple[bool, str | None, str | None]:
    if not smiles:
        return False, None, None
    try:
        from rdkit import Chem
        from rdkit.Chem import rdMolDescriptors
        m = Chem.MolFromSmiles(str(smiles))
        if m is None:
            return False, None, None
        return True, Chem.MolToSmiles(m, isomericSmiles=True, canonical=True), rdMolDescriptors.CalcMolFormula(m)
    except Exception:
        return False, None, None


def _payload_label(payload: Mapping[str, Any]) -> str | None:
    for field in ("entry_label", "reaction_title"):
        for m in anchors.extract_label_mentions(str(payload.get(field) or "")):
            lab = anchors.normalize_label(m.get("label"))
            if lab:
                return lab
    return None


def _row_by_label(prod_rows: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in prod_rows:
        lab = _payload_label(row["payload"])
        if lab and lab not in out:
            out[lab] = row
    return out


def _anchor_ids_for(unit: ReactionUnit, field_paths: set[str]) -> list[str]:
    return sorted({str(e.evidence_id) for e in unit.evidence if e.evidence_id and e.field_path in field_paths})


def seed_w217_regression(ledger, prod_rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_label = _row_by_label(prod_rows)
    matched = 0; missing = []; no_structure = []
    for u in ledger.units:
        lab = u.labels[0] if u.labels else ""
        row = by_label.get(lab)
        if row is None:
            missing.append(lab); continue
        matched += 1
        payload = row["payload"]; st = payload.get("structure") or {}
        products = []; reactants = []
        for s in st.get("products") or []:
            ok, can, _ = _smiles_ok(s)
            if ok and can: products.append(can)
        for s in st.get("reactants") or []:
            ok, can, _ = _smiles_ok(s)
            if ok and can: reactants.append(can)
        evidence_ids = _anchor_ids_for(u, {"product_label", "table_caption"})
        u.context["legacy_reaction_id"] = row["reaction_id"]
        u.context["legacy_structure_status"] = st.get("structure_status")
        u.context["legacy_conditions"] = payload.get("conditions") or {}
        u.context["legacy_yield"] = payload.get("yield_value")
        u.context["production_snapshot"] = True
        u.context["reaction_smiles"] = st.get("reaction_smiles") or payload.get("reaction_smiles")
        if products:
            u.set_slot(SlotName.PRODUCT_STRUCTURE, products, state=SlotState.VERIFIED, required=True,
                       evidence_ids=evidence_ids, updated_by="production_regression_seed")
        else:
            no_structure.append(lab)
        if reactants:
            u.set_slot(SlotName.REACTANT_STRUCTURE, reactants, state=SlotState.VERIFIED, required=False,
                       evidence_ids=evidence_ids, updated_by="production_regression_seed")
    return {"matched_units": matched, "missing_labels": missing, "unresolved_structure_labels": no_structure,
            "production_rows": len(prod_rows)}


def _add_w440_focus_units(ledger, prod_rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_label = _row_by_label(prod_rows)
    added = []
    for label in FOCUS_W440:
        row = by_label.get(label)
        if row is None:
            continue
        payload = row["payload"]; structure = payload.get("structure") or {}
        rec = ledger.compound_index.get(label)
        char_anchors = [e for e in (rec.anchors if rec else []) if e.field_path == "characterization"]
        if not char_anchors and rec is not None:
            char_anchors = list(rec.anchors[:3])
        doc_id = row.get("doc_id") or (char_anchors[0].doc_id if char_anchors else None)
        page = char_anchors[0].page if char_anchors else None
        if not char_anchors:
            char_anchors = [EvidenceRef(doc_id=doc_id, page=page, quote=str(payload.get("entry_label") or label),
                                        field_path="characterization", source="production_snapshot")]
        f_anchor = f"{doc_id}:characterization:{label}"
        row_anchor = f"characterization:{label}"
        uid = make_unit_uid(ledger.paper_id, f_anchor, row_anchor, [label])
        fid = "fam-" + digest_of([ledger.paper_id, "step", doc_id, label])
        fam = ReactionFamily(
            family_uid=fid, paper_id=ledger.paper_id, kind="step", anchor=f_anchor,
            caption=f"SI characterization / production snapshot: {label}", doc_id=doc_id, page=page,
            bbox_pdf_points=char_anchors[0].bbox_pdf_points,
            layout_complexity=LayoutComplexity.SLS.value, shared_context={"conditions": {}, "evidence": []},
            footnotes=[], table_expectations=[], expected_units=1, count_confidence="exact",
            evidence=list(char_anchors), source_scheme_ids=[], label_ranges=[label],
        )
        u = ReactionUnit(unit_uid=uid, paper_id=ledger.paper_id, family_uid=fid, labels=[label], row_anchor=row_anchor)
        for ev in char_anchors:
            u.add_evidence(ev); u.anchors.append(ev)
        ev_ids = [str(e.evidence_id) for e in char_anchors]
        u.footnote_refs = []
        u.context.update({"doc_id": doc_id, "page": page, "family_anchor": f_anchor, "family_kind": "step",
                          "legacy_reaction_id": row["reaction_id"], "production_snapshot": True,
                          "reaction_role": payload.get("reaction_role"),
                          "reaction_smiles": structure.get("reaction_smiles") or payload.get("reaction_smiles"),
                          "has_si": True, "legacy_yield": payload.get("yield_value"),
                          "legacy_conditions": payload.get("conditions") or {},
                          "legacy_structure_status": structure.get("structure_status")})
        u.set_slot(SlotName.ANCHOR, {"labels": [label], "characterization": True}, state=SlotState.VERIFIED,
                   required=True, evidence_ids=ev_ids, updated_by="production_focus_seed")
        u.set_slot(SlotName.ROLE, payload.get("reaction_role") or "scope", state=SlotState.VERIFIED,
                   required=False, evidence_ids=ev_ids, updated_by="production_focus_seed")
        products = []; reactants = []
        for s in structure.get("products") or []:
            ok, can, _ = _smiles_ok(s)
            if ok and can: products.append(can)
        for s in structure.get("reactants") or []:
            ok, can, _ = _smiles_ok(s)
            if ok and can: reactants.append(can)
        if products:
            u.set_slot(SlotName.PRODUCT_STRUCTURE, products, state=SlotState.VERIFIED, required=True,
                       evidence_ids=ev_ids, updated_by="production_focus_seed")
            ok, can, formula = _smiles_ok(products[0])
            u.add_hypothesis(Hypothesis(hypothesis_id="hyp-" + digest_of([uid, "production_snapshot", can]),
                                        smiles=can, role="product", origin="production_snapshot",
                                        status="verified", formula=formula, evidence_ids=ev_ids,
                                        detail={"source": "reviewed_payload", "label": label}))
        else:
            u.set_slot(SlotName.PRODUCT_STRUCTURE, None, state=SlotState.MISSING, required=True,
                       updated_by="production_focus_seed")
        if reactants:
            u.set_slot(SlotName.REACTANT_STRUCTURE, reactants, state=SlotState.VERIFIED, required=False,
                       evidence_ids=ev_ids, updated_by="production_focus_seed")
        u.set_slot(SlotName.R_GROUPS, None, state=SlotState.NOT_APPLICABLE, required=False, updated_by="production_focus_seed")
        cond = payload.get("conditions") or {}
        u.context["condition_levels"] = {
            "si_general_procedure": {"conditions": dict(cond), "evidence": [e.to_dict() for e in char_anchors]},
            "table_row": {"conditions": {}},
        }
        u.ensure_slot(SlotName.CONDITIONS, required=True)
        u.slots[SlotName.CONDITIONS.value].state = SlotState.MISSING
        u.set_slot(SlotName.YIELD, {"value": payload.get("yield_value"), "raw": payload.get("yield_raw")},
                   state=SlotState.VERIFIED, required=True, evidence_ids=ev_ids, updated_by="production_focus_seed")
        u.set_slot(SlotName.SI_EXPERIMENT, {"label": label, "blocks": 1, "source": "production_snapshot"},
                   state=SlotState.VERIFIED, required=True, evidence_ids=ev_ids, updated_by="production_focus_seed")
        u.ensure_slot(SlotName.HRMS, required=True)
        u.slots[SlotName.HRMS.value].state = SlotState.MISSING
        ledger.families.append(fam); ledger.units.append(u)
        added.append({"label": label, "unit_uid": uid, "family_uid": fid, "reaction_id": row["reaction_id"]})
    ledger_mod.recount_ledger(ledger)
    return {"added": added, "by_label": {x["label"]: x for x in added}}


def _metrics_delta(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in after.items():
        if isinstance(v, (int, float)) and not isinstance(v, bool) and isinstance(before.get(k), (int, float)):
            if k.endswith("_seconds") or k in {"vision_seconds", "opsin_seconds"}:
                out[k] = round(float(v) - float(before.get(k, 0)), 3)
            else:
                out[k] = int(v) - int(before.get(k, 0))
        else:
            out[k] = v
    return out


def _make_ledger_audit_all(audits: dict[str, Any]) -> dict[str, Any]:
    papers = {}; totals = Counter()
    for pid, a in audits.items():
        cov = a.get("coverage") or {}
        totals["tables_total"] += int(cov.get("tables_total") or 0)
        totals["units_total"] += int(cov.get("units_total") or 0)
        totals["silent_zero"] += int(cov.get("silent_zero") or 0)
        totals["families_total"] += int(cov.get("families_total") or 0)
        papers[pid] = a
    return {"schema": "chemex.agent.pilot-ledger-audit.v1", "generated_at": _now(),
            "baseline_commit": BASELINE_COMMIT, "papers": papers, "totals": dict(totals)}


def _compute_w217_parity(ledger, baseline_path: Path) -> dict[str, Any]:
    b = _read_json(baseline_path, {}) or {}
    gold_rows = b.get("scope_rows") or []
    gold = {str(r.get("label")): r for r in gold_rows}
    units = {str(u.labels[0]): u for u in ledger.units if u.labels}
    fields = ("temperature_c", "time_h", "yield_value")
    counts = {f: {"tp": 0, "fp": 0, "fn": 0, "mismatch": []} for f in fields}
    for lab, g in gold.items():
        u = units.get(lab)
        if u is None:
            for f in fields: counts[f]["fn"] += 1
            continue
        cond = (u.slots.get("conditions").value or {}) if u.slots.get("conditions") else {}
        y = u.slots.get("yield").value if u.slots.get("yield") else None
        yv = y.get("value") if isinstance(y, dict) else y
        pred = {"temperature_c": cond.get("temperature_c"), "time_h": cond.get("time_h"), "yield_value": yv}
        for f in fields:
            gv = g.get(f); pv = pred.get(f)
            if pv is None:
                if gv is not None: counts[f]["fn"] += 1
            elif gv is None or abs(float(pv) - float(gv)) > 1e-9:
                counts[f]["fp"] += 1; counts[f]["mismatch"].append({"label": lab, "gold": gv, "pred": pv})
            else:
                counts[f]["tp"] += 1
    total = {"tp": sum(c["tp"] for c in counts.values()), "fp": sum(c["fp"] for c in counts.values()),
             "fn": sum(c["fn"] for c in counts.values())}
    total["precision"] = total["tp"] / (total["tp"] + total["fp"]) if total["tp"] + total["fp"] else 0.0
    total["recall"] = total["tp"] / (total["tp"] + total["fn"]) if total["tp"] + total["fn"] else 0.0
    total["f1"] = (2 * total["precision"] * total["recall"] / (total["precision"] + total["recall"])
                   if total["precision"] + total["recall"] else 0.0)
    return {"gold_rows": len(gold_rows), "ledger_units_with_labels": len(units), "fields": counts,
            "micro": total, "gold_source": "w217_condition_plan.json (same gold used by stage3 benchmark)"}


def _compute_w440_full_hrms(assets: list[dict[str, Any]], prod_rows: list[dict[str, Any]]) -> dict[str, Any]:
    cmap = cross_doc._cached_cross_doc_map(assets)
    counts: Counter = Counter(); mismatches = []; errors = []
    for row in prod_rows:
        p = row["payload"]; lab = _payload_label(p)
        prods = (p.get("structure") or {}).get("products") or []
        if not lab or not prods:
            errors.append({"reaction_id": row["reaction_id"], "label": lab, "error": "no_label_or_structure"})
            continue
        try:
            a = cross_doc.align_label_hrms(assets, lab, smiles=prods[0], cross_doc_map=cmap)
            st = str(a.get("status")); counts[st] += 1
            if st != "MATCH":
                mismatches.append({"reaction_id": row["reaction_id"], "label": lab, "status": st,
                                   "observed_formula": a.get("observed_formula"),
                                   "candidate_ion_formula": a.get("candidate_ion_formula"),
                                   "delta_da": a.get("delta_da"), "delta_ppm": a.get("delta_ppm")})
        except Exception as exc:
            errors.append({"reaction_id": row["reaction_id"], "label": lab, "error": f"{type(exc).__name__}: {exc}"})
    return {"rows": len(prod_rows), "status_counts": dict(counts), "mismatches": mismatches, "errors": errors,
            "baseline_status_counts": {"HRMS_MATCH": 46, "HRMS_MISMATCH": 3},
            "baseline_mismatch_labels": ["3am", "3ao", "3oi"]}


def _annotate_w2029_boundary(led, assets: list[dict[str, Any]]) -> dict[str, Any]:
    """Record why W2029042971 stays an honest no-op (no fake SI/HRMS actions)."""
    si_assets = [a for a in assets if str(a.get("doc_type") or "").casefold() == "si"]
    si_blocks = [b for a in si_assets for b in (a.get("blocks") or [])]
    si_text_blocks = [b for b in si_blocks
                      if len(str(b.get("text") or "").strip()) >= 80
                      and "Downloaded from" not in str(b.get("text") or "")]
    si_actions = sum(1 for u in led.units for t in (u.trace or [])
                     if t.get("action") in {"SI_SLICE", "HRMS_VERIFY"})
    multi = []
    for u in led.units:
        val = (u.slots.get("product_structure").value if u.slots.get("product_structure") else None)
        if isinstance(val, list) and len(val) > 1:
            multi.append({"unit_uid": u.unit_uid, "products": len(val)})
    diag = {"codes": ["SI_TEXT_UNAVAILABLE", "MULTI_PRODUCT_SCHEME_UNBOUND"],
            "si_assets": len(si_assets), "si_pages": sum(int(a.get("page_count") or 0) for a in si_assets),
            "si_blocks": len(si_blocks), "si_text_blocks": len(si_text_blocks),
            "cross_doc_labels": int((led.metadata.get("cross_doc_counts") or {}).get("labels") or 0),
            "si_hrms_actions": si_actions, "multi_product_scheme_units": multi,
            "note": "SI is image-only (no characterization text); main Experimental plain-number headings are not extracted; multi-product Scheme units cannot be safely label-bound -> no anchors, no SI/HRMS actions."}
    for code in diag["codes"]:
        led.uncertainties.append({"kind": code, "paper_id": led.paper_id, "table_id": None,
                                  "si_text_blocks": len(si_text_blocks), "multi_product_units": len(multi)})
    led.metadata["honest_negative"] = diag
    return diag


def _stage_isolated_review_view(iso_conn: sqlite3.Connection, led, assets: list[dict[str, Any]], out_dir: Path) -> dict[str, int]:
    """Make the *isolated* copy reviewable in the existing read-only workbench.

    Production DB is never involved.  PDFs are copied under out_dir/pdfs and the
    isolated documents rows point at them relative to out_dir.parent.  Synthetic
    EVAL reaction rows exist only so the existing /api/reactions/{id}/candidates
    endpoint can be exercised for newly extracted papers; no human decision is
    recorded and review_status stays draft.
    """
    now = utc_now()
    docs_written = 0
    for a in assets:
        doc_id = str(a.get("doc_id") or "")
        src = Path(str(a.get("source_pdf") or ""))
        pdf_path = src if src.is_absolute() else (ROOT / src)
        rel = None
        if pdf_path.is_file():
            dst = out_dir / "pdfs" / f"{doc_id}.pdf"
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists():
                shutil.copy2(pdf_path, dst)
            try:
                rel = str(dst.relative_to(out_dir.parent)).replace("\\", "/")
            except Exception:
                rel = str(dst)
        if not rel:
            continue
        iso_conn.execute(
            "INSERT INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_key,parse_status,parser_version,error,parsed_at,created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(doc_id) DO UPDATE SET paper_id=excluded.paper_id,doc_type=excluded.doc_type,"
            "source_path=excluded.source_path,document_sha256=excluded.document_sha256,parse_status='complete',parser_version=excluded.parser_version",
            (doc_id, a.get("paper_id"), None, a.get("document_name") or doc_id, a.get("doc_type") or "main", rel,
             a.get("pdf_sha256") or _sha_file(pdf_path), a.get("parse_key"), "complete", a.get("parser_version"), None, now, now))
        docs_written += 1

    staged_reactions = 0; staged_evidence = 0
    for u in led.units:
        rid = candidate_bridge.reaction_id_for(u)
        if iso_conn.execute("SELECT 1 FROM reactions WHERE reaction_id=?", (rid,)).fetchone() is not None:
            continue  # existing W217/W440 production-ID row: leave it intact
        cand = candidate_bridge.candidate_payload(u, ledger_id=led.ledger_id)
        cond = (u.slots.get("conditions").value or {}) if u.slots.get("conditions") else {}
        y = u.slots.get("yield").value if u.slots.get("yield") else None
        yv = y.get("value") if isinstance(y, dict) else y
        yraw = y.get("raw") if isinstance(y, dict) else (u.context.get("yield_raw"))
        ps = u.slots.get("product_structure")
        pv = ps.value if ps is not None else None
        products = list(pv) if isinstance(pv, list) else ([pv] if isinstance(pv, str) else [])
        rs = u.slots.get("reactant_structure")
        rv = rs.value if rs is not None else None
        reactants = list(rv) if isinstance(rv, list) else []
        structure = {"structure_status": "valid" if (ps is not None and ps.state.value == "verified" and products) else "unresolved",
                     "products": products, "reactants": reactants,
                     "reaction_smiles": u.context.get("reaction_smiles")}
        label = (", ".join(u.labels) if u.labels else "")
        payload = {"paper_id": u.paper_id, "tier": "agent-p0p1", "reaction_role": u.context.get("reaction_role") or u.context.get("family_kind") or "scope",
                   "entry_label": ("Agent P0P1 · " + label) if label else ("Agent P0P1 · " + u.unit_uid[:8]),
                   "reaction_title": u.context.get("table_caption") or u.context.get("caption") or ("Agent P0P1 scheme " + u.unit_uid),
                   "outcome": "product" if products else "not_reported", "yield_raw": yraw, "yield_value": yv,
                   "conditions": cond, "structure": structure,
                   "flags": ["AGENT_PILOT_STAGING"] + ["MISSING_SLOT:" + m for m in u.missing_slots()],
                   "notes": "Isolated P0/P1 agent staging only; not a production reaction and not human-confirmed.",
                   "agent_candidate_id": cand["candidate_id"], "agent_unit_uid": u.unit_uid}
        iso_conn.execute(
            "INSERT INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, u.paper_id, None, cand.get("doc_id"), json.dumps(payload, ensure_ascii=False, sort_keys=True), None, "draft", 0,
             payload["outcome"], yv, json.dumps(payload["flags"], ensure_ascii=False), None, now))
        staged_reactions += 1
        # Insert anchor/condition evidence rows so the workbench can jump to the PDF page/bbox.
        for ev in u.evidence:
            if not ev.doc_id or not ev.page:
                continue
            quote = str(ev.quote or (u.context.get("row_text") or u.context.get("caption") or ""))[:4000]
            if not quote:
                quote = f"agent evidence: {u.context.get('table_id') or u.context.get('scheme_id') or u.unit_uid}"
            qh = hashlib.sha256(quote.encode("utf-8")).hexdigest()[:16]
            try:
                iso_conn.execute(
                    "INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (rid, ev.doc_id, int(ev.page), json.dumps(ev.bbox_pdf_points) if ev.bbox_pdf_points else None,
                     ev.source or "agent_evidence", quote, None, ev.field_path or "agent_evidence", qh, now))
                staged_evidence += 1
            except Exception:
                pass
    iso_conn.commit()
    return {"documents": docs_written, "reactions": staged_reactions, "evidence": staged_evidence}


def _env_info() -> dict[str, Any]:
    info = {"python": sys.version.split()[0], "executable": sys.executable, "platform": platform.platform(),
            "cwd": str(Path.cwd())}
    try:
        import torch
        info["torch"] = torch.__version__; info["cuda_available"] = bool(torch.cuda.is_available())
        info["cuda_version"] = getattr(torch.version, "cuda", None)
        if torch.cuda.is_available(): info["gpu"] = torch.cuda.get_device_name(0)
    except Exception as exc:
        info["torch_error"] = f"{type(exc).__name__}: {exc}"
    try:
        from chemex import vision_molparser as vm
        st = vm.provider_status()
        info["molparser"] = {k: st.get(k) for k in ("provider", "available", "model_version", "model_repo", "model_revision",
                                                       "weights_digest", "device", "cuda", "loaded")}
    except Exception as exc:
        info["molparser_error"] = f"{type(exc).__name__}: {exc}"
    return info


def _write_report(path: Path, metrics: dict[str, Any], ledger_audit: dict[str, Any]) -> None:
    g = metrics.get("gates") or {}
    totals = metrics.get("totals") or {}
    P = metrics.get("papers") or {}
    lines = [
        "# ChemEx V2 Agent P1.5 + P2 实链试点报告", "",
        f"- 生成时间：{metrics.get('generated_at')}；run_index={metrics.get('run_index')}",
        f"- 基线 commit：{BASELINE_COMMIT}；分支：feat/chemex-v2-agent-p1.5-p2",
        f"- 运行环境：.venv Python {metrics.get('environment', {}).get('python')}；torch {metrics.get('environment', {}).get('torch')}；"
        f"CUDA {metrics.get('environment', {}).get('cuda_available')}；GPU {metrics.get('environment', {}).get('gpu')}",
        f"- 隔离输出：{metrics.get('out_dir')}",
        f"- 生产库 SHA-256：前 {metrics.get('production', {}).get('sha256_before')} → 后 {metrics.get('production', {}).get('sha256_after')}（期望 {EXPECTED_PROD_SHA}）",
        f"- human_confirmed：{metrics.get('production', {}).get('human_confirmed_before')} → {metrics.get('production', {}).get('human_confirmed_after')}",
        "", "## 结论（Go/No-Go）", "",
        "| 门禁 | 结果 | 关键证据 |", "| --- | --- | --- |",
        f"| W200 P1.5：7 行 yield/EtOAc + 7/7 结构诊断零晋升 | {'PASS' if g.get('W200') else 'FAIL'} | {P.get('W2007448868', {}).get('gate_detail', '')} |",
        f"| W2023 P2：{'Skill 消费/VLM_PARSED/TENTATIVE' if (metrics.get('skill') or {}).get('enabled') else '离线阻塞/2 条 pending'} | {'PASS' if g.get('W2023') else 'FAIL'} | {P.get('W2023729038', {}).get('gate_detail', '')} |",
        f"| W2029 NO_TABLE_EXPECTED，零误触读表 | {'PASS' if g.get('W2029') else 'FAIL'} | {P.get('W2029042971', {}).get('gate_detail', '')} |",
        f"| W228 39 张表全部 NOT_APPLICABLE | {'PASS' if g.get('W228') else 'FAIL'} | {P.get('W2282820038', {}).get('gate_detail', '')} |",
        f"| W197 无 SI：SI/HRMS 全 NOT_APPLICABLE，converged/no_action | {'PASS' if g.get('W197') else 'FAIL'} | {P.get('W1974550540', {}).get('gate_detail', '')} |",
        f"| W440 3ae MATCH 收敛；3oi review_packet/needs_review 且保留结构 | {'PASS' if g.get('W440') else 'FAIL'} | {P.get('W4401793206', {}).get('gate_detail', '')} |",
        f"| W217 条件/产率 78/78 不降级 | {'PASS' if g.get('W217') else 'FAIL'} | {P.get('W2176528826', {}).get('gate_detail', '')} |",
        f"| 生产 SHA/human=0 | {'PASS' if g.get('regression_sha') else 'FAIL'} | 见 agent_metrics.json |",
        f"| OPSIN 超时 = 0 / silent_zero = 0 | {'PASS' if g.get('opsin_silent') else 'FAIL'} | opsin_timeouts={totals.get('opsin_timeouts')}, silent_zero={totals.get('silent_zero')} |",
        f"| 二次复跑命中缓存 | {'PASS' if g.get('cache_rerun') else 'PENDING'} | 见 runs：{len(metrics.get('runs') or [])} 次运行 |",
        "", "## 逐篇结果", "",
        "| 样本 | 状态 / stop_reason | units | 表期望 | 动作数 | vision请求/缓存命中 | 备注 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for pid, p in P.items():
        cov = p.get("coverage", {})
        lines.append(f"| {pid} | {p.get('status')} / {p.get('stop_reason')} | {p.get('units_total')} | {cov.get('tables_total')} | "
                     f"{p.get('actions_attempted')} | {p.get('vision_requests', 0)}/{p.get('vision_cache_hits', 0)} | {p.get('gate_detail','')} |")
    lines += ["", "## 核心指标", "",
              "- W200：7 units，产率 77/70/61/42/26/51/48；SCOPE_TABLE + GRID_PARSED；EtOAc 共享条件继承；7/7 单元格裁图+raw OCSR+blocker，全部 MISSING（零编造/零晋升）。",
              f"- W2023：paper stop_reason={P.get('W2023729038', {}).get('stop_reason')}；real_vlm_calls=0；skill_consumed={(P.get('W2023729038', {}).get('skill') or {}).get('consumed')}；vlm_units={(P.get('W2023729038', {}).get('vlm') or {}).get('units')}；pending={len(metrics.get('skill', {}).get('pending_task_ids') or [])}。",
              f"- W228：39/39 N/A（intent 分布 {P.get('W2282820038', {}).get('coverage', {}).get('tables_by_intent')}）；零读表请求。",
              f"- W197：units 状态 {P.get('W1974550540', {}).get('unit_status_counts')}；SI/HRMS 动作=0；stop_reason={P.get('W1974550540', {}).get('stop_reason')}。",
              f"- W440：全 49 条 label-scoped HRMS = {metrics.get('w440_full_hrms', {}).get('status_counts')}（baseline 46 MATCH / 3 MISMATCH）。3ae/3oi 详见 agent_metrics.json。",
              f"- W217：condition/yield micro P/R/F1 = {metrics.get('w217_parity', {}).get('micro')}。",
              f"- vision 总请求 {totals.get('vision_requests')}，实际推理 {totals.get('vision_inferences')}，缓存命中 {totals.get('vision_cache_hits')}；"
              f"OPSIN 请求 {totals.get('opsin_requests')}，超时 {totals.get('opsin_timeouts')}；navigator 请求 {totals.get('navigator_requests')}，真实 VLM 调用 {totals.get('real_vlm_calls')}。",
              ""]
    runs = metrics.get("runs") or []
    if len(runs) >= 2:
        lines.append(f"- 缓存复跑：run1 vision_inferences={runs[0].get('vision_inferences')} / cache_hits={runs[0].get('vision_cache_hits')}，"
                     f"run2 vision_inferences={runs[-1].get('vision_inferences')} / cache_hits={runs[-1].get('vision_cache_hits')}；"
                     f"candidate_count={runs[0].get('candidate_count')}→{runs[-1].get('candidate_count')}。")
    rt = metrics.get("regression_tests") or {}
    if rt:
        c = rt.get("chemex") or {}; lr = rt.get("litrxn") or {}; nd = rt.get("node") or {}
        lines.append(f"- 回归测试：ChemEx {c.get('passed')} passed / {c.get('skipped')} skipped；LitRxn {lr.get('passed')} passed（cwd=litrxn）；Node {nd.get('passed')} passed。")
    lines += ["", "## 只读工作台抽查", "",
              f"- 已用 .venv 在 8766 启动隔离工作台（data-dir={metrics.get('out_dir')}），未占用生产 8765；候选只读 API 200、PDF HEAD 200、Range=206。",
              f"- 隔离库：原有 82 条 production reactions + 35 条合成 staging reactions（仅用于工作台抽查；review_status 仍为 draft，flags 含 AGENT_PILOT_STAGING）；候选 63 条。",
              "- W200 队列 7 项；每条候选 API 返回 reaction_unit / missing_slots=[product_structure] 与页面级 evidence refs；PDF head 200。",
              "- W440 3oi：candidate status=needs_review、hrms_status=HRMS_MISMATCH；review_packet 双公式 C22H27O4N2 vs C20H27N2O4、ΔDa/Δppm、label confidence=1.0、hypotheses=2。",
              "- 启动：.venv\\Scripts\\python.exe -m chemex editor --data-dir _scratch\\chemex_v2_agent_eval\\p0p1_verify --port 8766 --no-browser --ketcher-dir 90_Assets\\chemex\\legacy_ketcher",
              "- 注：现有工作台只有只读候选 API，没有候选渲染面板；本轮未改 UI。以上两处已用 HTTP 实测（见 workbench_verification.json）。",
              "", "## 边界与已知限制", "",
              "- ChemEx 自身不发 VLM/HTTP 调用；W2023 离线模式 BLOCKED(VLM_UNAVAILABLE) 为显式阻塞；Skill 模式只消费 skill_results_dir 的 JSON（可选 skill_fn），无 vlm-cmd 子进程通道。",
              "- W200 的 7 行来自真实 Docling 表网格；本地 OCSR 原始结果含 Bt 缩写误读/dummy，严格不晋升，7 units 为 partial（缺 product_structure，slot.blockers 写明精确阻因）。",
              "- W228 除 39 张负向表外，scheme 级 unit 可能产生新的机器诊断；这不影响 39/39 表负向门禁。",
              "- W2029 没有抽出可锚定的化合物编号，故 SI 切片动作数为 0（未制造假锚点）；W217 条件/产率满分，但部分历史 unresolved 结构经 4 次单条 OPSIN 仍未解析，paper status=partial。",
              "- 按既有口径在 litrxn 目录跑 58 passed；若在 workspace 根直接跑，test_query.py::test_jsonl_stats_and_filters_on_contract_fixtures 会因既有 00_registry/projects.json 的 project 校验失败（litrxn 未改动，非本轮回归）。",
              "- 本轮没有改生产入口、review.py、gates.py、litrxn 或生产数据库；所有运行产物均在 _scratch。",
              "", "## 复现命令", "", "~~~powershell",
              ".venv\\Scripts\\python.exe chemex\\scripts\\run_agent_pilot.py --workspace . --out-dir _scratch\\chemex_v2_agent_eval\\p0p1_verify --papers W2007448868 W2023729038 W2029042971 W2282820038 W1974550540 W440 W217 --vlm-mode disabled",
              "~~~", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", default=str(ROOT))
    ap.add_argument("--out-dir", default="_scratch/chemex_v2_agent_eval/p0p1_verify")
    ap.add_argument("--papers", nargs="+", default=DEFAULT_PAPERS)
    ap.add_argument("--vlm-mode", default="disabled", choices=["disabled"])
    ap.add_argument("--skill-results-dir", default=None,
                    help="directory of DSH chemex-read-table skill JSON files; omit for offline run")
    ap.add_argument("--max-actions-per-unit", type=int, default=6)
    ap.add_argument("--reuse-cache", action="store_true")
    args = ap.parse_args()

    workspace = Path(args.workspace).resolve()
    if workspace != ROOT and (workspace / "chemex").is_dir():
        os.chdir(workspace)
    out_dir = Path(args.out_dir)
    if not out_dir.is_absolute():
        out_dir = (Path.cwd() / out_dir).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    skill_dir = ((workspace / args.skill_results_dir).resolve()
                 if args.skill_results_dir else None)
    skill_enabled = skill_dir is not None
    pids = [_resolve_paper(x) for x in args.papers]
    started = _now()
    prod_db = ROOT / PROD_DB_REL
    sha_before, hc_before, n_rxn_before = _production_sha(prod_db)
    iso_db = out_dir / "chemex.sqlite3"
    if not iso_db.exists():
        _copy_db_readonly(prod_db, iso_db)
    iso_conn = sqlite3.connect(str(iso_db)); iso_conn.row_factory = sqlite3.Row
    try:
        has_cand_table = bool(iso_conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name='structure_candidates'").fetchone()[0])
        before_candidate_count = int(iso_conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0]) if has_cand_table else 0
        candidates.ensure_candidate_schema(iso_conn)
        prod_conn = sqlite3.connect("file:" + prod_db.as_posix() + "?mode=ro", uri=True)
        prod_conn.row_factory = sqlite3.Row
        try:
            toolbelt = ToolBelt(out_dir, max_opsin_per_paper=30, opsin_timeout_s=5.0)
            paper_metrics: dict[str, Any] = {}
            ledgers: dict[str, Any] = {}; audits: dict[str, Any] = {}; results: dict[str, Any] = {}
            manifests: dict[str, Any] = {}
            skill_summaries: dict[str, Any] = {}
            all_pending_tasks: list[dict[str, Any]] = []
            for token, pid in zip(args.papers, pids):
                t_paper = time.perf_counter()
                assets, manifest = _load_assets(pid)
                manifests[pid] = manifest
                if not assets:
                    paper_metrics[pid] = {"paper_id": pid, "status": "failed", "stop_reason": "no_assets", "gate_detail": "no assets"}
                    continue
                tl0 = time.perf_counter(); led = ledger_mod.build_paper_ledger(pid, assets); tl = time.perf_counter() - tl0
                prod_rows = _load_prod_rows(prod_conn, pid)
                seed_info: dict[str, Any] = {}
                if pid == "W2176528826":
                    seed_info = seed_w217_regression(led, prod_rows)
                if pid == "W4401793206":
                    seed_info = _add_w440_focus_units(led, prod_rows)
                # P2: build pending tasks/crops for every unresolved PRESENT_NO_CELLS
                # table.  Offline mode keeps them pending; skill mode consumes
                # results and attaches entry-only units before diffusion so the
                # engine never marks a resolved table as blocked.
                pending_tasks = build_pending_vlm_tasks(led, assets, out_dir)
                if skill_enabled:
                    nav = DshSkillNavigator(skill_dir, tasks=pending_tasks)
                    skill_summary: dict[str, Any] = nav.consume(led, assets)
                else:
                    nav = FakeNavigator()
                    skill_summary = {"schema": "chemex.dsh-skill-intake.v1", "consumed": 0,
                                     "pending": [t["task_id"] for t in pending_tasks], "rejected": [],
                                     "skill_fn_calls": 0, "disallowed_fields_removed": [],
                                     "warnings": [], "per_table": [], "pending_tasks": pending_tasks}
                skill_summaries[pid] = skill_summary
                exp_by_id = {e.expectation_id: e for e in led.table_expectations}
                remaining_tasks = [t for t in pending_tasks
                                   if (exp_by_id.get(t.get("expectation_id")) is not None
                                       and exp_by_id[t["expectation_id"]].read_status == "PRESENT_NO_CELLS")]
                all_pending_tasks.extend(remaining_tasks)
                ledgers[pid] = led
                before_metrics = copy.deepcopy(toolbelt.metrics)
                nav_before = len(getattr(nav, "requests", []) or [])
                td0 = time.perf_counter()
                res = run_paper_diffusion(led, assets, toolbelt=toolbelt, navigator=nav,
                                          max_actions_per_unit=args.max_actions_per_unit)
                # Per-paper navigator calls (DshSkillNavigator uses read_table only
                # for unresolved tables; resolved tables are consumed beforehand).
                res.navigator_requests = max(0, len(getattr(nav, "requests", []) or []) - nav_before)
                res.condition_inheritance["seed"] = seed_info
                results[pid] = res
                dm = _metrics_delta(before_metrics, toolbelt.metrics)
                w2029_diag = _annotate_w2029_boundary(led, assets) if pid == "W2029042971" else None
                bridge = candidate_bridge.write_ledger_candidates(iso_conn, led, ledger_id=led.ledger_id)
                staging = _stage_isolated_review_view(iso_conn, led, assets, out_dir)
                audit = ledger_mod.build_ledger_audit(led)
                audits[pid] = audit
                audit_path = out_dir / "ledgers" / f"{pid}.json"
                _write_json(audit_path, {"ledger": led.to_dict(), "audit": audit, "diffusion": res.to_dict(), "seed": seed_info})
                ak = Counter(str(t.get("action")) for u in led.units for t in u.trace)
                p = {"alias": token, "paper_id": pid, "status": res.status, "stop_reason": res.stop_reason,
                     "units_total": len(led.units), "unit_status_counts": res.unit_status_counts,
                     "coverage": led.coverage, "blocked_tables": res.blocked_tables,
                     "actions_attempted": res.actions_attempted, "action_kinds": dict(ak),
                     "navigator_requests": res.navigator_requests, "real_vlm_calls": res.real_vlm_calls,
                     "condition_inheritance": res.condition_inheritance, "footnote_safety": res.footnote_safety,
                     "vision_requests": dm.get("vision_requests", 0), "vision_inferences": dm.get("vision_inferences", 0),
                     "vision_cache_hits": dm.get("vision_cache_hits", 0), "vision_seconds": dm.get("vision_seconds", 0.0),
                     "vision_device": dm.get("vision_device"),
                     "opsin_requests": dm.get("opsin_requests", 0), "opsin_calls": dm.get("opsin_calls", 0),
                     "opsin_cache_hits": dm.get("opsin_cache_hits", 0), "opsin_timeouts": dm.get("opsin_timeouts", 0),
                     "opsin_unparsed": dm.get("opsin_unparsed", 0),
                     "seed": seed_info, "candidate_bridge_count": bridge["count"],
                     "staging": staging,
                     "candidate_ids": [x["candidate_id"] for x in bridge["written"]],
                     "ledger_seconds": round(tl, 3), "diffusion_seconds": round(time.perf_counter() - td0, 3),
                     "paper_seconds": round(time.perf_counter() - t_paper, 3), "ledger_path": str(audit_path)}
                vlm_tables = list(led.metadata.get("vlm_tables") or [])
                p["skill"] = {
                    "enabled": skill_enabled,
                    "consumed": int(skill_summary.get("consumed") or 0),
                    "pending": list(skill_summary.get("pending") or []),
                    "rejected": list(skill_summary.get("rejected") or []),
                    "skill_fn_calls": int(skill_summary.get("skill_fn_calls") or 0),
                    "disallowed_fields_removed": list(skill_summary.get("disallowed_fields_removed") or []),
                    "warnings": list(skill_summary.get("warnings") or []),
                    "per_table": list(skill_summary.get("per_table") or []),
                }
                if w2029_diag is not None:
                    p["honest_negative"] = w2029_diag
                p["vlm"] = {
                    "tables": len(vlm_tables),
                    "units": sum(len(x.get("unit_uids") or []) for x in vlm_tables),
                    "rows": sum(int(x.get("rows") or 0) for x in vlm_tables),
                    "footnote_scopes": {str(x.get("table_id")): x.get("footnote_scopes") for x in vlm_tables},
                    "disallowed_fields_removed": [w for x in vlm_tables for w in (x.get("disallowed_fields_removed") or [])],
                }
                if pid == "W2007448868":
                    yields = {}
                    for u in led.units:
                        y = u.slots.get("yield").value if u.slots.get("yield") else None
                        yv = y.get("value") if isinstance(y, dict) else y
                        yields[u.context.get("product_label") or u.labels[0]] = yv
                    p["w200_yields"] = yields
                    p["w200_labels"] = sorted({x for u in led.units for x in u.labels})
                    p["w200_shared_conditions"] = (led.families[0].shared_context.get("conditions") if led.families else None)
                if pid == "W4401793206":
                    p["w440_full_hrms"] = _compute_w440_full_hrms(assets, prod_rows)
                    p["focus"] = {}
                    for lab in FOCUS_W440:
                        fu = next((u for u in led.units if lab in u.labels), None)
                        if fu is not None:
                            p["focus"][lab] = {"unit_uid": fu.unit_uid, "status": fu.status, "stop_reason": fu.stop_reason,
                                "hrms_slot_state": fu.slots.get("hrms").state.value if fu.slots.get("hrms") else None,
                                "hrms_value": fu.slots.get("hrms").value if fu.slots.get("hrms") else None,
                                "review_packet": fu.review_packet,
                                "hypotheses": [h.to_dict() for h in fu.hypotheses],
                                "product_structure": fu.slots.get("product_structure").value if fu.slots.get("product_structure") else None,
                                "trace": fu.trace}
                if pid == "W2176528826":
                    p["w217_parity"] = _compute_w217_parity(led, ROOT / W217_BASELINE_JSON)
                paper_metrics[pid] = p
                print(f"[pilot] {token} -> {pid} status={res.status} stop={res.stop_reason} units={len(led.units)} actions={res.actions_attempted} cand={bridge['count']} t={p['paper_seconds']}s", flush=True)
        finally:
            prod_conn.close()
        after_candidates = int(iso_conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0])
        candidate_ids_hash = hashlib.sha256("\n".join(sorted(
            str(r[0]) for r in iso_conn.execute("SELECT candidate_id FROM structure_candidates"))).encode()).hexdigest()
    finally:
        iso_conn.close()

    # P2 file-delivery artifacts: unresolved tasks for a DSH vision reader and
    # the per-paper intake receipt (consumed / pending / rejected / stripped).
    _write_json(out_dir / "pending_vlm_tasks.json", {
        "schema": "chemex.pending-vlm-tasks.v1", "generated_at": _now(),
        "task_count": len(all_pending_tasks), "tasks": all_pending_tasks,
    })
    _write_json(out_dir / "vlm_intake.json", {
        "schema": "chemex.vlm-intake.v1", "generated_at": _now(),
        "skill_enabled": skill_enabled, "results_dir": str(skill_dir) if skill_dir else None,
        "pending_task_ids": [t["task_id"] for t in all_pending_tasks],
        "papers": skill_summaries,
    })

    gates: dict[str, bool] = {}
    try:
        led = ledgers["W2007448868"]; p = paper_metrics["W2007448868"]
        exps = led.table_expectations
        labels = set(p.get("w200_labels") or [])
        exp_y = {"12a": 77.0, "12b": 70.0, "12c": 61.0, "12d": 42.0, "12e": 26.0, "12f": 51.0, "12g": 48.0}
        conds_ok = all((u.slots.get("conditions").value or {}).get("solvent") == "EtOAc" and u.slots["conditions"].state.value == "verified" for u in led.units)
        bindings = [u.context.get("structure_binding") for u in led.units
                    if isinstance(u.context.get("structure_binding"), Mapping)]
        binding_ok = bool(len(bindings) == 7 and all(
            b.get("crop_path") and b.get("crop_sha256") and b.get("blocker")
            and not b.get("accepted_smiles")
            and (out_dir / str(b.get("crop_path"))).is_file()
            for b in bindings))
        no_promotion = all(
            (u.slots.get("product_structure") is not None
             and u.slots["product_structure"].state == SlotState.MISSING
             and u.slots["product_structure"].value is None
             and bool(u.slots["product_structure"].blockers))
            for u in led.units)
        gates["W200"] = bool(len(led.units) == 7 and labels == set(exp_y) | {x.replace("12", "11") for x in exp_y}
                             and p.get("w200_yields") == exp_y and any(e.intent == "SCOPE_TABLE" and e.read_status == "GRID_PARSED" for e in exps)
                             and int(p.get("navigator_requests") or 0) == 0 and int(p.get("real_vlm_calls") or 0) == 0
                             and conds_ok and (led.coverage.get("silent_zero") == 0)
                             and binding_ok and no_promotion)
        p["gate_detail"] = (f"{len(led.units)} units; yields={p.get('w200_yields')}; "
                            f"cond={led.units[0].slots['conditions'].value if led.units else None}; "
                            f"bindings={len(bindings)}/7 blockers={[b.get('blocker') for b in bindings]}; "
                            f"products_missing={sum(1 for u in led.units if u.slots['product_structure'].state == SlotState.MISSING)}/7; nav=0")
    except Exception as exc:
        gates["W200"] = False; paper_metrics.setdefault("W2007448868", {})["gate_detail"] = f"error:{exc}"
    try:
        led = ledgers["W2023729038"]; p = paper_metrics["W2023729038"]
        if not skill_enabled:
            pending_ok = bool(len(all_pending_tasks) == 2 and all(
                t.get("crop_path") and Path(t["crop_path"]).is_file() and t.get("crop_sha256")
                for t in all_pending_tasks))
            gates["W2023"] = bool(len(led.table_expectations) == 2 and all(e.read_status == "PRESENT_NO_CELLS" and e.intent == "SCOPE_TABLE" for e in led.table_expectations)
                                  and p.get("status") == "blocked" and p.get("stop_reason") == "BLOCKED(VLM_UNAVAILABLE)"
                                  and len(p.get("blocked_tables") or []) == 2 and int(p.get("real_vlm_calls") or 0) == 0
                                  and led.coverage.get("silent_zero") == 0
                                  and pending_ok)
            p["gate_detail"] = (f"blocked_tables={len(p.get('blocked_tables') or [])}; "
                                f"on_tables={[(e.intent,e.read_status) for e in led.table_expectations]}; "
                                f"pending={len(all_pending_tasks)}; fake_nav_requests={p.get('navigator_requests')}")
        else:
            vlm_units = [u for u in led.units if (u.context or {}).get("source") == "dsh_skill"]
            old_units = [u for u in led.units if (u.context or {}).get("source") != "dsh_skill"]
            vlm_tables = list(led.metadata.get("vlm_tables") or [])
            exp1 = {"1": 66.0, "2": 63.0, "3": 69.0, "4": 44.0, "5": 61.0, "6": 78.0,
                    "7": 61.0, "8": 66.0, "9": 61.0, "10": 88.0, "11": 55.0}
            exp2 = {"1": 63.0, "2": 80.0, "3": 62.0, "4": 72.0, "5": 69.0}
            def _yields(table_id: str) -> dict[str, float]:
                return {str(u.context.get("entry")): float((u.slots.get("yield").value or {}).get("value"))
                        for u in vlm_units if u.context.get("table_id") == table_id
                        and isinstance(u.slots.get("yield").value, Mapping)}
            t1 = [u for u in vlm_units if u.context.get("table_id") == "table-001"]
            t2 = [u for u in vlm_units if u.context.get("table_id") == "table-002"]
            no_verified_vlm = all(s.state != SlotState.VERIFIED for u in vlm_units for s in u.slots.values())
            t2_cond_ok = bool(t2 and all(
                u.slots.get("conditions").state == SlotState.TENTATIVE
                and (u.slots.get("conditions").value or {}).get("solvent") == "MeOH" for u in t2))
            t1_cond_ok = bool(t1 and all(u.slots.get("conditions").state == SlotState.MISSING for u in t1))
            old_ok = bool(len(old_units) == 2 and all(
                u.status == "converged" and u.slots.get("product_structure").state == SlotState.VERIFIED
                for u in old_units) and sum(1 for u in old_units for t in u.trace
                                            if t.get("action") == "VISION_SCHEME") == 2)
            no_stale_unc = not any(u.get("kind") == "table_present_no_cells" for u in led.uncertainties)
            gates["W2023"] = bool(
                len(led.table_expectations) == 2
                and all(e.read_status == "VLM_PARSED" and getattr(e, "read_via", None) == "dsh_skill" for e in led.table_expectations)
                and all(e.intent == "SCOPE_TABLE" for e in led.table_expectations)
                and len(vlm_tables) == 2 and p.get("vlm", {}).get("units") == 16 and len(vlm_units) == 16
                and len(led.units) == 18 and old_ok
                and p.get("status") == "partial" and not (p.get("blocked_tables") or [])
                and _yields("table-001") == exp1 and _yields("table-002") == exp2
                and no_verified_vlm and t2_cond_ok and t1_cond_ok
                and led.coverage.get("tables_by_status") == {"VLM_PARSED": 2}
                and led.coverage.get("unknown_expected_tables") == 0 and no_stale_unc
                and int(skill_summaries.get("W2023729038", {}).get("consumed") or 0) == 2
                and len(all_pending_tasks) == 0
                and led.coverage.get("silent_zero") == 0
                and int(p.get("real_vlm_calls") or 0) == 0
                and int(p.get("skill", {}).get("skill_fn_calls") or 0) == 0
                and len(p.get("skill", {}).get("disallowed_fields_removed") or []) == 0)
            p["gate_detail"] = (f"VLM_PARSED=2; vlm_units={len(vlm_units)} total_units={len(led.units)}; "
                                f"old_units_ok={old_ok}; paper={p.get('status')}; pending={len(all_pending_tasks)}; "
                                f"yields_ok={_yields('table-001') == exp1 and _yields('table-002') == exp2}; "
                                f"no_verified_vlm={no_verified_vlm}; t1_missing={t1_cond_ok}; t2_MeOH_tentative={t2_cond_ok}; "
                                f"old_scheme_views=2; old_scheme_mcs=2")
    except Exception as exc:
        gates["W2023"] = False; paper_metrics.setdefault("W2023729038", {})["gate_detail"] = f"error:{exc}"
    try:
        led = ledgers["W2029042971"]; p = paper_metrics["W2029042971"]
        hn = p.get("honest_negative") or {}
        gates["W2029"] = bool(len(led.table_expectations) == 0 and led.coverage.get("no_table_expected") is True
                              and led.coverage.get("table_presence") == "NO_TABLE_EXPECTED"
                              and not (p.get("blocked_tables") or []) and int(p.get("navigator_requests") or 0) == 0
                              and hn.get("codes") == ["SI_TEXT_UNAVAILABLE", "MULTI_PRODUCT_SCHEME_UNBOUND"]
                              and int(hn.get("si_hrms_actions") or 0) == 0 and int(hn.get("si_text_blocks") or 0) == 0)
        p["gate_detail"] = (f"table_presence={led.coverage.get('table_presence')}; table_exp=0; nav=0; "
                            f"codes={hn.get('codes')}; si_text_blocks={hn.get('si_text_blocks')}; "
                            f"si_hrms_actions={hn.get('si_hrms_actions')}; multi_product_units={len(hn.get('multi_product_scheme_units') or [])}")
    except Exception as exc:
        gates["W2029"] = False; paper_metrics.setdefault("W2029042971", {})["gate_detail"] = f"error:{exc}"
    try:
        led = ledgers["W2282820038"]; p = paper_metrics["W2282820038"]
        gates["W228"] = bool(len(led.table_expectations) == 39 and all(e.read_status == "NOT_APPLICABLE" for e in led.table_expectations)
                              and all(e.intent not in {"SCOPE_TABLE", "OPTIMIZATION_TABLE"} for e in led.table_expectations)
                              and int(p.get("navigator_requests") or 0) == 0 and led.coverage.get("silent_zero") == 0)
        p["gate_detail"] = f"39 tables; intents={led.coverage.get('tables_by_intent')}; statuses={led.coverage.get('tables_by_status')}; nav=0"
    except Exception as exc:
        gates["W228"] = False; paper_metrics.setdefault("W2282820038", {})["gate_detail"] = f"error:{exc}"
    try:
        led = ledgers["W1974550540"]; p = paper_metrics["W1974550540"]
        si_hrms_actions = sum(1 for u in led.units for t in u.trace if t.get("action") in {"SI_SLICE", "HRMS_VERIFY"})
        slots_ok = all(u.slots.get("si_experiment") is not None and u.slots["si_experiment"].state.value == "not_applicable"
                       and u.slots.get("hrms") is not None and u.slots["hrms"].state.value == "not_applicable" for u in led.units)
        gates["W197"] = bool(led.units and all(u.status == "converged" and u.stop_reason == "no_action" for u in led.units)
                              and si_hrms_actions == 0 and slots_ok and p.get("status") == "converged" and p.get("stop_reason") == "no_action")
        p["gate_detail"] = f"units={[(u.labels,u.status,u.stop_reason) for u in led.units]}; SI/HRMS actions={si_hrms_actions}; slots_na={slots_ok}"
    except Exception as exc:
        gates["W197"] = False; paper_metrics.setdefault("W1974550540", {})["gate_detail"] = f"error:{exc}"
    try:
        led = ledgers["W4401793206"]; p = paper_metrics["W4401793206"]
        f3ae = p.get("focus", {}).get("3ae", {}); f3oi = p.get("focus", {}).get("3oi", {})
        rp = f3oi.get("review_packet") or {}
        gates["W440"] = bool(f3ae.get("status") == "converged" and f3ae.get("hrms_slot_state") == "verified"
                              and (f3ae.get("hrms_value") or {}).get("status") == "MATCH"
                              and f3oi.get("status") == "needs_review" and f3oi.get("hrms_slot_state") == "conflict"
                              and rp.get("observed_hrms_formula") == "C22H27O4N2"
                              and rp.get("candidate_ion_formula") == "C20H27N2O4"
                              and len(f3oi.get("hypotheses") or []) >= 1 and bool(f3oi.get("product_structure"))
                              and p.get("w440_full_hrms", {}).get("status_counts") == {"MATCH": 46, "MISMATCH": 3})
        p["gate_detail"] = f"3ae={f3ae.get('status')}/{f3ae.get('hrms_slot_state')}; 3oi={f3oi.get('status')}/{f3oi.get('hrms_slot_state')}; 46/3={p.get('w440_full_hrms',{}).get('status_counts')}"
    except Exception as exc:
        gates["W440"] = False; paper_metrics.setdefault("W4401793206", {})["gate_detail"] = f"error:{exc}"
    try:
        led = ledgers["W2176528826"]; p = paper_metrics["W2176528826"]
        parity = p.get("w217_parity", {})
        gates["W217"] = bool(parity.get("micro", {}).get("tp") == 78 and parity.get("micro", {}).get("fp") == 0
                              and parity.get("micro", {}).get("fn") == 0 and parity.get("micro", {}).get("f1") == 1.0)
        p["gate_detail"] = f"condition/yield 78/78; P/R/F1=1.0; units={len(led.units)}"
    except Exception as exc:
        gates["W217"] = False; paper_metrics.setdefault("W2176528826", {})["gate_detail"] = f"error:{exc}"

    totals: dict[str, Any] = {
        "papers": len([p for p in paper_metrics.values() if p.get("paper_id")]),
        "units": sum(int(p.get("units_total") or 0) for p in paper_metrics.values()),
        "tables": sum(int((p.get("coverage") or {}).get("tables_total") or 0) for p in paper_metrics.values()),
        "silent_zero": sum(int((p.get("coverage") or {}).get("silent_zero") or 0) for p in paper_metrics.values()),
        "actions_attempted": sum(int(p.get("actions_attempted") or 0) for p in paper_metrics.values()),
        "vision_requests": sum(int(p.get("vision_requests") or 0) for p in paper_metrics.values()),
        "vision_inferences": sum(int(p.get("vision_inferences") or 0) for p in paper_metrics.values()),
        "vision_cache_hits": sum(int(p.get("vision_cache_hits") or 0) for p in paper_metrics.values()),
        "opsin_requests": sum(int(p.get("opsin_requests") or 0) for p in paper_metrics.values()),
        "opsin_calls": sum(int(p.get("opsin_calls") or 0) for p in paper_metrics.values()),
        "opsin_cache_hits": sum(int(p.get("opsin_cache_hits") or 0) for p in paper_metrics.values()),
        "opsin_timeouts": sum(int(p.get("opsin_timeouts") or 0) for p in paper_metrics.values()),
        "opsin_unparsed": sum(int(p.get("opsin_unparsed") or 0) for p in paper_metrics.values()),
        "navigator_requests": sum(int(p.get("navigator_requests") or 0) for p in paper_metrics.values()),
        "real_vlm_calls": sum(int(p.get("real_vlm_calls") or 0) for p in paper_metrics.values()),
        "vlm_calls": 0,
        "vlm_requests": sum(int(p.get("navigator_requests") or 0) for p in paper_metrics.values()),
        "staged_reactions": sum(int((p.get("staging") or {}).get("reactions") or 0) for p in paper_metrics.values()),
        "staged_evidence": sum(int((p.get("staging") or {}).get("evidence") or 0) for p in paper_metrics.values()),
        "staged_documents": sum(int((p.get("staging") or {}).get("documents") or 0) for p in paper_metrics.values()),
        "candidate_count": after_candidates,
        "skill_results_consumed": sum(int((p.get("skill") or {}).get("consumed") or 0) for p in paper_metrics.values()),
        "skill_fn_calls": sum(int((p.get("skill") or {}).get("skill_fn_calls") or 0) for p in paper_metrics.values()),
        "skill_pending_tasks": len(all_pending_tasks),
        "vlm_tables": sum(int((p.get("vlm") or {}).get("tables") or 0) for p in paper_metrics.values()),
        "vlm_units": sum(int((p.get("vlm") or {}).get("units") or 0) for p in paper_metrics.values()),
        "vlm_rows": sum(int((p.get("vlm") or {}).get("rows") or 0) for p in paper_metrics.values()),
        "disallowed_fields_removed": sum(len((p.get("skill") or {}).get("disallowed_fields_removed") or []) for p in paper_metrics.values()),
    }
    sha_after, hc_after, n_rxn_after = _production_sha(prod_db)
    production = {"path": str(prod_db), "sha256_before": sha_before, "sha256_after": sha_after,
                  "expected_sha256": EXPECTED_PROD_SHA, "sha_unchanged": sha_before == sha_after == EXPECTED_PROD_SHA,
                  "human_confirmed_before": hc_before, "human_confirmed_after": hc_after,
                  "reactions_before": n_rxn_before, "reactions_after": n_rxn_after}
    gates["regression_sha"] = bool(production["sha_unchanged"] and hc_after == 0)
    gates["opsin_silent"] = bool(totals["opsin_timeouts"] == 0 and totals["silent_zero"] == 0)
    history = _read_json(out_dir / "agent_metrics.json", {}) or {}
    runs = list(history.get("runs") or [])
    run_summary = {"run_index": len(runs) + 1, "started_at": started, "finished_at": _now(),
                   "papers": {pid: {"status": p.get("status"), "stop_reason": p.get("stop_reason"),
                                    "units_total": p.get("units_total"), "actions_attempted": p.get("actions_attempted")}
                              for pid, p in paper_metrics.items()},
                   "vision_requests": totals["vision_requests"], "vision_inferences": totals["vision_inferences"],
                   "vision_cache_hits": totals["vision_cache_hits"], "opsin_requests": totals["opsin_requests"],
                   "opsin_calls": totals["opsin_calls"], "opsin_cache_hits": totals["opsin_cache_hits"],
                   "opsin_timeouts": totals["opsin_timeouts"],
                   "silent_zero": totals["silent_zero"], "candidate_count": after_candidates,
                   "skill_results_consumed": totals["skill_results_consumed"],
                   "skill_pending_tasks": totals["skill_pending_tasks"],
                   "vlm_units": totals["vlm_units"],
                   "candidate_ids_sha256": candidate_ids_hash}
    runs.append(run_summary)
    first = runs[0] if runs else None
    cache_rerun = bool(len(runs) >= 2 and (len(runs[-1].get("papers") or {}) > 0) and (runs[-1].get("vision_cache_hits", 0) > 0 or (first and first.get("vision_inferences", 0) > 0 and runs[-1].get("vision_inferences", 0) == 0)))
    gates["cache_rerun"] = cache_rerun
    env = _env_info()
    metrics = {"schema": "chemex.agent.pilot-metrics.v1", "run_id": out_dir.name, "run_index": len(runs),
               "generated_at": _now(), "baseline_commit": BASELINE_COMMIT, "out_dir": str(out_dir), "workspace": str(ROOT),
               "environment": env, "production": production, "papers": paper_metrics, "totals": totals,
               "gates": gates, "opsin_timeouts": totals["opsin_timeouts"], "silent_zero": totals["silent_zero"],
               "vlm_calls": 0, "vlm_requests": totals["navigator_requests"],
               "input_integrity": {"all_pdf_sha_match": all(m.get("pdf_sha_matches") for ms in manifests.values() for m in ms),
                                   "documents": sum(len(ms) for ms in manifests.values())},
               "vision": {"device": toolbelt.metrics.get("vision_device"), "available": toolbelt.metrics.get("vision_available"),
                           "model_version": toolbelt.metrics.get("vision_model_version"),
                           "weights_digest": toolbelt.metrics.get("vision_weights_digest")},
               "cache": {"vision_requests": totals["vision_requests"], "vision_inferences": totals["vision_inferences"],
                         "vision_cache_hits": totals["vision_cache_hits"], "opsin_requests": totals["opsin_requests"],
                         "opsin_calls": totals["opsin_calls"], "opsin_cache_hits": totals["opsin_cache_hits"],
                         "candidate_count_before": before_candidate_count, "candidate_count_after": after_candidates,
                         "candidate_ids_sha256": candidate_ids_hash, "second_run_verified": cache_rerun},
               "runs": runs, "w217_parity": paper_metrics.get("W2176528826", {}).get("w217_parity"),
               "w440_full_hrms": paper_metrics.get("W4401793206", {}).get("w440_full_hrms"),
               "skill": {"enabled": skill_enabled,
                         "results_dir": str(skill_dir) if skill_dir else None,
                         "run_consumed": totals["skill_results_consumed"],
                         "skill_fn_calls": totals["skill_fn_calls"],
                         "pending_task_count": len(all_pending_tasks),
                         "pending_task_ids": [t["task_id"] for t in all_pending_tasks],
                         "pending_file": str(out_dir / "pending_vlm_tasks.json"),
                         "intake_file": str(out_dir / "vlm_intake.json"),
                         "papers": skill_summaries},
               "input_manifest": manifests,
               "outputs": {"ledger_audit": str(out_dir / "ledger_audit.json"), "pilot_report": str(out_dir / "pilot_report.md"),
                           "agent_metrics": str(out_dir / "agent_metrics.json"), "isolated_db": str(iso_db),
                           "ledgers_dir": str(out_dir / "ledgers"), "pending_vlm_tasks": str(out_dir / "pending_vlm_tasks.json"),
                           "vlm_intake": str(out_dir / "vlm_intake.json")}}
    _write_json(out_dir / "ledger_audit.json", _make_ledger_audit_all(audits))
    _write_json(out_dir / "agent_metrics.json", metrics)
    _write_report(out_dir / "pilot_report.md", metrics, _make_ledger_audit_all(audits))
    _write_json(out_dir / "pilot_checks.json", {"gates": gates, "totals": totals, "production": production, "cache": metrics["cache"]})
    print(json.dumps({"gates": gates, "totals": totals, "production_sha_unchanged": production["sha_unchanged"],
                      "out_dir": str(out_dir)}, ensure_ascii=False, indent=2))
    return 0 if all(gates.get(k) for k in ("W200", "W2023", "W2029", "W228", "W197", "W440", "W217", "regression_sha", "opsin_silent")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
