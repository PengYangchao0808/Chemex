"""V0.1.3 B02-S / B02-T isolation verdict from the runtime gating audit.

The gating plugin records what the agent actually saw when it was created: the tool definitions and the
skill list. That is stronger evidence than a config label. `profileEnv` is not used as a criterion
because the headless child inherits DSH_PROFILE=desktop from the launching shell, and the headless
profile here also exposes agent-team tools, so neither field distinguishes the arms.
"""
from __future__ import annotations

import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
RUNTIME = REPO / "benchmark" / "reports" / "v013" / "runtime"
AUTONOMOUS = REPO / "benchmark" / "v012" / "autonomous"
OUT = RUNTIME / "B02S_B02T_ISOLATION.json"
RUNS = {"B02-S": "v013-B02S-dev6r2", "B02-T": "v013-B02T-dev6r2"}


def audit_for(arm: str) -> dict | None:
    path = AUTONOMOUS / f"runtime-audit-{arm.lower().replace('-', '')}.json"
    if not path.is_file():
        return None
    document = json.loads(path.read_text(encoding="utf-8"))
    document["_path"] = str(path.relative_to(REPO).as_posix())
    return document


def verdict(arm: str) -> dict:
    document = audit_for(arm)
    if not document:
        return {"arm": arm, "found": False, "valid": False}
    checks = document.get("checks") or {}
    expected = {
        "B02-S": {"chemdataToolsAbsent": True, "chemdataSkillPresent": True},
        "B02-T": {"chemdataToolsAbsent": False, "chemdataSkillAbsent": True},
    }[arm]
    valid = all(checks.get(key) is expected_value for key, expected_value in expected.items())
    return {
        "arm": arm,
        "found": True,
        "auditArtifact": document["_path"],
        "observedAt": document.get("observedAt"),
        "toolsBefore": len((document.get("before") or {}).get("toolNames") or []),
        "chemdataToolsBefore": len((document.get("before") or {}).get("chemdataTools") or []),
        "chemdataToolsAfter": len((document.get("after") or {}).get("chemdataTools") or []),
        "chemdataSkillVisible": (document.get("skills") or {}).get("chemdataVisible"),
        "generalToolsRetained": checks.get("generalToolsRetained"),
        "restrictionError": document.get("restrictionError"),
        "checks": checks,
        "expected": expected,
        "valid": valid,
        "runId": RUNS.get(arm),
    }


def main() -> int:
    arms = [verdict("B02-S"), verdict("B02-T")]
    runs = {}
    for arm, run_id in RUNS.items():
        run_dir = REPO / "benchmark" / "runs" / run_id
        if (run_dir / "scores.json").is_file():
            scores = json.loads((run_dir / "scores.json").read_text(encoding="utf-8"))
            runs[arm] = {"runId": run_id, "metrics": scores.get("metrics"),
                         "tasks": len(scores.get("tasks") or []),
                         "scored": sum(1 for row in scores.get("tasks") or [] if row.get("scored"))}
        else:
            runs[arm] = {"runId": run_id, "status": "pending or not scored"}
    document = {
        "schemaVersion": "chemex-v013-isolation/2.0.0",
        "status": "measured" if all(arm.get("valid") for arm in arms) and all("metrics" in run for run in runs.values()) else "partial",
        "arms": arms,
        "runs": runs,
        "criterion": {
            "B02-S": "at agent creation: zero chemdata_* tools remain AND the chemdata skill is listed",
            "B02-T": "at agent creation: all chemdata_* tools remain AND the chemdata skill is not listed",
            "whyNotProfileEnv": "the headless child inherits DSH_PROFILE=desktop from the launcher shell, and the headless profile also mounts agent-team tools, so neither field identifies the arm",
        },
        "evidenceRule": "A config declaration is not isolation; the recorded tool and skill lists at agent creation are.",
        "blockers": [] if all(arm.get("valid") for arm in arms) else [
            {"code": "AUDIT_MISSING", "reason": "one arm has no valid in-run audit", "affectedTasks": [arm["arm"] for arm in arms if not arm.get("valid")]},
        ],
        "notes": [
            "The three earlier B03 attempts still failed before any model call (CLI argv error); B03 stays blocked.",
            "A launcher encoding defect (GBK console vs UTF-8 output) aborted the first B02-S/B02-T attempts after the model had answered; it is fixed and the reruns are the recorded evidence.",
        ],
    }
    OUT.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"status": document["status"],
                      "arms": [{key: arm.get(key) for key in ("arm", "valid", "chemdataToolsAfter", "chemdataSkillVisible")} for arm in arms],
                      "runs": runs}, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
