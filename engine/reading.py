"""Immutable, content-addressed reading aids. A handle binds one paper and one input version."""

from __future__ import annotations

import re
from pathlib import Path
from chemex import paths
from chemex.engine import host_documents, recursive
from chemex.engine.unified.visual import verified
from chemex.state.db import SkillError
from chemex.tools import hrms, si_sections as si
from chemex.tools.util import read_json, sha256_file, sha256_json, write_json_atomic


def cache_dir(root):
    root = Path(root).resolve()
    cache = paths.ROOT / ".cache/chemex"
    if root.is_relative_to(paths.ROOT) and (
        not root.is_relative_to(cache)
        or root == cache
        or root.relative_to(cache).parts[0] in ("v23_review", "unified-104")
    ):
        raise ValueError("choose an isolated tool cache")
    dest = root / "reading"
    if dest.resolve() != dest:
        raise ValueError("linked reading cache")
    return dest


def put(root, kind, paper, rows):
    body = dict(kind=kind, paper_id=paper, rows=rows)
    handle = sha256_json(body)
    path = cache_dir(root) / (handle + ".json")
    if not path.exists():
        write_json_atomic(path, body)
    elif sha256_json(read_json(path)) != handle:
        raise ValueError("damaged reading cache")
    return handle


def get(root, handle, kind, paper):
    if not isinstance(handle, str) or not re.fullmatch("[0-9a-f]{64}", handle):
        raise ValueError("invalid reading handle")
    obj = read_json(cache_dir(root) / (handle + ".json"))
    if sha256_json(obj) != handle or obj["paper_id"] != paper or obj["kind"] != kind:
        raise ValueError("reading handle mismatch")
    return obj["rows"]


def page(rows, args):
    start = max(0, int(args.get("cursor", 0)))
    stop = start + min(200, max(1, int(args.get("limit", 20))))
    return dict(total=len(rows), items=rows[start:stop], next_cursor=stop if stop < len(rows) else None)


def _documents(args):
    pid = args["paper_id"]
    if not isinstance(pid, str) or not pid.strip():
        raise ValueError("paper_id required")
    if "documents" not in args:
        return recursive._documents(paths.ROOT, pid)
    docs = []
    for d in args["documents"]:
        if d.get("paper_id", pid) != pid or d["doc_type"] not in ("main", "si"):
            raise ValueError("invalid source identity")
        path = paths.local_input(d["pdf_path"]).resolve()
        if path.suffix.lower() != ".pdf" or not d.get("sha256") or sha256_file(path) != d["sha256"]:
            raise ValueError("DOCUMENT_CHANGED")
        docs.append(dict(d, pdf_path=str(path)))
    if len({d["doc_id"] for d in docs}) != len(docs):
        raise ValueError("duplicate document id")
    return docs


def build(args, root):
    pid = args["paper_id"]
    docs = _documents(args)
    source = sorted((d["doc_id"], d["doc_type"], d["sha256"]) for d in docs)
    profile = sha256_json(
        [pid, source, recursive._pdf().VersionBind, sha256_file(si.__file__), sha256_file(__file__)]
    )
    cache = cache_dir(root)
    path = cache / ("source-" + profile + ".json")
    if args.get("cache", True) and (handle := verified(path, profile)):
        return handle, get(root, handle, "si", pid), True
    raw, sections, groups, missing = {}, [], [], {}
    usable = False
    for d in sorted(docs, key=lambda doc: doc["doc_id"]):
        if d["doc_type"] != "si":
            continue
        doc = d["doc_id"]
        with recursive._pdf().open(d["pdf_path"]) as pdf:
            pages = [p.get_text() for p in pdf]
        if sha256_file(d["pdf_path"]) != d["sha256"]:
            raise ValueError("DOCUMENT_CHANGED")
        raw[doc] = pages
        blocks, candidates, signal = si.partition(doc, pages)
        sections.extend(blocks)
        groups.extend(candidates)
        missing[doc] = [
            i
            for i, s in enumerate(pages, 1)
            if len(re.findall(r"[A-Za-z]", re.sub("Downloaded from .*", "", s))) < 40
        ]
        usable |= bool(signal and any(len(re.findall(r"[a-zA-Z]{3,}", s)) >= 8 for s in pages))
    quotes = {b["ref"]: raw[b["doc_id"]][b["page"] - 1][b["start"] : b["end"]] for b in sections}
    indexes = si.indexes(groups, quotes, {b["ref"]: b["kind"] for b in sections})
    stats = dict(
        raw_chars=sum(len(t) for pages in raw.values() for t in pages),
        core_chars=sum(len(quotes[b["ref"]]) for b in sections if b["kind"] not in si.HIDE),
        pages=sum(map(len, raw.values())),
        **{k: len(v) for k, v in indexes.items()},
    )
    data = dict(
        profile=profile,
        source=source,
        raw=raw,
        sections=sections,
        indexes=indexes,
        stats=stats,
        thin_pages=missing,
        route="si_first" if usable else "main_first",
        fallback=None if usable else "NO_SI" if not raw else "LOW_TEXT_QUALITY",
    )
    handle = put(root, "si", pid, data)
    if args.get("cache", True):
        write_json_atomic(path, dict(key=profile, rows=handle, checksum=sha256_json([profile, handle])))
    return handle, data, False


