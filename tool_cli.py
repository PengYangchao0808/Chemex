"""Stateless deterministic ChemEx CLI tools for DSH skill orchestration (one JSON object on stdout)."""
from __future__ import annotations
import argparse, hashlib, json, math, os, re, sqlite3
from collections import Counter
from pathlib import Path
from typing import Any
from rdkit import Chem
from rdkit.Chem import Descriptors, rdMolDescriptors
from . import cache, candidates, hrms
from . import vision_molparser as vm
from .parsers import docling_adapter as da, scheme_filter as sf
from .util import sha256_file
ROOT = Path(__file__).resolve().parent.parent
PROD_DB = ROOT / "02_reactions" / "chemex.sqlite3"
SCRATCH = ROOT / "_scratch" / "chemex_v2_p3_slim"
DEFAULT_CACHE_DIR = SCRATCH / "cache"; DEFAULT_CACHE_DB = SCRATCH / "tool_cache.sqlite3"
class CliError(Exception):
    def __init__(self, code, message, extra=None):
        super().__init__(message); self.code = code; self.extra = extra or {}
class _Parser(argparse.ArgumentParser):
    def error(self, message): raise CliError("BAD_ARGS", message)
def _emit(payload): print(json.dumps(payload, ensure_ascii=True))
def _cache_db(value): return Path(value).resolve() if value else DEFAULT_CACHE_DB
def _in_prod_tree(path):
    try: Path(path).resolve().relative_to(PROD_DB.parent.resolve()); return True
    except ValueError: return False
def _sha_text(value): return hashlib.sha256(value.encode("utf-8")).hexdigest()
# 1. inspect-pdf: shared Docling cache + scheme_filter + SI text availability
def _load_assets(pdf, cache_dir, doc_type):
    if not pdf.is_file(): raise CliError("PDF_NOT_FOUND", f"PDF not found: {pdf}")
    parser = da.make_docling_parser(doc_id=pdf.stem, paper_id=pdf.stem.split("-")[0], doc_type=doc_type)
    try: meta = cache.parse_document(pdf, cache_dir.resolve(), parser=parser, parser_version=da.DOCLING_PARSER_VERSION, config_hash=da.DOCLING_PARSER_CONFIG_HASH)
    except Exception as exc: raise CliError("PDF_PARSE_FAILED", f"{type(exc).__name__}: {exc}")
    path = Path(meta["parse_dir"]) / "document_assets.json"
    if not path.is_file(): raise CliError("ASSETS_MISSING", str(path))
    assets = json.loads(path.read_text(encoding="utf-8"))
    if assets.get("doc_type") and str(assets.get("doc_type")).lower() != doc_type: raise CliError("CACHE_DOC_TYPE_MISMATCH", f"cached assets doc_type={assets.get('doc_type')!r}, expected {doc_type}")
    return meta, assets
def _si_summary(si_pdf, cache_dir):
    if not si_pdf: return {"provided": False, "page_count": 0, "block_count": 0, "text_block_count": 0, "image_only": False}
    meta, assets = _load_assets(Path(si_pdf).resolve(), cache_dir, "si"); blocks = assets.get("blocks") or []
    valid = [b for b in blocks if len(str(b.get("text") or "").strip()) >= 80 and "Downloaded from" not in str(b.get("text") or "")]
    return {"provided": True, "doc_id": assets.get("doc_id"), "page_count": int(assets.get("page_count") or meta.get("page_count") or 0), "block_count": len(blocks), "text_block_count": len(valid), "image_only": not valid}
