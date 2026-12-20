"""Build the isolated P5 review library from frozen P4 artifacts (M1).

Example (from workspace root):
    .venv\Scripts\python.exe chemex\scripts\build_p5_review_db.py
    .venv\Scripts\python.exe chemex\scripts\build_p5_review_db.py --review-root _scratch\chemex_v2_p5\review
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chemex import p5_review  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build isolated P5 review database from P4 artifacts (never writes production).")
    ap.add_argument("--p4-out", default=str(p5_review.P4_OUT_DEFAULT))
    ap.add_argument("--review-root", default=str(p5_review.REVIEW_ROOT_DEFAULT))
    ap.add_argument("--production-data-dir", default=str(p5_review.PROD_DATA_DEFAULT))
    ap.add_argument("--no-force", action="store_true", help="refuse to replace an existing review root")
    args = ap.parse_args(argv)
    result = p5_review.build_review_database(args.p4_out, args.review_root,
                                             production_data_dir=args.production_data_dir, force=not args.no_force)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
