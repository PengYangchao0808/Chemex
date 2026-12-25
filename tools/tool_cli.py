from __future__ import annotations
from chemex.tools import cache, formula as p6_tools, hrms
import argparse, base64, hashlib, json, math, mimetypes, os, re, shutil, socket, sqlite3, subprocess, tempfile, threading, time, uuid
from collections import Counter
from pathlib import Path
from rdkit import Chem
from rdkit.Chem import Descriptors, rdMolDescriptors
from chemex.tools import vision_molparser as vm
from chemex.tools.parsers import docling_adapter as da, scheme_filter as sf
from chemex.tools.util import sha256_file
from chemex.paths import prod_db, state_root


ROOT = Path(__file__).resolve().parents[3]
PROD_DB = prod_db()
SCRATCH = ROOT / ".cache" / "chemex"
DEFAULT_CACHE_DIR = SCRATCH / "cache"; DEFAULT_CACHE_DB = SCRATCH / "tool_cache.sqlite3"
DEFAULT_KETCHER_DIR = ROOT / "data" / "assets" / "chemex" / "legacy_ketcher"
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
    if _in_prod_tree(cache_dir) and not cache_dir.is_relative_to(state_root()): raise CliError("PRODUCTION_DIR_FORBIDDEN", f"cache-dir must not be under production data root: {PROD_DB.parent}")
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
    from chemex.tools.tool_cache import ToolCache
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
    from chemex.tools.tool_cache import ToolCache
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
    fmap_all = {}
    for g in groups:
        frag = g["frag"]; fdum = set(g.get("dummies") or []); anchors = []
        for tid, fid in g["ends"]:
            bonds = list(mol.GetAtomWithIdx(tid).GetBonds())
            if len(bonds) != 1: raise CliError("UNSUPPORTED_DUMMY", f"dummy atom {tid} must have exactly one bond")
            b0 = bonds[0]; anchor = b0.GetOtherAtomIdx(tid); bdir = b0.GetBondDir()
            if bdir in (Chem.BondDir.ENDUPRIGHT, Chem.BondDir.ENDDOWNRIGHT) and b0.GetBeginAtomIdx() != anchor:
                bdir = Chem.BondDir.ENDDOWNRIGHT if bdir == Chem.BondDir.ENDUPRIGHT else Chem.BondDir.ENDUPRIGHT
            anchors.append((anchor, b0.GetBondType(), bdir, fid))
        fmap = {}
        for a in frag.GetAtoms():
            if a.GetIdx() not in fdum: fmap[a.GetIdx()] = rw.AddAtom(Chem.Atom(a))
        fmap_all.update((tid, fmap[fid]) for tid, fid in g["ends"] if fid in fmap)
        for b in frag.GetBonds():
            i, j = b.GetBeginAtomIdx(), b.GetEndAtomIdx()
            if i in fmap and j in fmap:
                rw.AddBond(fmap[i], fmap[j], b.GetBondType())
                try: rw.GetBondBetweenAtoms(fmap[i], fmap[j]).SetBondDir(b.GetBondDir())
                except Exception: pass
        for anchor, order, bdir, fid in anchors:
            if anchor not in old_to_new or fid not in fmap: raise CliError("BAD_ABBREV", "fragment attachment atom is invalid")
            nb_idx = rw.AddBond(old_to_new[anchor], fmap[fid], order) - 1
            if bdir != Chem.BondDir.NONE:
                try: rw.GetBondWithIdx(nb_idx).SetBondDir(bdir)
                except Exception: pass
    # Preserve tetrahedral chirality when dummy removal changes bond order around a chiral anchor.
    for old_idx, new_idx in old_to_new.items():
        orig_at = mol.GetAtomWithIdx(old_idx)
        ct = orig_at.GetChiralTag()
        if ct not in (Chem.ChiralType.CHI_TETRAHEDRAL_CW, Chem.ChiralType.CHI_TETRAHEDRAL_CCW):
            continue
        old_nbrs = [fmap_all.get(nb.GetIdx(), old_to_new.get(nb.GetIdx())) for nb in orig_at.GetNeighbors()]
        new_nbrs = [nb.GetIdx() for nb in rw.GetAtomWithIdx(new_idx).GetNeighbors()]
        if len(old_nbrs) == len(new_nbrs) and set(old_nbrs) == set(new_nbrs) and old_nbrs != new_nbrs:
            pos = {v: k for k, v in enumerate(old_nbrs)}
            perm = [pos[v] for v in new_nbrs]
            inversions = sum(1 for i in range(len(perm)) for j in range(i + 1, len(perm)) if perm[i] > perm[j])
            if inversions % 2 == 1:
                rw.GetAtomWithIdx(new_idx).InvertChirality()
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
    from chemex.tools import tool_cache as agent_tools
    return agent_tools._opsin_runtime()
