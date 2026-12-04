"""Extract real token usage for every V0.1.5 agent run from the DSH session store.

Each headless task writes a compressed session file under ``~/.dsh/sessions/<workspace>/session-<id>/
session.v4.jsonl.zstd``; every ``assistant/message`` record carries the provider's usage object
(``inputTokens``/``outputTokens``/``cacheReadTokens``).  This module sums those per task so the
report can state measured token cost instead of a proxy.

If the session store or the optional ``zstandard`` package is unavailable, the command reports
``available: false`` — it never estimates tokens.

Usage::

    python -X utf8 -m benchmark.v015.cost            # all v015 runs
    python -X utf8 -m benchmark.v015.cost --run v015-fig-dev-B02-baseline
"""
from __future__ import annotations

import argparse
import glob
import json
from pathlib import Path

from benchmark.v015.common import REPO, read_json, utc_now, write_json

RUNS = REPO / "benchmark" / "runs"
OUT = REPO / "benchmark" / "reports" / "v015" / "COST.json"


def _session_index() -> dict[str, Path]:
    """sessionId -> session jsonl path (built once; the store is small on this machine)."""
    root = Path.home() / ".dsh" / "sessions"
    index = {}
    for path in glob.glob(str(root / "**" / "session.v4.jsonl.zstd"), recursive=True):
        # .../session-<uuid>/session.v4.jsonl.zstd
        name = Path(path).parent.name
        if name.startswith("session-"):
            index[name[len("session-"):]] = Path(path)
    return index


def _read_session(path: Path) -> list[dict]:
    try:
        import zstandard  # noqa: PLC0415
    except ImportError:
        return []
    with path.open("rb") as handle:
        reader = zstandard.ZstdDecompressor().stream_reader(handle)
        text = reader.readall().decode("utf-8", "replace")
    records = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            records.append(json.loads(line))
        except Exception:  # noqa: BLE001
            continue
    return records


def usage_for(session_id: str, index: dict[str, Path]) -> dict:
    path = index.get(session_id) or index.get(session_id.replace("session-", "", 1))
    if not path:
        return {"available": False, "reason": "session file not found"}
    records = _read_session(path)
    if not records:
        return {"available": False, "reason": "session store unreadable (zstandard missing?)"}
    totals = {"inputTokens": 0, "outputTokens": 0, "cacheReadTokens": 0, "totalTokens": 0, "messages": 0}
    for record in records:
        if record.get("type") != "assistant/message":
            continue
        usage = (record.get("data") or {}).get("usage") or {}
        if not isinstance(usage, dict):
            continue
        for key in ("inputTokens", "outputTokens", "cacheReadTokens", "totalTokens"):
            value = usage.get(key)
            if isinstance(value, (int, float)):
                totals[key] += int(value)
        totals["messages"] += 1
    totals["available"] = totals["messages"] > 0
    return totals


def run_costs(run_id: str, index: dict[str, Path]) -> dict:
    run_dir = RUNS / run_id
    raw_dir = run_dir / "raw"
    if not raw_dir.is_dir():
        return {"runId": run_id, "available": False, "reason": "no raw directory"}
    per_task = {}
    for path in sorted(raw_dir.glob("*.json")):
        record = read_json(path)
        session_id = record.get("sessionId")
        tokens = usage_for(session_id, index) if session_id else {"available": False, "reason": "no session id"}
        per_task[record.get("taskId") or path.stem] = {
            "track": record.get("track"),
            "status": record.get("status"),
            "wallTimeSeconds": record.get("wallTimeSeconds"),
            "toolCallCount": record.get("toolCallCount"),
            "sessionId": session_id,
            **tokens,
        }
    usable = [row for row in per_task.values() if row.get("available")]
    total_tokens = sum(row.get("totalTokens") or 0 for row in usable)
    summary = read_json(run_dir / "run.json") if (run_dir / "run.json").is_file() else {}
    return {
        "runId": run_id,
        "arm": summary.get("arm"),
        "phase": summary.get("phase"),
        "toolsetFingerprint": summary.get("toolsetFingerprint"),
        "tasks": len(per_task),
        "tasksWithUsage": len(usable),
        "totalTokens": total_tokens,
        "meanTokensPerTask": round(total_tokens / len(usable), 1) if usable else None,
        "totalOutputTokens": sum(row.get("outputTokens") or 0 for row in usable),
        "totalCacheReadTokens": sum(row.get("cacheReadTokens") or 0 for row in usable),
        "totalWallTimeSeconds": sum(float(row.get("wallTimeSeconds") or 0) for row in usable),
        "totalToolCalls": sum(int(row.get("toolCallCount") or 0) for row in usable),
        "available": bool(usable),
        "perTask": per_task,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="append", default=None)
    parser.add_argument("--out", default=str(OUT))
    args = parser.parse_args(argv)

    index = _session_index()
    run_ids = args.run or sorted(path.name for path in RUNS.glob("v015-*") if (path / "raw").is_dir())
    report = {
        "schema": "chemex.v015.cost/1",
        "generatedAt": utc_now(),
        "source": "DSH session store assistant/message usage objects (measured provider tokens)",
        "sessionIndexSize": len(index),
        "runs": {},
    }
    for run_id in run_ids:
        block = run_costs(run_id, index)
        report["runs"][run_id] = block
        print(f"{run_id:36s} tasks={block['tasks']:2d} usage={block['tasksWithUsage']:2d} "
              f"tokens={block.get('totalTokens')} mean={block.get('meanTokensPerTask')} "
              f"wall={block.get('totalWallTimeSeconds')}")
    out = Path(args.out)
    write_json(out, report)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
