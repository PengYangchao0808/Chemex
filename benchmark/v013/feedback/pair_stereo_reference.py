"""Pair the stereo-audit reference with the S00-S03 evaluation it encodes, then rebuild the ledger."""
import hashlib
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
LEDGER = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER.jsonl"
DELIVER = REPO / "benchmark" / "reports" / "v013" / "deliverables" / "PATCH_LEDGER.jsonl"

rows = [json.loads(line) for line in LEDGER.read_text(encoding="utf-8").splitlines() if line.strip()]
for row in rows:
    if row["path"] == "skills/chemdata/references/stereo-audit.md":
        row["pairedEvaluation"] = {
            "status": "measured",
            "ref": "benchmark/reports/v013/stereo/STEREO_ABLATION.json",
            "required": True,
            "reason": "the reference documents exactly the S02/S03 protocol (conflict trigger, two-model agreement gate, false-fix accounting) that the experiment implemented and measured",
        }
with LEDGER.open("w", encoding="utf-8", newline="\n") as handle:
    for row in rows:
        handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
DELIVER.parent.mkdir(parents=True, exist_ok=True)
DELIVER.write_bytes(LEDGER.read_bytes())
print("paired stereo reference; ledger sha", hashlib.sha256(LEDGER.read_bytes()).hexdigest()[:16])
