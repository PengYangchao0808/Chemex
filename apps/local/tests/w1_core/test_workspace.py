"""Slice 1 gate: workspace journal, projection, recovery and path safety.

Covers TASKBOOK 3.1 / 3.2 and decision D5: durable append, torn-tail recovery,
replay consistency, path-escape refusal, and "exactly one writer wins".
"""

from __future__ import annotations

import copy
import json
import os
import threading
from pathlib import Path

import pytest

from chemex_local.workspace import (
    JournalCorrupt,
    PathEscapeError,
    append_transaction,
    append_transaction_ex,
    content_address,
    decode_reaction_id,
    encode_reaction_id,
    journal_line_hash,
    open_workspace,
    replay_paper,
    resolve_under,
    safe_segment,
    serialize_projection,
    subscribe,
)
from chemex_local.workspace.journal import build_line, scan_journal


def _ingest_body(import_id: str, paper: dict, candidates: list[dict]) -> dict:
    return {
        "kind": "ingest",
        "payload": {
            "import_id": import_id,
            "package_sha256": "b" * 64,
            "paper": paper,
            "candidates": candidates,
        },
    }


def _review_body(reaction: dict, *, event_id: str, op_id: str, actor: str = "local-dev") -> dict:
    after = copy.deepcopy(reaction)
    after["version"] = reaction["version"] + 1
    return {
        "kind": "review",
        "payload": {
            "project_id": reaction["project_id"],
            "paper_id": reaction["paper_id"],
            "reaction_id": reaction["reaction_id"],
            "event_id": event_id,
            "client_op_id": op_id,
            "actor": {"actor_id": actor, "display_name": actor},
            "created_at": "2026-12-01T00:00:00Z",
            "base_version": reaction["version"],
            "next_version": after["version"],
            "baseline_sha256": None,
            "operation": {"kind": "flag", "tag": "other", "note": "test"},
            "before": copy.deepcopy(reaction),
            "after": after,
            "template_added": None,
        },
    }


# --------------------------------------------------------------------------- #
# Normal write path
# --------------------------------------------------------------------------- #


def test_append_writes_journal_and_projection(workspace, p05_paper_fixture, p05_reactions_fixture):
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    line = append_transaction(workspace, ref, _ingest_body("imp_1", p05_paper_fixture, candidates))

    assert line["seq"] == 1
    assert line["previous_sha256"] is None
    assert line["line_sha256"] == journal_line_hash(line)
    assert line["body"]["kind"] == "ingest"

    directory = workspace.paper_dir(ref["project_id"], ref["paper_id"])
    journal = directory / "review_log.jsonl"
    assert journal.is_file()
    raw = journal.read_bytes()
    assert raw.endswith(b"\n")
    assert len(raw.splitlines()) == 1

    reactions = json.loads((directory / "reactions.json").read_text(encoding="utf-8"))
    paper = json.loads((directory / "paper.json").read_text(encoding="utf-8"))
    assert reactions["seq"] == 1
    assert len(reactions["reactions"]) == len(candidates)
    assert paper["paper_id"] == ref["paper_id"]

    # A second transaction chains onto the first.
    second = append_transaction(
        workspace,
        ref,
        _review_body(candidates[0], event_id="evt_1", op_id="op_1"),
    )
    assert second["seq"] == 2
    assert second["previous_sha256"] == line["line_sha256"]


