"""Compare two cold CPU runs on identical, locally versioned endpoints."""

from pathlib import Path
import argparse
from chemex.engine.unified.verify import endpoint_jobs, run_jobs
from chemex.tools.util import read_json, write_json_atomic, sha256_json


def test(snapshot, workers):
    graphs = [read_json(f) for f in sorted((snapshot / "papers").glob("*.json"))]
    if not graphs:
        raise ValueError("missing papers")
    jobs = endpoint_jobs(graphs)
    records = []
    reference = None
    for w in workers:
        r, stats = run_jobs(jobs, snapshot, w, cache=False)
        signature = {k: sha256_json(v) for k, v in r.items()}
        if reference is None:
            reference = signature
        stats["diffs"] = [k for k in reference if reference[k] != signature[k]]
        stats["workers"] = w
        stats["checksum"] = sha256_json(signature)
        records.append(stats)
        print(stats, flush=True)
    return records


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("output", type=Path)
    p.add_argument("--workers", type=int, nargs="+", default=[1, 16])
    a = p.parse_args()
    write_json_atomic(a.output, test(a.snapshot, a.workers))
