"""X1: read-only review-queue projection cache and invalidation tests.

All writes happen in per-test temporary copies of the frozen reference cohort;
the production ledgers are only opened read-only by the fixture backup.
"""
from __future__ import annotations

import json
import os
import shutil
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from chemex import paths
from chemex.workbench import p6c_review_adapter as adapter


def _json(value):
    return json.dumps(value, ensure_ascii=False)


def _direct(root, paper="", light="", tier="", status="all"):
    return adapter._queue_direct(root, paper=paper, light=light, tier=tier, status=status)


def _assert_direct(root, **kwargs):
    expected = _direct(root, **kwargs)
    actual = adapter.queue(root, **kwargs)
    assert actual == expected
    assert _json(actual) == _json(expected)
    return actual


def _db(root, paper):
    return root / "skills" / paper / "state.sqlite3"


def _read_unit(writer, paper):
    row = writer.execute("SELECT rowid, data_json FROM units WHERE paper_id=? ORDER BY rowid LIMIT 1",
                         (paper,)).fetchone()
    return row[0], json.loads(row[1])


def _same_length_label(label, suffix="Z"):
    return label[:-1] + (suffix if label[-1] != suffix else "Y")


@pytest.fixture(scope="module")
def reference_root(tmp_path_factory):
    root = tmp_path_factory.mktemp("x1-reference") / "ws"
    sources = sorted((paths.p6c_state_dir() / "skills").glob("*/state.sqlite3"))
    assert len(sources) == 10, f"expected frozen 10-paper cohort, got {len(sources)}"
    for src in sources:
        dst = root / "skills" / src.parent.name / "state.sqlite3"
        dst.parent.mkdir(parents=True)
        with closing(adapter.connect(src)) as source, closing(sqlite3.connect(dst)) as target:
            source.backup(target)
    return root


@pytest.fixture
def root(reference_root, tmp_path):
    target = tmp_path / "ws"
    shutil.copytree(reference_root, target)
    return target


@pytest.fixture(autouse=True)
def _isolated_queue_cache(monkeypatch):
    monkeypatch.setenv(adapter.QUEUE_CACHE_ENV, "1")
    adapter.clear_queue_cache()
    yield
    adapter.clear_queue_cache()


def test_full_and_filtered_queue_match_direct(root):
    full = _assert_direct(root)
    assert (len(full["papers"]), len(full["reactions"]), full["count"], full["total"]) == (10, 268, 268, 268)
    assert sum(p["hrms_conflict"] for p in full["papers"]) == 11
    ranks = [("YELLOW", "RED", "GREEN").index(r["light"]) for r in full["reactions"]]
    assert ranks == sorted(ranks)
    for light in ("GREEN", "YELLOW", "RED"):
        filtered = _assert_direct(root, light=light)
        assert filtered["papers"] == full["papers"]
        assert all(r["light"] == light for r in filtered["reactions"])
        assert filtered["count"] == filtered["total"] == len(filtered["reactions"])
    first_paper = full["papers"][0]["paper_id"]
    for kwargs in (
        {"paper": first_paper},
        {"paper": first_paper, "light": "GREEN"},
        {"paper": full["papers"][-1]["paper_id"], "tier": "VERIFIED_DRAWN"},
        {"tier": "INFERRED_BRIDGED"},
        {"tier": "UNRESOLVED_GAP", "light": "RED"},
    ):
        filtered = _assert_direct(root, **kwargs)
        assert filtered["papers"] == full["papers"]
        if kwargs.get("paper"):
            assert all(r["paper_id"] == kwargs["paper"] for r in filtered["reactions"])
        if kwargs.get("light"):
            assert all(r["light"] == kwargs["light"] for r in filtered["reactions"])
        if kwargs.get("tier"):
            assert all(r["provenance_tier"] == kwargs["tier"] for r in filtered["reactions"])
    for status in ("all", "", "candidate", "needs_review", "verified", "rejected", "bogus"):
        filtered = _assert_direct(root, status=status)
        assert filtered["papers"] == full["papers"]
        if status not in ("all", ""):
            assert all(r["candidate_status"] == status for r in filtered["reactions"])
        assert filtered["count"] == filtered["total"] == len(filtered["reactions"])