def quote(data, block):
    return data["raw"][block["doc_id"]][block["page"] - 1][block["start"] : block["end"]]


def _ions(smiles):
    info = hrms.formula_and_exact_mass(smiles)
    if info["formal_charge"] or "." in smiles:
        raise ValueError("use a neutral single compound for mass navigation")
    for adduct in ("[M+H]+", "[M+Na]+", "[M]+", "[M-H]-", "[M+K]+"):
        ion = hrms.parse_adduct(adduct)
        if all(info["atom_counts"].get(k, 0) + v >= 0 for k, v in ion["adduct_formula_shift"].items()):
            yield (
                adduct,
                (
                    info["neutral_exact_mass"]
                    + ion["adduct_mass_shift"]
                    - ion["adduct_charge"] * hrms.ELECTRON_MASS
                ),
            )


def _match(label, row):
    if not label:
        return True
    if label == row["id"]:
        return True
    if m := si.TABLE.search(label):
        key = si.table_key(m)
        return any((v == key or ("[" not in key and v.split("[")[0] == key)) for v in row["labels"]) and (
            "starting material" not in label.lower() or row["kind"] == "preparation"
        )
    if m := si.SCHEME.search(label):
        return "Scheme " + m[1] in row["labels"] and (
            not m[2] or (m[2].lower() == "starting material") == (row["kind"] == "preparation")
        )
    return label in row["labels"]


def _literal(s):
    return re.compile(r"(?<![\w'-])" + re.escape(si.clean(s)) + r"(?![\w'-])")


def recall(data, args):
    """Select candidates by section, then filter field. Never link mass-only hits to a CID."""
    label = si.clean(args.get("label", ""))
    field = args.get("field", "core")
    terms = [_literal(t) for t in args.get("terms", []) if t.strip()]
    refs = set(args.get("refs", []))
    ions = list(_ions(args["smiles"])) if args.get("smiles") else []
    if not (label or terms or refs or ions or args.get("page") or args.get("kind")):
        raise ValueError("supply a label, terms, page, kind, refs or smiles")
    by_ref = {b["ref"]: b for b in data["sections"]}
    if refs - by_ref.keys():
        raise ValueError("unknown span")
    hits = {}
    groups = data["indexes"]["experiments"] + data["indexes"]["procedures"]
    selected = [r for r in groups if _match(label, r)]
    relaxed = False
    if label and not selected and args.get("allow_base"):
        base = re.sub(r"^" + si.PREFIX, "", label).split(" (R")[0]
        if base != label:
            selected = [r for r in groups if base in r["labels"]]
            relaxed = True
    for row in selected:
        text = si.clean(" ".join(quote(data, by_ref[r]) for r in row["refs"]))
        if all(t.search(text) for t in terms):
            for ref in row["refs"]:
                hits[ref] = row
    for b in data["sections"]:
        if (
            refs
            and b["ref"] not in refs
            or args.get("page")
            and b["page"] != args["page"]
            or args.get("doc_id")
            and b["doc_id"] != args["doc_id"]
            or args.get("kind")
            and b["kind"] != args["kind"]
        ):
            continue
        raw = quote(data, b)
        text = si.clean(raw)
        group = hits.get(b["ref"])
        if (label or terms) and not group:
            if label and (label.isdigit() or si.TABLE.search(label) or not _literal(label).search(text)):
                continue
            if not all(t.search(text) for t in terms):
                continue
        if field == "core" and b["kind"] in si.HIDE and not (refs or args.get("kind") or ions):
            continue
        if field == "stereo" and not (si.STEREO.search(text) or b["kind"] in {"stereo", "xray"}):
            continue
        if field == "hrms" and b["kind"] != "hrms" and not si.MASS.search(raw):
            continue
        flags = [] if group else ["CHECK_CONTEXT"]
        if group and relaxed:
            flags.append("UNVERIFIED_QUALIFIER")
        if group and group.get("shared_heading"):
            flags.append("SHARED_HEADING")
        extra = {}
        if ions:
            candidates = [
                (abs(ppm), adduct, m[1])
                for m in si.MASS.finditer(raw)
                for adduct, mz in ions
                if abs(ppm := (float(m[1]) / mz - 1) * 1e6) <= 10
            ]
            if not candidates:
                continue
            ppm, adduct, found = min(candidates)
            extra.update(observed=found, ion_hypothesis=adduct, abs_ppm=round(ppm, 3))
            flags.append("MASS_ONLY")
        yield dict(**b, quote=raw, group=group["id"] if group else None, flags=flags, **extra)


