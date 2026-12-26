"""Regression tests for real graph verification, isolated cache and CPU dispatch."""

from concurrent.futures import ThreadPoolExecutor
import json
import sqlite3
import threading
from types import SimpleNamespace

import pytest
from rdkit import Chem

from chemex.engine import diagnostics, mcs_batch, step_tools as st
from chemex.tools import mcs_cache, mcs_solver as solver


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    monkeypatch.delenv("CHEMEX_MCS_BACKEND", raising=False)
    monkeypatch.delenv("CHEMEX_MCS_WORKERS", raising=False)
    monkeypatch.delenv("CHEMEX_MCS_CACHE", raising=False)
    monkeypatch.delenv("CHEMEX_MCS_RETRY_AFTER", raising=False)
    yield
    mcs_batch.shutdown()


def check(start, end):
    return st.step_verify(dict(prev_smiles=start, next_smiles=end, mcs_timeout=2))


@pytest.mark.parametrize(
    "end,expected",
    [
        (r"C/C=C\CCC(=O)C", "fail"),
        (r"CC(=O)CC/C=C\C", "fail"),
        (r"C/C=C/CCC(=O)C", "pass"),
        (r"CC(=O)CC/C=C/C", "pass"),
        ("CC=CCCC(=O)C", "pending"),
    ],
)
def test_ez_atom_order(end, expected):
    lock = check("C/C=C/CCC(O)C", end)["layers"]["stereo_lock"]
    assert lock["status"] == expected


@pytest.mark.parametrize(
    "a,b,expected",
    [
        ("C/C=C(/F)Cl", r"C/C=C(\Cl)F", "pass"),
        ("C/C=C(/F)Cl", "C/C=C(/Cl)F", "fail"),
        ("C[C@H](CCCl)CCF", "C[C@H](CCO)CCF", "pass"),  # CIP changes S to R
        ("C[C@H](CCCl)CCF", "C[C@@H](CCO)CCF", "fail"),
        ("C[C@H](O)CCF", "FCC[C@@H](O)C", "pass"),
        ("C[C@H](O)CCF", "FCC[C@H](O)C", "fail"),
    ],
)
def test_reference_order(a, b, expected):
    assert check(a, b)["layers"]["stereo_lock"]["status"] == expected
    assert bool(st.diff_endpoints(a, b)["stereo_flips"]) == (expected == "fail")


@pytest.mark.parametrize(
    "a,b,reason",
    [
        ("C[C@H](O)CC", "C[C@H](O)CC.C[C@@H](O)CC", "MCS_AMBIGUOUS"),
        ("F[C@H](Cl)Br", "N", "MCS_NO_MATCH"),
        ("C[C@H](O)CC", "CC(O)CC", "MCS_PROTECTED_SITE_UNCOVERED"),
    ],
)
def test_inconclusive_never_green_or_flip(a, b, reason):
    result = check(a, b)
    lock = result["layers"]["stereo_lock"]
    assert lock["passed"] is None and lock["status"] == "pending" and not result["passed"]
    assert reason in result["warnings"]
    triggers = st.evaluate_pass2_triggers(product_smiles_list=[b], step_verify_result=result)[
        "pass2_triggers"
    ]
    assert reason in triggers and "STEREO_FLIP" not in triggers
    assert not diagnostics._step_verify_info(dict(step_verify=dict(result, passed=True)))["passed"]


def test_no_assigned_stereo_skips_search_keeps_audit(monkeypatch):
    def unexpected(*args):
        raise AssertionError("unnecessary search")

    monkeypatch.setattr(solver.rdFMCS, "FindMCS", unexpected)
    result = check("CC(O)CC", "CC(=O)CC")
    assert result["layers"]["stereo_lock"]["status"] == "not_applicable"
    assert result["stereo_flag"] and "UNASSIGNED_SUBSTRATE_STEREO" in result["warnings"]
    assert not check("CCO", "CCO")["stereo_flag"]


def test_timeout_never_reuses_partial_result_and_can_retry(monkeypatch, tmp_path):
    job = solver.Request("C[C@H](O)CC", "C[C@H](O)CC", 2)
    native = solver.rdFMCS.FindMCS
    fake = SimpleNamespace(canceled=True, numAtoms=2, numBonds=1, smartsString="CC")
    monkeypatch.setattr(solver.rdFMCS, "FindMCS", lambda *_: fake)
    result = st.diff_endpoints(job.left, job.right)
    assert result["mcs_canceled"] and result["mcs_status"] == "canceled"
    assert (
        not result["mcs_atom_map"]
        and not result["locked_core_note"]
        and not result["start_locked_atoms"]
    )
    assert "MCS_CANCELED" in check(job.left, job.right)["warnings"]
    fresh, metrics = mcs_batch.resolve([job], workspace=tmp_path)
    assert fresh[job] == solver.Result("canceled") and metrics["submitted"] == 1
    monkeypatch.setattr(solver.rdFMCS, "FindMCS", native)
    later, metrics = mcs_batch.resolve([job], workspace=tmp_path)
    assert later == fresh and metrics["hits"] == metrics["submitted"] == 0 and metrics["deferred"] == 1
    monkeypatch.setenv("CHEMEX_MCS_RETRY_AFTER", "0")
    later, metrics = mcs_batch.resolve([job], workspace=tmp_path)
    assert later[job].status == "completed" and metrics["submitted"] == 1
    monkeypatch.delenv("CHEMEX_MCS_RETRY_AFTER")
    assert mcs_batch.resolve([job], workspace=tmp_path)[1]["hits"] == 1


