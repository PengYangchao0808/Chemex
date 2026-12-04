"""Switch the plugin working tree between the V0.1.4 toolset and the frozen V0.1.5 toolset.

The blind-test comparison needs both toolsets, and the plugin is loaded from this working tree, so the
switch must be exact and verified by the same ``toolset_fingerprint`` the runners record.

Usage::

    python -X utf8 -m benchmark.v015.plugin_state snapshot   # freeze current V0.1.5 state
    python -X utf8 -m benchmark.v015.plugin_state revert     # back to the V0.1.4 toolset
    python -X utf8 -m benchmark.v015.plugin_state restore    # back to the frozen V0.1.5 state
    python -X utf8 -m benchmark.v015.plugin_state status
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

from benchmark.v015.arms import toolset_fingerprint
from benchmark.v015.common import REPO, utc_now, write_json

SNAPSHOT = REPO / "benchmark" / "v015" / "release_snapshot"

# Files that exist in both toolsets and are modified by V0.1.5 (restored from git for V0.1.4).
MODIFIED = [
    "src/tools.js",
    "skills/chemdata/SKILL.md",
    "skills/chemdata/VERSION",
    "skills/chemdata/references/rgroup-reconstruction.md",
    "skills/chemdata/references/evidence-grounding.md",
    "skills/chemdata/references/visual-extraction.md",
    "client/client.js",
    "tests/skill/test_skill_bundle.py",
    "benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json",
]
# Files that only exist in V0.1.5 (deleted for V0.1.4, re-installed from the snapshot).
ADDED = [
    "skills/chemdata/scripts/registry.py",
    "skills/chemdata/scripts/name2structure.py",
    "skills/chemdata/scripts/reconstruct.py",
    "skills/chemdata/scripts/evidence.py",
    "skills/chemdata/lessons/corpus-extraction.md",
]
SNAPSHOT_FILES = MODIFIED + ADDED


def _snapshot_path(rel: str) -> Path:
    return SNAPSHOT / (rel.replace("/", "__") + ".snapshot")


def cmd_snapshot() -> int:
    SNAPSHOT.mkdir(parents=True, exist_ok=True)
    rows = []
    for rel in SNAPSHOT_FILES:
        source = REPO / rel
        if not source.is_file():
            raise SystemExit(f"snapshot aborted: missing {rel}")
        target = _snapshot_path(rel)
        target.write_bytes(source.read_bytes())
        rows.append({"path": rel, "snapshot": target.name, "sha256": __import__("hashlib").sha256(source.read_bytes()).hexdigest()})
    fingerprint = toolset_fingerprint()
    write_json(SNAPSHOT / "SNAPSHOT.json", {"schema": "chemex.v015.plugin-snapshot/1", "takenAt": utc_now(),
                                            "files": rows, "toolsetFingerprint": fingerprint["aggregateSha256"]})
    print(f"snapshot ok: {len(rows)} files, fingerprint {fingerprint['aggregateSha256']}")
    return 0


def _baseline_hashes() -> dict[str, str]:
    path = REPO / "benchmark" / "runs" / "v015-fig-dev-B02-baseline" / "manifest.json"
    if not path.is_file():
        return {}
    manifest = __import__("json").loads(path.read_text(encoding="utf-8"))
    return {row["path"]: row["sha256"] for row in manifest["toolsetFingerprint"]["files"]}


def _restore_baseline_bytes() -> None:
    """Match the V0.1.4 byte content exactly (git checkout normalises some text files to LF).

    The recorded baseline fingerprint is the ground truth: for every reverted file whose hash does
    not match, try the LF -> CRLF form (the checkout conversion used by this repository) and write it
    only when that reproduces the recorded hash.
    """
    import hashlib

    expected = _baseline_hashes()
    for rel in MODIFIED:
        if rel not in expected:
            continue
        path = REPO / rel
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() == expected[rel]:
            continue
        converted = data.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
        if hashlib.sha256(converted).hexdigest() == expected[rel]:
            path.write_bytes(converted)


def cmd_revert() -> int:
    result = subprocess.run(["git", "checkout", "--", *MODIFIED], cwd=str(REPO), capture_output=True, text=True)
    if result.returncode != 0:
        raise SystemExit(f"git checkout failed: {result.stderr[-800:]}")
    for rel in ADDED:
        path = REPO / rel
        if path.is_file():
            path.unlink()
    _restore_baseline_bytes()
    fingerprint = toolset_fingerprint()
    expected = _baseline_hashes()
    if expected:
        current = {row["path"]: row["sha256"] for row in fingerprint["files"]}
        mismatch = sorted(path for path in expected if current.get(path) != expected[path])
        print(f"reverted to V0.1.4 toolset: fingerprint {fingerprint['aggregateSha256']} "
              f"byte_mismatches={mismatch}")
    else:
        print(f"reverted to V0.1.4 toolset: fingerprint {fingerprint['aggregateSha256']}")
    return 0


def cmd_restore() -> int:
    meta = __import__("json").loads((SNAPSHOT / "SNAPSHOT.json").read_text(encoding="utf-8"))
    for row in meta["files"]:
        source = SNAPSHOT / row["snapshot"]
        target = REPO / row["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    fingerprint = toolset_fingerprint()
    ok = fingerprint["aggregateSha256"] == meta["toolsetFingerprint"]
    print(f"restored V0.1.5 toolset: fingerprint {fingerprint['aggregateSha256']} matches_snapshot={ok}")
    return 0 if ok else 1


def cmd_status() -> int:
    fingerprint = toolset_fingerprint()
    print(f"current fingerprint: {fingerprint['aggregateSha256']} ({fingerprint['fileCount']} files)")
    if (SNAPSHOT / "SNAPSHOT.json").is_file():
        meta = __import__("json").loads((SNAPSHOT / "SNAPSHOT.json").read_text(encoding="utf-8"))
        print(f"snapshot fingerprint: {meta['toolsetFingerprint']} matches={meta['toolsetFingerprint'] == fingerprint['aggregateSha256']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["snapshot", "revert", "restore", "status"])
    args = parser.parse_args(argv)
    return {"snapshot": cmd_snapshot, "revert": cmd_revert, "restore": cmd_restore, "status": cmd_status}[args.command]()


if __name__ == "__main__":
    sys.exit(main())
