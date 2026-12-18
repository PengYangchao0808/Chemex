from __future__ import annotations
import json, re, time
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable
from . import cache, legacy, store, validate
from .util import canonical_json, compact_ws, now_iso, read_json, relpath, sha256_file, sha256_json, sha256_text, write_json_atomic
PROMPT_VERSION = "chemex-v1.1-extract-1"
DEFAULT_MODEL_CONFIG = {"provider": "deterministic-heuristics-v1"}
DraftProvider = Callable[[list[dict[str, Any]], int], list[dict[str, Any]]]


def _resolve_parser(parser: Any, source: dict[str, Any], conn, data_dir: Path):
    """Resolve ``parser`` (None/callable/'pymupdf'/'docling') -> callback, version, config hash."""
    from .parsers import docling_adapter as da
    if parser == "docling":
        old = conn.execute("SELECT parse_key FROM documents WHERE doc_id=? LIMIT 1", (source["doc_id"],)).fetchone()
        legacy_path = None
        if old is not None and old[0]:
            cand = data_dir / "parsed_raw" / str(old[0]) / "legacy_docindex.json"
            if cand.is_file(): legacy_path = cand
        fn = da.make_docling_parser(doc_id=source.get("doc_id"), paper_id=source.get("paper_id"),
                                    doc_type=source.get("doc_type"), legacy_docindex_path=legacy_path)
        return fn, da.DOCLING_PARSER_VERSION, da.DOCLING_PARSER_CONFIG_HASH
    if parser in (None, "pymupdf", "builtin"):
        return None, cache.PARSER_VERSION, cache.PARSER_CONFIG_HASH
    if callable(parser):
        return parser, cache.PARSER_VERSION, cache.PARSER_CONFIG_HASH
    raise ValueError("parser must be pymupdf, docling, or a callable")

def documents_from_pdf_dir(pdf_dir: str | Path) -> list[dict[str, Any]]:
    root = Path(pdf_dir).resolve()
    if not root.is_dir(): raise NotADirectoryError(root)
    top_main = [p for p in root.iterdir() if p.is_file() and p.suffix.casefold() == ".pdf"]; single_top_main = len(top_main) == 1
    si_suffixes = ("_si", "-si", "_supporting_information", "_supporting", "_supplement", "_supp"); sources: list[dict[str, Any]] = []
    for pdf in sorted(root.rglob("*")):
        if pdf.suffix.casefold() != ".pdf" or not pdf.is_file(): continue
        rel = pdf.relative_to(root); parts = [p.casefold() for p in rel.parts]
        sidx = next((i for i, p in enumerate(parts[:-1]) if p in {"si", "supporting", "supporting_information", "supp"}), None)
        name_low = pdf.stem.casefold(); si_suffix = next((s for s in si_suffixes if name_low.endswith(s) and len(name_low) > len(s)), None)
        if sidx is not None or si_suffix is not None:
            if sidx is not None and sidx > 0: paper_id = rel.parts[sidx - 1]
            elif si_suffix is not None:
                prefix = pdf.stem[:-len(si_suffix)]
                paper_id = root.name if single_top_main and top_main[0].stem.casefold() == prefix.casefold() else prefix
            else: paper_id = root.name
            doc_type = "si"
        else:
            paper_id = rel.parts[0] if len(rel.parts) > 1 else (root.name if single_top_main else pdf.stem); doc_type = "main"
        sources.append({"doc_id": f"{paper_id}-{doc_type}-{len(sources) + 1}", "paper_id": paper_id,
                        "doc_type": doc_type, "doi": None, "title": None, "pdf_path": str(pdf)})
    if not sources: raise FileNotFoundError(f"no PDF files under {root}")
    return sources
