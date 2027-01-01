"""Read-only, paper-scoped replay of an existing snapshot with newly supplied evidence."""

from __future__ import annotations

from collections import Counter
import json
from pathlib import Path
import re

from chemex import paths
from chemex.engine import discovery, host_documents, host_snapshot, reading
from chemex.engine.unified import verify as checks
from chemex.engine.unified.graph import resolve
from chemex.engine.unified.identity import identifier, mass_check
from chemex.tools import corpus_index, si_sections, snapshot_io
from chemex.tools.util import read_json, write_json_atomic

SUPPLEMENT = r"(?:supporting|supplementary|supplemental)\s+(?:information|materials?|data|files?)"
SUPPLY_LINK = re.compile(r"supp(?:l|ort)|_si_|/esi/|figshare|(?:/|-)mmc\d", re.I)


def _supplement_links(main):
    """Record literal link annotations only. Never request or rewrite a PDF-supplied URL."""
    links = {}
    with corpus_index._pdf().open(main["pdf_path"]) as pdf:
        for page in pdf:
            for link in page.get_links():
                uri = link.get("uri") or ""
                if re.match(r"^https?://[^\s]+$", uri, re.I) and SUPPLY_LINK.search(uri):
                    links.setdefault(page.number + 1, set()).add(uri)
    return {page: sorted(urls) for page, urls in links.items()}


def draft(folder, pid, docs):
    file = folder / pid / "state.sqlite3"
    if not file.is_file():
        return None
    with host_snapshot.readonly(file) as db:
        db.execute("BEGIN")
        row = db.execute("select meta_json from papers where paper_id=?", (pid,)).fetchone()
        if not row:
            raise ValueError("draft paper mismatch")
        meta = json.loads(row[0])
        keys = {(d["doc_id"], d["sha256"]) for d in docs}
        if meta.get("mode") != "recursive" or any(
            (d["doc_id"], d["sha256"]) not in keys for d in meta["documents"]
        ):
            raise ValueError("draft source drift: " + pid)
        units = [json.loads(r[0]) for r in db.execute("select data_json from units order by unit_uid")]
        return dict(
            revision=meta["revision"],
            compounds=meta.get("compounds", {}),
            items=[
                dict(
                    u["record"],
                    pass2_triggers=u.get("pass2_triggers"),
                    hrms_status=u.get("hrms_status"),
                    gaps=u.get("gap_codes"),
                    pinned_versions=u.get("compound_versions"),
                )
                for u in units
            ],
        )


def _index(job):
    pid, docs, cache, root = job
    handle, data, hit = reading.build(dict(paper_id=pid, documents=docs), cache)
    if cache != root and reading.put(root, "si", pid, data) != handle:
        raise ValueError("invalid reading copy")
    return dict(
        handle=handle,
        hit=hit,
        route=data["route"],
        fallback=data["fallback"],
        thin_pages=data["thin_pages"],
        **data["stats"],
    )


def _yield(raw):
    hits = re.findall(r"[<>≤≥]?\s*\d+(?:\.\d+)?\s*%", str(raw or ""))
    return hits[0].replace(" ", "") if len(hits) == 1 else None


def crosscheck(rows, experiments):
    """Join occurrences for navigation only. Even equal yields do not merge observations."""
    used = set()
    for row in rows:
        labels = {identifier(p["label"]) for p in row["products"] if p.get("label")}
        if row.get("label") and si_sections.TABLE.fullmatch(row["label"]):
            labels.add(row["label"])
        matches = []
        for exp in experiments:
            if not any(reading._match(label, exp) for label in labels):
                continue
            yields = sorted(
                {y for c in exp["candidates"] if c["field"] == "yield_raw" and (y := _yield(c["raw"]))}
            )
            current = _yield(row.get("yield_raw"))
            flags = []
            if exp["shared_heading"] or len(row["products"]) > 1:
                flags.append("CHECK_PRODUCT_SLOTS")
            if len(yields) > 1 or (current and yields and current not in yields):
                flags.append("CHECK_SEPARATE_EXPERIMENTS")
            if exp["kind"] == "preparation":
                flags.append("CHECK_PREPARATION")
            matches.append(dict(id=exp["id"], yields=yields, flags=flags))
            used.add(exp["id"])
        row["si_candidates"] = matches
    return [e["id"] for e in experiments if e["id"] not in used]


