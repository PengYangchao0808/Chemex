"""P5 review-console backend: isolated P4 review database, read APIs and live chemistry recheck.

This module is additive to the legacy workbench. It never writes to the
production data directory. A review database is a normal ChemEx store built
under _scratch from the frozen P4 artifacts; the existing loopback
/api/apply-review-patch remains the single write path for review decisions.
"""
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import re
import shutil
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Iterable, Mapping

from . import cache, store, validate, workbench_api as wb

REPO_ROOT = Path(__file__).resolve().parent
WORKSPACE_ROOT = REPO_ROOT.parent
P4_OUT_DEFAULT = WORKSPACE_ROOT / "_scratch" / "chemex_v2_p4_vlm" / "out"
P4_DB_DEFAULT = P4_OUT_DEFAULT / "p4_vlm.sqlite3"
PROD_DATA_DEFAULT = WORKSPACE_ROOT / "02_reactions"
REVIEW_ROOT_DEFAULT = WORKSPACE_ROOT / "_scratch" / "chemex_v2_p5" / "review"

REVIEW_SCHEMA = "chemex.p5-review-workbench.v1"
STATUSES = ("all", "candidate", "needs_review", "verified", "rejected")
CANDIDATE_STATUSES = ("candidate", "needs_review", "verified", "rejected")

