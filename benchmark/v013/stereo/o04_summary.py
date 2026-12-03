"""Aggregate the S00-S03 stereo ablation into the O04 metrics the release scorecard consumes."""
from __future__ import annotations

import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
ABLATION = REPO / "benchmark" / "reports" / "v013" / "stereo" / "STEREO_ABLATION.json"


def main() -> int:
    doc = json.loads(ABLATION.read_text(encoding="utf-8"))
    stages = doc.get("stages") or {}
    rows = {}
    for split in ("dev", "holdout"):
        data = stages.get(split) or {}
        s00 = data.get("S00") or {}
        s03 = data.get("S03") or {}
        rows[split] = {"S00": s00, "S03": s03}
    dev, hold = rows["dev"], rows["holdout"]
    dev_parse = (dev["S00"] or {}).get("goldParseable") or 0
    hold_parse = (hold["S00"] or {}).get("goldParseable") or 0
    total_parse = dev_parse + hold_parse
    s00_stereo = ((dev["S00"] or {}).get("stereoMatched") or 0) + ((hold["S00"] or {}).get("stereoMatched") or 0)
    s03_stereo = ((dev["S03"] or {}).get("stereoMatched") or 0) + ((hold["S03"] or {}).get("stereoMatched") or 0)
    s00_conn = ((dev["S00"] or {}).get("connectivityMatched") or 0) + ((hold["S00"] or {}).get("connectivityMatched") or 0)
    s03_conn = ((dev["S03"] or {}).get("connectivityMatched") or 0) + ((hold["S03"] or {}).get("connectivityMatched") or 0)
    invalid = (dev["S03"] or {}).get("invalidSmiles", 0) + (hold["S03"] or {}).get("invalidSmiles", 0)
    total_samples = ((dev["S00"] or {}).get("samples") or 0) + ((hold["S00"] or {}).get("samples") or 0)
    document = {
        "schemaVersion": "chemex-v013-stereo-o04/1.0.0",
        "experiment": "O04 / S00-S03",
        "status": "measured",
        "design": {
            "dev": {"samples": (dev["S00"] or {}).get("samples"), "goldParseable": dev_parse},
            "holdout": {"samples": (hold["S00"] or {}).get("samples"), "goldParseable": hold_parse},
            "ruleFreeze": "S02/S03 rules were defined on dev and applied once to holdout",
        },
        "o04Metrics": {
            "connectivityExactMatch": (s03_conn / total_parse) if total_parse else None,
            "stereoAwareExactMatch": (s03_stereo / total_parse) if total_parse else None,
            "invalidSmilesRate": (invalid / total_samples) if total_samples else None,
            "baselineConnectivityExactMatch": (s00_conn / total_parse) if total_parse else None,
            "baselineStereoAwareExactMatch": (s00_stereo / total_parse) if total_parse else None,
            "stereoDelta": ((s03_stereo - s00_stereo) / total_parse) if total_parse else None,
            "stereoFixed": s03_stereo - s00_stereo,
            "devStereoDelta": ((dev["S03"] or {}).get("stereoAwareExactMatch") or 0) - ((dev["S00"] or {}).get("stereoAwareExactMatch") or 0),
            "holdoutStereoDelta": ((hold["S03"] or {}).get("stereoAwareExactMatch") or 0) - ((hold["S00"] or {}).get("stereoAwareExactMatch") or 0),
        },
        "details": rows,
    }
    (ABLATION.parent / "O04_SUMMARY.json").write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(document["o04Metrics"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
