"""V0.1.4 arm definitions.

Every arm uses the same model route, prompt, input bytes, budget and permission preset; the only
difference is the patch overlay that mounts/denies the ChemData bundle, its skill, and its tools.

The permission preset is ``workspace-write`` for every arm.  V0.1.3 needed
``DSH_PERMISSION_MODE=danger-full-access`` on this machine; V0.1.4 re-measured the default preset
(it starts, writes, and confines writes to the task workspace) and therefore uses **no relaxed
permissions anywhere**.  The runner removes ``DSH_PERMISSION_MODE`` from the child environment so a
leaked shell value cannot silently widen the run.
"""
from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

MODEL = {
    "provider": "opencode-go",
    "modelId": "deepseek-v4.1-flash",
    "temperature": 0,
    "reasoningEffort": "low",
}

ARMS = {
    "B01": {
        "configId": "B01",
        "title": "No ChemData skill, no ChemData tools",
        "patches": ["benchmark/v012/autonomous/b01-no-chemdata.patch.yml"],
        "skill": False,
        "tools": False,
        "generatedTools": False,
    },
    "B02-S": {
        "configId": "B02-S",
        "title": "ChemData skill only (chemdata_* tools denied at agent creation)",
        "patches": ["benchmark/v012/autonomous/b02-skill-only.patch.yml"],
        "skill": True,
        "tools": False,
        "generatedTools": False,
    },
    "B02-T": {
        "configId": "B02-T",
        "title": "ChemData tools only (skill subsystem disabled)",
        "patches": ["benchmark/v012/autonomous/b02-tools-only.patch.yml"],
        "skill": False,
        "tools": True,
        "generatedTools": False,
    },
    "B02": {
        "configId": "B02",
        "title": "ChemData skill + ChemData tools",
        "patches": [],
        "skill": True,
        "tools": True,
        "generatedTools": False,
    },
    # The integrated O06-Live arm is the full B02 composition run on a mixed task set in one session
    # sweep; it is a distinct run id, not a stitched score.
    "O06": {
        "configId": "O06",
        "title": "Integrated live arm: full ChemData composition on the mixed task set",
        "patches": [],
        "skill": True,
        "tools": True,
        "generatedTools": False,
    },
    "B03": {
        "configId": "B03",
        "title": "Autonomous generated-tool arm (workspace tools/ allowed)",
        "patches": [],
        "skill": True,
        "tools": True,
        "generatedTools": True,
    },
}

PERMISSION_MODE = "workspace-write"
DEFAULT_TIMEOUT_SECONDS = 1500
DEFAULT_CONCURRENCY = 6
WRAPPER = REPO / "scripts" / "benchmark" / "v014-dsh-wrapper.cmd"
