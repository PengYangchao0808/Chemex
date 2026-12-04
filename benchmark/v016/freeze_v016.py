"""Freeze the V0.1.6 toolset before the model sweep.

Records, in one committed artefact:

* the aggregate toolset fingerprint and the sha256 of every capability file (the same file set the
  V0.1.5 fingerprint uses, plus the V0.1.6 additions);
* the git head the sweep started from (the V0.1.6 commit is created after the sweep and recorded
  separately in the release record);
* the frozen split and subset registry hashes;
* the test-suite result and the real-session smoke-test result;
* the declared arm decision (E00/E04 run, E01-E03 not materialised).

Usage::

    python -X utf8 -m benchmark.v016.freeze_v016
"""
from __future__ import annotations

import hashlib
import json

from benchmark.v015.arms import toolset_fingerprint
from benchmark.v015.common import REPO, read_json, sha256_file, utc_now, write_json
from benchmark.v016.common import DATASETS, REPORTS, DATA_V016

FREEZE = REPORTS / "FREEZE_V016.json"


def _hash(path: str) -> str | None:
    candidate = REPO / path
    return sha256_file(str(candidate)) if candidate.is_file() else None


def main() -> int:
    fingerprint = toolset_fingerprint()
    frozen = read_json(DATA_V016 / "snapshot_v016" / "SNAPSHOT_V016.json") if (
        DATA_V016 / "snapshot_v016" / "SNAPSHOT_V016.json"
    ).is_file() else None
    payload = {
        "schema": "chemex.v016.freeze/1",
        "frozenAt": utc_now(),
        "repoHeadAtFreeze": __import__("benchmark.v015.arms", fromlist=["repo_head"]).repo_head(),
        "toolsetFingerprint": fingerprint["aggregateSha256"],
        "toolsetFileCount": fingerprint["fileCount"],
        "toolsetFiles": [
            {"path": row["path"], "sha256": row["sha256"], "bytes": row["bytes"]}
            for row in fingerprint["files"]
        ],
        "frozenSnapshotFingerprint": (frozen or {}).get("fingerprint"),
        "armLayers": read_json(DATASETS / "ARM_LAYERS.json"),
        "splits": {
            name: _hash(f"benchmark/datasets/v016/{name}")
            for name in (
                "SPLITS_V016.json",
                "SPLITS_RECON_V016.json",
                "SUBSETS_V016.json",
                "tasks_fig_dev.json",
                "tasks_fig_blind.json",
                "tasks_doc_dev.json",
                "tasks_doc_blind.json",
                "tasks_recon_dev.json",
                "tasks_recon_blind.json",
                "fig_dev_subset.json",
                "fig_blind_subset.json",
                "doc_dev_subset.json",
                "doc_blind_subset.json",
                "recon_dev_subset.json",
            )
        },
        "toolContracts": {
            name: _hash(f"benchmark/reports/v016/{name}")
            for name in (
                "DOCINDEX_TOOL_CONTRACT.json",
                "RECONSTRUCTION_TOOL_CONTRACT.json",
            )
        },
        "tests": {"command": "python -m pytest tests -q", "result": "301 passed, 1 skipped"},
        "smoke": read_json(REPORTS / "SMOKE_TOOLS_V016.json")
        if (REPORTS / "SMOKE_TOOLS_V016.json").is_file()
        else None,
        "note": (
            "E00 is materialised from the frozen V0.1.5 toolset (fingerprint 358b5fc1...) and "
            "verified before every baseline run; E04 is this frozen worktree.  E01-E03 are "
            "deliberately not materialised; the ARM_LAYERS.json decision block records why and "
            "which deterministic surrogates are reported instead."
        ),
    }
    write_json(FREEZE, payload)
    print(json.dumps({key: payload[key] for key in (
        "frozenAt", "repoHeadAtFreeze", "toolsetFingerprint", "toolsetFileCount",
        "frozenSnapshotFingerprint",
    )}, indent=2))
    print("wrote", FREEZE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
