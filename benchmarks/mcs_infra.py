"""Read-only replay of ChemEx endpoint searches. No stereo verdicts or cache writes.

This is a version-specific performance experiment. Do not import it into verification.
Run from Phobol with PYTHONPATH=code and python -B -m chemex.benchmarks.mcs_infra.
"""

from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from hashlib import sha256
import json
import math
import multiprocessing
import os
import platform
import sys
from statistics import median
from time import perf_counter

from rdkit import Chem, rdBase
from rdkit.Chem import rdFMCS

from chemex.paths import ROOT

VERSION = "2026.09.3"
# A temporary exclusion label in an isolated search copy, never a chemical assignment.
MASK = 118
ORDERS = {
    Chem.BondType.SINGLE: 1,
    Chem.BondType.AROMATIC: 1,  # CompareOrder allows SINGLE <-> AROMATIC
    Chem.BondType.DOUBLE: 2,
    Chem.BondType.TRIPLE: 3,
}


def load_rows():
    from chemex.engine import recursive

    for path in sorted(
        (ROOT / "data/reactions/p6c_state/skills").glob("W*/state.json")
    ):
        for row in json.loads(path.read_text("utf8"))["units"]:
            if row.get("reactant_smiles") and row.get("product_smiles"):
                yield (
                    "legacy",
                    path.parent.name,
                    row["unit_uid"],
                    ".".join(row["reactant_smiles"]),
                    row["product_smiles"],
                )
    for path in sorted((ROOT / "docs/reports/chemex_pilot22").glob("W*.json")):
        for row in json.loads(path.read_text("utf8"))["items"]:
            left, right = (
                recursive._participants(row[side]) for side in ("reactants", "products")
            )
            if left and right and all(p.get("smiles") for p in left + right):
                yield (
                    "pilot",
                    path.stem,
                    row["id"],
                    ".".join(p["smiles"] for p in left),
                    ".".join(p["smiles"] for p in right),
                )


def params(seconds):
    if type(seconds) is not int or seconds < 1:
        raise ValueError("positive integral seconds required")
    p = rdFMCS.MCSParameters()
    p.Timeout = seconds
    p.AtomTyper = rdFMCS.AtomCompare.CompareElements
    p.BondTyper = rdFMCS.BondCompare.CompareOrder
    p.MaximizeBonds = True
    for settings in (p.AtomCompareParameters, p.BondCompareParameters):
        settings.CompleteRingsOnly = True
        settings.RingMatchesRingOnly = True
    return p


def _label(bond):
    x, y = bond.GetBeginAtom().GetAtomicNum(), bond.GetEndAtom().GetAtomicNum()
    return min(x, y), max(x, y), ORDERS[bond.GetBondType()]


def exclusion(mols):
    """Necessary conditions in 2026.09.3 checkIfRingsAreClosed, not a chemical rule.

    Only the query gets screened. Every accepted ring atom needs a ring
    selected by one of its unshared bonds. All unshared bonds of a selected
    ring must be present. Their labels must be available in the target.
    Other ring-closure requirements remain the responsibility of FindMCS.
    """
    if rdBase.rdkitVersion != VERSION or len(mols) != 2:
        return None, set()
    # FMCS stable-sorts by increasing bond count, retaining order on ties.
    side = int(mols[0].GetNumBonds() > mols[1].GetNumBonds())
    q, t = mols[side], mols[1 - side]
    info = q.GetRingInfo()
    if not info.NumRings():
        return side, set()
    for m in mols:
        if any(a.HasQuery() or a.GetAtomicNum() in (0, MASK) for a in m.GetAtoms()):
            return None, set()
        if any(b.HasQuery() or b.GetBondType() not in ORDERS for b in m.GetBonds()):
            return None, set()
    supply = Counter(_label(b) for b in t.GetBonds() if b.IsInRing())
    keep = set()
    for atoms, bonds in zip(info.AtomRings(), info.BondRings(), strict=True):
        need = Counter(
            _label(q.GetBondWithIdx(i)) for i in bonds if info.NumBondRings(i) == 1
        )
        if need and need <= supply:
            keep.update(atoms)
    return side, set().union(*info.AtomRings()) - keep


