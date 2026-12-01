"""Shared helpers for the ChemData benchmark harness (stdlib only).

Path conventions (all relative to the repo root):

    benchmark/fixtures/          read-mostly fixtures (nitrone-3plus2 is owned by another agent)
    benchmark/fixtures/recorded/ synthetic pipeline fixtures (NOT model results)
    benchmark/manifests/         contract-valid TaskSpec manifests
    benchmark/configs/           execution profiles B00..B05 + smoke-fixture
    benchmark/runs/<runId>/      run artefacts: manifest.json, run.json, raw/, predictions/, scores.json
    benchmark/reports/           generated reports
"""

from __future__ import annotations

import hashlib
import json
import os
import pathlib
import tempfile
from datetime import datetime, timezone

BENCH_ROOT = pathlib.Path(__file__).resolve().parent
REPO_ROOT = BENCH_ROOT.parent
FIXTURE_ROOT = BENCH_ROOT / "fixtures"
MANIFEST_ROOT = BENCH_ROOT / "manifests"
CONFIG_ROOT = BENCH_ROOT / "configs"
RUN_ROOT = BENCH_ROOT / "runs"
REPORT_ROOT = BENCH_ROOT / "reports"
CONTRACT_ROOT = REPO_ROOT / "contracts"

SCHEMA_VERSION = "0.1.0"


def utc_now() -> str:
    """ISO-8601 UTC timestamp with second precision (deterministic width)."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def load_json(path) -> object:
    return json.loads(pathlib.Path(path).read_text(encoding="utf-8"))


def dumps(obj) -> str:
    """Stable JSON text: no key sorting (authoring order is intentional), UTF-8, 2-space indent."""
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def save_json(path, obj) -> pathlib.Path:
    path = pathlib.Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps(obj), encoding="utf-8", newline="\n")
    return path


def canonical(obj) -> str:
    """Order-independent text used for equality/checksums, not for authored artefacts."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def sha256_file(path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_json(obj) -> str:
    return sha256_text(canonical(obj))


def rel(path) -> str:
    """Repo-relative POSIX path when possible, else the absolute path."""
    p = pathlib.Path(path).resolve()
    try:
        return p.relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return p.as_posix()


def resolve(path) -> pathlib.Path:
    """Resolve a repo-relative or absolute path string."""
    p = pathlib.Path(path)
    return p if p.is_absolute() else (REPO_ROOT / p)


def ensure_dir(path) -> pathlib.Path:
    p = pathlib.Path(path)
    p.mkdir(parents=True, exist_ok=True)
    return p


def deep_merge(base: dict, override: dict) -> dict:
    """Recursively merge `override` into `base` (override wins); returns a new dict."""
    out = dict(base)
    for k, v in override.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def temp_dir(prefix: str) -> pathlib.Path:
    return pathlib.Path(tempfile.mkdtemp(prefix=prefix))


def tail(text: str | None, limit: int = 800) -> str:
    if not text:
        return ""
    text = text.strip()
    return text[-limit:]


def env_snapshot() -> dict:
    return {
        "python": os.sys.version.split()[0],
        "platform": os.sys.platform,
    }
