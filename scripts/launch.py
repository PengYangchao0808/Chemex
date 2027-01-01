"""Portable entry point. Only ever uses the interpreter selected by the workspace."""

import importlib.metadata
import json
import os
from pathlib import Path
import platform
import subprocess
import sys
import tempfile
import uuid

ROOT = Path(__file__).resolve().parents[3]


def choose_temp():
    candidates = [os.environ.get(k) for k in ("TMPDIR", "TEMP", "TMP")]
    if os.name == "nt":
        home = Path.home() / "AppData/LocalLow"
        candidates += [home / "Temp", home]
    else:
        candidates.append("/tmp")
    for raw in candidates:
        if not raw:
            continue
        parent = Path(raw).resolve()
        if parent.is_relative_to(ROOT):
            continue
        try:
            probe = parent / ("chemex-probe-" + uuid.uuid4().hex)
            probe.mkdir(mode=0o700)
            probe.rmdir()
        except OSError:
            continue
        return parent
    raise RuntimeError("Set TMPDIR to a writable directory outside the project")


def main(args):
    if Path.cwd().resolve() != ROOT:
        raise SystemExit("Run from the workspace root")
    temp = choose_temp()
    os.environ.update(
        TEMP=str(temp),
        TMP=str(temp),
        TMPDIR=str(temp),
        PYTHONUTF8="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONPATH=os.pathsep.join([str(ROOT / "code"), str(ROOT / "code/litrxn/src")]),
    )
    sys.path.insert(0, str(ROOT / "code"))
    if args == ["doctor"]:
        from chemex.tools.render import _find_browser
        from chemex.engine import host_cli
        from chemex.tools.tool_cli import DEFAULT_KETCHER_DIR

        versions = {k: importlib.metadata.version(k) for k in ("rdkit", "pymupdf", "pillow")}
        print(
            json.dumps(
                dict(
                    system=platform.system(),
                    python=sys.version.split()[0],
                    dependencies=versions,
                    commands=host_cli.ALL_COMMANDS,
                    browser=bool(_find_browser()),
                    assets=DEFAULT_KETCHER_DIR.is_dir(),
                    temp_outside_workspace=True,
                )
            )
        )
        return 0
    cmd = [sys.executable, "-B", "-X", "utf8", "-m"]
    if args[:1] == ["regression"]:
        return subprocess.call(cmd + ["chemex.scripts.reading_regression", *args[1:]])
    if args[:1] == ["tool-cli"]:
        return subprocess.call(cmd + ["chemex.tool_cli", *args[1:]])
    if args[:1] == ["litrxn"]:
        return subprocess.call(cmd + args)
    if args[:1] == ["test"]:
        # The optional V2 bundle tests use the local contract package.
        os.environ["PYTHONPATH"] += os.pathsep + str(ROOT / "code/rph")
        if any(a.startswith(("--basetemp", "--override-ini", "-o")) for a in args[1:]):
            raise SystemExit("The test launcher manages temporary paths")
        with tempfile.TemporaryDirectory(dir=temp, prefix="chemex-tests-") as folder:
            return subprocess.call(
                cmd
                + [
                    "pytest",
                    "-o",
                    "addopts=",
                    "-o",
                    "cache_dir=" + str(Path(folder) / "cache"),
                    "--basetemp",
                    str(Path(folder) / "tests"),
                    *(args[1:] or ["code/chemex/tests"]),
                ]
            )
    return subprocess.call(cmd + ["chemex", *args])


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