def search(job):
    row, strategy, seconds = job
    start = perf_counter()
    mols = [Chem.MolFromSmiles(s) for s in row[3:]]
    for m in mols:
        if m is None:
            raise ValueError(f"invalid input at {row[:3]}")
        Chem.SanitizeMol(m)  # mirror engine.step_tools._mol
    p = params(seconds)
    before = perf_counter()
    side, banned = None, set()
    if strategy == "screen":
        side, banned = exclusion(mols)
    elif strategy != "strict":
        raise ValueError(strategy)
    copies = list(mols)
    if banned:
        # Do not delete atoms, change indices or recompute the ring basis.
        copies[side] = Chem.Mol(mols[side])
        for i in banned:
            copies[side].GetAtomWithIdx(i).SetAtomicNum(MASK)
    ready = perf_counter()
    res = rdFMCS.FindMCS(copies, p)
    # RDKit's single-bond/single-atom seed fallback has different acceptance
    # rules. Measure the unmodified rerun, including its additional cost.
    fallback = bool(banned and not res.canceled and res.numBonds <= 1)
    if fallback:
        res = rdFMCS.FindMCS(mols, params(seconds))
    done = perf_counter()
    state = "canceled" if res.canceled else "no_match"
    mapping = None
    if not res.canceled and res.numAtoms and res.smartsString:
        state = "invalid"
        q = Chem.MolFromSmarts(res.smartsString)
        if q is not None and (
            not banned or not any(a.GetAtomicNum() == MASK for a in q.GetAtoms())
        ):
            # Observe the existing first match on *original* inputs, not on modified copies.
            a, b = (m.GetSubstructMatch(q) for m in mols)
            if len(a) == len(b) == res.numAtoms and q.GetNumBonds() == res.numBonds:
                mapping = sorted(zip(a, b))
                state = "mapped"
    end = perf_counter()
    return dict(
        key=row[:3],
        state=state,
        atoms=res.numAtoms,
        bonds=res.numBonds,
        excluded=len(banned),
        fallback=fallback,
        side=side if banned else None,
        core=sha256(res.smartsString.encode()).hexdigest() if mapping else None,
        mapping=mapping,
        screen_ms=round(1000 * (ready - before), 4),
        find_ms=round(1000 * (done - ready), 4),
        service_ms=round(1000 * (end - start), 4),
    )


def _warm(_):
    # Spawn+imports are timed separately. Every real search gets fresh molecules.
    import time

    Chem.MolFromSmiles("CC")
    time.sleep(0.05)
    return os.getpid()


def run(rows, strategy, seconds, executor="inline", workers=1, repeats=1):
    jobs = [(r, strategy, seconds) for r in rows]
    cold = perf_counter()
    pool = None
    if executor == "process":
        pool = ProcessPoolExecutor(
            workers, mp_context=multiprocessing.get_context("spawn")
        )
    elif executor == "thread":
        pool = ThreadPoolExecutor(workers)
    elapsed = []
    try:
        if pool:
            list(pool.map(_warm, range(2 * workers)))
        warmed = perf_counter()
        for _ in range(repeats):
            start = perf_counter()
            data = list(
                pool.map(search, jobs, chunksize=1) if pool else map(search, jobs)
            )
            elapsed.append(round(perf_counter() - start, 5))
            yield (
                dict(
                    strategy=strategy,
                    executor=executor,
                    workers=workers,
                    seconds=seconds,
                    setup_s=round(warmed - cold, 5),
                    wall_s=elapsed[-1],
                    states=dict(Counter(d["state"] for d in data)),
                    screened=sum(bool(d["excluded"]) for d in data),
                    fallbacks=sum(d["fallback"] for d in data),
                    p95_ms=sorted(d["service_ms"] for d in data)[
                        math.ceil(0.95 * len(data)) - 1
                    ],
                    max_ms=max(d["service_ms"] for d in data),
                    sum_find_ms=round(sum(d["find_ms"] for d in data), 3),
                    sum_screen_ms=round(sum(d["screen_ms"] for d in data), 3),
                ),
                data,
            )
    finally:
        if pool:
            pool.shutdown()


