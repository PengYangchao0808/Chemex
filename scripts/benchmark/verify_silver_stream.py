"""Verify the RxnMiner silver corpus is reachable by *streaming* — download nothing, record the facts.

The brief requires streaming access to the silver corpus, not a 5.2 GB download. This script asks the
HuggingFace datasets-server for a single row and records only metadata (dataset id, split, row keys, the
size of the `extraction` payload, and the observed row count) so the registry can assert "streaming
works" with evidence instead of a claim. No row content is written.

    python scripts/benchmark/verify_silver_stream.py

Exit codes: 0 reachable (report written with ok=true), 1 unreachable (report written with ok=false and
the verbatim error). The report is what `benchmark/datasets/registry.py` consumes, so the registry
status always matches the last measured check.
"""

from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "benchmark" / "reports" / "silver-stream-check.json"

ENDPOINT = (
    "https://datasets-server.huggingface.co/rows"
    "?dataset=UniParser%2FRxnMiner-Dataset&config=default&split=train&offset=0&length=1"
)


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def main() -> int:
    record = {
        "schemaVersion": "silver-stream-check/0.1.0",
        "checkedAt": utc_now(),
        "endpoint": ENDPOINT,
        "dataset": "UniParser/RxnMiner-Dataset",
        "config": "default",
        "split": "train",
        "ok": False,
        "rowsReturned": 0,
        "rowKeys": [],
        "extractionField": {"present": False, "type": None, "characters": None, "topLevelKeys": []},
        "error": None,
        "note": "Metadata only: no row content is written to disk. Streaming is the intended access mode because the full corpus is ~5.2 GB.",
    }
    try:
        request = urllib.request.Request(ENDPOINT, headers={"User-Agent": "chemex-benchmark/0.1.1"})
        with urllib.request.urlopen(request, timeout=90) as response:
            payload = json.loads(response.read().decode("utf-8"))
        rows = payload.get("rows") or []
        record["rowsReturned"] = len(rows)
        if rows:
            row = rows[0].get("row") or {}
            record["rowKeys"] = sorted(row)
            extraction = row.get("extraction")
            if isinstance(extraction, str):
                try:
                    parsed = json.loads(extraction)
                except json.JSONDecodeError:
                    parsed = None
                record["extractionField"] = {
                    "present": True,
                    "type": "json-string",
                    "characters": len(extraction),
                    "topLevelKeys": sorted(parsed) if isinstance(parsed, dict) else [],
                }
            elif extraction is not None:
                record["extractionField"] = {
                    "present": True,
                    "type": type(extraction).__name__,
                    "characters": None,
                    "topLevelKeys": sorted(extraction) if isinstance(extraction, dict) else [],
                }
        record["ok"] = bool(rows)
        if not rows:
            record["error"] = "HTTP 200 but the endpoint returned zero rows"
    except (urllib.error.URLError, urllib.error.HTTPError, OSError, json.JSONDecodeError) as exc:
        record["error"] = f"{type(exc).__name__}: {exc}"[:600]

    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(record, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({key: record[key] for key in ("ok", "rowsReturned", "rowKeys", "extractionField", "error")}, ensure_ascii=False, indent=2))
    print(f"report: {OUT.relative_to(REPO).as_posix()}")
    return 0 if record["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
