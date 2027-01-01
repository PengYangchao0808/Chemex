"""Offline, paper-scoped tools. No ledger writes or chemical decisions."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import closing
from functools import lru_cache
from pathlib import Path
import math
import json
import os
import re
import tempfile

from chemex.paths import ROOT, local_input
from chemex.tools import corpus_index as index, corpus_identity, tool_cli
from chemex.tools.tool_cache import ToolCache
from chemex.tools.util import read_json, write_json_atomic, sha256_file, sha256_json
from .unified import identity, redraw, visual
from .unified.sources import structure

CACHE = ROOT / ".cache/chemex"


def _seq(v):
    return [] if v is None else v if isinstance(v, list) else [v]


def _error(e):
    return {"error": f"{type(e).__name__}: {str(e)[:280]}"}


def _batch(fn, rows, workers, *, threads=False):
    if len(rows) <= 1 or workers == 1:
        return list(map(fn, rows))
    pool = ThreadPoolExecutor if threads else ProcessPoolExecutor
    with pool(min(len(rows), workers)) as executor:
        return list(executor.map(fn, rows))


def _result(rows, args, **extra):
    n = len(rows)
    start = max(0, int(args.get("cursor") or 0))
    stop = start + min(500, max(1, int(args.get("limit", 24))))
    errors = sum("error" in x for x in rows)
    return dict(items=rows[start:stop], total=n,
                next_cursor=stop if stop < n else None, proposal_only=True,
                status="error" if n and errors == n else "partial" if errors else "ok",
                errors=errors, **extra)


def _catalog(args, root):
    docs = defaultdict(list)
    for d in args.get("documents", []):
        docs[d.get("paper_id", args.get("paper_id"))].append(d)
    if args.get("pdf_path"):
        docs[args.get("paper_id")].append(args)
    if docs:
        return docs
    if "catalog" in args:
        catalog = local_input(args["catalog"], ROOT)
    elif (root / "catalog.json").is_file():
        catalog = root / "catalog.json"
    else:
        # Prefer a pinned local manifest. Legacy runs have identical inputs
        # but may list them using WSL paths in their (unused) scope files.
        catalog = max(CACHE.glob("*/catalog.json"), key=lambda p: p.stat().st_mtime_ns, default=None)
    if catalog:
        for paper in read_json(catalog):
            docs[paper["paper_id"]] = paper["docs"]
    if "catalog" not in args:
        for f in (root / "indexes").glob("*/documents.json"):
            saved = read_json(f)
            docs.setdefault(saved["paper_id"], saved["docs"])
    return docs


def _paper(pid):
    if not isinstance(pid, str) or not pid.strip():
        raise ValueError("paper_id required")
    return sha256_json(pid)[:24]


def _document(d):
    path = local_input(d.get("pdf_path") or d["input"], ROOT)
    if not path.is_absolute():
        path = ROOT / path
    digest = sha256_file(path)
    if d.get("sha256") and d["sha256"] != digest:
        raise ValueError("DOCUMENT_CHANGED")
    with index._pdf().open(path) as pdf:
        if not pdf.is_pdf or not len(pdf) or d.get("page_count", len(pdf)) != len(pdf):
            raise ValueError("invalid PDF or page count")
        return dict(sha256=digest, pdf_path=str(path.resolve()), page_count=len(pdf),
                    doc_type=d.get("doc_type", "main"), doc_id=d.get("doc_id") or digest[:16])


def _resolve(spec, docs):
    if "pdf_path" in spec:
        return _document(spec)
    matches = [d for pid in ([spec["paper_id"]] if "paper_id" in spec else docs)
               for d in docs.get(pid, ()) if spec.get("doc_id") in (None, d.get("doc_id"))]
    if len(matches) != 1:
        raise ValueError("missing or ambiguous document, supply paper_id and doc_id")
    return _document(matches[0])


def _prepare(job):
    pid, raw, root, tessdata = job
    try:
        base = root / "indexes" / _paper(pid)
        docs, failed = [], []
        for doc in raw:
            try:
                docs.append(_document(doc))
            except Exception as e:
                failed.append(dict(doc_id=doc.get("doc_id"), **_error(e)))
        if not docs or len({x["doc_id"] for x in docs}) != len(docs):
            raise ValueError(f"no available PDFs or duplicate doc_id: {failed}")
        td = Path(tessdata) if tessdata else None
        config = [index._pdf().VersionBind, sha256_file(td / "eng.traineddata") if td else None]
        directory = base / sha256_json([config, docs])[:24]
        stats = index.build(directory, [(pid, d) for d in docs], workers=1, tessdata=td)
        pages = index.lookup(directory, pid)
        gaps = [[p["doc"], p["page"], p["mode"]] for p in pages if len(p["body"]) < 120]
        names = [v for page in pages for v in identity.name_candidates(page)]
        manifest = dict(paper_id=pid, docs=docs, failed=failed, directory=str(directory), gaps=gaps)
        write_json_atomic(base / "documents.json", manifest)
        return dict(paper_id=pid, documents=docs, coverage_gaps=gaps, failed=failed,
                    stats=stats, names=names, handle=str(base / "documents.json"))
    except Exception as e:
        return dict(paper_id=pid, **_error(e))


def _prep(command, args, root, docs, workers):
    pids = _seq(args.get("paper_ids", args.get("paper_id"))) or list(docs)
    if command != "prep-batch" and len(pids) != 1:
        raise ValueError("select exactly one paper")
    jobs = [(pid, docs.get(pid, []), root, args.get("tessdata")) for pid in dict.fromkeys(pids)]
    rows = _batch(_prepare, jobs, workers)
    valid = [r for r in rows if "error" not in r]
    names = [v["name"] for r in valid for v in r["names"]]
    parsed = {}
    if command != "index-pdf" and names:
        parsed = {x["name"]: x for x in _names(names, root)}
    with closing(ToolCache(root / "mass.sqlite3")) as cache:
        for r in valid:
            pid = r["paper_id"]
            candidates = r.pop("names")
            for v in candidates:
                if v["name"] in parsed:
                    v.update(parsed[v["name"]])
                    if v.get("smiles") and v.get("adduct") and v.get("found"):
                        v["mass"] = _hrms(v, cache)
            windows = []
            if command != "index-pdf" and args.get("vision", True):
                for doc in r["documents"]:
                    windows.extend(_vision_doc(doc, args, root))
            data = dict(paper_id=pid, proposal_only=True, windows=windows, names=candidates)
            path = root / "navigation" / (sha256_json(data) + ".json")
            write_json_atomic(path, data)
            r.update(windows_path=str(path), candidate_names=len(candidates),
                     vision_warnings=[w["error"] for w in windows if "error" in w],
                     boxes=sum("bbox" in w for w in windows),
                     vision_hits=sum(bool(w.get("cache_hit")) for w in windows))
    return _result(rows, args, cache_hits=sum(r["stats"]["hits"] for r in valid),
                   pages=sum(r["stats"]["pages"] for r in valid))


def _search(args, root, workers):
    pid = args["paper_id"]
    manifest = read_json(root / "indexes" / _paper(pid) / "documents.json")
    terms = [str(x) for k in ("terms", "labels", "formula", "mz") for x in _seq(args.get(k))]
    k = min(100, max(1, int(args.get("top_k", 5))))

    def query(term):
        try:
            hits = index.lookup(local_input(manifest["directory"], ROOT), pid, term, k + 1)
            return [dict(term=term, evidence_id=sha256_json([pid, p["digest"], p["page"], p["excerpt"]]),
                         doc_id=p["doc"], page=p["page"], mode=p["mode"], bbox=json.loads(p["box"]),
                         bbox_kind="page", quote=p["excerpt"], ambiguous=len(hits) > 1)
                    for p in hits[:k]]
        except Exception as e:
            return [dict(term=term, **_error(e))]

    parts = _batch(query, list(dict.fromkeys(terms)), workers, threads=True)
    return _result([x for part in parts for x in part], args, uncovered_pages=manifest["gaps"],
                   unavailable_docs=manifest["failed"])


@lru_cache(maxsize=1)
def _engines(root, device, weights_id):
    from chemex.tools import vision_molparser as vm

    weights = vm._probe_weights()
    if not weights["weights_present"] or weights_id != weights["weights_digest"]:
        raise RuntimeError("MolParser weights unavailable offline")
    os.environ.update(HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1",
                      HF_HOME=str(root / "hf"), HF_MODULES_CACHE=str(root / "hf/modules"),
                      YOLO_CONFIG_DIR=str(root / "yolo"))
    from molparser.models.runtime import MolDetDetector, MolParserRecognizer

    return (MolDetDetector(Path(weights["detector_path"]), device=device, imgsz=1024, conf=0.49),
            MolParserRecognizer(str(Path(weights["recognizer_path"]).parent), device=device, max_length=384))


def _models(args):
    from chemex.tools import vision_molparser as vm

    weights = vm._probe_weights()
    if not weights["weights_present"]:
        raise RuntimeError("MolParser weights unavailable offline")
    device = args.get("device") or vm._preferred_device()
    return device, weights["weights_digest"]


def _vision_doc(d, args, root):
    from .unified import labels
    from .unified.graph import choose_number

    try:
        previous = Path(args.get("optical_cache", CACHE / "unified-104"))
        candidates, nums = None, {}
        if (previous / "optical.json").is_file():
            opt = read_json(previous / "optical.json")
            if d["sha256"] in opt["digests"]:
                key = sha256_json([opt["config"], d["sha256"]])
                candidates = visual.verified(previous / "vision" / f"{key}.json", key)
            if (previous / "numbers.json").is_file():
                ocr = read_json(previous / "numbers.json")
                key = sha256_json([ocr["config"], d["sha256"]])
                nums = visual.verified(previous / "numbers" / f"{key}.json", key) or {}
        hit = True
        if candidates is None:
            models = _models(args)
            key = sha256_json(["optical-doc-1", models, d["sha256"], index._pdf().VersionBind])
            path = root / "vision" / f"{key}.json"
            candidates = visual.verified(path, key)
            if candidates is None:
                with index._pdf().open(d["pdf_path"]) as pdf:
                    candidates = visual.infer(pdf, *_engines(root, *models), batch=8)
                if sha256_file(d["pdf_path"]) != d["sha256"]:
                    raise ValueError("DOCUMENT_CHANGED")
                write_json_atomic(path, dict(key=key, rows=candidates, checksum=sha256_json([key, candidates])))
                hit = False
        if not nums and args.get("tessdata"):
            td = Path(args["tessdata"])
            config = ["ocr-number-v1", sha256_file(td / "eng.traineddata"), index._pdf().VersionBind]
            labels.run_doc((d, root, td, config))
            key = sha256_json([config, d["sha256"]])
            nums = visual.verified(root / "numbers" / f"{key}.json", key) or {}
        rows = []
        for i, v in enumerate(candidates):
            ocr = visual.nearby(v["bbox"], nums.get(str(v["page"]), []))
            printed, scanned = choose_number(v["nearby"]), choose_number(ocr)
            ambiguous = bool(printed and scanned and printed != scanned)
            rows.append(dict(doc_id=d["doc_id"], visual_id=f'{d["doc_id"]}#{i}', page=v["page"],
                             bbox=v["bbox"], confidence=v["confidence"], nearby=v["nearby"], ocr_nearby=ocr,
                             label=None if ambiguous else printed or scanned, label_conflict=ambiguous,
                             smiles=structure(v.get("candidate")), cache_hit=hit, proposal_only=True))
        return rows
    except Exception as e:
        return [dict(doc_id=d["doc_id"], **_error(e))]


def _vision_crops(files, args, root):
    from PIL import Image
    from chemex.tools.util import sha256_bytes

    results, pending = {}, {}
    for i, filename in enumerate(files):
        try:
            with Image.open(filename) as im:
                image = im.convert("RGB")
            models = _models(args)
            key = sha256_json(["optical-crop-1", models, image.size, sha256_bytes(image.tobytes())])
            saved = root / "vision" / f"{key}.json"
            cached = visual.verified(saved, key)
            if cached is None:
                pending.setdefault(key, (saved, image, []))[2].append(i)
            else:
                results[i] = dict(**cached, cache_hit=True)
        except Exception as e:
            results[i] = _error(e)

    def infer(keys):
        try:
            _, recognizer = _engines(root, *models)
            from molparser.utils import postprocess_caption

            predictions = recognizer.recognize([pending[k][1] for k in keys])
            for k, pred in zip(keys, predictions, strict=True):
                path, image, indexes = pending[k]
                v = postprocess_caption(pred)
                candidate = None if v["markush"] or v["sru"] else structure(v["smi"])
                row = dict(smiles=candidate, confidence=None, bbox=[0, 0, *image.size], bbox_kind="pixels",
                           proposal_only=True, confidence_reason="pre_cropped_no_detector")
                write_json_atomic(path, dict(key=k, rows=row, checksum=sha256_json([k, row])))
                for idx in indexes:
                    results[idx] = dict(**row, cache_hit=False)
        except Exception as e:
            if len(keys) > 1:
                for k in keys:
                    infer([k])
            else:
                for idx in pending[keys[0]][2]:
                    results[idx] = _error(e)

    for start in range(0, len(pending), 8):
        infer(list(pending)[start:start + 8])
    return [dict(crop_path=filename, **results[i]) for i, filename in enumerate(files)]


def _vision(args, root, docs):
    out = _vision_crops(args.get("crop_paths", []), args, root)
    for pid in _seq(args.get("paper_ids", args.get("paper_id"))):
        if pid not in docs:
            out.append(dict(paper_id=pid, error="paper_id not found"))
        for raw in docs.get(pid, []):
            try:
                rows = _vision_doc(_document(raw), args, root)
                out.extend(dict(paper_id=pid, **row) for row in rows)
            except Exception as e:
                out.append(dict(paper_id=pid, **_error(e)))
    return _result(out, args, cache_hits=sum(bool(r.get("cache_hit")) for r in out))


def _names(names, root):
    jar = ROOT / "dsh-plugin-chemdata/_data/v015/opsin/opsin-cli.jar"
    ok, bad = [], []
    for name in names:
        if not isinstance(name, str) or not name.strip() or re.search(r"[\r\n\x00]", name):
            bad.append(dict(name=name, error="invalid OPSIN name"))
        elif name not in ok:
            ok.append(name)
    if not ok:
        return bad
    try:
        values, hits = corpus_identity.parse_names(root, ok, jar)
        return bad + [dict(name=k, smiles=v, opsin_status="parsed" if v else "unparsed",
                           cache_hit=i < hits) for i, (k, v) in enumerate(values.items())]
    except Exception as e:
        return bad + [dict(name=k, **_error(e)) for k in ok]


def _hrms(q, store):
    try:
        data = tool_cli.check_hrms_cached(store, q["smiles"],
            q.get("observed_mz", q.get("found", q.get("mz"))), q.get("adduct", "[M+H]+"),
            q.get("observed_formula", q.get("formula")), q.get("ppm_tol", 5.0),
            calcd_mz=q.get("calcd_mz", q.get("calcd")))
        return {k: data.get(k) for k in ("status", "cache_hit", "delta_ppm", "calc_formula",
                "adduct", "calc_mz", "isotope_peak", "formula_delta", "author_si_formula_typo")}
    except Exception as e:
        return _error(e)


def _chem(args, root):
    out = [dict(kind="name", **r) for r in _names(_seq(args.get("names")), root)]
    with closing(ToolCache(root / "mass.sqlite3")) as store:
        for i, q in enumerate(_seq(args.get("hrms_queries"))):
            out.append(dict(kind="hrms", index=i, **_hrms(q, store)))
    for i, item in enumerate(_seq(args.get("abbrevs"))):
        try:
            if isinstance(item, str):
                from rdkit import Chem
                from rdkit.Chem import rdAbbreviations
                entries = [dict(label=a.label, smiles=Chem.MolToSmiles(a.mol))
                           for a in rdAbbreviations.GetDefaultAbbreviations() if a.label == item]
                data = dict(label=item, matches=entries)
            else:
                data = tool_cli._verify_one(item["smiles"], item["abbrevs"], None)
        except Exception as e:
            data = _error(e)
        out.append(dict(kind="abbrev", index=i, **data))
    if args.get("global_ik14"):
        catalog = Path(args.get("registry", CACHE / "v23_review/global_compounds.json"))
        by_key = read_json(catalog)["by_ik14"] if catalog.exists() else {}
        for key in _seq(args["global_ik14"]):
            out.append(dict(kind="recommendation", ik14=key, candidate=by_key.get(str(key)),
                            auto_bind=False, registry_available=catalog.exists()))
    return _result(out, args, cache_hits=sum(bool(r.get("cache_hit")) for r in out))


def _image(root, spec, produce):
    key = sha256_json(spec)
    path = root / "crops" / f"{key}.png"
    path.parent.mkdir(exist_ok=True, parents=True)
    meta = path.with_suffix(".json")
    try:
        if read_json(meta)["sha256"] == sha256_file(path):
            return str(path), True
    except (OSError, ValueError, TypeError, KeyError):
        pass
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        tmpname = Path(tmp.name)
    try:
        produce().save(tmpname, format="PNG")
        os.replace(tmpname, path)
    finally:
        tmpname.unlink(missing_ok=True)
    write_json_atomic(meta, dict(sha256=sha256_file(path), spec=spec))
    return str(path), False


def _clip(page, spec):
    rect = index._pdf().Rect(spec.get("bbox") or list(page.rect))
    if not rect.is_valid or rect.is_empty or not page.rect.contains(rect):
        raise ValueError("bbox outside physical page")
    return rect


def _crop(job):
    s, d, root = job
    try:
        with index._pdf().open(d["pdf_path"]) as pdf:
            page_no = int(s["page"])
            if not 1 <= page_no <= len(pdf):
                raise ValueError("page must use physical, one-based numbering")
            p = pdf[page_no - 1]
            clip = _clip(p, s)
            key = ["crop-4x", d["sha256"], page_no, list(clip), index._pdf().VersionBind]
            path, hit = _image(root, key, lambda: visual.render(p, 4, clip))
            return dict(doc_id=d["doc_id"], page=page_no, bbox=list(clip), scale=4,
                        crop_path=path, cache_hit=hit)
    except Exception as e:
        return _error(e)


def _side_by_side(ref, drawing, angle, flip):
    from PIL import Image, ImageOps

    with Image.open(ref) as src, Image.open(drawing) as png:
        left = src.convert("RGB")
        right = png.convert("RGB")
    if flip:
        right = ImageOps.mirror(right)
    if angle:
        right = right.rotate(angle, expand=True, fillcolor="white")
    height = max(left.height, right.height)
    pair = Image.new("RGB", (left.width + right.width + 12, height), "white")
    pair.paste(left, (0, (height - left.height) // 2))
    pair.paste(right, (left.width + 12, (height - right.height) // 2))
    return pair


def _render(args, root, docs, workers):
    crops = _seq(args.get("crops"))
    specs = [*crops, *_seq(args.get("structures", args.get("drawings")))]
    if not specs and ("smiles" in args or "page" in args):
        specs = [args]
    rows, pending, draw = [{} for _ in specs], {}, {}
    for i, s in enumerate(specs):
        try:
            if "page" in s:
                ref = {**{k: args[k] for k in ("doc_id", "paper_id") if k in args}, **s}
                pending[i] = (ref, _resolve(ref, docs), root)
            if "smiles" in s:
                sm = structure(s["smiles"])
                if not sm:
                    raise ValueError("invalid SMILES")
                draw[i] = sm
            if i not in pending and i not in draw:
                raise ValueError("expected page or smiles")
        except Exception as e:
            rows[i].update(_error(e))
    for i, crop in zip(pending, _batch(_crop, list(pending.values()), workers), strict=True):
        rows[i].update(crop)
    draw_hits = 0
    if draw:
        try:
            drawings, stats = redraw.controls(draw.values(), root, workers=min(3, workers))
            draw_hits = stats["hits"]
        except Exception as e:
            drawings = {}
            for i in draw:
                rows[i].update(_error(e))
    for i, sm in draw.items():
        if sm not in drawings:
            continue
        try:
            item, s = rows[i], specs[i]
            png = root / drawings[sm]["path"]
            item.update(smiles=sm, renderer="ketcher", drawing_path=str(png))
            ref = s.get("compare_crop", item.get("crop_path"))
            if isinstance(ref, int):
                if not 0 <= ref < len(crops):
                    raise ValueError("compare_crop index out of range")
                ref = rows[ref]["crop_path"]
            if ref:
                angle, flip = float(s.get("rotate", 0)), bool(s.get("flip_x", False))
                if not math.isfinite(angle):
                    raise ValueError("invalid rotation")
                config = ["pair-v1", sha256_file(ref), sha256_file(png), angle, flip]
                pair, hit = _image(root, config, lambda: _side_by_side(ref, png, angle, flip))
                item.update(compare_path=pair, pair_cache_hit=hit, rotate=angle, flip_x=flip,
                            display_only_mirror=flip)
        except Exception as e:
            rows[i].update(_error(e))
    return _result(rows, args, drawing_hits=draw_hits,
                   cache_hits=sum(bool(r.get("cache_hit")) for r in rows))


def _table(args, docs, root):
    d = _resolve(args, docs)
    table = {}
    if args.get("table_id") is not None:
        assets = read_json(Path(args["assets_path"]))
        if assets.get("document_sha256", assets.get("sha256")) != d["sha256"]:
            raise ValueError("table assets need matching document hash")
        table, = [t for t in assets["tables"] if t.get("table_id", t.get("id")) == args["table_id"]]
    spec = {**table, **args}
    crop = _crop((spec, d, root))
    if "error" in crop:
        return crop
    with index._pdf().open(d["pdf_path"]) as pdf:
        p = pdf[crop["page"] - 1]
        bbox = _clip(p, spec)
        region = (bbox + (-10, -52, 10, 72)) & p.rect
        nearby = []
        for b in p.get_text("blocks", sort=True):
            box = index._pdf().Rect(b[:4]) * p.rotation_matrix
            if box.intersects(region) and b[6] == 0:
                nearby.append(dict(bbox=list(box), text=b[4].strip(),
                                   location="above" if box.y1 < bbox.y0 else
                                            "below" if box.y0 > bbox.y1 else "within"))
        rows = table.get("rows") or []
        headers = table.get("headers") or []
        if not table and not p.rotation and hasattr(p, "find_tables"):
            try:
                tables = p.find_tables(clip=bbox).tables
                if len(tables) == 1:
                    rows = tables[0].extract()
                    headers = [tables[0].header.names]
            except (RuntimeError, ValueError, IndexError):
                pass
        return dict(**crop, blocks=nearby, headers=headers, rows=rows,
                    conditions=table.get("conditions", [b["text"] for b in nearby if b["location"] == "above"]),
                    footnotes=table.get("footnotes", [b["text"] for b in nearby if b["location"] == "below"]),
                    needs_visual_read=True, proposal_only=True)


def run(command: str, payload: dict, root: Path) -> dict:
    """Process tool requests under one isolated cache. IDs never become file paths."""
    root = Path(root).resolve()
    if root.is_relative_to(ROOT) and not root.is_relative_to(CACHE):
        raise ValueError("workspace writes must stay inside .cache/chemex")
    if root == CACHE or any(root.is_relative_to(CACHE / k) for k in ("v23_review", "unified-104")):
        raise ValueError("choose an isolated tool cache")
    workers = min(16, max(1, int(payload.get("workers", 6))))
    if command == "chem-lookup":
        return _chem(payload, root)
    if command == "evidence-search":
        return _search(payload, root, workers)
    docs = _catalog(payload, root)
    if command in ("index-pdf", "prep-paper", "prep-batch"):
        return _prep(command, payload, root, docs, workers)
    if command == "vision-propose":
        return _vision(payload, root, docs)
    if command == "render-batch":
        return _render(payload, root, docs, workers)
    if command == "table-bundle":
        out = []
        for s in payload.get("tables", [payload]):
            try:
                out.append(_table({**payload, **s}, docs, root))
            except Exception as e:
                out.append(_error(e))
        return _result(out, payload)
    raise ValueError("unknown document tool")

