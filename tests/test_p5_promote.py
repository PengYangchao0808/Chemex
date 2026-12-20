"""P5 M4 last-mile promotion test: only human_confirmed rows can enter production."""
from __future__ import annotations

import hashlib
import shutil
import sqlite3
from pathlib import Path

import pytest

from chemex import p5_promote, review

ROOT = Path(__file__).resolve().parents[2]
REVIEW_ROOT = ROOT / "_scratch" / "chemex_v2_p5" / "review"
REVIEW_DATA = REVIEW_ROOT / "02_reactions"
PROD_DATA = ROOT / "02_reactions"
PROD_DB = PROD_DATA / "chemex.sqlite3"
W200_RID = "EVAL-W2007448868-890beed311c9"

pytestmark = pytest.mark.skipif(not (REVIEW_DATA / "chemex.sqlite3").is_file() or not PROD_DB.is_file(),
                                reason="P5 review baseline or production DB is not available")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_promotion_requires_human_confirmed_and_is_isolated(tmp_path):
    review_root = tmp_path / "review"
    shutil.copytree(REVIEW_ROOT, review_root)
    review_data = review_root / "02_reactions"
    prod_data = tmp_path / "production" / "02_reactions"
    prod_data.mkdir(parents=True)
    shutil.copy2(PROD_DB, prod_data / "chemex.sqlite3")
    prod_before = _sha(prod_data / "chemex.sqlite3")
    real_prod_before = _sha(PROD_DB)
    _con = sqlite3.connect(prod_data / "chemex.sqlite3")
    base_count = int(_con.execute("SELECT COUNT(*) FROM reactions").fetchone()[0]); _con.close()

    # Before any human confirmation, the planner refuses to invent work.
    plan0 = p5_promote.plan_promotion(review_data, prod_data)
    assert plan0["confirmed"] == 0 and plan0["rows"] == []

    # Simulate two trusted loopback human confirmations in the throw-away review copy only.
    review.apply_review_patch(review_data, "RXN-189090", 0, "confirm", changes={}, reviewer="pytest-human",
                              trusted=True, source="pytest", request_id="promote-test-1")
    review.apply_review_patch(review_data, W200_RID, 0, "confirm", changes={}, reviewer="pytest-human",
                              trusted=True, source="pytest", request_id="promote-test-2")
    plan = p5_promote.plan_promotion(review_data, prod_data)
    assert plan["confirmed"] == 2
    assert plan["new_rows"] == 1 and plan["update_rows"] == 1 and plan["conflicts"] == []
    assert {x["reaction_id"] for x in plan["rows"]} == {"RXN-189090", W200_RID}

    out = p5_promote.apply_promotion(review_data, prod_data)
    assert out["applied"] == 2 and out["skipped"] == []
    assert Path(out["backup"]).is_file()
    assert out["after"]["reactions"] == base_count + 1
    assert out["after"]["human_confirmed"] == 2
    con = sqlite3.connect(prod_data / "chemex.sqlite3")
    con.row_factory = sqlite3.Row
    try:
        old = con.execute("SELECT review_status,revision FROM reactions WHERE reaction_id='RXN-189090'").fetchone()
        new = con.execute("SELECT review_status,revision FROM reactions WHERE reaction_id=?", (W200_RID,)).fetchone()
        assert old["review_status"] == "human_confirmed" and old["revision"] == 2
        assert new["review_status"] == "human_confirmed" and new["revision"] == 1
        assert con.execute("SELECT COUNT(*) FROM documents WHERE paper_id='W2007448868'").fetchone()[0] == 1
        assert con.execute("SELECT COUNT(*) FROM evidence WHERE reaction_id=?", (W200_RID,)).fetchone()[0] == 7
        audit = con.execute("SELECT decision,reviewer FROM reviews WHERE request_id='p5-promote:RXN-189090'").fetchone()
        assert audit["decision"] == "confirm" and audit["reviewer"] == "pytest-human"
    finally:
        con.close()

    # Re-planning is an idempotent no-op: already-promoted rows are reported as such.
    again = p5_promote.plan_promotion(review_data, prod_data)
    assert all(x["conflict"] == "already_promoted" for x in again["rows"])
    noop = p5_promote.apply_promotion(review_data, prod_data)
    assert noop["applied"] == 0

    # The real production DB has never been touched; and with no human confirmations it has 0 work.
    assert _sha(PROD_DB) == real_prod_before
    assert p5_promote.plan_promotion(REVIEW_DATA, PROD_DATA)["confirmed"] == 0
    assert _sha(prod_data / "chemex.sqlite3") != prod_before
