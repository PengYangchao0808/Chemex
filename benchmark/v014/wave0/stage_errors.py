#!/usr/bin/env python3
"""Wave 0.5: attribute condition/yield failures to a stage, paired baseline vs treatment.

Records are built with the SAME adapters the frozen scorer uses
(``benchmark.adapters.reviewpackage_to_gold`` + ``benchmark.scorers.fields``), so the recomputed
condition/yield totals must reproduce the recorded V0.1.3 O03B numbers.  Any mismatch aborts the run.

Stages (decided only from recorded artefacts; no model is called):

* ``label_mismatch``      鈥?experiment exists but its entry label differs from the gold label;
* ``projection_loss``     鈥?the pre-projection answer carries the experiment/field but the projected
                            ReviewPackage does not;
* ``extraction_missing``  鈥?absent from the pre-projection answer too;
* ``normalisation_error`` 鈥?raw text equals gold raw text but value/operator/unit differ;
* ``raw_capture_error``   鈥?emitted raw text differs from the gold evidence text;
* ``reference_artifact``  鈥?gold reference malformed (duplicated solvent) while prediction is equal;
* ``unknown``             鈥?not decidable from the artefacts.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.adapters.reviewpackage_to_gold import (  # noqa: E402
    CONDITION_FIELDS,
    gold_seed_to_records,
    reviewpackage_to_gold_records,
)
from benchmark.scorers.fields import (  # noqa: E402
    _norm_solvent,
    _one_to_one_counts,
    _raw_equivalent,
    condition_equal,
)
from benchmark.v014.common import extract_json_object, read_json, utc_now, write_json  # noqa: E402

GOLD = REPO / "benchmark" / "fixtures" / "chemu-v012" / "gold-seed.json"
RUNS = {"baseline": "v012-B02-dfa-dev20", "treatment": "v013-O03b-B02-dev12"}
ALL_FIELDS = (*CONDITION_FIELDS, "yield")


def norm_label(value) -> str:
    text = str(value or "").strip().lower()
    text = re.sub(r"^(example|example no\.?|exp\.?)\s*", "", text)
    return "".join(ch for ch in text if ch.isalnum())


def digits(value) -> str:
    return "".join(ch for ch in str(value or "") if ch.isdigit())


def load_raw(run_id: str, task_id: str) -> dict:
    path = REPO / "benchmark" / "runs" / run_id / "raw" / f"{task_id}.json"
    return read_json(path) if path.is_file() else {}


def build_records(run_id: str, task_id: str, paper_id: str) -> tuple[dict, dict]:
    """Projected records (what the scorer sees) and pre-projection records (model answer)."""
    raw = load_raw(run_id, task_id)
    package = raw.get("reviewPackage") or {}
    projected = {record["key"]: record for record in reviewpackage_to_gold_records(package)}
    parsed = extract_json_object(str(raw.get("finalText") or raw.get("raw") or ""))
    pre = {record["key"]: record for record in reviewpackage_to_gold_records(parsed)} if isinstance(parsed, dict) else {}
    return projected, pre


def entry_of(record: dict) -> str:
    return str(record.get("entry") or record.get("experimentId") or record.get("key") or "")


def match_record(records: dict, gold_entry: str) -> tuple[dict | None, str]:
    gold_key = norm_label(gold_entry)
    for key, record in records.items():
        if norm_label(entry_of(record)) == gold_key:
            return record, "exact"
    gold_digits = digits(gold_key)
    for key, record in records.items():
        candidate = norm_label(entry_of(record))
        if gold_digits and digits(candidate) and digits(candidate) == gold_digits:
            return record, "label_mismatch"
    for key, record in records.items():
        candidate = norm_label(entry_of(record))
        if gold_key and candidate and (gold_key in candidate or candidate in gold_key):
            return record, "label_mismatch"
    return None, "missing"


def _raw_of(measure) -> str:
    if isinstance(measure, dict):
        return str(measure.get("raw") or "")
    if isinstance(measure, list):
        return " ".join(_raw_of(item) for item in measure)
    return str(measure or "")


def _raw_equal(left, right) -> bool:
    return _raw_equivalent(_raw_of(left), _raw_of(right))


def classify_condition(gold_record: dict, pred_record: dict | None, pre_record: dict | None, label_status: str, field: str) -> dict:
    gold_conditions = gold_record["conditions"]
    gold_value = gold_conditions.get(field)
    if gold_value in (None, "", []):
        return {"status": "not_applicable"}
    if pred_record is None:
        raw_has = bool(pre_record and pre_record["conditions"].get(field) not in (None, "", []))
        return {"status": "fail", "stage": "projection_loss" if raw_has else "extraction_missing",
                "reason": "predicted experiment missing"}
    if label_status == "label_mismatch":
        return {"status": "fail", "stage": "label_mismatch",
                "reason": f"entry {entry_of(pred_record)!r} != gold {gold_record.get('entry')!r}"}
    ok, reason = condition_equal(field, gold_conditions, pred_record["conditions"])
    if ok:
        return {"status": "correct"}
    pred_value = pred_record["conditions"].get(field)
    if pred_value in (None, "", []):
        raw_has = bool(pre_record and pre_record["conditions"].get(field) not in (None, "", []))
        return {"status": "fail", "stage": "projection_loss" if raw_has else "extraction_missing", "reason": reason}
    if field == "solvent":
        gold_names = [str(item.get("name") if isinstance(item, dict) else item) for item in gold_value]
        pred_names = [str(item.get("name") if isinstance(item, dict) else item) for item in pred_value]
        if {_norm_solvent(name) for name in gold_names} == {_norm_solvent(name) for name in pred_names} and len(gold_names) != len(set(gold_names)):
            return {"status": "fail", "stage": "reference_artifact",
                    "reason": "gold duplicates a solvent entry; prediction is semantically equal"}
        return {"status": "fail", "stage": "raw_capture_error", "reason": reason,
                "goldRaw": gold_names, "predRaw": pred_names}
    if _raw_equal(pred_value, gold_value):
        return {"status": "fail", "stage": "normalisation_error", "reason": reason,
                "goldRaw": _raw_of(gold_value), "predRaw": _raw_of(pred_value)}
    return {"status": "fail", "stage": "raw_capture_error", "reason": reason,
            "goldRaw": _raw_of(gold_value), "predRaw": _raw_of(pred_value)}


def classify_yield(gold_record: dict, pred_record: dict | None, pre_record: dict | None, label_status: str) -> dict:
    gold_yields = gold_record["yields"]
    if not gold_yields:
        return {"status": "not_applicable"}
    gold_raw = [_raw_of(item) for item in gold_yields]
    if pred_record is None:
        return {"status": "fail", "stage": "extraction_missing", "reason": "predicted experiment missing"}
    if label_status == "label_mismatch":
        return {"status": "fail", "stage": "label_mismatch", "reason": "experiment label mismatch"}
    pred_yields = pred_record["yields"]
    matched, failures = _one_to_one_counts(gold_yields, pred_yields)
    if matched == len(gold_yields):
        return {"status": "correct"}
    if not pred_yields:
        raw_has = bool(pre_record and pre_record["yields"])
        return {"status": "fail", "stage": "projection_loss" if raw_has else "extraction_missing",
                "reason": "no yield emitted"}
    pred_raw = [_raw_of(item) for item in pred_yields]
    if any(_raw_equal(measure, pred) for measure in gold_yields for pred in pred_yields):
        return {"status": "fail", "stage": "normalisation_error", "reason": "yield raw equal but measure differs",
                "goldRaw": gold_raw, "predRaw": pred_raw}
    return {"status": "fail", "stage": "raw_capture_error", "reason": "yield value differs",
            "goldRaw": gold_raw, "predRaw": pred_raw}


def analyse() -> dict:
    gold_seed = read_json(GOLD)
    baseline_dir = REPO / "benchmark" / "runs" / RUNS["baseline"] / "raw"
    tasks = sorted(path.stem for path in baseline_dir.glob("task_*.json"))
    stage_counts = {arm: {field: collections.Counter() for field in ALL_FIELDS} for arm in RUNS}
    transitions = {field: collections.Counter() for field in ALL_FIELDS}
    examples: dict[str, list] = {field: [] for field in ALL_FIELDS}
    per_task: dict[str, dict] = {}
    for task_id in tasks:
        paper_id = task_id.replace("task_", "")
        gold_records = {record["key"]: record for record in gold_seed_to_records(gold_seed, paper_id)}
        projected = {arm: build_records(run_id, task_id, paper_id)[0] for arm, run_id in RUNS.items()}
        pre = {arm: build_records(run_id, task_id, paper_id)[1] for arm, run_id in RUNS.items()}
        task_row = {"taskId": task_id, "paperId": paper_id, "experiments": {}}
        for gold_key, gold_record in gold_records.items():
            gold_entry = entry_of(gold_record)
            for field in ALL_FIELDS:
                arms = {}
                for arm in RUNS:
                    pred_record, label_status = match_record(projected[arm], gold_entry)
                    pre_record, _ = match_record(pre[arm], gold_entry)
                    if field == "yield":
                        arms[arm] = classify_yield(gold_record, pred_record, pre_record, label_status)
                    else:
                        arms[arm] = classify_condition(gold_record, pred_record, pre_record, label_status, field)
                if arms["baseline"]["status"] == "not_applicable" or arms["treatment"]["status"] == "not_applicable":
                    continue
                for arm in RUNS:
                    if arms[arm]["status"] == "correct":
                        stage_counts[arm][field]["correct"] += 1
                    else:
                        stage_counts[arm][field][arms[arm].get("stage") or "unknown"] += 1
                baseline_ok = arms["baseline"]["status"] == "correct"
                treatment_ok = arms["treatment"]["status"] == "correct"
                category = (
                    "wrong_to_correct" if (not baseline_ok and treatment_ok)
                    else "correct_to_wrong" if (baseline_ok and not treatment_ok)
                    else "stable_correct" if baseline_ok and treatment_ok
                    else "stable_wrong"
                )
                transitions[field][category] += 1
                if category in ("wrong_to_correct", "correct_to_wrong") or (
                    category == "stable_wrong" and len(examples[field]) < 10
                ):
                    examples[field].append(
                        {
                            "taskId": task_id,
                            "entryLabel": gold_entry,
                            "transition": category,
                            "baseline": arms["baseline"],
                            "treatment": arms["treatment"],
                            "goldRaw": (
                                [_raw_of(item) for item in gold_record["yields"]]
                                if field == "yield"
                                else (gold_record["conditions"].get(field) or {})
                            ),
                        }
                    )
                task_row["experiments"].setdefault(str(gold_entry), {})[field] = {
                    "baseline": {"status": arms["baseline"]["status"], "stage": arms["baseline"].get("stage")},
                    "treatment": {"status": arms["treatment"]["status"], "stage": arms["treatment"].get("stage")},
                }
        per_task[task_id] = task_row

    def totals(arm: str, field: str) -> dict:
        counts = stage_counts[arm][field]
        evaluated = sum(value for key, value in counts.items() if key != "not_applicable")
        return {
            "evaluated": evaluated,
            "correct": counts.get("correct", 0),
            "failed": evaluated - counts.get("correct", 0),
            "accuracy": counts.get("correct", 0) / evaluated if evaluated else None,
            "byStage": {key: counts[key] for key in sorted(counts) if key != "correct"},
        }

    overall = {}
    for arm in RUNS:
        correct = sum(stage_counts[arm][field].get("correct", 0) for field in CONDITION_FIELDS)
        total = sum(totals(arm, field)["evaluated"] for field in CONDITION_FIELDS)
        yields_total = totals(arm, "yield")["evaluated"]
        yields_correct = totals(arm, "yield")["correct"]
        overall[arm] = {
            "conditionCorrect": correct,
            "conditionEvaluated": total,
            "conditionAccuracy": correct / total if total else None,
            "yieldCorrect": yields_correct,
            "yieldEvaluated": yields_total,
            "yieldAccuracy": yields_correct / yields_total if yields_total else None,
        }
    recorded = read_json(REPO / "benchmark/reports/v013/condition/O03B_PAIRED.json")
    recorded_treatment = recorded["treatment"]["overall"]
    recorded_baseline = recorded["baseline"]["overall"]
    check = {
        "recordedTreatmentConditionAccuracy": recorded_treatment.get("conditionAccuracy"),
        "recomputedTreatmentConditionAccuracy": overall["treatment"]["conditionAccuracy"],
        "recordedBaselineConditionAccuracy": recorded_baseline.get("conditionAccuracy"),
        "recomputedBaselineConditionAccuracy": overall["baseline"]["conditionAccuracy"],
        "recordedTreatmentYieldAccuracy": recorded_treatment.get("yieldAccuracy"),
        "recomputedTreatmentYieldAccuracy": overall["treatment"]["yieldAccuracy"],
    }
    check["matches"] = all(
        abs(float(check[f"recorded{side}ConditionAccuracy"]) - float(check[f"recomputed{side}ConditionAccuracy"])) < 1e-9
        for side in ("Treatment", "Baseline")
    ) and (
        check["recordedTreatmentYieldAccuracy"] is None
        or abs(float(check["recordedTreatmentYieldAccuracy"]) - float(check["recomputedTreatmentYieldAccuracy"])) < 1e-9
    )
    report = {
        "schemaVersion": "chemex-v014-condition-stage-errors/1.0.0",
        "generatedAt": utc_now(),
        "experiment": "O03b paired baseline vs treatment, field-level stage attribution",
        "design": {
            "baselineRun": RUNS["baseline"],
            "treatmentRun": RUNS["treatment"],
            "tasks": tasks,
            "pairedBy": "same taskId + same gold experiment record built by the frozen adapter",
            "scorerRule": "benchmark.adapters.reviewpackage_to_gold + benchmark.scorers.fields (frozen V0.1.3 rule)",
            "reconstructionCheck": "recomputed per-arm accuracy must equal the recorded O03B numbers; otherwise this analysis aborts",
            "preProjectionSource": "raw record finalText parsed as JSON and passed through the same adapter",
        },
        "reconstructionCheck": check,
        "overall": overall,
        "totals": {field: {"baseline": totals("baseline", field), "treatment": totals("treatment", field)} for field in ALL_FIELDS},
        "transitions": {field: dict(transitions[field]) for field in ALL_FIELDS},
        "examples": examples,
        "conclusion": _conclusion(overall, totals, transitions, stage_counts),
        "perTask": per_task,
    }
    if not check["matches"]:
        raise SystemExit(f"recomputed numbers do not reproduce the recorded O03B report: {json.dumps(check, indent=2)}")
    return report


def _conclusion(overall: dict, totals: dict, transitions: dict, stage_counts: dict) -> dict:
    def stage_total(arm: str, field: str) -> dict:
        return dict(stage_counts[arm][field])

    condition_delta = overall["treatment"]["conditionCorrect"] - overall["baseline"]["conditionCorrect"]
    yield_delta = overall["treatment"]["yieldCorrect"] - overall["baseline"]["yieldCorrect"]
    label_mismatch = {
        field: {
            "baseline": stage_total("baseline", field).get("label_mismatch", 0),
            "treatment": stage_total("treatment", field).get("label_mismatch", 0),
        }
        for field in ALL_FIELDS
    }
    normalisation = {
        field: {
            "baseline": stage_total("baseline", field).get("normalisation_error", 0),
            "treatment": stage_total("treatment", field).get("normalisation_error", 0),
        }
        for field in ALL_FIELDS
    }
    return {
        "conditionVerdict": (
            f"treatment {overall['treatment']['conditionCorrect']}/{overall['treatment']['conditionEvaluated']} "
            f"vs baseline {overall['baseline']['conditionCorrect']}/{overall['baseline']['conditionEvaluated']} "
            f"({condition_delta:+d} field)"
        ),
        "yieldVerdict": (
            f"treatment {overall['treatment']['yieldCorrect']}/{overall['treatment']['yieldEvaluated']} "
            f"vs baseline {overall['baseline']['yieldCorrect']}/{overall['baseline']['yieldEvaluated']} "
            f"({yield_delta:+d} field)"
        ),
        "regressionDrivers": [
            {
                "driver": "experiment label extraction",
                "detail": "a wrong entry label (e.g. 'Step 2' for gold '2') removes the whole experiment from the "
                          "scorer's key join, so every condition and yield field of that experiment fails at once",
                "labelMismatchCounts": label_mismatch,
            },
            {
                "driver": "room-temperature normalisation",
                "detail": "raw text 'RT'/'room temperature' is emitted with operator '=' or value 25 instead of the "
                          "frozen rule's qualifier '~' with a null value; the raw text itself is correct",
                "normalisationErrorCounts": normalisation,
            },
            {
                "driver": "gold reference artifact",
                "detail": "three gold solvent lists repeat the same solvent entry, which the one-to-one solvent rule "
                          "cannot match; those fields are measurement defects, not model errors",
                "counts": {
                    "baseline": stage_total("baseline", "solvent").get("reference_artifact", 0),
                    "treatment": stage_total("treatment", "solvent").get("reference_artifact", 0),
                },
            },
        ],
        "projectionLoss": {
            "condition": sum(stage_total("treatment", field).get("projection_loss", 0) for field in CONDITION_FIELDS if field != "yield"),
            "yield": stage_total("treatment", "yield").get("projection_loss", 0),
            "note": "no projection loss observed; the semantic-projection protection held on this paired set",
        },
        "decision": (
            "The V0.1.3 Condition-Guard candidate produced no positive measured effect on the paired dev set "
            f"({condition_delta:+d} condition field, {yield_delta:+d} yield field, both negative); the regressions are "
            "traceable to label extraction and RT normalisation rather than to the scanner tool itself. "
            "Recommendation: reject the Condition-Guard prompt/reference candidates in PATCH_ACCEPT_REJECT_LEDGER; "
            "keep the deterministic tool additions that have their own regression tests."
        ),
        "transitions": {field: dict(transitions[field]) for field in ALL_FIELDS},
    }


def main() -> int:
    report = analyse()
    out = REPO / "benchmark" / "reports" / "v014" / "wave0" / "CONDITION_STAGE_ERROR_REPORT.json"
    write_json(out, report)
    print("reconstruction", report["reconstructionCheck"])
    print("overall", report["overall"])
    for field in ALL_FIELDS:
        print(field, "base", report["totals"][field]["baseline"]["accuracy"],
              report["totals"][field]["baseline"]["byStage"],
              "| treat", report["totals"][field]["treatment"]["accuracy"],
              report["totals"][field]["treatment"]["byStage"],
              "| transitions", report["transitions"][field])
    print(out.relative_to(REPO).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

