from __future__ import annotations
import re
from pathlib import Path
from rdkit import Chem
from . import chem, legacy
from .util import compact_ws, now_iso, read_json, write_json_atomic
_KEY = re.compile(r"isoxazol|isoxazolin|isoxazolidin|cycloadd|nitrone|nitrile\s+oxide|1,3-dipolar", re.I)
_NAME = re.compile(r"^(?P<name>.{15,}?)\s*\((?P<label>\d[0-9A-Za-z'′–-]{0,8})\)\s*(?P<rest>.+)$", re.S)
_BLOCK = re.compile(r"^(?P<name>[A-Z0-9(].{15,}?)\s*\((?P<label>\d+[a-z]{1,2})\)\s*[:：.]\s+(?P<rest>.+)$", re.S)
_BAD_NAME = re.compile(r"\b(was|were|yield|procedure|mixture|solution|added|stirred|dissolved|treated|filtered|purified|table|scheme|figure)\b", re.I)
_EE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*ee\b|\bee\b[^.;]{0,35}?(\d+(?:\.\d+)?)\s*%", re.I)
def _index(doc: dict) -> dict | None:
    path = Path(doc["parse_dir"]) / "legacy_docindex.json"
    try:
        if path.is_file(): return read_json(path).get("index") or {}
        idx = legacy.docindex(doc["pdf_path"])
        write_json_atomic(path, {"generated_at": now_iso(), "pdf": doc["pdf_path"], "index": idx}); return idx
    except Exception: return None
def _layout(doc: dict) -> dict:
    try: return read_json(Path(doc["parse_dir"]) / "layout.json")
    except Exception: return {}
def _conditions(text: str) -> dict:
    from .conditions import empty_conditions, is_characterization_text, parse_conditions
    # P0: m.p./NMR/HRMS blocks characterise the product, not the reaction conditions.
    # Never hand them to the shared parser (no solvent/temperature/time leakage).
    if is_characterization_text(text):
        return empty_conditions()
    return parse_conditions(text)
def _ordered(docs: list[dict]) -> list[dict]:
    return [d for d in docs if d.get("doc_type") == "si"] + [d for d in docs if d.get("doc_type") != "si"]
def _procedure_candidates(docs: list[dict]) -> list[dict]:
    rows = []
    for doc in _ordered(docs):
        idx = _index(doc)
        if not idx: continue
        for proc in idx.get("procedures") or []:
            snippet = compact_ws(proc.get("snippet") or "")
            if not _KEY.search(snippet): continue
            m = _NAME.match(snippet)
            if not m: continue
            name = compact_ws(m.group("name")); label = m.group("label"); rest = m.group("rest")
            if len(name) < 15 or _BAD_NAME.search(name): continue
            yields = proc.get("yields") or []; raw = compact_ws(str(yields[0])) if yields else ""
            if not re.search(r"\d", raw):
                ym = re.search(r"\d+(?:\.\d+)?\s*%", rest); raw = ym.group(0) if ym else ""
            if not raw: continue
            em = _EE.search(snippet); ee = float(em.group(1) or em.group(2)) if em else None
            rows.append({"doc": doc, "id": proc.get("id", "proc"), "snippet": snippet, "name": name, "label": label,
                         "yield_raw": raw, "yield_type": legacy.yield_basis(raw, snippet).get("basisHint"), "ee": ee,
                         "page": int(proc.get("page") or 1), "extra_evidence": None})
    return rows
def _yield_row(docs: list[dict], label: str) -> tuple[dict, int, str] | None:
    for doc in _ordered(docs):
        for page in _layout(doc).get("pages", []):
            text = str(page.get("text") or "")
            if not re.search(r"\byield\b|%", text, re.I) or not re.search(r"\btable\s+\d", text, re.I): continue
            m = re.search(rf"(?<![\w-]){re.escape(label)}\s+(\d{{1,3}})(?![\w.])", text)
            if m: return doc, int(page.get("page") or 1), compact_ws(text[max(0, m.start() - 30):m.end() + 30])
    return None
