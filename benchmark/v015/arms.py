"""V0.1.5 arm definitions and the frozen toolset fingerprint.

Arms are unchanged from V0.1.4 (same patch overlays, same model, same permission preset); what
changes between the baseline and the optimized sweep is the *repository toolset fingerprint*
recorded here, so a run cannot silently mix two plugin states.

``toolset_fingerprint()`` hashes every file that can change agent capability:
``skills/chemdata/**`` (skill + scripts), ``src/tools.js`` (host tool registrations) and
``src/python.js`` (the Python gateway).  The baseline sweep runs before any V0.1.5 edit; the
optimized sweep runs after, and both fingerprints are written into every run manifest.
"""
from __future__ import annotations

import hashlib
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

ARMS = {
    "B01": {
        "configId": "B01",
        "title": "No ChemData skill, no ChemData tools (generic coding agent)",
        "patches": ["benchmark/v012/autonomous/b01-no-chemdata.patch.yml"],
        "skill": False,
        "tools": False,
    },
    "B02": {
        "configId": "B02",
        "title": "ChemData skill + ChemData tools",
        "patches": [],
        "skill": True,
        "tools": True,
    },
}

MODEL = {
    "provider": "opencode-go",
    "modelId": "deepseek-v4.1-flash",
    "temperature": 0,
    "reasoningEffort": "low",
}

PERMISSION_MODE = "workspace-write"
WRAPPER = REPO / "scripts" / "benchmark" / "v014-dsh-wrapper.cmd"

DEFAULT_TIMEOUT_SECONDS = 2400
DOC_TIMEOUT_SECONDS = 3600
DEFAULT_CONCURRENCY = 4
BACKOFF_SECONDS = (45, 120, 240)

FINGERPRINT_PATTERNS = (
    "src/tools.js",
    "src/python.js",
    "skills/chemdata/SKILL.md",
    "skills/chemdata/VERSION",
)


def _files() -> list[Path]:
    files = [REPO / pattern for pattern in FINGERPRINT_PATTERNS]
    files.extend(sorted((REPO / "skills" / "chemdata" / "scripts").glob("*.py")))
    files.extend(sorted((REPO / "skills" / "chemdata" / "references").glob("*.md")))
    files.extend(sorted((REPO / "skills" / "chemdata" / "lessons").glob("*.md")))
    return [path for path in files if path.is_file()]


def toolset_fingerprint() -> dict:
    digest = hashlib.sha256()
    entries = []
    for path in sorted(_files()):
        data = path.read_bytes()
        file_hash = hashlib.sha256(data).hexdigest()
        rel = path.relative_to(REPO).as_posix()
        entries.append({"path": rel, "sha256": file_hash, "bytes": len(data)})
        digest.update(rel.encode("utf-8") + b"\0" + file_hash.encode("ascii") + b"\0")
    return {"aggregateSha256": digest.hexdigest(), "fileCount": len(entries), "files": entries}


def repo_head() -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return result.stdout.strip() or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def worktree_dirty() -> bool:
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=str(REPO),
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        return bool(result.stdout.strip())
    except Exception:  # noqa: BLE001
        return True
