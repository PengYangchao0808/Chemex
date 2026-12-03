#!/usr/bin/env python3
"""Merge the four independent T5 vision-verification parts into ONE reference file.

Provenance is stated explicitly: four separate agents read the figures blind (no silver reference,
no arm answer), so the result is ``agent_verified_independent`` — NOT human Gold.  The T5 report
labels it accordingly everywhere it is used.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import read_json, utc_now, write_json  # noqa: E402

PARTS = REPO / "benchmark" / "reports" / "v014" / "t5" / "verified_parts"
OUT = REPO / "benchmark" / "reports" / "v014" / "t5" / "verified-reference.json"
T5_TASKS = REPO / "benchmark" / "v014" / "tasks" / "t5.json"
FIELDS = ("reactionCount", "exampleCount", "hasMarkush", "rGroupLabels", "conditionKeywords",
          "yieldValues", "stereoSigned", "notes")


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    task_payload = read_json(T5_TASKS)
    expected = {task["meta"]["figureId"]: task for task in task_payload["tasks"]}
    figures: dict[str, dict] = {}
    parts = []
    for part_path in sorted(PARTS.glob("part*.json")):
        part = read_json(part_path)
        part_id = part.get("part")
        for figure_id, payload in (part.get("figures") or {}).items():
            if figure_id not in expected:
                raise SystemExit(f"{part_path.name}: figure {figure_id} not in the frozen T5 task set")
            if figure_id in figures:
                raise SystemExit(f"figure {figure_id} verified twice")
            missing = [field for field in FIELDS if field not in payload]
            if missing:
                raise SystemExit(f"{part_path.name}: figure {figure_id} missing fields {missing}")
            figures[figure_id] = {
                **{field: payload[field] for field in FIELDS},
                "verifiedBy": f"independent vision pass part {part_id}",
                "humanVerified": False,
            }
        parts.append({"part": part_id, "file": part_path.relative_to(REPO).as_posix(), "sha256": sha256(part_path),
                      "figures": sorted((part.get("figures") or {}).keys()),
                      "verifier": part.get("verifier")})
    missing_figures = sorted(set(expected) - set(figures))
    if missing_figures:
        raise SystemExit(f"unverified figures: {missing_figures}")

    # Cross-check the independent reading against the silver selection flags (disagreements are
    # reported, not overwritten).
    disagreements = []
    for figure_id, payload in figures.items():
        task = expected[figure_id]
        silver_markush = bool(task["meta"].get("markush"))
        if bool(payload["hasMarkush"]) != silver_markush:
            disagreements.append(
                {
                    "figureId": figure_id,
                    "field": "hasMarkush",
                    "silverFlag": silver_markush,
                    "independentReading": bool(payload["hasMarkush"]),
                }
            )
        silver_reactions = task["meta"].get("reactionCount")
        if isinstance(silver_reactions, int) and silver_reactions != payload["reactionCount"]:
            disagreements.append(
                {
                    "figureId": figure_id,
                    "field": "reactionCount",
                    "silverValue": silver_reactions,
                    "independentReading": payload["reactionCount"],
                    "note": "definition differs: silver counts extracted reaction instances, the verification counts distinct drawn arrows",
                }
            )
    report = {
        "schemaVersion": "chemex-v014-t5-verified-reference/1.0.0",
        "generatedAt": utc_now(),
        "provenance": {
            "method": "four independent vision passes, each in a separate agent session, reading only the figure images",
            "independence": "no silver machine reference, no gold file and no arm answer was available to the verifiers",
            "humanVerified": False,
            "claim": "agent_verified_independent — reported with a non-human caveat; never called human Gold",
            "file": OUT.relative_to(REPO).as_posix(),
        },
        "parts": parts,
        "figures": figures,
        "crossCheckAgainstSilver": {
            "disagreements": disagreements,
            "count": len(disagreements),
        },
        "fieldDefinitions": {
            "reactionCount": "distinct reaction arrows/transformations drawn in the figure",
            "exampleCount": "enumerated final example products that carry a printed label",
            "hasMarkush": "figure uses variable R-groups / generic scope",
            "rGroupLabels": "printed R-group labels",
            "conditionKeywords": "readable reagent/solvent/catalyst/temperature words printed in the figure",
            "yieldValues": "printed yield percentages, verbatim",
            "stereoSigned": "figure prints stereochemistry (wedge/hash, R/S, E/Z, racemic, dr/ee)",
        },
    }
    write_json(OUT, report)
    print(json.dumps({"figures": len(figures), "parts": [p["part"] for p in parts],
                      "disagreements": len(disagreements)}, indent=2))
    print(OUT.relative_to(REPO).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
