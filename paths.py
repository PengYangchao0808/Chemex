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


def launcher():
    return r".\chemex-run.cmd" if os.name == "nt" else "./chemex-run"


def local_input(raw, workspace=None):
    """Translate legacy mounted drive paths only for this workspace; keep native paths."""
    import re
    root = Path(workspace or ROOT).resolve()
    text = os.fspath(raw).replace("\\", "/")
    drive = re.match(r"^(?:[A-Za-z]:/|/mnt/[A-Za-z]/)", text)
    if drive:
        components = text[drive.end():].split("/")
        matches = [i for i, part in enumerate(components) if part.casefold() == root.name.casefold()]
        if matches:
            rel = components[matches[-1] + 1:]
            if ".." in rel:
                raise ValueError("invalid relocated path")
            return root.joinpath(*rel)
        if not Path(text).is_absolute() or (os.name == "nt" and text.startswith("/mnt/")):
            raise ValueError("foreign path outside this workspace")
    return root / text
