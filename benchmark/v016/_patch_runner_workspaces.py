"""Add an optional ``--workspaces`` root to the V0.1.5 runner (backward-compatible).

The default stays ``tmp/v015-workspaces`` so every V0.1.5 result remains reproducible; V0.1.6 passes
``--workspaces tmp/v016-workspaces`` so its per-task workspaces are isolated from the V0.1.5 trees.
"""
from __future__ import annotations

from pathlib import Path

PATH = Path("benchmark/v015/run_agent_tasks.py")
text = PATH.read_text(encoding="utf-8")

OLD = "def prepare_workspace(run_id: str, task: dict) -> tuple[Path, dict]:\n    workspace = WORKSPACES / run_id / task[\"taskId\"]"
NEW = (
    "def prepare_workspace(run_id: str, task: dict, workspaces: Path | None = None) -> tuple[Path, dict]:\n"
    "    root = Path(workspaces) if workspaces is not None else WORKSPACES\n"
    "    workspace = root / run_id / task[\"taskId\"]"
)
assert OLD in text, "prepare_workspace pattern missing"
text = text.replace(OLD, NEW, 1)

OLD = "    workspace, input_hashes = prepare_workspace(run_id, task)"
NEW = "    workspace, input_hashes = prepare_workspace(run_id, task, workspaces)"
assert OLD in text, "prepare_workspace call missing"
text = text.replace(OLD, NEW, 1)

OLD = "def run_one(arm_id: str, arm: dict, task: dict, run_id: str, timeout: int, retries: int, fingerprint: dict) -> dict:"
NEW = (
    "def run_one(\n"
    "    arm_id: str,\n"
    "    arm: dict,\n"
    "    task: dict,\n"
    "    run_id: str,\n"
    "    timeout: int,\n"
    "    retries: int,\n"
    "    fingerprint: dict,\n"
    "    workspaces: Path | None = None,\n"
    ") -> dict:"
)
assert OLD in text, "run_one signature missing"
text = text.replace(OLD, NEW, 1)

OLD = '    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)'
NEW = (
    '    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)\n'
    '    parser.add_argument(\n'
    '        "--workspaces",\n'
    '        default=str(WORKSPACES),\n'
    '        help="per-run workspace root (default: tmp/v015-workspaces; V0.1.6 uses tmp/v016-workspaces)",\n'
    '    )'
)
assert OLD in text, "concurrency argument missing"
text = text.replace(OLD, NEW, 1)

OLD = "            pool.submit(run_one, args.arm, arm, task, args.run_id, args.timeout, args.retries, fingerprint): task"
NEW = "            pool.submit(\n                run_one,\n                args.arm,\n                arm,\n                task,\n                args.run_id,\n                args.timeout,\n                args.retries,\n                fingerprint,\n                Path(args.workspaces),\n            ): task"
assert OLD in text, "pool.submit missing"
text = text.replace(OLD, NEW, 1)

PATH.write_text(text, encoding="utf-8")
print("runner patched with --workspaces")
