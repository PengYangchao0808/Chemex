"""Stateless deterministic ChemEx CLI tools for DSH skill orchestration (one JSON object on stdout)."""
from __future__ import annotations
import argparse, base64, hashlib, json, math, mimetypes, os, re, shutil, socket, sqlite3, subprocess, tempfile, threading, time, uuid
from collections import Counter
from pathlib import Path
from typing import Any
from rdkit import Chem
from rdkit.Chem import Descriptors, rdMolDescriptors
from . import cache, candidates, hrms, p6_tools, p6c_tools
from . import vision_molparser as vm
from .parsers import docling_adapter as da, scheme_filter as sf
from .util import sha256_file
ROOT = Path(__file__).resolve().parent.parent
PROD_DB = ROOT / "02_reactions" / "chemex.sqlite3"
SCRATCH = ROOT / "_scratch" / "chemex_v2_p3_slim"
DEFAULT_CACHE_DIR = SCRATCH / "cache"; DEFAULT_CACHE_DB = SCRATCH / "tool_cache.sqlite3"
DEFAULT_KETCHER_DIR = ROOT / "90_Assets" / "chemex" / "legacy_ketcher"
ELECTRON_MASS = 0.000548579909
class CliError(Exception):
    def __init__(self, code, message, extra=None):
        super().__init__(message); self.code = code; self.extra = extra or {}
class _Parser(argparse.ArgumentParser):
    def error(self, message): raise CliError("BAD_ARGS", message)
def _emit(payload): print(json.dumps(payload, ensure_ascii=True))
def _cache_db(value):
    path = Path(value).resolve() if value else DEFAULT_CACHE_DB
    if _in_prod_tree(path): raise CliError("PRODUCTION_DB_FORBIDDEN", f"refusing to use production database tree as cache: {PROD_DB.parent}", {"db": str(path)})
    return path
def _in_prod_tree(path):
    try: Path(path).resolve().relative_to(PROD_DB.parent.resolve()); return True
    except ValueError: return False
def _sha_text(value): return hashlib.sha256(value.encode("utf-8")).hexdigest()
def _load_batch(path):
    src = Path(path).resolve()
    if not src.is_file(): raise CliError("BATCH_NOT_FOUND", f"batch file not found: {src}")
    try: payload = json.loads(src.read_text(encoding="utf-8-sig"))
    except Exception as exc: raise CliError("INVALID_BATCH_JSON", f"{type(exc).__name__}: {exc}")
    items = payload.get("items") if isinstance(payload, dict) else payload
    if not isinstance(items, list): raise CliError("INVALID_BATCH_JSON", "batch must be a JSON array or {'items': [...]}")
    return items
def _item_id(item, index):
    if isinstance(item, dict):
        for key in ("id", "reaction_id", "name", "image", "out", "pdf"):
            if item.get(key) not in (None, ""): return item[key]
    return index
def _ok_result(index, item, data): return {"index": index, "id": _item_id(item, index), "ok": True, "data": data}
def _error_result(index, item, exc, code=None):
    if isinstance(exc, (CliError, p6_tools.P6ToolError)): code, message = exc.code, str(exc)
    else: code, message = code or type(exc).__name__.upper(), str(exc)
    return {"index": index, "id": _item_id(item, index), "ok": False, "error_code": code, "message": message}
def _batch_summary(results):
    succeeded = sum(1 for r in results if r["ok"])
    return {"batch": True, "total": len(results), "succeeded": succeeded, "failed": len(results) - succeeded, "results": results}
def _run_batch(items, fn):
    results = []
    for i, item in enumerate(items):
        try:
            if not isinstance(item, dict): raise CliError("INVALID_BATCH_ITEM", "batch item must be a JSON object")
            results.append(_ok_result(i, item, fn(i, item)))
        except Exception as exc: results.append(_error_result(i, item, exc))
    return _batch_summary(results)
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
def _render_bbox(raw):
    if raw is None: return None
    vals = None
    if isinstance(raw, str):
        try: vals = [float(x) for x in raw.split(",")]
        except ValueError: raise CliError("BAD_BBOX", "bbox must be four comma-separated numbers")
    elif isinstance(raw, (list, tuple)):
        try: vals = [float(x) for x in raw]
        except (TypeError, ValueError): raise CliError("BAD_BBOX", "bbox must be four numbers")
    if vals is None or len(vals) != 4 or not all(math.isfinite(v) for v in vals) or vals[2] <= vals[0] or vals[3] <= vals[1]:
        raise CliError("BAD_BBOX", f"invalid bbox: {raw}")
    return vals
def _render_zoom(raw):
    if isinstance(raw, bool): raise CliError("BAD_ARGS", "zoom must be > 0")
    try: zoom = float(raw)
    except (TypeError, ValueError): raise CliError("BAD_ARGS", "zoom must be > 0")
    if not math.isfinite(zoom) or zoom <= 0: raise CliError("BAD_ARGS", "zoom must be > 0")
    return zoom
def _render_page(raw):
    if isinstance(raw, bool): raise CliError("BAD_PAGE", "page must be a positive integer")
    try:
        page = int(raw)
        if isinstance(raw, float) and not raw.is_integer(): raise ValueError
    except (TypeError, ValueError): raise CliError("BAD_PAGE", "page must be a positive integer")
    if page < 1: raise CliError("BAD_PAGE", "page must be >= 1")
    return page
def _render_one(doc, page_no, bbox, zoom, out_spec):
    import pymupdf
    if not isinstance(out_spec, str) or not out_spec.strip(): raise CliError("BAD_ARGS", "out is required")
    if page_no > doc.page_count: raise CliError("BAD_PAGE", f"page {page_no} > {doc.page_count}")
    out = Path(out_spec).resolve()
    try:
        page = doc[page_no - 1]
        use = list(bbox) if bbox is not None else [0.0, 0.0, float(page.rect.width), float(page.rect.height)]
        rect = pymupdf.Rect(use); rect.x0 -= 5.0; rect.y0 -= 5.0; rect.x1 += 5.0; rect.y1 += 5.0; rect &= page.rect
        if rect.is_empty or rect.width <= 0 or rect.height <= 0: raise ValueError(f"empty crop bbox on page {page_no}: {use}")
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.exists(): out.unlink()
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), clip=rect, alpha=False)
        tmp = out.with_name(out.name + f".{uuid.uuid4().hex[:8]}.tmp.png")
        try: pix.save(str(tmp)); os.replace(tmp, out)
        finally: tmp.unlink(missing_ok=True)
        return {"crop_path": str(out), "width": int(pix.width), "height": int(pix.height), "sha256": sha256_file(out), "page": page_no, "bbox": use, "zoom": zoom}
    except CliError: raise
    except Exception as exc: raise CliError("CROP_FAILED", f"{type(exc).__name__}: {exc}")
def _cmd_render(args):
    import pymupdf
    if args.batch is not None:
        items = _load_batch(args.batch); docs = {}; open_errors = {}
        def one(i, item):
            pdf_spec = item.get("pdf", item.get("pdf_path"))
            if not isinstance(pdf_spec, str) or not pdf_spec.strip(): raise CliError("BAD_ARGS", "pdf is required")
            pdf = Path(pdf_spec).resolve()
            if not pdf.is_file(): raise CliError("PDF_NOT_FOUND", f"PDF not found: {pdf}")
            if item.get("page") is None: raise CliError("BAD_ARGS", "page is required")
            page_no = _render_page(item.get("page")); zoom = _render_zoom(item.get("zoom", args.zoom)); bbox = _render_bbox(item.get("bbox"))
            key = str(pdf)
            if key in open_errors: raise open_errors[key]
            if key not in docs:
                try: docs[key] = pymupdf.open(str(pdf))
                except Exception as exc:
                    open_errors[key] = CliError("PDF_OPEN_FAILED", f"{type(exc).__name__}: {exc}"); raise open_errors[key]
            return _render_one(docs[key], page_no, bbox, zoom, item.get("out"))
        try: return _run_batch(items, one)
        finally:
            for doc in docs.values():
                try: doc.close()
                except Exception: pass
    if not args.pdf or args.page is None or not args.out: raise CliError("BAD_ARGS", "render-crop requires --pdf, --page and --out")
    pdf = Path(args.pdf).resolve()
    if not pdf.is_file(): raise CliError("PDF_NOT_FOUND", f"PDF not found: {pdf}")
    page_no = _render_page(args.page); zoom = _render_zoom(args.zoom); bbox = _render_bbox(args.bbox)
    try: doc = pymupdf.open(str(pdf))
    except Exception as exc: raise CliError("PDF_OPEN_FAILED", f"{type(exc).__name__}: {exc}")
    try: return _render_one(doc, page_no, bbox, zoom, args.out)
    finally: doc.close()
# 3. ocsr: in-process MolParser, content-addressed by crop_sha + weights_digest
def _norm_objects(objects):
    out = []
    for o in objects or []:
        abbr = o.get("abbreviations")
        if abbr is None: abbr = o.get("groups") or []
        if isinstance(abbr, str): abbr = [abbr] if abbr else []
        out.append({"smiles": o.get("smiles") or "", "esmiles": o.get("esmiles") or "", "abbreviations": abbr, "bbox": o.get("bbox"), "confidence": o.get("confidence")})
    return out
