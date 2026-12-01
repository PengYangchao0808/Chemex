"""Compare scored runs: a fixed-width table plus machine-readable JSON.

    python benchmark/compare.py --runs B00 B01 B02 B02-S B03 B04 B05
    python benchmark/compare.py --runs fixture-clean fixture-qualifier-loss --out benchmark/reports/comparison.json
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/compare.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark.common import REPO_ROOT, RUN_ROOT, SCHEMA_VERSION, load_json, rel, save_json, utc_now  # noqa: E402

COLUMNS = (
    ("strictF1", "strictReactionF1"),
    ("connF1", "connectivityF1"),
    ("recall", "reactionRecall"),
    ("cond", "conditionAccuracy"),
    ("yield", "yieldAccuracy"),
    ("failRec", "failedReactionRecall"),
    ("evid", "evidenceAccuracy"),
    ("validJSON", "validJsonRate"),
    ("tokens", "averageTokens"),
    ("s/fig", "timePerFigureSeconds"),
    ("VRPH", "vrph"),
)


def find_scores(run_id: str, out_root: Path) -> Path:
    direct = Path(run_id)
    if direct.is_dir() and (direct / "scores.json").is_file():
        return direct / "scores.json"
    candidate = out_root / run_id / "scores.json"
    if candidate.is_file():
        return candidate
    raise SystemExit(f"no scores.json for run {run_id!r}; run `python benchmark/score.py --run {run_id}` first")


def fmt(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.3f}"
    return str(value)


def collect(run_ids: list[str], out_root: Path) -> list[dict]:
    rows = []
    for run_id in run_ids:
        path = find_scores(run_id, out_root)
        scores = load_json(path)
        metrics = scores.get("metrics") or {}
        rows.append(
            {
                "runId": scores.get("runId"),
                "configId": scores.get("configId"),
                "mode": scores.get("mode"),
                "runStatus": scores.get("runStatus"),
                "notAModelResult": bool(scores.get("notAModelResult")),
                "scoresPath": rel(path),
                "metrics": {key: metrics.get(key) for _, key in COLUMNS},
                "blocked": scores.get("blocked") or {},
            }
        )
    return rows


def print_table(rows: list[dict]) -> None:
    header = ["run", "status", "synthetic"] + [label for label, _ in COLUMNS]
    widths = [max(len(str(h)), 6) for h in header]
    def line(values):
        return "  ".join(str(v).ljust(widths[i]) if i < 2 else str(v).rjust(widths[i]) for i, v in enumerate(values))
    print(line(header))
    print("  ".join("-" * w for w in widths))
    for row in rows:
        values = [
            row["runId"],
            row["runStatus"],
            "yes" if row["notAModelResult"] else "no",
        ] + [fmt(row["metrics"].get(key)) for _, key in COLUMNS]
        print(line(values))
    blocked = [row for row in rows if any(value is None for value in row["metrics"].values())]
    if blocked:
        print("")
        print("blocked cells are '-' by design; the reason for each is in scores.json.blocked:")
        for row in blocked:
            reasons = sorted({reason for reason in row["blocked"].values() if reason})
            if reasons:
                print(f"  {row['runId']}: {reasons[0][:150]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare scored ChemData benchmark runs.")
    parser.add_argument("--runs", nargs="+", required=True, help="run ids (benchmark/runs/<id>) or paths")
    parser.add_argument("--out", help="write the comparison JSON here")
    parser.add_argument("--out-root", default=str(RUN_ROOT), help="run root")
    args = parser.parse_args(argv)

    out_root = Path(args.out_root)
    rows = collect(args.runs, out_root)
    print_table(rows)
    document = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": utc_now(),
        "kind": "run-comparison",
        "columnOrder": [{"label": label, "metric": key} for label, key in COLUMNS],
        "runs": rows,
        "notes": [
            "null / '-' means not measured; never read it as 0",
            "any row with notAModelResult=true is a synthetic pipeline fixture, not a model score",
        ],
    }
    if args.out:
        target = Path(args.out)
        if not target.is_absolute():
            target = REPO_ROOT / target
        save_json(target, document)
        print(f"\nwrote {rel(target)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
