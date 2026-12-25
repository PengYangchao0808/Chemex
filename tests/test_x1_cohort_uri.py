import json
import sqlite3

from chemex.engine import cohort


def _make_ledger(state_root):
    paper_dir = state_root / "PB"
    paper_dir.mkdir(parents=True)
    db = paper_dir / "state.sqlite3"
    meta = {
        "engine_version": "p6", "paper_id": "PB",
        "reaction_graphs": [{
            "graph_id": "g1", "topology": "single_step", "applicable": True,
            "edges_count": 1, "unit_uids": ["u1"],
        }],
    }
    unit = {
        "unit_uid": "u1", "label": "A1", "product_label": "A1",
        "graph_id": "g1", "arrow_id": "a1", "provenance_tier": "VERIFIED_DRAWN",
        "product_smiles": "CCO", "reactant_smiles": ["CC=O"],
        "conditions": {}, "yield_raw": "80%", "status": "converged", "evidence": [],
    }
    con = sqlite3.connect(db)
    try:
        con.execute("CREATE TABLE papers (paper_id TEXT PRIMARY KEY, meta_json TEXT)")
        con.execute("CREATE TABLE units (unit_uid TEXT PRIMARY KEY, paper_id TEXT, label TEXT, "
                    "status TEXT, page INTEGER, data_json TEXT, updated_at TEXT)")
        con.execute("INSERT INTO papers(paper_id, meta_json) VALUES (?, ?)",
                    ("PB", json.dumps(meta, ensure_ascii=False)))
        con.execute("INSERT INTO units(unit_uid, paper_id, label, status, page, data_json, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("u1", "PB", "A1", "converged", 1, json.dumps(unit, ensure_ascii=False), "2026-12-24T00:00:00Z"))
        con.commit()
    finally:
        con.close()
    return db


def test_cohort_reads_state_sqlite_under_hash_and_percent_directory(tmp_path):
    state_root = tmp_path / "workspace #1 50%"
    db = _make_ledger(state_root)
    papers = cohort._read_state_sqlite(db)
    assert len(papers) == 1 and papers[0]["paper_id"] == "PB"
    assert [u["label"] for u in papers[0]["units"]] == ["A1"]
    summary = cohort.gate_from_state_dirs(state_root)
    assert summary["state_available"] is True
    assert summary["papers_total"] == 1 and summary["units_total"] == 1
    assert not any("state_sqlite_unreadable" in w for w in summary["warnings"]), summary["warnings"]