def _ocsr_batch(args):
    from .agent.tools import ToolCache
    items = _load_batch(args.batch); results = [None] * len(items); pending = []
    store = ToolCache(_cache_db(args.cache_db))
    try:
        status = vm.provider_status(); weights = status.get("weights_digest")
        for i, item in enumerate(items):
            try:
                if not isinstance(item, dict): raise CliError("INVALID_BATCH_ITEM", "batch item must be a JSON object")
                image = item.get("image")
                if not isinstance(image, str) or not image.strip(): raise CliError("BAD_ARGS", "image is required")
                path = Path(image).resolve()
                if not path.is_file(): raise CliError("IMAGE_NOT_FOUND", f"image not found: {path}")
                crop_sha = sha256_file(path); key = _sha_text(json.dumps({"crop_sha": crop_sha, "weights_digest": weights}, sort_keys=True, separators=(",", ":")))
                cached = store.get_json("ocsr", key)
                if cached is not None: results[i] = _ok_result(i, item, {**cached, "cache_hit": True})
                else: pending.append((i, item, path, key, crop_sha))
            except Exception as exc: results[i] = _error_result(i, item, exc)
        if pending and not status.get("available"):
            unavailable = CliError("OCSR_UNAVAILABLE", str(status.get("reason") or "MolParser unavailable"))
            for i, item, *_ in pending: results[i] = _error_result(i, item, unavailable)
        elif pending:
            for i, item, path, key, crop_sha in pending:
                try:
                    cached = store.get_json("ocsr", key)
                    if cached is not None: data = {**cached, "cache_hit": True}
                    else:
                        try: env = vm.recognize_scheme({"image_path": str(path), "page": None}, {"doc_dir": str(path.parent), "pages": []})
                        except vm.VisionUnavailable as exc: raise CliError("OCSR_UNAVAILABLE", str(exc))
                        except Exception as exc: raise CliError("OCSR_FAILED", f"{type(exc).__name__}: {exc}")
                        data = {"objects": _norm_objects(env.get("objects")), "crop_sha256": crop_sha, "weights_digest": weights, "model_version": status.get("model_version"), "warnings": env.get("warnings") or []}
                        store.put_json("ocsr", key, data); data = {**data, "cache_hit": False}
                    results[i] = _ok_result(i, item, data)
                except Exception as exc: results[i] = _error_result(i, item, exc)
        return _batch_summary(results)
    finally: store.close()
def _cmd_ocsr(args):
    if args.batch is not None: return _ocsr_batch(args)
    from .agent.tools import ToolCache
    if not args.image: raise CliError("BAD_ARGS", "--image is required")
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
# 4. verify-chem: deterministic abbreviation/dummy expansion (named, numbered, divalent) + optional atom difference
def _abbrev_defs(specs):
    out = []
    for spec in specs or []:
        if not isinstance(spec, str) or "=" not in spec: raise CliError("BAD_ABBREV", f"expected NAME=*FRAGMENT or N=*FRAGMENT: {spec}")
        name, frag = spec.split("=", 1); name = name.strip(); frag = frag.strip(); fm = Chem.MolFromSmiles(frag) if frag else None
        if not name or fm is None: raise CliError("BAD_ABBREV", f"invalid abbreviation: {spec}")
        ds = [a.GetIdx() for a in fm.GetAtoms() if a.GetAtomicNum() == 0]
        if re.fullmatch(r"\d+(?:\s*,\s*\d+)*", name):
            sites = [int(x.strip()) for x in name.split(",")]
            if any(s < 1 for s in sites) or len(set(sites)) != len(sites) or len(sites) > 2: raise CliError("BAD_ABBREV", f"invalid abbreviation site list: {spec}")
            if len(ds) > 2 or (len(ds) == 0 and len(sites) != 1): raise CliError("BAD_ABBREV", f"numbered abbreviation needs 1 or 2 dummy atoms: {spec}")
            links = [_link_atom(fm, d) for d in ds] or [0]
            out.append({"name": name, "sites": sites, "mol": fm, "dummies": ds, "links": links, "named": False})
        else:
            if len(ds) != 1: raise CliError("BAD_ABBREV", f"invalid abbreviation (need NAME=*FRAGMENT with one dummy): {spec}")
            out.append({"name": name, "sites": None, "mol": fm, "dummies": ds, "links": [_link_atom(fm, ds[0])], "named": True})
    return out

def _link_atom(frag, dummy_idx):
    bonds = list(frag.GetAtomWithIdx(dummy_idx).GetBonds())
    if len(bonds) != 1: raise CliError("BAD_ABBREV", f"fragment dummy {dummy_idx} must have exactly one bond")
    return bonds[0].GetOtherAtomIdx(dummy_idx)

def _assemble_groups(mol, groups):
    rw = Chem.RWMol(); used = set()
    for g in groups:
        for tid, _ in g["ends"]: used.add(tid)
    old_to_new = {}
    for a in mol.GetAtoms():
        if a.GetIdx() in used: continue
        old_to_new[a.GetIdx()] = rw.AddAtom(Chem.Atom(a))
    for b in mol.GetBonds():
        i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
        if i in old_to_new and j in old_to_new:
            rw.AddBond(old_to_new[i], old_to_new[j], b.GetBondType())
            try: rw.GetBondBetweenAtoms(old_to_new[i], old_to_new[j]).SetBondDir(b.GetBondDir())
            except Exception: pass
    for g in groups:
        frag = g["frag"]; fdum = set(g.get("dummies") or []); anchors = []
        for tid, fid in g["ends"]:
            bonds = list(mol.GetAtomWithIdx(tid).GetBonds())
            if len(bonds) != 1: raise CliError("UNSUPPORTED_DUMMY", f"dummy atom {tid} must have exactly one bond")
            anchors.append((bonds[0].GetOtherAtomIdx(tid), bonds[0].GetBondType(), fid))
        fmap = {}
        for a in frag.GetAtoms():
            if a.GetIdx() not in fdum: fmap[a.GetIdx()] = rw.AddAtom(Chem.Atom(a))
        for b in frag.GetBonds():
            i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
            if i in fmap and j in fmap:
                rw.AddBond(fmap[i], fmap[j], b.GetBondType())
                try: rw.GetBondBetweenAtoms(fmap[i], fmap[j]).SetBondDir(b.GetBondDir())
                except Exception: pass
        for anchor, order, fid in anchors:
            if anchor not in old_to_new or fid not in fmap: raise CliError("BAD_ABBREV", "fragment attachment atom is invalid")
            rw.AddBond(old_to_new[anchor], fmap[fid], order)
    return rw.GetMol()

def _expand_abbrev(raw, defs):
    work = raw; numeric = [d for d in defs if not d["named"]]; named = [d for d in defs if d["named"]]
    reserved = set()
    for d in numeric: reserved.update(d["sites"])
    reserved.update(int(x) for x in re.findall(r"\[[^\]]*?:(\d+)\]", raw))
    next_map = (max(reserved) if reserved else 0) + 1; named_by_map = {}
    for d in named:
        pat = re.compile(r"\[" + re.escape(d["name"]) + r"\]|(?<![A-Za-z])" + re.escape(d["name"]) + r"(?![a-z])")
        work = pat.sub(f"[*:{next_map}]", work); named_by_map[next_map] = d; next_map += 1
    mol = Chem.MolFromSmiles(work)
    if mol is None: raise CliError("INVALID_SMILES", f"RDKit rejected SMILES: {raw}", {"valid": False})
    if not defs: return mol, 0
    by_map = {}; plain = []
    for a in mol.GetAtoms():
        if a.GetAtomicNum() != 0: continue
        m = a.GetAtomMapNum()
        if m: by_map.setdefault(m, []).append(a.GetIdx())
        else: plain.append(a.GetIdx())
    groups = []; consumed = set()
    def add_group(frag, dummies, ends):
        for tid, _ in ends:
            if tid in consumed: raise CliError("BAD_ABBREV", f"dummy atom {tid} is claimed twice")
            consumed.add(tid)
        groups.append({"frag": frag, "dummies": dummies, "ends": ends})
    for d in numeric:
        ds = d["dummies"]; links = d["links"]; frag = d["mol"]; sites = d["sites"]
        if len(ds) <= 1:
            for s in sites:
                for tid in by_map.get(s, []): add_group(frag, ds, [(tid, links[0])])
        elif len(sites) == 1:
            tids = by_map.get(sites[0], [])
            if not tids: continue
            if len(tids) != 2: raise CliError("BAD_ABBREV", f"divalent abbreviation {d['name']} needs two [*:{sites[0]}] placeholders, got {len(tids)}")
            add_group(frag, ds, [(tids[0], links[0]), (tids[1], links[1])])
        else:
            t1 = by_map.get(sites[0], []); t2 = by_map.get(sites[1], [])
            if not t1 and not t2: continue
            if len(t1) != len(t2) or not t1: raise CliError("BAD_ABBREV", f"divalent abbreviation {d['name']} needs matching [*:{sites[0]}]/[*:{sites[1]}] pairs")
            for ta, tb in zip(t1, t2): add_group(frag, ds, [(ta, links[0]), (tb, links[1])])
    for m, tids in by_map.items():
        for tid in tids:
            if tid in consumed: continue
            d = named_by_map.get(m)
            if d is None and 1 <= m <= len(defs) and defs[m - 1]["named"]: d = defs[m - 1]
            if d is None: raise CliError("UNKNOWN_ABBREV", f"unknown abbreviation map :{m}")
            add_group(d["mol"], d["dummies"], [(tid, d["links"][0])])
    if plain:
        if named and not numeric:
            if len(named) == 1:
                for tid in plain: add_group(named[0]["mol"], named[0]["dummies"], [(tid, named[0]["links"][0])])
            elif len(plain) == len(named):
                for j, tid in enumerate(plain): add_group(named[j]["mol"], named[j]["dummies"], [(tid, named[j]["links"][0])])
            else: raise CliError("AMBIGUOUS_ABBREV", f"{len(plain)} dummy atoms vs {len(named)} abbreviation definitions; use [*:N] or one --abbrev")
        elif numeric or named: raise CliError("AMBIGUOUS_ABBREV", f"{len(plain)} unnumbered dummy atoms cannot be matched to numeric abbreviations; use [*:N]")
    if not groups: return mol, 0
    try:
        out = _assemble_groups(mol, groups); Chem.SanitizeMol(out)
    except CliError: raise
    except Exception as exc: raise CliError("SANITIZE_FAILED", f"expanded molecule failed RDKit sanitization: {exc}", {"valid": False})
    return out, len(consumed)