def _cmd_inspect(args):
    cache_dir = Path(args.cache_dir).resolve() if args.cache_dir else DEFAULT_CACHE_DIR
    if _in_prod_tree(cache_dir): raise CliError("PRODUCTION_DIR_FORBIDDEN", f"cache-dir must not be under production data root: {PROD_DB.parent}")
    meta, assets = _load_assets(Path(args.pdf).resolve(), cache_dir, "main"); filt = sf.filter_scheme_candidates(assets)
    kept = {c.get("scheme_id") for c in filt.get("candidates", [])}
    tables = [{"table_id": t.get("table_id"), "page": t.get("page"), "bbox": t.get("bbox_pdf_points") or t.get("bbox"), "caption": t.get("caption") or "", "num_rows": int(t.get("num_rows") or len(t.get("grid") or [])), "has_cells": bool(t.get("cells"))} for t in assets.get("tables", [])]
    schemes = [{"scheme_id": s.get("scheme_id"), "page": s.get("page"), "bbox": s.get("bbox_pdf_points") or s.get("bbox_norm"), "caption": s.get("caption") or "", "kept": s.get("scheme_id") in kept} for s in assets.get("schemes", [])]
    headings = [{"title": s.get("title"), "page": s.get("page"), "type": s.get("type"), "level": s.get("level")} for s in assets.get("sections", []) if str(s.get("title") or "").strip()]
    blocks = assets.get("blocks") or []; pages_meta = {int(p["page"]): p for p in assets.get("pages", []) if p.get("page") is not None}
    page_nos = sorted(set(pages_meta) | {int(b["page"]) for b in blocks if b.get("page") is not None})
    page_dir = SCRATCH / "pages" / str(meta.get("document_sha256") or sha256_file(Path(args.pdf).resolve())); page_dir.mkdir(parents=True, exist_ok=True)
    pages = []
    for pno in page_nos:
        text = "\n\n".join(str(b.get("text") or "") for b in blocks if int(b.get("page") or 0) == pno)
        target = page_dir / f"page-{pno:03d}.txt"; target.write_text(text, encoding="utf-8")
        pages.append({"page": pno, "block_count": sum(1 for b in blocks if int(b.get("page") or 0) == pno), "chars": len(text), "text_path": str(target)})
    return {"pdf_sha256": meta.get("document_sha256") or assets.get("pdf_sha256"), "doc_id": assets.get("doc_id"), "paper_id": assets.get("paper_id"), "doc_type": assets.get("doc_type") or "main", "page_count": int(assets.get("page_count") or meta.get("page_count") or 0), "headings": headings, "tables": tables, "schemes": schemes, "blocks_summary": {"block_count": len(blocks), "pages": pages}, "si_summary": _si_summary(args.si_pdf, cache_dir), "cache_hit": bool(meta.get("from_cache")), "parse_dir": meta.get("parse_dir")}

# 2. render-crop: cache.crop_region wrapper; no bbox renders the whole page
def _cmd_render(args):
    import pymupdf
    from PIL import Image
    pdf = Path(args.pdf).resolve()
    if not pdf.is_file(): raise CliError("PDF_NOT_FOUND", f"PDF not found: {pdf}")
    if args.page < 1: raise CliError("BAD_PAGE", "page must be >= 1")
    if args.zoom <= 0: raise CliError("BAD_ARGS", "zoom must be > 0")
    bbox = None
    if args.bbox:
        try: bbox = [float(x) for x in args.bbox.split(",")]
        except ValueError: raise CliError("BAD_BBOX", "bbox must be four comma-separated numbers")
        if len(bbox) != 4 or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]: raise CliError("BAD_BBOX", f"invalid bbox: {args.bbox}")
    try:
        doc = pymupdf.open(str(pdf))
        try:
            if args.page > doc.page_count: raise CliError("BAD_PAGE", f"page {args.page} > {doc.page_count}")
            if bbox is None:
                page = doc[args.page - 1]; bbox = [0.0, 0.0, float(page.rect.width), float(page.rect.height)]
        finally: doc.close()
    except CliError: raise
    except Exception as exc: raise CliError("PDF_OPEN_FAILED", f"{type(exc).__name__}: {exc}")
    out = Path(args.out).resolve()
    try:
        if out.exists(): out.unlink()
        path = cache.crop_region(pdf, args.page, bbox, out, zoom=args.zoom)
    except Exception as exc: raise CliError("CROP_FAILED", f"{type(exc).__name__}: {exc}")
    with Image.open(path) as img: width, height = img.size
    return {"crop_path": str(Path(path).resolve()), "width": int(width), "height": int(height), "sha256": sha256_file(path), "page": args.page, "bbox": bbox, "zoom": args.zoom}
# 3. ocsr: in-process MolParser, content-addressed by crop_sha + weights_digest
def _norm_objects(objects):
    out = []
    for o in objects or []:
        abbr = o.get("abbreviations")
        if abbr is None: abbr = o.get("groups") or []
        if isinstance(abbr, str): abbr = [abbr] if abbr else []
        out.append({"smiles": o.get("smiles") or "", "esmiles": o.get("esmiles") or "", "abbreviations": abbr, "bbox": o.get("bbox"), "confidence": o.get("confidence")})
    return out
