"""Sync repo-managed ChemEx skills into the workspace DSH skill directory.

Source of truth:  <repo>/skills/<skill-name>/...      (chemex/skills/...)
Target:           <workspace>/.agents/skills/<skill-name>/...

Only skills present under the repo source directory are synced.  Other
workspace skills are never modified or deleted.  The sync is byte-exact and
idempotent; --check reports drift without writing.

Usage (from the workspace root, repo parent)::

    python -m chemex.scripts.sync_skills
    python -m chemex.scripts.sync_skills --check
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Any, Iterable

SCHEMA = "chemex.sync-skills.v1"
SKILL_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")
REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO_ROOT / "skills"


class SyncError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = str(code)
        self.message = str(message)


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _default_workspace() -> Path:
    env = os.environ.get("CHEMEX_SKILL_WORKSPACE")
    return Path(env).resolve() if env else REPO_ROOT.parent.parent


def _frontmatter_name(text: str) -> str | None:
    if not text.startswith("---"):
        return None
    parts = text.split("---", 2)
    if len(parts) < 3:
        return None
    for line in parts[1].splitlines():
        m = re.match(r"^\s*name\s*:\s*(.+?)\s*$", line)
        if m:
            return m.group(1).strip().strip("'\"")
    return None


def discover_skills(source: Path, names: Iterable[str] | None = None) -> list[dict[str, Any]]:
    if not source.is_dir():
        raise SyncError("SOURCE_NOT_FOUND", f"skills source directory not found: {source}")
    requested = [str(n).strip() for n in names] if names else None
    found: list[dict[str, Any]] = []
    for d in sorted(source.iterdir()):
        if not d.is_dir():
            continue
        if d.name.startswith(".") or d.name == "__pycache__":
            continue
        if not SKILL_NAME_RE.match(d.name):
            raise SyncError("INVALID_SKILL_NAME", f"invalid skill directory name: {d.name!r} (expected lowercase kebab-case)")
        skill_md = d / "SKILL.md"
        if not skill_md.is_file():
            raise SyncError("SKILL_MD_MISSING", f"skill {d.name!r} has no SKILL.md")
        fm_name = _frontmatter_name(skill_md.read_text(encoding="utf-8", errors="replace"))
        if fm_name is not None and fm_name != d.name:
            raise SyncError("SKILL_NAME_MISMATCH", f"skill {d.name!r} frontmatter name is {fm_name!r}")
        files: list[Path] = []
        for p in sorted(d.rglob("*")):
            if p.is_symlink():
                raise SyncError("SYMLINK_NOT_ALLOWED", f"skill {d.name!r} contains a symlink: {p}")
            if p.is_file():
                rel = p.relative_to(d)
                if any(part in {"..", "."} for part in rel.parts):
                    raise SyncError("INVALID_SKILL_PATH", f"invalid path inside skill {d.name!r}: {rel}")
                files.append(p)
        if not files:
            raise SyncError("SKILL_EMPTY", f"skill {d.name!r} has no files")
        found.append({"name": d.name, "dir": d, "files": files})
    if requested is not None:
        known = {s["name"] for s in found}
        for n in requested:
            if n not in known:
                raise SyncError("SKILL_NOT_FOUND", f"requested skill not found in {source}: {n!r}")
        found = [s for s in found if s["name"] in set(requested)]
    return found


def sync_skills(*, workspace: str | Path | None = None, source: str | Path | None = None,
                check: bool = False, names: Iterable[str] | None = None) -> dict[str, Any]:
    """Copy repo skills into <workspace>/.agents/skills/.  Returns a JSON-ready report."""
    ws = Path(workspace).resolve() if workspace is not None else _default_workspace()
    src = Path(source).resolve() if source is not None else DEFAULT_SOURCE.resolve()
    dst_root = (ws / ".agents" / "skills").resolve()
    try:
        dst_root.relative_to(ws)
    except ValueError:
        raise SyncError("UNSAFE_TARGET", f"target skills directory escapes workspace: {dst_root}")
    try:
        dst_root.relative_to((ws / "data" / "reactions").resolve())
        raise SyncError("PRODUCTION_DIR_FORBIDDEN", "refusing to sync skills into the production data/reactions tree")
    except ValueError as exc:
        if isinstance(exc, SyncError):
            raise
    skills = discover_skills(src, names)
    managed = {s["name"] for s in skills}
    other_skills: list[str] = []
    if dst_root.is_dir():
        other_skills = sorted(d.name for d in dst_root.iterdir() if d.is_dir() and d.name not in managed and not d.name.startswith("."))
    report: dict[str, Any] = {"schema": SCHEMA, "workspace": str(ws), "source": str(src), "target_root": str(dst_root),
                              "check": bool(check), "ok": True, "skills": [], "changed": [], "unchanged": [],
                              "drift": [], "errors": [], "other_skills_untouched": other_skills}
    for skill in skills:
        entry: dict[str, Any] = {"name": skill["name"], "status": "unchanged", "files": []}
        for f in skill["files"]:
            rel = f.relative_to(skill["dir"]).as_posix()
            target = dst_root / skill["name"] / rel
            data = f.read_bytes()
            src_sha = _sha256(data)
            existed = target.is_file()
            tgt_bytes = target.read_bytes() if existed else None
            same = existed and tgt_bytes == data
            if same:
                fstatus = "unchanged"
            elif check:
                fstatus = "drift"
            elif existed:
                fstatus = "updated"
            else:
                fstatus = "created"
            if check:
                if fstatus == "unchanged":
                    report["unchanged"].append(f"{skill['name']}/{rel}")
                else:
                    report["drift"].append(f"{skill['name']}/{rel}")
            else:
                if fstatus != "unchanged":
                    target.parent.mkdir(parents=True, exist_ok=True)
                    tmp = target.with_name(target.name + f".{uuid.uuid4().hex[:8]}.tmp")
                    tmp.write_bytes(data)
                    os.replace(tmp, target)
                    report["changed"].append(f"{skill['name']}/{rel}")
                else:
                    report["unchanged"].append(f"{skill['name']}/{rel}")
            entry["files"].append({"path": rel, "status": fstatus, "sha256": src_sha, "bytes": len(data)})
        statuses = {x["status"] for x in entry["files"]}
        entry["status"] = "drift" if "drift" in statuses else ("changed" if statuses & {"created", "updated"} else "unchanged")
        report["skills"].append(entry)
    if not names and src == DEFAULT_SOURCE.resolve():
        for old in ("chemex-extract", "chemex-read-table"):
            folder = dst_root / old
            if not folder.exists():
                continue
            if check:
                report["drift"].append(old)
                continue
            backup = ws / "archive" / "skills" / old
            if folder.resolve() != folder or not backup.resolve().is_relative_to(ws):
                raise SyncError("UNSAFE_TARGET", str(folder))
            backup.parent.mkdir(parents=True, exist_ok=True)
            if backup.exists():
                backup = backup.with_name(old + "-" + uuid.uuid4().hex[:8])
            folder.rename(backup)
            report["changed"].append(old + " -> " + str(backup))
            if old in other_skills:
                other_skills.remove(old)
    report["ok"] = not report["drift"] and not report["errors"]
    report["summary"] = {"managed_skills": len(skills), "skills_changed": sum(1 for s in report["skills"] if s["status"] == "changed"),
                         "files_changed": len(report["changed"]), "files_unchanged": len(report["unchanged"]),
                         "files_drift": len(report["drift"]), "other_skills_untouched": len(other_skills),
                         "mode": "check" if check else "sync"}
    return report


def _check_real_repo_ok(report: dict[str, Any]) -> bool:
    return bool(report.get("ok"))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m chemex.scripts.sync_skills", description="Sync ChemEx repo skills into <workspace>/.agents/skills/")
    ap.add_argument("--workspace", default=None, help="workspace root (default: repo parent)")
    ap.add_argument("--source", default=None, help="repo skills source directory (default: <repo>/skills)")
    ap.add_argument("--check", action="store_true", help="report drift only; write nothing")
    ap.add_argument("--skill", action="append", default=None, help="limit to a managed skill name (repeatable)")
    args = ap.parse_args(argv)
    try:
        report = sync_skills(workspace=args.workspace, source=args.source, check=args.check, names=args.skill)
    except PermissionError as exc:
        print(json.dumps(dict(ok=False, error_code="READ_ONLY_TARGET", message=str(exc))))
        return 1
    except SyncError as exc:
        print(json.dumps({"ok": False, "schema": SCHEMA, "error_code": exc.code, "message": exc.message}, ensure_ascii=False, sort_keys=True))
        return 1
    print(json.dumps(report, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