def _atom_diff(mol, reactants):
    pc = Counter(a.GetSymbol() for a in Chem.AddHs(mol).GetAtoms()); rc = Counter()
    for m in reactants: rc.update(a.GetSymbol() for a in Chem.AddHs(m).GetAtoms())
    return {el: int(pc.get(el, 0) - rc.get(el, 0)) for el in sorted(set(pc) | set(rc)) if pc.get(el, 0) != rc.get(el, 0)}
def _verify_one(smiles, abbrev_specs, reactants):
    if not isinstance(smiles, str) or not smiles.strip(): raise CliError("INVALID_SMILES", "smiles must be a non-empty string", {"valid": False})
    defs = _abbrev_defs(abbrev_specs); mol, applied = _expand_abbrev(smiles, defs); has_dummy = any(a.GetAtomicNum() == 0 for a in mol.GetAtoms())
    try:
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
        formula = None if has_dummy else rdMolDescriptors.CalcMolFormula(mol); exact_mass = None if has_dummy else round(float(Descriptors.ExactMolWt(mol)), 6)
    except Exception as exc: raise CliError("CHEM_FAILED", f"{type(exc).__name__}: {exc}")
    out = {"valid": True, "canonical_smiles": canonical, "formula": formula, "exact_mass": exact_mass, "has_dummy": has_dummy, "abbreviations_applied": applied, "reactant_check": {"provided": False}}
    if reactants is not None:
        if isinstance(reactants, (list, tuple)):
            if not all(isinstance(s, str) for s in reactants): raise CliError("INVALID_SMILES", "reactants must contain SMILES strings", {"valid": False})
            parts = [s.strip() for s in reactants if s.strip()]
        elif isinstance(reactants, str): parts = [s.strip() for s in reactants.split(".") if s.strip()]
        else: raise CliError("INVALID_SMILES", "reactants must be a string or list", {"valid": False})
        if not parts: raise CliError("INVALID_SMILES", "empty --reactants", {"valid": False})
        rmols = []
        for s in parts: m, _ = _expand_abbrev(s, defs); rmols.append(m)
        diff = _atom_diff(mol, rmols); out.update({"atom_diff": diff, "atoms_balanced": not diff, "reactant_check": {"provided": True, "balanced": not diff, "atom_diff": diff, "reactant_smiles": parts}})
    return out

def _cmd_verify(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            raw = item.get("abbrev", item.get("abbrevs"))
            if raw is None: specs = list(args.abbrev or [])
            elif isinstance(raw, str): specs = [raw]
            elif isinstance(raw, list): specs = raw
            else: raise CliError("BAD_ABBREV", "abbrev must be a string or list")
            return _verify_one(item.get("smiles"), specs, item.get("reactants", item.get("reactant_smiles")))
        return _run_batch(items, one)
    if args.smiles is None: raise CliError("BAD_ARGS", "--smiles is required")
    return _verify_one(args.smiles, args.abbrev, args.reactants)

# 5. opsin: reuse existing single-name cached, timeout-bounded helper
def _opsin_payload(res, name):
    status = str(res.get("status") or "")
    if status == "UNPARSED": status = "NOT_FOUND"
    if status in {"UNAVAILABLE", "ERROR", "LIMIT"}: raise CliError("OPSIN_" + status, str(res.get("error") or status))
    out = {"status": status, "smiles": res.get("canonical_smiles") or res.get("smiles"), "formula": res.get("formula"), "cache_hit": bool(res.get("cached")), "name": name}
    if res.get("error"): out["message"] = str(res.get("error"))
    return out
def _opsin_runtime():
    from .agent import tools as agent_tools
    return agent_tools._opsin_runtime()
def _opsin_cache_conn(cache_path):
    from .agent import tools as agent_tools
    return agent_tools._opsin_cache_conn(cache_path)
def _opsin_cache_identity():
    from . import legacy
    jar_env = os.environ.get("CHEMEX_OPSIN_JAR")
    jar = (Path(jar_env).expanduser() if jar_env else legacy.root() / "_data" / "v015" / "opsin" / "opsin-cli.jar").resolve()
    if not jar.is_file(): raise FileNotFoundError(f"OPSIN jar not found: {jar}")
    return jar, sha256_file(jar)
def _opsin_batch_java(java, jar, jar_sha, names, timeout_s):
    fd, tmp = tempfile.mkstemp(prefix="chemex_opsin_", suffix=".txt"); os.close(fd)
    try:
        Path(tmp).write_text("\n".join(names) + "\n", encoding="utf-8", newline="\n")
        budget = min(180.0, max(0.001, float(timeout_s) * max(1, len(names))))
        try:
            completed = subprocess.run([java, "-jar", str(jar), "-o", "smi", tmp], capture_output=True, timeout=budget,
                                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except (subprocess.TimeoutExpired, OSError): return None
    finally:
        try: os.unlink(tmp)
        except OSError: pass
    if completed.returncode != 0: return None
    stdout = (completed.stdout or b"").decode("utf-8", errors="replace"); stderr = (completed.stderr or b"").decode("utf-8", errors="replace")
    lines = stdout.splitlines(); out = {}
    if len(lines) > len(names): return None
    for idx, norm in enumerate(names):
        if idx >= len(lines): continue
        first = lines[idx].strip()
        res = {"status": "UNPARSED", "name": norm, "name_norm": norm, "smiles": None, "canonical_smiles": None,
               "formula": None, "cached": False, "error": None, "jar_sha256": jar_sha}
        if first:
            try:
                from rdkit import Chem
                from rdkit.Chem import rdMolDescriptors
                mol = Chem.MolFromSmiles(first)
                if mol is not None:
                    res.update({"status": "OK", "smiles": first, "canonical_smiles": Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True), "formula": rdMolDescriptors.CalcMolFormula(mol)})
                else: res["error"] = "OPSIN returned SMILES RDKit could not parse"
            except Exception as exc: res["error"] = f"{type(exc).__name__}: {exc}"
        else:
            for line in stderr.splitlines():
                if norm and norm in line: res["error"] = line.strip()[:300]; break
            if not res["error"]: res["error"] = stderr.strip()[:300] or "OPSIN produced no SMILES"
        out[norm] = res
    return out
def _opsin_store(conn, raw, norm, res, jar_sha):
    if res.get("status") not in {"OK", "UNPARSED"}: return
    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    conn.execute("INSERT INTO opsin_cache(name_norm,name_raw,status,smiles,canonical_smiles,formula,error,jar_sha256,created_at,updated_at) "
                 "VALUES(?,?,?,?,?,?,?,?,?,?) ON CONFLICT(name_norm) DO UPDATE SET name_raw=excluded.name_raw,status=excluded.status,"
                 "smiles=excluded.smiles,canonical_smiles=excluded.canonical_smiles,formula=excluded.formula,error=excluded.error,"
                 "jar_sha256=excluded.jar_sha256,updated_at=excluded.updated_at",
                 (norm, raw, res["status"], res.get("smiles"), res.get("canonical_smiles"), res.get("formula"), res.get("error"), jar_sha, now, now))
def _cmd_opsin_batch(args):
    from .agent import tools as agent_tools
    items = _load_batch(args.batch); results = [None] * len(items); normed = []; raw_for_norm = {}
    for i, item in enumerate(items):
        try:
            if not isinstance(item, dict): raise CliError("INVALID_BATCH_ITEM", "batch item must be a JSON object")
            raw = item.get("name")
            if not isinstance(raw, str): raise CliError("BAD_ARGS", "name is required")
            norm = re.sub(r"\s+", " ", raw.strip()).strip()
            if not norm:
                results[i] = _ok_result(i, item, {"status": "NOT_FOUND", "smiles": None, "formula": None, "cache_hit": False, "name": raw, "message": "empty_name"}); continue
            normed.append((i, item, raw, norm)); raw_for_norm.setdefault(norm, raw)
        except Exception as exc: results[i] = _error_result(i, item, exc)
    if not normed: return _batch_summary(results)
    cache_path = _cache_db(args.cache_db); outcomes = {}; cached = {}; conn = None
    try:
        runtime = None; jar = jar_sha = None
        try:
            java, jar, jar_sha = _opsin_runtime(); runtime = (java, jar, jar_sha)
        except Exception:
            try: jar, jar_sha = _opsin_cache_identity()
            except Exception: jar = jar_sha = None
        if jar_sha is not None:
            try:
                conn = _opsin_cache_conn(cache_path)
                for norm in raw_for_norm:
                    row = conn.execute("SELECT * FROM opsin_cache WHERE name_norm=? AND jar_sha256=?", (norm, jar_sha)).fetchone()
                    if row is not None and row["status"] in {"OK", "UNPARSED"}: cached[norm] = row
            except Exception:
                if conn is not None:
                    try: conn.close()
                    except Exception: pass
                conn = None
        missing = [n for n in raw_for_norm if n not in cached]
        if missing:
            if runtime is not None and conn is not None:
                try: batch = _opsin_batch_java(java, jar, jar_sha, missing, args.timeout)
                except Exception: batch = None
                if batch:
                    outcomes.update(batch)
                    for norm, res in batch.items():
                        try: _opsin_store(conn, raw_for_norm[norm], norm, res, jar_sha)
                        except Exception: pass
                    try: conn.commit()
                    except Exception: pass
            for norm in missing:
                if norm in outcomes: continue
                try: outcomes[norm] = agent_tools.opsin_single_cached(raw_for_norm[norm], cache_path=cache_path, timeout_s=args.timeout)
                except Exception as exc: outcomes[norm] = exc
        for i, item, raw, norm in normed:
            try:
                row = cached.get(norm)
                if row is not None:
                    data = {"status": "NOT_FOUND" if row["status"] == "UNPARSED" else row["status"], "smiles": row["canonical_smiles"] or row["smiles"], "formula": row["formula"], "cache_hit": True, "name": raw}
                    if row["error"]: data["message"] = row["error"]
                    results[i] = _ok_result(i, item, data); continue
                res = outcomes.get(norm)
                if isinstance(res, Exception): raise CliError("OPSIN_FAILED", f"{type(res).__name__}: {res}")
                if res is None: raise CliError("OPSIN_FAILED", "OPSIN batch produced no result")
                results[i] = _ok_result(i, item, _opsin_payload(res, raw))
            except Exception as exc: results[i] = _error_result(i, item, exc)
    finally:
        if conn is not None:
            try: conn.close()
            except Exception: pass
    return _batch_summary(results)
def _cmd_opsin(args):
    if args.batch is not None: return _cmd_opsin_batch(args)
    if args.name is None: raise CliError("BAD_ARGS", "--name is required")
    from .agent import tools as agent_tools
    res = agent_tools.opsin_single_cached(args.name, cache_path=_cache_db(args.cache_db), timeout_s=args.timeout)
    return _opsin_payload(res, args.name)

# 6. check-hrms: theoretical m/z + mass/ppm + optional reported-formula conflict
# Deterministic result cache: the key hashes the normalised inputs (canonical
# SMILES, decimal-normalised observed_mz/ppm_tol, canonical adduct ion_type,
# Hill-normalised observed formula, the electron-correction flag) AND the two
# explicit algorithm version constants from chemex.hrms.  Bumping either
# version changes every key, so old-convention results (e.g. the legacy
# electron-ignored W2023 -5.807 ppm MISMATCH) can never be served for
# electron-corrected/default queries.  Writes go through ToolCache only, in
# the scratch/isolated --cache-db (the production tree is refused by _cache_db).
HRMS_CACHE_NAMESPACE = "check_hrms"
HRMS_CACHE_SCHEMA = "chemex.hrms-check-cache.v1"
HRMS_CACHE_NORMALIZATION_VERSION = "hrms-input-normalization-v1"
HRMS_ELECTRON_CORRECTION_VERSION = hrms.HRMS_ELECTRON_CORRECTION_VERSION
HRMS_ADDUCT_RULE_VERSION = hrms.HRMS_ADDUCT_RULE_VERSION
def hrms_cache_versions(*, electron_correction_version=None, adduct_rule_version=None,
                        normalization_version=None):
    """Resolved algorithm versions that are part of every check-hrms cache key."""
    return {"electron_correction": str(electron_correction_version or HRMS_ELECTRON_CORRECTION_VERSION),
            "adduct_rules": str(adduct_rule_version or HRMS_ADDUCT_RULE_VERSION),
            "normalization": str(normalization_version or HRMS_CACHE_NORMALIZATION_VERSION)}
def _hrms_cache_num(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value).strip()
    return repr(number) if math.isfinite(number) else str(value).strip()
def _hrms_cache_smiles(value):
    if not isinstance(value, str):
        return str(value or "").strip()
    raw = value.strip()
    if not raw:
        return ""
    try:
        mol = Chem.MolFromSmiles(raw)
        if mol is not None:
            return Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
    except Exception:
        pass
    return re.sub(r"\s+", "", raw)
def _hrms_cache_adduct(value):
    text = str(value if value is not None else "")
    try:
        adduct = hrms.parse_adduct(text)
        if adduct and adduct.get("ion_type"):
            return str(adduct["ion_type"])
    except Exception:
        pass
    return re.sub(r"\s+", "", text)
def _hrms_cache_formula(value):
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        counts = hrms.parse_formula(text)
        if counts:
            return hrms._hill_formula(counts)
    except Exception:
        pass
    return text
def hrms_cache_key(smiles, observed_mz, adduct_text="[M+H]+", observed_formula=None, ppm_tol=5.0,
                   electron_correction=True, *, electron_correction_version=None,
                   adduct_rule_version=None, normalization_version=None) -> str:
    """Public deterministic cache key for one check-hrms calculation.

    Normalises: SMILES -> RDKit canonical isomeric SMILES (raw fallback when
    RDKit cannot parse, though such requests fail before any cache write);
    adduct -> parse_adduct() canonical ion_type; observed formula -> Hill
    formula; m/z and ppm tolerance -> canonical float text; electron flag ->
    bool.  Both algorithm versions and the key-normalisation version are part
    of the hashed payload, so callers/tests can pass explicit version args to
    prove invalidation without monkeypatching module globals.
    """
    versions = hrms_cache_versions(electron_correction_version=electron_correction_version,
                                  adduct_rule_version=adduct_rule_version,
                                  normalization_version=normalization_version)
    payload = {"schema": HRMS_CACHE_SCHEMA,
               "smiles": _hrms_cache_smiles(smiles),
               "observed_mz": _hrms_cache_num(observed_mz),
               "adduct": _hrms_cache_adduct(adduct_text),
               "observed_formula": _hrms_cache_formula(observed_formula),
               "ppm_tol": _hrms_cache_num(ppm_tol),
               "electron_correction": bool(electron_correction),
               "versions": versions}
    return _sha_text(json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True))