def documents_from_manifest(manifest: str | Path) -> list[dict[str, Any]]:
    path = Path(manifest).resolve(); base = path.parent; sources: list[dict[str, Any]] = []; seen: set[str] = set()
    for lineno, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip(): continue
        try: row = json.loads(line)
        except Exception as exc: raise ValueError(f"invalid manifest JSON at line {lineno}: {exc}") from exc
        if not isinstance(row, dict): raise ValueError(f"manifest line {lineno} is not an object")
        pdf_value = row.get("pdf") or row.get("path") or row.get("pdf_path")
        if not pdf_value: raise ValueError(f"manifest line {lineno} has no pdf/path")
        pdf = Path(pdf_value); pdf = pdf if pdf.is_absolute() else (base / pdf).resolve()
        if not pdf.is_file(): raise FileNotFoundError(f"manifest line {lineno}: {pdf}")
        pdf_hash = sha256_file(pdf); paper_id = str(row.get("paper_id") or row.get("paper") or f"P-{pdf_hash[:12]}")
        doc_type = str(row.get("doc_type") or row.get("role") or "main").lower()
        if doc_type not in {"main", "si"}: raise ValueError(f"manifest line {lineno}: doc_type must be main or si")
        doc_id = str(row.get("doc_id") or row.get("document_id") or f"DOC-{pdf_hash[:16]}")
        if doc_id in seen: raise ValueError(f"duplicate doc_id in manifest: {doc_id}")
        seen.add(doc_id)
        sources.append({"doc_id": doc_id, "paper_id": paper_id, "doc_type": doc_type, "doi": row.get("doi"), "title": row.get("title"), "pdf_path": str(pdf)})
    if not sources: raise ValueError("manifest is empty")
    return sources
def _yield_span(text: str) -> str | None:
    m = re.search(r"(?:[<>≤≥]\s*)?\d+(?:\.\d+)?\s*%\s*(?:[–—~-]\s*\d+(?:\.\d+)?\s*%)?", text)
    return compact_ws(m.group(0)) if m else None
def _condition_guess(text: str) -> dict[str, Any]:
    from .conditions import parse_conditions       # P2-1: one shared parser + solvent table
    return parse_conditions(text)
def heuristic_provider(docs: list[dict[str, Any]], tier: int) -> list[dict[str, Any]]:
    """Small deterministic fallback; semantic extraction can supply --draft-file or a provider."""
    drafts: list[dict[str, Any]] = []; limit = 2 if tier == 1 else 5
    keyword = re.compile(r"cyclo(?:addition|additive)|cycli[sz]ation|nitrone|nitrile oxide", re.I)
    for doc in docs:
        if doc.get("doc_type") != "main": continue
        for page in cache.load_layout(doc["parse_dir"]).get("pages", []):
            for bi, block in enumerate(page.get("blocks", [])):
                text = compact_ws(block.get("text", ""))
                if len(text) < 35 or not keyword.search(text): continue
                raw = _yield_span(text)
                if not raw: continue
                drafts.append({"paper_id": doc["paper_id"], "entry_label": f"auto {doc['doc_id']} p{page['page']} b{bi}",
                    "tier": tier, "reaction_role": "candidate", "reaction_title": text[:100], "series_key": f"auto-{doc['doc_id']}",
                    "doc_id": doc["doc_id"], "yield_raw": raw, "yield_type": None, "yield_scope": None,
                    "conditions": _condition_guess(text), "selectivity": {}, "structure": {},
                    "series": {"substrate_general": None, "general_conditions": None, "general_procedure_text": None,
                               "source_locator": f"block {bi}", "inheritance": []},
                    "evidence": [{"doc_id": doc["doc_id"], "quote": text[:1800], "evidence_type": "text", "field_path": "yield_raw"}]})
                if len(drafts) >= limit: return drafts
    return drafts
def _valid_extraction_cache(path: Path, key: str) -> list[dict[str, Any]] | None:
    try:
        obj = read_json(path)
        if obj.get("complete") is not True or obj.get("extraction_key") != key: return None
        drafts = obj.get("drafts"); return drafts if isinstance(drafts, list) and sha256_json(drafts) == obj.get("drafts_sha256") else None
    except Exception: return None
def extraction_key(doc_infos: list[dict[str, Any]], scope: str, prompt_version: str, model_config: dict[str, Any]) -> str:
    snapshot = sorted(({"doc_id": d["doc_id"], "content_sha256": d["content_sha256"], "layout_sha256": d["layout_sha256"]} for d in doc_infos), key=lambda x: x["doc_id"])
    # Stage 2: a switched MolParser checkpoint must never hit an OCSR-derived
    # extraction cache produced by another provider/version/digest.  The vision
    # fingerprint joins every extraction key (including caller-supplied configs).
    try:
        from . import vision_molparser as vision
        effective_model_config = vision.augment_extraction_model_config(model_config)
    except Exception:
        effective_model_config = dict(model_config)
    return sha256_json({"parsed_content_hashes": snapshot, "scope": scope, "prompt_version": prompt_version, "model_config": effective_model_config})
