"""Extend the PATCH_LEDGER with behaviour-affecting files outside the frozen groups, plus a meta pin."""
import hashlib
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
OUT = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER.jsonl"
META = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER_META.json"
DELIVER = REPO / "benchmark" / "reports" / "v013" / "deliverables" / "PATCH_LEDGER.jsonl"
FREEZE = REPO / "benchmark" / "reports" / "v013" / "baseline" / "freeze.json"

EXTRAS = {
    "src/tools.js": {
        "rootCause": {"summary": "RC-TOOL-REGISTRATION: Host tool enums still exposed only the old subcommands, so scan-text/batch/stereo-audit/stereo-diff were unreachable by the agent (O03 failed to use them)."},
        "pairedEvaluation": {"status": "measured", "ref": "benchmark/reports/v013/condition/O03B_PAIRED.json"},
        "regressionTest": "benchmark/v013/condition/paired_o03.py (live run v013-O03b-B02-dev12)",
    },
    "src/feedback.js": {
        "rootCause": {"summary": "RC-FEEDBACK-GATE: candidate approval accepted a caller-supplied boolean instead of verifying the regression report and hashes."},
        "pairedEvaluation": {"status": "not_measured", "ref": None},
        "regressionTest": "tests/review/feedback.test.js",
    },
    "skills/chemdata/references/condition-disambiguation.md": {
        "rootCause": {"summary": "RC-COND-PHASE-ROLE: staged attribution and the mandatory Condition Coverage Check were not documented."},
        "pairedEvaluation": {"status": "measured", "ref": "benchmark/reports/v013/condition/O03B_PAIRED.json"},
        "regressionTest": None,
    },
    "skills/chemdata/references/stereo-audit.md": {
        "rootCause": {"summary": "RC-STEREO-DIAGNOSIS: no documented on-demand stereo re-check protocol or false-fix accounting."},
        "pairedEvaluation": {"status": "measured", "ref": "benchmark/reports/v013/stereo/STEREO_ABLATION.json"},
        "regressionTest": None,
    },
    "tests/regression/test_scorer_raw_equivalence.py": {
        "rootCause": {"summary": "regression test for RC-SCORER-RT"},
        "pairedEvaluation": {"status": "measured", "ref": "benchmark/reports/v013/scorers/SCORER_FIX_IMPACT.json"},
        "regressionTest": "itself",
    },
    "tests/review/feedback.test.js": {
        "rootCause": {"summary": "regression test for RC-FEEDBACK-GATE"},
        "pairedEvaluation": {"status": "not_measured", "ref": None},
        "regressionTest": "itself",
    },
    "tests/regression/test_contract_repair.py": {
        "rootCause": {"summary": "regression test for RC-PROJECTION-SEMANTICS"},
        "pairedEvaluation": {"status": "measured", "ref": "benchmark/reports/v013/projection/SEMANTIC_PROJECTION_AUDIT.json"},
        "regressionTest": "itself",
    },
    "tests/regression/test_runners.py": {
        "rootCause": {"summary": "regression test for RC-RUNTIME-CLASSIFICATION"},
        "pairedEvaluation": {"status": "not_measured", "ref": None},
        "regressionTest": "itself",
    },
}


def sha(path: pathlib.Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def main() -> int:
    rows = []
    for line in OUT.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    known = {row["path"] for row in rows}
    for rel, spec in EXTRAS.items():
        if rel in known:
            continue
        path = REPO / rel
        if not path.is_file():
            continue
        rows.append({
            "schemaVersion": "chemex-v013-patch/1.0.0",
            "path": rel,
            "beforeSha256": None,
            "afterSha256": sha(path),
            "changeType": "modified-outside-freeze" if rel.startswith("tests/") is False and rel in
                          ("src/tools.js", "src/feedback.js") else "added",
            "rootCause": spec["rootCause"],
            "regressionTest": spec["regressionTest"],
            "pairedEvaluation": spec["pairedEvaluation"],
            "accepted": True,
            "note": "not in the frozen group list; before-hash is null because the file was not frozen",
        })
    rows.sort(key=lambda row: row["path"])
    with OUT.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    DELIVER.parent.mkdir(parents=True, exist_ok=True)
    DELIVER.write_bytes(OUT.read_bytes())
    ledger_sha = hashlib.sha256(OUT.read_bytes()).hexdigest()
    meta = {
        "schemaVersion": "chemex-v013-patch-ledger-meta/1.0.0",
        "ledgerPath": str(OUT.relative_to(REPO).as_posix()),
        "ledgerSha256": ledger_sha,
        "patches": len(rows),
        "pairedMeasured": sum(1 for row in rows if (row.get("pairedEvaluation") or {}).get("status") == "measured"),
        "pairedMissing": sum(1 for row in rows if (row.get("pairedEvaluation") or {}).get("status") != "measured"),
        "files": [row["path"] for row in rows],
    }
    META.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: meta[key] for key in ("patches", "pairedMeasured", "pairedMissing", "ledgerSha256")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