def _cmd_ocsr(args):
    from .agent.tools import ToolCache
    path = Path(args.image).resolve()
    if not path.is_file(): raise CliError("IMAGE_NOT_FOUND", f"image not found: {path}")
    status = vm.provider_status(); crop_sha = sha256_file(path); weights = status.get("weights_digest")
    key = _sha_text(json.dumps({"crop_sha": crop_sha, "weights_digest": weights}, sort_keys=True, separators=(",", ":")))
    store = ToolCache(_cache_db(args.cache_db))
    try:
        cached = store.get_json("ocsr", key)
        if cached is not None: cached["cache_hit"] = True; return cached
        if not status.get("available"): raise CliError("OCSR_UNAVAILABLE", str(status.get("reason") or "MolParser unavailable"))
        try: env = vm.recognize_scheme({"image_path": str(path), "page": None}, {"doc_dir": str(path.parent), "pages": []})
        except vm.VisionUnavailable as exc: raise CliError("OCSR_UNAVAILABLE", str(exc))
        except Exception as exc: raise CliError("OCSR_FAILED", f"{type(exc).__name__}: {exc}")
        result = {"objects": _norm_objects(env.get("objects")), "crop_sha256": crop_sha, "weights_digest": weights, "model_version": status.get("model_version"), "warnings": env.get("warnings") or []}
        store.put_json("ocsr", key, result); return {**result, "cache_hit": False}
    finally: store.close()
# 4. verify-chem: deterministic abbreviation/dummy expansion + optional atom difference
def _abbrev_defs(specs):
    out = []
    for spec in specs or []:
        if "=" not in spec: raise CliError("BAD_ABBREV", f"expected NAME=*FRAGMENT: {spec}")
        name, frag = spec.split("=", 1); fm = Chem.MolFromSmiles(frag.strip()); ds = [a.GetIdx() for a in fm.GetAtoms() if a.GetAtomicNum() == 0] if fm is not None else []
        if not name.strip() or len(ds) != 1: raise CliError("BAD_ABBREV", f"invalid abbreviation (need NAME=*FRAGMENT with one dummy): {spec}")
        out.append((name.strip(), fm, ds[0]))
    return out

def _attach_fragment(mol, dummy_idx, frag, frag_dummy):
    rw = Chem.RWMol(mol); bonds = list(rw.GetAtomWithIdx(dummy_idx).GetBonds())
    if len(bonds) != 1: raise CliError("UNSUPPORTED_DUMMY", f"dummy atom {dummy_idx} must have exactly one bond")
    bond = bonds[0]; anchor = bond.GetOtherAtomIdx(dummy_idx); order = bond.GetBondType(); fmap = {}
    for a in frag.GetAtoms():
        if a.GetIdx() != frag_dummy: fmap[a.GetIdx()] = rw.AddAtom(Chem.Atom(a))
    for b in frag.GetBonds():
        i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
        if i in fmap and j in fmap: rw.AddBond(fmap[i], fmap[j], b.GetBondType())
    fb = list(frag.GetAtomWithIdx(frag_dummy).GetBonds())
    if len(fb) != 1: raise CliError("BAD_ABBREV", "fragment dummy must have exactly one bond")
    rw.AddBond(anchor, fmap[fb[0].GetOtherAtomIdx(frag_dummy)], order); rw.RemoveAtom(dummy_idx)
    return rw.GetMol()
def _expand_abbrev(raw, defs):
    work = raw
    for i, (name, _, _) in enumerate(defs):
        pat = re.compile(r"\[" + re.escape(name) + r"\]|(?<![A-Za-z])" + re.escape(name) + r"(?![a-z])")
        work = pat.sub(f"[*:{i + 1}]", work)
    mol = Chem.MolFromSmiles(work)
    if mol is None: raise CliError("INVALID_SMILES", f"RDKit rejected SMILES: {raw}", {"valid": False})
    ds = [a for a in mol.GetAtoms() if a.GetAtomicNum() == 0]
    if not ds or not defs: return mol, 0
    jobs = []; plain = [a.GetIdx() for a in ds if a.GetAtomMapNum() == 0]
    for a in ds:
        if a.GetAtomMapNum():
            k = a.GetAtomMapNum() - 1
            if k < 0 or k >= len(defs): raise CliError("UNKNOWN_ABBREV", f"unknown abbreviation map :{k + 1}")
            jobs.append((a.GetIdx(), defs[k][1], defs[k][2]))
    if plain:
        if len(defs) == 1: jobs += [(i, defs[0][1], defs[0][2]) for i in plain]
        elif len(plain) == len(defs): jobs += [(i, defs[j][1], defs[j][2]) for j, i in enumerate(plain)]
        else: raise CliError("AMBIGUOUS_ABBREV", f"{len(plain)} dummy atoms vs {len(defs)} abbreviation definitions; use [*:N] or one --abbrev")
    for idx, fm, fd in sorted(jobs, reverse=True): mol = _attach_fragment(mol, idx, fm, fd)
    try: Chem.SanitizeMol(mol)
    except Exception as exc: raise CliError("SANITIZE_FAILED", f"expanded molecule failed RDKit sanitization: {exc}", {"valid": False})
    return mol, len(jobs)
