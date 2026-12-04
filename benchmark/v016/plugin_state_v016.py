"""Freeze and switch the plugin working tree between the released V0.1.5 toolset and V0.1.6.

The DSH profile loads this repository as a plugin, so the agent's capability is exactly the bytes in
the working tree.  A blind comparison therefore needs two states that are byte-identical to the
frozen baselines, not "close enough" checkouts.

Definition of E00
-----------------
E00 is the **released V0.1.5 plugin**: the capability files taken byte-exactly from the git tag
``v0.1.5`` (``src/tools.js``, ``src/python.js``, ``skills/chemdata/**`` matching the fingerprint
patterns).  The aggregate fingerprint of that materialisation is computed and recorded by
``build-baseline`` (see ``BASELINE_V015.json``); ``use v0.1.5`` refuses to continue unless the live
tree reproduces it.

Why the fingerprint is not the V0.1.5 report's ``358b5fc1...``: that value was taken from the
*pre-commit working tree*, whose byte layout (CRLF in eight files, possibly untracked leftovers)
cannot be reconstructed from the repository with certainty — the tests in this module showed that no
CRLF combination of the tag blobs reproduces it.  The tag bytes are the reproducible released
artefact, so E00 uses them, and every V0.1.6 comparison is measured **within** V0.1.6 runs on the
same frozen task files; the V0.1.5 report's numbers are never used as the E00 baseline.

Commands::

    python -X utf8 -m benchmark.v016.plugin_state_v016 build-baseline
    python -X utf8 -m benchmark.v016.plugin_state_v016 snapshot
    python -X utf8 -m benchmark.v016.plugin_state_v016 status
    python -X utf8 -m benchmark.v016.plugin_state_v016 use v0.1.5
    python -X utf8 -m benchmark.v016.plugin_state_v016 use v0.1.6
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
from pathlib import Path

from benchmark.v015.arms import toolset_fingerprint
from benchmark.v015.common import REPO, read_json, utc_now, write_json

BASELINE_REF = "v0.1.5"
V015_REPORT_WORKTREE_FINGERPRINT = (
    "358b5fc1f0c332d032c1c080a43d108e3f2e7ef6e0513d4e71935d995c29a1cb"
)
DATA = REPO / "_data" / "v016"
BASELINE_DIR = DATA / "baseline_v015" / "files"
BASELINE_RECORD = DATA / "baseline_v015" / "BASELINE_V015.json"
SNAPSHOT_DIR = DATA / "snapshot_v016" / "files"
SNAPSHOT_RECORD = DATA / "snapshot_v016" / "SNAPSHOT_V016.json"

# Same patterns the V0.1.5 fingerprint hashes (see benchmark/v015/arms.py).
PATTERNS = (
    "src/tools.js",
    "src/python.js",
    "skills/chemdata/SKILL.md",
    "skills/chemdata/VERSION",
)
GLOBS = (
    "skills/chemdata/scripts/*.py",
    "skills/chemdata/references/*.md",
    "skills/chemdata/lessons/*.md",
)


def capability_paths() -> list[Path]:
    paths = [REPO / pattern for pattern in PATTERNS]
    for pattern in GLOBS:
        paths.extend(sorted(REPO.glob(pattern)))
    return sorted({path for path in paths if path.is_file()})


def _git(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=REPO, check=True, capture_output=True).stdout


def _wanted(rel: str) -> bool:
    path = Path(rel)
    if rel in PATTERNS:
        return True
    if path.parent.as_posix() == "skills/chemdata/scripts" and path.suffix == ".py":
        return True
    if path.parent.as_posix() in (
        "skills/chemdata/references",
        "skills/chemdata/lessons",
    ) and path.suffix == ".md":
        return True
    return False


def _materialise(ref: str) -> dict[str, bytes]:
    tree = _git("ls-tree", "-r", "--name-only", ref, "--", "src", "skills")
    files: dict[str, bytes] = {}
    for rel in tree.decode("utf-8").splitlines():
        if not rel or not _wanted(rel):
            continue
        files[rel] = _git("show", f"{ref}:{rel}")
    return files


def _aggregate(path_bytes: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for rel in sorted(path_bytes):
        digest.update(rel.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path_bytes[rel]).hexdigest().encode("ascii") + b"\0")
    return digest.hexdigest()


def build_baseline() -> int:
    files = _materialise(BASELINE_REF)
    aggregate = _aggregate(files)
    # determinism check: materialise twice and require identical bytes
    again = _materialise(BASELINE_REF)
    deterministic = files == again
    if BASELINE_DIR.exists():
        shutil.rmtree(BASELINE_DIR)
    BASELINE_DIR.mkdir(parents=True, exist_ok=True)
    for rel, data in files.items():
        target = BASELINE_DIR / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    record = {
        "schema": "chemex.v016.baseline-plugin/2",
        "generatedAt": utc_now(),
        "ref": BASELINE_REF,
        "fingerprint": aggregate,
        "deterministic": deterministic,
        "fileCount": len(files),
        "files": sorted(files),
        "v015ReportWorktreeFingerprint": V015_REPORT_WORKTREE_FINGERPRINT,
        "fingerprintNote": (
            "the V0.1.5 report fingerprint was taken from the pre-commit working tree; no CRLF "
            "combination of the tag blobs reproduces it, so E00 is identified by this tag-derived "
            "fingerprint instead and every V0.1.6 comparison is measured within V0.1.6 runs"
        ),
    }
    write_json(BASELINE_RECORD, record)
    print(json.dumps({key: record[key] for key in (
        "ref", "fingerprint", "deterministic", "fileCount"
    )}, indent=2))
    return 0 if deterministic else 1


def _write_state(root: Path, record_path: Path, paths: list[Path], note: str) -> dict:
    if root.exists():
        shutil.rmtree(root)
    entries = []
    for path in paths:
        rel = path.relative_to(REPO).as_posix()
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        data = path.read_bytes()
        target.write_bytes(data)
        entries.append(
            {"path": rel, "sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
        )
    fingerprint = toolset_fingerprint()
    record = {
        "schema": "chemex.v016.plugin-snapshot/1",
        "generatedAt": utc_now(),
        "note": note,
        "fingerprint": fingerprint["aggregateSha256"],
        "fileCount": len(entries),
        "files": entries,
    }
    write_json(record_path, record)
    return record


def snapshot() -> int:
    record = _write_state(
        SNAPSHOT_DIR,
        SNAPSHOT_RECORD,
        capability_paths(),
        "frozen V0.1.6 capability bytes (skills/chemdata/**, src/tools.js, src/python.js)",
    )
    print(json.dumps({"fingerprint": record["fingerprint"], "fileCount": record["fileCount"]}, indent=2))
    return 0


def _apply(root: Path, expected: str, label: str) -> int:
    files = sorted(
        path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()
    )
    for path in capability_paths():
        rel = path.relative_to(REPO).as_posix()
        if rel not in files:
            path.unlink()
    for rel in files:
        target = REPO / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((root / rel).read_bytes())
    fingerprint = toolset_fingerprint()
    result = {
        "state": label,
        "fingerprint": fingerprint["aggregateSha256"],
        "expected": expected,
        "verified": fingerprint["aggregateSha256"] == expected,
        "fileCount": fingerprint["fileCount"],
    }
    print(json.dumps(result, indent=2))
    return 0 if result["verified"] else 1


def status_fingerprint() -> str:
    return toolset_fingerprint()["aggregateSha256"]


def use_v015() -> int:
    if not BASELINE_RECORD.exists():
        raise SystemExit("run build-baseline first")
    return _apply(BASELINE_DIR, read_json(BASELINE_RECORD)["fingerprint"], "v0.1.5")


def use_v016() -> int:
    if not SNAPSHOT_RECORD.exists():
        raise SystemExit("run snapshot first")
    return _apply(SNAPSHOT_DIR, read_json(SNAPSHOT_RECORD)["fingerprint"], "v0.1.6")


def status() -> int:
    fingerprint = toolset_fingerprint()
    baseline = read_json(BASELINE_RECORD) if BASELINE_RECORD.exists() else None
    snapshot_record = read_json(SNAPSHOT_RECORD) if SNAPSHOT_RECORD.exists() else None
    payload = {
        "currentFingerprint": fingerprint["aggregateSha256"],
        "fileCount": fingerprint["fileCount"],
        "isV015Baseline": bool(baseline and fingerprint["aggregateSha256"] == baseline["fingerprint"]),
        "isV016Snapshot": bool(
            snapshot_record and fingerprint["aggregateSha256"] == snapshot_record["fingerprint"]
        ),
        "baselineFingerprint": baseline["fingerprint"] if baseline else None,
        "snapshotFingerprint": snapshot_record["fingerprint"] if snapshot_record else None,
    }
    print(json.dumps(payload, indent=2))
    return 0


def main_() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["build-baseline", "snapshot", "status", "use"])
    parser.add_argument("target", nargs="?", choices=["v0.1.5", "v0.1.6"])
    args = parser.parse_args()
    if args.command == "build-baseline":
        return build_baseline()
    if args.command == "snapshot":
        return snapshot()
    if args.command == "status":
        return status()
    if args.command == "use":
        if args.target == "v0.1.5":
            return use_v015()
        if args.target == "v0.1.6":
            return use_v016()
        raise SystemExit("use requires v0.1.5 or v0.1.6")
    return 1


if __name__ == "__main__":
    raise SystemExit(main_())