def _reaction_id(paper_id: str, series_key: str, entry_label: str) -> str:
    return "RXN-" + format(int(sha256_text(f"{paper_id}|{series_key}|{entry_label}")[:8], 16) % 1_000_000, "06d")
def _series_id(paper_id: str, series_key: str) -> str:
    return "SER-" + format(int(sha256_text(f"{paper_id}|series|{series_key}")[:8], 16) % 1_000_000, "06d")
def _locate_evidence(draft: dict[str, Any], docs: list[dict[str, Any]], reaction_id: str, data_dir: Path, timestamp: str) -> tuple[list[dict[str, Any]], list[str]]:
    by_id = {d["doc_id"]: d for d in docs}; by_role = {d["doc_type"]: d for d in docs}; out: list[dict[str, Any]] = []; flags: list[str] = []
    for entry in draft.get("evidence") or []:
        quote = str(entry.get("quote") or "").strip()
        if not quote: flags.append("EVIDENCE_EMPTY_QUOTE"); continue
        ref = entry.get("doc_id") or entry.get("doc") or "main"
        doc = by_id.get(str(ref)) or by_role.get("si" if str(ref).lower() == "si" else "main")
        if doc is None: flags.append("EVIDENCE_DOCUMENT_MISSING"); continue
        layout = cache.load_layout(doc["parse_dir"]); page_hint = entry.get("page")
        located = cache.locate_quote(layout, quote, int(page_hint) if page_hint is not None else None)
        if located is None:
            # Keep an explicit, unfinished quote visible by anchoring on the first matching block opening.
            normalized = compact_ws(quote); found = None
            for page in layout.get("pages", []):
                for block in page.get("blocks", []):
                    opening = compact_ws(block.get("text", ""))[:80]
                    if opening and opening in normalized: found = {"physical_page": page["page"], "bbox": block["bbox"], "source_text": block["text"]}; break
                if found: break
            if found: located = found; flags.append("EVIDENCE_PARTIAL_QUOTE"); quote = found["source_text"]
            else: flags.append("EVIDENCE_UNVERIFIED"); continue
        evidence_type = str(entry.get("evidence_type") or "text"); field_path = str(entry.get("field_path") or "")
        quote_hash = sha256_text(quote); crop_rel = None
        if entry.get("crop", True):
            crop_rel = f"assets/crops/{reaction_id}/{doc['doc_id']}-p{located['physical_page']}-{quote_hash[:8]}.png"
            crop_abs = data_dir / crop_rel
            if not crop_abs.is_file():
                page_obj = next((p for p in layout.get("pages", []) if p.get("page") == located["physical_page"]), {})
                width, height = page_obj.get("width"), page_obj.get("height")
                try:
                    if not width or not height: raise ValueError("page size unavailable")
                    box = located["bbox"]
                    norm = [max(0.0, box[0] / width), max(0.0, box[1] / height), min(width, box[2]) / width, min(height, box[3]) / height]
                    legacy.write_pdf_crop(Path(doc["pdf_path"]), located["physical_page"], norm, crop_abs)
                except Exception:
                    cache.crop_region(Path(doc["pdf_path"]), located["physical_page"], located["bbox"], crop_abs)
        out.append({"reaction_id": reaction_id, "doc_id": doc["doc_id"], "physical_page": located["physical_page"], "bbox": located["bbox"],
                    "evidence_type": evidence_type, "source_text": quote, "crop_path": crop_rel, "field_path": field_path,
                    "quote_hash": quote_hash, "created_at": timestamp})
    return out, flags
def _insert_evidence(conn, ev: dict[str, Any]) -> None:
    conn.execute("INSERT OR IGNORE INTO evidence(reaction_id,doc_id,physical_page,bbox,evidence_type,source_text,crop_path,field_path,quote_hash,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (ev["reaction_id"], ev["doc_id"], ev["physical_page"], json.dumps(ev["bbox"]), ev["evidence_type"], ev["source_text"],
         ev["crop_path"], ev["field_path"], ev["quote_hash"], ev["created_at"]))