def test_warm_cache_reuses_readers_and_direct_switch(root, monkeypatch):
    adapter.clear_queue_cache()
    real_connect = adapter.connect
    calls = []

    def counted_connect(db, write=False, **kwargs):
        calls.append((Path(db).name, bool(write), kwargs.get("check_same_thread")))
        return real_connect(db, write, **kwargs)

    monkeypatch.setattr(adapter, "connect", counted_connect)
    first = adapter.queue(root)
    assert len(calls) == 10
    assert all(write is False and flag is False for _, write, flag in calls)
    assert adapter.queue_cache_info(root)["readers"] == 10
    for _ in range(5):
        assert adapter.queue(root) == first
        adapter.queue(root, light="GREEN")
        adapter.queue(root, paper=first["papers"][0]["paper_id"])
    assert len(calls) == 10
    expected_green = _direct(root, light="GREEN")
    calls.clear()
    monkeypatch.setenv(adapter.QUEUE_CACHE_ENV, "0")
    for _ in range(2):
        assert adapter.queue(root, light="GREEN") == expected_green
    assert len(calls) == 20
    assert all(write is False and flag is None for _, write, flag in calls)
    assert adapter.queue_cache_info(root)["readers"] == 0
    monkeypatch.setenv(adapter.QUEUE_CACHE_ENV, "1")
    calls.clear()
    assert adapter.queue(root, light="GREEN") == expected_green
    assert len(calls) == 10 and all(write is False and flag is False for _, write, flag in calls)
    assert adapter.queue(root, light="GREEN") == expected_green
    assert len(calls) == 10
    info = adapter.queue_cache_info()
    assert info["roots"] == 1 and info["readers"] == 10 and info["papers"] == 10


def test_external_commit_data_version_refreshes_cached_ledger(root):
    queue = adapter.queue(root)
    info_before = adapter.queue_cache_info(root)
    pick = next(r for r in queue["reactions"] if r["light"] == "YELLOW")
    paper = pick["paper_id"]
    db = _db(root, paper)
    with closing(adapter.connect(db, True)) as writer:
        rowid, unit = _read_unit(writer, paper)
        old_label = unit["label"]
        new_label = _same_length_label(old_label)
        assert new_label != old_label
        unit["label"] = new_label
        with writer:
            writer.execute("UPDATE units SET data_json=? WHERE rowid=?",
                           (json.dumps(unit, ensure_ascii=False), rowid))
    actual = adapter.queue(root)
    assert any(r["entry_label"] == new_label for r in actual["reactions"])
    assert all(r["entry_label"] != old_label for r in actual["reactions"] if r["reaction_id"] == pick["reaction_id"])
    expected = _direct(root)
    assert actual == expected and _json(actual) == _json(expected)
    info_after = adapter.queue_cache_info(root)
    assert info_after["readers"] == info_before["readers"] == 10
    assert info_after["papers"] == 10