def _atom_diff(mol, reactants):
    pc = Counter(a.GetSymbol() for a in Chem.AddHs(mol).GetAtoms()); rc = Counter()
    for m in reactants: rc.update(a.GetSymbol() for a in Chem.AddHs(m).GetAtoms())
    return {el: int(pc.get(el, 0) - rc.get(el, 0)) for el in sorted(set(pc) | set(rc)) if pc.get(el, 0) != rc.get(el, 0)}
def _cmd_verify(args):
    defs = _abbrev_defs(args.abbrev); mol, applied = _expand_abbrev(args.smiles, defs); has_dummy = any(a.GetAtomicNum() == 0 for a in mol.GetAtoms())
    try:
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
        formula = None if has_dummy else rdMolDescriptors.CalcMolFormula(mol); exact_mass = None if has_dummy else round(float(Descriptors.ExactMolWt(mol)), 6)
    except Exception as exc: raise CliError("CHEM_FAILED", f"{type(exc).__name__}: {exc}")
    out = {"valid": True, "canonical_smiles": canonical, "formula": formula, "exact_mass": exact_mass, "has_dummy": has_dummy, "abbreviations_applied": applied, "reactant_check": {"provided": False}}
    if args.reactants is not None:
        parts = [s.strip() for s in args.reactants.split(".") if s.strip()]
        if not parts: raise CliError("INVALID_SMILES", "empty --reactants", {"valid": False})
        rmols = []
        for s in parts: m, _ = _expand_abbrev(s, defs); rmols.append(m)
        diff = _atom_diff(mol, rmols); out.update({"atom_diff": diff, "atoms_balanced": not diff, "reactant_check": {"provided": True, "balanced": not diff, "atom_diff": diff, "reactant_smiles": parts}})
    return out

# 5. opsin: reuse existing single-name cached, timeout-bounded helper
def _cmd_opsin(args):
    from .agent import tools as agent_tools
    res = agent_tools.opsin_single_cached(args.name, cache_path=_cache_db(args.cache_db), timeout_s=args.timeout)
    status = str(res.get("status") or "")
    if status == "UNPARSED": status = "NOT_FOUND"
    if status in {"UNAVAILABLE", "ERROR", "LIMIT"}: raise CliError("OPSIN_" + status, str(res.get("error") or status))
    out = {"status": status, "smiles": res.get("canonical_smiles") or res.get("smiles"), "formula": res.get("formula"), "cache_hit": bool(res.get("cached")), "name": args.name}
    if res.get("error"): out["message"] = str(res.get("error"))
    return out

