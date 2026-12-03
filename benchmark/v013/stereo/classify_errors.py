"""Classify the V0.1.2 stereo errors with stereo-diff on the real recorded predictions.

For every sample whose connectivity matched but stereo did not, compute the atom-mapped stereo
difference and assign one taxonomy label. Gold is used for scoring/classification only.
"""
from __future__ import annotations

import json
import pathlib
import sys
from collections import Counter

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "skills" / "chemdata" / "scripts"))
import chemistry  # noqa: E402

RUN = REPO / "benchmark" / "runs" / "v012-molecule-vision-200"
OUT = REPO / "benchmark" / "reports" / "v013" / "stereo" / "STEREO_ERROR_REPORT.json"

LABELS = (
    "STEREO_MISSING", "STEREO_INVERTED", "EZ_MISSING", "EZ_INVERTED",
    "STEREO_OVERASSIGNED", "RELATIVE_ABSOLUTE", "STEREO_CONVERSION_LOSS", "GOLD_AMBIGUOUS",
)


def audit(smiles: str) -> dict:
    try:
        return chemistry.stereo_audit(smiles)
    except Exception as exc:  # noqa: BLE001
        return {"canonicalSmiles": None, "error": f"{type(exc).__name__}: {exc}"}


def count(report: dict) -> dict:
    return {
        "assignedTetrahedral": int((report.get("tetrahedral") or {}).get("assigned") or 0),
        "unassignedTetrahedral": int((report.get("tetrahedral") or {}).get("unassigned") or 0),
        "assignedDoubleBonds": int((report.get("doubleBonds") or {}).get("assigned") or 0),
        "unassignedDoubleBonds": int((report.get("doubleBonds") or {}).get("unassigned") or 0),
    }


def classify(gold_report: dict, pred_report: dict, diff: dict | None) -> str:
    gold_counts, pred_counts = count(gold_report), count(pred_report)
    if gold_counts["assignedTetrahedral"] and not pred_counts["assignedTetrahedral"] and not gold_counts["assignedDoubleBonds"]:
        return "STEREO_MISSING"
    if gold_counts["assignedDoubleBonds"] and not pred_counts["assignedDoubleBonds"] and not gold_counts["assignedTetrahedral"]:
        return "EZ_MISSING"
    if gold_counts["assignedTetrahedral"] == pred_counts["assignedTetrahedral"] and gold_counts["assignedDoubleBonds"] == pred_counts["assignedDoubleBonds"]:
        types = {item.get("type") for item in (diff or {}).get("differences") or []}
        if types == {"doubleBond"}:
            return "EZ_INVERTED"
        if types == {"tetrahedral"}:
            return "STEREO_INVERTED"
        return "STEREO_INVERTED"
    if pred_counts["assignedTetrahedral"] > gold_counts["assignedTetrahedral"] or pred_counts["assignedDoubleBonds"] > gold_counts["assignedDoubleBonds"]:
        return "STEREO_OVERASSIGNED"
    if pred_counts["unassignedTetrahedral"] or pred_counts["unassignedDoubleBonds"]:
        return "STEREO_MISSING"
    if not gold_counts["assignedTetrahedral"] and gold_counts["unassignedTetrahedral"]:
        return "GOLD_AMBIGUOUS"
    return "STEREO_CONVERSION_LOSS"


def main() -> int:
    rows = [json.loads(line) for line in (RUN / "samples.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    cases = []
    for row in rows:
        if not (row.get("connectivityExactMatch") and not row.get("stereoAwareExactMatch")):
            continue
        gold = row.get("goldSmiles") or ""
        pred = row.get("predictedSmiles") or ""
        gold_report, pred_report = audit(gold), audit(pred)
        try:
            diff = chemistry.stereo_diff(pred, gold)
        except Exception:  # noqa: BLE001
            diff = None
        label = classify(gold_report, pred_report, diff)
        cases.append({
            "sampleId": row["sampleId"], "config": row["config"],
            "goldSmiles": gold, "predictedSmiles": pred,
            "label": label,
            "goldCounts": count(gold_report), "predictedCounts": count(pred_report),
            "differences": (diff or {}).get("differences"),
            "sameConnectivity": (diff or {}).get("sameConnectivity"),
        })
    counts = Counter(case["label"] for case in cases)
    total = len(rows)
    connectivity_matched = sum(1 for row in rows if row.get("connectivityExactMatch"))
    stereo_matched = sum(1 for row in rows if row.get("stereoAwareExactMatch"))
    gold_unparseable = sum(1 for row in rows if not audit(row.get("goldSmiles") or "").get("canonicalSmiles"))
    document = {
        "schemaVersion": "chemex-v013-stereo-error-report/1.0.0",
        "generatedBy": "benchmark/v013/stereo/classify_errors.py",
        "source": "benchmark/runs/v012-molecule-vision-200/samples.jsonl",
        "taxonomy": list(LABELS),
        "counts": {"connectivityCorrectStereoWrong": len(cases), **dict(sorted(counts.items()))},
        "denominators": {
            "attempted": total,
            "goldParseable": total - gold_unparseable,
            "goldUnparseable": gold_unparseable,
            "connectivityMatched": connectivity_matched,
            "stereoMatched": stereo_matched,
            "connectivityEndToEnd": connectivity_matched / total,
            "stereoEndToEnd": stereo_matched / total,
            "connectivityScoreableOnly": connectivity_matched / (total - gold_unparseable),
            "stereoScoreableOnly": stereo_matched / (total - gold_unparseable),
        },
        "cases": cases,
        "interpretation": {
            "stereoGap": stereo_matched - connectivity_matched,
            "note": "A gap of -22 means 22 molecules had the right connectivity and the wrong stereochemistry; the label distribution says whether the failure is absence (missing) or inversion.",
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"cases": len(cases), "counts": dict(sorted(counts.items())), "denominators": document["denominators"]}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