def test_verdict_write_bypasses_cache_and_invalidates_root(root):
    queue = adapter.queue(root)
    assert adapter.queue_cache_info(root)["readers"] == 10
    pick = next(r for r in queue["reactions"]
                if r["light"] == "GREEN" and r["candidate_status"] == "candidate")
    result = adapter.verdict(root, dict(reaction_id=pick["reaction_id"],
                                       expected_revision=pick["revision"],
                                       verdict="CONFIRMED"), "x1-test", staging=True)
    assert result == {"ok": True, "revision": pick["revision"] + 1, "verdict": "CONFIRMED"}
    assert adapter.queue_cache_info(root)["readers"] == 0
    after = adapter.queue(root)
    row = next(r for r in after["reactions"] if r["reaction_id"] == pick["reaction_id"])
    assert row["candidate_status"] == "verified" and row["review_status"] == "CONFIRMED"
    assert row["revision"] == pick["revision"] + 1
    expected = _direct(root)
    assert after == expected and _json(after) == _json(expected)
    detail = adapter.detail(root, pick["reaction_id"])
    assert detail["review_p6c"]["audit_log"][-1]["decision"] == "CONFIRMED"
    assert detail["review_status"] == "CONFIRMED"
    other = next(r for r in after["reactions"]
                 if r["reaction_id"] != pick["reaction_id"]
                 and r["candidate_status"] == "candidate")
    rejected = adapter.verdict(root, dict(reaction_id=other["reaction_id"],
                                          expected_revision=other["revision"],
                                          verdict="REJECTED"), "x1-test", staging=True)
    assert rejected["verdict"] == "REJECTED"
    final = _assert_direct(root)
    rejected_row = next(r for r in final["reactions"] if r["reaction_id"] == other["reaction_id"])
    assert rejected_row["candidate_status"] == "rejected" and rejected_row["review_status"] == "REJECTED"
    only_rejected = _assert_direct(root, status="rejected")
    assert [r["reaction_id"] for r in only_rejected["reactions"]] == [other["reaction_id"]]
    assert only_rejected["papers"] == final["papers"]


def test_meta_gate_change_invalidates_cached_m4_frozen(root):
    queue = adapter.queue(root)
    assert all(r["m4_frozen"] for r in queue["reactions"])
    paper = queue["papers"][0]["paper_id"]
    db = _db(root, paper)
    with closing(adapter.connect(db, True)) as writer:
        row = writer.execute("SELECT meta_json FROM papers WHERE paper_id=?", (paper,)).fetchone()
        meta = json.loads(row[0])
        gate = dict(meta.get("p6_gate") or {})
        gate.update({"m4_state": "ready_for_review", "manual_review_unlocked": True, "m4_frozen": False})
        meta["p6_gate"] = gate
        meta["m4_state"] = "ready_for_review"
        with writer:
            writer.execute("UPDATE papers SET meta_json=? WHERE paper_id=?",
                           (json.dumps(meta, ensure_ascii=False), paper))
    fresh = adapter.queue(root)
    assert all(not r["m4_frozen"] for r in fresh["reactions"] if r["paper_id"] == paper)
    assert all(r["m4_frozen"] for r in fresh["reactions"] if r["paper_id"] != paper)
    expected = _direct(root)
    assert fresh == expected and _json(fresh) == _json(expected)


def test_rules_version_and_entrypoint_changes_invalidate_cache(root, monkeypatch):
    real_classify = adapter.p6c_triage.classify_unit
    base_version = adapter.QUEUE_CACHE_RULES_VERSION
    expected_red = _direct(root, light="RED")
    counted = {"n": 0}

    def counting_classify(unit, meta=None):
        counted["n"] += 1
        return real_classify(unit, meta)

    monkeypatch.setattr(adapter.p6c_triage, "classify_unit", counting_classify)
    adapter.clear_queue_cache()
    first = adapter.queue(root)
    assert counted["n"] == 268
    counted["n"] = 0
    assert adapter.queue(root, light="RED") == expected_red
    assert counted["n"] == 0
    monkeypatch.setattr(adapter, "QUEUE_CACHE_RULES_VERSION", base_version + "-bump")
    counted["n"] = 0
    second = adapter.queue(root)
    assert counted["n"] == 268
    assert second == first
    # A replacement rule entry point also invalidates even with the same version string.
    wrapper_calls = {"n": 0}

    def wrapped_classify(unit, meta=None):
        wrapper_calls["n"] += 1
        return real_classify(unit, meta)

    monkeypatch.setattr(adapter, "QUEUE_CACHE_RULES_VERSION", base_version)
    monkeypatch.setattr(adapter.p6c_triage, "classify_unit", wrapped_classify)
    assert adapter.queue(root) == first
    assert wrapper_calls["n"] == 268
    # Semantic rule change through the live entry point: cached projection must agree with direct.

    def recolor(unit, meta=None):
        info = dict(real_classify(unit, meta))
        if info["light"] == "GREEN":
            info["light"] = "YELLOW"
        return info

    monkeypatch.setattr(adapter.p6c_triage, "classify_unit", recolor)
    changed = adapter.queue(root)
    expected = _direct(root)
    assert changed == expected and _json(changed) == _json(expected)
    assert not any(r["light"] == "GREEN" for r in changed["reactions"])


