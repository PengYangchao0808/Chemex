"""Verify arm isolation from recorded run events: which skills/tools actually fired.

Reads benchmark/runs/<runId>/raw/*.json (verbatim run events) and reports, per run, the observed
skill loads and tool calls. Used as runtime evidence for B01/B02/B02-S/B02-T ablations; a config
label alone is never accepted.
"""
from __future__ import annotations

import argparse
import collections
import json
import pathlib
import sys


def events_of(raw: dict) -> list[dict]:
    for key in ("events", "trajectory"):
        value = raw.get(key)
        if isinstance(value, list):
            return [item for item in value if isinstance(item, dict)]
    return []


def walk(node, skills: set, tools: set) -> None:
    if isinstance(node, dict):
        kind = str(node.get("type") or node.get("kind") or "").lower()
        name = node.get("name") or node.get("tool") or node.get("skill")
        if kind == "skill" and isinstance(name, str):
            skills.add(name)
        if kind in ("tool", "tool_call", "tool_use") and isinstance(name, str):
            tools.add(name)
        for key in ("result", "content"):
            text = node.get(key)
            if isinstance(text, str):
                if "<skill_content name=" in text:
                    marker = '<skill_content name="'
                    start = text.find(marker)
                    name_start = start + len(marker)
                    end = text.find('"', name_start)
                    if start != -1 and end != -1:
                        skills.add(text[name_start:end])
                for candidate in ("chemdata_normalize", "chemdata_chem", "chemdata_document", "chemdata_rgroup",
                                  "chemdata_render", "chemdata_ocsr", "chemdata_task", "chemdata_import",
                                  "chemdata_export", "chemdata_review"):
                    if f'"{candidate}"' in text or f"name=\"{candidate}\"" in text:
                        tools.add(candidate)
        for value in node.values():
            if isinstance(value, (dict, list)):
                walk(value, skills, tools)
    elif isinstance(node, list):
        for item in node:
            walk(item, skills, tools)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", required=True)
    parser.add_argument("--out")
    args = parser.parse_args()
    run_dir = pathlib.Path(args.run)
    raw_dir = run_dir / "raw"
    rows = []
    aggregate = collections.Counter()
    for path in sorted(raw_dir.glob("*.json")):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            continue
        skills: set[str] = set()
        tools: set[str] = set()
        for event in events_of(raw):
            walk(event, skills, tools)
        chemdata = sorted(name for name in tools if name.startswith("chemdata_"))
        row = {
            "taskId": raw.get("taskId") or path.stem,
            "modelCalled": bool(raw.get("events") or raw.get("raw")),
            "skills": sorted(skills),
            "toolNames": sorted(tools),
            "chemdataToolCalls": chemdata,
            "chemdataSkillLoaded": "chemdata" in skills,
            "reviewPackage": raw.get("reviewPackage") is not None,
        }
        rows.append(row)
        for skill in row["skills"]:
            aggregate[f"skill:{skill}"] += 1
        for tool in row["toolNames"]:
            aggregate[f"tool:{tool}"] += 1
    result = {
        "runId": run_dir.name,
        "tasks": len(rows),
        "tasksWithChemdataSkill": sum(1 for row in rows if row["chemdataSkillLoaded"]),
        "tasksWithChemdataToolCalls": sum(1 for row in rows if row["chemdataToolCalls"]),
        "aggregate": dict(sorted(aggregate.items())),
        "rows": rows,
    }
    if args.out:
        out_path = pathlib.Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({key: result[key] for key in result if key != "rows"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