def _opsin_cache_conn(cache_path):
    from chemex.tools import tool_cache as agent_tools
    return agent_tools._opsin_cache_conn(cache_path)
def _opsin_cache_identity():
    from chemex.tools.tool_cache import opsin_jar
    jar = opsin_jar()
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
    from chemex.tools import tool_cache as agent_tools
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
    from chemex.tools import tool_cache as agent_tools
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
                   adduct_rule_version=None, normalization_version=None,
                   calcd_mz=None, match_isotopes=True, include_isotope_extensions=False,
                   marginal_ppm=10.0) -> str:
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
               "calcd_mz": _hrms_cache_num(calcd_mz) if calcd_mz is not None else None,
               "ppm_tol": _hrms_cache_num(ppm_tol),
               "marginal_ppm": _hrms_cache_num(marginal_ppm) if marginal_ppm is not None else None,
               "match_isotopes": bool(match_isotopes),
               "include_isotope_extensions": bool(include_isotope_extensions),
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
                    normalization_version=None, cache_key=None, cache_hit=False,
                    calcd_mz=None, match_isotopes=True, include_isotope_extensions=False,
                    marginal_ppm=10.0, detect_author_typo=True):
    observed_mz = _hrms_mz(observed_mz); ppm_tol = _hrms_tol(ppm_tol)
    if not isinstance(smiles, str) or not smiles.strip(): raise CliError("INVALID_SMILES", "smiles must be a non-empty string", {"valid": False})
    try: info = hrms.formula_and_exact_mass(smiles)
    except (ValueError, TypeError) as exc: raise CliError("INVALID_SMILES", str(exc), {"valid": False})
    adduct = hrms.parse_adduct(adduct_text)
    if not adduct or not adduct.get("adduct_known") or adduct.get("adduct_formula_shift") is None: raise CliError("INVALID_ADDUCT", f"unsupported adduct: {adduct_text}")
    mult = int(adduct.get("adduct_mult") or 1)
    counts = Counter({el: int(n) * mult for el, n in info["atom_counts"].items()})
    for el, n in adduct["adduct_formula_shift"].items(): counts[el] += int(n)
    if any(n < 0 for n in counts.values()): raise CliError("ADDUCT_NOT_APPLICABLE", f"adduct {adduct_text} removes atoms not in neutral formula")
    counts = {el: int(n) for el, n in counts.items() if n}; calc_formula = hrms._hill_formula(counts)
    charge = int(adduct.get("adduct_charge") or 1); z = abs(charge) or 1
    ion_mass = float(info["neutral_exact_mass"]) * mult + float(adduct.get("adduct_mass_shift") or 0.0)
    calc_mz_uncorrected = ion_mass / z
    calc_mz = (ion_mass - charge * ELECTRON_MASS) / z if electron_correction else calc_mz_uncorrected
    monoisotopic_calc_mz = calc_mz
    delta_da = observed_mz - calc_mz; delta_ppm = delta_da / calc_mz * 1e6; mass_match = abs(delta_ppm) <= ppm_tol
    isotope_peak = None; isotope_shift_da = None; isotope_expected_mz = None
    if not mass_match and match_isotopes:
        iso_hits = []
        for peak in hrms.candidate_isotope_peaks(counts, monoisotopic_calc_mz, charge, include_extensions=include_isotope_extensions):
            pmz = float(peak["mz"])
            dd = observed_mz - pmz
            dp = dd / pmz * 1e6
            if abs(dp) <= ppm_tol:
                iso_hits.append((abs(dp), peak, pmz, dd, dp))
        if iso_hits:
            _, peak, pmz, dd, dp = min(iso_hits, key=lambda x: x[0])
            isotope_peak = peak["isotope_peak"]
            isotope_shift_da = float(peak["mass_shift_da"])
            isotope_expected_mz = pmz
            calc_mz = pmz
            delta_da = dd
            delta_ppm = dp
            mass_match = True
    formula_match = None; formula_relation = None; obs = None
    if observed_formula:
        obs = hrms.parse_formula(observed_formula)
        if obs is None: raise CliError("INVALID_FORMULA", f"cannot parse --observed-formula: {observed_formula}")
        if obs == counts: formula_match, formula_relation = True, "ion"
        elif obs == info["atom_counts"]: formula_match, formula_relation = True, "neutral"
        else: formula_match, formula_relation = False, "mismatch"
    calcd_val = None
    if calcd_mz not in (None, ""):
        try:
            v = float(calcd_mz)
            if math.isfinite(v) and v > 0:
                calcd_val = v
        except (TypeError, ValueError):
            calcd_val = None
    calcd_delta_ppm = None; obs_formula_expected_mz = None; obs_formula_calcd_ppm = None
    marginal_mass = False; author_si_formula_typo = False
    if mass_match and formula_match is not False:
        status = "MATCH"
    elif (
        mass_match
        and formula_match is False
        and detect_author_typo
        and obs is not None
        and calcd_val is not None
    ):
        calcd_delta_ppm = (calcd_val - calc_mz) / calc_mz * 1e6
        if abs(calcd_delta_ppm) <= ppm_tol:
            consistent, obs_formula_expected_mz, obs_formula_calcd_ppm = hrms._check_formula_self_consistent(
                obs, adduct.get("adduct_formula_shift"), charge, calcd_val, ppm_tol, bool(electron_correction)
            )
            if not consistent:
                status = "AUTHOR_SI_FORMULA_TYPO"
                author_si_formula_typo = True
            else:
                status = "MISMATCH"
        else:
            status = "MISMATCH"
    elif (
        not mass_match
        and formula_match is not False
        and marginal_ppm is not None
        and float(marginal_ppm) > float(ppm_tol)
        and float(ppm_tol) >= 5.0
        and abs(delta_ppm) <= float(marginal_ppm)
    ):
        status = "MARGINAL_MASS"
        marginal_mass = True
    else:
        status = "MISMATCH"
    versions = hrms_cache_versions(electron_correction_version=electron_correction_version,
                                  adduct_rule_version=adduct_rule_version,
                                  normalization_version=normalization_version)
    result = {
        "status": status, "calc_formula": calc_formula, "calc_mz": round(calc_mz, 6),
        "calc_mz_uncorrected": round(calc_mz_uncorrected, 6),
        "monoisotopic_calc_mz": round(monoisotopic_calc_mz, 6),
        "charge": charge, "adduct_mult": mult, "electron_correction": bool(electron_correction),
        "delta_da": round(delta_da, 6), "delta_ppm": round(delta_ppm, 3),
        "observed_mz": observed_mz, "observed_formula": observed_formula,
        "calcd_mz": calcd_val, "calcd_delta_ppm": round(calcd_delta_ppm, 3) if calcd_delta_ppm is not None else None,
        "formula_match": formula_match, "formula_relation": formula_relation,
        "mass_match": mass_match, "ppm_tol": ppm_tol, "adduct": adduct_text,
        "isotope_peak": isotope_peak,
        "isotope_shift_da": round(isotope_shift_da, 6) if isotope_shift_da is not None else None,
        "isotope_expected_mz": round(isotope_expected_mz, 6) if isotope_expected_mz is not None else None,
        "marginal_mass": marginal_mass, "author_si_formula_typo": author_si_formula_typo,
        "observed_formula_expected_mz": round(obs_formula_expected_mz, 6) if obs_formula_expected_mz is not None else None,
        "observed_formula_calcd_delta_ppm": round(obs_formula_calcd_ppm, 3) if obs_formula_calcd_ppm is not None else None,
        "neutral_formula": info["neutral_formula"], "neutral_exact_mass": info["neutral_exact_mass"],
    }
    key = cache_key or hrms_cache_key(smiles, observed_mz, adduct_text, observed_formula, ppm_tol, electron_correction,
                                      electron_correction_version=electron_correction_version,
                                      adduct_rule_version=adduct_rule_version,
                                      normalization_version=normalization_version,
                                      calcd_mz=calcd_val, match_isotopes=match_isotopes,
                                      include_isotope_extensions=include_isotope_extensions,
                                      marginal_ppm=marginal_ppm)
    result.update({"cache_hit": bool(cache_hit), "cache_key": key,
                   "cache_versions": versions, "versions": dict(versions),
                   "electron_correction_version": versions["electron_correction"],
                   "adduct_rule_version": versions["adduct_rules"]})
    # P6: on any MISMATCH/typo with comparable formulas attach the exact element
    # difference + chemistry hints.
    if status in ("MISMATCH", "AUTHOR_SI_FORMULA_TYPO"):
        formula_delta = p6_tools.formula_delta_for_hrms(result)
        if formula_delta is not None:
            result["formula_delta"] = formula_delta
    return result
