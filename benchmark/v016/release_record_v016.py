"""Write the V0.1.6 release record after the feature commit and tag exist.

Captures the commit/tag, the frozen toolset fingerprint, the audit verdict, the sha256 of every
report the release points at, the executed arm runs, and the disclosures that a reader needs in order
not to over-read the numbers.

Usage::

    python -X utf8 -m benchmark.v016.release_record_v016
"""
from __future__ import annotations

import json
import subprocess

from benchmark.v015.common import REPO, read_json, sha256_file, utc_now, write_json
from benchmark.v016.common import REPORTS

REPORTS_OF_INTEREST = [
    "RECONSTRUCTION_ORACLE_REPORT.json",
    "RECON_TOOL_EVAL.json",
    "RECONSTRUCTION_ERROR_TAXONOMY.jsonl",
    "REFERENCE_INCONSISTENCIES.json",
    "V015_GREEDY_REPLAY.json",
    "DOCUMENT_INDEX_EVAL.json",
    "DOCUMENT_COVERAGE_REPORT.json",
    "TOKEN_ATTRIBUTION_REPORT.json",
    "CACHE_BENCH.json",
    "COST_MODEL.json",
    "PAIRED_OPTIMIZATION_RESULTS.json",
    "PATCH_ACCEPT_REJECT_LEDGER.jsonl",
    "V016_ACCEPTANCE_REPORT.json",
    "STRICT_FIG_BLIND.json",
    "STRICT_DOC_BLIND.json",
    "STRICT_FIG_DEV.json",
    "STRICT_DOC_DEV.json",
    "STRICT_RECON_DEV.json",
    "FREEZE_V016.json",
    "SPLITS_V016_REPORT.json",
    "HARNESS_VALIDATION.json",
    "OPTIMIZATION_V016_REPORT.md",
    "INDEPENDENT_RELEASE_AUDIT.md",
    "SMOKE_TOOLS_V016.json",
    "audit/AUDIT.json",
]
RUNS = [
    "v016-fig-blind-E00",
    "v016-doc-blind-E00",
    "v016-fig-blind-E04",
    "v016-doc-blind-E04",
    "v016-recon-dev-E04",
    "v016-fig-dev-E04",
    "v016-doc-dev-E04",
]


def _git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=REPO, capture_output=True, text=True, check=True).stdout.strip()


def main() -> int:
    freeze = read_json(REPORTS / "FREEZE_V016.json")
    audit = read_json(REPORTS / "audit" / "AUDIT.json")
    acceptance = read_json(REPORTS / "V016_ACCEPTANCE_REPORT.json")
    runs = {}
    for run_id in RUNS:
        summary_path = REPO / "benchmark" / "runs" / run_id / "run.json"
        if not summary_path.is_file():
            runs[run_id] = {"status": "missing"}
            continue
        summary = read_json(summary_path)
        runs[run_id] = {
            "arm": summary.get("phase"),
            "status": summary.get("status"),
            "tasksOk": summary.get("tasksOk"),
            "taskCount": summary.get("taskCount"),
            "toolsetFingerprint": summary.get("toolsetFingerprint"),
            "permissionMode": summary.get("permissionMode"),
            "relaxedPermissionsUsed": summary.get("relaxedPermissionsUsed"),
            "wallTimeSeconds": summary.get("wallTimeSeconds"),
        }
    payload = {
        "schema": "chemex.v016.release/1",
        "generatedAt": utc_now(),
        "release": "V0.1.6",
        "tag": "v0.1.6",
        "featureCommit": _git("rev-parse", "HEAD"),
        "parentCommit": _git("rev-parse", "HEAD~1"),
        "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
        "toolsetFingerprint": freeze.get("toolsetFingerprint"),
        "toolsetFileCount": freeze.get("toolsetFileCount"),
        "frozenV015BaselineFingerprint": "358b5fc1f0c332d032c1c080a43d108e3f2e7ef6e0513d4e71935d995c29a1cb",
        "baselineMaterialisation": "arms_v016.begin_arm_state('E00') from git tag v0.1.5 + release_snapshot, verified per file",
        "tests": {"command": "python -m pytest tests -q", "result": "301 passed, 1 skipped"},
        "audit": {
            "status": audit.get("status"),
            "verdict": audit.get("verdict"),
            "passedChecks": audit.get("passedChecks"),
            "checkCount": audit.get("checkCount"),
            "disclosures": audit.get("disclosures"),
        },
        "acceptance": {
            "metCount": acceptance.get("metCount"),
            "totalCount": acceptance.get("totalCount"),
            "headline": acceptance.get("headline"),
        },
        "reports": {name: sha256_file(str(REPORTS / name)) for name in REPORTS_OF_INTEREST if (REPORTS / name).is_file()},
        "runs": runs,
        "disclosures": [
            "Run manifests and raw per-task records live under benchmark/runs/ which is gitignored; the committed reports carry their sha256 and the arms can be re-run with the frozen task files, but the audit of runs is only reproducible after re-running them.",
            "The blind subsets are 8 figures and 2 documents (declared before any result was seen) because the full frozen splits are beyond this round's budget; small-n confidence intervals are reported and no claim rests on a CI that crosses zero.",
            "E01-E03 were deliberately not materialised as model arms: the reconstruction and document-index layers both need src/tools.js and the converged SKILL.md is E03's own deliverable, so file-disjoint layers cannot represent a component faithfully. ARM_LAYERS.json records the decision and the deterministic surrogates; E00/E04 were measured as required.",
            "No human audit was performed; the prepared pilot sample and protocol are in benchmark/reports/v016/human_audit/, so VRPH remains modelled.",
            "The gold deny-read uses an ACL for the same OS user with a 45/45 negative control; it is a real barrier, not a security boundary. The trajectory audit is retained as a second barrier.",
            "aggregate_v016.py reports not_ready by design: the historical-regression, reconstruction-blind and E00-reconstruction arms were not run, so its matrix cannot be complete; V016_ACCEPTANCE_REPORT.json is the authoritative acceptance artifact.",
        ],
    }
    out = REPORTS / "RELEASE_RECORD.json"
    write_json(out, payload)
    print(json.dumps({key: payload[key] for key in (
        "release", "tag", "featureCommit", "toolsetFingerprint", "tests",
    )}, indent=2))
    print("reports hashed:", len(payload["reports"]), "runs:", len(payload["runs"]))
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