def test_projection_matches_fresh_replay(workspace, p05_paper_fixture, p05_reactions_fixture):
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    append_transaction(workspace, ref, _ingest_body("imp_1", p05_paper_fixture, candidates))
    append_transaction(workspace, ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1"))

    on_disk = json.loads(
        workspace.paper_file(ref["project_id"], ref["paper_id"], "reactions.json").read_text(
            encoding="utf-8"
        )
    )
    replayed = replay_paper(workspace, ref)
    assert replayed == on_disk
    assert replayed["seq"] == 2
    assert replayed["reactions"][0]["version"] == 2


def test_serialize_projection_document_names(p05_paper_fixture, p05_reactions_fixture):
    from chemex_local.workspace import empty_state, apply_body

    state = empty_state(p05_paper_fixture["project_id"], p05_paper_fixture["paper_id"])
    state.seq = 1
    state.previous_sha256 = "c" * 64
    line = build_line(
        project_id=state.project_id,
        paper_id=state.paper_id,
        seq=1,
        previous_sha256=None,
        body=_ingest_body("imp_1", p05_paper_fixture, copy.deepcopy(p05_reactions_fixture["reactions"])),
        created_at="2026-12-01T00:00:00Z",
    )
    apply_body(state, line)
    documents = serialize_projection(state)
    assert set(documents) == {"paper.json", "reactions.json"}
    assert documents["reactions.json"]["schema_version"] == "2.0.0"
    assert documents["reactions.json"]["project_id"] == p05_paper_fixture["project_id"]


# --------------------------------------------------------------------------- #
# Crash / torn tail recovery
# --------------------------------------------------------------------------- #


def test_torn_tail_is_recovered_not_raised(tmp_path, p05_paper_fixture, p05_reactions_fixture):
    root = tmp_path / "ws"
    ws = open_workspace(root)
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    append_transaction(ws, ref, _ingest_body("imp_1", p05_paper_fixture, candidates))

    journal = ws.journal_path(ref["project_id"], ref["paper_id"])
    good_size = journal.stat().st_size
    # Simulate a crash mid-write: half a JSON line, no trailing newline.
    with open(journal, "ab") as handle:
        handle.write(b'{"project_id": "' + ref["project_id"].encode() + b'", "seq": 2, "line_sha')
        handle.flush()
        os.fsync(handle.fileno())
    assert journal.stat().st_size > good_size

    # A fresh process opens the same workspace: recovery, not an exception.
    reopened = open_workspace(root)
    state = reopened.paper_state(ref)
    assert state.seq == 1
    assert len(state.reactions) == len(candidates)
    assert journal.stat().st_size == good_size, "torn tail must be truncated back to the last line"
    assert any("torn journal tail" in warning for warning in state.warnings)

    # And the journal keeps accepting transactions afterwards.
    second = append_transaction(
        reopened, ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1")
    )
    assert second["seq"] == 2


def test_tail_line_with_bad_hash_is_truncated(tmp_path, p05_paper_fixture, p05_reactions_fixture):
    root = tmp_path / "ws"
    ws = open_workspace(root)
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    line = append_transaction(ws, ref, _ingest_body("imp_1", p05_paper_fixture, candidates))
    journal = ws.journal_path(ref["project_id"], ref["paper_id"])
    good_size = journal.stat().st_size

    tampered = dict(line)
    tampered["seq"] = 2
    tampered["previous_sha256"] = line["line_sha256"]
    tampered["line_sha256"] = "0" * 64  # hash does not match the body
    with open(journal, "ab") as handle:
        handle.write(json.dumps(tampered).encode() + b"\n")

    reopened = open_workspace(root)
    state = reopened.paper_state(ref)
    assert state.seq == 1
    assert journal.stat().st_size == good_size
    assert any("torn journal tail" in warning for warning in state.warnings)


def test_mid_journal_corruption_raises(tmp_path, p05_paper_fixture, p05_reactions_fixture):
    root = tmp_path / "ws"
    ws = open_workspace(root)
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    append_transaction(ws, ref, _ingest_body("imp_1", p05_paper_fixture, candidates))
    append_transaction(ws, ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1"))

    journal = ws.journal_path(ref["project_id"], ref["paper_id"])
    lines = journal.read_bytes().split(b"\n")
    broken = json.loads(lines[0])
    broken["line_sha256"] = "1" * 64
    journal.write_bytes(json.dumps(broken).encode() + b"\n" + lines[1] + b"\n")

    with pytest.raises(JournalCorrupt):
        scan_journal(journal, repair=True)


# --------------------------------------------------------------------------- #
# Projection replace failure (Windows sharing violation)
# --------------------------------------------------------------------------- #


def test_projection_replace_failure_keeps_journal(tmp_path, monkeypatch, p05_paper_fixture, p05_reactions_fixture):
    root = tmp_path / "ws"
    ws = open_workspace(root)
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])

    real_replace = os.replace

    def failing_replace(source, destination):
        if Path(destination).name == "reactions.json":
            raise PermissionError(13, "sharing violation", str(destination))
        return real_replace(source, destination)

    monkeypatch.setattr(os, "replace", failing_replace)
    outcome = append_transaction_ex(ws, ref, _ingest_body("imp_1", p05_paper_fixture, candidates))
    assert outcome.created is True
    assert outcome.state.projection_dirty is True
    assert any("projection replace failed" in warning for warning in outcome.warnings)
    monkeypatch.undo()

    journal = ws.journal_path(ref["project_id"], ref["paper_id"])
    assert len(journal.read_bytes().splitlines()) == 1, "the committed line must survive"
    assert not (workspace_path := journal.parent / "reactions.json").exists()

    # Next open replays the journal and rebuilds the projection.
    reopened = open_workspace(root)
    state = reopened.paper_state(ref)
    assert state.seq == 1
    assert len(state.reactions) == len(candidates)
    rebuilt = json.loads(workspace_path.read_text(encoding="utf-8"))
    assert rebuilt["seq"] == 1


# --------------------------------------------------------------------------- #
# Path safety
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "segment",
    [
        "",
        "..",
        ".",
        "../escape",
        "a/b",
        "a\\b",
        "/etc/passwd",
        "C:\\Windows",
        "con",
        "NUL",
        "lpt1",
        "name.",
        "name ",
        "bad:name",
        "tab\tname",
        "\x00",
    ],
)
def test_unsafe_segments_rejected(segment):
    with pytest.raises(PathEscapeError):
        safe_segment(segment)


def test_safe_segments_accepted():
    for segment in ["p05", "proj_public_demo", "rx.a.b.c.d", "B02-p05-r1", "exp_10", "a%2Db"]:
        assert safe_segment(segment) == segment


