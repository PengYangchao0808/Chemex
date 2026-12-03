"""Node-backed regression tests for the hash-verified feedback gate (V0.1.3 P1 fix).

The gate is implemented in JavaScript (``src/feedback.js``), and the authoritative invariant tests
live in ``tests/regression/feedback_gate.node.test.mjs``. This pytest wrapper runs that real Node
suite so ``python -m pytest tests/regression`` fails when the gate regresses.

Node.js is not always on ``PATH`` (the Windows DSH desktop install ships one inside its runtime
directory), so :func:`_find_node` checks, in order:

1. ``$CHEMDATA_NODE``;
2. ``node`` / ``node.exe`` on ``PATH``;
3. the bundled DSH runtime under ``%LOCALAPPDATA%\\Programs\\DeepSeek Harness\\resources\\runtime``;
4. the usual POSIX install locations.

If no Node.js binary is found the test skips with that exact reason instead of silently passing. The
same gate invariants are additionally covered by ``tests/review/feedback.test.js`` under CI's Node
runner, so a missing Node.js here never removes the CI signal.
"""
from __future__ import annotations

import glob
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
NODE_TEST = REPO_ROOT / "tests" / "regression" / "feedback_gate.node.test.mjs"
NODE_FEEDBACK_TEST = REPO_ROOT / "tests" / "review" / "feedback.test.js"


def _find_node() -> str | None:
    override = os.environ.get("CHEMDATA_NODE")
    if override and Path(override).is_file():
        return override

    found = shutil.which("node") or shutil.which("node.exe")
    if found:
        return found

    candidates: list[str] = []
    local_appdata = os.environ.get("LOCALAPPDATA")
    if local_appdata:
        candidates.extend(glob.glob(str(Path(local_appdata) / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "*" / "dependencies" / "node" / "bin" / "node.exe")))
    home = Path.home()
    candidates.extend(glob.glob(str(home / "AppData" / "Local" / "Programs" / "DeepSeek Harness" / "resources" / "runtime" / "*" / "dependencies" / "node" / "bin" / "node.exe")))
    candidates.extend(["/usr/local/bin/node", "/usr/bin/node", "/opt/homebrew/bin/node"])
    for candidate in candidates:
        if Path(candidate).is_file():
            return candidate
    return None


def _run_node(args: list[str], timeout: int = 240) -> subprocess.CompletedProcess:
    node = _find_node()
    if node is None:
        pytest.skip(
            "Node.js is not available (set CHEMDATA_NODE or install node); "
            "the hash-verified feedback gate cannot be exercised from pytest here"
        )
    return subprocess.run(
        [node, *args],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


def test_feedback_gate_node_suite() -> None:
    """The authoritative gate suite must pass: no approval without matching report bytes/hashes."""
    result = _run_node(["--test", str(NODE_TEST.relative_to(REPO_ROOT))])
    assert result.returncode == 0, f"node gate suite failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_review_feedback_gate_cases() -> None:
    """The two updated tests/review cases must pass with the same Node binary CI uses."""
    result = _run_node(["--test", str(NODE_FEEDBACK_TEST.relative_to(REPO_ROOT))])
    assert result.returncode == 0, f"tests/review/feedback.test.js failed\nstdout:\n{result.stdout}\nstderr:\n{result.stderr}"


def test_candidate_target_paths_exist() -> None:
    """Stereochemistry (and every other non-new-file mapping) must point at a real skill file."""
    script = (
        "import { CANDIDATE_MAP } from './src/feedback.js';"
        "console.log(JSON.stringify(Object.fromEntries(Object.entries(CANDIDATE_MAP).map("
        "([key, value]) => [key, { targetFile: value.targetFile, newFile: value.newFile === true }]))));"
    )
    result = _run_node(["--input-type=module", "-e", script])
    assert result.returncode == 0, result.stderr
    mapping = json.loads(result.stdout)
    assert mapping["stereochemistry"]["targetFile"] == "skills/chemdata/lessons/stereochemistry.md"
    missing = [
        f"{category} -> {entry['targetFile']}"
        for category, entry in mapping.items()
        if not entry["newFile"] and not (REPO_ROOT / entry["targetFile"]).is_file()
    ]
    assert not missing, f"candidate mappings point at non-existent files: {missing}"