# 6. check-hrms: theoretical m/z + mass/ppm + optional reported-formula conflict
def _cmd_hrms(args):
    if not math.isfinite(args.observed_mz) or args.observed_mz <= 0: raise CliError("BAD_MZ", "observed-mz must be a positive finite number")
    if not math.isfinite(args.ppm_tol) or args.ppm_tol <= 0: raise CliError("BAD_ARGS", "ppm-tol must be > 0")
    try: info = hrms.formula_and_exact_mass(args.smiles)
    except ValueError as exc: raise CliError("INVALID_SMILES", str(exc), {"valid": False})
    adduct = hrms.parse_adduct(args.adduct)
    if not adduct or not adduct.get("adduct_known") or adduct.get("adduct_formula_shift") is None: raise CliError("INVALID_ADDUCT", f"unsupported adduct: {args.adduct}")
    counts = Counter(info["atom_counts"])
    for el, n in adduct["adduct_formula_shift"].items(): counts[el] += int(n)
    if any(n < 0 for n in counts.values()): raise CliError("ADDUCT_NOT_APPLICABLE", f"adduct {args.adduct} removes atoms not in neutral formula")
    counts = {el: int(n) for el, n in counts.items() if n}; calc_formula = hrms._hill_formula(counts); z = abs(int(adduct.get("adduct_charge") or 1)) or 1
    calc_mz = (float(info["neutral_exact_mass"]) + float(adduct.get("adduct_mass_shift") or 0.0)) / z
    delta_da = args.observed_mz - calc_mz; delta_ppm = delta_da / calc_mz * 1e6; mass_match = abs(delta_ppm) <= args.ppm_tol; formula_match = None; formula_relation = None
    if args.observed_formula:
        obs = hrms.parse_formula(args.observed_formula)
        if obs is None: raise CliError("INVALID_FORMULA", f"cannot parse --observed-formula: {args.observed_formula}")
        if obs == counts: formula_match, formula_relation = True, "ion"
        elif obs == info["atom_counts"]: formula_match, formula_relation = True, "neutral"
        else: formula_match, formula_relation = False, "mismatch"
    status = "MATCH" if mass_match and formula_match is not False else "MISMATCH"
    return {"status": status, "calc_formula": calc_formula, "calc_mz": round(calc_mz, 6), "delta_da": round(delta_da, 6), "delta_ppm": round(delta_ppm, 3), "observed_mz": args.observed_mz, "observed_formula": args.observed_formula, "formula_match": formula_match, "formula_relation": formula_relation, "mass_match": mass_match, "ppm_tol": args.ppm_tol, "adduct": args.adduct, "neutral_formula": info["neutral_formula"], "neutral_exact_mass": info["neutral_exact_mass"]}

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
def _cmd_save(args):
    db = _isolated_db(args.db); src = Path(args.input).resolve()
    if not src.is_file(): raise CliError("INPUT_NOT_FOUND", f"input not found: {src}")
    try: data = json.loads(src.read_text(encoding="utf-8"))
    except Exception as exc: raise CliError("INVALID_INPUT_JSON", f"{type(exc).__name__}: {exc}")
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
    record = {"candidate_id": data.get("candidate_id") or None, "reaction_id": reaction_id, "paper_id": data.get("paper_id"), "doc_id": data.get("doc_id") or ev0.get("doc_id"), "page": data.get("page") if data.get("page") is not None else ev0.get("page"), "bbox_norm": data.get("bbox_norm"), "bbox_points": data.get("bbox_points"), "crop_path": data.get("crop_path"), "provider": data.get("provider") or "dsh-skill", "model_version": data.get("model_version"), "input_sha256": data.get("input_sha256"), "objects": objects, "reaction_smiles": reaction_smiles, "mapping": mapping, "hrms_status": hm_txt, "confidence": data.get("confidence"), "status": status, "warnings": warnings}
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
def _build_parser():
    p = _Parser(prog="python -m chemex.tool_cli", description="Stateless deterministic ChemEx tools; each command prints one JSON object.")
    sp = p.add_subparsers(dest="command", required=True, parser_class=_Parser)
    s = sp.add_parser("inspect-pdf"); s.add_argument("--pdf", required=True); s.add_argument("--si-pdf"); s.add_argument("--cache-dir"); s.set_defaults(func=_cmd_inspect)
    s = sp.add_parser("render-crop"); s.add_argument("--pdf", required=True); s.add_argument("--page", type=int, required=True); s.add_argument("--bbox"); s.add_argument("--zoom", type=float, default=2.5); s.add_argument("--out", required=True); s.set_defaults(func=_cmd_render)
    s = sp.add_parser("ocsr"); s.add_argument("--image", required=True); s.add_argument("--cache-db"); s.set_defaults(func=_cmd_ocsr)
    s = sp.add_parser("verify-chem"); s.add_argument("--smiles", required=True); s.add_argument("--abbrev", action="append", default=[]); s.add_argument("--reactants"); s.set_defaults(func=_cmd_verify)
    s = sp.add_parser("opsin"); s.add_argument("--name", required=True); s.add_argument("--timeout", type=float, default=5.0); s.add_argument("--cache-db"); s.set_defaults(func=_cmd_opsin)
    s = sp.add_parser("check-hrms"); s.add_argument("--smiles", required=True); s.add_argument("--observed-mz", type=float, required=True); s.add_argument("--adduct", default="[M+H]+"); s.add_argument("--observed-formula"); s.add_argument("--ppm-tol", type=float, default=5.0); s.set_defaults(func=_cmd_hrms)
    s = sp.add_parser("save-candidate"); s.add_argument("--db", required=True); s.add_argument("--input", required=True); s.set_defaults(func=_cmd_save)
    return p

def main(argv=None):
    try:
        args = _build_parser().parse_args(argv); _emit(args.func(args)); return 0
    except CliError as exc:
        _emit({"error_code": exc.code, "message": str(exc), **exc.extra}); return 1
    except Exception as exc:
        _emit({"error_code": type(exc).__name__.upper(), "message": str(exc)}); return 1

if __name__ == "__main__":
    raise SystemExit(main())
