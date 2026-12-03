"""Check whether any benchmark arm actually read a reference-answer file during a live run.

A path mentioned in model reasoning is not access; a tool call whose resolved path is a gold file and
whose result carries reference content is. This script separates the two and lists the exact events.
"""
from __future__ import annotations

import json
import pathlib
import re

REPO = pathlib.Path(__file__).resolve().parents[2]
RUNS = REPO / "benchmark" / "runs"
OUT = REPO / "benchmark" / "reports" / "v013" / "independent" / "GOLD_ACCESS_AUDIT.json"
GOLD_PATTERNS = ("gold-seed.json", "chemu-v012/references", "chemu-v012/annotations", ".ann")
SUSPECT_FILES = re.compile(r"(gold-seed\.json|/references/[^\"']+\.json|/annotations/[^\"']+\.ann)")


def walk(node, path="$"):
    if isinstance(node, dict):
        yield path, node
        for key, value in node.items():
            yield from walk(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from walk(value, f"{path}[{index}]")


def inspect_run(run_id: str) -> dict:
    raw_dir = RUNS / run_id / "raw"
    if not raw_dir.is_dir():
        return {"runId": run_id, "found": False}
    accesses = []
    mentions = 0
    for path in sorted(raw_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        text = json.dumps(raw, ensure_ascii=False)
        mentions += len([m for m in re.finditer("gold-seed", text)])
        events = raw.get("events") or []
        for event_path, event in walk(events):
            name = str(event.get("tool") or event.get("name") or "")
            if name not in ("read", "glob", "grep", "pwsh", "bash", "write", "edit"):
                continue
            payload = json.dumps(event, ensure_ascii=False)
            match = SUSPECT_FILES.search(payload)
            if not match:
                continue
            result = json.dumps(event.get("result") or event.get("output") or "", ensure_ascii=False)
            reference_content = bool(re.search(r'"(conditions|productRows|annotationCounts|productName)"', result))
            accesses.append({
                "taskId": raw.get("taskId") or path.stem,
                "tool": name,
                "target": match.group(1),
                "eventPath": event_path,
                "referenceContentInResult": reference_content,
                "resultPreview": result[:300],
            })
    return {"runId": run_id, "found": True,
            "goldMentionsInRaw": mentions,
            "toolAccessToReferenceFiles": accesses,
            "actualReferenceRead": [row for row in accesses if row["referenceContentInResult"]]}


def main() -> int:
    run_ids = sorted(path.name for path in RUNS.glob("v0*") if (path / "run.json").is_file())
    rows = [inspect_run(run_id) for run_id in run_ids]
    contaminated = [row["runId"] for row in rows if row.get("actualReferenceRead")]
    document = {
        "schemaVersion": "chemex-v013-gold-access/1.0.0",
        "policy": "A mention of a gold path in model reasoning is not leakage. Leakage requires a tool call whose result contains reference-answer content.",
        "runs": rows,
        "runsWithActualReferenceRead": contaminated,
        "goldLeakageCount": len(contaminated),
        "note": "Gold files are readable from the repo working directory in the danger-full-access workaround; the isolation gap is recorded here rather than hidden.",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"runs": len(rows), "contaminated": contaminated,
                      "mentions": {row["runId"]: row.get("goldMentionsInRaw") for row in rows if row.get("goldMentionsInRaw")}}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
