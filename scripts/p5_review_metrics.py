"""Read-only review-effort / decision metrics for a ChemEx P5 review DB.

This does NOT calculate false-pass accuracy (which requires human gold labels);
it records the objective audit trail: decisions per paper, elapsed wall-clock
span between first and last review write, and edit/action counts.  Review-time
is wall-clock between first and last review record, including any breaks.
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

WORKSPACE = Path(__file__).resolve().parents[2]


def _parse(ts: str | None):
    if not ts:
        return None
    try:
        s = str(ts).replace("Z", "+00:00")
        return datetime.fromisoformat(s)
    except Exception:
        return None


def compute(data_dir: str | Path) -> dict[str, Any]:
    db = Path(data_dir).resolve() / "chemex.sqlite3"
    if not db.is_file():
        raise FileNotFoundError(db)
    con = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        papers = {r["paper_id"]: r for r in con.execute("SELECT paper_id, COUNT(*) n FROM reactions GROUP BY paper_id")}
        rows = con.execute("SELECT reaction_id,paper_id,review_status,revision FROM reactions").fetchall()
        reviews = con.execute("SELECT reaction_id,decision,changes,reviewed_at FROM reviews ORDER BY review_id").fetchall()
    finally:
        con.close()
    by_paper = {}
    for pid, r in papers.items():
        prs = [x for x in rows if x["paper_id"] == pid]
        revs = [x for x in reviews if x["reaction_id"] in {y["reaction_id"] for y in prs}]
        decisions = Counter(str(x["decision"] or "") for x in revs)
        times = sorted([t for t in (_parse(x["reviewed_at"]) for x in revs) if t is not None])
        span = round((times[-1] - times[0]).total_seconds() / 60.0, 2) if len(times) >= 2 else 0.0
        edited = sum(1 for x in revs if x["changes"] and str(x["changes"]).strip() not in {"", "{}"})
        by_paper[pid] = {
            "total": len(prs), "verified": sum(1 for x in prs if x["review_status"] == "human_confirmed"),
            "rejected": sum(1 for x in prs if x["review_status"] == "rejected"),
            "needs_review": sum(1 for x in prs if x["review_status"] == "needs_review"),
            "candidate": sum(1 for x in prs if x["review_status"] == "draft"),
            "reviews": len(revs), "reactions_touched": len({x["reaction_id"] for x in revs}),
            "decisions": dict(decisions), "reviews_with_changes": edited,
            "first_review_at": times[0].isoformat() if times else None,
            "last_review_at": times[-1].isoformat() if times else None,
            "elapsed_minutes_between_first_last": span,
        }
    all_dec = Counter(str(x["decision"] or "") for x in reviews)
    times = sorted([t for t in (_parse(x["reviewed_at"]) for x in reviews) if t is not None])
    return {
        "schema": "chemex.p5-review-metrics.v1", "data_dir": str(Path(data_dir).resolve()), "papers": by_paper,
        "totals": {"reactions": len(rows), "reviews": len(reviews), "decisions": dict(all_dec),
                   "verified": sum(1 for x in rows if x["review_status"] == "human_confirmed"),
                   "rejected": sum(1 for x in rows if x["review_status"] == "rejected"),
                   "reactions_touched": len({x["reaction_id"] for x in reviews}),
                   "first_review_at": times[0].isoformat() if times else None,
                   "last_review_at": times[-1].isoformat() if times else None,
                   "elapsed_minutes_between_first_last": round((times[-1] - times[0]).total_seconds() / 60.0, 2) if len(times) >= 2 else 0.0},
        "limits": ["elapsed_minutes_between_first_last is wall-clock from DB timestamps, includes breaks; not per-paper focused time.",
                   "reviews_with_changes counts audit rows with nonempty changes; it is a proxy, not an exact UI click count.",
                   "false_pass_rate / true_defect_recall require independent human gold labels; not computed here.",
                   "Ketcher open count and per-click timing are not persisted by the current UI."],
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True)
    ap.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    out = compute(args.data_dir)
    if args.out:
        p = Path(args.out); p.parent.mkdir(parents=True, exist_ok=True); p.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
