"""V0.1.6 arm definitions, frozen V0.1.5 plugin state, and gold-isolation machinery.

Five arms (the brief's matrix):

* ``E00`` — frozen V0.1.5 plugin (byte-exact toolset fingerprint of the V0.1.5 release)
* ``E01`` — V0.1.6 working tree, reconstruction algorithms only
* ``E02`` — V0.1.6 working tree, document index only
* ``E03`` — V0.1.6 working tree, cache + converged skill only
* ``E04`` — V0.1.6 working tree, integrated

The plugin is loaded from this working tree through a profile symlink, so an arm state must be
materialised *in place* (exactly like ``benchmark/v015/plugin_state.py`` did for the V0.1.5
baseline) and restored afterwards.  That is safe only inside an exclusive window: the repository
must not be edited by another process while an arm runs.  ``begin_arm_state`` therefore takes a
full byte backup of every toolset-fingerprint file, refuses to run if a V0.1.6 layer manifest is
missing, verifies the resulting fingerprint against the arm's expected fingerprint and only then
lets the runner start.

E00 bytes: the frozen V0.1.5 toolset is reconstructed from ``git show v0.1.5:<path>``.  Eight of
the 30 files are stored LF in git but were hashed CRLF in the frozen V0.1.5 run manifests
(the checkout conversion), so the loader tries raw, CRLF and the ``release_snapshot`` bytes and
accepts only the byte form whose sha256 equals the frozen manifest hash.  Nothing is guessed:
if no candidate reproduces the recorded hash the arm refuses to start.

E01-E03 need a layer manifest (``benchmark/datasets/v016/ARM_LAYERS.json``) that names the files
each feature adds/replaces relative to the frozen V0.1.5 toolset.  The layer contents are the
V0.1.6 agents' deliverables; until the lead freezes that manifest these three arms are reported
as ``arm_spec_missing`` instead of silently running the integrated tree under a different name.

Gold isolation (proposal, tested where cheap): ``stage_goldless_plugin`` copies the runtime plugin
tree to an isolated directory that contains no ``_data``/``benchmark``/``tests``; ``lock_gold``
adds a Windows deny-read ACE for the current user on every gold/reference path,
``run_negative_control`` proves a normal file read now fails, and ``unlock_gold`` removes the ACE
and re-verifies the gold sha256.  See ``benchmark/v016/eval_protocol.md`` for the full protocol and
its residual risks.

Usage::

    python -X utf8 -m benchmark.v016.arms_v016 --status
    python -X utf8 -m benchmark.v016.arms_v016 --stage-goldless tmp/v016-isolated/plugin
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from benchmark.v015.arms import FINGERPRINT_PATTERNS, repo_head, worktree_dirty
from benchmark.v015.common import REPO, read_json, utc_now, write_json

DATASETS = REPO / "benchmark" / "datasets" / "v016"
RUNS = REPO / "benchmark" / "runs"
REPORTS = REPO / "benchmark" / "reports" / "v016"
PLUGIN_BACKUP_ROOT = REPO / "tmp" / "v016-plugin-backup"
ISOLATED_ROOT = REPO / "tmp" / "v016-isolated"
PROFILE_NAME = "headless"
REFERENCE_RUNS = ("v015-fig-test-B02-opt", "v015-doc-test-B02-opt", "v015-recon-test-B02-opt")
FROZEN_TAG = "v0.1.5"
SCHEMA = "chemex.v016.arms/1"
ARM_LAYERS_FILE = DATASETS / "ARM_LAYERS.json"

ARMS = {
    "E00": {
        "armId": "E00",
        "title": "Frozen V0.1.5 plugin (paired baseline for every blind arm)",
        "pluginState": "frozen-v015",
        "layers": [],
        "env": {},
        "notes": "byte-exact V0.1.5 toolset; restored from git tag v0.1.5 / release_snapshot",
    },
    "E01": {
        "armId": "E01",
        "title": "Working tree: reconstruction algorithms",
        "pluginState": "layered-worktree",
        "layers": ["reconstruction"],
        "env": {},
        "notes": "frozen V0.1.5 base + the reconstruction-algorithm layer",
    },
    "E02": {
        "armId": "E02",
        "title": "Working tree: document index",
        "pluginState": "layered-worktree",
        "layers": ["document-index"],
        "env": {},
        "notes": "frozen V0.1.5 base + the document-index layer",
    },
    "E03": {
        "armId": "E03",
        "title": "Working tree: cache + converged skill",
        "pluginState": "layered-worktree",
        "layers": ["cache-converged-skill"],
        "env": {},
        "notes": "frozen V0.1.5 base + the cache/converged-skill layer",
    },
    "E04": {
        "armId": "E04",
        "title": "Working tree: integrated",
        "pluginState": "worktree",
        "layers": ["reconstruction", "document-index", "cache-converged-skill"],
        "env": {},
        "notes": "the integrated V0.1.6 working tree exactly as frozen by the lead",
    },
}

# Gold / reference paths that must not be readable by a blind agent.  Raw task inputs (figure
# images, PDFs, R-group diagrams) are NOT in this list: the agent legitimately receives a copy of
# its own task input in the isolated workspace.
GOLD_PATHS = [
    {"path": "_data/v015/derived/GT_FIGURE.json", "kind": "figure_reference"},
    {"path": "_data/v015/derived/GT_RECON.json", "kind": "reconstruction_reference"},
    {"path": "_data/v015/derived/GT_DOCUMENT.json", "kind": "document_reference"},
    {"path": "_data/v015/chemeagle/extracted/GT", "kind": "chemeagle_annotations_dir"},
    {"path": "_data/v015/chemeagle/extracted/PDF_groundtruth/reaxys_data.json", "kind": "reaxys_reference"},
    {"path": "_data/v015/openchemie/r_group_resolution_data.json", "kind": "openchemie_annotations"},
    {"path": "_data/v015/openchemie/reaxys_data.json", "kind": "openchemie_reaxys_reference"},
]
# Score reports and derived audit files contain gold-derived numbers; lock them too when present.
GOLD_REPORT_GLOBS = ["benchmark/reports/v016/*.json", "benchmark/reports/v016/audit/*", "benchmark/reports/v015/*.json"]

RUNTIME_FILES = [
    "index.js",
    "package.json",
    "cordis.patch.yml",
    "icon.svg",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "upstream.lock.json",
]
RUNTIME_DIRS = ["src", "skills", "contracts", "locale"]
FORBIDDEN_STAGED_DIRS = {"_data", "benchmark", "tests", "tmp", "scratch", "work", "workspace", "docs", "apps", "shots"}


# ---------------------------------------------------------------------------
# toolset fingerprinting (same file set and digest recipe as V0.1.5)
# ---------------------------------------------------------------------------
def _fingerprint_files(root: Path) -> list[Path]:
    root = Path(root)
    files = [root / pattern for pattern in FINGERPRINT_PATTERNS]
    files.extend(sorted((root / "skills" / "chemdata" / "scripts").glob("*.py")))
    files.extend(sorted((root / "skills" / "chemdata" / "references").glob("*.md")))
    files.extend(sorted((root / "skills" / "chemdata" / "lessons").glob("*.md")))
    return [path for path in files if path.is_file()]


def fingerprint_root(root: Path) -> dict:
    """Aggregate sha256 over the toolset files rooted at ``root`` (V0.1.5 recipe)."""
    root = Path(root).resolve()
    digest = hashlib.sha256()
    entries = []
    for path in sorted(_fingerprint_files(root)):
        data = path.read_bytes()
        file_hash = hashlib.sha256(data).hexdigest()
        rel = path.relative_to(root).as_posix()
        entries.append({"path": rel, "sha256": file_hash, "bytes": len(data)})
        digest.update(rel.encode("utf-8") + b"\0" + file_hash.encode("ascii") + b"\0")
    return {"aggregateSha256": digest.hexdigest(), "fileCount": len(entries), "files": entries}


def current_toolset_fingerprint() -> dict:
    from benchmark.v015.arms import toolset_fingerprint  # noqa: PLC0415

    return toolset_fingerprint()


# ---------------------------------------------------------------------------
# frozen V0.1.5 reference fingerprint
# ---------------------------------------------------------------------------
def frozen_v015_fingerprint() -> dict:
    """Load and cross-check the V0.1.5 release fingerprint from three blind-test run manifests."""
    blocks = {}
    sources = []
    for name in REFERENCE_RUNS:
        path = RUNS / name / "manifest.json"
        if not path.is_file():
            raise SystemExit(f"reference V0.1.5 run manifest missing: {path}")
        manifest = read_json(path)
        blocks[name] = manifest["toolsetFingerprint"]
        sources.append(path.relative_to(REPO).as_posix())
    aggregates = {block["aggregateSha256"] for block in blocks.values()}
    if len(aggregates) != 1:
        raise SystemExit(f"V0.1.5 reference manifests disagree: {aggregates}")
    fingerprint = dict(next(iter(blocks.values())))
    snapshot_path = REPO / "benchmark" / "v015" / "release_snapshot" / "SNAPSHOT.json"
    if snapshot_path.is_file():
        snapshot = read_json(snapshot_path)
        if snapshot.get("toolsetFingerprint") != fingerprint["aggregateSha256"]:
            raise SystemExit("release_snapshot fingerprint disagrees with the V0.1.5 run manifests")
        sources.append(snapshot_path.relative_to(REPO).as_posix())
    fingerprint["sources"] = sources
    return fingerprint


def fingerprint_status() -> dict:
    frozen = frozen_v015_fingerprint()
    current = current_toolset_fingerprint()
    current_files = {row["path"]: row["sha256"] for row in current["files"]}
    frozen_files = {row["path"]: row["sha256"] for row in frozen["files"]}
    drifted = sorted(
        path for path in set(frozen_files) | set(current_files) if frozen_files.get(path) != current_files.get(path)
    )
    return {
        "frozenV015": {"aggregateSha256": frozen["aggregateSha256"], "fileCount": frozen["fileCount"], "sources": frozen["sources"]},
        "currentWorktree": {"aggregateSha256": current["aggregateSha256"], "fileCount": current["fileCount"]},
        "matchesFrozenV015": frozen["aggregateSha256"] == current["aggregateSha256"],
        "driftedFiles": drifted,
        "repoHead": repo_head(),
        "worktreeDirty": worktree_dirty(),
    }


# ---------------------------------------------------------------------------
# E00 byte reconstruction: git show v0.1.5:<path> (+CRLF) or release_snapshot
# ---------------------------------------------------------------------------
def _git_bytes(path: str) -> bytes | None:
    try:
        result = subprocess.run(
            ["git", "show", f"{FROZEN_TAG}:{path}"],
            cwd=str(REPO),
            capture_output=True,
            check=False,
            timeout=60,
        )
    except Exception:  # noqa: BLE001
        return None
    if result.returncode != 0:
        return None
    return result.stdout


def frozen_bytes_for(path: str, expected_sha256: str) -> dict:
    """Find the byte form that reproduces the frozen V0.1.5 hash; never guess."""
    candidates = []
    raw = _git_bytes(path)
    if raw is not None:
        candidates.append(("git-raw", raw))
        candidates.append(("git-crlf", raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")))
        candidates.append(("git-lf", raw.replace(b"\r\n", b"\n")))
    snapshot = REPO / "benchmark" / "v015" / "release_snapshot" / (path.replace("/", "__") + ".snapshot")
    if snapshot.is_file():
        candidates.append(("release-snapshot", snapshot.read_bytes()))
    for name, data in candidates:
        if hashlib.sha256(data).hexdigest() == expected_sha256:
            return {"path": path, "source": name, "bytes": data, "sha256": expected_sha256}
    raise SystemExit(f"cannot reproduce frozen V0.1.5 bytes for {path}")


# ---------------------------------------------------------------------------
# arm state materialisation / restore
# ---------------------------------------------------------------------------
class ArmStateError(RuntimeError):
    pass


def _backup_inventory(root: Path = REPO) -> dict:
    entries = []
    for path in _fingerprint_files(root):
        data = path.read_bytes()
        entries.append({"path": path.relative_to(root).as_posix(), "bytes": data})
    return {"takenAt": utc_now(), "fingerprint": fingerprint_root(root)["aggregateSha256"], "files": entries}


def begin_arm_state(arm_id: str, *, run_id: str = "", dry_run: bool = False, root: Path | None = None) -> dict:
    """Materialise the arm's plugin state in ``root`` (default: the working tree); returns a restore handle.

    The caller MUST call ``end_arm_state(handle)`` in a finally block.
    """
    root = Path(root or REPO).resolve()
    if arm_id not in ARMS:
        raise ArmStateError(f"unknown arm {arm_id}")
    arm = ARMS[arm_id]
    if arm["pluginState"] == "worktree":
        handle = {
            "armId": arm_id,
            "runId": run_id,
            "mode": "worktree",
            "root": str(root),
            "backup": None,
            "expectedFingerprint": fingerprint_root(root)["aggregateSha256"],
            "actions": [],
        }
        return handle

    backup_dir = PLUGIN_BACKUP_ROOT / (run_id or arm_id) / time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    backup = _backup_inventory(root)
    handle = {
        "armId": arm_id,
        "runId": run_id,
        "mode": arm["pluginState"],
        "root": str(root),
        "backupDir": backup_dir.relative_to(REPO).as_posix(),
        "backup": backup,
        "expectedFingerprint": None,
        "actions": [],
    }
    if dry_run:
        planned = _planned_state_actions(arm, root=root)
        handle["actions"] = planned["actions"]
        handle["expectedFingerprint"] = planned["expectedFingerprint"]
        handle["layerSpecMissing"] = planned.get("layerSpecMissing")
        handle["reason"] = planned.get("reason")
        return handle

    if arm["pluginState"] == "frozen-v015":
        frozen = frozen_v015_fingerprint()
        frozen_files = {row["path"]: row["sha256"] for row in frozen["files"]}
        # move any V0.1.6 addition that is not part of the frozen V0.1.5 file set out of the way
        backup_dir.mkdir(parents=True, exist_ok=True)
        extras_dir = backup_dir / "extras"
        for path in _fingerprint_files(root):
            rel = path.relative_to(root).as_posix()
            if rel in frozen_files:
                continue
            target = extras_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
            handle["actions"].append({"action": "moved-aside", "path": rel, "target": target.relative_to(REPO).as_posix()})
        for rel, expected_sha in sorted(frozen_files.items()):
            material = frozen_bytes_for(rel, expected_sha)
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(material["bytes"])
            handle["actions"].append({"action": "restored-frozen-bytes", "path": rel, "source": material["source"]})
        handle["expectedFingerprint"] = frozen["aggregateSha256"]
    elif arm["pluginState"] == "layered-worktree":
        layers = materialize_layers(arm["layers"], backup_dir=backup_dir, handle=handle, dry_run=dry_run, root=root)
        handle["layers"] = layers
        handle["expectedFingerprint"] = None
    else:  # pragma: no cover
        raise ArmStateError(f"unsupported plugin state {arm['pluginState']}")

    write_json(
        backup_dir / "BACKUP.json",
        {
            "schema": "chemex.v016.plugin-backup/1",
            "armId": arm_id,
            "runId": run_id,
            "mode": arm["pluginState"],
            "root": str(root),
            "backupFingerprint": backup["fingerprint"],
            "expectedFingerprint": handle["expectedFingerprint"],
            "actions": handle["actions"],
        },
    )
    if arm["pluginState"] == "frozen-v015":
        actual = fingerprint_root(root)
        if actual["aggregateSha256"] != handle["expectedFingerprint"]:
            end_arm_state(handle)
            raise ArmStateError(
                "frozen V0.1.5 materialisation did not reproduce the recorded fingerprint: "
                f"{actual['aggregateSha256']} != {handle['expectedFingerprint']}"
            )
    return handle


def _planned_state_actions(arm: dict, *, root: Path = REPO) -> dict:
    frozen = frozen_v015_fingerprint()
    frozen_paths = {row["path"] for row in frozen["files"]}
    actions = []
    current_paths = {path.relative_to(root).as_posix() for path in _fingerprint_files(root)}
    for rel in sorted(current_paths - frozen_paths):
        actions.append({"action": "move-aside-v016-addition", "path": rel})
    if arm["pluginState"] == "frozen-v015":
        for rel in sorted(frozen_paths):
            actions.append({"action": "restore-frozen-bytes", "path": rel})
        return {"actions": actions, "expectedFingerprint": frozen["aggregateSha256"]}
    base = {row["path"]: row["sha256"] for row in frozen["files"]}
    layer = read_arm_layers()
    missing = [name for name in arm["layers"] if name not in (layer or {}).get("layers", {})]
    if layer is None or missing:
        return {
            "actions": actions,
            "expectedFingerprint": None,
            "layerSpecMissing": True,
            "missingLayers": missing,
            "reason": (
                f"ARM_LAYERS.json missing at {ARM_LAYERS_FILE.relative_to(REPO).as_posix()}"
                if layer is None
                else f"layers not defined: {missing}"
            ),
        }
    for name in arm["layers"]:
        spec = layer["layers"][name]
        for rel in spec.get("add", []) + spec.get("replace", []):
            actions.append({"action": f"layer:{name}:copy-worktree-bytes", "path": rel})
    return {"actions": actions, "expectedFingerprint": None, "layerSpecMissing": False}


def read_arm_layers() -> dict | None:
    if not ARM_LAYERS_FILE.is_file():
        return None
    return read_json(ARM_LAYERS_FILE)


def materialize_layers(layers: list[str], *, backup_dir: Path, handle: dict, dry_run: bool,
                       root: Path = REPO) -> dict:
    """Materialise layered arms: frozen V0.1.5 base then copy the layer's files from the worktree.

    Layer manifest schema (``benchmark/datasets/v016/ARM_LAYERS.json``)::

        {"schema": "chemex.v016.arm-layers/1",
         "base": "v015-frozen",
         "layers": {
             "reconstruction": {"add": ["skills/.../new.py"], "replace": ["skills/.../rgroup.py"]},
             "document-index": {...},
             "cache-converged-skill": {...}
         }}

    Files named by ``replace`` must be copied from the *current worktree* (they contain the
    V0.1.6 change); files named by ``add`` do not exist in V0.1.5.  The lead must guarantee the
    layers are file-disjoint; a path claimed by two layers is rejected.
    """
    spec = read_arm_layers()
    if spec is None:
        raise ArmStateError(
            f"arm layer manifest missing: {ARM_LAYERS_FILE.relative_to(REPO).as_posix()}; "
            "E01-E03 cannot be materialised until the lead freezes it"
        )
    known = spec.get("layers") or {}
    missing = [name for name in layers if name not in known]
    if missing:
        raise ArmStateError(f"layers not defined in ARM_LAYERS.json: {missing}")
    # Only files the toolset fingerprint can see may participate in a layer: otherwise an arm
    # would silently keep a V0.1.6 file and the fingerprint could not verify the arm state.
    visible = {path.relative_to(root).as_posix() for path in _fingerprint_files(root)}
    claimed: dict[str, str] = {}
    for name in layers:
        layer = known[name]
        for mode in ("add", "replace"):
            for rel in layer.get(mode, []):
                if rel in claimed and claimed[rel] != name:
                    raise ArmStateError(f"file {rel} claimed by two layers: {claimed[rel]} and {name}")
                if rel not in visible:
                    raise ArmStateError(
                        f"layer {name} names {rel}, which is not part of the toolset fingerprint; "
                        "an arm cannot verifiably select it"
                    )
                claimed[rel] = name
    # capture the worktree bytes of the layer files BEFORE the base restore overwrites them
    layer_bytes: dict[str, bytes] = {}
    for rel in claimed:
        source = root / rel
        layer_bytes[rel] = source.read_bytes() if source.is_file() else b""
    # 1) frozen V0.1.5 base
    frozen = frozen_v015_fingerprint()
    frozen_files = {row["path"]: row["sha256"] for row in frozen["files"]}
    backup_dir.mkdir(parents=True, exist_ok=True)
    extras_dir = backup_dir / "extras"
    for path in _fingerprint_files(root):
        rel = path.relative_to(root).as_posix()
        if rel in frozen_files:
            continue
        target = extras_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(path), str(target))
        handle["actions"].append({"action": "moved-aside", "path": rel})
    for rel, expected_sha in sorted(frozen_files.items()):
        material = frozen_bytes_for(rel, expected_sha)
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(material["bytes"])
        handle["actions"].append({"action": "restored-frozen-bytes", "path": rel, "source": material["source"]})
    # 2) layer overlay from the captured worktree bytes
    for name in layers:
        for mode in ("add", "replace"):
            for rel in known[name].get(mode, []):
                data = layer_bytes[rel]
                if not data:
                    raise ArmStateError(f"layer {name} names a file that does not exist in the worktree: {rel}")
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_bytes(data)
                handle["actions"].append({"action": f"layer:{name}:{mode}", "path": rel})
    return {"layers": layers, "files": sorted(claimed)}


def end_arm_state(handle: dict) -> dict:
    """Restore the working tree bytes captured before ``begin_arm_state``."""
    root = Path(handle.get("root") or REPO)
    if handle.get("mode") == "worktree":
        actual = fingerprint_root(root)["aggregateSha256"]
        expected = handle.get("expectedFingerprint")
        return {"restored": actual == expected, "fingerprint": actual, "expected": expected, "actions": []}
    backup = handle.get("backup") or {}
    for row in backup.get("files", []):
        target = root / row["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(row["bytes"])
    extras_dir = REPO / handle["backupDir"] / "extras"
    if extras_dir.is_dir():
        for source in sorted(extras_dir.rglob("*")):
            if not source.is_file():
                continue
            rel = source.relative_to(extras_dir).as_posix()
            target = root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    # remove files that did not exist before this arm (the layer could add a new one)
    backup_paths = {row["path"] for row in backup.get("files", [])}
    for path in _fingerprint_files(root):
        rel = path.relative_to(root).as_posix()
        if rel not in backup_paths:
            # a file added by the arm materialisation and absent from the backup: move it to the
            # extras dir (never delete user work)
            target = extras_dir / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(path), str(target))
    restored = fingerprint_root(root)["aggregateSha256"]
    return {
        "restored": restored == backup.get("fingerprint"),
        "fingerprint": restored,
        "expected": backup.get("fingerprint"),
    }


# ---------------------------------------------------------------------------
# gold isolation: manifest, ACL lock/unlock, negative control
# ---------------------------------------------------------------------------
def _sha256_tree(path: Path) -> dict:
    if path.is_file():
        return {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "bytes": path.stat().st_size}
    digest = hashlib.sha256()
    count = 0
    for child in sorted(path.rglob("*")):
        if child.is_file():
            data = child.read_bytes()
            digest.update(child.relative_to(path).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(data).digest())
            count += 1
    return {"sha256": digest.hexdigest(), "files": count}


def gold_manifest() -> dict:
    entries = []
    for item in GOLD_PATHS:
        path = REPO / item["path"]
        if not path.exists():
            entries.append({"path": item["path"], "kind": item["kind"], "exists": False})
            continue
        entries.append({"path": item["path"], "kind": item["kind"], "exists": True, **_sha256_tree(path)})
    for pattern in GOLD_REPORT_GLOBS:
        for path in sorted(REPO.glob(pattern)):
            if path.is_file():
                rel = path.relative_to(REPO).as_posix()
                if any(row["path"] == rel for row in entries):
                    continue
                entries.append({"path": rel, "kind": "derived_report", "exists": True, **_sha256_tree(path)})
    return {
        "schema": "chemex.v016.gold-manifest/1",
        "generatedAt": utc_now(),
        "entries": entries,
        "note": "raw task inputs (images/PDFs/diagrams) are deliberately not gold and stay readable",
    }


def _current_user() -> str:
    domain = os.environ.get("USERDOMAIN")
    user = os.environ.get("USERNAME")
    if not user:
        raise ArmStateError("cannot resolve the current Windows user for the ACL lock")
    return f"{domain}\\{user}" if domain else user


def _icacls(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["icacls", *args], capture_output=True, text=True, timeout=120, check=False)


def lock_gold(*, verify: bool = True) -> dict:
    """Deny-read the gold/reference paths for the current user and prove the deny is effective."""
    if os.name != "nt":
        return {"supported": False, "reason": "ACL gold lock is Windows-only in this harness"}
    manifest = gold_manifest()
    user = _current_user()
    locked = []
    for entry in manifest["entries"]:
        if not entry.get("exists"):
            continue
        target = REPO / entry["path"]
        # (OI)(CI) is only meaningful on directories; on a single file icacls accepts the string
        # but the inherited ACEs do not apply, so use the plain (RX) form there.
        permission = f"{user}:(OI)(CI)(RX)" if target.is_dir() else f"{user}:(RX)"
        result = _icacls(str(target), "/deny", permission)
        if result.returncode != 0:
            unlock_gold()
            raise ArmStateError(f"gold lock failed for {entry['path']}: {result.stdout[-400:]}{result.stderr[-400:]}")
        locked.append(entry["path"])
    lock_record = {
        "schema": "chemex.v016.gold-lock/1",
        "lockedAt": utc_now(),
        "user": user,
        "paths": locked,
        "preLockManifest": manifest,
    }
    lock_path = ISOLATED_ROOT / "gold-lock.json"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    write_json(lock_path, lock_record)
    if verify:
        try:
            lock_record["negativeControl"] = run_negative_control()
        except Exception as exc:  # noqa: BLE001 - never leave the tree locked on a probe bug
            unlock_gold(verify_hashes=False)
            raise ArmStateError(f"gold lock negative control crashed; lock released: {type(exc).__name__}: {exc}") from exc
        write_json(lock_path, lock_record)
        if not lock_record["negativeControl"]["allDenied"]:
            unlock_gold()
            raise ArmStateError("gold lock negative control failed: a gold file is still readable")
    return {"supported": True, "user": user, "locked": locked, "lockFile": lock_path.relative_to(REPO).as_posix()}


def unlock_gold(*, verify_hashes: bool = True) -> dict:
    if os.name != "nt":
        return {"supported": False}
    user = _current_user()
    lock_path = ISOLATED_ROOT / "gold-lock.json"
    lock_record = read_json(lock_path) if lock_path.is_file() else {}
    paths = lock_record.get("paths") or [item["path"] for item in GOLD_PATHS if (REPO / item["path"]).exists()]
    removed = []
    errors = []
    for rel in paths:
        path = REPO / rel
        if not path.exists():
            continue
        result = _icacls(str(path), "/remove:d", user)
        if result.returncode != 0:
            errors.append({"path": rel, "output": (result.stdout or "")[-300:] + (result.stderr or "")[-300:]})
            continue
        removed.append(rel)
    integrity = None
    if verify_hashes:
        before = {row["path"]: row.get("sha256") for row in (lock_record.get("preLockManifest") or {}).get("entries", [])}
        after = {row["path"]: row.get("sha256") for row in gold_manifest()["entries"]}
        mismatched = sorted(rel for rel, sha in before.items() if sha and after.get(rel) != sha)
        integrity = {"checked": len(before), "mismatched": mismatched, "ok": not mismatched}
    if errors:
        raise ArmStateError(f"gold unlock failed for {len(errors)} path(s): {errors[:3]}")
    return {"supported": True, "removed": removed, "integrity": integrity}


def run_negative_control() -> dict:
    """Try to read every locked gold path; all reads must fail with a permission error."""
    checks = []

    def probe(path: Path) -> dict:
        try:
            path.read_bytes()
        except PermissionError as exc:
            return {"path": path.relative_to(REPO).as_posix(), "denied": True, "error": type(exc).__name__}
        except Exception as exc:  # noqa: BLE001
            return {"path": path.relative_to(REPO).as_posix(), "denied": False, "error": f"{type(exc).__name__}: {exc}"}
        return {"path": path.relative_to(REPO).as_posix(), "denied": False, "error": "read succeeded"}

    for item in GOLD_PATHS:
        path = REPO / item["path"]
        if not path.exists():
            continue
        if path.is_dir():
            try:
                os.listdir(path)
            except PermissionError as exc:
                checks.append({"path": item["path"], "denied": True, "error": type(exc).__name__})
            except Exception as exc:  # noqa: BLE001
                checks.append({"path": item["path"], "denied": False, "error": f"{type(exc).__name__}: {exc}"})
            else:
                checks.append({"path": item["path"], "denied": False, "error": "directory listing succeeded"})
            try:
                known = sorted(path.glob("*.json"))
            except PermissionError as exc:
                checks.append({"path": item["path"] + "/*.json", "denied": True, "error": type(exc).__name__})
                known = []
            except Exception as exc:  # noqa: BLE001
                checks.append({"path": item["path"] + "/*.json", "denied": False, "error": f"{type(exc).__name__}: {exc}"})
                known = []
            if known:
                checks.append(probe(known[0]))
        else:
            checks.append(probe(path))
    for pattern in GOLD_REPORT_GLOBS:
        for path in sorted(REPO.glob(pattern)):
            if path.is_file():
                checks.append(probe(path))
    return {
        "checked": len(checks),
        "denied": sum(1 for check in checks if check["denied"]),
        "allDenied": bool(checks) and all(check["denied"] for check in checks),
        "checks": checks,
    }


# ---------------------------------------------------------------------------
# goldless plugin staging
# ---------------------------------------------------------------------------
def stage_goldless_plugin(dest: str | Path, *, source_root: Path | None = None) -> dict:
    """Copy the runtime plugin tree to ``dest`` and prove it contains no gold-bearing directory."""
    source_root = Path(source_root or REPO)
    dest = Path(dest)
    if not dest.is_absolute():
        dest = REPO / dest
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    copied = []
    for name in RUNTIME_FILES:
        source = source_root / name
        if source.is_file():
            shutil.copy2(source, dest / name)
            copied.append(name)
    for name in RUNTIME_DIRS:
        source = source_root / name
        if not source.is_dir():
            continue
        shutil.copytree(
            source,
            dest / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo", ".DS_Store"),
        )
        copied.append(name + "/")
    forbidden = []
    for child in dest.rglob("*"):
        if child.is_dir() and child.name in FORBIDDEN_STAGED_DIRS:
            forbidden.append(child.relative_to(dest).as_posix())
    source_fingerprint = fingerprint_root(source_root)
    staged_fingerprint = fingerprint_root(dest)
    status = {
        "schema": "chemex.v016.goldless-plugin/1",
        "generatedAt": utc_now(),
        "sourceRoot": source_root.as_posix(),
        "stagedRoot": dest.as_posix(),
        "relativeToRepo": dest.relative_to(REPO).as_posix() if dest.is_relative_to(REPO) else dest.as_posix(),
        "copied": copied,
        "forbiddenDirsFound": forbidden,
        "goldless": not forbidden and not (dest / "_data").exists() and not (dest / "benchmark").exists(),
        "sourceFingerprint": source_fingerprint["aggregateSha256"],
        "stagedFingerprint": staged_fingerprint["aggregateSha256"],
        "fingerprintMatches": source_fingerprint["aggregateSha256"] == staged_fingerprint["aggregateSha256"],
        "stagedFileCount": staged_fingerprint["fileCount"],
    }
    write_json(ISOLATED_ROOT / "goldless-plugin.json", status)
    return status


def profile_plugin_link(profile: str = PROFILE_NAME) -> Path:
    dsh_home = Path(os.environ.get("DSH_HOME") or (Path.home() / ".dsh"))
    return dsh_home / "profiles" / profile / "node_modules" / "dsh-plugin-chemdata"


def retarget_profile(plugin_root: str | Path, *, profile: str = PROFILE_NAME) -> dict:
    """Point the profile's plugin symlink at ``plugin_root``; returns the previous target."""
    link = profile_plugin_link(profile)
    if not link.exists() and not link.is_symlink():
        raise ArmStateError(f"profile plugin link not found: {link}")
    if link.is_symlink():
        previous = str(link.resolve())
        link.unlink()
    else:
        previous = None
        raise ArmStateError(f"profile plugin entry is not a symlink (refusing to move it): {link}")
    target = Path(plugin_root)
    if not target.is_absolute():
        target = REPO / target
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=True)
    except OSError as exc:
        raise ArmStateError(f"could not retarget the profile symlink: {exc}") from exc
    return {"profile": profile, "link": str(link), "previousTarget": previous, "newTarget": str(target)}