def _materialize_payload(draft: dict[str, Any], paper_id: str, tier: int, extraction_key_value: str, timestamp: str) -> dict[str, Any]:
    cond = dict(draft.get("conditions") or {}); sel = dict(draft.get("selectivity") or {})
    y = validate.standardize_yield(draft.get("yield_raw"), draft.get("yield_type"), draft.get("yield_scope"))
    # P1-3: keep the validator's structure flags too (they used to be dropped here).
    structure, s_flags, _status = validate.validate_structure(draft.get("structure") or {}); flags = set(draft.get("flags") or []); flags.update(s_flags or []); flags.update(y.get("warnings") or [])
    if draft.get("tier", tier) == 2 and not draft.get("series_key"): flags.add("SERIES_INHERITANCE_UNSTATED")
    payload: dict[str, Any] = {"schema": "chemex.reaction.v1.1", "paper_id": paper_id, "entry_label": draft.get("entry_label"), "tier": int(draft.get("tier", tier)), "reaction_role": draft.get("reaction_role"), "reaction_title": draft.get("reaction_title"), "series_key": draft.get("series_key"), "yield_raw": y["yield_raw"], "yield_value": y["yield_value"], "yield_type": y["yield_type"], "yield_scope": y["yield_scope"], "yield_lower": y["yield_lower"], "yield_upper": y["yield_upper"], "outcome": y["outcome"], "conditions": cond, "selectivity": sel, "structure": structure, "notes": draft.get("notes"), "extraction_key": extraction_key_value}
    payload["solvent"] = cond.get("solvent"); payload["temperature_c"] = cond.get("temperature_c"); payload["time_h"] = cond.get("time_h")
    payload["dr"] = sel.get("dr"); payload["ee"] = sel.get("ee")
    for key in ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "author_ring_description", "ring_assignment"):
        payload[key] = structure.get(key)
    payload["_yield_warnings"] = y.get("warnings") or []
    return {"payload": payload, "structure": structure, "yield": y, "flags": flags}
def _upsert_document(conn, doc: dict[str, Any], meta: dict[str, Any], pdf: Path, project_root: Path) -> None:
    conn.execute("""INSERT INTO documents(doc_id,paper_id,doi,title,doc_type,source_path,document_sha256,parse_key,
               parse_status,parser_version,error,parsed_at,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(doc_id) DO UPDATE SET paper_id=excluded.paper_id,doi=excluded.doi,title=excluded.title,doc_type=excluded.doc_type,
          source_path=excluded.source_path,document_sha256=excluded.document_sha256,parse_key=excluded.parse_key,
          parse_status=excluded.parse_status,parser_version=excluded.parser_version,error=excluded.error,parsed_at=excluded.parsed_at""",
        (doc["doc_id"], doc["paper_id"], doc.get("doi"), doc.get("title"), doc["doc_type"], relpath(pdf, project_root), meta["document_sha256"],
         meta["parse_key"], "complete", meta["parser_version"], None, meta.get("created_at") or now_iso(), doc["created_at"]))
