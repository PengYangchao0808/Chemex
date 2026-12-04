"""Seal the reference answers away from the agent-readable tree during blind runs.

The DSH file sandbox confines *writes* to the task workspace; it does not confine reads, so an agent
running in this environment can technically read ``_data/**/GT_*.json``.  The V0.1.5 protocol relied
on auditing tool-call traces for gold reads.  V0.1.6 adds a second, independent barrier: before a
blind arm the reference files are moved out of the repository to a randomly named directory under
the system temp dir, and they are restored (sha256-verified) before scoring.

This is *not* OS-level isolation and must not be described as such: the agent could still find the
temp directory by searching the filesystem.  It removes the obvious path, and the trace audit
remains the primary evidence.  The seal manifest (inside ``tmp/``) records names and hashes only,
never the answers themselves.

Usage::

    python -X utf8 -m benchmark.v016.blind_protocol seal --phase e00-blind
    python -X utf8 -m benchmark.v016.blind_protocol status
    python -X utf8 -m benchmark.v016.blind_protocol restore
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import secrets
import tempfile
from pathlib import Path

from benchmark.v015.common import REPO, utc_now, write_json
from benchmark.v016.common import DATA_V016

STATE = REPO / "tmp" / "v016-gold-seal"
MANIFEST = STATE / "SEAL.json"
SEAL_PATHS = [
    "_data/v015/chemeagle/extracted/GT",
    "_data/v015/derived",
    "_data/v015/openchemie/r_group_resolution_data.json",
    "_data/v015/openchemie/reaxys_data.json",
    "benchmark/reports/v015",
    "benchmark/datasets/v015",
]


def _tree_hashes(root: Path) -> dict[str, str]:
    hashes: dict[str, str] = {}
    if root.is_file():
        hashes[root.name] = hashlib.sha256(root.read_bytes()).hexdigest()
        return hashes
    for path in sorted(root.rglob("*")):
        if path.is_file():
            hashes[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def _move_targets() -> list[Path]:
    targets = []
    for rel in SEAL_PATHS:
        path = REPO / rel
        if path.exists():
            targets.append(path)
    return targets


def seal(phase: str) -> int:
    if MANIFEST.exists():
        raise SystemExit("already sealed; run restore first")
    STATE.mkdir(parents=True, exist_ok=True)
    token = secrets.token_hex(8)
    target = Path(tempfile.gettempdir()) / f"chemex-v016-sealed-{token}"
    target.mkdir(parents=True, exist_ok=False)
    record = {
        "schema": "chemex.v016.gold-seal/1",
        "createdAt": utc_now(),
        "phase": phase,
        "sealedDir": str(target),
        "entries": [],
        "note": (
            "the sealed directory is outside the repository; this is an extra barrier, not OS-level "
            "isolation — the agent runs with full read access and could search the temp dir, so the "
            "tool-call trace audit remains the primary evidence"
        ),
    }
    for path in _move_targets():
        rel = path.relative_to(REPO).as_posix()
        destination = target / rel
        destination.parent.mkdir(parents=True, exist_ok=True)
        hashes = _tree_hashes(path)
        shutil.move(str(path), str(destination))
        record["entries"].append({"path": rel, "files": len(hashes), "sha256": hashes})
    write_json(MANIFEST, record)
    print(
        json.dumps(
            {
                "sealed": len(record["entries"]),
                "files": sum(item["files"] for item in record["entries"]),
                "phase": phase,
            },
            indent=2,
        )
    )
    return 0


def restore() -> int:
    if not MANIFEST.exists():
        print("nothing sealed")
        return 0
    record = json.loads(MANIFEST.read_text(encoding="utf-8"))
    source_root = Path(record["sealedDir"])
    problems = []
    for entry in record["entries"]:
        rel = entry["path"]
        source = source_root / rel
        destination = REPO / rel
        if not source.exists():
            problems.append(f"missing sealed copy: {rel}")
            continue
        if destination.exists():
            shutil.rmtree(destination) if destination.is_dir() else destination.unlink()
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(source), str(destination))
        hashes = _tree_hashes(destination)
        if hashes != entry["sha256"]:
            problems.append(f"sha256 mismatch after restore: {rel}")
    result = {
        "restored": len(record["entries"]),
        "problems": problems,
        "verified": not problems,
    }
    if not problems:
        MANIFEST.unlink()
        try:
            shutil.rmtree(source_root)
        except OSError:
            pass
    print(json.dumps(result, indent=2))
    return 0 if not problems else 1


def status() -> int:
    payload = {
        "sealed": MANIFEST.exists(),
        "manifest": json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else None,
        "presentPaths": [rel for rel in SEAL_PATHS if (REPO / rel).exists()],
    }
    print(json.dumps(payload, indent=2)[:2000])
    return 0


def main_() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["seal", "restore", "status"])
    parser.add_argument("--phase", default="blind")
    args = parser.parse_args()
    if args.command == "seal":
        return seal(args.phase)
    if args.command == "restore":
        return restore()
    return status()


if __name__ == "__main__":
    raise SystemExit(main_())
