"""Recheck only canceled MCS requests from a frozen snapshot. Write a separate review file."""

from __future__ import annotations
import argparse, json
from pathlib import Path
from chemex.engine.unified.verify import endpoint_jobs, run_jobs
from chemex.tools.util import read_json, write_json_atomic, sha256_json


def retry(snapshot, output, timeout=12, workers=2):
    if not 2 < timeout <= 300 or not 1 <= workers <= 32:
        raise ValueError("timeout 3..300, workers 1..32")
    if output.resolve().is_relative_to(snapshot.resolve()):
        raise ValueError("write outside the frozen snapshot")
    manifest = read_json(snapshot / "manifest.json")
    graphs = [read_json(path) for path in sorted((snapshot / "papers").glob("*.json"))]
    jobs = endpoint_jobs(graphs)
    previous = {
        r["job"]: r
        for r in map(json.loads, (snapshot / "jobs.jsonl").read_text("utf8").splitlines())
    }
    if jobs.keys() != previous.keys():
        raise ValueError("input definition has changed")
    todo = {
        k: dict(v, mcs_timeout=timeout)
        for k, v in jobs.items()
        if previous[k]["solver"] == "canceled"
    }
    targets = {}
    for g in graphs:
        for r in g["rows"]:
            for slot in r["checks"]:
                if slot.get("job") in todo:
                    targets.setdefault(slot["job"], []).append(
                        dict(id=r["id_key"], target=r["target"], slot=slot["slot"])
                    )
    keys = {k: sha256_json(v) for k, v in todo.items()}
    results, stats = run_jobs(
        {keys[k]: v for k, v in todo.items()}, output.parent / "retry-cache", workers
    )
    out = {}
    for old, k in keys.items():
        ans = results[k]
        if ans["center"] != previous[old]["center"]:
            raise ValueError("changed reaction center")
        out[old] = dict(deep_job=k, affected=targets[old], solver=ans["solver"], step=ans["step"])
    write_json_atomic(
        output, dict(snapshot=manifest["id"], timeout=timeout, stats=stats, results=out)
    )
    print(stats, flush=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--timeout", type=int, default=12)
    p.add_argument("--workers", type=int, default=2)
    retry(**vars(p.parse_args()))