def _load_draft_file(path: str | Path, paper_id: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    p = Path(path).resolve(); obj = read_json(p); digest = sha256_file(p)
    if isinstance(obj, list): rows = obj
    elif isinstance(obj, dict) and isinstance(obj.get("papers"), dict): rows = obj["papers"].get(paper_id, [])
    elif isinstance(obj, dict) and isinstance(obj.get("drafts"), list): rows = obj["drafts"]
    else: raise ValueError(f"unsupported draft file shape: {p}")
    rows = [r for r in rows if not r.get("paper_id") or str(r.get("paper_id")) == paper_id]
    return rows, {"provider": "curated-json", "sha256": digest, "path": str(p.name)}
def extract_sources(sources: list[dict[str, Any]], data_dir: str | Path, *, tier: int = 1, scope: str | None = None,
                    prompt_version: str = PROMPT_VERSION, draft_file: str | Path | None = None,
                    draft_provider: DraftProvider | None = None, model_config: dict[str, Any] | None = None, parser=None) -> dict[str, Any]:
    """Shared chain for --pdf-dir and --manifest. No command-specific copies."""
    if tier not in {1, 2}: raise ValueError("tier must be 1 or 2")
    data_dir = Path(data_dir).resolve(); project_root = data_dir.parent; conn = store.connect(data_dir); started = time.perf_counter()
    report: dict[str, Any] = {"documents": [], "papers": [], "parser_invocations": 0, "parser_cache_hits": 0, "cache_recovered": 0, "extraction_invocations": 0, "extraction_cache_hits": 0, "extraction_cache_corrupt": 0, "ingested": 0, "skipped_human": 0, "evidence_rows": 0, "warnings": []}
    parsed: dict[str, dict[str, Any]] = {}
    try:
        for source in sources:
            pdf = Path(source["pdf_path"]).resolve(); t0 = time.perf_counter(); doc_parser, parser_version, config_hash = _resolve_parser(parser, source, conn, data_dir)
            meta = cache.parse_document(pdf, data_dir, parser=doc_parser, parser_version=parser_version, config_hash=config_hash, conn=conn)
            parsed[source["doc_id"]] = meta; from_cache = bool(meta.get("from_cache"))
            report["parser_cache_hits" if from_cache else "parser_invocations"] += 1
            if meta.get("cache_recovered"): report["cache_recovered"] += 1
            doc_rec = {"doc_id": source["doc_id"], "paper_id": source["paper_id"], "doi": source.get("doi"), "title": source.get("title"),
                       "doc_type": source["doc_type"], "created_at": now_iso()}
            _upsert_document(conn, doc_rec, meta, pdf, project_root)
            report["documents"].append({"doc_id": source["doc_id"], "paper_id": source["paper_id"], "doc_type": source["doc_type"], "from_cache": from_cache, "cache_source": meta.get("cache_source"), "cache_recovered": bool(meta.get("cache_recovered")), "corrupt_reason": meta.get("corrupt_reason") or None, "parse_key": meta["parse_key"], "document_sha256": meta["document_sha256"], "page_count": meta.get("page_count"), "seconds": round(time.perf_counter() - t0, 4)})
        conn.commit()
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for source in sources: groups[source["paper_id"]].append(source)
        for paper_id, paper_sources in groups.items():
            paper_start = time.perf_counter(); infos: list[dict[str, Any]] = []
            for source in paper_sources:
                meta = parsed[source["doc_id"]]; info = dict(source)
                info.update({"parse_dir": meta["parse_dir"], "content_sha256": meta["content_sha256"], "layout_sha256": meta["layout_sha256"], "parse_key": meta["parse_key"]}); infos.append(info)
            if draft_file is not None:
                if draft_provider is not None: raise ValueError("use either draft_file or draft_provider, not both")
                _, cfg = _load_draft_file(draft_file, paper_id); cfg_for_key = {k: v for k, v in cfg.items() if k != "path"}; cfg_for_key["paper_id"] = paper_id
            elif draft_provider is not None: cfg_for_key = model_config or {"provider": "custom-provider"}
            else: cfg_for_key = model_config or DEFAULT_MODEL_CONFIG
            scope_value = scope or f"tier-{tier}"; key = extraction_key(infos, scope_value, prompt_version, cfg_for_key)
            cache_file = data_dir / "drafts" / f"{key}.json"; extraction_cache_existed = cache_file.exists()
            drafts = _valid_extraction_cache(cache_file, key); cache_hit = drafts is not None
            if drafts is None:
                if extraction_cache_existed: report["extraction_cache_corrupt"] += 1
                if draft_file is not None: drafts, _ = _load_draft_file(draft_file, paper_id)
                elif draft_provider is not None: drafts = draft_provider(infos, tier)
                else: drafts = heuristic_provider(infos, tier)
                if not isinstance(drafts, list): raise TypeError("draft provider must return a list")
                report["extraction_invocations"] += 1
                write_json_atomic(cache_file, {"complete": True, "extraction_key": key, "scope": scope_value, "prompt_version": prompt_version,
                    "model_config": cfg_for_key, "drafts": drafts, "drafts_sha256": sha256_json(drafts)})
            else: report["extraction_cache_hits"] += 1
            extract_seconds = time.perf_counter() - paper_start; docs_for_evidence = store.get_documents(conn, paper_id)
            by_id = {d["doc_id"]: d for d in docs_for_evidence}
            for info in infos:
                if info["doc_id"] in by_id: by_id[info["doc_id"]].update({"parse_dir": info["parse_dir"], "pdf_path": info["pdf_path"]})
            for draft in drafts:
                timestamp = now_iso(); series_key = str(draft.get("series_key") or f"tier-{tier}-{paper_id}")
                entry_label = str(draft.get("entry_label") or draft.get("reaction_title") or "untitled")
                rid = str(draft.get("reaction_id") or _reaction_id(paper_id, series_key, entry_label)); srid = str(draft.get("series_id") or _series_id(paper_id, series_key))
                mat = _materialize_payload(draft, paper_id, tier, key, timestamp); payload, structure, y = mat["payload"], mat["structure"], mat["yield"]
                ev, ev_flags = _locate_evidence(draft, list(by_id.values()), rid, data_dir, timestamp); flags = sorted(set(mat["flags"]) | set(ev_flags)); payload["flags"] = flags
                existing = store.get_reaction(conn, rid)
                if existing and (existing["revision"] > 0 or existing.get("reviewed_payload") is not None): report["skipped_human"] += 1; continue
                doc_id = draft.get("doc_id")
                if doc_id not in by_id: doc_id = ev[0]["doc_id"] if ev else (docs_for_evidence[0]["doc_id"] if docs_for_evidence else None)
                store.ensure_series(conn, srid, paper_id, doc_id, {"series_key": series_key, **dict(draft.get("series") or {})}, timestamp)
                machine_text = canonical_json(payload)
                if existing is None:
                    conn.execute("INSERT INTO reactions(reaction_id,paper_id,series_id,doc_id,machine_payload,reviewed_payload,review_status,revision,outcome,yield_value,flags,structure_hash,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (rid, paper_id, srid, doc_id, machine_text, None, "draft", 0, y["outcome"], y["yield_value"], json.dumps(flags, ensure_ascii=False), structure.get("structure_hash"), timestamp))
                else:
                    conn.execute("UPDATE reactions SET paper_id=?,series_id=?,doc_id=?,machine_payload=?,outcome=?,yield_value=?,flags=?,structure_hash=?,updated_at=? WHERE reaction_id=? AND revision=0",
                        (paper_id, srid, doc_id, machine_text, y["outcome"], y["yield_value"], json.dumps(flags, ensure_ascii=False), structure.get("structure_hash"), timestamp, rid))
                    conn.execute("DELETE FROM evidence WHERE reaction_id=?", (rid,))
                for item in ev: _insert_evidence(conn, item)
                report["evidence_rows"] += len(ev); report["ingested"] += 1
            conn.commit(); total_seconds = time.perf_counter() - paper_start
            report["papers"].append({"paper_id": paper_id, "extraction_key": key, "extraction_cache_hit": cache_hit, "drafts": len(drafts), "document_ids": [i["doc_id"] for i in infos], "extract_seconds": round(extract_seconds, 4), "ingest_seconds": round(total_seconds - extract_seconds, 4), "seconds": round(total_seconds, 4)})
    finally: conn.close()
    report["elapsed_seconds"] = round(time.perf_counter() - started, 4)
    report["timings"] = {"parse_seconds": round(sum(d["seconds"] for d in report["documents"]), 4), "extract_seconds": round(sum(p["extract_seconds"] for p in report["papers"]), 4), "ingest_seconds": round(sum(p["ingest_seconds"] for p in report["papers"]), 4), "total_seconds": report["elapsed_seconds"]}
    report["data_dir"] = str(data_dir); return report
def run_extract(*, data_dir: str | Path, pdf_dir: str | Path | None = None, manifest: str | Path | None = None,
                tier: int = 1, scope: str | None = None, prompt_version: str = PROMPT_VERSION, draft_file: str | Path | None = None,
                model_config: dict[str, Any] | None = None, parser=None, extractor: str = "heuristic") -> dict[str, Any]:
    if (pdf_dir is None) == (manifest is None): raise ValueError("provide exactly one of pdf_dir or manifest")
    sources = documents_from_manifest(manifest) if manifest is not None else documents_from_pdf_dir(pdf_dir)
    provider = None
    if draft_file is None and extractor == "legacy-auto":
        from .auto_extract import auto_provider
        provider = auto_provider; model_config = model_config or {"provider": "legacy-auto-v4"}
    elif extractor not in {"heuristic", "legacy-auto"}:
        raise ValueError("extractor must be heuristic or legacy-auto")
    return extract_sources(sources, data_dir, tier=tier, scope=scope, prompt_version=prompt_version, draft_file=draft_file,
                           draft_provider=provider, model_config=model_config, parser=parser)