def _main_pages(root, pid, docs, records):
    locator = root / "indexes" / host_documents._paper(pid) / "documents.json"
    info = read_json(locator)
    if info["paper_id"] != pid or info["docs"] != docs:
        raise ValueError("concurrent document change: " + pid)
    directory = paths.local_input(info["directory"]).resolve()
    if not directory.is_relative_to(locator.parent.resolve()):
        raise ValueError("invalid index directory")
    main = next(d for d in docs if d["doc_type"] == "main")
    refs = _supplement_links(main)
    cited = {e["page"] for r in records for e in r["evidence"] if e["doc_id"] == main["doc_id"]}
    hits = []
    for row in corpus_index.lookup(directory, pid):
        if row["doc"] != main["doc_id"]:
            continue
        page = int(row["page"])
        text = row["body"]
        marks = list(
            dict.fromkeys(
                re.findall(r"\b(?:scheme|table|fig(?:ure)?\.?)\s+(?:S?\d+[a-z]?|[IVX]+)\b", text, re.I)
            )
        )
        samples = []
        for m in re.finditer(
            r"(?i)\b(?:no reaction|trace|not formed|failed to|not detected|no product|"
            rf"optimization|general procedure|control experiment|{SUPPLEMENT})\b",
            text,
        ):
            samples.append(dict(offset=m.start(), quote=text[max(0, m.start() - 70) : m.end() + 100]))
        hits.append(
            dict(
                page=page,
                doc=main["doc_id"],
                anchors=marks,
                si_reference=page in refs or bool(re.search(rf"\b{SUPPLEMENT}\b", text, re.I)),
                si_links=refs.get(page, []),
                mentions=samples,
                thin=len(text) < 160,
                cited=page in cited,
            )
        )
    if [p["page"] for p in hits] != list(range(1, main["page_count"] + 1)):
        raise ValueError("main page gap: " + pid)
    return hits


def _validate_graph(graph, docs):
    pid = graph["paper"]["paper_id"]
    actual = {d["doc_id"]: (d["doc_type"], d["sha256"]) for d in docs}
    if len(actual) != len(docs) or sum(d["doc_type"] == "main" for d in docs) != 1:
        raise ValueError("ambiguous documents: " + pid)
    for old in graph["paper"]["documents"]:
        if actual.get(old["doc_id"]) != (old["doc_type"], old["sha256"]):
            raise ValueError("missing or changed snapshot source: " + pid)


def _verify_rows(graph, old):
    for r in graph["rows"]:
        sides = resolve(r, graph["nodes"])
        r["smiles"] = sides
        if old[r["id_key"]] and not r["all_centers_exact"]:
            r["issues"] = sorted(set(r["issues"]) | {"CENTER_REGRESSION"})
        for sm, product in zip(sides["products"], r["products"], strict=True):
            product["mass_replay"] = [mass_check(sm, a) for a in product["assays"]]
            if any(
                a.get("status") == "MATCH" and b["status"] != "MATCH"
                for a, b in zip(product["assays"], product["mass_replay"], strict=True)
            ):
                r["issues"] = sorted(set(r["issues"]) | {"MASS_REGRESSION"})


def _paper(root, cache, graph, prep, stats, queue, folder, old, registered):
    pid = graph["paper"]["paper_id"]
    docs = prep["documents"]
    rows = graph["rows"]
    pages = _main_pages(cache, pid, docs, rows)
    for doc in docs:
        doc["pdf_path"] = paths.local_input(doc["pdf_path"]).relative_to(paths.ROOT).as_posix()
    si = reading.get(root, stats["handle"], "si", pid)
    _verify_rows(graph, old)
    unmatched = crosscheck(rows, si["indexes"]["experiments"])
    active = draft(folder, pid, docs)
    if active and not active["items"]:
        active = None
    body = dict(
        paper=graph["paper"],
        documents=docs,
        base_rows=rows,
        compounds=graph["nodes"],
        host_draft=active,
        si_handle=stats["handle"],
        indexes=si["indexes"],
        unlinked_si=unmatched,
        main_pages=pages,
        release="review_only",
    )
    ref = host_snapshot._store(root, "papers", body)
    action = queue.get("action")
    if stats["fallback"] == "LOW_TEXT_QUALITY":
        action = "CHECK_SCAN"
    references = [p["page"] for p in pages if p["si_reference"]]
    if action == "EXPLICIT_ABSENCE" and references:
        action = "CHECK_ABSENCE"
    return dict(
        paper_id=pid,
        doi=graph["paper"].get("doi"),
        title=graph["paper"]["title"],
        handle=ref,
        si_handle=stats["handle"],
        route=stats["route"],
        fallback=stats["fallback"],
        action=action,
        si_references=references,
        source_links=[dict(page=p["page"], url=url) for p in pages for url in p["si_links"]],
        registration="matched" if registered else "navigation_only",
        main_pages=len(pages),
        si_pages=stats["pages"],
        si_files=len(docs) - 1,
        si_candidates=stats["experiments"],
        gp=stats["procedures"],
        unlinked_si=len(unmatched),
        base_rows=len(rows),
        targets=sum(bool(r["target"]) for r in rows),
        host_rows=len(active["items"]) if active else 0,
        linked_rows=sum(bool(r["si_candidates"]) for r in rows),
        differing_yields=sum(
            any("CHECK_SEPARATE_EXPERIMENTS" in m["flags"] for m in r["si_candidates"]) for r in rows
        ),
        exact=sum(r["all_centers_exact"] for r in rows),
        incomplete=sum(r["outcome"] == "formed" and not r["endpoints_complete"] for r in rows),
        pass2=sum(bool(r["stereo_pass2"]) for r in rows),
        uncited_main_pages=sum(not p["cited"] for p in pages),
        regressions=sum(bool(set(r["issues"]) & {"CENTER_REGRESSION", "MASS_REGRESSION"}) for r in rows),
    )


