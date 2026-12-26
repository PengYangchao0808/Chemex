"""Unified ChemEx driver. One immutable output snapshot, published after successful validation."""

from __future__ import annotations
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import os, json, tempfile, shutil, time
from rdkit import rdBase
from chemex import paths
from chemex.tools.util import read_json, write_json_atomic, sha256_file, sha256_json
from chemex.engine.cyclo_sources import _scope
from .sources import require
from .graph import graph
from .verify import endpoint_jobs, run_jobs, finish
from .identity import inventory
from .redraw import controls
from .persist import save


@contextmanager
def writer(dest):
    dest.mkdir(parents=True, exist_ok=True)
    lock = dest / ".unified-writer"
    lock.mkdir()
    try:
        yield
    finally:
        lock.rmdir()


def stable_inputs(src, dest, review, papers):
    files = [
        src / name
        for name in [
            "plans.json",
            "held.json",
            "scope.json",
            "pages.sqlite3",
            "identity.json",
            "export/candidates.jsonl",
        ]
    ]
    files += [dest / x for x in ("readings.json", "context.json", "numbers.json", "optical.json")]
    files += [
        review / x for x in ["v23_records_373.json", "global_compounds.json", "compound_overrides.json"]
    ]
    for p in papers:
        pid = p["paper_id"]
        files.extend(
            [
                review / "compound_registry" / f"{pid}.json",
                paths.ROOT / "docs/reports/chemex_pilot22" / f"{pid}.json",
                paths.state_root() / pid / "state.sqlite3",
                paths.state_root() / pid / "state.json",
            ]
        )
    return {f.relative_to(paths.ROOT).as_posix(): sha256_file(f) for f in files if f.is_file()}


def prepare(src, dest, papers, workers, tessdata, device):
    if not (dest / "optical.json").exists():
        from .visual import scan

        scan(papers, dest, paths.ROOT / "data/compute/cache/molparser", device)
    if not (dest / "numbers.json").exists():
        from .labels import ocr

        require(tessdata, "missing label OCR assets; supply --tessdata")
        ocr(papers, dest, tessdata, workers)
    if not (dest / "context.json").exists():
        raise ValueError("historical importer requires a frozen context.json")
    context = read_json(dest / "context.json")
    require(
        context["scope"] == sha256_json(papers)
        and context["checksum"] == sha256_json(context["records"]),
        "stale context",
    )
    return context