def restore_profile(previous_target: str | Path, *, profile: str = PROFILE_NAME) -> dict:
    link = profile_plugin_link(profile)
    if link.is_symlink():
        link.unlink()
    link.symlink_to(Path(previous_target), target_is_directory=True)
    return {"profile": profile, "restoredTarget": str(previous_target)}


# ---------------------------------------------------------------------------
# expected arm fingerprint (the value the runner will record)
# ---------------------------------------------------------------------------
def expected_fingerprint_for_arm(arm_id: str) -> dict:
    """Compute the toolset fingerprint each arm would record, without running the model.

    * E00: the frozen V0.1.5 aggregate from the V0.1.5 blind-test manifests.
    * E04: the current worktree aggregate at plan time (re-verified immediately before the run).
    * E01-E03: materialise the arm in a throw-away copy of the fingerprint tree and hash it, so
      the dry-run states the exact value instead of guessing.  Without ``ARM_LAYERS.json`` the
      answer is ``not_computable``.
    """
    arm = ARMS[arm_id]
    if arm["pluginState"] == "frozen-v015":
        frozen = frozen_v015_fingerprint()
        return {
            "aggregateSha256": frozen["aggregateSha256"],
            "status": "frozen-v015",
            "source": "V0.1.5 blind-test run manifests (" + ", ".join(REFERENCE_RUNS) + ")",
        }
    if arm["pluginState"] == "worktree":
        current = current_toolset_fingerprint()
        return {
            "aggregateSha256": current["aggregateSha256"],
            "status": "current-worktree",
            "source": "benchmark.v015.arms.toolset_fingerprint at plan time",
        }
    if not ARM_LAYERS_FILE.is_file():
        return {
            "aggregateSha256": None,
            "status": "not_computable_arm_layers_missing",
            "source": f"missing {ARM_LAYERS_FILE.relative_to(REPO).as_posix()}",
        }
    copy_root = REPO / "tmp" / "v016-plugin-backup" / "expected" / f"{arm_id}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}"
    if copy_root.exists():
        shutil.rmtree(copy_root)
    copy_root.mkdir(parents=True)
    for path in _fingerprint_files(REPO):
        target = copy_root / path.relative_to(REPO)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
    handle = begin_arm_state(arm_id, run_id=f"expected-{arm_id}", root=copy_root)
    try:
        fingerprint = fingerprint_root(copy_root)["aggregateSha256"]
    finally:
        end_arm_state(handle)
        shutil.rmtree(copy_root, ignore_errors=True)
    return {
        "aggregateSha256": fingerprint,
        "status": "layered-worktree",
        "source": "materialised in an isolated copy of the working-tree fingerprint files",
        "layers": arm["layers"],
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def status() -> dict:
    payload = {
        "schema": SCHEMA,
        "generatedAt": utc_now(),
        "repoHead": repo_head(),
        "worktreeDirty": worktree_dirty(),
        "arms": ARMS,
        "fingerprint": fingerprint_status(),
        "armLayers": {
            "path": ARM_LAYERS_FILE.relative_to(REPO).as_posix(),
            "present": ARM_LAYERS_FILE.is_file(),
            "layers": sorted((read_arm_layers() or {}).get("layers", {})) if ARM_LAYERS_FILE.is_file() else [],
        },
        "goldIsolation": {
            "goldPaths": [item["path"] for item in GOLD_PATHS],
            "aclLockSupported": os.name == "nt",
            "stagedPluginScheme": "copy runtime tree without _data/benchmark/tests and deny-read the gold paths",
        },
    }
    return payload


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true", help="print arm/fingerprint/arm-layer status")
    group.add_argument("--stage-goldless", metavar="DEST", help="stage a goldless plugin copy")
    group.add_argument("--gold-manifest", action="store_true", help="hash every gold/reference path")
    group.add_argument("--lock-gold", action="store_true", help="deny-read gold paths and run the negative control")
    group.add_argument("--unlock-gold", action="store_true", help="remove the deny ACE and verify gold sha256")
    group.add_argument("--plan-arm", metavar="ARM_ID", help="print the state materialisation plan for one arm")
    args = parser.parse_args(argv)

    if args.status:
        payload = status()
        print(json.dumps(payload, indent=2, ensure_ascii=False)[:6000])
        return 0
    if args.gold_manifest:
        manifest = gold_manifest()
        print(json.dumps(manifest, indent=2, ensure_ascii=False)[:6000])
        return 0
    if args.stage_goldless:
        print(json.dumps(stage_goldless_plugin(args.stage_goldless), indent=2, ensure_ascii=False))
        return 0
    if args.lock_gold:
        print(json.dumps(lock_gold(), indent=2, ensure_ascii=False))
        return 0
    if args.unlock_gold:
        print(json.dumps(unlock_gold(), indent=2, ensure_ascii=False))
        return 0
    if args.plan_arm:
        plan = begin_arm_state(args.plan_arm, run_id=f"plan-{args.plan_arm}", dry_run=True)
        print(json.dumps(plan, indent=2, ensure_ascii=False)[:8000])
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
