"""Assemble the V0.1.5 release record, deliverable manifest and copied deliverable folder.

Run after the audit: it records the git commit/tag, hashes every report, and copies the named
deliverables under ``benchmark/reports/v015/deliverables/`` with a sha256 manifest.

Usage::

    python -X utf8 -m benchmark.v015.make_release --stage pre_commit
    python -X utf8 -m benchmark.v015.make_release --stage post_commit --commit <sha> --tag v0.1.5
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path

from benchmark.v015.common import REPO, utc_now, write_json

REPORTS = REPO / "benchmark" / "reports" / "v015"
DELIVERABLES = REPORTS / "deliverables"

DELIVERABLE_FILES = [
    "DATA_INVENTORY.json",
    "FIGURE_DEV.json",
    "FIGURE_TEST.json",
    "RECON_DEV.json",
    "RECON_TEST.json",
    "RECONSTRUCTION_ORACLE.json",
    "DOCUMENT_DEV.json",
    "DOCUMENT_TEST.json",
    "CONTEXT_BENEFIT_DEV_OPT.json",
    "CONTEXT_BENEFIT_DEV.json",
    "COST_AND_VRPH.json",
    "TOOL_VS_MODEL_STRUCTURE_ACCURACY.json",
    "V015_ACCEPTANCE_REPORT.json",
    "ERROR_ANALYSIS_DEV.json",
    "FIX_ROUND1.json",
    "OPTIMIZATION_LEDGER.jsonl",
    "audit/AUDIT.json",
    "audit/INDEPENDENT_RELEASE_AUDIT.md",
]


def _git(*args: str) -> str:
    result = subprocess.run(["git", *args], cwd=str(REPO), capture_output=True, text=True, timeout=60, check=False)
    return result.stdout.strip()


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=["pre_commit", "post_commit"], default="pre_commit")
    parser.add_argument("--commit", default="")
    parser.add_argument("--tag", default="")
    args = parser.parse_args(argv)

    DELIVERABLES.mkdir(parents=True, exist_ok=True)
    copied = []
    missing = []
    for name in DELIVERABLE_FILES:
        source = REPORTS / name
        if not source.is_file():
            missing.append(name)
            continue
        target = DELIVERABLES / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        copied.append({"path": f"deliverables/{name}", "bytes": target.stat().st_size, "sha256": _sha(target)})

    report_hashes = [
        {"path": path.relative_to(REPORTS).as_posix(), "bytes": path.stat().st_size, "sha256": _sha(path)}
        for path in sorted(REPORTS.rglob("*"))
        if path.is_file() and "deliverables" not in path.parts
    ]
    audit = None
    audit_path = REPORTS / "audit" / "AUDIT.json"
    if audit_path.is_file():
        audit = json.loads(audit_path.read_text(encoding="utf-8"))

    release = {
        "schema": "chemex.v015.release-record/1",
        "stage": args.stage,
        "generatedAt": utc_now(),
        "release": "V0.1.5",
        "title": "Real-literature benchmark, deterministic reconstruction and one recursive optimisation round",
        "git": {
            "head": args.commit or _git("rev-parse", "HEAD"),
            "tag": args.tag or None,
            "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
            "statusShort": _git("status", "--short").splitlines()[:40],
        },
        "audit": {
            "verdict": (audit or {}).get("verdict"),
            "failedChecks": len((audit or {}).get("failedChecks") or []),
            "checkCount": (audit or {}).get("checkCount"),
        },
        "deliverables": copied,
        "missingDeliverables": missing,
        "reportHashes": report_hashes,
        "data": {
            "sources": ["ChemEAGLE (MIT)", "OpenChemIE", "ReactionSeek v1.0.1-nc (MIT, reference_missing)"],
            "rawDataLocation": "_data/v015 (gitignored; re-downloadable via benchmark/v015/fetch_data.py)",
            "downloadManifest": "_data/v015/DOWNLOAD_MANIFEST.json",
        },
        "tests": {
            "python": "python -m pytest tests -q  (see audit checks)",
            "skillBundle": "python -m pytest tests/skill -q",
        },
        "environment": {
            "python": "3.12 (Anaconda)",
            "rdkit": "2026.03.3",
            "pypdf": "7.1.1",
            "pymupdf": "installed as optional PDF rasteriser (external, AGPL; not vendored)",
            "zstandard": "installed for reading the DSH session store in cost.py (external; not vendored)",
            "opsin": "_data/v015/opsin/opsin-cli.jar (2.10.0, Apache-2.0; not vendored)",
        },
        "limitations": [
            "D05 (PDF + Supporting Information) is not measurable: the public archive ships main-text PDFs only.",
            "ReactionSeek v1.0.1-nc has no answer key and ships no reaction images: reference_missing, not scored.",
            "Third-party annotations (ChemEAGLE, OpenChemIE) are not ChemEx-verified gold.",
            "Reaxys reference is incomplete; document-level precision against it is a lower bound.",
            "Blind-test baseline pairing requires re-running the V0.1.4 toolset on the reverted tree; the report records whether that was done.",
            "VRPH is a modelled planning estimate, not a measured human review.",
        ],
    }
    write_json(REPORTS / "RELEASE_RECORD.json", release)
    write_json(REPORTS / "deliverable-manifest.json", {
        "schema": "chemex.v015.deliverable-manifest/1",
        "generatedAt": release["generatedAt"],
        "files": copied + report_hashes,
    })
    print(f"release record ({args.stage}): {len(copied)} deliverables, {len(missing)} missing, "
          f"audit verdict={(audit or {}).get('verdict')}")
    if missing:
        print("missing:", missing)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
