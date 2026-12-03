#!/usr/bin/env python3
"""Assemble the nine V0.1.4 deliverables from their scored sources into one manifest.

Required set (the V0.1.4 brief):

  O06_LIVE_REPORT.json
  CONDITION_STAGE_ERROR_REPORT.json
  STEREO_PAIRED_TRANSITIONS.json
  T4_REACTION_BENCHMARK.json
  T5_RGROUP_BENCHMARK.json
  SKILL_TOOL_FACTORIAL_ANALYSIS.json
  B03_AUTONOMOUS_TOOL_REPORT.json
  PATCH_ACCEPT_REJECT_LEDGER.jsonl
  INDEPENDENT_RELEASE_AUDIT.md
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import REPORTS, RUNS, read_json, utc_now, write_json  # noqa: E402

DELIVERABLES = REPORTS / "deliverables"
REQUIRED = {
    "O06_LIVE_REPORT.json": REPORTS / "o06" / "O06_LIVE_REPORT.json",
    "CONDITION_STAGE_ERROR_REPORT.json": REPORTS / "wave0" / "CONDITION_STAGE_ERROR_REPORT.json",
    "STEREO_PAIRED_TRANSITIONS.json": REPORTS / "wave0" / "STEREO_PAIRED_TRANSITIONS.json",
    "T4_REACTION_BENCHMARK.json": REPORTS / "t4" / "T4_REACTION_BENCHMARK.json",
    "T5_RGROUP_BENCHMARK.json": REPORTS / "t5" / "T5_RGROUP_BENCHMARK.json",
    "SKILL_TOOL_FACTORIAL_ANALYSIS.json": REPORTS / "factorial" / "SKILL_TOOL_FACTORIAL_ANALYSIS.json",
    "B03_AUTONOMOUS_TOOL_REPORT.json": REPORTS / "b03" / "B03_AUTONOMOUS_TOOL_REPORT.json",
    "PATCH_ACCEPT_REJECT_LEDGER.jsonl": REPORTS / "wave0" / "PATCH_ACCEPT_REJECT_LEDGER.jsonl",
    "INDEPENDENT_RELEASE_AUDIT.md": REPORTS / "audit" / "INDEPENDENT_RELEASE_AUDIT.md",
}
SUPPORTING = {
    "STEREO_GUARD_COST_BENEFIT.json": REPORTS / "wave0" / "STEREO_GUARD_COST_BENEFIT.json",
    "PATCH_DECISION_SUMMARY.json": REPORTS / "wave0" / "PATCH_DECISION_SUMMARY.json",
    "verified-reference.json": REPORTS / "t5" / "verified-reference.json",
    "FREEZE_V014.json": REPORTS / "freeze" / "FREEZE_V014.json",
    "BASELINE_INTEGRITY.json": REPORTS / "freeze" / "BASELINE_INTEGRITY.json",
    "AUDIT.json": REPORTS / "audit" / "AUDIT.json",
}
RUN_FILES = [
    "manifest.json",
    "run.json",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> int:
    missing = [name for name, path in REQUIRED.items() if not path.is_file()]
    if missing:
        raise SystemExit(f"missing required deliverables: {missing}")
    DELIVERABLES.mkdir(parents=True, exist_ok=True)
    files = []
    for name, source in REQUIRED.items():
        target = DELIVERABLES / name
        shutil.copy2(source, target)
        files.append({"path": name, "source": source.relative_to(REPO).as_posix(),
                      "bytes": target.stat().st_size, "sha256": sha256(target), "required": True})
    for name, source in SUPPORTING.items():
        if not source.is_file():
            continue
        target = DELIVERABLES / name
        shutil.copy2(source, target)
        files.append({"path": name, "source": source.relative_to(REPO).as_posix(),
                      "bytes": target.stat().st_size, "sha256": sha256(target), "required": False})

    runs = []
    for run_dir in sorted(RUNS.glob("v014-*")):
        if not any((run_dir / name).is_file() for name in RUN_FILES):
            continue
        summary = read_json(run_dir / "run.json") if (run_dir / "run.json").is_file() else {}
        manifest = read_json(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else {}
        runs.append(
            {
                "runId": run_dir.name,
                "arm": summary.get("arm") or manifest.get("arm"),
                "taskCount": summary.get("taskCount"),
                "tasksOk": summary.get("tasksOk"),
                "completionRate": summary.get("completionRate"),
                "permissionMode": summary.get("permissionMode"),
                "relaxedPermissionsUsed": summary.get("relaxedPermissionsUsed"),
                "runJsonSha256": sha256(run_dir / "run.json") if (run_dir / "run.json").is_file() else None,
                "manifestSha256": sha256(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else None,
            }
        )
    manifest = {
        "schemaVersion": "chemex-v014-deliverable-manifest/1.0.0",
        "generatedAt": utc_now(),
        "version": "0.1.4",
        "title": "Reaction-level Agent Optimization",
        "generatedBy": "benchmark/v014/assemble_deliverables.py",
        "requiredDeliverables": list(REQUIRED),
        "files": files,
        "runs": runs,
        "notes": [
            "Required deliverables are copied byte-for-byte from their scored source; sha256 is re-read from the copy.",
            "Supporting files are included for traceability but are not part of the nine-deliverable contract.",
            "Raw run records stay under benchmark/runs/<runId>/ (gitignored) and are pinned by run.json/manifest.json hashes above.",
        ],
    }
    write_json(DELIVERABLES / "deliverable-manifest.json", manifest)
    print(json.dumps({"required": len(REQUIRED), "files": len(files), "runs": len(runs),
                      "deliverableDir": DELIVERABLES.relative_to(REPO).as_posix()}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
