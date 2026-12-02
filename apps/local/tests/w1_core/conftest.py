"""Shared fixtures for the W1-A core test suite.

Everything here reads the *frozen* artefacts produced by W0-A (golden fixtures)
and W0-B (installed ``chemex_local`` package). No test invents chemistry: the
p05 package is the real public baseline.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
CONTRACTS_FIXTURES = REPO_ROOT / "contracts" / "v2" / "fixtures"
P05_PACKAGE = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"
V1_PACKAGE_SCHEMA = REPO_ROOT / "contracts" / "review-package.schema.json"

if str(REPO_ROOT) not in sys.path:  # for scripts that import benchmark helpers
    sys.path.insert(0, str(REPO_ROOT))


def load_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture(scope="session")
def p05_package_path() -> Path:
    assert P05_PACKAGE.is_file(), f"missing public p05 package: {P05_PACKAGE}"
    return P05_PACKAGE


@pytest.fixture(scope="session")
def p05_package(p05_package_path: Path) -> dict:
    return load_json(p05_package_path)


@pytest.fixture(scope="session")
def p05_paper_fixture() -> dict:
    return load_json(CONTRACTS_FIXTURES / "p05.paper.json")


@pytest.fixture(scope="session")
def p05_reactions_fixture() -> dict:
    return load_json(CONTRACTS_FIXTURES / "p05.reactions.json")


@pytest.fixture()
def workspace():
    """A fresh, empty workspace root under a *short* temp path.

    ``tmp_path`` embeds the full test name, and a content-addressed baseline file
    name is 84 characters on its own; on Windows without long-path support that
    combination can exceed MAX_PATH. A short prefix keeps the gate command
    independent of the test name length.
    """
    import shutil
    import tempfile

    from chemex_local.workspace import open_workspace

    root = Path(tempfile.mkdtemp(prefix="cxw1-"))
    try:
        yield open_workspace(root / "ws")
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture()
def p05_ref(p05_paper_fixture: dict) -> dict:
    return {
        "project_id": p05_paper_fixture["project_id"],
        "paper_id": p05_paper_fixture["paper_id"],
    }


@pytest.fixture()
def p05_imported(workspace, p05_package_path, p05_ref):
    """Import the real p05 package once and return (workspace, result)."""
    from chemex_local.workspace.import_v1 import import_v1_package

    result = import_v1_package(workspace, p05_package_path, p05_ref["project_id"])
    return workspace, result