def test_keys_preserve_order_purpose_budget_stereo_and_boundaries():
    a, b = "C[C@H](O)CC", "CCO"
    keys = [
        solver.Request(*args).key
        for args in [
            (a, b, 2),
            (a, b, 20),
            (b, a, 2),
            (a, b, 2, "diff_endpoints"),
            ("C[C@@H](O)CC", b, 2),
            ("CC[C@@H](O)C", b, 2),
        ]
    ]
    assert len(set(keys)) == len(keys)
    assert solver.Request(a, b, 2, boundaries=((1, 2), (3,))).key not in keys


def test_cache_rechecks_checksum_pattern_and_deduplicates(tmp_path):
    job = solver.Request("C/C=C/C", "C/C=C/C", 2)
    result, metrics = mcs_batch.resolve([None, job, job], workspace=tmp_path)
    assert (metrics["skipped"], metrics["submitted"], metrics["coalesced"]) == (1, 1, 1)
    assert result[job].status == "completed"
    assert mcs_batch.resolve([job], workspace=tmp_path)[1]["hits"] == 1
    for digest in ("corrupt", None):
        value = json.dumps(["NN", 2, 1])
        with sqlite3.connect(mcs_cache.location(tmp_path)) as c:
            c.execute(
                "UPDATE patterns SET value=?,digest=?",
                (value, digest or mcs_cache._digest(job.key, value)),
            )
        new, metrics = mcs_batch.resolve([job], workspace=tmp_path)
        assert new == result and metrics["cache_errors"] == metrics["submitted"] == 1


def test_bad_db_and_disabled_cache_fall_back_without_rewriting(tmp_path):
    job = solver.Request("CC", "CC", 2)
    file = mcs_cache.location(tmp_path)
    file.parent.mkdir(parents=True)
    file.write_bytes(b"broken cache")
    a, stats = mcs_batch.resolve([job], workspace=tmp_path)
    assert a[job].status == "completed" and stats["cache_errors"]
    assert file.read_bytes() == b"broken cache"
    b, stats = mcs_batch.resolve([job], workspace=tmp_path, cache=False)
    assert a == b and not stats["cache_errors"]


def test_concurrent_requests_share_one_inflight_search(monkeypatch, tmp_path):
    job = solver.Request("CC", "CCC", 2)
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def delayed(req):
        calls.append(req)
        entered.set()
        assert release.wait(5)
        return solver.Result("no_match")

    monkeypatch.setattr(solver, "solve", delayed)
    original = mcs_batch._compute

    def observe(jobs, *args):
        if not jobs:
            release.set()
        return original(jobs, *args)

    monkeypatch.setattr(mcs_batch, "_compute", observe)
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(mcs_batch.resolve, [job], workspace=tmp_path)
        assert entered.wait(5)
        second = pool.submit(mcs_batch.resolve, [job], workspace=tmp_path)
        assert first.result()[0] == second.result()[0]
        assert second.result()[1]["coalesced"] == 1
    assert calls == [job]


@pytest.mark.parametrize("backend", ["thread", "process"])
def test_real_parallel_and_cached_patterns_equal_serial(tmp_path, backend):
    jobs = [solver.Request(s, s, 2) for s in ("C/C=C/C", "C[C@H](O)CC", "CO", "N#N")]
    ref, _ = mcs_batch.resolve(jobs, backend="inline", cache=False)
    cold, metrics = mcs_batch.resolve(jobs, workspace=tmp_path, backend=backend, workers=2)
    warm, again = mcs_batch.resolve(jobs, workspace=tmp_path, backend=backend, workers=2)
    assert cold == ref == warm
    assert metrics["submitted"] == again["hits"] == len(jobs)
    assert again["submitted"] == 0


def test_bound_dominates_completed_mcs():
    pytest.importorskip("numpy")
    from chemex.benchmarks.mcs_gpu import pack, cpu

    pairs = [("CCCO", "CCO"), ("C1CCCCC1", "c1ccccc1"), ("N", "C"), ("C/C=C/C", "C/C=C/CC")]
    hist, idx = pack(pairs)
    for (a, b), bound in zip(pairs, cpu(hist, idx), strict=True):
        res = solver.solve(solver.Request(a, b, 2))
        assert res.bonds <= bound <= min(Chem.MolFromSmiles(s).GetNumBonds() for s in (a, b))


def test_broken_executor_is_pending_and_next_request_can_recover(tmp_path, monkeypatch):
    from concurrent.futures import BrokenExecutor

    def fail_start(*args):
        raise BrokenExecutor("unable to start")

    item = dict(prev_smiles="C[C@H](O)CC", next_smiles="C[C@H](O)CC", mcs_timeout=3)
    job = st.step_request(item)
    with monkeypatch.context() as mp:
        mp.setattr(mcs_batch, "_pool", fail_start)
        patterns, _ = mcs_batch.resolve([job], workspace=tmp_path, workers=2)
    sv = st.step_verify(item, patterns=patterns)
    assert not sv["passed"] and "MCS_WORKER_ERROR" in sv["warnings"]
    patterns, metrics = mcs_batch.resolve([job], workspace=tmp_path, workers=1)
    assert metrics["submitted"] == 1 and patterns[job].status == "completed"


def test_cap_does_not_silently_select_first_mapping(monkeypatch):
    from chemex.engine import stereo_mapping

    monkeypatch.setattr(stereo_mapping, "CAP", 1)
    item = check("C[C@H](O)CC", "C[C@H](O)CC.C[C@@H](O)CC")
    lock = item["layers"]["stereo_lock"]
    assert lock["reason_codes"] == ["MCS_MAPPING_TRUNCATED"]
    assert lock["status"] == "pending" and lock["assigned_product_sites"] == 2
    assert lock["checked_sites"] == 0 and not item["passed"]
    assert check("C[C@H](O)CC", "CC(O)CC")["layers"]["stereo_lock"]["assigned_product_sites"] == 0