def _hrms_mz(raw):
    if isinstance(raw, bool) or raw is None: raise CliError("BAD_MZ", "observed-mz must be a positive finite number")
    try: value = float(raw)
    except (TypeError, ValueError): raise CliError("BAD_MZ", "observed-mz must be a positive finite number")
    if not math.isfinite(value) or value <= 0: raise CliError("BAD_MZ", "observed-mz must be a positive finite number")
    return value
def _hrms_tol(raw):
    if isinstance(raw, bool) or raw is None: raise CliError("BAD_ARGS", "ppm-tol must be > 0")
    try: value = float(raw)
    except (TypeError, ValueError): raise CliError("BAD_ARGS", "ppm-tol must be > 0")
    if not math.isfinite(value) or value <= 0: raise CliError("BAD_ARGS", "ppm-tol must be > 0")
    return value
def _check_hrms_one(smiles, observed_mz, adduct_text, observed_formula, ppm_tol, electron_correction, *,
                    electron_correction_version=None, adduct_rule_version=None,
                    normalization_version=None, cache_key=None, cache_hit=False):
    observed_mz = _hrms_mz(observed_mz); ppm_tol = _hrms_tol(ppm_tol)
    if not isinstance(smiles, str) or not smiles.strip(): raise CliError("INVALID_SMILES", "smiles must be a non-empty string", {"valid": False})
    try: info = hrms.formula_and_exact_mass(smiles)
    except (ValueError, TypeError) as exc: raise CliError("INVALID_SMILES", str(exc), {"valid": False})
    adduct = hrms.parse_adduct(adduct_text)
    if not adduct or not adduct.get("adduct_known") or adduct.get("adduct_formula_shift") is None: raise CliError("INVALID_ADDUCT", f"unsupported adduct: {adduct_text}")
    counts = Counter(info["atom_counts"])
    for el, n in adduct["adduct_formula_shift"].items(): counts[el] += int(n)
    if any(n < 0 for n in counts.values()): raise CliError("ADDUCT_NOT_APPLICABLE", f"adduct {adduct_text} removes atoms not in neutral formula")
    counts = {el: int(n) for el, n in counts.items() if n}; calc_formula = hrms._hill_formula(counts)
    charge = int(adduct.get("adduct_charge") or 1); z = abs(charge) or 1
    ion_mass = float(info["neutral_exact_mass"]) + float(adduct.get("adduct_mass_shift") or 0.0)
    calc_mz_uncorrected = ion_mass / z
    calc_mz = (ion_mass - charge * ELECTRON_MASS) / z if electron_correction else calc_mz_uncorrected
    delta_da = observed_mz - calc_mz; delta_ppm = delta_da / calc_mz * 1e6; mass_match = abs(delta_ppm) <= ppm_tol; formula_match = None; formula_relation = None
    if observed_formula:
        obs = hrms.parse_formula(observed_formula)
        if obs is None: raise CliError("INVALID_FORMULA", f"cannot parse --observed-formula: {observed_formula}")
        if obs == counts: formula_match, formula_relation = True, "ion"
        elif obs == info["atom_counts"]: formula_match, formula_relation = True, "neutral"
        else: formula_match, formula_relation = False, "mismatch"
    status = "MATCH" if mass_match and formula_match is not False else "MISMATCH"
    versions = hrms_cache_versions(electron_correction_version=electron_correction_version,
                                  adduct_rule_version=adduct_rule_version,
                                  normalization_version=normalization_version)
    result = {"status": status, "calc_formula": calc_formula, "calc_mz": round(calc_mz, 6), "calc_mz_uncorrected": round(calc_mz_uncorrected, 6), "charge": charge, "electron_correction": bool(electron_correction), "delta_da": round(delta_da, 6), "delta_ppm": round(delta_ppm, 3), "observed_mz": observed_mz, "observed_formula": observed_formula, "formula_match": formula_match, "formula_relation": formula_relation, "mass_match": mass_match, "ppm_tol": ppm_tol, "adduct": adduct_text, "neutral_formula": info["neutral_formula"], "neutral_exact_mass": info["neutral_exact_mass"]}
    key = cache_key or hrms_cache_key(smiles, observed_mz, adduct_text, observed_formula, ppm_tol, electron_correction,
                                      electron_correction_version=electron_correction_version,
                                      adduct_rule_version=adduct_rule_version,
                                      normalization_version=normalization_version)
    result.update({"cache_hit": bool(cache_hit), "cache_key": key,
                   "cache_versions": versions, "versions": dict(versions),
                   "electron_correction_version": versions["electron_correction"],
                   "adduct_rule_version": versions["adduct_rules"]})
    # P6: on any MISMATCH with comparable formulas attach the exact element
    # difference + chemistry hints.  The MATCH rule and all existing fields
    # are unchanged; the cache key does not depend on this derived field.
    if status == "MISMATCH":
        formula_delta = p6_tools.formula_delta_for_hrms(result)
        if formula_delta is not None:
            result["formula_delta"] = formula_delta
    return result
