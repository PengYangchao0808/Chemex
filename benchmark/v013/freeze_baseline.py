"""Freeze the V0.1.2 baseline that V0.1.3 optimization is measured against.

Hashes every file that can change agent behaviour or scoring, plus the reference data versions, and
writes benchmark/reports/v013/baseline/freeze.json. Optimization runs record this hash so a paired
comparison can prove both arms started from the same frozen inputs.
"""
from __future__ import annotations

import hashlib
import json
import pathlib
import sys

REPO = pathlib.Path(__file__).resolve().parents[2]
OUT = REPO / "benchmark" / "reports" / "v013" / "baseline" / "freeze.json"

GROUPS = {
    "skill": ["skills/chemdata/SKILL.md"],
    "skillReferences": sorted(str(p.relative_to(REPO)).replace("\\", "/")
                              for p in (REPO / "skills" / "chemdata" / "references").glob("*.md")),
    "skillLessons": sorted(str(p.relative_to(REPO)).replace("\\", "/")
                           for p in (REPO / "skills" / "chemdata" / "lessons").glob("*.md")),
    "tools": sorted(str(p.relative_to(REPO)).replace("\\", "/")
                    for p in (REPO / "skills" / "chemdata" / "scripts").glob("*.py")),
    "harness": [
        "benchmark/runners.py", "benchmark/run.py", "benchmark/score.py", "benchmark/contract_repair.py",
        "benchmark/preflight.py", "benchmark/scorers/fields.py", "benchmark/scorers/reaction_f1.py",
        "benchmark/scorers/run_health.py", "benchmark/adapters/reviewpackage_to_gold.py",
        "benchmark/adapters/chemdata_to_official.py",
    ],
    "configs": sorted(str(p.relative_to(REPO)).replace("\\", "/")
                      for p in (REPO / "benchmark" / "configs" / "v012").rglob("*.json")),
    "manifests": sorted(str(p.relative_to(REPO)).replace("\\", "/")
                        for p in (REPO / "benchmark" / "manifests" / "v012").rglob("*.json")),
    "references": [
        "benchmark/fixtures/chemu-v012/gold-seed.json",
        "benchmark/fixtures/chemu-v012/split.json",
        "benchmark/fixtures/chemu-v012/legend.json",
    ],
}


def digest(path: pathlib.Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    document = {"schemaVersion": "chemex-v013-freeze/1.0.0", "groups": {}, "missing": [], "aggregate": {}}
    for group, paths in GROUPS.items():
        rows = {}
        for rel in paths:
            path = REPO / rel
            if not path.is_file():
                document["missing"].append(rel)
                continue
            rows[rel] = digest(path)
        document["groups"][group] = rows
    canonical = json.dumps(document["groups"], sort_keys=True, separators=(",", ":"))
    document["aggregate"] = {
        "sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "files": sum(len(rows) for rows in document["groups"].values()),
    }
    document["frozenFrom"] = "V0.1.2 deliverables + benchmark/runs/v012-*"
    document["baselineRuns"] = {
        "B00-dev20": "benchmark/runs/v012-B00-dev20",
        "B00-C-dev20": "benchmark/runs/v012-B00C-dev20",
        "B01-dfa-dev20": "benchmark/runs/v012-B01-dfa-dev20",
        "B02-dfa-dev20": "benchmark/runs/v012-B02-dfa-dev20",
        "B00-holdout100": "benchmark/runs/v012-B00-holdout100",
        "T3-vision-200": "benchmark/runs/v012-molecule-vision-200",
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"files": document["aggregate"]["files"], "aggregate": document["aggregate"]["sha256"],
                      "missing": document["missing"]}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
