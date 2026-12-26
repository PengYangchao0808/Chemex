"""Process published excerpts from the isolated [3+2] workspace. No production writer."""

from __future__ import annotations
import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import multiprocessing
import os
import re
from concurrent.futures import ProcessPoolExecutor
from time import perf_counter

from chemex import paths
from chemex.engine.cyclo_sources import _scope, _source, _read, _pack, _apply_corrections, plan_paper
from chemex.tools import corpus_index as index, corpus_llm as llm
from chemex.tools.util import write_json_atomic


def evidence(root, paper, pass_no=1):
    pages = index.lookup(root, paper["paper_id"])
    expected = {d["doc_id"]: d["sha256"] for d in paper["docs"]}
    if (
        len(pages) != sum(d["page_count"] for d in paper["docs"])
        or set(expected) != {p["doc"] for p in pages}
        or any(expected.get(p["doc"]) != p["digest"] for p in pages)
    ):
        raise ValueError("stale index")
    frags = llm.fragments(pages)
    # Prefer brief evidence from each paper. Never send the full PDF or any user annotations.
    limit = max(2, min(16, sum(len(p["body"]) for p in pages) // 1800))
    first = llm.select(frags, limit)
    if pass_no == 1:
        return first
    exclude = {(e["doc"], e["page"], e["offset"]) for e in first}
    return llm.select([e for e in frags if e["score"] >= 14], min(14, limit // 2 + 3), exclude)


def run_one(root, paper, pass_no, online):
    pid = paper["paper_id"]
    entries = evidence(root, paper, pass_no)
    report = dict(
        paper=pid,
        source_hash=_source(paper),
        pass_no=pass_no,
        entries=len(entries),
        chars=sum(len(x["text"]) for x in entries),
        rows=[],
        rejected={},
        usage={},
        cache_hit=False,
    )
    if entries:
        try:
            response, hit = llm.infer(root, paper, entries, online=online)
        except (ValueError, KeyError, IndexError, LookupError):
            if len(entries) <= 6:
                raise
            # A truncated completion must never become a complete result.
            parts = []
            hit = True
            for first in range(0, len(entries), 6):
                part, part_hit = llm.infer(root, paper, entries[first : first + 6], online=online)
                parts.append((first, part))
                hit = hit and part_hit
            rows = []
            usage = Counter()
            for first, part in parts:
                for row in part["rows"]:
                    if (
                        isinstance(row, list)
                        and len(row) == 8
                        and type(row[0]) is int
                        and 0 <= row[0] < min(len(entries) - first, 6)
                    ):
                        rows.append([row[0] + first, *row[1:]])
                usage.update({k: v for k, v in part["usage"].items() if type(v) is int})
            response = dict(
                rows=rows,
                model=parts[0][1]["model"],
                usage=dict(usage),
                key=[v["key"] for first, v in parts],
            )
        report.update(
            key=response["key"], model=response["model"], usage=response["usage"], cache_hit=hit
        )
        rejected = Counter()
        seen = set()
        for row in response["rows"]:
            try:
                draft = llm.validate(row, entries)
                if row[-1] != paper["family"]:
                    raise ValueError("check_family")
            except ValueError as e:
                rejected[str(e)] += 1
                continue
            if draft["id"] not in seen:
                report["rows"].append(draft)
                seen.add(draft["id"])
            else:
                rejected["duplicate"] += 1
        report["rejected"] = dict(rejected)
    write_json_atomic(root / "proposals" / f"{pid}.{pass_no}.json", report)
    return report


def audit_paper(root, paper, *, online=False):
    pid = paper["paper_id"]
    candidates = {}
    checksums = []
    for pass_no in (1, 2):
        pack = _pack(root, paper, pass_no)
        checksums.append(index._digest(pack["rows"]))
        for row in pack["rows"]:
            candidates.setdefault(row["id"], row)
    rows = list(candidates.values())
    decisions = []
    usage = Counter()
    calls = 0
    hits = 0
    for start in range(0, len(rows), 18):
        subset = rows[start : start + 18]
        results, counts, hit = llm.audit(root, paper, subset, online=online)
        if counts:
            usage.update({k: v for k, v in counts.items() if type(v) is int})
            calls += 1
            hits += hit
        for i, row in enumerate(subset):
            verdict, vy, vc, vs = results.get(i, ["review", False, False, False])
            decisions.append(
                dict(
                    id=row["id"],
                    status=verdict,
                    yield_supported=vy,
                    conditions_supported=vc,
                    selectivity_supported=vs,
                )
            )
    record = dict(
        paper=pid, checksums=checksums, calls=calls, hits=hits, usage=dict(usage), decisions=decisions
    )
    write_json_atomic(root / "decisions" / f"{pid}.json", record)
    return record


def _one_paper(args):
    from chemex.engine import recursive

    workspace, root, paper, plan = args
    pid = paper["paper_id"]
    ws = workspace if paper["source"] == "cohort73" else root / "external"
    kwargs = dict(workspace=ws, state_root=root / "skills")
    try:
        if plan is None:
            init = recursive.run("skill-init", pid, **kwargs)
            if init["documents"] != paper["docs"]:
                raise ValueError("SCOPE_DOCUMENT_MISMATCH")
            return dict(ok=True)
        if [d["sha256"] for d in paper["docs"]] != plan["sha256"]:
            raise ValueError("INPUT_MISMATCH")
        if not plan["items"]:
            return dict(ok=False, error="NO_SUPPORTED_ROWS")
        start = perf_counter()
        # Submit each paper as a single atomic group. Failed validation cannot leave
        # a partial paper that blocks a subsequent revision-zero restart.
        body = {"paper_id": pid, "revision": 0, "items": [plan["items"]]}
        result = recursive.run("skill-commit", pid, body=body, **kwargs)
        elapsed = perf_counter() - start
        check = recursive.run("skill-audit-view", pid, limit=1, **kwargs)
        errors = [row.get("error_code") for row in result["results"] if not row["ok"]]
        if check["total"] != len(plan["items"]):
            errors.append("ROW_COUNT_MISMATCH")
        return dict(
            ok=result["ok"] and not errors,
            items=check["total"],
            pass2=check["pass2_queue_count"],
            revision=result["revision"],
            lock_ms=result["write_lock_ms"],
            mcs=result["mcs_metrics"],
            wall_s=round(elapsed, 4),
            replayed=len(plan["items"]) if all(row.get("replayed") for row in result["results"]) else 0,
            errors=errors,
        )
    except Exception as e:
        return dict(ok=False, error=getattr(e, "code", None) or str(e)[:180])


def _no_nested_pool():
    os.environ["CHEMEX_MCS_WORKERS"] = "1"


def commit_plans(root, workspace=None, *, papers=None, workers=1, init=False):
    """Independent paper ledgers use separate processes. No concurrent PyMuPDF threads."""
    from chemex.engine import mcs_batch

    workspace = Path(workspace or paths.ROOT).resolve()
    root = Path(root).resolve()
    if not root.is_relative_to(workspace / ".cache/chemex") or root == workspace / ".cache/chemex":
        raise ValueError("An isolated ChemEx run is required")
    if papers is None:
        papers = _scope(root)
    plans = {} if init else _read(root / "plans.json")
    jobs = [(workspace, root, p, None if init else plans[p["paper_id"]]) for p in papers]
    if workers == 1:
        try:
            rows = list(map(_one_paper, jobs))
        finally:
            mcs_batch.shutdown()
    else:
        with ProcessPoolExecutor(
            max_workers=workers,
            mp_context=multiprocessing.get_context("spawn"),
            initializer=_no_nested_pool,
        ) as pool:
            rows = list(pool.map(_one_paper, jobs))
    return {p["paper_id"]: row for p, row in zip(papers, rows, strict=True)}


def init_catalog(root, catalog):
    """Resolve an offline relative catalog against the workspace, with immutable document identities."""
    from chemex.tools.util import sha256_file
    import shutil

    base = paths.ROOT.resolve()
    if not root.resolve().is_relative_to(base / ".cache/chemex") or (root / "scope.json").exists():
        raise ValueError("a fresh isolated run is required")
    raw = _read(catalog)
    manifest = []
    for paper in raw:
        pid = paper["paper_id"]
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", pid):
            raise ValueError("invalid id")
        documents = []
        for d in paper["docs"]:
            src = (base / d.pop("input")).resolve()
            if (
                not (
                    src.is_relative_to(base / "data/literature")
                    or src.is_relative_to(base / ".cache/chemex")
                )
                or src.suffix.lower() != ".pdf"
                or sha256_file(src) != d["sha256"]
            ):
                raise ValueError("document unavailable or changed: " + pid)
            if paper["source"] == "supplement":
                ws = root / "external"
                dest = ws / "data/literature/snapshot" / pid / src.name
                if not dest.resolve().is_relative_to(ws):
                    raise ValueError("invalid path")
                dest.parent.mkdir(parents=True, exist_ok=True)
                if not dest.exists():
                    shutil.copyfile(src, dest)
                if sha256_file(dest) != d["sha256"]:
                    raise ValueError("conflicting supplement")
                documents.append(
                    dict(role=d["doc_type"], path=dest.relative_to(ws).as_posix(), sha256=d["sha256"])
                )
                src = dest
            d["pdf_path"] = str(src)
        if documents:
            manifest.append(
                dict(
                    v=1,
                    paper_id=pid,
                    title=paper["title"],
                    scope="experimental",
                    si_status=paper["si"],
                    test_data=False,
                    documents=documents,
                )
            )
    if manifest:
        path = root / "external/data/literature/export/document_manifest.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(row) + "\n" for row in manifest), encoding="utf8")
    write_json_atomic(root / "scope.json", raw)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "--stage", choices=("init", "index", "propose", "audit", "plan", "commit", "refine"), default="propose"
    )
    p.add_argument("--run", default="cyclo32-20261226", help="run folder name under .cache/chemex")
    p.add_argument(
        "--online", action="store_true", help="send selected published fragments to DeepSeek Flash"
    )
    p.add_argument("--workers", type=int, default=5, choices=range(1, 17))
    p.add_argument("--papers", nargs="+")
    p.add_argument("--pass-no", type=int, default=1, choices=[1, 2])
    p.add_argument("--catalog", type=Path, help="relative document catalog for a fresh init")
    p.add_argument("--tessdata", type=Path)
    p.add_argument("--output-run", help="isolated unified output; defaults to <run>-unified")
    p.add_argument("--device", default="cuda", choices=["cuda", "cpu"])
    args = p.parse_args()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", args.run):
        p.error("invalid run name")
    root = paths.ROOT / ".cache/chemex" / args.run
    if not root.resolve().is_relative_to(paths.ROOT.resolve() / ".cache/chemex"):
        p.error("isolated run required")
    if args.stage == "refine":
        if args.papers or args.catalog:
            p.error("refine uses the complete planned source batch")
        name = args.output_run or (args.run + "-unified")
        if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            p.error("invalid output name")
        from .unified.pipeline import run
        run(root, root.parent / name, workers=args.workers, online=args.online,
            tessdata=args.tessdata, device=args.device)
        return
    if args.catalog:
        if args.stage != "init":
            p.error("catalog requires init")
        init_catalog(root, args.catalog)
    papers = _scope(root)
    if args.papers:
        if args.stage in ("index", "plan"):
            p.error("rebuilds require the whole scope")
        papers = [i for i in papers if i["paper_id"] in args.papers]
        if len(papers) != len(set(args.papers)):
            p.error("unknown paper")
    t = perf_counter()
    failures = {}
    if args.stage == "index":
        stats = index.build(
            root, [(r["paper_id"], d) for r in papers for d in r["docs"]], args.workers, args.tessdata
        )
        print(stats)
    elif args.stage == "plan":
        plans = {}
        held = {}
        for paper in papers:
            pid = paper["paper_id"]
            plans[pid], held[pid] = plan_paper(root, paper)
            if not plans[pid]["items"]:
                failures[pid] = "NO_SUPPORTED_ROWS"
        write_json_atomic(root / "plans.json", plans)
        write_json_atomic(root / "held.json", held)
        print("items", sum(len(i["items"]) for i in plans.values()))
    elif args.stage in ("init", "commit"):
        result = commit_plans(root, papers=papers, workers=args.workers, init=args.stage == "init")
        write_json_atomic(root / (args.stage + "-last.json"), result)
        failures = {k: v for k, v in result.items() if not v["ok"]}
    else:
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            jobs = {
                (
                    pool.submit(audit_paper, root, r, online=args.online)
                    if args.stage == "audit"
                    else pool.submit(run_one, root, r, args.pass_no, args.online)
                ): r["paper_id"]
                for r in papers
            }
            for f in as_completed(jobs):
                try:
                    report = f.result()
                    if args.stage == "audit":
                        print(report["paper"], report["calls"], report["hits"], flush=True)
                    else:
                        print(
                            report["paper"],
                            len(report["rows"]),
                            report["rejected"],
                            report["cache_hit"],
                            flush=True,
                        )
                except Exception as e:
                    failures[jobs[f]] = getattr(e, "code", type(e).__name__)
    print(args.stage, len(papers), round(perf_counter() - t, 3), failures)
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
