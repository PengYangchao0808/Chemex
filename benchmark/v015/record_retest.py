"""Append the recursion-round-1 retest result and the accept/reject decision to the ledger."""
from __future__ import annotations

import json
from pathlib import Path

from benchmark.v015.common import append_jsonl, read_json, write_json

REPORTS = Path("benchmark/reports/v015")


def main() -> int:
    fig = read_json(REPORTS / "FIGURE_DEV.json")
    doc = read_json(REPORTS / "DOCUMENT_DEV.json")
    rec = read_json(REPORTS / "RECON_DEV.json")
    f = fig["runs"]
    d = doc["runs"]
    r = rec["runs"]
    rows = [
        {
            "round": 1,
            "step": "retest",
            "experiment": "figure-dev",
            "baseline": {
                "softF1": f["v014-baseline"]["chemEagleCompatible"]["soft"]["f1"],
                "hardF1": f["v014-baseline"]["chemEagleCompatible"]["hard"]["f1"],
            },
            "preFix": {"softF1": f["v015-opt-pre-fix"]["chemEagleCompatible"]["soft"]["f1"]},
            "postFix": {
                "softF1": f["v015-opt"]["chemEagleCompatible"]["soft"]["f1"],
                "hardF1": f["v015-opt"]["chemEagleCompatible"]["hard"]["f1"],
            },
            "pairedDeltaVsBaseline": fig["pairedComparisons"]["v015-opt-minus-v014-baseline"]["softF1"],
            "verdict": "improved vs pre-fix; +0.028 soft F1 vs baseline, 95% CI includes 0",
        },
        {
            "round": 1,
            "step": "retest",
            "experiment": "document-dev",
            "baseline": {
                "reaxysRecall": d["v014-baseline"]["reaxysReference"]["recall"],
                "precision": d["v014-baseline"]["reaxysReference"]["precision"],
                "evidenceSupport": d["v014-baseline"]["evidence"]["supportRate"],
            },
            "postFix": {
                "reaxysRecall": d["v015-opt"]["reaxysReference"]["recall"],
                "precision": d["v015-opt"]["reaxysReference"]["precision"],
                "evidenceSupport": d["v015-opt"]["evidence"]["supportRate"],
            },
            "verdict": "improved: recall +8.4pp, precision +3.3pp, evidence support stays 1.0",
        },
        {
            "round": 1,
            "step": "retest",
            "experiment": "reconstruction-dev",
            "baseline": {
                "productF1": r["v014-baseline"]["productMatch"]["f1"],
                "strictF1": r["v014-baseline"]["strictReactionMatch"]["f1"],
                "templateExact": r["v014-baseline"]["templateExactRate"],
                "toolStructureAccuracy": r["v014-baseline"]["toolStructures"]["accuracy"],
            },
            "postFix": {
                "productF1": r["v015-opt"]["productMatch"]["f1"],
                "strictF1": r["v015-opt"]["strictReactionMatch"]["f1"],
                "templateExact": r["v015-opt"]["templateExactRate"],
                "toolStructureAccuracy": r["v015-opt"]["toolStructures"]["accuracy"],
            },
            "pairedDelta": rec["pairedComparisons"]["v015-opt-minus-v014-baseline"],
            "verdict": "product F1 +0.013 (CI 0.000..0.0375); strict F1 and template exactness regressed, disclosed",
        },
        {
            "round": 1,
            "step": "decision",
            "decision": "ACCEPT",
            "scope": "corpus/document extraction and dense-figure accuracy gate",
            "evidence": "document recall +8.4pp; figure soft F1 recovered from -0.113 to +0.028; reconstruction product F1 +0.013",
            "caveat": "reconstruction strict F1 and template exactness dropped; the gate is accepted for extraction accuracy, not as a template improvement",
        },
    ]
    for row in rows:
        append_jsonl(REPORTS / "OPTIMIZATION_LEDGER.jsonl", row)
    fix = read_json(REPORTS / "FIX_ROUND1.json")
    fix["retest"] = {"figureDev": rows[0], "documentDev": rows[1], "reconstructionDev": rows[2]}
    fix["decision"] = rows[3]
    write_json(REPORTS / "FIX_ROUND1.json", fix)
    print("ledger rows appended:", len(rows))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