def test_resolve_under_blocks_escape(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    (tmp_path / "outside").mkdir()
    with pytest.raises(PathEscapeError):
        resolve_under(root, "..", "outside")
    assert resolve_under(root, "projects", "p1").is_relative_to(root.resolve())


def test_content_address_requires_lowercase_hex():
    good = "a" * 64
    assert content_address(good, ".pdf") == good + ".pdf"
    for bad in ["A" * 64, "a" * 63, "g" * 64, "", "../" + "a" * 64]:
        with pytest.raises(PathEscapeError):
            content_address(bad, ".pdf")
    with pytest.raises(PathEscapeError):
        content_address(good, ".exe")


def test_workspace_refuses_escaping_ids(workspace):
    with pytest.raises(PathEscapeError):
        workspace.paper_dir("..", "p05")
    with pytest.raises(PathEscapeError):
        workspace.paper_dir("proj", "..")
    with pytest.raises(PathEscapeError):
        append_transaction(workspace, {"project_id": "p", "paper_id": "../x"}, {"kind": "ingest"})


# --------------------------------------------------------------------------- #
# Concurrency: exactly one writer wins
# --------------------------------------------------------------------------- #


def test_concurrent_serial_appends_get_unique_seq(workspace, p05_paper_fixture, p05_reactions_fixture):
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    append_transaction(workspace, ref, _ingest_body("imp_0", p05_paper_fixture, candidates))

    seqs: list[int] = []
    errors: list[BaseException] = []
    lock = threading.Lock()

    def worker(index: int) -> None:
        try:
            line = append_transaction(
                workspace,
                ref,
                _review_body(candidates[0], event_id=f"evt_{index}", op_id=f"op_{index}"),
            )
            with lock:
                seqs.append(line["seq"])
        except BaseException as error:  # pragma: no cover - reported below
            with lock:
                errors.append(error)

    threads = [threading.Thread(target=worker, args=(index,)) for index in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert sorted(seqs) == list(range(2, 10))
    assert len(set(seqs)) == len(seqs)
    journal_lines = workspace.journal_path(ref["project_id"], ref["paper_id"]).read_bytes().splitlines()
    assert len(journal_lines) == 9


def test_concurrent_dedupe_append_creates_exactly_once(workspace, p05_paper_fixture, p05_reactions_fixture):
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    body = _ingest_body("imp_race", p05_paper_fixture, candidates)

    created: list[int] = []
    lines: list[dict] = []
    lock = threading.Lock()

    def worker() -> None:
        outcome = append_transaction_ex(workspace, ref, body, dedupe_key="ingest:imp_race")
        with lock:
            created.append(1 if outcome.created else 0)
            lines.append(outcome.line)

    threads = [threading.Thread(target=worker) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(created) == 1, f"exactly one append must commit, got {sum(created)}"
    assert len({line["seq"] for line in lines}) == 1
    assert len(workspace.journal_path(ref["project_id"], ref["paper_id"]).read_bytes().splitlines()) == 1


def test_subscribers_only_see_committed_changes(workspace, p05_paper_fixture, p05_reactions_fixture):
    ref = {"project_id": p05_paper_fixture["project_id"], "paper_id": p05_paper_fixture["paper_id"]}
    candidates = copy.deepcopy(p05_reactions_fixture["reactions"])
    events: list[dict] = []
    unsubscribe = subscribe(workspace, ref, events.append)

    append_transaction(workspace, ref, _ingest_body("imp_1", p05_paper_fixture, candidates))
    append_transaction_ex(workspace, ref, _ingest_body("imp_1", p05_paper_fixture, candidates), dedupe_key="ingest:imp_1")
    append_transaction(workspace, ref, _review_body(candidates[0], event_id="evt_1", op_id="op_1"))
    unsubscribe()
    append_transaction(workspace, ref, _review_body(candidates[1], event_id="evt_2", op_id="op_2"))

    assert [event["kind"] for event in events] == ["ingested", "review_committed"]
    assert [event["seq"] for event in events] == [1, 2]


# --------------------------------------------------------------------------- #
# Id codec parity with contracts/v2/runtime.mjs
# --------------------------------------------------------------------------- #


def test_reaction_id_roundtrip_matches_golden_fixture(p05_reactions_fixture):
    for reaction in p05_reactions_fixture["reactions"]:
        parts = decode_reaction_id(reaction["reaction_id"])
        assert parts["paper_id"] == "p05"
        assert parts["run_id"] == "B02-p05-r1"
        assert encode_reaction_id(parts) == reaction["reaction_id"]
        assert "-" not in reaction["reaction_id"].split(".", 1)[1].split(".")[0].replace("%2D", "")


@pytest.mark.parametrize(
    "bad",
    [
        "p05.B02.exp_10",  # no prefix
        "rx.p05.B02.exp_10",  # too few segments
        "rx.p05.B02%2dp05.exp_10",  # lowercase escape is not canonical
        "rx.p05.B02 p05.exp_10",  # raw unsafe character
        "rx.p05..exp_10",  # empty component
    ],
)
def test_non_canonical_reaction_ids_rejected(bad):
    from chemex_local.workspace import ContractError

    with pytest.raises(ContractError):
        decode_reaction_id(bad)
