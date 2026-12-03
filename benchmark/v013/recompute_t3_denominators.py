"""Lead-side recomputation of T3 end-to-end accuracy from the recorded V0.1.2 predictions.

Separates three denominators that V0.1.2's headline conflated:
  all 200 attempted images            -> end-to-end accuracy
  images whose reference SMILES parses -> scoreable accuracy (V0.1.2 headline)
  images with a transport/empty failure -> task failures, not chemistry errors
"""
from __future__ import annotations

import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
RUN = REPO / "benchmark" / "runs" / "v012-molecule-vision-200"
OUT = REPO / "benchmark" / "reports" / "v013" / "stereo" / "lead_t3_denominators.json"


def main() -> int:
    rows = [json.loads(line) for line in (RUN / "samples.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    total = len(rows)
    gold_parseable = [row for row in rows if row["gold"]["valid"]]
    transport_failed = [row for row in rows if row.get("httpStatus") != 200 or not row.get("predictedSmiles")]
    not_scoreable_gold = [row for row in rows if not row["gold"]["valid"]]
    connectivity = [row for row in rows if row["connectivityExactMatch"]]
    stereo = [row for row in rows if row["stereoAwareExactMatch"]]
    document = {
        "schemaVersion": "chemex-v013-t3-denominators/1.0.0",
        "source": "benchmark/runs/v012-molecule-vision-200/samples.jsonl",
        "attempted": total,
        "endToEnd": {
            "denominator": total,
            "connectivityMatched": len(connectivity),
            "connectivityExactMatch": len(connectivity) / total if total else None,
            "stereoMatched": len(stereo),
            "stereoAwareExactMatch": len(stereo) / total if total else None,
            "note": "Every attempted image counts; reference-unparseable images are failures here, which is the strictest end-to-end reading.",
        },
        "scoreableOnly": {
            "denominator": len(gold_parseable),
            "connectivityMatched": len([row for row in gold_parseable if row["connectivityExactMatch"]]),
            "stereoMatched": len([row for row in gold_parseable if row["stereoAwareExactMatch"]]),
            "note": "This is the V0.1.2 headline denominator (gold SMILES parseable by RDKit).",
        },
        "taskFailures": {
            "transportOrEmpty": len(transport_failed),
            "ids": [row["sampleId"] for row in transport_failed],
        },
        "notScoreable": {
            "goldUnparseable": len(not_scoreable_gold),
            "ids": [row["sampleId"] for row in not_scoreable_gold],
            "reason": "reference SMILES contains R-group/Markush labels RDKit cannot parse",
        },
        "recommendation": "Report end-to-end, scoreable-only and task-failure columns together; never present the scoreable-only number as end-to-end.",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: document[key] for key in ("attempted", "endToEnd", "scoreableOnly", "taskFailures", "notScoreable")}, ensure_ascii=False, indent=1)[:1800])
    return 0


if __name__ == "__main__":
    sys.exit(main())
