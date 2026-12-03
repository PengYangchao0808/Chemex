"""Record how the upgraded O03b arm actually used the newly registered tool commands.

Counts real tool-call events (not skill-text mentions) so the claim "the agent could use scan-text"
is backed by observed calls.
"""
from __future__ import annotations

import collections
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
RAW = REPO / "benchmark" / "runs" / "v013-O03b-B02-dev12" / "raw"
OUT = REPO / "benchmark" / "reports" / "v013" / "condition" / "O03B_TOOL_ADOPTION.json"


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            if isinstance(value, (dict, list)):
                yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            if isinstance(item, (dict, list)):
                yield from walk(item)


def main() -> int:
    calls = collections.Counter()
    commands = collections.Counter()
    tasks_with_scan = 0
    tasks_with_batch = 0
    per_task = {}
    for path in sorted(RAW.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        task_scan = task_batch = 0
        for event in walk(raw.get("events") or []):
            kind = str(event.get("type") or event.get("kind") or "").lower()
            name = str(event.get("name") or event.get("tool") or "")
            if kind not in ("tool", "tool_call", "tool_use") or not name.startswith("chemdata_"):
                continue
            calls[name] += 1
            payload = json.dumps(event, ensure_ascii=False)
            if "scan-text" in payload:
                commands["scan-text"] += 1
                task_scan += 1
            if '"command": "batch"' in payload or '"command":"batch"' in payload:
                commands["batch"] += 1
                task_batch += 1
            for command in ("temperature", "time", "yield", "pressure", "concentration", "equivalents", "amount",
                            "stereo-audit", "stereo-diff"):
                if f'"command": "{command}"' in payload or f'"command":"{command}"' in payload:
                    commands[command] += 1
        tasks_with_scan += int(task_scan > 0)
        tasks_with_batch += int(task_batch > 0)
        per_task[path.stem] = {"scanTextCalls": task_scan, "batchCalls": task_batch}
    document = {
        "schemaVersion": "chemex-v013-tool-adoption/1.0.0",
        "runId": "v013-O03b-B02-dev12",
        "arm": "B02 ChemEx skill + fixed tools, after registering scan-text/batch/stereo-audit/stereo-diff in src/tools.js",
        "observedToolCalls": dict(sorted(calls.items())),
        "observedCommandCalls": dict(sorted(commands.items())),
        "tasks": len(per_task),
        "tasksThatCalledScanText": tasks_with_scan,
        "tasksThatCalledBatch": tasks_with_batch,
        "perTask": per_task,
        "note": "Counts come from recorded tool-call events; skill text mentions are excluded. Adoption is real but partial, which is why the O03 accuracy change is small.",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: document[key] for key in ("observedToolCalls", "observedCommandCalls", "tasksThatCalledScanText", "tasksThatCalledBatch")}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
