"""Fix the runner plumbing for the optional --workspaces root (lead integration)."""
from __future__ import annotations

from pathlib import Path

PATH = Path("benchmark/v015/run_agent_tasks.py")
text = PATH.read_text(encoding="utf-8")

OLD = "def invoke_once(arm: dict, task: dict, run_id: str, default_timeout: int) -> dict:"
NEW = (
    "def invoke_once(\n"
    "    arm: dict, task: dict, run_id: str, default_timeout: int, workspaces: Path | None = None\n"
    ") -> dict:"
)
assert OLD in text
text = text.replace(OLD, NEW, 1)

OLD = "            attempt_record = invoke_once(arm, task, run_id, timeout)"
NEW = "            attempt_record = invoke_once(arm, task, run_id, timeout, workspaces)"
assert OLD in text
text = text.replace(OLD, NEW, 1)

PATH.write_text(text, encoding="utf-8")
print("runner workspaces plumbing fixed")
