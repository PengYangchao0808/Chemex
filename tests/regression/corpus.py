"""Availability of the local-only research corpus.

The full nitrone-3plus2 corpus (gold rows, per-paper input stubs, recorded pipeline fixtures and the
dev/release manifests) is kept on disk for local work but is deliberately git-ignored: it is not part
of the public repository.  Tests that genuinely need it must skip with an explicit reason instead of
failing on a clean clone, while tests that can run on the published six-entry demo must keep running.
"""

from __future__ import annotations

import pathlib

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
FIXTURE_ROOT = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2"
RECORDED_ROOT = REPO_ROOT / "benchmark" / "fixtures" / "recorded"
TASK_INPUT_ROOT = REPO_ROOT / "benchmark" / "fixtures" / "task-inputs"
MANIFEST_ROOT = REPO_ROOT / "benchmark" / "manifests"

GOLD_SEED = FIXTURE_ROOT / "gold-seed.json"
DEV_MANIFEST = MANIFEST_ROOT / "dev.json"
RELEASE_MANIFEST = MANIFEST_ROOT / "release.json"

#: True only when every local-only corpus artefact is present on this checkout.
HAS_CORPUS = all(
    path.exists()
    for path in (GOLD_SEED, TASK_INPUT_ROOT, RECORDED_ROOT, DEV_MANIFEST, RELEASE_MANIFEST)
)

CORPUS_SKIP_REASON = "full corpus is local-only and not published"

needs_corpus = pytest.mark.skipif(not HAS_CORPUS, reason=CORPUS_SKIP_REASON)
