"""Diagnose the 2-instance product-match discrepancy between the scorer and the independent audit."""
from __future__ import annotations

import json

from benchmark.v015.common import REPO, read_json
from benchmark.v016 import audit_v016 as A
from benchmark.v016 import score_strict as S

RUNS = REPO / "benchmark" / "runs"
DATA = REPO / "_data" / "v015"


def main() -> int:
    tasks = read_json(REPO / "benchmark" / "datasets" / "v016" / "doc_blind_subset.json")["tasks"]
    reference = read_json(DATA / "derived" / "GT_DOCUMENT.json")["papers"]
    for run_id in ("v016-doc-blind-E00", "v016-doc-blind-E04"):
        score_pred = 0
        audit_pred = 0
        examples = []
        for task in tasks:
            paper = task["meta"]["paper"]
            raw = read_json(RUNS / run_id / "raw" / f"{task['taskId']}.json")
            answer = raw.get("answer") or {}
            gold_rows = S._gold_rows("document", paper, reference)
            scorer_preds = []
            for reaction in answer.get("reactions") or []:
                key = S._side_key(reaction.get("products"), stereo=True)
                scorer_preds.append(key)
            audit_preds = []
            for reaction in answer.get("reactions") or []:
                key = A._audit_side(reaction.get("products"), stereo=True)
                audit_preds.append(key)
            for index, (a_key, b_key) in enumerate(zip(scorer_preds, audit_preds)):
                if (a_key is None) != (b_key is None):
                    examples.append(
                        {
                            "task": task["taskId"],
                            "index": index,
                            "scorerKey": a_key,
                            "auditKey": b_key,
                            "products": (answer.get("reactions") or [])[index].get("products"),
                        }
                    )
        print(run_id, "key disagreements:", len(examples))
        for item in examples[:4]:
            print(json.dumps(item, indent=1)[:900])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
