"""P5 M4 metrics helper test on isolated E2E review DB (never production)."""
from __future__ import annotations

from pathlib import Path

import pytest

from chemex.scripts import p5_review_metrics

ROOT = Path(__file__).resolve().parents[2]
UI_REVIEW = ROOT / "_scratch" / "chemex_v2_p5" / "ui_verify" / "review" / "02_reactions"
FULL_REVIEW = ROOT / "_scratch" / "chemex_v2_p5" / "cohort_review_full" / "02_reactions"

pytestmark = pytest.mark.skipif(not (UI_REVIEW / "chemex.sqlite3").is_file() or not (FULL_REVIEW / "chemex.sqlite3").is_file(),
                                reason="P5 review verification DBs are not available")


def test_review_metrics_reads_audit_trail_without_inventing_human_truth():
    m = p5_review_metrics.compute(UI_REVIEW)
    t = m["totals"]
    assert t["reactions"] == 25 and t["reviews"] == 4
    assert t["verified"] == 0 and t["rejected"] == 1
    assert t["decisions"] == {"confirm": 2, "reextract": 1, "reject": 1}
    assert t["reactions_touched"] == 1
    assert t["elapsed_minutes_between_first_last"] >= 0
    assert any("false_pass_rate" in x for x in m["limits"])
    # Empty review state is represented as zeros/nulls, never as fake human decisions.
    e = p5_review_metrics.compute(FULL_REVIEW)
    assert e["totals"]["reactions"] == 172 and e["totals"]["reviews"] == 0
    assert e["totals"]["verified"] == 0 and e["totals"]["first_review_at"] is None
