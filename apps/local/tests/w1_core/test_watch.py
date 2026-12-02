"""Slice 5 gate: inbox de-bounce, atomic claim and idempotent import.

The watcher must never import a half-written package, must not import the same
file twice even if two passes race, and must survive a bad package.
"""

from __future__ import annotations

import asyncio
import json
import os
import time
from pathlib import Path

import pytest

from chemex_local.watch import InboxWatcher, awatch, is_complete_candidate
from chemex_local.workspace import import_v1_package
from chemex_local.workspace.import_v1 import ImportValidationError

PROJECT = "proj_public_demo"
PAPER = "p05"


@pytest.fixture()
def inbox(workspace):
    """Workspace plus the inbox directory for the p05 paper."""
    from chemex_local.workspace import open_workspace  # noqa: F401  (documents the type)

    workspace.ensure_project(PROJECT, title="Inbox project")
    directory = workspace.inbox_dir(PROJECT, PAPER)
    directory.mkdir(parents=True, exist_ok=True)
    return workspace, {"project_id": PROJECT, "paper_id": PAPER}, directory


def _age(path: Path, seconds: float = 5.0) -> None:
    """Backdate a file so the de-bounce window has elapsed."""
    stamp = time.time() - seconds
    os.utime(path, (stamp, stamp))


def _handler(workspace):
    def handle(path: Path):
        return import_v1_package(workspace, path, PROJECT)

    return handle


def test_finished_package_is_imported_once(inbox, p05_package_path):
    workspace, ref, directory = inbox
    dropped = directory / "pkg_p05.json"
    dropped.write_bytes(p05_package_path.read_bytes())
    _age(dropped)

    watcher = InboxWatcher(workspace, ref, _handler(workspace))
    results = watcher.scan_once()
    assert len(results) == 1
    assert results[0]["ok"] is True
    assert results[0]["result"]["reaction_count"] == 6
    assert not dropped.exists(), "the claimed file must leave the inbox"
    assert (directory / "imported" / "pkg_p05.json").is_file()

    # A second pass sees nothing: the file was already claimed atomically.
    assert watcher.scan_once() == []
    journal = workspace.journal_path(PROJECT, PAPER)
    assert len(journal.read_bytes().splitlines()) == 1


def test_partial_and_temp_files_are_ignored(inbox, p05_package_path):
    workspace, ref, directory = inbox
    payload = p05_package_path.read_bytes()
    for name in ("pkg.json.tmp", "pkg.part", "pkg.json~", ".hidden.json", "pkg.json.crdownload"):
        candidate = directory / name
        candidate.write_bytes(payload)
        _age(candidate)
    # A non-json file is not a package either.
    (directory / "notes.txt").write_text("hi", encoding="utf-8")

    watcher = InboxWatcher(workspace, ref, _handler(workspace))
    assert watcher.scan_once() == []
    assert not workspace.journal_path(PROJECT, PAPER).exists()


def test_fresh_file_is_not_imported_until_the_debounce_elapses(inbox, p05_package_path):
    workspace, ref, directory = inbox
    dropped = directory / "pkg_fresh.json"
    dropped.write_bytes(p05_package_path.read_bytes())

    watcher = InboxWatcher(workspace, ref, _handler(workspace), debounce_seconds=0.5)
    assert watcher.scan_once() == [], "a just-written file is still in flight"
    assert dropped.exists()

    _age(dropped, seconds=2)
    results = watcher.scan_once()
    assert len(results) == 1
    assert results[0]["ok"] is True


def test_candidate_predicate_rejects_empty_and_hidden_files(tmp_path):
    empty = tmp_path / "empty.json"
    empty.write_bytes(b"")
    hidden = tmp_path / ".hidden.json"
    hidden.write_bytes(b"{}")
    good = tmp_path / "good.json"
    good.write_bytes(b"{}")
    now = time.time() + 1  # strictly after every write above
    assert not is_complete_candidate(empty, debounce_seconds=0, now=now)
    assert not is_complete_candidate(hidden, debounce_seconds=0, now=now)
    assert is_complete_candidate(good, debounce_seconds=0, now=now)


def test_bad_package_is_quarantined_and_the_watcher_keeps_going(inbox, p05_package_path):
    workspace, ref, directory = inbox
    bad = directory / "a_bad.json"
    bad.write_bytes(b'{"schemaVersion": "9.9.9"}')
    _age(bad)
    good = directory / "b_good.json"
    good.write_bytes(p05_package_path.read_bytes())
    _age(good)

    watcher = InboxWatcher(workspace, ref, _handler(workspace))
    results = watcher.scan_once()
    assert len(results) == 2
    assert results[0]["ok"] is False
    assert "ImportValidationError" in results[0]["error"]
    assert results[1]["ok"] is True
    assert (directory / "failed" / "a_bad.json").is_file()
    assert not (directory / "failed" / "b_good.json").exists()


def test_two_watchers_cannot_claim_the_same_file(inbox, p05_package_path):
    workspace, ref, directory = inbox
    dropped = directory / "race.json"
    dropped.write_bytes(p05_package_path.read_bytes())
    _age(dropped)

    first = InboxWatcher(workspace, ref, _handler(workspace))
    second = InboxWatcher(workspace, ref, _handler(workspace))
    assert len(first.candidates()) == 1
    assert len(second.candidates()) == 1
    first.scan_once()
    # The second watcher re-scans and finds the file gone.
    assert second.scan_once() == []
    assert len(workspace.journal_path(PROJECT, PAPER).read_bytes().splitlines()) == 1


async def test_awatch_yields_the_imported_package(inbox, p05_package_path):
    workspace, ref, directory = inbox
    dropped = directory / "pkg_async.json"
    dropped.write_bytes(p05_package_path.read_bytes())
    _age(dropped)

    generator = awatch(workspace, ref, _handler(workspace), debounce_seconds=0.1)
    try:
        record = await asyncio.wait_for(anext(generator), timeout=5)
    finally:
        await generator.aclose()
    assert record["ok"] is True
    assert record["result"]["reaction_count"] == 6
    assert (directory / "imported" / "pkg_async.json").is_file()
