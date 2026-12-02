"""Fixtures for the W3-C publication round-trip gate (``apps/local/tests/w3_roundtrip``).

The gate runs the real chain — W1-A's workspace/journal, W1-C's V2→V1 bridge +
V1 exporter, RDKit for the verified SDF — against a **stub** cloud, because
``apps/cloud/src/**`` (W3-A) was not available when this slice landed. The stub
is ``chemex_local.publication.cloud_stub.StubCloud``; every test states that
dependency explicitly instead of pretending a real deployment exists.
"""

from __future__ import annotations

import shutil
import sys
import tempfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[4]
TEST_DIR = Path(__file__).resolve().parent
for entry in (str(TEST_DIR), str(REPO_ROOT / "apps" / "local"), str(REPO_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from chemex_local.publication import StubCloud  # noqa: E402
from chemex_local.workspace import open_workspace  # noqa: E402


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return REPO_ROOT


@pytest.fixture()
def workspace():
    """A fresh workspace on a short temp path (Windows MAX_PATH safety)."""
    root = Path(tempfile.mkdtemp(prefix="cxw3-"))
    try:
        yield open_workspace(root / "ws")
    finally:
        shutil.rmtree(root, ignore_errors=True)


@pytest.fixture()
def cloud() -> StubCloud:
    """The DO-equivalent stub; *not* W3-A's Cloudflare implementation."""
    return StubCloud()


@pytest.fixture()
def p05_workspace(workspace):
    """The public p05 baseline imported through W1-A's real migration path."""
    from chemex_local.workspace.import_v1 import import_v1_package

    from fixtures import P05_PACKAGE

    result = import_v1_package(workspace, P05_PACKAGE, "proj_public_demo")
    assert result["new_reaction_count"] == 6
    return workspace


@pytest.fixture()
def media_workspace(workspace):
    """A workspace holding W0-A's synthetic paper with real PDF/PNG bytes."""
    from fixtures import ingest_synthetic

    ingest_synthetic(workspace)
    return workspace