PAPER_LABELS = {
    "W2007448868": "W200",
    "W2023729038": "W2023",
    "W4401793206": "W440",
    "W2282820038": "W228",
    "W1974550540": "W197",
    "W2176528826": "W217",
    "W1995739326": "W1995",
    "W2029042971": "W2029",
    "W4362736944": "W436",
    "W3091539140": "W309",
}


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------
def _read_json(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return None


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _natural_key(value: Any) -> list[Any]:
    text = str(value or "")
    return [int(part) if part.isdigit() else part.casefold() for part in re.split(r"(\d+)", text)]


def _label_text(item: Mapping[str, Any]) -> str:
    labels = item.get("labels") or []
    if labels:
        return str(labels[0])
    anchor = item.get("anchor_map") or {}
    return str(anchor.get("product_label") or anchor.get("entry") or item.get("entry") or "")


def _dictionary(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _formula_delta(observed: str | None, candidate: str | None) -> dict[str, int]:
    """Atom difference observed minus candidate (e.g. C22... - C20... -> {'C': 2})."""
    if not observed or not candidate:
        return {}
    try:
        from . import hrms as hrms_mod
        a = hrms_mod.parse_formula(str(observed)) or {}
        b = hrms_mod.parse_formula(str(candidate)) or {}
    except Exception:
        return {}
    out: dict[str, int] = {}
    for el in sorted(set(a) | set(b)):
        diff = int(a.get(el, 0)) - int(b.get(el, 0))
        if diff:
            out[el] = diff
    return out


def _short_paper(paper_id: str) -> str:
    return PAPER_LABELS.get(str(paper_id), wb.paper_short(paper_id))


def _candidate_status(row: Mapping[str, Any]) -> str:
    status = str(row.get("review_status") or "draft")
    if status == "human_confirmed":
        return "verified"
    if status == "rejected":
        return "rejected"
    if status in {"needs_review", "needs_fix"}:
        return "needs_review"
    return "candidate"


def _is_review_root_safe(review_root: Path) -> bool:
    target = review_root.resolve()
    prod = PROD_DATA_DEFAULT.resolve()
    if target == prod or target.is_relative_to(prod):
        return False
    if target in {WORKSPACE_ROOT, REPO_ROOT, WORKSPACE_ROOT / "chemex"}:
        return False
    return True


def _assert_review_root_safe(review_root: Path) -> None:
    if not _is_review_root_safe(review_root):
        raise ValueError(f"refusing review root outside isolated _scratch area: {review_root}")


def _copy_or_link(src: Path, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        return
    try:
        os.link(src, dest)
    except OSError:
        shutil.copy2(src, dest)


def _workspace_relative(src: Path, fallback: str) -> str:
    try:
        return src.resolve().relative_to(WORKSPACE_ROOT.resolve()).as_posix()
    except Exception:
        return fallback


# ---------------------------------------------------------------------------
# evidence normalisation and provenance
# ---------------------------------------------------------------------------
def _normalise_field_path(raw: Any, quote: str) -> str:
    fp = str(raw or "").strip()
    low = fp.lower()
    if fp and "p3_cached_evidence" not in low and low != "p3_cached":
        if fp == "vlm_table_row":
            return "yield"
        if fp == "yield_value":
            return "yield"
        if fp == "product_label":
            return "entry"
        if fp == "family_shared_conditions":
            return "conditions"
        if fp == "hrms_record":
            return "hrms"
        if fp == "general_procedure":
            return "conditions"
        return fp
    q = str(quote or "")
    lowq = q.casefold()
    if "hrms" in lowq or "calcd for" in lowq or "found:" in lowq or "m/z" in lowq:
        return "hrms"
    if q.startswith("entry=") or "yield=" in lowq or ("% " in q and "entry" in lowq):
        return "yield"
    if "table " in lowq and "caption" in lowq:
        return "conditions"
    if any(token in lowq for token in ("typical reaction", "t-buocl", "etmgbr", "i-proh", "equiv", "general procedure")):
        return "conditions"
    if "entry" in lowq and ("yield" in lowq or "%" in q):
        return "yield"
    if "product" in lowq or "cycloadduct" in lowq:
        return "structure"
    return "evidence"


def _field_category(field_path: str, quote: str) -> str:
    fp = str(field_path or "").lower()
    q = str(quote or "").casefold()
    # Curated field_path wins: a W440 characterization paragraph can mention
    # HRMS/NMR in its tail but it is still the yield/selectivity evidence row.
    if "hrms" in fp:
        return "hrms"
    if "yield" in fp or "selectivity" in fp:
        return "yield"
    if "condition" in fp or "footnote" in fp or "general_procedure" in fp:
        return "conditions"
    if "product_label" in fp or fp == "entry" or "table_row" in fp:
        return "entry"
    if "visual_review" in fp:
        return "visual_review"
    if "hrms" in q or "calcd for" in q or "m/z" in q or "found:" in q or "[m +" in q:
        return "hrms"
    if "yield=" in q or "isolated yield" in q:
        return "yield"
    if ("typical reaction" in q or "general procedure" in q or "t-buocl" in q or
            "etmgbr" in q or "i-proh" in q):
        return "conditions"
    if q.startswith("entry=") or "entry " in q[:12]:
        return "entry"
    return "evidence"


def _field_targets(evidence: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    best: dict[str, tuple[int, dict[str, Any]]] = {}
    for ev in evidence:
        fp = str(ev.get("field_path") or "")
        quote = str(ev.get("source_text") or ev.get("quote") or "")
        cat = _field_category(fp, quote)
        if cat not in {"yield", "conditions", "hrms", "entry"}:
            continue
        page = ev.get("physical_page")
        if not page:
            continue
        bbox = ev.get("bbox")
        b = None
        try:
            parsed = [float(x) for x in (json.loads(bbox) if isinstance(bbox, str) else bbox)]
            if len(parsed) == 4:
                b = parsed
        except Exception:
            b = None
        # page-only evidence (e.g. a quote without a located bbox) is still a
        # valid jump target: scroll to the page and focus the evidence row.
        score = 0
        if b:
            score += 1
        if ev.get("crop_url"):
            score += 1
        if cat == "yield" and "yield" in fp.lower():
            score += 3
        if cat == "conditions" and ("condition" in fp.lower() or "general_procedure" in fp.lower()):
            score += 3
        if cat == "hrms" and "hrms" in fp.lower():
            score += 3
        if cat == "entry" and "product_label" in fp.lower():
            score += 2
        candidate = {"doc_id": ev.get("doc_id"), "page": int(page), "bbox": b if b else None,
                     "evidence_id": ev.get("evidence_id"), "quote": quote,
                     "field_path": fp, "source_url": ev.get("source_url"),
                     "crop_url": ev.get("crop_url")}
        if cat not in best or score > best[cat][0]:
            best[cat] = (score, candidate)
    return {cat: best[cat][1] for cat in best}


# ---------------------------------------------------------------------------
# P4 artifact import
# ---------------------------------------------------------------------------
def _load_p4_candidates(p4_db: Path) -> list[dict[str, Any]]:
    con = sqlite3.connect("file:" + str(p4_db.resolve()) + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute("SELECT * FROM structure_candidates ORDER BY paper_id, reaction_id").fetchall()
        out = []
        for r in rows:
            item = dict(r)
            try:
                item["mapping"] = json.loads(item.pop("mapping_json") or "{}")
            except Exception:
                item["mapping"] = {}
            out.append(item)
        return out
    finally:
        con.close()


def _load_ledger_context(p4_out: Path) -> dict[str, dict[str, Any]]:
    ctx: dict[str, dict[str, Any]] = {}
    metrics_all = _dictionary(_read_json(p4_out / "p4_e2e_metrics.json"))
    for pdir in sorted(p for p in p4_out.iterdir() if p.is_dir()):
        pid = pdir.name
        ledger = _read_json(pdir / "ledger_final.json") or _read_json(pdir / "ledger.json")
        final = _read_json(pdir / "final_summary.json")
        units_by_uid: dict[str, dict[str, Any]] = {}
        units_by_label: dict[str, dict[str, Any]] = {}
        if isinstance(ledger, dict):
            for u in ledger.get("units") or []:
                if not isinstance(u, dict):
                    continue
                uid = str(u.get("unit_uid") or "")
                label = _label_text(u)
                if uid:
                    units_by_uid[uid] = u
                if label:
                    units_by_label[label] = u
        metadata = _dictionary((ledger or {}).get("metadata")) if isinstance(ledger, dict) else {}
        audit = metadata.get("agent1_audit")
        documents = _list((ledger or {}).get("documents")) if isinstance(ledger, dict) else []
        token = (ledger or {}).get("token_usage") if isinstance(ledger, dict) else None
        summary_units: dict[str, dict[str, Any]] = {}
        if isinstance(final, dict):
            for u in _list(_dictionary(final.get("base")).get("units")):
                if isinstance(u, dict):
                    lbl = str(u.get("label") or _label_text(u))
                    if lbl:
                        summary_units[lbl] = u
        if not documents and isinstance(final, dict):
            documents = _list(final.get("documents"))
        ctx[pid] = {"ledger": ledger or {}, "final": final or {}, "units_by_uid": units_by_uid,
                    "units_by_label": units_by_label, "summary_units": summary_units,
                    "metadata": metadata, "audit": audit, "documents": documents,
                    "token_usage": token, "paper_id": pid, "metrics": metrics_all}
        if isinstance(final, dict) and final.get("agent3_prior"):
            ctx[pid]["agent3_prior"] = final.get("agent3_prior")
        if metadata.get("agent3_prior"):
            ctx[pid]["agent3_prior"] = metadata.get("agent3_prior")
    return ctx


def _metric_tokens(ctx: Mapping[str, Any], pid: str) -> dict[str, Any]:
    metrics = _dictionary(ctx.get("metrics"))
    paper = _dictionary(_dictionary(metrics.get("papers")).get(pid))
    tok = _dictionary(paper.get("token_usage"))
    if tok:
        return tok
    return _dictionary(ctx.get("token_usage"))


def _product_smiles(mapping: Mapping[str, Any], ledger_unit: Mapping[str, Any] | None,
                    summary_unit: Mapping[str, Any] | None, production_payload: Mapping[str, Any] | None) -> str | None:
    if production_payload:
        st = _dictionary(production_payload.get("structure"))
        prods = _list(st.get("products"))
        if prods:
            return str(prods[0])
    if ledger_unit:
        val = _dictionary(_dictionary(ledger_unit.get("slots")).get("product_structure")).get("value")
        if isinstance(val, list) and val:
            return str(val[0])
        if isinstance(val, str) and val:
            return val
    if summary_unit:
        smi = summary_unit.get("product_smiles") or summary_unit.get("smiles")
        if smi:
            return str(smi)
    for hyp in _list(mapping.get("hypotheses")):
        if isinstance(hyp, dict) and hyp.get("smiles"):
            return str(hyp["smiles"])
    return None


def _hrms_from_context(mapping: Mapping[str, Any], ledger_unit: Mapping[str, Any] | None,
                       summary_unit: Mapping[str, Any] | None, product: str | None) -> tuple[dict[str, Any], dict[str, Any] | None]:
    target: dict[str, Any] | None = None
    t = mapping.get("hrms_target")
    if isinstance(t, dict):
        target = dict(t)
    if ledger_unit:
        slot = _dictionary(_dictionary(ledger_unit.get("slots")).get("hrms")).get("value")
        if isinstance(slot, dict) and not target:
            target = {"observed_mz": slot.get("observed_mz"), "adduct": slot.get("adduct"),
                      "observed_formula": slot.get("observed_formula"), "ppm_tol": 5.0}
    gate: dict[str, Any] = {}
    loop = mapping.get("structure_loop")
    if isinstance(loop, dict) and isinstance(loop.get("hrms"), dict):
        gate = dict(loop["hrms"])
    if summary_unit and isinstance(summary_unit.get("deterministic_hrms_gate"), dict):
        gate = dict(summary_unit["deterministic_hrms_gate"])
    if target and product and (not gate or gate.get("electron_correction") is not True):
        try:
            from . import tool_cli
            gate = dict(tool_cli._check_hrms_one(product, target.get("observed_mz"),
                                                   target.get("adduct") or "[M+H]+",
                                                   target.get("observed_formula"),
                                                   target.get("ppm_tol") or 5.0, True))
        except Exception:
            pass
    if not target and gate:
        target = {"observed_mz": gate.get("observed_mz"), "adduct": gate.get("adduct"),
                  "observed_formula": gate.get("observed_formula"),
                  "ppm_tol": gate.get("ppm_tol") or 5.0,
                  "doc_id": (mapping.get("anchor_map") or {}).get("doc_id")}
    if target and "ppm_tol" not in target:
        target["ppm_tol"] = 5.0
    return gate, target


def _normalise_review_packet(mapping: Mapping[str, Any], gate: Mapping[str, Any], label: str) -> dict[str, Any] | None:
    raw = mapping.get("review_packet") if isinstance(mapping.get("review_packet"), dict) else None
    status = str(gate.get("status") or "")
    if raw is None and status == "MATCH":
        return None
    packet: dict[str, Any] = {}
    if raw:
        for key in ("calcd", "found", "expected_mz", "formula_pair", "guard", "can_be_auto_accepted",
                    "evidence_ref", "evidence_refs", "candidate_neutral_formula", "candidate_ion_formula",
                    "candidate_smiles", "expected_formula_from_candidate", "reason", "label"):
            if key in raw:
                packet[key] = copy.deepcopy(raw[key])
        if raw.get("delta_ppm") is not None:
            packet["legacy_delta_ppm"] = raw.get("delta_ppm")
            packet["legacy_delta_da"] = raw.get("delta_da")
        packet["legacy_note"] = "P2 packet carried the old electron-ignored deltas; current numbers below come from the P4 electron-corrected check-hrms."
    packet.update({
        "present": True, "label": label, "status": status,
        "mass_match": gate.get("mass_match"), "formula_match": gate.get("formula_match"),
        "formula_relation": gate.get("formula_relation"), "adduct": gate.get("adduct"),
        "observed_mz": gate.get("observed_mz"), "calc_mz": gate.get("calc_mz"),
        "delta_da": gate.get("delta_da"), "delta_ppm": gate.get("delta_ppm"),
        "electron_correction": gate.get("electron_correction"),
        "observed_formula": gate.get("observed_formula"), "candidate_ion_formula": gate.get("calc_formula"),
        "candidate_neutral_formula": gate.get("neutral_formula"),
        "formula_delta": (_formula_delta(gate.get("observed_formula"), gate.get("calc_formula"))
                          if gate.get("formula_match") is False else {}),
    })
    return packet


def _audit_payload(ctx: Mapping[str, Any], mapping: Mapping[str, Any]) -> dict[str, Any]:
    cand = mapping.get("p4_audit")
    if isinstance(cand, dict) and isinstance(cand.get("agent1_audit"), dict):
        return copy.deepcopy(cand["agent1_audit"])
    if isinstance(cand, dict) and ("findings" in cand or "dispatch" in cand):
        return copy.deepcopy(cand)
    audit = ctx.get("audit")
    if isinstance(audit, dict):
        return copy.deepcopy(audit)
    return {}


def _recrop_history(mapping: Mapping[str, Any]) -> list[dict[str, Any]]:
    loop = mapping.get("structure_loop")
    if isinstance(loop, dict) and isinstance(loop.get("recrop_history"), list):
        return copy.deepcopy(loop["recrop_history"])
    return []


def _visual_review(mapping: Mapping[str, Any]) -> dict[str, Any] | None:
    loop = mapping.get("structure_loop")
    if isinstance(loop, dict) and isinstance(loop.get("visual_review"), dict):
        vr = dict(loop["visual_review"])
        return {"verdict": vr.get("verdict"), "confidence": vr.get("confidence"),
                "notes": vr.get("notes"), "issues": vr.get("issues") or [],
                "round": loop.get("round_id"), "suggested_action": vr.get("suggested_action")}
    return None


def _verbatim_quotes(mapping: Mapping[str, Any], evidence: list[dict[str, Any]], limit: int = 12) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(q: Any, doc_id: Any, page: Any, bbox: Any, fp: Any, source: str) -> None:
        text = str(q or "").strip()
        if not text or text in seen:
            return
        seen.add(text)
        out.append({"doc_id": str(doc_id or ""), "page": page, "bbox": bbox,
                    "quote": text, "field_path": str(fp or ""), "source": source})

    for e in _list(mapping.get("evidence_refs")):
        if not isinstance(e, dict):
            continue
        fp = str(e.get("field_path") or "")
        q = str(e.get("quote") or "")
        if fp in {"hrms_record", "hrms", "characterization", "agent3_prior"} or "HRMS" in q or "calcd for" in q:
            add(q, e.get("doc_id"), e.get("page"), e.get("bbox_pdf_points") or e.get("bbox"), fp, "p4_evidence_ref")
    for e in evidence:
        fp = str(e.get("field_path") or "")
        q = str(e.get("source_text") or e.get("quote") or "")
        if fp in {"hrms", "agent3_prior", "characterization"} or "HRMS" in q or "calcd for" in q:
            try:
                bbox = json.loads(e["bbox"]) if isinstance(e.get("bbox"), str) else e.get("bbox")
            except Exception:
                bbox = None
            add(q, e.get("doc_id"), e.get("physical_page") or e.get("page"), bbox, fp, e.get("evidence_type") or "evidence")
        if len(out) >= limit:
            break
    return out[:limit]


# ---------------------------------------------------------------------------
# Review database builder
# ---------------------------------------------------------------------------
def build_review_database(p4_out: str | Path | None = None, review_root: str | Path | None = None, *,
                          production_data_dir: str | Path | None = None, force: bool = True) -> dict[str, Any]:
    """Build the isolated P5 review library from P4 artifacts.

    Layout: <review_root>/02_reactions/chemex.sqlite3 plus materialised PDFs and
    p5_assets. Production data is only read for W440 document metadata,
    production payloads/evidence and PDF paths; nothing is written there.
    """
    p4_out = Path(p4_out or P4_OUT_DEFAULT).resolve()
    review_root = Path(review_root or REVIEW_ROOT_DEFAULT).resolve()
    prod_dir = Path(production_data_dir or PROD_DATA_DEFAULT).resolve()
    _assert_review_root_safe(review_root)
    p4_db = p4_out / "p4_vlm.sqlite3"
    if not p4_db.is_file():
        raise FileNotFoundError(f"P4 candidate database not found: {p4_db}")
    if review_root.exists():
        if not force:
            raise FileExistsError(f"review root already exists (use force=True): {review_root}")
        shutil.rmtree(review_root)
    data_dir = review_root / "02_reactions"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Read production metadata read-only.
    prod_docs: dict[str, dict[str, Any]] = {}
    prod_payload_by_rxn: dict[str, dict[str, Any]] = {}
    prod_evidence: dict[str, list[dict[str, Any]]] = defaultdict(list)
    prod_db = prod_dir / "chemex.sqlite3"
    if prod_db.is_file():
        pcon = sqlite3.connect("file:" + str(prod_db) + "?mode=ro", uri=True)
        pcon.row_factory = sqlite3.Row
        try:
            for r in pcon.execute("SELECT * FROM documents"):
                prod_docs[str(r["doc_id"])] = dict(r)
            for r in pcon.execute("SELECT * FROM reactions"):
                try:
                    rec = dict(r)
                    rec["machine_payload"] = json.loads(rec["machine_payload"])
                    rec["reviewed_payload"] = json.loads(rec["reviewed_payload"]) if rec.get("reviewed_payload") else None
                    prod_payload_by_rxn[str(rec["reaction_id"])] = rec
                except Exception:
                    pass
            for r in pcon.execute("SELECT * FROM evidence ORDER BY evidence_id"):
                rec = dict(r)
                try:
                    rec["bbox"] = json.loads(rec["bbox"]) if rec.get("bbox") else None
                except Exception:
                    rec["bbox"] = None
                prod_evidence[str(rec["reaction_id"])].append(rec)
        finally:
            pcon.close()

    candidates = _load_p4_candidates(p4_db)
    contexts = _load_ledger_context(p4_out)

    docs_to_create: dict[str, dict[str, Any]] = {}
    source_paths: dict[str, str] = {}

    def register_doc(doc: Mapping[str, Any], paper_id: str) -> None:
        doc_id = str(doc.get("doc_id") or "")
        if not doc_id or doc_id in docs_to_create:
            return
        prod = prod_docs.get(doc_id) or {}
        raw_source = doc.get("source_pdf") or doc.get("source_path") or prod.get("source_path")
        src = Path(str(raw_source or ""))
        if not src.is_absolute():
            src = (WORKSPACE_ROOT / src).resolve()
        if not src.is_file():
            return
        rel = _workspace_relative(src, f"30_literature/pipeline/archive/external/{paper_id}/{src.name}")
        dest = review_root / rel
        _copy_or_link(src, dest)
        source_paths[doc_id] = rel
        sha = doc.get("pdf_sha256") or doc.get("document_sha256") or prod.get("document_sha256")
        if not sha:
            try:
                sha = hashlib.sha256(src.read_bytes()).hexdigest()
            except Exception:
                sha = ""
        docs_to_create[doc_id] = {
            "doc_id": doc_id, "paper_id": paper_id, "doi": prod.get("doi") or doc.get("doi"),
            "title": prod.get("title") or doc.get("title"),
            "doc_type": doc.get("doc_type") or prod.get("doc_type") or ("si" if "-si" in doc_id else "main"),
            "source_path": rel, "document_sha256": sha,
            "parse_key": prod.get("parse_key") or "p5-review-seed",
            "parse_status": "complete", "parser_version": prod.get("parser_version") or "p4-ledger-import",
            "error": None, "parsed_at": prod.get("parsed_at"), "created_at": store.now_iso(),
        }

    conn = store.connect(data_dir)
    generated_at = store.now_iso()
    try:
        # Documents first (foreign keys).
        for cand in candidates:
            m = cand.get("mapping") or {}
            pid = str(cand["paper_id"])
            ctx = contexts.get(pid) or {}
            docs = list(ctx.get("documents") or [])
            for d in docs:
                if isinstance(d, dict):
                    register_doc(d, pid)
            for doc in prod_docs.values():
                if str(doc.get("paper_id")) == pid:
                    register_doc({"doc_id": doc.get("doc_id"), "source_path": doc.get("source_path"),
                                  "doc_type": doc.get("doc_type"), "pdf_sha256": doc.get("document_sha256")}, pid)
        for d in docs_to_create.values():
            conn.execute("INSERT OR REPLACE INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_key,parse_status,parser_version,error,parsed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (d["doc_id"], d["paper_id"], d["doi"], d["title"], d["doc_type"], d["source_path"],
                          d["document_sha256"], d["parse_key"], d["parse_status"], d["parser_version"],
                          d["error"], d["parsed_at"], d["created_at"]))
        conn.commit()

        # Reactions + evidence.
        for cand in candidates:
            m = cand.get("mapping") or {}
            pid = str(cand["paper_id"])
            ctx = contexts.get(pid) or {}
            rid = str(cand["reaction_id"])
            uid = str(m.get("unit_uid") or "")
            ledger_unit = (ctx.get("units_by_uid") or {}).get(uid)
            label = _label_text(m)
            if not ledger_unit:
                ledger_unit = (ctx.get("units_by_label") or {}).get(label)
            summary_unit = (ctx.get("summary_units") or {}).get(label)
            prod_rec = prod_payload_by_rxn.get(rid)
            prod_payload = None
            if prod_rec:
                prod_payload = prod_rec.get("reviewed_payload") or prod_rec.get("machine_payload")
            product = _product_smiles(m, ledger_unit, summary_unit, prod_payload)
            gate, target = _hrms_from_context(m, ledger_unit, summary_unit, product)
            packet = _normalise_review_packet(m, gate, label)
            audit = _audit_payload(ctx, m)
            recrop = _recrop_history(m)
            visual = _visual_review(m)
            tokens = _metric_tokens(ctx, pid)
            structure_source = str(m.get("structure_source") or (summary_unit or {}).get("structure_source") or "")
            if prod_payload and not structure_source:
                structure_source = "production P2 snapshot (validated reactants>>products) + P4 audit"
            if not structure_source:
                structure_source = "unknown"

            # payload base
            if prod_payload:
                payload = copy.deepcopy(prod_payload)
                payload["tier"] = payload.get("tier", 2)
                payload["reaction_role"] = payload.get("reaction_role") or "scope"
            else:
                payload = {"schema": "chemex.reaction.v1.1", "tier": 1,
                           "entry_label": label, "reaction_title": label, "outcome": "product" if product else "not_reported",
                           "conditions": {}, "selectivity": {"ee": None, "dr": None, "er": None, "regioselectivity": None},
                           "yield_raw": None, "yield_value": None, "yield_type": None, "yield_scope": None,
                           "yield_lower": None, "yield_upper": None, "reaction_role": "scope", "notes": "", "flags": []}
            # labels / title
            title = label
            names = _list(m.get("iupac_names"))
            if names:
                title = str(names[0])
            if not names:
                prior = ctx.get("agent3_prior") or {}
                for it in _list(_dictionary(prior).get("iupac")):
                    if isinstance(it, dict) and str(it.get("label")) == label and it.get("name"):
                        title = str(it["name"])
                        break
            if not title:
                title = payload.get("reaction_title") or rid
            payload["entry_label"] = payload.get("entry_label") if prod_payload else label
            if not prod_payload:
                payload["reaction_title"] = title
            else:
                payload.setdefault("entry_label", label)
                payload.setdefault("reaction_title", title)

            # yield
            yslot = _dictionary(_dictionary((ledger_unit or {}).get("slots")).get("yield")).get("value")
            if not prod_payload and isinstance(yslot, dict):
                payload["yield_raw"] = yslot.get("raw")
                payload["yield_value"] = yslot.get("value")
                payload["yield_type"] = yslot.get("type") or ("isolated" if yslot.get("value") is not None else None)
                payload["yield_scope"] = yslot.get("scope") or ("single_step" if yslot.get("value") is not None else None)
                payload["outcome"] = yslot.get("outcome") or ("product" if yslot.get("value") is not None else "not_reported")
            # conditions
            cslot = _dictionary(_dictionary((ledger_unit or {}).get("slots")).get("conditions")).get("value")
            resolved = _dictionary(_dictionary(m.get("condition_inheritance")).get("resolved")) or _dictionary(cslot)
            if not prod_payload:
                cond = {"solvent": resolved.get("solvent") or (cslot or {}).get("solvent"),
                        "temperature_c": None, "time_h": None, "atmosphere": resolved.get("atmosphere"),
                        "reagents": [str(x) for x in _list(resolved.get("reagents") or (cslot or {}).get("reagents")) if str(x).strip()],
                        "notes": resolved.get("conditions_source") or resolved.get("notes")}
                for src_key, dst_key in (("temperature", "temperature_text"), ("time", "time_text"), ("substrate", "substrate")):
                    if resolved.get(src_key):
                        cond[dst_key] = resolved[src_key]
                    elif (cslot or {}).get(src_key):
                        cond[dst_key] = (cslot or {})[src_key]
                payload["conditions"] = cond
            # structure: use prod payload when valid; else product-only partial
            if prod_payload and isinstance(prod_payload.get("structure"), dict) and prod_payload["structure"].get("reaction_smiles"):
                structure = copy.deepcopy(prod_payload["structure"])
            else:
                # P5 M2 reactant proposals (shared or per-row) land in mapping['reactant_smiles']
                # and/or the ledger reactant_structure slot.  When present, fold them into
                # the standard reaction structure; absent means honest product-only partial.
                reactants = [str(x).strip() for x in _list(m.get("reactant_smiles")) if str(x).strip()]
                if not reactants and ledger_unit:
                    rv = _dictionary(_dictionary(ledger_unit.get("slots")).get("reactant_structure")).get("value")
                    if isinstance(rv, str):
                        reactants = [x.strip() for x in rv.split(".") if x.strip()]
                    elif isinstance(rv, list):
                        reactants = [str(x).strip() for x in rv if str(x).strip()]
                base = {"products": [product] if product else [], "reactants": reactants,
                        "reaction_smiles": (".".join(reactants) + ">>" + product) if (reactants and product) else None}
                for k in ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes",
                          "target_carbocycle_sizes", "author_ring_description", "ring_assignment"):
                    base[k] = None
                structure, sflags, sstatus = validate.validate_structure(base)
                payload["structure"] = structure
                payload.setdefault("flags", [])
                payload["flags"] = sorted(set(_list(payload.get("flags")) + sflags))
            if "structure_status" not in payload.get("structure", {}):
                payload["structure"], sflags, _ = validate.validate_structure(payload.get("structure") or {})
            payload["notes"] = payload.get("notes") or ""
            p5_flags = []
            if not payload.get("structure", {}).get("reactants"):
                p5_flags.append("REACTANT_SMILES_MISSING")
            if packet and not packet.get("formula_match", True):
                p5_flags.append("HRMS_FORMULA_MISMATCH")
            elif packet and not packet.get("mass_match", True):
                p5_flags.append("HRMS_MASS_MISMATCH")
            if "P3 cache" in structure_source and not visual:
                p5_flags.append("P3_STRUCTURE_CACHE_NO_P4_VISUAL_REVIEW")
            if prod_payload and not visual:
                p5_flags.append("P2_STRUCTURE_SNAPSHOT_NO_P4_VISUAL_REVIEW")
            if recrop:
                p5_flags.append("RECROP_HISTORY_PRESENT")
            existing_flags = list(payload.get("flags") or [])
            payload["flags"] = sorted(set(existing_flags + p5_flags + [str(x) for x in _list(m.get("warnings")) if str(x).strip()]))

            p5 = {
                "schema": "chemex.p5-review.v1",
                "candidate_status": str(cand.get("status") or "candidate"),
                "hrms_status": gate.get("status"),
                "hrms": gate,
                "hrms_target": target,
                "hrms_p4_old": (ledger_unit or {}).get("hrms_old") if isinstance(ledger_unit, dict) else None,
                "structure_source": structure_source,
                "review_packet": packet,
                "audit": audit,
                "visual_review": visual,
                "recrop_history": recrop,
                "round_id": int(m.get("round_id") or (summary_unit or {}).get("round_id") or 1),
                "repair_count": int(m.get("repair_count") or (summary_unit or {}).get("repair_count") or 0),
                "token_usage": tokens,
                "condition_inheritance": _dictionary(m.get("condition_inheritance")),
                "missing_slots": _list(m.get("missing_slots") or (summary_unit or {}).get("missing_slots")),
                "warnings": _list(m.get("warnings") or []),
                "p4_seed": copy.deepcopy(m.get("p4_seed")) if isinstance(m.get("p4_seed"), (dict, list)) else None,
                "p3_cache_used": bool(m.get("p3_cache")),
                "source_note": ("P3 OCSR structure cache; P4 added table read, anchor/yield cross-check and current HRMS recheck; no P4 Ketcher visual re-solve." if "P3 cache" in structure_source else
                                "P2 production snapshot structure + P4 text prior/current HRMS audit; no P4 Ketcher visual re-solve." if prod_payload else
                                "P4 fresh structure loop (OPSIN/template/OCSR -> verify-chem -> HRMS -> Ketcher visual review)."),
                "imported_from": f"P4 artifact {p4_db.name} + {pid}/ledger_final.json",
                "imported_at": generated_at,
            }
            payload["p5_review"] = p5

            status = "needs_review" if str(cand.get("status") or "") == "needs_review" else "draft"
            flags_list = list(payload.get("flags") or [])
            conn.execute("INSERT OR REPLACE INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (rid, pid, None, (m.get("anchor_map") or {}).get("doc_id"),
                          json.dumps(payload, ensure_ascii=False, sort_keys=True), None, status, 0,
                          payload.get("outcome") if payload.get("outcome") in validate.YIELD_OUTCOMES else "not_reported",
                          payload.get("yield_value"), json.dumps(flags_list, ensure_ascii=False),
                          (payload.get("structure") or {}).get("structure_hash") or "",
                          str(cand.get("created_at") or generated_at)))

            rels = _materialise_candidate_assets(cand, m, label, pid, p4_out, review_root, data_dir)
            payload["p5_review"].update(rels)
            conn.execute("UPDATE reactions SET machine_payload=? WHERE reaction_id=?",
                         (json.dumps(payload, ensure_ascii=False, sort_keys=True), rid))

            ev_rows = _build_evidence_rows(cand, m, ledger_unit, pid, docs_to_create,
                                           prod_evidence.get(rid) or [], data_dir, review_root)
            for ev in ev_rows:
                conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                             (rid, ev["doc_id"], ev.get("physical_page"), ev.get("bbox"),
                              ev.get("evidence_type") or "p4_evidence", ev["source_text"], ev.get("crop_path"),
                              ev.get("field_path") or "", ev["quote_hash"], ev.get("created_at") or generated_at))
            conn.commit()

        rows = store.list_reactions(conn)
        counts = Counter(str(r["paper_id"]) for r in rows)
        status_counts = Counter(r["review_status"] for r in rows)
        conn.commit()
    finally:
        conn.close()

    (review_root / "03_obsidian_vault").mkdir(parents=True, exist_ok=True)
    result = {"review_root": str(review_root), "data_dir": str(data_dir),
              "reactions": len(rows) if "rows" in locals() else 0,
              "documents": len(docs_to_create), "papers": dict(counts), "review_status": dict(status_counts),
              "generated_at": generated_at, "assets": str(data_dir / "p5_assets"),
              "safety": {"production_data_dir": str(prod_dir), "production_untouched": True}}
    _write_json(review_root / "build_manifest.json", result)
    return result


def _split_ketcher_panel(compare_path: Path, assets_dir: Path, safe_label: str, data_dir: Path) -> str | None:
    """Extract the right-hand Ketcher render from a P4 'Original | Ketcher' composite."""
    try:
        from PIL import Image, ImageChops
        im = Image.open(compare_path).convert("RGB")
        w, h = im.size
        # The P4 composite has a caption band at the top (about 40 px) and two
        # side-by-side panels separated near the horizontal midpoint.
        top = 40 if h >= 160 else max(0, h // 12)
        right = im.crop((w // 2, top, w, h))
        diff = ImageChops.difference(right, Image.new("RGB", right.size, (255, 255, 255)))
        bbox = diff.getbbox()
        if not bbox:
            return None
        pad = 4
        x0, y0, x1, y1 = bbox
        tile = right.crop((max(0, x0 - pad), max(0, y0 - pad), min(right.width, x1 + pad), min(right.height, y1 + pad)))
        dest = assets_dir / f"{safe_label}_ketcher.png"
        tile.save(dest)
        return dest.relative_to(data_dir).as_posix()
    except Exception:
        return None


def _materialise_candidate_assets(cand: Mapping[str, Any], mapping: Mapping[str, Any], label: str,
                                   pid: str, p4_out: Path, review_root: Path, data_dir: Path) -> dict[str, Any]:
    out: dict[str, Any] = {"compare_image": None, "original_crop": None, "original_crop_kind": None,
                           "compare_missing": True}
    assets_dir = data_dir / "p5_assets" / pid
    safe_label = re.sub(r"[^A-Za-z0-9_.-]+", "_", label or str(cand.get("reaction_id")))
    cmp_src = mapping.get("compare_image")
    if cmp_src and Path(str(cmp_src)).is_file():
        dest = assets_dir / f"{safe_label}_compare.png"
        _copy_or_link(Path(str(cmp_src)), dest)
        out["compare_image"] = dest.relative_to(data_dir).as_posix()
        out["compare_missing"] = False
        ketcher_rel = _split_ketcher_panel(dest, assets_dir, safe_label, data_dir)
        out["compare_ketcher_image"] = ketcher_rel
    crop_src: Path | None = None
    # When a RECROP repaired a clipped original, the final-round crop (not the
    # earlier clipped agent2 crop) is the truthful original for the visual
    # review pair.  The clipped crop remains recorded in recrop_history.
    loop = mapping.get("structure_loop") or {}
    recrops = loop.get("recrop_history") if isinstance(loop, dict) else None
    if isinstance(recrops, list) and recrops:
        last_path = Path(str((recrops[-1] or {}).get("path") or ""))
        if last_path.is_file():
            crop_src = last_path
            out["original_crop_kind"] = "recrop_crop"
    if crop_src is None and pid.startswith("W200"):
        for sub in ("agent2_crops", "crops"):
            p = p4_out / pid / sub / f"{label}.png"
            if p.is_file():
                crop_src = p
                out["original_crop_kind"] = "row_crop"
                break
    elif pid.startswith("W2023"):
        tid = str((mapping.get("anchor_map") or {}).get("table_id") or "")
        tdir = p4_out / pid / "table_crops" / pid
        if tdir.is_dir():
            files = sorted(tdir.glob(f"*{tid}*.png")) if tid else sorted(tdir.glob("*.png"))
            if files:
                crop_src = files[0]
                out["original_crop_kind"] = "table_crop"
    if crop_src is not None:
        dest = assets_dir / f"{safe_label}_original.png"
        _copy_or_link(crop_src, dest)
        out["original_crop"] = dest.relative_to(data_dir).as_posix()
    return out


def _build_evidence_rows(cand: Mapping[str, Any], mapping: Mapping[str, Any], ledger_unit: Mapping[str, Any] | None,
                         pid: str, docs_to_create: Mapping[str, Any], prod_ev: list[dict[str, Any]],
                         data_dir: Path, review_root: Path) -> list[dict[str, Any]]:
    rid = str(cand["reaction_id"])
    rows: list[dict[str, Any]] = []
    seen: set[tuple[str, int, str]] = set()

    def pdf_for(doc_id: str) -> Path | None:
        d = docs_to_create.get(doc_id)
        if not d:
            return None
        p = review_root / str(d["source_path"])
        return p if p.is_file() else None

    def add(doc_id: Any, page: Any, bbox: Any, quote: Any, evidence_type: Any, fp: Any, crop: Any = None,
            created_at: Any = None) -> None:
        did = str(doc_id or "")
        if not did or did not in docs_to_create:
            return
        try:
            page_i = int(page) if page is not None else None
        except Exception:
            page_i = None
        if page_i is None or page_i < 1:
            return
        text = str(quote or "").strip()
        if not text:
            return
        if len(text) > 6000:
            text = text[:6000] + "..."
        if isinstance(bbox, str):
            try:
                bbox = json.loads(bbox)
            except Exception:
                bbox = None
        if isinstance(bbox, list) and len(bbox) == 4:
            try:
                bbox = [round(float(x), 3) for x in bbox]
            except Exception:
                bbox = None
        else:
            bbox = None
        key = (did, page_i, _sha(text)[:16])
        if key in seen:
            return
        seen.add(key)
        crop_rel = crop if isinstance(crop, str) and crop else None
        if crop_rel and not (data_dir / crop_rel).is_file():
            crop_rel = None
        if crop_rel is None and bbox is not None:
            stem = _sha(f"{did}|{page_i}|{bbox}")[:12]
            rel = f"assets/crops/{pid}/{did}-p{page_i}-{stem}.png"
            dest = data_dir / rel
            if not dest.is_file():
                pdf = pdf_for(did)
                if pdf is not None:
                    area = max(1.0, (bbox[2] - bbox[0]) * (bbox[3] - bbox[1]))
                    zoom = 3.0 if area < 2500 else (2.0 if area < 18000 else 1.4)
                    try:
                        cache.crop_region(pdf, page_i, bbox, dest, padding=2.5 if area > 2500 else 4.0, zoom=zoom)
                    except Exception:
                        pass
            if dest.is_file() and dest.stat().st_size > 0:
                crop_rel = rel
        rows.append({"doc_id": did, "physical_page": page_i, "bbox": json.dumps(bbox, ensure_ascii=False) if bbox else None,
                     "evidence_type": str(evidence_type or "p4_evidence"), "source_text": text,
                     "crop_path": crop_rel, "field_path": _normalise_field_path(fp, text),
                     "quote_hash": _sha(text), "created_at": created_at or store.now_iso()})

    for e in prod_ev:
        crop = e.get("crop_path")
        if crop and not (data_dir / crop).is_file():
            src = PROD_DATA_DEFAULT / crop
            if src.is_file():
                dest = data_dir / crop
                dest.parent.mkdir(parents=True, exist_ok=True)
                _copy_or_link(src, dest)
        add(e.get("doc_id"), e.get("physical_page"), e.get("bbox"), e.get("source_text") or "",
            e.get("evidence_type") or "production_evidence", e.get("field_path") or "",
            crop=e.get("crop_path"), created_at=e.get("created_at"))

    for e in _list(mapping.get("evidence_refs")):
        if not isinstance(e, dict):
            continue
        add(e.get("doc_id"), e.get("page"), e.get("bbox_pdf_points") or e.get("bbox"), e.get("quote"),
            e.get("field_path") or e.get("source") or "p4_evidence_ref",
            e.get("field_path") or "", crop=None)

    if ledger_unit:
        for e in _list(ledger_unit.get("evidence")):
            if not isinstance(e, dict):
                continue
            fp = e.get("field_path") or e.get("source") or "p4_ledger_evidence"
            add(e.get("doc_id"), e.get("page"), e.get("bbox_pdf_points") or e.get("bbox"),
                e.get("quote") or e.get("source_text"), fp, fp)

    if not rows:
        anchor = mapping.get("anchor_map") or {}
        did = anchor.get("doc_id") or next(iter(docs_to_create), "")
        page = anchor.get("page") or 1
        add(did, page, None, f"{_label_text(mapping) or rid} · 见原文 PDF 页 {page}", "anchor_fallback", "entry")
    return rows


# ---------------------------------------------------------------------------
# Read APIs for the review console
# ---------------------------------------------------------------------------
def _p5_of(payload: Any) -> dict[str, Any]:
    return _dictionary(_dictionary(payload).get("p5_review"))


def _asset_exists(data_dir: Path, rel: Any) -> bool:
    p = wb.resolve_inside(data_dir, rel)
    return bool(p is not None and p.is_file())


def _paper_matches(pid: str, requested: str) -> bool:
    folded = requested.casefold()
    return (pid.casefold() == folded or _short_paper(pid).casefold() == folded
            or wb.paper_short(pid).casefold() == folded)


def review_workbench(data_dir: str | Path, paper: str = "", status: str = "all") -> dict[str, Any]:
    data_dir = Path(data_dir).resolve()
    requested_paper = str(paper or "").strip()
    requested_status = str(status or "").strip() or "all"
    conn = store.connect(data_dir)
    try:
        rows = store.list_reactions(conn)
        last_sources = {str(r[0]): str(r[1] or "") for r in conn.execute(
            "SELECT reaction_id, source FROM reviews WHERE review_id IN (SELECT MAX(review_id) FROM reviews GROUP BY reaction_id)")}
        ev_counts = {str(r[0]): int(r[1]) for r in conn.execute("SELECT reaction_id, COUNT(*) FROM evidence GROUP BY reaction_id")}
    finally:
        conn.close()
    items: list[dict[str, Any]] = []
    for row in rows:
        payload = store.active_payload(row)
        p5 = _p5_of(payload)
        structure = _dictionary(payload.get("structure"))
        smiles = structure.get("reaction_smiles")
        struct_status = structure.get("structure_status") or wb.structure_info(row)[0]
        flags = [str(x) for x in (row.get("flags") or []) if str(x)]
        gate = _dictionary(p5.get("hrms"))
        hrms_status = gate.get("status") or p5.get("hrms_status")
        if str(hrms_status or "").lower() in {"not_applicable", "unverified_no_smiles", "no_hrms", "missing"}:
            hrms_status = None
        cs = _candidate_status(row)
        kind, label = wb.reaction_state(row, {"source": last_sources.get(str(row["reaction_id"]))})
        compare_available = _asset_exists(data_dir, p5.get("compare_image"))
        item = {
            "reaction_id": row["reaction_id"], "paper_id": row["paper_id"],
            "paper_short": _short_paper(str(row["paper_id"])), "revision": row["revision"],
            "review_status": row["review_status"], "candidate_status": cs,
            "entry_label": payload.get("entry_label") or p5.get("label") or row["reaction_id"],
            "reaction_title": payload.get("reaction_title") or payload.get("entry_label"),
            "yield_raw": payload.get("yield_raw"), "outcome": payload.get("outcome"),
            "hrms_status": hrms_status, "hrms_conflict": bool(hrms_status and hrms_status != "MATCH"),
            "flags": flags, "has_flag": bool(flags), "flag_count": len(flags),
            "structure_status": struct_status, "structure_missing": wb.structure_missing(struct_status, smiles),
            "reactant_missing": not bool(structure.get("reactants")),
            "evidence_count": ev_counts.get(str(row["reaction_id"]), 0),
            "state_kind": kind, "state_label": label,
            "compare_available": compare_available, "compare_missing": not compare_available,
            "structure_source": p5.get("structure_source") or "",
            "round_id": p5.get("round_id"), "repair_count": p5.get("repair_count"),
            "updated_at": row["updated_at"],
            "_sort": _natural_key(payload.get("entry_label") or p5.get("label") or row["reaction_id"]),
        }
        items.append(item)

    all_paper_ids = sorted({str(it["paper_id"]) for it in items})
    matched = [pid for pid in all_paper_ids if _paper_matches(pid, requested_paper)] if requested_paper else list(all_paper_ids)
    matched_set = set(matched)
    if not requested_paper:
        canonical = ""
    elif len(matched) == 1:
        canonical = matched[0]
    else:
        canonical = requested_paper
    scoped = [it for it in items if not requested_paper or it["paper_id"] in matched_set]
    scoped.sort(key=lambda it: (str(it["paper_id"]), it["_sort"]))
    counts = {name: 0 for name in STATUSES}
    counts["all"] = len(scoped)
    for it in scoped:
        counts[it["candidate_status"]] = counts.get(it["candidate_status"], 0) + 1
    if requested_status == "all":
        filtered = scoped
    elif requested_status in CANDIDATE_STATUSES:
        filtered = [it for it in scoped if it["candidate_status"] == requested_status]
    else:
        filtered = []
    papers_map: dict[str, dict[str, Any]] = {}
    for it in items:
        rec = papers_map.setdefault(it["paper_id"], {"paper_id": it["paper_id"], "short": _short_paper(it["paper_id"]),
                                                       "count": 0, "candidate": 0, "needs_review": 0,
                                                       "verified": 0, "rejected": 0, "hrms_conflict": 0})
        rec["count"] += 1
        rec[it["candidate_status"]] += 1
        if it["hrms_conflict"]:
            rec["hrms_conflict"] += 1
    papers = sorted(papers_map.values(), key=lambda p: (-p["count"], p["paper_id"]))
    for it in items:
        it.pop("_sort", None)
    return {"schema": REVIEW_SCHEMA, "count": len(filtered), "total": len(scoped), "papers": papers,
            "paper": canonical, "status": requested_status, "status_counts": counts,
            "candidate_status_counts": {k: counts.get(k, 0) for k in CANDIDATE_STATUSES},
            "reactions": filtered}


def _conditions_text(conditions: Mapping[str, Any]) -> str:
    c = _dictionary(conditions)
    parts: list[str] = []
    if c.get("solvent"):
        parts.append(str(c["solvent"]))
    temp = c.get("temperature_c") or c.get("temperature_text")
    if temp:
        parts.append(str(temp))
    tm = c.get("time_h") or c.get("time_text")
    if tm:
        parts.append(str(tm))
    for r in _list(c.get("reagents"))[:4]:
        if str(r).strip():
            parts.append(str(r))
    text = " · ".join(parts)
    if len(text) > 240:
        text = text[:237] + "..."
    return text or "—"


def _audit_log(data_dir: Path, reaction_id: str) -> list[dict[str, Any]]:
    conn = store.connect(data_dir)
    try:
        rows = conn.execute("SELECT review_id,base_revision,revision,decision,changes,reviewer,reviewed_at,source,request_id FROM reviews WHERE reaction_id=? ORDER BY review_id DESC", (reaction_id,)).fetchall()
    finally:
        conn.close()
    out = []
    for r in rows:
        rec = dict(r)
        try:
            rec["changes"] = json.loads(rec.get("changes") or "{}")
        except Exception:
            rec["changes"] = {}
        out.append(rec)
    return out


def edit_check_summary(payload: Mapping[str, Any], p5: Mapping[str, Any]) -> list[dict[str, Any]]:
    gate = _dictionary(p5.get("hrms"))
    status = gate.get("status") or p5.get("hrms_status")
    if str(status or "").lower() in {"not_applicable", "unverified_no_smiles", "no_hrms", "missing"}:
        gate = {}; status = None
    checks: list[dict[str, Any]] = []
    has_hrms = bool(status or gate.get("observed_mz") is not None or gate.get("delta_ppm") is not None)
    if has_hrms:
        mass_ok = gate.get("mass_match")
        if mass_ok is None:
            mass_ok = status == "MATCH"
        checks.append({"key": "mass", "label": "m/z 质量匹配", "ok": bool(mass_ok),
                       "value": (f"Δ {gate.get('delta_ppm')} ppm" if gate.get("delta_ppm") is not None else "—"),
                       "detail": (f"observed {gate.get('observed_mz')} -> calc {gate.get('calc_mz')} · {gate.get('adduct') or ''}".strip())})
        formula_ok = gate.get("formula_match")
        fdelta = _formula_delta(gate.get("observed_formula"), gate.get("calc_formula"))
        delta_text = "".join(f"{el}{n:+d}" for el, n in fdelta.items()) if (fdelta and formula_ok is False) else ""
        checks.append({"key": "formula", "label": "分子式匹配", "ok": formula_ok,
                       "value": ("同组成" if formula_ok is True else ("不一致 · " + (delta_text or "原子组成不同") if formula_ok is False else "未报告公式")),
                       "detail": (f"原文 {gate.get('observed_formula') or '—'} · 候选离子式 {gate.get('calc_formula') or '—'}"
                                  + (f" · 原子差 {delta_text}" if delta_text else ""))})
    else:
        checks.append({"key": "mass", "label": "m/z 质量匹配", "ok": None, "value": "尚无 HRMS 数据",
                       "detail": "先完成原文 HRMS 先验与结构提取，再运行 check-hrms。"})
        checks.append({"key": "formula", "label": "分子式匹配", "ok": None, "value": "未报告公式",
                       "detail": "尚无 observed_formula / 候选结构。"})
    visual = _dictionary(p5.get("visual_review"))
    if visual:
        vok = str(visual.get("verdict") or "").upper() in {"MATCH", "PASS", "OK"}
        checks.append({"key": "visual", "label": "Ketcher 并排视觉复核", "ok": vok,
                       "value": f"{visual.get('verdict') or '—'} · round {visual.get('round') or '—'}",
                       "detail": str(visual.get("notes") or "—")})
    else:
        src = str(p5.get("structure_source") or "")
        reason = "P4 未做 Ketcher 并排视觉复核（P3 缓存结构）" if "P3 cache" in src else ("P4 未做 Ketcher 并排视觉复核（P2 快照结构）" if ("P2" in src or "production" in src.lower()) else "尚无 Ketcher 视觉复核记录")
        checks.append({"key": "visual", "label": "Ketcher 并排视觉复核", "ok": None, "value": "待检查", "detail": reason})
    reactants = _list(_dictionary(payload.get("structure")).get("reactants"))
    checks.append({"key": "reactant", "label": "底物/反应物结构", "ok": bool(reactants),
                   "value": "已记录" if reactants else "缺失",
                   "detail": (f"{len(reactants)} 个反应物组分" if reactants else "reactant_smiles 尚未补齐；产物结构不等于完整反应式")})
    return checks


def review_detail(base_detail: dict[str, Any], data_dir: str | Path) -> dict[str, Any]:
    """Enrich the legacy /api/reaction payload with P5 audit/review structures."""
    data_dir = Path(data_dir).resolve()
    detail = copy.deepcopy(base_detail)
    payload = _dictionary(detail.get("payload"))
    p5_raw = _p5_of(payload)
    rid = str(detail.get("reaction_id") or "")
    evidence = _list(detail.get("evidence"))
    for ev in evidence:
        ev.pop("image", None)
    status = _candidate_status({"review_status": detail.get("review_status")})
    gate = _dictionary(p5_raw.get("hrms"))
    packet = p5_raw.get("review_packet") if isinstance(p5_raw.get("review_packet"), dict) else None
    unit_gap = p5_raw.get("unit_gap") if isinstance(p5_raw.get("unit_gap"), dict) else None
    if isinstance(packet, dict) and packet.get("kind") == "unit_gap":
        unit_gap = packet; packet = None
    if packet is None and (gate.get("status") or p5_raw.get("hrms_status")) not in {None, "MATCH"}:
        packet = _normalise_review_packet({}, gate, str(payload.get("entry_label") or rid))
    compare_ok = _asset_exists(data_dir, p5_raw.get("compare_image"))
    compare_ketcher_ok = _asset_exists(data_dir, p5_raw.get("compare_ketcher_image"))
    original_ok = _asset_exists(data_dir, p5_raw.get("original_crop"))
    structure = _dictionary(payload.get("structure"))
    reactants = [str(x) for x in _list(structure.get("reactants")) if str(x).strip()]
    products = [str(x) for x in _list(structure.get("products")) if str(x).strip()]
    if not products and structure.get("reaction_smiles"):
        try:
            products = [x for x in str(structure["reaction_smiles"]).split(">>", 1)[1].split(".") if x]
        except Exception:
            products = []
    scheme = {"reactants": reactants, "products": products,
              "product_smiles": products[0] if products else None,
              "reaction_smiles": structure.get("reaction_smiles"),
              "conditions_text": _conditions_text(payload.get("conditions") or {}),
              "complete": bool(reactants and products),
              "structure_svg": detail.get("structure_image")}
    field_targets = _field_targets(evidence)
    if "entry" not in field_targets:
        fallback = field_targets.get("yield") or field_targets.get("conditions") or field_targets.get("hrms")
        if fallback:
            field_targets["entry"] = dict(fallback, fallback_for="entry")
    p5 = {
        "candidate_status": status,
        "hrms_status": gate.get("status") or p5_raw.get("hrms_status"),
        "hrms": gate,
        "hrms_target": p5_raw.get("hrms_target"),
        "review_packet": packet,
        "unit_gap": unit_gap,
        "formula_delta": (_formula_delta(gate.get("observed_formula"), gate.get("calc_formula"))
                          if gate.get("formula_match") is False else {}),
        "audit": p5_raw.get("audit") or {},
        "verbatim_quotes": _verbatim_quotes({}, evidence),
        "recrop_history": p5_raw.get("recrop_history") or [],
        "recrop_count": len(p5_raw.get("recrop_history") or []),
        "structure_source": p5_raw.get("structure_source"),
        "visual_review": p5_raw.get("visual_review"),
        "round_id": p5_raw.get("round_id"), "repair_count": p5_raw.get("repair_count"),
        "token_usage": p5_raw.get("token_usage") or {},
        "source_note": p5_raw.get("source_note"),
        "p4_seed": p5_raw.get("p4_seed"), "missing_slots": p5_raw.get("missing_slots") or [],
        "warnings": p5_raw.get("warnings") or [], "condition_inheritance": p5_raw.get("condition_inheritance") or {},
        "compare_url": ("/api/review/asset?rxn=" + wb.quote(rid, safe="") + "&kind=compare") if compare_ok else None,
        "compare_ketcher_url": ("/api/review/asset?rxn=" + wb.quote(rid, safe="") + "&kind=ketcher") if compare_ketcher_ok else None,
        "original_crop_url": ("/api/review/asset?rxn=" + wb.quote(rid, safe="") + "&kind=original") if original_ok else None,
        "compare_missing": not compare_ok, "original_crop_missing": not original_ok,
        "full_scheme": scheme,
        "reactant_smiles": reactants,
        "field_targets": field_targets,
        "audit_log": _audit_log(data_dir, rid),
        "edit_checks": edit_check_summary(payload, {**p5_raw, "hrms": gate}),
        "evidence_count": len(evidence),
    }
    detail["review_p5"] = p5
    detail["p5_candidate_status"] = status
    detail["p5_hrms_status"] = p5["hrms_status"]
    detail["review_packet"] = packet
    detail["recrop_history"] = p5["recrop_history"]
    detail["compare_missing"] = p5["compare_missing"]
    detail["compare_url"] = p5["compare_url"]
    return detail


def asset_path(data_dir: str | Path, reaction_id: str, kind: str) -> Path | None:
    data_dir = Path(data_dir).resolve()
    if kind not in {"compare", "original", "ketcher"}:
        return None
    conn = store.connect(data_dir)
    try:
        row = store.get_reaction(conn, str(reaction_id))
    finally:
        conn.close()
    if row is None:
        return None
    p5 = _p5_of(store.active_payload(row))
    rel = (p5.get("compare_image") if kind == "compare" else
           p5.get("compare_ketcher_image") if kind == "ketcher" else p5.get("original_crop"))
    path = wb.resolve_inside(data_dir, rel)
    return path if path is not None and path.is_file() else None


# ---------------------------------------------------------------------------
# Deterministic live recheck (no writes)
# ---------------------------------------------------------------------------
def _clean_smiles(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def recheck_smiles(data_dir: str | Path, reaction_id: str, smiles: Any, *,
                   reactant_smiles: Any = None) -> dict[str, Any]:
    """Re-run verify-chem + electron-corrected check-hrms on a draft SMILES."""
    data_dir = Path(data_dir).resolve()
    conn = store.connect(data_dir)
    try:
        row = store.get_reaction(conn, str(reaction_id))
        if row is None:
            return {"ok": False, "error_code": "REACTION_NOT_FOUND", "error": f"reaction not found: {reaction_id}"}
        payload = store.active_payload(row)
    finally:
        conn.close()
    p5 = _p5_of(payload)
    target = _dictionary(p5.get("hrms_target"))
    raw = _clean_smiles(smiles)
    if not raw:
        return {"ok": False, "error_code": "INVALID_SMILES", "error": "smiles is required", "verify": {"valid": False}}
    product_smiles = raw
    left_parts: list[str] = []
    if ">>" in raw:
        if raw.count(">>") != 1:
            return {"ok": False, "error_code": "INVALID_SMILES", "error": "reaction SMILES must contain exactly one >>", "verify": {"valid": False}}
        left, right = raw.split(">>", 1)
        if not right.strip():
            return {"ok": False, "error_code": "INVALID_SMILES", "error": "product side is empty", "verify": {"valid": False}}
        product_smiles = right.strip()
        left_parts = [p.strip() for p in left.split(".") if p.strip()]
    elif ">" in raw:
        return {"ok": False, "error_code": "INVALID_SMILES", "error": "only A>>B or a single product SMILES is accepted here", "verify": {"valid": False}}
    if reactant_smiles is not None:
        if isinstance(reactant_smiles, str):
            react = [p.strip() for p in reactant_smiles.split(".") if p.strip()]
        elif isinstance(reactant_smiles, list):
            react = [str(p).strip() for p in reactant_smiles if str(p).strip()]
        else:
            return {"ok": False, "error_code": "INVALID_SMILES", "error": "reactant_smiles must be a string or list", "verify": {"valid": False}}
    elif left_parts:
        react = left_parts
    else:
        react = [str(x) for x in _list(_dictionary(payload.get("structure")).get("reactants")) if str(x).strip()]
    from . import tool_cli
    try:
        verify = dict(tool_cli._verify_one(product_smiles, [], react or None))
    except tool_cli.CliError as exc:
        return {"ok": False, "error_code": exc.code, "error": str(exc), "verify": {"valid": False}, "details": getattr(exc, "extra", {})}
    except Exception as exc:
        return {"ok": False, "error_code": "VERIFY_FAILED", "error": f"{type(exc).__name__}: {exc}", "verify": {"valid": False}}
    canonical = str(verify.get("canonical_smiles") or product_smiles)
    if verify.get("has_dummy"):
        return {"ok": False, "error_code": "HAS_DUMMY", "error": "structure still contains dummy atoms", "verify": verify,
                "checked_at": store.now_iso()}
    hrms: dict[str, Any] | None = None
    hrms_error: dict[str, Any] | None = None
    if target.get("observed_mz") is not None:
        try:
            hrms = dict(tool_cli._check_hrms_one(canonical, target.get("observed_mz"), target.get("adduct") or "[M+H]+",
                                                 target.get("observed_formula"), target.get("ppm_tol") or 5.0, True))
            hrms["formula_delta"] = (_formula_delta(hrms.get("observed_formula"), hrms.get("calc_formula"))
                                      if hrms.get("formula_match") is False else {})
            hrms["electron_correction"] = True
        except tool_cli.CliError as exc:
            hrms_error = {"error_code": exc.code, "error": str(exc)}
        except Exception as exc:
            hrms_error = {"error_code": "HRMS_FAILED", "error": f"{type(exc).__name__}: {exc}"}
    reaction_smiles = None
    if react:
        reaction_smiles = ".".join(react) + ">>" + canonical
    return {"ok": True, "reaction_id": reaction_id, "canonical_smiles": canonical,
            "reaction_smiles": reaction_smiles, "reactant_smiles": react,
            "verify": verify, "hrms": hrms, "hrms_error": hrms_error,
            "target": {k: target.get(k) for k in ("observed_mz", "adduct", "observed_formula", "ppm_tol", "doc_id", "page")},
            "checked_at": store.now_iso(), "writes": 0,
            "note": "Live draft check only; nothing was written. Persist with Edit & Confirm / apply-review-patch."}


__all__ = ["build_review_database", "review_workbench", "review_detail", "asset_path",
           "recheck_smiles", "edit_check_summary", "REVIEW_ROOT_DEFAULT", "P4_OUT_DEFAULT"]
