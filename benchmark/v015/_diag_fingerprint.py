"""Diagnose which plugin files differ between a reverted tree and the recorded V0.1.4 fingerprint."""
from __future__ import annotations

import json

from benchmark.v015 import plugin_state
from benchmark.v015.arms import toolset_fingerprint
from benchmark.v015.common import REPO, read_json


def main() -> int:
    baseline = read_json(REPO / "benchmark" / "runs" / "v015-fig-dev-B02-baseline" / "manifest.json")
    expected = {row["path"]: row["sha256"] for row in baseline["toolsetFingerprint"]["files"]}
    plugin_state.cmd_revert()
    try:
        current = {row["path"]: row["sha256"] for row in toolset_fingerprint()["files"]}
        only_expected = sorted(set(expected) - set(current))
        only_current = sorted(set(current) - set(expected))
        changed = sorted(path for path in set(expected) & set(current) if expected[path] != current[path])
        print("missing after revert:", only_expected)
        print("extra after revert:", only_current)
        print("changed content:", changed)
    finally:
        print("restore rc:", plugin_state.cmd_restore())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
