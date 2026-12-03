#!/usr/bin/env python3
"""Freeze the V0.1.4 tree and prove the V0.1.2/V0.1.3 baselines are traceable.

Two artefacts:

* ``FREEZE_V014.json`` — sha256 per V0.1.4 artefact (code, tasks, configs, reports, tests) plus one
  aggregate hash.
* ``BASELINE_INTEGRITY.json`` — (a) every V0.1.3 deliverable is re-hashed against its own frozen
  manifest, so the published V0.1.3 report set is provably unchanged; (b) every file in the V0.1.2
  47-file freeze is re-hashed and each difference is classified against the documented patch ledger
  (V0.1.3 intended modifications and the V0.1.4 rollback).  Anything else is a failure.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import REPORTS, read_json, utc_now, write_json  # noqa: E402

OUT_DIR = REPORTS / "freeze"
V012_FREEZE = REPO / "benchmark" / "reports" / "v013" / "baseline" / "freeze.json"
V013_DELIVERABLES = REPO / "benchmark" / "reports" / "v013" / "deliverables"
V013_MANIFEST = REPO / "benchmark" / "reports" / "v013" / "deliverable-manifest.json"
V013_LEDGER = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER.jsonl"
# Documented V0.1.4 changes to files that belong to the frozen V0.1.2 baseline.
ROLLBACK_PATHS = {
    "skills/chemdata/SKILL.md": "P40: Condition-Guard step-5 guidance and reference-table row rolled back",
    "skills/chemdata/references/condition-disambiguation.md": "P41: reference deleted by rollback",
    "skills/chemdata/references/package-skeleton.md": "V0.1.4 test-contract fix: added the required **Load when** / **Load when not** markers",
}

SCOPE = [
    "benchmark/v014",
    "benchmark/configs/v014",
    "scripts/benchmark/v014-autonomous-dsh-launcher.py",
    "scripts/benchmark/v014-dsh-wrapper.cmd",
    "skills/chemdata",
    "src/tools.js",
    "src/feedback.js",
    "benchmark/scorers/fields.py",
    "benchmark/contract_repair.py",
    "tests",
]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def collect() -> list[Path]:
    files: list[Path] = []
    for entry in SCOPE:
        path = REPO / entry
        if path.is_file():
            files.append(path)
        elif path.is_dir():
            for child in path.rglob("*"):
                if child.is_file() and "__pycache__" not in child.parts and child.suffix not in (".pyc", ".pyo"):
                    files.append(child)
        else:
            raise SystemExit(f"scope entry missing: {entry}")
    return sorted(set(files))


def v013_deliverable_check() -> dict:
    manifest = read_json(V013_MANIFEST)
    result = {"manifest": V013_MANIFEST.relative_to(REPO).as_posix(), "expected": 0, "verified": 0,
              "failures": [], "verdict": None}
    for entry in manifest.get("files") or []:
        result["expected"] += 1
        path = V013_DELIVERABLES / entry["path"]
        if not path.is_file():
            result["failures"].append({"path": entry["path"], "issue": "missing"})
            continue
        actual = sha256(path)
        if actual == entry["sha256"]:
            result["verified"] += 1
        else:
            result["failures"].append({"path": entry["path"], "issue": "hash_mismatch",
                                       "frozen": entry["sha256"], "actual": actual})
    result["verdict"] = "pass" if not result["failures"] and result["verified"] == result["expected"] else "fail"
    return result


def v012_freeze_check() -> dict:
    expected_paths: dict[str, str] = {}
    ledger = []
    if V013_LEDGER.is_file():
        for line in V013_LEDGER.read_text(encoding="utf-8").splitlines():
            if line.strip():
                ledger.append(json.loads(line))
    for row in ledger:
        path = row.get("path")
        if path:
            expected_paths[path] = f"V0.1.3 patch ledger: {str((row.get('rootCause') or {}).get('summary'))[:90]}"
    for path, reason in ROLLBACK_PATHS.items():
        expected_paths[path] = reason

    freeze = read_json(V012_FREEZE)
    frozen: dict[str, str] = {}
    for group in (freeze.get("groups") or {}).values():
        if isinstance(group, dict):
            frozen.update({str(key): str(value) for key, value in group.items()})
    result = {"manifest": V012_FREEZE.relative_to(REPO).as_posix(),
              "frozenAggregate": (freeze.get("aggregate") or {}).get("sha256"),
              "frozenFiles": len(frozen), "checked": 0, "unchanged": 0,
              "expectedDeviations": [], "unexpectedDeviations": [], "verdict": None}
    for path_text, expected in sorted(frozen.items()):
        result["checked"] += 1
        path = REPO / path_text
        if not path.is_file():
            if path_text in expected_paths:
                result["expectedDeviations"].append({"path": path_text, "issue": "deleted",
                                                     "reason": expected_paths[path_text]})
            else:
                result["unexpectedDeviations"].append({"path": path_text, "issue": "missing"})
            continue
        actual = sha256(path)
        if actual == expected:
            result["unchanged"] += 1
        elif path_text in expected_paths:
            result["expectedDeviations"].append({"path": path_text, "issue": "changed",
                                                 "reason": expected_paths[path_text],
                                                 "frozen": expected, "actual": actual})
        else:
            result["unexpectedDeviations"].append({"path": path_text, "issue": "hash_mismatch",
                                                   "frozen": expected, "actual": actual})
    recomputed = hashlib.sha256(
        json.dumps({key: value for key, value in frozen.items()}, sort_keys=True).encode("utf-8")
    ).hexdigest()
    result["recomputedFrozenAggregateOfManifest"] = recomputed
    result["verdict"] = "pass" if not result["unexpectedDeviations"] else "fail"
    return result


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    files = collect()
    entries = [
        {"path": path.relative_to(REPO).as_posix(), "bytes": path.stat().st_size, "sha256": sha256(path)}
        for path in files
    ]
    aggregate = hashlib.sha256(
        "\n".join(f"{entry['path']}:{entry['sha256']}" for entry in entries).encode("utf-8")
    ).hexdigest()
    freeze = {
        "schemaVersion": "chemex-v014-freeze/1.0.0",
        "generatedAt": utc_now(),
        "version": "0.1.4",
        "scope": SCOPE,
        "fileCount": len(entries),
        "aggregateSha256": aggregate,
        "files": entries,
        "notes": [
            "Freeze covers V0.1.4 code, task definitions, arm configs, verification references, reports and tests.",
            "benchmark/runs raw records, tmp/ workspaces and local-only datasets are gitignored; per-file hashes live in run manifests and task lists.",
        ],
    }
    write_json(OUT_DIR / "FREEZE_V014.json", freeze)
    integrity = {
        "schemaVersion": "chemex-v014-baseline-integrity/1.0.0",
        "generatedAt": utc_now(),
        "v013Deliverables": v013_deliverable_check(),
        "v012Freeze": v012_freeze_check(),
    }
    integrity["verdict"] = (
        "pass"
        if integrity["v013Deliverables"]["verdict"] == "pass" and integrity["v012Freeze"]["verdict"] == "pass"
        else "fail"
    )
    write_json(OUT_DIR / "BASELINE_INTEGRITY.json", integrity)
    print(json.dumps({"v014FileCount": len(entries), "aggregate": aggregate,
                      "v013Deliverables": {key: integrity["v013Deliverables"][key] for key in ("expected", "verified", "verdict")},
                      "v012Freeze": {"checked": integrity["v012Freeze"]["checked"],
                                     "unchanged": integrity["v012Freeze"]["unchanged"],
                                     "expectedDeviations": len(integrity["v012Freeze"]["expectedDeviations"]),
                                     "unexpectedDeviations": integrity["v012Freeze"]["unexpectedDeviations"],
                                     "verdict": integrity["v012Freeze"]["verdict"]},
                      "verdict": integrity["verdict"]}, indent=2))
    return 0 if integrity["verdict"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