def check_hrms_cached(store, smiles, observed_mz, adduct_text="[M+H]+", observed_formula=None, ppm_tol=5.0,
                      electron_correction=True, *, electron_correction_version=None,
                      adduct_rule_version=None, normalization_version=None):
    """Compute one check-hrms result through an optional ToolCache (namespace check_hrms).

    The key is hrms_cache_key(...): canonical inputs plus BOTH algorithm
    versions.  A cached row is reused only when its stored cache_key equals the
    current key (defensive against a corrupted/wrong payload).  On a hit the
    stored payload is returned with cache_hit=True and identical status/deltas.
    ``store=None`` disables caching; explicit version args let tests prove old
    entries are not reused after an algorithm bump without monkeypatching globals.
    """
    key = hrms_cache_key(smiles, observed_mz, adduct_text, observed_formula, ppm_tol, electron_correction,
                         electron_correction_version=electron_correction_version,
                         adduct_rule_version=adduct_rule_version,
                         normalization_version=normalization_version)
    if store is not None:
        cached = store.get_json(HRMS_CACHE_NAMESPACE, key)
        if isinstance(cached, dict) and cached.get("cache_key") == key:
            out = dict(cached)
            out["cache_hit"] = True
            out["cache_key"] = key
            # Older cached payloads predate P6: re-derive formula_delta on the
            # fly without changing the cache key or the cached status fields.
            if "formula_delta" not in out:
                formula_delta = p6_tools.formula_delta_for_hrms(out)
                if formula_delta is not None:
                    out["formula_delta"] = formula_delta
            return out
    data = _check_hrms_one(smiles, observed_mz, adduct_text, observed_formula, ppm_tol, electron_correction,
                           electron_correction_version=electron_correction_version,
                           adduct_rule_version=adduct_rule_version,
                           normalization_version=normalization_version,
                           cache_key=key, cache_hit=False)
    if store is not None:
        store.put_json(HRMS_CACHE_NAMESPACE, key, data)
    return data

def _cmd_hrms(args):
    from .agent.tools import ToolCache
    store = ToolCache(_cache_db(args.cache_db))
    try:
        if args.batch is not None:
            items = _load_batch(args.batch)
            def one(i, item):
                adduct = item["adduct"] if "adduct" in item else args.adduct
                formula = item.get("observed_formula", args.observed_formula)
                tol_raw = item.get("ppm_tol", item.get("ppm-tol", args.ppm_tol))
                if tol_raw is None: tol_raw = args.ppm_tol
                mz_raw = item.get("observed_mz", item.get("observed-mz"))
                if mz_raw is None: raise CliError("BAD_ARGS", "observed_mz is required")
                return check_hrms_cached(store, item.get("smiles"), mz_raw, adduct, formula, tol_raw, args.electron_correction)
            return _run_batch(items, one)
        if args.smiles is None or args.observed_mz is None: raise CliError("BAD_ARGS", "--smiles and --observed-mz are required")
        return check_hrms_cached(store, args.smiles, args.observed_mz, args.adduct, args.observed_formula, args.ppm_tol, args.electron_correction)
    finally:
        store.close()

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
# 8. render-mol: shared-viewpoint 2D depiction (RDKit CoordGen + optional template match) and Ketcher/Indigo rendering
_KETCHER_HTML = """<!doctype html>
<html><head><meta charset="utf-8">
<link rel="stylesheet" href="/legacy/assets/__BASE_CSS__">
<link rel="stylesheet" href="/legacy/assets/__MAIN_CSS__">
<link rel="stylesheet" href="/legacy/assets/__KETCHER_CSS__">
<style>html,body{margin:0;padding:0;background:#fff;overflow:hidden}#host{position:absolute;inset:0;width:100%;height:100%}</style>
</head><body><div id="host"></div>
<script type="module">
window.__state = 'loading'; window.__err = ''; window.__api = null; window.__core = null;
try {
  const mod = await import('/legacy/assets/__CHUNK__');
  let registry = null;
  for (const v of Object.values(mod)) { try { if (v && typeof v === 'object' && typeof v.getKetcher === 'function') { registry = v; break; } } catch (e) {} }
  let loader = mod.cP || mod;
  let mount = loader.mountKetcher || loader.default;
  if (typeof mount !== 'function') { for (const v of Object.values(mod)) { try { if (v && typeof v === 'object') { const f = v.mountKetcher || v.default; if (typeof f === 'function') { mount = f; break; } } } catch (e) {} } }
  if (typeof mount !== 'function') throw new Error('legacy Ketcher mount export not found');
  await mount(document.getElementById('host'), {
    block: '', staticResourcesUrl: '/legacy/ketcher/',
    onReady: function (api) { window.__api = api; try { window.__core = registry ? registry.getKetcher() : null; } catch (e) { window.__err = 'core: ' + String(e); } window.__state = 'ready'; },
    onError: function (e) { window.__err = String(e && e.stack || e); window.__state = 'error'; }
  });
} catch (e) { window.__err = String(e && e.stack || e); window.__state = 'error'; }
</script></body></html>"""

def _ketcher_html(ketcher_dir):
    assets = Path(ketcher_dir) / "assets"
    chunks = sorted(assets.glob("ketcherCanvas-*.js")) if assets.is_dir() else []
    kcss = sorted(assets.glob("ketcherCanvas-*.css")) if assets.is_dir() else []
    css = sorted(assets.glob("index-*.css"), key=lambda p: p.stat().st_size) if assets.is_dir() else []
    if not chunks or not kcss or not css: raise CliError("KETCHER_RENDER_UNAVAILABLE", f"Ketcher static assets not found under {ketcher_dir}")
    html = _KETCHER_HTML
    for key, val in {"__CHUNK__": chunks[0].name, "__KETCHER_CSS__": kcss[0].name, "__BASE_CSS__": css[0].name, "__MAIN_CSS__": css[-1].name}.items(): html = html.replace(key, val)
    return html.encode("utf-8")

def _find_browser():
    env = os.environ.get("CHEMEX_BROWSER") or os.environ.get("CHEMEX_CHROME") or os.environ.get("CHROME_PATH")
    candidates = [env] if env else []
    candidates += [r"C:\Program Files\Google\Chrome\Application\chrome.exe", r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
                   r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe", r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"]
    local = os.environ.get("LOCALAPPDATA")
    if local:
        mp = Path(local) / "ms-playwright"
        for pat in ("chromium-*/chrome-win64/chrome.exe", "chromium_headless_shell-*/chrome-headless-shell-win64/chrome-headless-shell.exe"):
            candidates += [str(p) for p in sorted(mp.glob(pat))]
    for c in candidates:
        try:
            if c and Path(c).is_file(): return str(c)
        except OSError: pass
    for name in ("chrome", "chrome.exe", "msedge", "msedge.exe"):
        found = shutil.which(name)
        if found: return found
    return None

def _ketcher_server(ketcher_dir, html):
    import http.server
    root = Path(ketcher_dir).resolve()
    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args): return
        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path in ("/", "/index.html"):
                body = html; ctype = "text/html; charset=utf-8"
            else:
                rel = path[len("/legacy/"):] if path.startswith("/legacy/") else (path[1:] if path.startswith(("/assets/", "/ketcher/")) else None)
                if rel is None: self.send_error(404); return
                try:
                    target = (root / rel).resolve(); target.relative_to(root)
                    if not target.is_file(): raise FileNotFoundError(path)
                    body = target.read_bytes()
                except Exception: self.send_error(404); return
                ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
                if target.suffix == ".js": ctype = "text/javascript"
                elif target.suffix == ".css": ctype = "text/css"
                elif target.suffix == ".wasm": ctype = "application/wasm"
            self.send_response(200); self.send_header("Content-Type", ctype); self.send_header("Content-Length", str(len(body))); self.send_header("Cache-Control", "no-store"); self.end_headers()
            try: self.wfile.write(body)
            except Exception: pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler); srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv

