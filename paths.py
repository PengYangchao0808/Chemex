"""Workspace-relative P6-C paths. The live DB and per-paper ledgers are disjoint."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def prod_db(workspace=ROOT):
    return Path(os.getenv("CHEMEX_PROD_DB") or Path(workspace) / "data" / "reactions" / "chemex.sqlite3").expanduser().resolve()


def p6c_state_dir(workspace=ROOT):
    runtime = (Path(workspace) / "data" / "reactions").resolve()
    root = Path(os.getenv("CHEMEX_P6C_STATE_DIR") or runtime / "p6c_state").expanduser().resolve()
    if root.is_relative_to(runtime) and not root.is_relative_to(runtime / "p6c_state"):
        raise ValueError("P6-C state cannot share a production directory")
    if prod_db(workspace).is_relative_to(root):
        raise ValueError("Production DB must be outside P6-C state")
    return root


def state_root(workspace=ROOT):
    return p6c_state_dir(workspace) / "skills"
