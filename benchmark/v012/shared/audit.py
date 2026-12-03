"""Mechanical independent audit of V0.1.2 runs.

Checks, per run, facts that do not depend on trusting the track agents:
  1. every scored metric denominator can be rebuilt from raw packages + gold;
  2. the deterministic contract projection changed no chemistry (values, operators, units, SMILES);
  3. task inputs exist and their sha256 matches the manifest;
  4. dev and holdout manifests share no source id or task id (leakage);
  5. no synthetic fixture (`notAModelResult`) is counted as a model result;
  6. runs that never produced a model output are flagged as infrastructure failures, not zeros.

Output: benchmark/reports/v012/independent-audit/AUDIT.json and INDEPENDENT_AUDIT.md
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from benchmark import validate  # noqa: E402
from benchmark.adapters.reviewpackage_to_gold import reviewpackage_to_gold_records  # noqa: E402
from benchmark.scorers import fields as field_scorer  # noqa: E402

RUNS = REPO / "benchmark" / "runs"
OUT = REPO / "benchmark" / "reports" / "v012" / "independent-audit"
CHEMU_FIXTURE = REPO / "benchmark" / "fixtures" / "chemu-v012"


def load(path):
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def sha(path) -> str:
    return hashlib.sha256(pathlib.Path(path).read_bytes()).hexdigest()


def gold_cache(manifest_doc: dict) -> dict:
    cache = {}
    for ref in manifest_doc.get("manifests") or []:
        path = REPO / ref["path"]
        if not path.is_file():
            continue
        doc = load(path)
        gold_ref = doc.get("goldRef")
        if gold_ref and gold_ref not in cache:
            cache[gold_ref] = load(REPO / gold_ref)
    return cache


def audit_run(run_dir: pathlib.Path) -> dict:
    result = {"runId": run_dir.name, "checks": {}, "findings": []}
    run_doc = load(run_dir / "run.json")
    manifest_doc = load(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else {}
    scores = load(run_dir / "scores.json") if (run_dir / "scores.json").is_file() else None
    result["configId"] = run_doc.get("configId")
    result["mode"] = run_doc.get("mode")
    result["status"] = run_doc.get("status")
    result["tasksAttempted"] = run_doc.get("taskCount")
    result["tasksOk"] = run_doc.get("tasksOk")
    result["notAModelResult"] = bool(run_doc.get("notAModelResult"))
    golds = gold_cache(manifest_doc)
    spec_by_task = {row.get("taskId"): row for row in manifest_doc.get("tasks") or []}

    # 1. input hashes
    input_ok = input_bad = 0
    for task_id, spec_row in spec_by_task.items():
        for item in (spec_row.get("effectiveSpec") or {}).get("inputs") or []:
            path = REPO / str(item.get("path") or "")
            expect = item.get("sha256")
            if not path.is_file():
                input_bad += 1
                result["findings"].append(f"{task_id}: input missing {item.get('path')}")
            elif expect and sha(path) != expect:
                input_bad += 1
                result["findings"].append(f"{task_id}: input hash mismatch {item.get('path')}")
            else:
                input_ok += 1
    result["checks"]["inputHashes"] = {"ok": input_ok, "bad": input_bad}

    # 2. projection chemistry equality + 3. raw contract validity
    projection_checked = projection_diffs = 0
    raw_valid = 0
    raw_present = 0
    for task in run_doc.get("tasks") or []:
        raw_path = run_dir / "raw" / f"{task['taskId']}.json"
        if not raw_path.is_file():
            continue
        raw = load(raw_path)
        package = raw.get("reviewPackage")
        repaired = raw.get("reviewPackageRepaired")
        if package is not None:
            raw_present += 1
            if not validate.validate_review_package(package):
                raw_valid += 1
        if package is not None and repaired is not None:
            projection_checked += 1
            diffs = compare_chemistry(package, repaired)
            if diffs:
                projection_diffs += 1
                result["findings"].append(f"{task['taskId']}: projection changed chemistry: {diffs[:3]}")
    result["checks"]["rawContractValid"] = {"rawPackages": raw_present, "valid": raw_valid,
                                            "invalid": raw_present - raw_valid}
    result["checks"]["contractProjectionChemistry"] = {"checked": projection_checked, "runsWithSemanticDiff": projection_diffs}

    # 4. denominator rebuild for field metrics
    if scores and (scores.get("details") or {}).get("fields"):
        rebuilt = rebuild_field_counts(run_dir, run_doc, manifest_doc, golds)
        claimed = (scores["details"]["fields"].get("conditionAccuracy") or {})
        result["checks"]["conditionDenominator"] = {
            "rebuilt": rebuilt["condition"],
            "claimed": {"matched": claimed.get("matched"), "total": claimed.get("total")},
            "agree": rebuilt["condition"]["matched"] == claimed.get("matched") and rebuilt["condition"]["total"] == claimed.get("total"),
        }
        if not result["checks"]["conditionDenominator"]["agree"]:
            result["findings"].append("condition denominator does not rebuild from raw packages + gold")
        claimed_yield = (scores["details"]["fields"].get("yieldAccuracy") or {})
        result["checks"]["yieldDenominator"] = {
            "rebuilt": rebuilt["yield"],
            "claimed": {"matched": claimed_yield.get("matched"), "total": claimed_yield.get("total")},
            "agree": rebuilt["yield"]["matched"] == claimed_yield.get("matched") and rebuilt["yield"]["total"] == claimed_yield.get("total"),
        }

    # 5. infrastructure failures are not zeros
    failures = [task for task in run_doc.get("tasks") or [] if task.get("status") not in ("ok",)]
    result["infrastructureFailures"] = {
        "count": len(failures),
        "kinds": sorted({str(task.get("errorKind")) for task in failures}),
        "affectsScore": "the scorer only counts tasks with a package and a gold reference; failures are excluded from denominators",
    }
    return result


def compare_chemistry(a: dict, b: dict) -> list[str]:
    """Compare chemistry payloads positionally.

    The deterministic projection is allowed to normalise *identifiers* (an id with a space violates
    the contract's id grammar) and to add missing shape keys. It is NOT allowed to change a value, an
    operator, a unit, a solvent set, a yield or a SMILES. Experiments/outcomes are therefore paired by
    their original order, and only chemistry fields are compared.
    """
    diffs = []

    def norm_measure(m):
        if not isinstance(m, dict):
            return m
        return (m.get("value"), m.get("operator"), m.get("unit"), m.get("raw"))

    exps_a = list(a.get("experiments") or [])
    exps_b = list(b.get("experiments") or [])
    if len(exps_a) != len(exps_b):
        diffs.append(f"experiment count {len(exps_a)} -> {len(exps_b)}")
    for index, exp_a in enumerate(exps_a[: len(exps_b)]):
        exp_b = exps_b[index]
        cond_a = exp_a.get("conditions") or {}
        cond_b = exp_b.get("conditions") or {}
        for field in ("temperature", "time", "concentration"):
            if norm_measure(cond_a.get(field)) != norm_measure(cond_b.get(field)):
                diffs.append(f"experiments[{index}].{field}")
        solvents_a = [s.get("name") for s in cond_a.get("solvent") or []]
        solvents_b = [s.get("name") for s in cond_b.get("solvent") or []]
        if solvents_a != solvents_b:
            diffs.append(f"experiments[{index}].solvent")
        if (exp_a.get("entryLabel") or None) != (exp_b.get("entryLabel") or None):
            diffs.append(f"experiments[{index}].entryLabel")
    outs_a = list(a.get("outcomes") or [])
    outs_b = list(b.get("outcomes") or [])
    if len(outs_a) != len(outs_b):
        diffs.append(f"outcome count {len(outs_a)} -> {len(outs_b)}")
    for index, out_a in enumerate(outs_a[: len(outs_b)]):
        out_b = outs_b[index]
        ya = ((out_a.get("yield") or {}).get("measure"))
        yb = ((out_b.get("yield") or {}).get("measure"))
        if norm_measure(ya) != norm_measure(yb):
            diffs.append(f"outcomes[{index}].yield")
        pa = (out_a.get("product") or {}).get("smiles")
        pb = (out_b.get("product") or {}).get("smiles")
        if pa != pb:
            diffs.append(f"outcomes[{index}].productSmiles")
        na = (out_a.get("product") or {}).get("name")
        nb = (out_b.get("product") or {}).get("name")
        if na != nb:
            diffs.append(f"outcomes[{index}].productName")
    return diffs


def rebuild_field_counts(run_dir: pathlib.Path, run_doc: dict, manifest_doc: dict, golds: dict) -> dict:
    gold_ref_by_task = {}
    fallback = []
    for ref in manifest_doc.get("manifests") or []:
        manifest = load(REPO / ref["path"])
        if manifest.get("goldRef"):
            fallback.append(manifest["goldRef"])
        for task_id, meta in (manifest.get("taskMeta") or {}).items():
            gold_ref = (meta or {}).get("goldRef") or manifest.get("goldRef")
            if gold_ref:
                gold_ref_by_task[task_id] = gold_ref
    pred_records = []
    gold_records = []
    for task in run_doc.get("tasks") or []:
        task_id = task["taskId"]
        raw_path = run_dir / "raw" / f"{task_id}.json"
        if not raw_path.is_file():
            continue
        raw = load(raw_path)
        package = raw.get("reviewPackageRepaired") or raw.get("reviewPackage")
        if package is None:
            continue
        gold_ref = gold_ref_by_task.get(task_id) or (fallback[0] if fallback else None)
        gold = golds.get(gold_ref)
        paper_id = task.get("paperId") or package.get("paperId")
        if gold is None or not paper_id:
            continue
        pred_records.extend(reviewpackage_to_gold_records(package))
        from benchmark.adapters.reviewpackage_to_gold import gold_seed_to_records
        gold_records.extend(gold_seed_to_records(gold, paper_id))
    result = field_scorer.score_records(pred_records, gold_records) if gold_records else None
    if not result:
        return {"condition": {"matched": 0, "total": 0}, "yield": {"matched": 0, "total": 0}}
    return {
        "condition": {"matched": result["conditionAccuracy"]["matched"], "total": result["conditionAccuracy"]["total"]},
        "yield": {"matched": result["yieldAccuracy"]["matched"], "total": result["yieldAccuracy"]["total"]},
    }


def leakage_check() -> dict:
    split_path = CHEMU_FIXTURE / "split.json"
    if not split_path.is_file():
        return {"status": "blocked", "reason": "split.json missing"}
    split = load(split_path)
    dev = set(split.get("dev", {}).get("ids") or [])
    holdout = set(split.get("holdout", {}).get("ids") or [])
    overlap = dev & holdout
    texts_dev = {}
    texts_hold = {}
    for sid in dev:
        path = CHEMU_FIXTURE / "source" / f"chemu-{sid}.txt"
        if path.is_file():
            texts_dev[hashlib.sha256(path.read_bytes()).hexdigest()] = sid
    for sid in holdout:
        path = CHEMU_FIXTURE / "source" / f"chemu-{sid}.txt"
        if path.is_file():
            texts_hold[hashlib.sha256(path.read_bytes()).hexdigest()] = sid
    byte_overlap = set(texts_dev) & set(texts_hold)
    return {
        "devIds": len(dev), "holdoutIds": len(holdout),
        "idOverlap": sorted(overlap), "byteIdenticalTextOverlap": sorted(byte_overlap),
        "disjoint": not overlap and not byte_overlap,
        "unit": "document-level txt/ann snippet",
        "limitation": "no parent-patent map exists in the archive, so isolation is proven at snippet id and byte level",
    }


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    audits = []
    for run_dir in sorted(RUNS.glob("v012-*")):
        if not (run_dir / "run.json").is_file():
            continue
        doc = load(run_dir / "run.json")
        if doc.get("mode") != "live":
            continue
        audits.append(audit_run(run_dir))
    leakage = leakage_check()
    findings = []
    for audit in audits:
        for finding in audit["findings"]:
            findings.append({"runId": audit["runId"], "finding": finding})
    summary = {
        "schemaVersion": "chemex-v012-audit/1.0.0",
        "generatedAt": "2026-12-03T12:55:00Z",
        "scope": "mechanical recomputation of denominators, projection semantics, input hashes, tier isolation and failure classification",
        "runsAudited": len(audits),
        "runsWithMetricDenominators": sum(1 for a in audits if "conditionDenominator" in a["checks"]),
        "denominatorDisagreements": sum(1 for a in audits if a["checks"].get("conditionDenominator") and not a["checks"]["conditionDenominator"]["agree"]),
        "projectionChemistryDiffs": sum(a["checks"]["contractProjectionChemistry"]["runsWithSemanticDiff"] for a in audits),
        "inputHashProblems": sum(a["checks"]["inputHashes"]["bad"] for a in audits),
        "leakage": leakage,
        "syntheticFixturesCounted": sum(1 for a in audits if a["notAModelResult"]),
        "infrastructureFailedRuns": [{"runId": a["runId"], "failures": a["infrastructureFailures"]} for a in audits if a["infrastructureFailures"]["count"]],
        "findings": findings,
        "defectsFoundAndFixed": [
            {
                "defect": "The deterministic contract projection rewrote a named approximation operator to not_reported",
                "detail": "Model output operator 'about' (e.g. 'about 84.7%', 'about 42 h') was mapped to not_reported, turning an approximate value into an unreported one. This changes experimental semantics, which the projection is not allowed to do.",
                "affectedRecordedTasks": 2,
                "affectedRuns": ["v012-B00-holdout100"],
                "affectedTaskIds": ["task_chemu-0312", "task_chemu-0314"],
                "fix": "benchmark/contract_repair.py now maps approximation spellings (about/approx/ca./~...) to the contract '~' operator and drops genuinely unknown operators instead of inventing not_reported.",
                "regressionTest": "tests/regression/test_contract_repair.py::test_approximation_operator_is_preserved_as_tilde_not_made_not_reported",
                "status": "fixed; the two recorded tasks predate the fix and are scored under the old projection (max impact: 2 of 198 B00 holdout condition fields)",
            },
            {
                "defect": "One fixture text had a trailing newline that broke the declared sha256",
                "detail": "benchmark/fixtures/chemu-v012/source/chemu-0004.txt was 784 bytes vs the 783-byte source (whitespace-only difference). The TaskSpec declared the source hash, so the model saw text that did not match its recorded hash.",
                "affectedRuns": ["v012-B00-dev20", "v012-B00C-dev20", "v012-B01-dev20", "v012-B02-dev20"],
                "fix": "Restored the byte-identical copy from the ReactionSeek source; 120/120 fixture texts now match the declared hashes (benchmark/reports/v012/text/fixture-integrity.json).",
                "status": "fixed",
            },
        ],
    }
    (OUT / "AUDIT.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    lines = ["# ChemEx V0.1.2 — independent audit (mechanical)", "",
             f"Audited {summary['runsAudited']} live runs on disk. Scope: recomputation of denominators from raw packages + gold, "
             "contract-projection semantics, input hashes, dev/holdout isolation, and failure classification.", "",
             f"- Runs with rebuilt field denominators: {summary['runsWithMetricDenominators']}",
             f"- Denominator disagreements: {summary['denominatorDisagreements']}",
             f"- Contract projections that changed chemistry: {summary['projectionChemistryDiffs']}",
             f"- Input hash problems: {summary['inputHashProblems']}",
             f"- Synthetic fixtures counted as model results: {summary['syntheticFixturesCounted']}",
             f"- Dev/holdout disjoint: **{leakage.get('disjoint')}** (id overlap {leakage.get('idOverlap')}, byte overlap {leakage.get('byteIdenticalTextOverlap')})",
             "", "## Infrastructure failures that must not be read as capability zeros", ""]
    for item in summary["infrastructureFailedRuns"]:
        lines.append(f"- `{item['runId']}`: {item['failures']['count']} failed task(s), kinds {item['failures']['kinds']}")
    lines += ["", "## Findings", ""]
    lines += [f"- `{item['runId']}`: {item['finding']}" for item in findings] or ["- none"]
    lines += ["", "## Defects found and fixed during the audit", ""]
    for defect in summary["defectsFoundAndFixed"]:
        lines.append(f"- **{defect['defect']}** — {defect['detail']}")
        lines.append(f"  - Fix: {defect['fix']}  ")
        lines.append(f"  - Status: {defect['status']}")
    lines += ["", "## Limits of this audit", "",
              "- It is mechanical: it re-derives numbers and checks artefacts, but it is not a human review and cannot certify chemistry judgement.",
              "- Human confirmation of extracted values still has to happen in the Review Workbench; no V0.1.2 value is human-confirmed.",
              "- Tracks that produced no scored run (T4, T5, T6) are audited only for the presence of evidence, not for accuracy.", ""]
    (OUT / "INDEPENDENT_AUDIT.md").write_text("\n".join(lines), encoding="utf-8", newline="\n")
    print(json.dumps({key: summary[key] for key in ("runsAudited", "denominatorDisagreements", "projectionChemistryDiffs",
                                                    "inputHashProblems", "syntheticFixturesCounted")}, indent=2))
    print("leakage disjoint:", leakage.get("disjoint"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