class _CdpConnection:
    def __init__(self, ws_url):
        from websockets.sync.client import connect
        self._ctx = connect(ws_url, max_size=None, open_timeout=20, close_timeout=5)
        self.ws = self._ctx.__enter__(); self._id = 0; self.events = []
    def close(self):
        ctx = getattr(self, "_ctx", None)
        if ctx is not None:
            try: ctx.__exit__(None, None, None)
            except Exception: pass
            self._ctx = None
    def call(self, method, params=None, timeout=60):
        self._id += 1; want = self._id
        self.ws.send(json.dumps({"id": want, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while True:
            left = deadline - time.time()
            if left <= 0: raise TimeoutError(method)
            msg = json.loads(self.ws.recv(timeout=left))
            if msg.get("id") == want:
                if "error" in msg: raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result") or {}
            if msg.get("method") in ("Runtime.exceptionThrown", "Runtime.consoleAPICalled", "Log.entryAdded", "Network.loadingFailed") and len(self.events) < 200: self.events.append(msg)
    def evaluate(self, expr, timeout=60):
        res = self.call("Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True}, timeout)
        if res.get("exceptionDetails"):
            det = res["exceptionDetails"]; ex = det.get("exception") or {}
            raise RuntimeError(ex.get("description") or det.get("text") or "Runtime.evaluate failed")
        return (res.get("result") or {}).get("value")

class _KetcherSession:
    def __init__(self, ketcher_dir):
        self.ketcher_dir = Path(ketcher_dir); self.proc = None; self.srv = None; self.cdp = None; self.profile = None
    def start(self):
        html = _ketcher_html(self.ketcher_dir); browser = _find_browser()
        if not browser: raise CliError("KETCHER_RENDER_UNAVAILABLE", "no headless Chrome/Edge browser executable found")
        try:
            self.srv = _ketcher_server(self.ketcher_dir, html); self.port = self.srv.server_address[1]
            sk = socket.socket(); sk.bind(("127.0.0.1", 0)); dport = sk.getsockname()[1]; sk.close()
            self.profile = tempfile.mkdtemp(prefix="chemex-ketcher-")
            cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-first-run", "--no-default-browser-check",
                   "--disable-extensions", "--disable-background-networking", "--disable-dev-shm-usage", "--remote-allow-origins=*",
                   "--window-size=1400,1000", f"--remote-debugging-port={dport}", f"--user-data-dir={self.profile}", "about:blank"]
            self.proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            import urllib.request
            version = None; deadline = time.time() + 30
            while time.time() < deadline:
                if self.proc.poll() is not None: break
                try: version = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{dport}/json/version", timeout=1).read()); break
                except Exception: time.sleep(0.25)
            if version is None: raise RuntimeError(f"browser remote debugging did not start (exit={self.proc.poll()})")
            targets = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{dport}/json/list", timeout=5).read())
            target = next((t for t in targets if t.get("type") == "page"), None)
            if target is None: raise RuntimeError("no page target in headless browser")
            self.cdp = _CdpConnection(target["webSocketDebuggerUrl"])
            self.cdp.call("Page.enable"); self.cdp.call("Runtime.enable"); self.cdp.call("Log.enable")
            self.cdp.call("Page.navigate", {"url": f"http://127.0.0.1:{self.port}/"})
            state = self.cdp.evaluate("new Promise((resolve)=>{const t0=Date.now();const tick=()=>{if(window.__state==='ready'||window.__state==='error'){resolve(window.__state+'|'+String(window.__err||''));return;}if(Date.now()-t0>60000){resolve('timeout|'+String(window.__err||''));return;}setTimeout(tick,100);};tick();})", 75)
            if not str(state).startswith("ready"):
                hint = " | " + str(self.cdp.events[-1])[:500] if self.cdp.events else ""
                raise RuntimeError(f"Ketcher page load failed: {str(state)[:600]}{hint}")
            probe = self.cdp.evaluate("(async()=>{const t0=Date.now();while(Date.now()-t0<15000){if(window.__core&&typeof window.__core.generateImage==='function')return 'ok';await new Promise(r=>setTimeout(r,100));}return 'missing|'+String(window.__err||'');})()", 30)
            if probe != "ok": raise RuntimeError(f"Ketcher generateImage API unavailable: {probe}")
        except Exception:
            self.close(); raise
    def render(self, molblock):
        expr = ("(async()=>{try{const b=await window.__core.generateImage(" + json.dumps(molblock) + ",{outputFormat:'png',backgroundColor:'255,255,255'});"
                "const u=await new Promise((res,rej)=>{const r=new FileReader();r.onload=()=>res(String(r.result));r.onerror=()=>rej(r.error||'FileReader failed');r.readAsDataURL(b);});"
                "return {ok:true,data:u};}catch(e){return {ok:false,error:String(e&&e.stack||e)}}})()")
        res = self.cdp.evaluate(expr, 90)
        if not isinstance(res, dict) or not res.get("ok"): raise RuntimeError(str(res.get("error") if isinstance(res, dict) else res)[:1000])
        data = str(res.get("data") or "")
        if "," not in data: raise RuntimeError("Ketcher generateImage returned no PNG data")
        return base64.b64decode(data.split(",", 1)[1])
    def close(self):
        if self.cdp is not None:
            try: self.cdp.close()
            except Exception: pass
            self.cdp = None
        if self.proc is not None:
            try: self.proc.terminate(); self.proc.wait(timeout=8)
            except Exception:
                try: self.proc.kill()
                except Exception: pass
            self.proc = None
        if self.srv is not None:
            try: self.srv.shutdown(); self.srv.server_close()
            except Exception: pass
            self.srv = None
        if self.profile:
            shutil.rmtree(self.profile, ignore_errors=True); self.profile = None

def _ketch_error(exc):
    if isinstance(exc, CliError) and exc.code == "KETCHER_RENDER_UNAVAILABLE": return exc
    return CliError("KETCHER_RENDER_UNAVAILABLE", f"{type(exc).__name__}: {exc}"[:1800])

def _render_rotate(raw):
    if raw is None: return 0.0
    if isinstance(raw, bool): raise CliError("BAD_ARGS", "rotate must be a finite number")
    try: value = float(raw)
    except (TypeError, ValueError): raise CliError("BAD_ARGS", "rotate must be a finite number")
    if not math.isfinite(value): raise CliError("BAD_ARGS", "rotate must be a finite number")
    return value

def _resolve_ketcher_dir(raw):
    if raw is None or (isinstance(raw, str) and not raw.strip()): return DEFAULT_KETCHER_DIR.resolve()
    p = Path(str(raw)).expanduser()
    if not p.is_absolute():
        c = Path.cwd() / p; p = c if c.exists() else ROOT / p
    return p.resolve()

def _transform_coords(mol, rotate, flip_x, flip_y):
    conf = mol.GetConformer(); n = mol.GetNumAtoms()
    if not n: return
    cx = sum(conf.GetAtomPosition(i).x for i in range(n)) / n; cy = sum(conf.GetAtomPosition(i).y for i in range(n)) / n
    th = math.radians(rotate or 0.0); co = math.cos(th); si = math.sin(th)
    for i in range(n):
        p = conf.GetAtomPosition(i); x = p.x - cx; y = p.y - cy
        if flip_x: x = -x
        if flip_y: y = -y
        conf.SetAtomPosition(i, (cx + co * x - si * y, cy + si * x + co * y, 0.0))

def _load_align_template(spec):
    from rdkit.Chem import rdDepictor
    if spec is None: return None
    if not isinstance(spec, str) or not spec.strip(): raise CliError("BAD_ARGS", "align-template must be a SMILES or molfile path")
    s = spec.strip(); text = None
    if "M  END" in spec or "V2000" in spec or "V3000" in spec: text = spec
    else:
        p = Path(s)
        if p.is_file(): text = p.read_text(encoding="utf-8", errors="replace")
    mol = None
    if text is not None:
        t = text.lstrip("\ufeff").split("$$$$")[0].rstrip("\r\n\t ")
        try: mol = Chem.MolFromMolBlock(t, sanitize=True, removeHs=False)
        except Exception: mol = None
        if mol is None:
            lines = [x.strip() for x in t.splitlines() if x.strip()]
            if len(lines) == 1: mol = Chem.MolFromSmiles(lines[0])
    else: mol = Chem.MolFromSmiles(s)
    if mol is None: raise CliError("INVALID_ALIGN_TEMPLATE", f"cannot parse --align-template as SMILES or molfile: {s[:120]}")
    if mol.GetNumConformers() == 0: rdDepictor.Compute2DCoords(mol)
    return mol

def _prepare_render_mol(smiles, align_template, rotate, flip_x, flip_y):
    from rdkit.Chem import rdDepictor
    if not isinstance(smiles, str) or not smiles.strip(): raise CliError("INVALID_SMILES", "smiles must be a non-empty string", {"valid": False})
    mol = Chem.MolFromSmiles(smiles.strip())
    if mol is None: raise CliError("INVALID_SMILES", f"RDKit rejected smiles: {smiles}", {"valid": False})
    rdDepictor.SetPreferCoordGen(True)
    canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
    template = _load_align_template(align_template); aligned = False
    if template is not None:
        try:
            if rotate or flip_x or flip_y: _transform_coords(template, rotate, flip_x, flip_y)
            rdDepictor.GenerateDepictionMatching2DStructure(mol, template); aligned = True
        except Exception as exc: raise CliError("TEMPLATE_MISMATCH", f"align template does not match the candidate: {exc}")
    else:
        rdDepictor.Compute2DCoords(mol)
        if rotate or flip_x or flip_y: _transform_coords(mol, rotate, flip_x, flip_y)
    for a in mol.GetAtoms(): a.SetAtomMapNum(0)
    conf = mol.GetConformer(); conf.Set3D(False)
    molblock = Chem.MolToMolBlock(mol, forceV3000=False, kekulize=True)
    return mol, molblock, canonical, aligned

def _rdkit_png(mol):
    from rdkit.Chem.Draw import rdMolDraw2D
    conf = mol.GetConformer(); xs = [conf.GetAtomPosition(i).x for i in range(mol.GetNumAtoms())]; ys = [conf.GetAtomPosition(i).y for i in range(mol.GetNumAtoms())]
    w = int(max(520, min(2000, (max(xs) - min(xs)) * 44 + 120))); h = int(max(380, min(1600, (max(ys) - min(ys)) * 44 + 120)))
    drawer = rdMolDraw2D.MolDraw2DCairo(w, h); opts = drawer.drawOptions(); opts.clearBackground = True; opts.bondLineWidth = 2.0
    rdMolDraw2D.PrepareAndDrawMolecule(drawer, mol); drawer.FinishDrawing()
    return drawer.GetDrawingText()

def _trim_white(im, pad=16):
    from PIL import Image, ImageChops
    im = im.convert("RGB")
    diff = ImageChops.difference(im, Image.new("RGB", im.size, (255, 255, 255))).convert("L")
    box = diff.point(lambda v: 255 if v > 10 else 0).getbbox()
    if box is None: raise CliError("RENDER_EMPTY", "rendered image is blank")
    l, t, r, b = box
    return im.crop((max(0, l - pad), max(0, t - pad), min(im.width, r + pad), min(im.height, b + pad)))

def _upscale_view(im):
    from PIL import Image
    factor = max(1, min(3, math.ceil(360 / max(1, im.height))))
    if factor > 1: im = im.resize((im.width * factor, im.height * factor), Image.LANCZOS)
    return im

def _view_font(size, text=""):
    from PIL import ImageFont
    names = ([r"C:\Windows\Fonts\msyh.ttc", r"C:\Windows\Fonts\arial.ttf", "arial.ttf", "DejaVuSans.ttf"] if any(ord(c) > 127 for c in (text or ""))
             else [r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\msyh.ttc", "arial.ttf", "DejaVuSans.ttf"])
    for name in names:
        try: return ImageFont.truetype(name, size)
        except Exception: pass
    try: return ImageFont.load_default(size=size)
    except Exception: return ImageFont.load_default()

def _compose_compare(orig, rend, label, renderer):
    from PIL import Image, ImageDraw
    H = min(640, max(360, orig.height, rend.height))
    def fit(im):
        w = max(1, int(round(im.width * H / im.height)))
        return im.resize((w, H), Image.LANCZOS) if im.size != (w, H) else im
    left = fit(orig); right = fit(rend)
    caption = "Original Crop | Ketcher Render" if renderer == "ketcher" else "Original Crop | RDKit Render"
    header = (str(label).strip() + " | " + caption) if label else caption
    pad = 16; gap = 16; font = _view_font(max(15, min(24, H // 16)), header)
    probe = ImageDraw.Draw(Image.new("RGB", (10, 10))); tb = probe.textbbox((0, 0), header, font=font); tw = tb[2] - tb[0]; th = tb[3] - tb[1]
    top = 12; header_h = th + 24
    W = max(pad * 2 + left.width + gap + right.width, pad * 2 + tw)
    out = Image.new("RGB", (W, header_h + H + pad), (255, 255, 255)); draw = ImageDraw.Draw(out)
    draw.text(((W - tw) // 2, top - tb[1]), header, fill=(25, 25, 25), font=font)
    x0 = pad; y0 = header_h; x1 = x0 + left.width + gap
    out.paste(left, (x0, y0)); out.paste(right, (x1, y0))
    draw.rectangle([x0 - 1, y0 - 1, x0 + left.width, y0 + H], outline=(190, 190, 190), width=1)
    draw.rectangle([x1 - 1, y0 - 1, x1 + right.width, y0 + H], outline=(190, 190, 190), width=1)
    draw.line([(x0 + left.width + gap // 2, y0), (x0 + left.width + gap // 2, y0 + H)], fill=(210, 210, 210), width=1)
    return out

def _render_mol_config(opts):
    smiles = opts.get("smiles"); out_spec = opts.get("out")
    if not isinstance(smiles, str) or not smiles.strip(): raise CliError("INVALID_SMILES", "smiles must be a non-empty string", {"valid": False})
    if not isinstance(out_spec, str) or not out_spec.strip(): raise CliError("BAD_ARGS", "out is required")
    out_path = Path(out_spec).resolve()
    if _in_prod_tree(out_path): raise CliError("PRODUCTION_DIR_FORBIDDEN", f"refusing to write rendered output into production tree: {PROD_DB.parent}", {"out": str(out_path)})
    renderer = str(opts.get("renderer") or "ketcher").strip().lower()
    if renderer not in ("ketcher", "rdkit"): raise CliError("BAD_RENDERER", f"renderer must be ketcher or rdkit, got: {renderer}")
    rotate = _render_rotate(opts.get("rotate")); flip_x = bool(opts.get("flip_x")); flip_y = bool(opts.get("flip_y"))
    align_template = opts.get("align_template"); compare_crop = opts.get("compare_crop"); label = opts.get("label")
    if label is not None: label = str(label)
    if compare_crop is not None and not isinstance(compare_crop, str): raise CliError("BAD_ARGS", "compare-crop must be a PNG path")
    mol, molblock, canonical, aligned = _prepare_render_mol(smiles, align_template, rotate, flip_x, flip_y)
    return {"out_path": out_path, "renderer": renderer, "rotate": rotate, "flip_x": flip_x, "flip_y": flip_y,
            "align_template": align_template, "compare_crop": compare_crop, "label": label,
            "ketcher_dir": _resolve_ketcher_dir(opts.get("ketcher_dir")), "mol": mol, "molblock": molblock,
            "canonical": canonical, "aligned": aligned}

def _finish_render(cfg, png):
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(png)) as raw: raw.load(); im = raw.convert("RGB")
    except Exception as exc: raise CliError("RENDER_IMAGE_INVALID", f"{type(exc).__name__}: {exc}")
    trimmed = _trim_white(im); cc = cfg.get("compare_crop")
    if cc:
        cp = Path(cc)
        if not cp.is_file(): raise CliError("COMPARE_CROP_NOT_FOUND", f"compare-crop image not found: {cc}")
        try:
            with Image.open(cp) as raw: raw.load(); orig = raw.convert("RGB")
        except Exception as exc: raise CliError("COMPARE_CROP_INVALID", f"{type(exc).__name__}: {exc}")
        final = _compose_compare(orig, trimmed, cfg.get("label"), cfg["renderer"])
    else: final = _upscale_view(trimmed)
    out = cfg["out_path"]; out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + "." + uuid.uuid4().hex[:8] + ".tmp.png")
    try: final.save(tmp, format="PNG"); os.replace(tmp, out)
    finally: tmp.unlink(missing_ok=True)
    return {"out_path": str(out), "renderer": cfg["renderer"], "aligned": bool(cfg["aligned"]), "compared": bool(cc),
            "width": final.width, "height": final.height, "sha256": sha256_file(out), "canonical_smiles": cfg["canonical"], "label": cfg.get("label")}

def _cmd_render_mol(args):
    base = {k: getattr(args, k) for k in ("align_template", "rotate", "flip_x", "flip_y", "label", "renderer", "ketcher_dir", "compare_crop")}
    if args.batch is not None:
        items = _load_batch(args.batch); results = [None] * len(items); session = None; kerr = None
        try:
            for i, item in enumerate(items):
                try:
                    if not isinstance(item, dict): raise CliError("INVALID_BATCH_ITEM", "batch item must be a JSON object")
                    opts = dict(base)
                    for k, v in item.items():
                        if v is not None: opts[k.replace("-", "_")] = v
                    cfg = _render_mol_config(opts)
                    if cfg["renderer"] == "ketcher":
                        if kerr is not None: raise kerr
                        if session is None:
                            candidate = _KetcherSession(cfg["ketcher_dir"])
                            try: candidate.start()
                            except Exception as exc: candidate.close(); kerr = _ketch_error(exc); raise kerr
                            session = candidate
                        try: png = session.render(cfg["molblock"])
                        except Exception as exc: raise _ketch_error(exc)
                    else: png = _rdkit_png(cfg["mol"])
                    results[i] = _ok_result(i, item, _finish_render(cfg, png))
                except Exception as exc: results[i] = _error_result(i, item, exc)
        finally:
            if session is not None: session.close()
        return _batch_summary(results)
    if args.smiles is None: raise CliError("BAD_ARGS", "--smiles is required")
    if not args.out: raise CliError("BAD_ARGS", "--out is required")
    opts = dict(base); opts["smiles"] = args.smiles; opts["out"] = args.out
    cfg = _render_mol_config(opts)
    if cfg["renderer"] == "ketcher":
        session = _KetcherSession(cfg["ketcher_dir"])
        try:
            try: session.start()
            except Exception as exc: raise _ketch_error(exc)
            try: png = session.render(cfg["molblock"])
            except Exception as exc: raise _ketch_error(exc)
        finally: session.close()
    else: png = _rdkit_png(cfg["mol"])
    return _finish_render(cfg, png)

# 11. P6 chemistry tools: formula-delta, bridge-check, abbrev-library
def _cmd_formula_delta(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            payload = {}
            nested = item.get("hrms_result")
            if isinstance(nested, dict):
                payload.update(nested)
            payload.update({k: v for k, v in item.items() if k != "hrms_result"})
            hrms_like = any(payload.get(k) is not None for k in (
                "status", "formula_relation", "mass_match", "formula_match", "calc_mz",
                "delta_ppm", "delta_da", "adduct")) or (
                payload.get("calc_formula") is not None and payload.get("candidate_formula") is None)
            if hrms_like:
                kwargs = {"hrms_result": payload}
                if payload.get("observed_formula") is None and args.observed_formula is not None:
                    kwargs["observed_formula"] = args.observed_formula
                has_candidate = any(payload.get(k) is not None for k in (
                    "candidate_formula", "calc_formula", "candidate_smiles", "smiles"))
                if not has_candidate:
                    for key in ("candidate_formula", "calc_formula", "candidate_smiles", "smiles"):
                        value = getattr(args, key, None)
                        if value is not None:
                            kwargs[key] = value
                            break
            else:
                kwargs = {
                    "observed_formula": payload.get("observed_formula"),
                    "candidate_formula": payload.get("candidate_formula"),
                    "candidate_smiles": payload.get("candidate_smiles"),
                    "smiles": payload.get("smiles"),
                    "calc_formula": payload.get("calc_formula"),
                }
                if kwargs["observed_formula"] is None and args.observed_formula is not None:
                    kwargs["observed_formula"] = args.observed_formula
                has_candidate = any(kwargs.get(k) is not None for k in (
                    "candidate_formula", "calc_formula", "candidate_smiles", "smiles"))
                if not has_candidate:
                    for key in ("candidate_formula", "calc_formula", "candidate_smiles", "smiles"):
                        value = getattr(args, key, None)
                        if value is not None:
                            kwargs[key] = value
                            break
            return p6_tools.formula_delta(**kwargs)
        return _run_batch(items, one)
    if args.observed_formula is None:
        raise CliError("BAD_ARGS", "--observed-formula is required")
    cand_smiles = args.smiles if args.smiles is not None else args.candidate_smiles
    if args.candidate_formula is None and args.calc_formula is None and cand_smiles is None:
        raise CliError("BAD_ARGS", "formula-delta requires --candidate-formula/--calc-formula or --smiles")
    return p6_tools.formula_delta(args.observed_formula, args.candidate_formula,
                                  smiles=cand_smiles, calc_formula=args.calc_formula)

def _bridge_smiles_value(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("smiles", "candidate_smiles", "target_smiles", "canonical_smiles", "input_smiles"):
            if isinstance(value.get(key), str):
                return value[key]
    if isinstance(value, (list, tuple)) and len(value) == 1 and isinstance(value[0], str):
        return value[0]
    return None

def _cmd_bridge_check(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            cand = _bridge_smiles_value(item.get("candidate"))
            if cand is None or not cand.strip():
                cand = _bridge_smiles_value(item.get("candidate_smiles"))
            if cand is None or not cand.strip():
                cand = _bridge_smiles_value(item.get("smiles"))
            tgt = _bridge_smiles_value(item.get("target"))
            if tgt is None or not tgt.strip():
                tgt = _bridge_smiles_value(item.get("target_smiles"))
            if not isinstance(cand, str) or not cand.strip():
                raise CliError("BAD_ARGS", "candidate (or candidate_smiles / candidate.smiles) is required")
            if not isinstance(tgt, str) or not tgt.strip():
                raise CliError("BAD_ARGS", "target (or target_smiles / target.smiles) is required")
            return p6_tools.bridge_check(cand, tgt)
        return _run_batch(items, one)
    if args.candidate is None or args.target is None:
        raise CliError("BAD_ARGS", "--candidate and --target are required")
    return p6_tools.bridge_check(args.candidate, args.target)

def _cmd_abbrev_library(args):
    fmt = (getattr(args, "format", None) or "json").lower()
    query = args.query
    entries = p6_tools.list_abbrevs(query=query)
    total = len(p6_tools.ORGANIC_ABBREV_LIBRARY)
    if fmt == "compact":
        keep = ("name", "expansion", "fragment", "category", "aliases", "needs_context", "abbrev")
        entries = [{k: e.get(k) for k in keep} for e in entries]
    return {
        "format": fmt,
        "query": query,
        "count": len(entries),
        "total": total,
        "concrete_total": sum(1 for e in p6_tools.ORGANIC_ABBREV_LIBRARY if e.get("fragment")),
        "context_only_total": sum(1 for e in p6_tools.ORGANIC_ABBREV_LIBRARY if e.get("needs_context")),
        "entries": entries,
    }

# 12. P6-C: diff-endpoints / stereo-audit / step-verify --batch
def _cmd_diff_endpoints(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            return p6c_tools.diff_endpoints(item.get("start_smiles") or item.get("start") or item.get("prev_smiles"),
                                            item.get("end_smiles") or item.get("end") or item.get("next_smiles"))
        return _run_batch(items, one)
    if not args.start_smiles or not args.end_smiles:
        raise CliError("BAD_ARGS", "--start-smiles and --end-smiles are required")
    return p6c_tools.diff_endpoints(args.start_smiles, args.end_smiles)

def _cmd_stereo_audit(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            return p6c_tools.stereo_audit(item.get("smiles"), item.get("text") or item.get("stereo_text"))
        return _run_batch(items, one)
    if not args.smiles:
        raise CliError("BAD_ARGS", "--smiles is required")
    return p6c_tools.stereo_audit(args.smiles, args.text)

def _cmd_step_verify(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            return p6c_tools.step_verify(item)
        return _run_batch(items, one)
    item = {"prev_smiles": args.prev_smiles, "next_smiles": args.next_smiles,
            "reaction_type": args.reaction_type, "reagents": args.reagents or [],
            "site_hint": args.site_hint, "text": args.text,
            "target_smiles": args.target_smiles, "is_terminal": bool(args.is_terminal)}
    return p6c_tools.step_verify(item)


def _build_parser():
    p = _Parser(prog="python -m chemex.tool_cli", description="Stateless deterministic ChemEx tools; each command prints one JSON object.")
    sp = p.add_subparsers(dest="command", required=True, parser_class=_Parser)
    s = sp.add_parser("inspect-pdf"); s.add_argument("--pdf", required=True); s.add_argument("--si-pdf"); s.add_argument("--cache-dir"); s.set_defaults(func=_cmd_inspect)
    s = sp.add_parser("render-crop"); s.add_argument("--pdf"); s.add_argument("--page", type=int); s.add_argument("--bbox"); s.add_argument("--zoom", type=float, default=2.5); s.add_argument("--out"); s.add_argument("--batch"); s.set_defaults(func=_cmd_render)
    s = sp.add_parser("ocsr"); s.add_argument("--image"); s.add_argument("--cache-db"); s.add_argument("--batch"); s.set_defaults(func=_cmd_ocsr)
    s = sp.add_parser("verify-chem"); s.add_argument("--smiles"); s.add_argument("--abbrev", action="append", default=[]); s.add_argument("--reactants"); s.add_argument("--batch"); s.set_defaults(func=_cmd_verify)
    s = sp.add_parser("opsin"); s.add_argument("--name"); s.add_argument("--timeout", type=float, default=5.0); s.add_argument("--cache-db"); s.add_argument("--batch"); s.set_defaults(func=_cmd_opsin)
    s = sp.add_parser("check-hrms"); s.add_argument("--smiles"); s.add_argument("--observed-mz", type=float); s.add_argument("--adduct", default="[M+H]+"); s.add_argument("--observed-formula"); s.add_argument("--ppm-tol", type=float, default=5.0); s.add_argument("--no-electron-correction", dest="electron_correction", action="store_false", default=True); s.add_argument("--cache-db"); s.add_argument("--batch"); s.set_defaults(func=_cmd_hrms)
    s = sp.add_parser("render-mol"); s.add_argument("--smiles"); s.add_argument("--out"); s.add_argument("--compare-crop"); s.add_argument("--align-template"); s.add_argument("--rotate", type=float, default=0.0); s.add_argument("--flip-x", action="store_true"); s.add_argument("--flip-y", action="store_true"); s.add_argument("--label"); s.add_argument("--renderer", default="ketcher"); s.add_argument("--ketcher-dir", default=str(DEFAULT_KETCHER_DIR)); s.add_argument("--batch"); s.set_defaults(func=_cmd_render_mol)
    s = sp.add_parser("save-candidate"); s.add_argument("--db", required=True); s.add_argument("--input"); s.add_argument("--batch"); s.set_defaults(func=_cmd_save)
    s = sp.add_parser("formula-delta", help="exact element delta (observed - candidate) with chemistry hints")
    s.add_argument("--observed-formula"); s.add_argument("--candidate-formula"); s.add_argument("--calc-formula"); s.add_argument("--smiles"); s.add_argument("--candidate-smiles"); s.add_argument("--batch"); s.set_defaults(func=_cmd_formula_delta)
    s = sp.add_parser("bridge-check", help="dual-anchor structure closure with RDKit stereo checks")
    s.add_argument("--candidate"); s.add_argument("--target"); s.add_argument("--batch"); s.set_defaults(func=_cmd_bridge_check)
    s = sp.add_parser("abbrev-library", help="searchable organic abbreviation / protecting-group library")
    s.add_argument("--query"); s.add_argument("--format", choices=["json", "compact"], default="json"); s.set_defaults(func=_cmd_abbrev_library)
    s = sp.add_parser("diff-endpoints", help="RDKit MCS endpoint differ: locked core, formula/functional-group/stereo changes")
    s.add_argument("--start-smiles"); s.add_argument("--end-smiles"); s.add_argument("--batch"); s.set_defaults(func=_cmd_diff_endpoints)
    s = sp.add_parser("stereo-audit", help="RDKit stereo completeness audit (unassigned centers/double bonds + text hints)")
    s.add_argument("--smiles"); s.add_argument("--text"); s.add_argument("--batch"); s.set_defaults(func=_cmd_stereo_audit)
    s = sp.add_parser("step-verify", help="RDKit step-wise verification: valence, stereo lock, transformation rule, stereo audit, endpoint closure")
    s.add_argument("--prev-smiles"); s.add_argument("--next-smiles"); s.add_argument("--reaction-type"); s.add_argument("--reagents", nargs="*")
    s.add_argument("--site-hint", nargs="*"); s.add_argument("--text"); s.add_argument("--target-smiles"); s.add_argument("--is-terminal", action="store_true"); s.add_argument("--batch"); s.set_defaults(func=_cmd_step_verify)
    return p

def main(argv=None):
    try:
        args = _build_parser().parse_args(argv); _emit(args.func(args)); return 0
    except (CliError, p6_tools.P6ToolError) as exc:
        _emit({"error_code": exc.code, "message": str(exc), **exc.extra}); return 1
    except Exception as exc:
        _emit({"error_code": type(exc).__name__.upper(), "message": str(exc)}); return 1

if __name__ == "__main__":
    raise SystemExit(main())