def run(args, root):
    root = Path(root).resolve()
    reading.cache_dir(root)
    if not root.is_relative_to(paths.ROOT / ".cache/chemex/scale"):
        raise ValueError("use an isolated scale directory")
    cache = root.parent / "shared" if (root / "identity.json").is_file() else root
    if cache.resolve() != cache or not cache.is_relative_to(paths.ROOT / ".cache/chemex/scale"):
        raise ValueError("invalid cohort cache")
    snap = host_snapshot.source(args)
    snapshot_io.verify(snap)
    manifest = read_json(snap / "manifest.json")["files"]
    catalog = read_json(paths.local_input(args["catalog"]))
    pool = {r["paper_id"]: r["docs"] for r in catalog}
    if (
        not pool
        or len(pool) != len(catalog)
        or any(
            not re.fullmatch(r"[A-Za-z0-9_-]+", pid) or f"papers/{pid}.json" not in manifest for pid in pool
        )
    ):
        raise ValueError("duplicate or unknown snapshot papers")
    queue = (
        {r["paper_id"]: r for r in read_json(root / "queue.json")} if (root / "queue.json").exists() else {}
    )
    workers = min(8, max(1, int(args.get("workers", 4))))
    registrations = discovery._registrations(pool)
    graphs = [read_json(snap / "papers" / (pid + ".json")) for pid in pool]
    for pid, graph in zip(pool, graphs, strict=True):
        if graph["paper"]["paper_id"] != pid:
            raise ValueError("snapshot identity mismatch")
        _validate_graph(graph, pool[pid])
    prepared = host_documents._batch(
        host_documents._prepare,
        [(pid, docs, cache, args.get("tessdata")) for pid, docs in pool.items()],
        workers,
    )
    for row in prepared:
        if row.get("error") or row.get("failed"):
            raise ValueError(
                f"incomplete PDF input: {row.get('paper_id')} {row.get('error') or row['failed']}"
            )
    digests = host_documents._batch(
        _index, [(r["paper_id"], r["documents"], cache, root) for r in prepared], workers
    )
    old = {r["id_key"]: r["all_centers_exact"] for g in graphs for r in g["rows"]}
    jobs = checks.endpoint_jobs(graphs)
    answers, costs = checks.run_jobs(jobs, cache, workers, isolate=True)
    checks.finish(graphs, answers)
    folder = paths.ROOT / ".cache/chemex/host-agent/skills"
    results = [
        _paper(
            root,
            cache,
            g,
            p,
            d,
            queue.get(p["paper_id"], {}),
            folder,
            old,
            registrations.get(p["paper_id"]) in ("available", "missing"),
        )
        for g, p, d in zip(graphs, prepared, digests, strict=True)
    ]
    totals = {k: sum(r[k] for r in results) for k in results[0] if type(results[0][k]) is int}
    info = dict(
        snapshot=snap.name,
        release="review_only",
        proposal_only=True,
        papers=len(results),
        routes=dict(Counter(r["route"] for r in results)),
        registrations=dict(Counter(r["registration"] for r in results)),
        totals=totals,
        pairs=len(jobs),
        si_hits=sum(d["hit"] for d in digests),
        pair_hits=costs["hits"],
    )
    report = dict(**info, items=results)
    info["checkpoint"] = host_snapshot._store(root, "reports", report)
    write_json_atomic(root / "review.json", report)
    if args.get("workbook"):
        from chemex.engine.cohort_report import export

        info["workbook"] = export(root, report, queue)
    if totals["regressions"]:
        info["status"] = "error"
    return info