def _summary(job):
    pid, root, cache = job
    try:
        handle, data, hit = build(dict(paper_id=pid, cache=cache), root)
        return dict(paper_id=pid, handle=handle, route=data["route"], cache_hit=hit, stats=data["stats"])
    except (ValueError, RuntimeError, OSError, SkillError) as e:
        return dict(paper_id=pid, error=str(e))


def run(command, args, root):
    if args.get("paper_ids"):
        if command != "si-digest" or "handle" in args or "documents" in args:
            raise ValueError("batch supports only manifest SI digests")
        jobs = [(pid, root, args.get("cache", True)) for pid in dict.fromkeys(args["paper_ids"])]
        rows = host_documents._batch(_summary, jobs, min(8, max(1, int(args.get("workers", 4)))))
        return dict(proposal_only=True, errors=sum("error" in r for r in rows), **page(rows, args))
    pid = args["paper_id"]
    if args.get("handle"):
        handle = args["handle"]
        data = get(root, handle, "si", pid)
        hit = True
    else:
        handle, data, hit = build(args, root)
    base = dict(
        paper_id=pid,
        handle=handle,
        proposal_only=True,
        cache_hit=hit,
        **{k: data[k] for k in ("stats", "route", "fallback", "thin_pages")},
    )
    if command == "si-recall":
        rows = sorted(recall(data, args), key=lambda v: (v.get("abs_ppm", 0), not bool(v["group"])))
    elif command == "si-index":
        keys = [args["kind"]] if args.get("kind") else data["indexes"]
        rows = [dict(index=k, **row) for k in keys for row in data["indexes"][k]]
    else:
        rows = [dict(**b, quote=quote(data, b)) for b in data["sections"] if b["kind"] not in si.HIDE]
    if command != "si-recall" and args.get("since"):
        old = get(root, args["since"], "si", pid)
        if command == "si-digest":
            old_keys = {
                (b["ref"], b["kind"], quote(old, b)) for b in old["sections"] if b["kind"] not in si.HIDE
            }
            base["removed"] = sorted({k[0] for k in old_keys} - {b["ref"] for b in rows})
            rows = [b for b in rows if (b["ref"], b["kind"], b["quote"]) not in old_keys]
        else:
            previous = {r["id"]: dict(index=k, **r) for k in keys for r in old["indexes"][k]}
            base["removed"] = sorted(previous.keys() - {r["id"] for r in rows})
            rows = [r for r in rows if previous.get(r["id"]) != r]
    if command == "si-index" and args.get("compact"):
        rows = [{k: v for k, v in row.items() if k not in ("refs", "title", "heading")} for row in rows]
    if command == "si-digest" and args.get("compact"):
        rows = [[b["ref"], b["kind"], b["quote"]] for b in rows]
    return dict(**base, **page(rows, args))
