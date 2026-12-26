"""Bounded endpoint computation outside paper transactions. Pools live for the driver lifetime."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import FIRST_COMPLETED, Future, ProcessPoolExecutor, ThreadPoolExecutor, wait
from concurrent.futures import BrokenExecutor
import multiprocessing
import os
from threading import BoundedSemaphore, Lock
from time import perf_counter

from chemex import paths
from chemex.tools import mcs_solver as solver
from chemex.tools.mcs_cache import Cache

_lock = Lock()
_pools = {}
_active = {}
_slots = BoundedSemaphore(32)


def _pool(kind, size, deep):
    key = (kind, size, deep)
    with _lock:
        if key not in _pools:
            if kind == "thread":
                pool = ThreadPoolExecutor(max_workers=size, thread_name_prefix="chemex-mcs")
            else:
                pool = ProcessPoolExecutor(
                    max_workers=size, mp_context=multiprocessing.get_context("spawn")
                )
            _pools[key] = pool
        return _pools[key]


def shutdown():
    """For a stopped batch driver or test. Never run during a draft transaction."""
    with _lock:
        pools = list(_pools.values())
        _pools.clear()
    for pool in pools:
        pool.shutdown(wait=True)


def _discard(pool):
    with _lock:
        for key, obj in list(_pools.items()):
            if obj is pool:
                del _pools[key]
    pool.shutdown(wait=False, cancel_futures=True)


def _priority(job):
    # Start expensive, highly cyclic pairs early. Never modify a search constraint.
    scores = []
    for smiles in (job.left, job.right):
        scores.append(8 * sum(x.isdigit() for x in smiles) + len(smiles))
    return min(scores)


def _ordered(jobs):
    # Avoid filling all available submission slots with slow deep searches.
    short = sorted((j for j in jobs if j.timeout <= 2), key=_priority, reverse=True)
    deep = sorted((j for j in jobs if j.timeout > 2), key=_priority, reverse=True)
    return deep[:2] + short + deep[2:]


def _compute(jobs, workers, backend):
    if not jobs:
        return {}
    if workers == 1 or backend == "inline":
        return {job: solver.solve(job) for job in jobs}
    # Reserve at most two concurrent deep searches. A single small job doesn't
    # warrant process startup, particularly on Windows.
    if len(jobs) == 1 and jobs[0].timeout <= 2:
        return {jobs[0]: solver.solve(jobs[0])}
    pending, done = {}, {}

    def collect():
        ready, _ = wait(pending, return_when=FIRST_COMPLETED)
        for fut in ready:
            job, pool = pending.pop(fut)
            try:
                done[job] = fut.result()
            except Exception as exc:
                if isinstance(exc, BrokenExecutor):
                    _discard(pool)
                done[job] = solver.Result("worker_error")

    for job in _ordered(jobs):
        deep = job.timeout > 2
        limit = min(2, workers) if deep else workers
        if len(pending) >= min(32, 2 * workers):
            collect()
        _slots.acquire()
        pool = None
        try:
            pool = _pool(backend, limit, deep)
            future = pool.submit(solver.solve, job)
        except (RuntimeError, OSError, ValueError) as exc:
            _slots.release()
            if pool is not None and isinstance(exc, BrokenExecutor):
                _discard(pool)
            done[job] = solver.Result("worker_error")
            continue
        future.add_done_callback(lambda _: _slots.release())
        pending[future] = (job, pool)
    while pending:
        collect()
    return done


def resolve(requests, *, workspace=None, workers=None, backend=None, cache=True):
    """Return a request->pattern map and per-batch metrics. None means no applicable lock."""
    start = perf_counter()
    requests = list(requests)
    jobs = list(dict.fromkeys(r for r in requests if r is not None))
    if workers is None:
        available = (
            len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
        )
        workers = int(os.getenv("CHEMEX_MCS_WORKERS", str(min(8, available))))
    backend = backend or os.getenv("CHEMEX_MCS_BACKEND", "process")
    if backend not in ("thread", "process", "inline") or not 1 <= workers <= 32:
        raise ValueError("Invalid MCS worker configuration")
    enabled = cache and os.getenv("CHEMEX_MCS_CACHE", "1") != "0"
    workspace = workspace or paths.ROOT
    cooldown = min(86400, max(0, int(os.getenv("CHEMEX_MCS_RETRY_AFTER", "300"))))
    store = Cache(workspace if enabled and jobs else None, cooldown)
    results = {}
    owned, joined = {}, {}
    with _lock:
        for job in jobs:
            key = (store.file, cooldown, job)
            if key in _active:
                joined[job] = _active[key]
            else:
                owned[job] = _active[key] = Future()
    try:
        # Claim before doing I/O. A concurrent miss can otherwise finish between
        # reading the disk cache and registering this batch.
        results.update(store.read(list(owned)))
        hits = len(results)
        after_read = perf_counter()
        todo = [job for job in owned if job not in results]
        fresh = _compute(todo, workers, backend)
        results.update(fresh)
        store.write(fresh)
    finally:
        with _lock:
            for job, future in owned.items():
                future.set_result(results.get(job, solver.Result("worker_error")))
                del _active[store.file, cooldown, job]
    for job, future in joined.items():
        results[job] = future.result()
    stats = dict(
        requests=len(requests),
        skipped=requests.count(None),
        unique=len(jobs),
        coalesced=len(requests) - requests.count(None) - len(jobs) + len(joined),
        hits=hits - store.deferred,
        deferred=store.deferred,
        submitted=len(todo),
        short_jobs=sum(j.timeout <= 2 for j in todo),
        deep_jobs=sum(j.timeout > 2 for j in todo),
        workers=workers,
        cache_errors=store.errors,
        states=dict(Counter(result.status for result in results.values())),
        cache_read_ms=round(1000 * (after_read - start), 3),
        elapsed_ms=round(1000 * (perf_counter() - start), 3),
    )
    return results, stats