def _named_candidates(docs: list[dict]) -> list[dict]:
    rows = []; seen = set()
    for doc in _ordered(docs):
        layout = _layout(doc)
        for page in layout.get("pages", []):
            for block in page.get("blocks", []):
                text = compact_ws(block.get("text", ""))
                if not _KEY.search(text): continue
                m = _BLOCK.match(text)
                if not m: continue
                name = re.sub(r"\s+\[", "[", compact_ws(m.group("name")))
                label = m.group("label")
                if len(name) < 15 or _BAD_NAME.search(name): continue
                key = (name.casefold(), label)
                if key in seen: continue
                seen.add(key)
                yrow = _yield_row(docs, label)
                raw = f"{yrow[2]}" if yrow else ""
                if yrow:
                    ym = re.search(rf"(?<![\w-]){re.escape(label)}\s+(\d{{1,3}})(?![\w.])", yrow[2]); raw = (ym.group(1) + "%") if ym else ""
                extra = None
                if yrow:
                    extra = {"doc_id": yrow[0]["doc_id"], "page": yrow[1], "quote": yrow[2], "evidence_type": "legacy_docindex_table_row", "field_path": "yield_raw"}
                rows.append({"doc": doc, "id": f"named-{label}", "snippet": text[:380], "name": name, "label": label,
                             "yield_raw": raw, "yield_type": None, "ee": None, "page": int(page.get("page") or 1), "extra_evidence": extra})
    return rows
def _draft(row: dict, tier: int, opsin: dict) -> dict:
    doc = row["doc"]; snippet = row["snippet"]; name = row["name"]; raw = row["yield_raw"]; page = row["page"]
    res = opsin.get(name, {}); raw_smiles = res.get("smiles") if res.get("status") == "ok" else None
    mol = Chem.MolFromSmiles(raw_smiles) if isinstance(raw_smiles, str) else None
    smiles = Chem.MolToSmiles(mol, isomericSmiles=True) if mol is not None else None
    flags, structure = [], {}
    if smiles:
        flags.append("PRODUCT_NAME_TO_SMILES_OPSIN"); completed = chem.complete_isoxazoline(smiles)
        if completed:
            structure = completed["structure"]; flags.extend(completed["flags"])
        else:
            structure = {"products": [smiles]}; flags.extend(["STRUCTURE_PRODUCT_ONLY_REACTANTS_UNRESOLVED", "BOND_MAPPING_NOT_AVAILABLE"])
    else: flags.append("PRODUCT_NAME_OPSIN_UNPARSED")
    label = row["label"]; basis = row.get("yield_type")
    evidence = [{"doc_id": doc["doc_id"], "page": page, "quote": snippet[:360], "evidence_type": "legacy_docindex_procedure" if not row.get("extra_evidence") else "legacy_docindex_named_block", "field_path": "structure"}]
    if row.get("extra_evidence"): evidence.append(row["extra_evidence"])
    return {"paper_id": doc["paper_id"], "entry_label": f"{doc['doc_type'].upper()} p.{page} · {row['id']} · {label} · {raw or 'yield-not-located'}",
        "tier": tier, "reaction_role": "scope_candidate" if tier == 2 else "cycloaddition_candidate", "reaction_title": name[:240],
        "series_key": f"legacy-auto-{doc['doc_id']}", "doc_id": doc["doc_id"], "yield_raw": raw or None,
        "yield_type": basis if basis in {"isolated", "nmr", "crude", "lcms"} else ("isolated" if re.search(r"isolated\s+yield", snippet, re.I) else None),
        "yield_scope": "single_step" if raw else None, "conditions": _conditions(snippet),
        "selectivity": {"dr": None, "ee": row.get("ee"), "er": None, "regioselectivity": None}, "structure": structure,
        "flags": flags, "notes": f"legacy-auto: {row['id']} p.{page}; OPSIN product name; RDKit retro-[3+2] when matched; auto draft, requires human review.",
        "series": {"substrate_general": None, "general_conditions": None, "general_procedure_text": None,
                   "source_locator": f"legacy_docindex:{doc['doc_id']}:{row['id']}", "inheritance": []},
        "evidence": evidence}
def auto_provider(docs: list[dict], tier: int) -> list[dict]:
    """Legacy docindex/OCR-free rule extractor: named products + SI procedures -> OPSIN -> RDKit retro-[3+2]; no seed JSON."""
    rows = _procedure_candidates(docs) + _named_candidates(docs)
    dedup = {}
    for r in rows: dedup.setdefault((r["name"].casefold(), r["yield_raw"] or "", r["label"].casefold()), r)
    rows = list(dedup.values())
    names = list(dict.fromkeys(r["name"] for r in rows))
    opsin = {r["name"]: r for r in legacy.opsin_batch(names)} if names else {}
    drafts = [_draft(r, tier, opsin) for r in rows]
    if tier == 1 or not drafts:
        try:
            from .extract import heuristic_provider
            extra = heuristic_provider(docs, tier)
            for d in extra:
                d["series_key"] = f"legacy-auto-main-{d.get('doc_id') or 'doc'}"
                d["flags"] = list(d.get("flags") or []) + ["LEGACY_AUTO_MAIN_TEXT_BLOCK"]
                d["notes"] = "legacy-auto: main-text deterministic keyword/yield block; no structured structure mapping; requires human review."
            drafts.extend(extra)
        except Exception: pass
    return drafts
