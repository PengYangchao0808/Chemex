"""Detect and repair repository clobbering by a benchmark agent.

A live V0.1.3 run overwrote the plugin manifest `package.json` at the repository root with its own
ReviewPackage output, because the agent ran with `danger-full-access` and the repository as cwd. This
guard snapshots every tracked file hash, and after a run restores any tracked file that changed
outside an allow-listed set of benchmark outputs, recording the event as an isolation finding.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib
import subprocess
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
SNAPSHOT = REPO / "tmp" / "v013-guard" / "snapshot.json"
EVENTS = REPO / "benchmark" / "reports" / "v013" / "runtime" / "REPO_CLOBBER_EVENTS.json"
ALLOWED_PREFIXES = (
    "benchmark/runs/",
    "benchmark/reports/",
    "benchmark/fixtures/",
    "benchmark/manifests/",
    "tmp/",
)
ALLOWED_EXACT = {
    # files this version intentionally edits
    "benchmark/contract_repair.py", "benchmark/runners.py", "benchmark/scorers/fields.py",
    "skills/chemdata/scripts/chemistry.py", "skills/chemdata/scripts/normalize.py",
    "skills/chemdata/SKILL.md", "src/feedback.js", "src/tools.js", ".gitignore",
    "tests/regression/test_contract_repair.py", "tests/regression/test_runners.py",
    "tests/review/feedback.test.js", "tests/regression/test_scorer_raw_equivalence.py",
    "skills/chemdata/references/condition-disambiguation.md", "skills/chemdata/references/stereo-audit.md",
    "benchmark/reports/baseline-report.json", "benchmark/reports/capability-report.json",
    "benchmark/reports/pipeline-validation.json",
}


def tracked_files() -> list[str]:
    output = subprocess.run(["git", "ls-files"], cwd=REPO, capture_output=True, text=True, check=True).stdout
    return [line.strip().replace("\\", "/") for line in output.splitlines() if line.strip()]


def sha(path: pathlib.Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def snapshot() -> dict:
    rows = {rel: sha(REPO / rel) for rel in tracked_files()}
    SNAPSHOT.parent.mkdir(parents=True, exist_ok=True)
    SNAPSHOT.write_text(json.dumps(rows, indent=2) + "\n", encoding="utf-8")
    return rows


def compare(repair: bool, run_id: str | None) -> int:
    before = json.loads(SNAPSHOT.read_text(encoding="utf-8")) if SNAPSHOT.is_file() else {}
    now = {rel: sha(REPO / rel) for rel in tracked_files()}
    changed, removed, added = [], [], []
    for rel, old in before.items():
        new = now.get(rel)
        if new is None:
            removed.append(rel)
        elif new != old:
            changed.append(rel)
    for rel in now:
        if rel not in before:
            added.append(rel)
    def allowed(rel: str) -> bool:
        return rel in ALLOWED_EXACT or any(rel.startswith(prefix) for prefix in ALLOWED_PREFIXES)
    clobbered = [rel for rel in changed + removed if not allowed(rel)]
    repaired = []
    if repair:
        for rel in clobbered:
            result = subprocess.run(["git", "checkout", "--", rel], cwd=REPO, capture_output=True, text=True)
            repaired.append({"path": rel, "restored": result.returncode == 0, "stderr": result.stderr.strip()[:200]})
    events = json.loads(EVENTS.read_text(encoding="utf-8")) if EVENTS.is_file() else {"events": []}
    if clobbered or repaired:
        events["events"].append({
            "runId": run_id,
            "detectedAt": __import__("datetime").datetime.now(
                __import__("datetime").timezone.utc).isoformat(),
            "clobberedTrackedFiles": clobbered,
            "repaired": repaired,
            "policy": "benchmark agents must not run with the repository as their writable workspace",
        })
        EVENTS.parent.mkdir(parents=True, exist_ok=True)
        EVENTS.write_text(json.dumps(events, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"changedAllowed": len([r for r in changed if allowed(r)]),
                      "clobbered": clobbered, "repaired": len(repaired),
                      "gitNewFiles": added[:10]}, indent=2))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["snapshot", "compare"])
    parser.add_argument("--repair", action="store_true")
    parser.add_argument("--run-id", default=None)
    args = parser.parse_args()
    if args.action == "snapshot":
        rows = snapshot()
        print(json.dumps({"trackedFiles": len(rows)}, indent=2))
        return 0
    return compare(args.repair, args.run_id)


if __name__ == "__main__":
    sys.exit(main())
