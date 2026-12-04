"""Print a compact per-task comparison for a STRICT_<TRACK>_<SPLIT>.json report (read-only)."""
from __future__ import annotations

import argparse
import json

from benchmark.v015.common import REPO, read_json


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", required=True)
    parser.add_argument("--arms", default="")
    args = parser.parse_args()
    report = read_json(REPO / args.report if not args.report.startswith("benchmark") else REPO / args.report)
    arms = list(report["runs"])
    if args.arms:
        arms = args.arms.split(",")
    print("paired:", json.dumps(report.get("pairedComparisons"), indent=1)[:2500])
    header = f"{'task':24s} {'key':26s} gold "
    for arm in arms:
        header += f"| {arm} pred soft sConn sStr tok(k) wall "
    print(header)
    tasks = report["runs"][arms[0]]["perTask"]
    for task in tasks:
        row = [f"{task:24s}"]
        first = tasks[task]
        row.append(f"{str(first.get('key'))[:24]:26s}")
        row.append(f"{first.get('goldRows'):4d}")
        for arm in arms:
            block = report["runs"][arm]["perTask"].get(task) or {}
            row.append(
                f"| {block.get('predRows'):4d} {block.get('softTp'):4d} "
                f"{block.get('strictConnectivityTp'):5d} {block.get('strictTp'):4d} "
                f"{(block.get('tokens') or 0) / 1000.0:8.1f} {block.get('wallTimeSeconds'):6.0f}"
            )
        print(" ".join(row))
    for arm in arms:
        overall = report["runs"][arm]["overall"]
        print(f"== {arm}")
        for metric in (
            "strictReaction",
            "strictReactionConnectivity",
            "softF1",
            "productExactMatch",
            "reactantExactMatch",
        ):
            block = overall.get(metric) or {}
            print(
                f"   {metric:28s} f1={block.get('f1')} p={block.get('precision')} "
                f"r={block.get('recall')} tp={block.get('tp')}"
            )
        print("   cost:", json.dumps(overall.get("cost"), indent=1)[:600])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
