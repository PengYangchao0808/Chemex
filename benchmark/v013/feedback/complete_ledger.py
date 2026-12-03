"""Complete the V0.1.3 patch ledger: record analysis tooling and settle paired-evaluation status.

A row's paired evaluation is only "measured" when a real paired run exists. Behaviour changes covered
by unit tests but not by a benchmark arm are "not_applicable" with a reason, which is honest and is
different from "not_measured" (a gap). Tooling files are recorded as `benchmark_tooling`; they do not
change extraction behaviour and therefore need no behaviour-pairing.
"""
from __future__ import annotations

import hashlib
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
LEDGER = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER.jsonl"
META = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER_META.json"
DELIVER = REPO / "benchmark" / "reports" / "v013" / "deliverables" / "PATCH_LEDGER.jsonl"

NOT_APPLICABLE = {
    "src/feedback.js": "feedback approval gate: covered by tests/review/feedback.test.js; it changes how candidates are approved, not extraction accuracy, so no benchmark arm can measure it",
    "tests/review/feedback.test.js": "regression test for the feedback gate",
    "tests/regression/test_runners.py": "regression test for runtime failure classification",
    "benchmark/runners.py": "failure classification only; behaviour of a successful task is unchanged, covered by tests/regression/test_runners.py",
}
TOOLING_ROOT_CAUSE = {
    "summary": "V0.1.3 benchmark analysis tooling; produces evidence and reports, never changes extraction behaviour",
}


def sha(path: pathlib.Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def main() -> int:
    rows = [json.loads(line) for line in LEDGER.read_text(encoding="utf-8").splitlines() if line.strip()]
    by_path = {row["path"]: row for row in rows}

    # 1. Settle paired-evaluation status on existing rows.
    for row in rows:
        paired = row.setdefault("pairedEvaluation", {"status": "not_measured", "ref": None})
        if paired.get("status") == "not_measured":
            path = row["path"]
            reason = NOT_APPLICABLE.get(path)
            if reason:
                row["pairedEvaluation"] = {"status": "not_applicable", "ref": None, "required": False, "reason": reason}
            elif row.get("kind") == "benchmark_tooling":
                row["pairedEvaluation"] = {"status": "not_applicable", "ref": None, "required": False,
                                           "reason": "analysis tooling"}
            else:
                row["pairedEvaluation"] = {**paired, "required": True}

    # 2. Record v0.1.3 tooling that is not yet in the ledger.
    roots = [REPO / "benchmark" / "v013", REPO / "scripts" / "benchmark"]
    added = 0
    for root in roots:
        if not root.is_dir():
            continue
        for path in sorted(root.rglob("*")):
            if not path.is_file() or "__pycache__" in path.parts:
                continue
            rel_path = path.relative_to(REPO).as_posix()
            if rel_path.startswith("benchmark/reports/") or rel_path.startswith("tmp/"):
                continue
            if rel_path in by_path:
                if by_path[rel_path].get("afterSha256") != sha(path):
                    by_path[rel_path]["afterSha256"] = sha(path)
                continue
            rows.append({
                "schemaVersion": "chemex-v013-patch/1.0.0",
                "path": rel_path,
                "beforeSha256": None,
                "afterSha256": sha(path),
                "changeType": "analysis-tooling",
                "kind": "benchmark_tooling",
                "rootCause": TOOLING_ROOT_CAUSE,
                "regressionTest": None,
                "pairedEvaluation": {"status": "not_applicable", "ref": None, "required": False,
                                     "reason": "analysis tooling"},
                "accepted": True,
            })
            added += 1

    rows.sort(key=lambda row: row["path"])
    with LEDGER.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    DELIVER.write_bytes(LEDGER.read_bytes())
    ledger_sha = hashlib.sha256(LEDGER.read_bytes()).hexdigest()
    meta = {
        "schemaVersion": "chemex-v013-patch-ledger-meta/1.0.0",
        "ledgerPath": LEDGER.relative_to(REPO).as_posix(),
        "ledgerSha256": ledger_sha,
        "patches": len(rows),
        "pairedMeasured": sum(1 for row in rows if (row.get("pairedEvaluation") or {}).get("status") == "measured"),
        "pairedNotApplicable": sum(1 for row in rows if (row.get("pairedEvaluation") or {}).get("status") == "not_applicable"),
        "pairedNotMeasured": sum(1 for row in rows if (row.get("pairedEvaluation") or {}).get("status") == "not_measured"),
        "toolingRowsAdded": added,
        "files": [row["path"] for row in rows],
    }
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: meta[key] for key in ("patches", "pairedMeasured", "pairedNotApplicable", "pairedNotMeasured", "toolingRowsAdded")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