def test_same_size_same_mtime_replacement_refreshes_cache(root, tmp_path):
    queue = adapter.queue(root)
    paper = queue["papers"][0]["paper_id"]
    db = _db(root, paper)
    before = db.stat()
    replacement = tmp_path / "replacement.sqlite3"
    with closing(adapter.connect(db)) as source, closing(sqlite3.connect(replacement)) as target:
        source.backup(target)
    con = sqlite3.connect(replacement)
    try:
        con.isolation_level = None
        assert con.execute("PRAGMA journal_mode=DELETE").fetchone()[0].lower() == "delete"
        rowid, unit = _read_unit(con, paper)
        old_label = unit["label"]
        new_label = _same_length_label(old_label, "Q")
        assert new_label != old_label
        unit["label"] = new_label
        con.execute("BEGIN")
        con.execute("UPDATE units SET data_json=? WHERE rowid=?",
                    (json.dumps(unit, ensure_ascii=False), rowid))
        con.execute("COMMIT")
    finally:
        con.close()
    assert replacement.stat().st_size == before.st_size
    old_header = db.read_bytes()[:100]
    shutil.copyfile(replacement, db)
    os.utime(db, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = db.stat()
    assert (after.st_size, after.st_mtime_ns, after.st_ino) == (before.st_size, before.st_mtime_ns, before.st_ino)
    assert db.read_bytes()[:100] != old_header
    fresh = adapter.queue(root)
    assert any(r["entry_label"] == new_label for r in fresh["reactions"] if r["paper_id"] == paper)
    assert all(r["entry_label"] != old_label for r in fresh["reactions"] if r["paper_id"] == paper)
    expected = _direct(root)
    assert fresh == expected and _json(fresh) == _json(expected)
    assert adapter.queue_cache_info(root)["readers"] == 10


def test_added_and_disappeared_ledgers_are_discovered_and_pruned(root, monkeypatch):
    queue = adapter.queue(root)
    source_paper = queue["papers"][0]["paper_id"]
    new_paper = "WX1ADDED"
    source = _db(root, source_paper)
    added_db = _db(root, new_paper)
    added_db.parent.mkdir(parents=True)
    with closing(adapter.connect(source)) as src, closing(sqlite3.connect(added_db)) as dst:
        src.backup(dst)
    with closing(adapter.connect(added_db, True)) as writer:
        with writer:
            writer.execute("UPDATE papers SET paper_id=?", (new_paper,))
            writer.execute("UPDATE units SET paper_id=?", (new_paper,))
    added = adapter.queue(root)
    assert len(added["papers"]) == 11 and new_paper in {p["paper_id"] for p in added["papers"]}
    expected_added = _direct(root)
    assert added == expected_added and _json(added) == _json(expected_added)
    # Windows keeps an open SQLite handle locked, so exercise deletion at the
    # real discovery boundary; cache pruning must close that reader and drop
    # every stale row/stat for the disappeared ledger.
    real_databases = adapter.databases
    monkeypatch.setattr(adapter, "databases",
                        lambda r: [p for p in real_databases(r) if p.parent.name != new_paper])
    disappeared = adapter.queue(root)
    assert len(disappeared["papers"]) == 10
    assert new_paper not in {p["paper_id"] for p in disappeared["papers"]}
    expected_disappeared = _direct(root)
    assert disappeared == expected_disappeared and _json(disappeared) == _json(expected_disappeared)
    assert adapter.queue_cache_info(root)["readers"] == 10
    added_db.unlink()
    shutil.rmtree(added_db.parent)
    monkeypatch.setattr(adapter, "databases", real_databases)
    remaining = adapter.queue(root)
    assert len(remaining["papers"]) == 10
    expected_remaining = _direct(root)
    assert remaining == expected_remaining and _json(remaining) == _json(expected_remaining)
    assert adapter.queue_cache_info(root)["readers"] == 10


def test_different_workspace_roots_are_isolated(reference_root, root, tmp_path):
    baseline = adapter.queue(root)
    other = tmp_path / "ws_other"
    shutil.copytree(reference_root, other)
    paper = baseline["papers"][0]["paper_id"]
    db = _db(other, paper)
    with closing(adapter.connect(db, True)) as writer:
        rowid, unit = _read_unit(writer, paper)
        old_label = unit["label"]
        new_label = _same_length_label(old_label, "R")
        assert new_label != old_label
        unit["label"] = new_label
        with writer:
            writer.execute("UPDATE units SET data_json=? WHERE rowid=?",
                           (json.dumps(unit, ensure_ascii=False), rowid))
    changed = adapter.queue(other)
    assert any(r["entry_label"] == new_label for r in changed["reactions"] if r["paper_id"] == paper)
    assert all(r["entry_label"] != new_label for r in baseline["reactions"] if r["paper_id"] == paper)
    assert adapter.queue(root) == baseline
    assert changed == _direct(other) and baseline == _direct(root)
    info = adapter.queue_cache_info()
    assert info["roots"] == 2 and info["readers"] == 20 and info["papers"] == 20


def test_cached_objects_are_not_shared_mutables(root):
    expected = _direct(root)
    first = adapter.queue(root)
    assert first == expected and _json(first) == _json(expected)
    first["reactions"][0]["entry_label"] = "MUTATED"
    first["reactions"][0]["flags"].append("MUTATED")
    first["reactions"].pop()
    first["papers"][0]["count"] = -1
    again = adapter.queue(root)
    assert again == expected and _json(again) == _json(expected)
    assert adapter.queue_cache_info(root)["papers"] == 10


def test_concurrent_threads_share_bounded_readers_without_mixed_results(root, monkeypatch):
    full = _direct(root)
    queries = [
        {}, {"light": "GREEN"}, {"light": "YELLOW"}, {"light": "RED"},
        {"paper": full["papers"][0]["paper_id"]},
        {"paper": full["papers"][-1]["paper_id"], "light": "GREEN"},
        {"tier": "VERIFIED_DRAWN"}, {"status": "candidate"},
    ]
    expected = {tuple(sorted(q.items())): _direct(root, **q) for q in queries}
    adapter.clear_queue_cache()
    real_connect = adapter.connect
    lock = threading.Lock()
    calls = []

    def counted_connect(db, write=False, **kwargs):
        with lock:
            calls.append((Path(db).name, bool(write), kwargs.get("check_same_thread")))
        return real_connect(db, write, **kwargs)

    monkeypatch.setattr(adapter, "connect", counted_connect)
    work = queries * 4
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda q: adapter.queue(root, **q), work))
    for query, result in zip(work, results):
        expected_result = expected[tuple(sorted(query.items()))]
        assert result == expected_result and _json(result) == _json(expected_result)
    assert len(calls) == 10
    assert all(write is False and flag is False for _, write, flag in calls)
    info = adapter.queue_cache_info(root)
    assert info["readers"] == 10 and info["papers"] == 10
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda q: adapter.queue(root, **q), work))
    for query, result in zip(work, results):
        assert result == expected[tuple(sorted(query.items()))]
    assert len(calls) == 10


