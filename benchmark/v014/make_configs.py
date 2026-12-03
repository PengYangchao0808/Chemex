#!/usr/bin/env python3
"""Materialise the V0.1.4 arm configs and the run plan as JSON evidence files.

The executable truth lives in ``benchmark.v014.arms``; these files exist so a release can be audited
without reading Python, and so each run id has a frozen description of arm, task file, model,
permission preset and budget.
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.arms import ARMS, DEFAULT_CONCURRENCY, PERMISSION_MODE, WRAPPER  # noqa: E402
from benchmark.v014.common import utc_now, write_json  # noqa: E402

OUT = REPO / "benchmark" / "configs" / "v014"
TASKS = {
    "B01": "benchmark/v014/tasks/t4.json",
    "B02": "benchmark/v014/tasks/t4.json",
    "B02-S": "benchmark/v014/tasks/t5-core20.json",
    "B02-T": "benchmark/v014/tasks/t5-core20.json",
    "O06": "benchmark/v014/tasks/o06-core20.json",
    "B03": "benchmark/v014/tasks/b03_tool.json",
}
RUN_PLAN = {
    "T4": {
        "purpose": "real reaction-diagram extraction, B01 vs B02 on 24 annotated RxnScribe diagrams",
        "runs": [
            {"runId": "v014-T4-B01", "configId": "B01", "tasks": "benchmark/v014/tasks/t4.json"},
            {"runId": "v014-T4-B02", "configId": "B02", "tasks": "benchmark/v014/tasks/t4.json"},
        ],
    },
    "T5": {
        "purpose": "2x2 skill/tool factorial on the shared 20 complex-scope figures",
        "runs": [
            {"runId": "v014-T5-B01", "configId": "B01", "tasks": "benchmark/v014/tasks/t5-core20.json"},
            {"runId": "v014-T5-B02S", "configId": "B02-S", "tasks": "benchmark/v014/tasks/t5-core20.json"},
            {"runId": "v014-T5-B02T", "configId": "B02-T", "tasks": "benchmark/v014/tasks/t5-core20.json"},
            {"runId": "v014-T5-B02", "configId": "B02", "tasks": "benchmark/v014/tasks/t5-core20.json"},
        ],
    },
    "O06": {
        "purpose": "one integrated live arm on the mixed 24-task set (T1 text / T3 stereo / T4 / T5)",
        "runs": [{"runId": "v014-O06", "configId": "O06", "tasks": "benchmark/v014/tasks/o06.json"}],
    },
    "B03": {
        "purpose": "autonomous tool generation + reuse, with a paired no-reuse baseline",
        "runs": [
            {"runId": "v014-B03", "configId": "B03", "tasks": "benchmark/v014/tasks/b03_tool.json"},
            {"runId": "v014-B02-B03base", "configId": "B02", "tasks": "benchmark/v014/tasks/b03_baseline.json"},
        ],
    },
}


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    for arm_id, arm in ARMS.items():
        config = {
            "schemaVersion": "chemex-v014-arm-config/1.0.0",
            "generatedAt": utc_now(),
            "configId": arm_id,
            "title": arm["title"],
            "runner": {
                "type": "dsh",
                "cliPath": WRAPPER.relative_to(REPO).as_posix(),
                "profile": "headless",
                "permissionMode": PERMISSION_MODE,
                "approvalPolicy": "never",
                "patches": arm.get("patches", []),
                "env": {},
                "sanitizedEnv": ["DSH_PERMISSION_MODE"],
                "timeoutSeconds": 600,
                "retries": 2,
            },
            "model": {"provider": "opencode-go", "modelId": "deepseek-v4.1-flash", "temperature": 0, "reasoningEffort": "low"},
            "capabilities": {
                "skill": arm.get("skill"),
                "chemdataTools": arm.get("tools"),
                "generatedTools": arm.get("generatedTools"),
            },
            "taskFile": TASKS.get(arm_id),
            "execution": {"concurrency": DEFAULT_CONCURRENCY, "timeoutSeconds": 600, "retries": 2},
            "isolation": {
                "taskWorkspace": "tmp/v014-workspaces/<runId>/<taskId>/ (only declared inputs copied in)",
                "writesConfined": "DSH workspace-write preset (verified by probe)",
                "relaxedPermissions": False,
            },
        }
        write_json(OUT / f"{arm_id}.json", config)
    write_json(
        OUT / "RUN_PLAN.json",
        {
            "schemaVersion": "chemex-v014-run-plan/1.0.0",
            "generatedAt": utc_now(),
            "permissionMode": PERMISSION_MODE,
            "relaxedPermissionsUsed": False,
            "runs": RUN_PLAN,
        },
    )
    print(f"wrote {len(ARMS)} arm configs + RUN_PLAN.json under benchmark/configs/v014")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
