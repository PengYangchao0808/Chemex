"""Replay actual runtime verification, with isolated caches and optional disposable draft ledgers."""

from __future__ import annotations

import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from time import perf_counter
from contextlib import closing

from rdkit import rdBase
from chemex import paths
from chemex.benchmarks.mcs_infra import load_rows
from chemex.engine import mcs_batch, recursive, step_tools


def verify(rows, workspace, workers, backend, cache):
    items = [dict(prev_smiles=a, next_smiles=b, mcs_timeout=2) for _, _, _, a, b in rows]
    start = perf_counter()
    patterns, metrics = mcs_batch.resolve(
        (step_tools.step_request(i) for i in items),
        workspace=workspace,
        workers=workers,
        backend=backend,
        cache=cache,
    )
    data = [step_tools.step_verify(item, infer_rule=False, patterns=patterns) for item in items]
    elapsed = perf_counter() - start
    locks = [i["layers"]["stereo_lock"] for i in data]
    assert all(not d["passed"] for d, k in zip(data, locks) if k["status"] == "pending")
    return dict(
        metrics=metrics,
        wall_s=round(elapsed, 4),
        locks=dict(Counter(k["status"] for k in locks)),
        causes=dict(Counter(c for k in locks for c in k["reason_codes"])),
    ), data


def commits(tmp):
    from chemex.tools import mcs_cache
    from unittest.mock import patch

    # Real PDFs are read from the project. Redirect only the disposable cache.
    out = []
    with patch.object(mcs_cache, "location", return_value=tmp / "papers.sqlite3"):
        for path in sorted((paths.ROOT / "docs/reports/chemex_pilot22").glob("W*.json")):
            body = json.loads(path.read_text("utf8"))
            options = dict(paper=path.stem, state_root=tmp / "skills", workspace=paths.ROOT)
            init = recursive.run("skill-init", **options)
            start = perf_counter()
            first = recursive.run("skill-commit", body=body, **options)
            elapsed = perf_counter() - start
            assert first["ok"], first
            again = recursive.run("skill-commit", body=body, **options)
            assert again["revision"] == 1 and all(r.get("replayed") for r in again["results"])
            assert again["mcs_metrics"]["submitted"] == 0
            with closing(sqlite3.connect(init["state_db"])) as c:
                units = [json.loads(r[0]) for r in c.execute("SELECT data_json FROM units")]
            assert len(units) == len(body["items"])
            checked = [u["step_verify"]["layers"]["stereo_lock"] for u in units if u.get("step_verify")]
            assert all(
                u["requires_stereo_pass2"]
                for u in units
                if u.get("step_verify")
                and u["step_verify"]["layers"]["stereo_lock"]["status"] == "pending"
            )
            out.append(
                dict(
                    paper=path.stem,
                    items=len(units),
                    wall_s=round(elapsed, 4),
                    write_lock_ms=first["write_lock_ms"],
                    mcs=first["mcs_metrics"],
                    locks=dict(Counter(k["status"] for k in checked)),
                    causes=dict(Counter(c for k in checked for c in k["reason_codes"])),
                    pending_without_product_stereo=sum(
                        k["status"] == "pending" and not k["assigned_product_sites"] for k in checked
                    ),
                    pass2=sum(u["requires_stereo_pass2"] for u in units),
                )
            )
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--backend", choices=("thread", "process"), default="process")
    ap.add_argument("--papers", action="store_true")
    ap.add_argument("--cohort", choices=("legacy", "pilot", "all"), default="all")
    args = ap.parse_args()
    rows = [r for r in load_rows() if args.cohort in ("all", r[0])]
    if not rows:
        ap.error("No endpoint pairs found")
    runs = {}
    output = dict(
        rdkit=rdBase.rdkitVersion,
        n=len(rows),
        backend=args.backend,
        workers=args.workers,
        inputs_sha256=sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest(),
        runs=runs,
    )
    with TemporaryDirectory(prefix="chemex-replay-") as folder:
        tmp = Path(folder)
        try:
            reference = None
            for mode in ("serial", "cold", "warm"):
                result, values = verify(
                    rows, tmp, 1 if mode == "serial" else args.workers, args.backend, mode != "serial"
                )
                if reference is None:
                    reference = values
                result["differences"] = [
                    r[:3] for r, a, b in zip(rows, reference, values, strict=True) if a != b
                ]
                runs[mode] = result
                print(mode, result, file=sys.stderr, flush=True)
            if args.papers:
                output["drafts"] = commits(tmp)
        finally:
            mcs_batch.shutdown()
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