def check_hrms_cached(store, smiles, observed_mz, adduct_text="[M+H]+", observed_formula=None, ppm_tol=5.0,
                      electron_correction=True, *, electron_correction_version=None,
                      adduct_rule_version=None, normalization_version=None,
                      calcd_mz=None, match_isotopes=True, include_isotope_extensions=False,
                      marginal_ppm=10.0):
    """Compute one check-hrms result through an optional ToolCache (namespace check_hrms)."""
    key = hrms_cache_key(smiles, observed_mz, adduct_text, observed_formula, ppm_tol, electron_correction,
                         electron_correction_version=electron_correction_version,
                         adduct_rule_version=adduct_rule_version,
                         normalization_version=normalization_version,
                         calcd_mz=calcd_mz, match_isotopes=match_isotopes,
                         include_isotope_extensions=include_isotope_extensions,
                         marginal_ppm=marginal_ppm)
    if store is not None:
        cached = store.get_json(HRMS_CACHE_NAMESPACE, key)
        if isinstance(cached, dict) and cached.get("cache_key") == key:
            out = dict(cached)
            out["cache_hit"] = True
            out["cache_key"] = key
            if "formula_delta" not in out:
                formula_delta = p6_tools.formula_delta_for_hrms(out)
                if formula_delta is not None:
                    out["formula_delta"] = formula_delta
            return out
    data = _check_hrms_one(smiles, observed_mz, adduct_text, observed_formula, ppm_tol, electron_correction,
                           electron_correction_version=electron_correction_version,
                           adduct_rule_version=adduct_rule_version,
                           normalization_version=normalization_version,
                           cache_key=key, cache_hit=False,
                           calcd_mz=calcd_mz, match_isotopes=match_isotopes,
                           include_isotope_extensions=include_isotope_extensions,
                           marginal_ppm=marginal_ppm)
    if store is not None:
        store.put_json(HRMS_CACHE_NAMESPACE, key, data)
    return data

