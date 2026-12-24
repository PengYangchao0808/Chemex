from __future__ import annotations

import sqlite3

import pytest

from chemex import candidate_store as candidates, store


def _tables(db):
    c = sqlite3.connect(str(db))
    try:
        return {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
    finally:
        c.close()


def test_candidate_schema_is_additive_idempotent_and_leaves_reaction_tables_untouched(tmp_path):
    db = tmp_path / "chemex.sqlite3"
    conn = store.connect(tmp_path)
    before = _tables(db)
    assert "structure_candidates" not in before and "reactions" in before
    assert candidates.ensure_candidate_schema(conn) is True
    after1 = _tables(db)
    assert "structure_candidates" in after1 and after1 - before == {"structure_candidates"}
    cols = [r[1] for r in conn.execute("PRAGMA table_info(structure_candidates)")]
    expected = ["candidate_id", "reaction_id", "paper_id", "doc_id", "page", "bbox_norm_json", "bbox_points_json", "crop_path",
                "provider", "model_version", "input_sha256", "objects_json", "reaction_smiles", "mapping_json",
                "hrms_status", "confidence", "status", "warnings_json", "created_at"]
    assert cols == expected
    # second call is a no-op; no reactions/reviews/evidence table definitions were changed
    reaction_sql = conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='reactions'").fetchone()[0]
    assert candidates.ensure_candidate_schema(conn) is False
    assert _tables(db) == after1
    assert conn.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='reactions'").fetchone()[0] == reaction_sql
    assert conn.execute("SELECT COUNT(*) FROM reactions").fetchone()[0] == 0
    conn.close()


def test_candidate_roundtrip_json_fields_and_deterministic_id(tmp_path):
    conn = store.connect(tmp_path)
    kwargs = dict(reaction_id="RXN-1", paper_id="P1", doc_id="D1", page=3, bbox_norm=[0.1, 0.2, 0.3, 0.4],
                  bbox_points=[10, 20, 30, 40], crop_path="assets/crops/x.png", provider="molparser",
                  model_version="molparser-1.0.0", input_sha256="a" * 64, objects=[{"smiles": "CCO", "confidence": 0.9}],
                  reaction_smiles="CCO>>CC=O", mapping={"mapping_source": "rdkit_mcs"}, hrms_status="HRMS_MATCH", confidence=0.9)
    cid1 = candidates.seed_from_objects(conn, **kwargs)
    cid2 = candidates.seed_from_objects(conn, **kwargs)
    assert cid1 == cid2 and cid1.startswith("CAND-")
    assert conn.execute("SELECT COUNT(*) FROM structure_candidates").fetchone()[0] == 1
    rows = candidates.list_candidates(conn, "RXN-1")
    assert len(rows) == 1 and rows[0]["candidate_id"] == cid1
    row = rows[0]
    assert row["bbox_norm"] == [0.1, 0.2, 0.3, 0.4] and row["objects"][0]["smiles"] == "CCO"
    assert row["mapping"] == {"mapping_source": "rdkit_mcs"} and row["warnings"] == [] and row["status"] == "candidate"
    assert row["hrms_status"] == "HRMS_MATCH" and row["provider"] == "molparser"
    assert candidates.list_candidates(conn, "RXN-2") == []
    summary = candidates.candidate_summary(conn, "RXN-1")
    assert summary["count"] == 1 and summary["by_status"] == {"candidate": 1}
    conn.close()


def test_read_only_listing_tolerates_absent_candidate_table(tmp_path):
    db = tmp_path / "chemex.sqlite3"
    conn = store.connect(tmp_path)
    before = _tables(db)
    assert candidates.list_candidates(conn, "RXN-nope") == []
    assert candidates.candidate_summary(conn)["migrated"] is False
    assert "structure_candidates" not in _tables(db) and _tables(db) == before
    conn.close()


def test_candidate_status_update_never_touches_reactions_or_reviews(tmp_path):
    conn = store.connect(tmp_path)
    cid = candidates.seed_from_objects(conn, reaction_id="RXN-9", objects=[], provider="test", confidence=0.1)
    counts = {t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("reactions", "reviews", "evidence")}
    assert candidates.review_candidate(conn, cid, status="needs_review", note="check proton count")
    row = candidates.list_candidates(conn, "RXN-9")[0]
    assert row["status"] == "needs_review" and row["warnings"][-1]["note"] == "check proton count"
    assert {t: conn.execute("SELECT COUNT(*) FROM " + t).fetchone()[0] for t in ("reactions", "reviews", "evidence")} == counts
    assert candidates.review_candidate(conn, "CAND-missing", status="accepted") is False
    with pytest.raises(ValueError):
        candidates.review_candidate(conn, cid, status="published")
    with pytest.raises(ValueError):
        candidates.insert_candidate(conn, {"reaction_id": "RXN-1", "provider": "x", "status": "bogus"})
    conn.close()


def test_migrate_database_function_adds_only_candidate_table(tmp_path):
    db = tmp_path / "chemex.sqlite3"
    conn = store.connect(tmp_path); conn.close()
    before = _tables(db)
    assert candidates.migrate_database(db) is True
    assert candidates.migrate_database(db) is False
    assert _tables(db) - before == {"structure_candidates"}