def test_concurrent_writer_keeps_queue_complete_and_eventually_current(root):
    baseline = adapter.queue(root)
    paper = baseline["papers"][0]["paper_id"]
    db = _db(root, paper)
    with closing(adapter.connect(db, True)) as reader:
        _, unit = _read_unit(reader, paper)
    original = unit["label"]
    suffix = original[-2:]
    errors = []
    labels = [original[:-2] + f"{i:02d}" for i in range(1, 9)]

    def writer():
        try:
            for label in labels:
                with closing(adapter.connect(db, True)) as connection:
                    rowid, current = _read_unit(connection, paper)
                    current["label"] = label
                    with connection:
                        connection.execute("UPDATE units SET data_json=? WHERE rowid=?",
                                           (json.dumps(current, ensure_ascii=False), rowid))
                time.sleep(0.004)
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    def reader():
        try:
            for _ in range(12):
                queue = adapter.queue(root)
                if (queue["count"], queue["total"], len(queue["reactions"])) != (268, 268, 268):
                    errors.append(AssertionError("incomplete queue projection"))
                if len(queue["papers"]) != 10 or sum(p["count"] for p in queue["papers"]) != 268:
                    errors.append(AssertionError("inconsistent global paper stats"))
                time.sleep(0.002)
        except Exception as exc:  # pragma: no cover - surfaced below
            errors.append(exc)

    threads = [threading.Thread(target=writer)] + [threading.Thread(target=reader) for _ in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert not any(thread.is_alive() for thread in threads)
    assert errors == []
    final = adapter.queue(root)
    assert all(r["entry_label"] != original for r in final["reactions"] if r["paper_id"] == paper)
    assert any(r["entry_label"] == labels[-1] for r in final["reactions"] if r["paper_id"] == paper)
    expected = _direct(root)
    assert final == expected and _json(final) == _json(expected)
    assert adapter.queue_cache_info(root)["readers"] == 10


def test_cache_read_version_failure_falls_back_to_direct(root, monkeypatch):
    expected = _direct(root)
    adapter.clear_queue_cache()
    assert adapter.queue(root) == expected
    real_version = adapter._read_version
    state = {"n": 0}

    def flaky_version(conn):
        state["n"] += 1
        if state["n"] == 1:
            raise sqlite3.OperationalError("simulated cached reader failure")
        return real_version(conn)

    monkeypatch.setattr(adapter, "_read_version", flaky_version)
    actual = adapter.queue(root)
    assert actual == expected and _json(actual) == _json(expected)
    assert state["n"] == 1
    assert adapter.queue_cache_info(root)["readers"] == 0
    monkeypatch.setattr(adapter, "_read_version", real_version)
    assert adapter.queue(root) == expected
    assert adapter.queue_cache_info(root)["readers"] == 10


def test_snapshot_failure_during_refresh_falls_back_to_direct(root, monkeypatch):
    queue = adapter.queue(root)
    paper = queue["papers"][0]["paper_id"]
    db = _db(root, paper)
    with closing(adapter.connect(db, True)) as writer:
        rowid, unit = _read_unit(writer, paper)
        old_label = unit["label"]
        new_label = _same_length_label(old_label, "S")
        assert new_label != old_label
        unit["label"] = new_label
        with writer:
            writer.execute("UPDATE units SET data_json=? WHERE rowid=?",
                           (json.dumps(unit, ensure_ascii=False), rowid))
    real_latest = adapter.latest
    state = {"n": 0}

    def flaky_latest(conn):
        state["n"] += 1
        if state["n"] == 1:
            raise sqlite3.OperationalError("simulated snapshot failure")
        return real_latest(conn)

    monkeypatch.setattr(adapter, "latest", flaky_latest)
    actual = adapter.queue(root)
    assert any(r["entry_label"] == new_label for r in actual["reactions"] if r["paper_id"] == paper)
    assert state["n"] >= 2
    assert adapter.queue_cache_info(root)["readers"] == 0
    expected = _direct(root)
    assert actual == expected and _json(actual) == _json(expected)


def test_direct_fallback_error_propagates_without_stale_result(root, monkeypatch):
    adapter.queue(root)
    adapter.clear_queue_cache()

    def offline(*args, **kwargs):
        raise sqlite3.OperationalError("offline X1 ledger")

    monkeypatch.setattr(adapter, "connect", offline)
    with pytest.raises(sqlite3.OperationalError, match="offline X1 ledger"):
        adapter.queue(root)
    assert adapter.queue_cache_info(root)["readers"] == 0
    assert adapter.queue_cache_info(root)["papers"] == 0
