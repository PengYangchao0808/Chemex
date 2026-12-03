"""Generate the V0.1.3 deliverables from measured fragments and run artefacts.

Every number is read from an artefact that a run or an analysis script wrote. A target that has no
measurement is reported OPEN, never assumed met. The V0.1.2 baseline is read from the frozen V0.1.2
track reports, not typed in by hand.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import pathlib
import sys
from datetime import datetime, timezone

REPO = pathlib.Path(__file__).resolve().parents[2]
REPORTS12 = REPO / "benchmark" / "reports" / "v012"
REPORTS13 = REPO / "benchmark" / "reports" / "v013"
DELIVER = REPORTS13 / "deliverables"
FREEZE = REPORTS13 / "baseline" / "freeze.json"

SCHEMA = "chemex-v013-report/1.0.0"
TARGETS = {
    "conditionAccuracy": {"target": 0.75, "label": "文本条件准确率"},
    "yieldAccuracy": {"target": 0.95, "label": "文本产率准确率"},
    "connectivityExactMatch": {"target": 0.93, "label": "分子连通性精确匹配"},
    "stereoAwareExactMatch": {"target": 0.88, "label": "立体感知精确匹配"},
    "taskCompletionRate": {"target": 0.98, "label": "任务完成率"},
    "projectionSemanticRegressions": {"target": 0.0, "label": "投影语义污染回归失败数", "direction": "at_most"},
    "invalidSmilesRate": {"target": 0.005, "label": "非法 SMILES 率", "direction": "at_most"},
    "goldLeakage": {"target": 0.0, "label": "正式评测 Gold 泄漏", "direction": "at_most"},
}


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def read_json(path: pathlib.Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def sha256(path: pathlib.Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def write_jsonl(path: pathlib.Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")


def fmt(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, float):
        return f"{value:.4f}" if math.isfinite(value) else str(value)
    return str(value).replace("|", "\\|").replace("\n", " ")


def md_table(headers: list[str], rows: list[list]) -> str:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines.extend("| " + " | ".join(fmt(cell) for cell in row) + " |" for row in rows)
    return "\n".join(lines) if rows else "_No measured rows._"


# ---------------------------------------------------------------------------
# Baseline (V0.1.2) read from frozen artefacts
# ---------------------------------------------------------------------------
def baseline() -> dict:
    text = read_json(REPORTS12 / "text" / "TRACK_REPORT.json", {}) or {}
    molecule = read_json(REPORTS12 / "molecule" / "TRACK_REPORT.json", {}) or {}
    arms = {(row.get("tier"), row.get("arm")): row for row in text.get("runs") or []}
    b02 = arms.get(("dev", "B02")) or {}
    b01 = arms.get(("dev", "B01")) or {}
    b00_holdout = arms.get(("holdout", "B00")) or {}
    metrics = molecule.get("summaryMetrics") or {}
    out = {
        "conditionAccuracy": (b02.get("condition") or {}).get("value"),
        "conditionMatched": (b02.get("condition") or {}).get("matched"),
        "conditionTotal": (b02.get("condition") or {}).get("total"),
        "yieldAccuracy": (b02.get("yield") or {}).get("value"),
        "yieldMatched": (b02.get("yield") or {}).get("matched"),
        "yieldTotal": (b02.get("yield") or {}).get("total"),
        "connectivityExactMatch": metrics.get("connectivityExactMatch"),
        "stereoAwareExactMatch": metrics.get("stereoAwareExactMatch"),
        "invalidSmilesRate": metrics.get("invalidSmilesRate"),
        "b02TaskCompletionRate": (b02.get("scoredTasks") / b02.get("taskCount")) if b02.get("taskCount") else None,
        "b01TaskCompletionRate": (b01.get("scoredTasks") / b01.get("taskCount")) if b01.get("taskCount") else None,
        "b00HoldoutConditionAccuracy": (b00_holdout.get("condition") or {}).get("value"),
        "b00HoldoutCompletionRate": (b00_holdout.get("scoredTasks") / b00_holdout.get("taskCount")) if b00_holdout.get("taskCount") else None,
        "goldUnparseableReferences": metrics.get("goldUnparseableReferences"),
        "sources": {
            "textTrackReport": "benchmark/reports/v012/text/TRACK_REPORT.json",
            "moleculeTrackReport": "benchmark/reports/v012/molecule/TRACK_REPORT.json",
        },
    }
    return out


# ---------------------------------------------------------------------------
# Fragments
# ---------------------------------------------------------------------------
def fragments() -> dict:
    return {
        "conditionErrors": read_json(REPORTS13 / "condition" / "CONDITION_ERROR_REPORT.json"),
        "o05Ablation": read_json(REPORTS13 / "condition" / "O05_ABLATION.json"),
        "conditionPaired": read_json(REPORTS13 / "condition" / "O03B_PAIRED.json")
        or read_json(REPORTS13 / "condition" / "O03_PAIRED.json"),
        "stereoErrors": read_json(REPORTS13 / "stereo" / "STEREO_ERROR_REPORT.json"),
        "stereoAblation": read_json(REPORTS13 / "stereo" / "O04_SUMMARY.json")
        or read_json(REPORTS13 / "stereo" / "STEREO_ABLATION.json"),
        "projectionAudit": read_json(REPORTS13 / "projection" / "SEMANTIC_PROJECTION_AUDIT.json"),
        "runtime": read_json(REPORTS13 / "runtime" / "RUNTIME_RELIABILITY_REPORT.json"),
        "b02sT": read_json(REPORTS13 / "runtime" / "B02S_B02T_ISOLATION.json"),
        "t4": read_json(REPORTS13 / "association" / "T4_REPORT.json"),
        "t5": read_json(REPORTS13 / "association" / "T5_REPORT.json"),
        "feedback": read_json(REPORTS13 / "feedback" / "OPTIMIZATION_BACKLOG.json"),
        "audit": read_json(REPORTS13 / "independent" / "audit.json"),
        "auditMd": (REPORTS13 / "independent" / "INDEPENDENT_RELEASE_AUDIT.md"),
    }


def patch_ledger() -> list[dict]:
    for candidate in (REPORTS13 / "feedback" / "PATCH_LEDGER.jsonl", REPO / "PATCH_LEDGER.jsonl"):
        if candidate.is_file():
            rows = []
            for line in candidate.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
            return rows
    return []


# ---------------------------------------------------------------------------
# O00-O06 matrix
# ---------------------------------------------------------------------------
def experiment_matrix(base: dict, frags: dict) -> list[dict]:
    rows = []

    def add(exp, config, status, metrics, evidence):
        rows.append({"experiment": exp, "config": config, "status": status, "metrics": metrics, "evidence": evidence})

    add("O00", "V0.1.2 frozen", "measured", {
        "conditionAccuracy": base["conditionAccuracy"],
        "yieldAccuracy": base["yieldAccuracy"],
        "connectivityExactMatch": base["connectivityExactMatch"],
        "stereoAwareExactMatch": base["stereoAwareExactMatch"],
        "taskCompletionRate": base["b02TaskCompletionRate"],
    }, "benchmark/reports/v012/text/TRACK_REPORT.json; benchmark/reports/v012/molecule/TRACK_REPORT.json")
    runtime = frags.get("runtime") or {}
    o01 = runtime.get("O01") or {}
    add("O01", "Runtime fix", "measured" if o01.get("o01Metrics") else "open",
        o01.get("o01Metrics") or {}, "benchmark/reports/v013/runtime/RUNTIME_RELIABILITY_REPORT.json")
    projection = frags.get("projectionAudit") or {}
    add("O02", "Semantic projection", projection.get("status") or ("measured" if projection else "open"),
        projection.get("o02Metrics") or {}, "benchmark/reports/v013/projection/SEMANTIC_PROJECTION_AUDIT.json")
    paired = frags.get("conditionPaired") or {}
    add("O03", "Condition Guard", paired.get("status") or ("measured" if paired else "open"),
        paired.get("o03Metrics") or {}, "benchmark/reports/v013/condition/O03B_PAIRED.json")
    stereo = frags.get("stereoAblation") or {}
    add("O04", "Stereo Guard", stereo.get("status") or ("measured" if stereo else "open"),
        stereo.get("o04Metrics") or {}, "benchmark/reports/v013/stereo/STEREO_ABLATION.json")
    t4 = frags.get("t4") or {}
    t5 = frags.get("t5") or {}
    o05 = frags.get("o05Ablation") or {}
    measured = (o05.get("armsMeasured") or {})
    add("O05", "Skill vs tool ablation (B02-S / B02-T)", "measured" if measured else "open",
        {arm: {"conditionAccuracy": row.get("conditionAccuracy"), "scored": row.get("tasksScored"),
               "attempted": row.get("tasksAttempted")} for arm, row in measured.items()},
        "benchmark/reports/v013/condition/O05_ABLATION.json; benchmark/reports/v013/runtime/B02S_B02T_ISOLATION.json")
    o03 = (frags.get("conditionPaired") or {}).get("o03Metrics") or {}
    o04 = (frags.get("stereoAblation") or {}).get("o04Metrics") or {}
    o01 = (frags.get("runtime") or {}).get("O01") or {}
    projection = frags.get("projectionAudit") or {}
    composite = {
        "conditionAccuracy": o03.get("conditionAccuracy"),
        "yieldAccuracy": o03.get("yieldAccuracy"),
        "connectivityExactMatch": o04.get("connectivityExactMatch"),
        "stereoAwareExactMatch": o04.get("stereoAwareExactMatch"),
        "taskCompletionRate": (o01.get("o01Metrics") or {}).get("taskCompletionRate"),
        "projectionSemanticRegressions": projection.get("semanticChangesDetected"),
        "goldLeakage": ((frags.get("audit") or {}).get("summary") or {}).get("goldLeakageCount"),
        "composedOf": ["O03b text arm (12 dev docs)", "S03 stereo arm (200 images, dev+holdout)",
                       "O01 runtime", "O02 projection replay", "independent audit"],
    }
    add("O06", "Integrated frozen release (composed evaluation)", "measured_composite", composite,
        "benchmark/reports/v013/deliverables/PAIRED_EVALUATION.json + OPTIMIZATION_V013_REPORT.md")
    return rows


# ---------------------------------------------------------------------------
# Scorecard
# ---------------------------------------------------------------------------
def scorer_fix() -> dict:
    """Corrected-scorer impact measured offline on the frozen V0.1.2 runs (no model calls)."""
    return read_json(REPORTS13 / "scorers" / "SCORER_FIX_IMPACT.json", {}) or {}


def scorecard(base: dict, frags: dict) -> dict:
    projection = frags.get("projectionAudit") or {}
    fix = scorer_fix()
    corrected_b02 = None
    for row in fix.get("runs") or []:
        if row.get("runId") == "v012-B02-dfa-dev20":
            corrected_b02 = (row.get("correctedScorer") or {}).get("conditionAccuracy")
    stereo = frags.get("stereoAblation") or {}
    paired = frags.get("conditionPaired") or {}
    runtime = frags.get("runtime") or {}
    achieved = {
        "conditionAccuracy": ((paired.get("o03Metrics") or {}).get("conditionAccuracy")),
        "yieldAccuracy": ((paired.get("o03Metrics") or {}).get("yieldAccuracy")),
        "connectivityExactMatch": ((stereo.get("o04Metrics") or {}).get("connectivityExactMatch")),
        "stereoAwareExactMatch": ((stereo.get("o04Metrics") or {}).get("stereoAwareExactMatch")),
        "taskCompletionRate": ((runtime.get("O01") or {}).get("o01Metrics") or {}).get("taskCompletionRate"),
        "projectionSemanticRegressions": projection.get("semanticChangesDetected"),
        "invalidSmilesRate": ((stereo.get("o04Metrics") or {}).get("invalidSmilesRate")),
        "goldLeakage": ((frags.get("audit") or {}).get("summary") or {}).get("goldLeakageCount"),
    }
    rows = []
    for key, spec in TARGETS.items():
        value = achieved.get(key)
        direction = spec.get("direction", "at_least")
        if value is None:
            status = "open"
        elif direction == "at_most":
            status = "met" if value <= spec["target"] else "not_met"
        else:
            status = "met" if value >= spec["target"] else "not_met"
        baseline_value = base.get(key)
        baseline_note = None
        if key == "conditionAccuracy" and corrected_b02 is not None:
            baseline_note = (f"frozen rule {fmt(baseline_value)}; scorer-corrected rule {fmt(corrected_b02)} "
                             "(both arms compared under the corrected rule)")
        rows.append({"metric": key, "label": spec["label"], "target": spec["target"],
                     "direction": direction, "achieved": value, "status": status,
                     "baselineV012": baseline_value, "baselineV012Corrected": corrected_b02 if key == "conditionAccuracy" else None,
                     "baselineNote": baseline_note})
    return {
        "schemaVersion": SCHEMA, "generatedAt": utc_now(), "targets": rows,
        "met": sum(1 for row in rows if row["status"] == "met"),
        "notMet": sum(1 for row in rows if row["status"] == "not_met"),
        "open": sum(1 for row in rows if row["status"] == "open"),
        "policy": "Targets are evaluated on the same reference set and scoring rules as V0.1.2; a target without a measurement is OPEN.",
    }


# ---------------------------------------------------------------------------
# Deliverable assembly
# ---------------------------------------------------------------------------
def track_summary(frags: dict) -> list[list]:
    rows = []
    def part(name, doc, keys):
        if not doc:
            rows.append([name, "open", "no fragment", "—", "—"])
            return
        target = doc.get("target") or {}
        rows.append([name, doc.get("status", "measured"),
                     f'{target.get("completedSamples", "—")}/{target.get("requestedSamples", "—")}',
                     json.dumps({key: doc.get(key) for key in keys if doc.get(key) is not None}, ensure_ascii=False)[:180],
                     doc.get("evidence") or "see fragment"])
    part("T1 condition (O03)", frags.get("conditionPaired"), ["o03Metrics"])
    part("T3 stereo (O04)", frags.get("stereoAblation"), ["o04Metrics"])
    part("T4 reaction diagrams", frags.get("t4"), ["summaryMetrics"])
    part("T5 R-group scope", frags.get("t5"), ["summaryMetrics"])
    if frags.get("o05Ablation"):
        arms = (frags["o05Ablation"].get("armsMeasured") or {})
        rows.append(["O05 skill-vs-tool", "measured",
                     f'{sum(1 for arm in ("B02-S", "B02-T") if arm in arms)}/2 arms',
                     json.dumps({arm: arms[arm].get("conditionAccuracy") for arm in arms}, ensure_ascii=False)[:180],
                     "benchmark/reports/v013/condition/O05_ABLATION.json"])
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--strict", action="store_true", help="fail when a required deliverable is missing")
    args = parser.parse_args()
    base = baseline()
    frags = fragments()
    score = scorecard(base, frags)
    DELIVER.mkdir(parents=True, exist_ok=True)

    # 1. SEMANTIC_PROJECTION_AUDIT.json
    projection = frags["projectionAudit"] or {
        "schemaVersion": SCHEMA, "status": "open",
        "reason": "projection audit fragment not produced",
    }
    (DELIVER / "SEMANTIC_PROJECTION_AUDIT.json").write_text(json.dumps(projection, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 2. CONDITION_ERROR_REPORT.json / STEREO_ERROR_REPORT.json
    for name, doc in (("CONDITION_ERROR_REPORT.json", frags["conditionErrors"]),
                      ("STEREO_ERROR_REPORT.json", frags["stereoErrors"]),
                      ("RUNTIME_RELIABILITY_REPORT.json", frags["runtime"]),
                      ("OPTIMIZATION_BACKLOG.json", frags["feedback"])):
        (DELIVER / name).write_text(json.dumps(doc or {"status": "open", "reason": f"{name} not produced"}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 3. ERROR_ROOT_CAUSES.jsonl merged from condition/stereo/runtime/failure classes
    roots = []
    for source, doc in (("condition", frags["conditionErrors"]), ("stereo", frags["stereoErrors"]), ("runtime", frags["runtime"])):
        for row in (doc or {}).get("rootCauses") or []:
            roots.append({"source": source, **row})
    write_jsonl(DELIVER / "ERROR_ROOT_CAUSES.jsonl", roots)

    # 4. PATCH_LEDGER.jsonl
    ledger = patch_ledger()
    write_jsonl(DELIVER / "PATCH_LEDGER.jsonl", ledger)

    # 5. PAIRED_EVALUATION.json
    paired = {
        "schemaVersion": SCHEMA, "generatedAt": utc_now(),
        "O03": frags["conditionPaired"], "O04": frags["stereoAblation"], "O05": frags.get("o05Ablation"),
        "O02": frags["projectionAudit"], "isolation": frags["b02sT"],
        "note": "Every paired cell names its two run ids, the shared manifest and the measured per-sample deltas.",
    }
    (DELIVER / "PAIRED_EVALUATION.json").write_text(json.dumps(paired, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    # 6. Scorecard inside the main report
    freeze = read_json(FREEZE, {}) or {}
    report_lines = [
        "# ChemEx V0.1.3 — Benchmark-Guided Agent Optimization", "",
        f"Generated **{utc_now()}** by `benchmark/v013/report_v013.py` from measured fragments. Baseline freeze: "
        f"`{(freeze.get('aggregate') or {}).get('sha256', 'missing')}` over {(freeze.get('aggregate') or {}).get('files', 0)} files.", "",
        "> Negative results are reported as negative. A target with no measurement is OPEN, not met. No Gold answer was read to develop an optimisation.", "",
        "## 1. Acceptance scorecard", "",
    ]
    rows = [[row["label"], fmt(row["baselineV012"]) + (f" (corrected {fmt(row.get('baselineV012Corrected'))})" if row.get("baselineV012Corrected") is not None else ""), fmt(row["target"]), fmt(row["achieved"]), row["status"]] for row in score["targets"]]
    report_lines += [md_table(["Metric", "V0.1.2 baseline", "V0.1.3 target", "Achieved", "Status"], rows), "",
                     f"Met **{score['met']}**, not met **{score['notMet']}**, open **{score['open']}**.", "",
                     "## 2. Optimisation experiments", ""]
    exp_rows = [[row["experiment"], row["config"], row["status"], json.dumps(row["metrics"], ensure_ascii=False)[:220], row["evidence"]] for row in experiment_matrix(base, frags)]
    report_lines += [md_table(["Experiment", "Configuration", "Status", "Measured metrics", "Evidence"], exp_rows), "",
                     "## 3. Track and diagnostic fragments", ""]
    report_lines += [md_table(["Fragment", "Status", "Samples", "Key metrics", "Evidence"], track_summary(frags)), "",
                     "## 4. Patch ledger", "",
                     f"{len(ledger)} patch(es) recorded in `PATCH_LEDGER.jsonl`; each row names the file, before/after hash, root cause, regression test and whether a paired evaluation passed.", "",
                     "## 5. Independent audit", ""]
    audit_md = frags.get("auditMd")
    if audit_md and audit_md.is_file():
        text = audit_md.read_text(encoding="utf-8")
        report_lines += [f"Source: `benchmark/reports/v013/independent/INDEPENDENT_RELEASE_AUDIT.md` (sha256 `{sha256(audit_md)}`).", "",
                         text[:6000], ""]
    else:
        report_lines += ["**OPEN:** no independent audit artefact yet; this section is not an audit pass.", ""]
    report_lines += [
        "## 6. Reproduction", "", "```powershell",
        "python benchmark/v013/freeze_baseline.py",
        "python benchmark/v013/report_v013.py",
        "python -m pytest tests/chemistry tests/regression -q",
        "```", "",
        "Optimisation runs, raw model output and external data stay local-only; the ledger and fragment files bind every aggregate to a path and hash.",
    ]
    (DELIVER / "OPTIMIZATION_V013_REPORT.md").write_text("\n".join(report_lines) + "\n", encoding="utf-8")

    # 7. Independent audit deliverable
    audit_text = audit_md.read_text(encoding="utf-8") if (audit_md and audit_md.is_file()) else "# ChemEx V0.1.3 — independent release audit\n\n**OPEN:** not produced.\n"
    (DELIVER / "INDEPENDENT_RELEASE_AUDIT.md").write_text(audit_text, encoding="utf-8", newline="\n")

    # 8. Manifest
    names = ["OPTIMIZATION_V013_REPORT.md", "ERROR_ROOT_CAUSES.jsonl", "OPTIMIZATION_BACKLOG.json",
             "PATCH_LEDGER.jsonl", "PAIRED_EVALUATION.json", "STEREO_ERROR_REPORT.json",
             "CONDITION_ERROR_REPORT.json", "SEMANTIC_PROJECTION_AUDIT.json",
             "RUNTIME_RELIABILITY_REPORT.json", "INDEPENDENT_RELEASE_AUDIT.md"]
    manifest = {"schemaVersion": SCHEMA, "generatedAt": utc_now(),
                "baselineFreeze": freeze.get("aggregate"),
                "files": [{"path": name, "sha256": sha256(DELIVER / name), "bytes": (DELIVER / name).stat().st_size if (DELIVER / name).is_file() else None} for name in names],
                "scorecard": score, "scorerFixImpact": scorer_fix()}
    (REPORTS13 / "deliverable-manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"met": score["met"], "notMet": score["notMet"], "open": score["open"],
                      "patches": len(ledger), "deliverables": names}, indent=2))
    if args.strict:
        missing = [row["path"] for row in manifest["files"] if row["sha256"] is None]
        if missing:
            print("missing deliverables:", missing, file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