def compare(baseline, trial):
    """Do not compare partial results from canceled calls as finished searches."""
    counts, changes = Counter(), []
    for a, b in zip(baseline, trial, strict=True):
        if a["key"] != b["key"]:
            raise ValueError("different inputs")
        if a["state"] == "canceled":
            counts["canceled_to_" + b["state"]] += 1
            continue
        counts["reference_finished"] += 1
        diff = [
            k for k in ("state", "atoms", "bonds", "core", "mapping") if a[k] != b[k]
        ]
        if diff:
            changes.append(dict(key=a["key"], fields=diff))
            counts.update(diff)
    return dict(counts=dict(counts), differences=changes)


def coverage(row, observation):
    """Optimistic raw atom inclusion only, no site, parity or uniqueness test."""
    m = Chem.MolFromSmiles(row[3])
    Chem.SanitizeMol(m)
    mapped = {i for i, _ in observation["mapping"] or []}
    required = set()
    for f in Chem.FindPotentialStereo(m):
        if str(f.specified) != "Specified":
            continue
        if str(f.type) == "Atom_Tetrahedral":
            required.add(f.centeredOn)
        elif str(f.type) == "Bond_Double":
            b = m.GetBondWithIdx(f.centeredOn)
            required.update((b.GetBeginAtomIdx(), b.GetEndAtomIdx()))
    return dict(required_atoms=len(required), included_atoms=len(required & mapped))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cohort", choices=["legacy", "pilot", "all"], default="all")
    ap.add_argument("--timeout", type=int, default=2)
    ap.add_argument(
        "--retry",
        type=int,
        default=0,
        help="rerun canceled strict references once at this budget",
    )
    ap.add_argument(
        "--workers", type=int, default=8, help="spawn workers for strict reference"
    )
    ap.add_argument(
        "--repeat", type=int, default=3, help="repetitions of screened inline run"
    )
    ap.add_argument(
        "--sweep",
        action="store_true",
        help="also time strict inline, thread and process pools",
    )
    args = ap.parse_args()
    if min(args.timeout, args.workers, args.repeat) <= 0 or (
        args.retry and args.retry <= args.timeout
    ):
        ap.error("positive sizes required, retry must be 0 or greater than timeout")
    if rdBase.rdkitVersion != VERSION:
        ap.error(f"screen experiment requires RDKit {VERSION}")
    rows = [r for r in load_rows() if args.cohort in ("all", r[0])]
    if not rows or len(set(r[:3] for r in rows)) != len(rows):
        ap.error("missing or duplicate inputs")
    digest = sha256(json.dumps(rows, ensure_ascii=False).encode()).hexdigest()
    report = dict(
        python=platform.python_version(),
        platform=platform.platform(),
        rdkit=rdBase.rdkitVersion,
        build=rdBase.rdkitBuild,
        cpu=os.cpu_count(),
        n=len(rows),
        inputs_sha256=digest,
        runs=[],
    )
    ref, screened = [], []
    plan = [
        ("strict", "process", args.workers, 1),
        ("screen", "inline", 1, args.repeat),
    ]
    if args.sweep:
        plan += [("strict", "inline", 1, 1), ("strict", "thread", 8, 1)]
        plan += [("strict", "process", n, 1) for n in (4, 8, 16) if n != args.workers]
        plan += [("screen", "process", n, args.repeat) for n in (4, 8, 16)]
    for mode, pool, n, repeat in plan:
        for info, data in run(rows, mode, args.timeout, pool, n, repeat):
            if not ref:
                ref = data
            if not screened and mode == "screen":
                screened = data
            info["vs_reference"] = compare(ref, data)
            report["runs"].append(info)
            print(
                mode,
                pool,
                n,
                info["wall_s"],
                info["states"],
                file=sys.stderr,
                flush=True,
            )
            if pool == "inline" and mode == "strict":
                report["inline_strict"] = data
    report["screen_inline_median_s"] = median(
        x["wall_s"]
        for x in report["runs"]
        if x["strategy"] == "screen" and x["executor"] == "inline"
    )
    report["reference"] = ref
    report["screen"] = screened
    for r, record in zip(rows, screened, strict=True):
        record.update(coverage(r, record))
    todo = [i for i, result in enumerate(ref) if result["state"] == "canceled"]
    if todo and args.retry:
        for info, data in run(
            [rows[i] for i in todo], "strict", args.retry, "process", args.workers
        ):
            report["retry"] = dict(
                run=info,
                results=data,
                vs_screen=compare(data, [screened[i] for i in todo]),
            )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