def run(src, dest, *, workers=8, tessdata=None, device="cuda", review=None, jar=None):
    src, dest = Path(src).resolve(), Path(dest).resolve()
    base = paths.ROOT / ".cache/chemex"
    require(
        dest.parent == base.resolve()
        and src.parent == dest.parent
        and dest.name not in {"v23_review", "unified-104"}
        and src != dest
        and not (dest / "plans.json").exists(),
        "choose an isolated output run",
    )
    require(1 <= workers <= 32, "worker count")
    review = Path(review or base / "v23_review")
    jar = Path(jar or paths.ROOT / "dsh-plugin-chemdata/_data/v015/opsin/opsin-cli.jar")
    with writer(dest):
        start = time.perf_counter()
        timings = {}

        def stage(label):
            timings[label] = round(time.perf_counter() - start, 3)
            print(label, timings[label], flush=True)

        papers = _scope(src)
        require(papers, "empty scope")
        had_context = (dest / "context.json").exists()
        ctx = prepare(src, dest, papers, workers, tessdata, device)
        before = stable_inputs(src, dest, review, papers)
        plans = read_json(src / "plans.json")
        held = read_json(src / "held.json")
        require(set(plans) == set(held) == {p["paper_id"] for p in papers}, "batch mismatch")
        optical = read_json(dest / "optical.json")
        numbers = read_json(dest / "numbers.json")
        books = read_json(dest / "readings.json") if (dest / "readings.json").exists() else {}
        require(set(books) <= set(plans), "foreign readings")
        historic = defaultdict(dict)
        if (review / "v23_records_373.json").is_file():
            for v in read_json(review / "v23_records_373.json"):
                historic[v["paper_id"]][v["record_key"]] = v
        globfile = review / "global_compounds.json"
        global_catalog = read_json(globfile)["by_ik14"] if globfile.is_file() else {}
        override_file = review / "compound_overrides.json"
        overrides = read_json(override_file) if override_file.exists() else {}
        from .sources import structure

        for k, item in overrides.get("global_overrides", {}).items():
            sm = structure(item["smiles"])
            require(sm and item["ik14"] == k, "invalid global correction")
            existing = global_catalog.get(k)
            if existing:
                require(
                    structure(existing["canonical_smiles"]) == sm, "update global catalog before reuse"
                )
            else:
                global_catalog[k] = dict(item, canonical_smiles=sm)
        for pid in plans.keys() & historic.keys():
            master = read_json(review / "compound_registry" / f"{pid}.json")["nodes"]
            for cid, edit in overrides.get("paper_overrides", {}).items():
                if cid.startswith(pid + ":"):
                    require(
                        cid in master
                        and structure(master[cid]["canonical_smiles"]) == structure(edit["smiles"]),
                        "stale master " + cid,
                    )
        prior = src / "export/candidates.jsonl"
        old = {}
        if prior.exists():
            for item in map(json.loads, prior.read_text("utf8").splitlines()):
                key = item["paper"], item["id"]
                require(key not in old, "duplicate baseline")
                old[key] = item
        stage("sources")
        names, name_stats = inventory(src, dest, papers, plans, ctx["records"], jar, workers)
        stage("names")
        graph_version = sha256_json(
            [
                rdBase.rdkitVersion,
                {
                    m: sha256_file(Path(__file__).with_name(m + ".py"))
                    for m in ("sources", "graph", "optical_pairs", "visual", "identity", "labels")
                },
                [
                    sha256_file(Path(__file__).parents[1] / m)
                    for m in (
                        "reaction_center.py",
                        "step_tools.py",
                        "cyclo_sources.py",
                        "../tools/tool_cli.py",
                        "../tools/hrms.py",
                    )
                ],
            ]
        )

        def build(p):
            k = p["paper_id"]
            return graph(
                p,
                src,
                dest,
                plans[k],
                review,
                historic[k],
                held[k],
                names[k],
                ctx["records"].get(k, []),
                books.get(k),
                global_catalog,
                optical,
                numbers,
                version=graph_version,
            )

        with ThreadPoolExecutor(min(12, workers)) as pool:
            paired = list(pool.map(build, papers))
            graphs = [x for x, hit in paired]
            registry_hits = sum(hit for x, hit in paired)
        stage("registry")
        jobs = endpoint_jobs(graphs)
        results, checks = run_jobs(jobs, dest, workers)
        finish(graphs, results)
        stage("verification")
        structures = {
            n["versions"][p["version"]]["smiles"]
            for g in graphs
            for r in g["rows"]
            for p in r["products"] + r["reactants"] + r["mapping"]
            if p["version"]
            for n in [g["nodes"][p["cid"]]]
        }
        drawings, draw_stats = controls(structures, dest, min(workers, 4))
        require(len(drawings) == len(structures), "missing redraws")
        stage("ketcher")
        outcomes = dest / "snapshots"
        outcomes.mkdir(exist_ok=True)
        folder = Path(tempfile.mkdtemp(dir=outcomes, prefix=".stage-"))
        try:
            totals = save(folder, graphs, results, plans, old, drawings)
            require(
                not totals["lost_center"] and not totals["lost_mass"],
                "baseline regression, inspect candidate versions before switching",
            )
            require(before == stable_inputs(src, dest, review, papers), "concurrent input change")
            versions = {p.name: sha256_file(p) for p in sorted(Path(__file__).parent.glob("*.py"))}
            digests = {
                p.relative_to(folder).as_posix(): sha256_file(p)
                for p in sorted(folder.rglob("*"))
                if p.is_file()
            }
            identity = sha256_json([before, versions, digests, rdBase.rdkitVersion])
            write_json_atomic(
                folder / "manifest.json",
                dict(
                    schema="chemex-unified-v1",
                    id=identity,
                    source=src.name,
                    versions=versions,
                    files=digests,
                    inputs=before,
                    rdkit=rdBase.rdkitVersion,
                    release="review_only",
                ),
            )
            final = outcomes / identity
            if final.exists():
                require(
                    read_json(final / "manifest.json") == read_json(folder / "manifest.json")
                    and all(sha256_file(final / k) == v for k, v in digests.items()),
                    "snapshot corruption",
                )
            else:
                folder.rename(final)
            stage("persist")
            report = dict(
                id=identity,
                registry_hits=registry_hits,
                workers=workers,
                elapsed_seconds=timings,
                counts=totals,
                checks=checks,
                opsin=name_stats,
                ketcher=draw_stats,
                context=ctx["stats"],
                context_cache=had_context,
                vision=optical["stats"],
                ocr=numbers,
            )
            write_json_atomic(dest / "last-run.json", report)
            write_json_atomic(dest / "current.json", dict(id=identity, snapshot="snapshots/" + identity))
            print(json.dumps(report, ensure_ascii=False), flush=True)
            return report
        finally:
            if folder.exists():
                shutil.rmtree(folder)


def current(dest):
    active = read_json(Path(dest) / "current.json")
    require(
        active["snapshot"] == "snapshots/" + active["id"]
        and len(active["id"]) == 64
        and all(x in "0123456789abcdef" for x in active["id"]),
        "bad pointer",
    )
    return Path(dest) / active["snapshot"]
