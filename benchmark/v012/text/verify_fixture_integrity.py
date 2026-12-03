"""Verify every V0.1.2 ChEMU fixture text against the original ReactionSeek source bytes.

The fixture copy must be byte-identical to the source: the manifest declares the source sha256, so a
drifted copy means a model was shown text that does not match the recorded hash. Any mismatch is
reported with both hashes and whether the difference is whitespace-only, and (with --repair) the copy
is restored from the source bytes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
SOURCE = pathlib.Path(r"E:\Calculations\AI4S_ML_Studys\Phobol\_data\ReactionSeek-v1.0.1-nc-extracted\examples\ChEMU\test_data")
FIXTURE = REPO / "benchmark" / "fixtures" / "chemu-v012" / "source"
OUT = REPO / "benchmark" / "reports" / "v012" / "text" / "fixture-integrity.json"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repair", action="store_true")
    args = parser.parse_args()
    rows = []
    for path in sorted(FIXTURE.glob("*.txt")):
        source_id = path.stem.removeprefix("chemu-")
        source_path = SOURCE / f"{source_id}.txt"
        if not source_path.is_file():
            rows.append({"paperId": path.stem, "status": "source_missing", "sourceId": source_id})
            continue
        fixture_bytes = path.read_bytes()
        source_bytes = source_path.read_bytes()
        ok = fixture_bytes == source_bytes
        row = {
            "paperId": path.stem,
            "status": "ok" if ok else "mismatch",
            "fixtureSha256": hashlib.sha256(fixture_bytes).hexdigest(),
            "sourceSha256": hashlib.sha256(source_bytes).hexdigest(),
            "fixtureBytes": len(fixture_bytes),
            "sourceBytes": len(source_bytes),
        }
        if not ok:
            row["whitespaceOnly"] = fixture_bytes.strip() == source_bytes.strip()
            row["deltaBytes"] = len(fixture_bytes) - len(source_bytes)
            if args.repair:
                path.write_bytes(source_bytes)
                row["repaired"] = True
                row["repairedSha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
        rows.append(row)
    summary = {
        "checked": len(rows),
        "ok": sum(1 for row in rows if row["status"] == "ok"),
        "mismatched": [row for row in rows if row["status"] != "ok"],
        "repairApplied": bool(args.repair),
        "note": "A mismatch means the model was shown text whose bytes do not match the sha256 recorded in the TaskSpec manifest.",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"summary": summary, "rows": rows}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(summary, ensure_ascii=False, indent=1)[:2000])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