def _cmd_hrms(args):
    from chemex.tools.tool_cache import ToolCache
    store = ToolCache(_cache_db(args.cache_db))
    try:
        if args.batch is not None:
            items = _load_batch(args.batch)
            def one(i, item):
                adduct = item["adduct"] if "adduct" in item else args.adduct
                formula = item.get("observed_formula", args.observed_formula)
                calcd = item.get("calcd_mz", item.get("calcd-mz", args.calcd_mz))
                tol_raw = item.get("ppm_tol", item.get("ppm-tol", args.ppm_tol))
                if tol_raw is None: tol_raw = args.ppm_tol
                marg_raw = item.get("marginal_ppm", item.get("marginal-ppm", args.marginal_ppm))
                mz_raw = item.get("observed_mz", item.get("observed-mz"))
                if mz_raw is None: raise CliError("BAD_ARGS", "observed_mz is required")
                return check_hrms_cached(
                    store, item.get("smiles"), mz_raw, adduct, formula, tol_raw, args.electron_correction,
                    calcd_mz=calcd,
                    match_isotopes=bool(item.get("match_isotopes", args.match_isotopes)),
                    include_isotope_extensions=bool(item.get("include_isotope_extensions", args.include_isotope_extensions)),
                    marginal_ppm=marg_raw,
                )
            return _run_batch(items, one)
        if args.smiles is None or args.observed_mz is None: raise CliError("BAD_ARGS", "--smiles and --observed-mz are required")
        return check_hrms_cached(
            store, args.smiles, args.observed_mz, args.adduct, args.observed_formula, args.ppm_tol, args.electron_correction,
            calcd_mz=args.calcd_mz, match_isotopes=args.match_isotopes,
            include_isotope_extensions=args.include_isotope_extensions, marginal_ppm=args.marginal_ppm,
        )
    finally:
        store.close()
