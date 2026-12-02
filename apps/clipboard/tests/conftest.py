"""Shared fixtures for the W2-C clipboard gate.

Chemistry fixtures are built with RDKit / Indigo and committed under
``apps/clipboard/fixtures`` with a provenance manifest, so nobody mistakes an
Indigo-generated sample for bytes captured from ChemDraw (see
``docs/chemex-v2/status/W2-C.md``).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Callable

import pytest

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
MANIFEST_PATH = FIXTURES_DIR / "manifest.json"

#: L-alanine: chiral, so stereo identity is observable in every round-trip.
CHIRAL_SMILES = "C[C@H](N)C(=O)O"


@pytest.fixture(scope="session")
def fixtures_dir() -> Path:
    return FIXTURES_DIR


@pytest.fixture(scope="session")
def manifest() -> dict:
    """The fixture manifest: sha256 + provenance + versions per file."""
    assert MANIFEST_PATH.is_file(), (
        f"missing fixture manifest {MANIFEST_PATH}; regenerate with "
        "`python apps/clipboard/fixtures/generate.py`"
    )
    return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


@pytest.fixture(scope="session")
def fixture_bytes(fixtures_dir: Path) -> Callable[[str], bytes]:
    def _load(name: str) -> bytes:
        path = fixtures_dir / name
        assert path.is_file(), f"missing fixture {path}"
        return path.read_bytes()

    return _load
