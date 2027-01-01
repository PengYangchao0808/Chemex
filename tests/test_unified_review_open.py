"""Unified library is the single human-review store: review gate must be open."""
from __future__ import annotations

import sqlite3
from contextlib import closing

from chemex.scripts.build_unified_library import _existing_review_count, _open_review_gate
from chemex.state.audit import unlocked


def test_unified_review_gate_is_open():
    meta = {"paper_id": "P", "p6c_mode": True, "documents": []}
    out = _open_review_gate(meta)
    assert out["m4_state"] == "ready_for_review"
    assert out["p6_gate"]["m4_state"] == "ready_for_review"
    assert out["p6_gate"]["manual_review_unlocked"] is True
    assert out["p6_gate"]["m4_frozen"] is False
    assert unlocked(out) is True


def test_existing_review_count_reads_unified_ledgers(tmp_path):
    assert _existing_review_count(tmp_path) == 0
    db = tmp_path / "skills" / "P" / "state.sqlite3"
    db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("CREATE TABLE human_reviews(graph_edge_id TEXT, revision INTEGER)")
        conn.execute("INSERT INTO human_reviews VALUES ('g:1', 1), ('g:1', 2), ('g:2', 1)")
    assert _existing_review_count(tmp_path) == 3
