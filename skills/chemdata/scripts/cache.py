"""Versioned, hash-keyed deterministic cache for the ChemData tools (v0.1.6).

The cache exists for one reason: the same deterministic operation on the same bytes
must not be paid for twice -- neither in wall time nor, for an agent, in the tokens
needed to re-derive it.  It is deliberately small and dependency-free (stdlib only):

* key = ``sha256(canonical JSON of {"namespace", "version", "key"})``;
* layout = ``<root>/<namespace>/<key[:2]>/<key>.json``;
* root = ``$CHEMDATA_CACHE`` if set, else ``<repo>/_data/v016/cache``;
* writes are atomic (temp file in the same directory + ``os.replace``);
* every entry records the namespace, the version string and the key hash, so a
  parser/algorithm change must bump ``version`` to invalidate entries;
* ``get_or_compute`` is the one API the tool code should call:

    value, cache_hit = get_or_compute(namespace, version, key, builder)

The builder runs only on a miss.  Values must be JSON-serialisable; for binary
payloads (PNG page renders, for instance) the caller caches a base64 string or a
metadata object and re-materialises the file from it.

Why a version component is mandatory: caching a *derived* artefact is only sound while
the derivation is identical.  Pass a string that changes whenever the parser, the
backend library version, or the algorithm changes, e.g.
``f"render-v1+rdkit:{rdBase.rdkitVersion}"``.  An empty version raises ``ValueError``.

Isolation: ``stats``/``clear`` let the benchmark and the tests inspect or reset the
cache without touching the rest of the plugin.  Set ``CHEMDATA_CACHE_DISABLE=1`` to
turn reads and writes off entirely (the builder then always runs); this is what a
caller uses when it must measure cold behaviour.

CLI (diagnostics only; not a registered agent tool)::

    python cache.py stats
    python cache.py clear [--namespace docindex]
    python cache.py key --namespace render.molecule --version "render-v1" --key '{"smiles":"CCO"}'
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

SCHEMA = "chemdata.cache/1"
CACHE_DIRNAME = ("_data", "v016", "cache")
NAMESPACE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
DISABLE_ENV = "CHEMDATA_CACHE_DISABLE"

# Per-process counters.  A CLI invocation sees only its own counters; ``stats()``
# reports both these and the on-disk inventory so a benchmark can separate the two.
_PROCESS: dict[str, int] = {"hits": 0, "misses": 0, "writes": 0, "errors": 0, "corrupt": 0, "disabled": 0}


# ---------------------------------------------------------------------------
# Root / paths
# ---------------------------------------------------------------------------
def _repo_root() -> Path:
    """Find the plugin repo root (the directory containing ``skills/chemdata/scripts``)."""
    here = Path(__file__).resolve().parent
    for parent in (here, *here.parents):
        if (parent / "skills" / "chemdata" / "scripts").is_dir():
            return parent
    return here


def cache_root() -> Path:
    """Cache root: ``$CHEMDATA_CACHE`` if set, else ``<repo>/_data/v016/cache``."""
    override = os.environ.get("CHEMDATA_CACHE")
    if override:
        return Path(override).expanduser().resolve()
    return (_repo_root() / Path(*CACHE_DIRNAME)).resolve()


def enabled() -> bool:
    """False when ``CHEMDATA_CACHE_DISABLE`` is truthy."""
    value = os.environ.get(DISABLE_ENV, "").strip().lower()
    return value not in {"1", "true", "yes", "on"}


def _check_namespace(namespace: str) -> str:
    if not isinstance(namespace, str) or not namespace:
        raise ValueError("cache namespace must be a non-empty string")
    if not NAMESPACE_RE.match(namespace):
        raise ValueError(
            f"cache namespace {namespace!r} is not a safe path segment; "
            "use letters, digits, dot, dash or underscore"
        )
    return namespace


def _check_version(version: str) -> str:
    if not isinstance(version, str) or not version.strip():
        raise ValueError(
            "cache version must be a non-empty string; include the parser/algorithm version "
            "so a code change cannot reuse stale entries"
        )
    return version


# ---------------------------------------------------------------------------
# Key handling
# ---------------------------------------------------------------------------
def _canonical_bytes(payload: Any, *, what: str) -> bytes:
    try:
        text = json.dumps(
            payload,
            sort_keys=True,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        )
    except (TypeError, ValueError) as exc:
        raise TypeError(
            f"cache {what} must be JSON-serialisable (str/int/float/bool/None/list/dict); "
            f"got {type(payload).__name__}: {exc}"
        ) from exc
    return text.encode("utf-8")


def cache_key(namespace: str, version: str, key: Any) -> str:
    """Return the sha256 cache key for ``(namespace, version, key)``.

    Logically identical inputs give the same key regardless of dict insertion order.
    """
    _check_namespace(namespace)
    _check_version(version)
    material = _canonical_bytes({"namespace": namespace, "version": version, "key": key}, what="key")
    return hashlib.sha256(material).hexdigest()


def cache_path(namespace: str, version: str, key: Any) -> Path:
    """Absolute path of the entry file for ``(namespace, version, key)``."""
    _check_namespace(namespace)
    digest = cache_key(namespace, version, key)
    return cache_root() / namespace / digest[:2] / f"{digest}.json"


# ---------------------------------------------------------------------------
# Read / write
# ---------------------------------------------------------------------------
def _read_entry(namespace: str, version: str, digest: str) -> tuple[bool, Any]:
    path = cache_root() / namespace / digest[:2] / f"{digest}.json"
    try:
        raw = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, None
    except OSError:
        _PROCESS["errors"] += 1
        return False, None
    try:
        entry = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        _PROCESS["corrupt"] += 1
        return False, None
    if (
        not isinstance(entry, dict)
        or entry.get("schema") != SCHEMA
        or entry.get("namespace") != namespace
        or entry.get("version") != version
        or entry.get("key") != digest
        or "value" not in entry
    ):
        _PROCESS["corrupt"] += 1
        return False, None
    return True, entry["value"]


def _write_entry(namespace: str, version: str, digest: str, value: Any) -> None:
    """Atomically write one entry (temp file in the same directory + os.replace)."""
    entry = {
        "schema": SCHEMA,
        "namespace": namespace,
        "version": version,
        "key": digest,
        "createdAt": _utc_now(),
        "value": value,
    }
    data = json.dumps(entry, sort_keys=True, ensure_ascii=False, allow_nan=False).encode("utf-8")
    directory = cache_root() / namespace / digest[:2]
    directory.mkdir(parents=True, exist_ok=True)
    handle, temp_path = tempfile.mkstemp(prefix=f"{digest[:12]}.", suffix=".tmp", dir=str(directory))
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_path, directory / f"{digest}.json")
    except BaseException:
        try:
            os.unlink(temp_path)
        except OSError:
            pass
        raise
    _PROCESS["writes"] += 1


def _utc_now() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def get(namespace: str, version: str, key: Any) -> Any | None:
    """Return the cached value for ``(namespace, version, key)`` or ``None`` on a miss."""
    if not enabled():
        _PROCESS["disabled"] += 1
        return None
    _check_namespace(namespace)
    _check_version(version)
    digest = cache_key(namespace, version, key)
    hit, value = _read_entry(namespace, version, digest)
    if hit:
        _PROCESS["hits"] += 1
        return value
    _PROCESS["misses"] += 1
    return None


def put(namespace: str, version: str, key: Any, value: Any) -> str:
    """Store ``value`` under ``(namespace, version, key)`` and return the digest."""
    _check_namespace(namespace)
    _check_version(version)
    digest = cache_key(namespace, version, key)
    if not enabled():
        _PROCESS["disabled"] += 1
        return digest
    _canonical_bytes(value, what="value")  # fail before touching the disk
    try:
        _write_entry(namespace, version, digest, value)
    except OSError:
        _PROCESS["errors"] += 1
        return digest
    return digest


def get_or_compute(
    namespace: str,
    version: str,
    key: Any,
    builder: Callable[[], Any],
) -> tuple[Any, bool]:
    """Return ``(value, cache_hit)`` for ``(namespace, version, key)``.

    On a miss the builder runs, its return value is written atomically and returned with
    ``cache_hit=False``.  Builders must be deterministic and side-effect free for the
    cache to be sound; a raising builder propagates and caches nothing.
    """
    if not enabled():
        _PROCESS["disabled"] += 1
        return builder(), False
    _check_namespace(namespace)
    _check_version(version)
    digest = cache_key(namespace, version, key)
    hit, value = _read_entry(namespace, version, digest)
    if hit:
        _PROCESS["hits"] += 1
        return value, True
    _PROCESS["misses"] += 1
    value = builder()
    _canonical_bytes(value, what="value")  # fail before touching the disk
    try:
        _write_entry(namespace, version, digest, value)
    except OSError:
        # A read-only cache directory must never break the tool; report a miss-uncached.
        _PROCESS["errors"] += 1
    return value, False


def cached(namespace: str, version: str, key_fn: Callable[..., Any] | None = None):
    """Decorator form of :func:`get_or_compute`.

    ``key_fn(*args, **kwargs)`` builds the key; without it the positional and keyword
    arguments are used as the key (they must be JSON-serialisable).
    """

    def decorator(function: Callable[..., Any]):
        import functools

        @functools.wraps(function)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            if key_fn is not None:
                key = key_fn(*args, **kwargs)
            else:
                key = {"args": list(args), "kwargs": dict(sorted(kwargs.items()))}
            value, _hit = get_or_compute(namespace, version, key, lambda: function(*args, **kwargs))
            return value

        return wrapper

    return decorator


# ---------------------------------------------------------------------------
# Introspection
# ---------------------------------------------------------------------------
def stats() -> dict[str, Any]:
    """Return process counters plus the on-disk inventory (bytes, entries, namespaces)."""
    root = cache_root()
    namespaces: dict[str, dict[str, int]] = {}
    entries = 0
    total_bytes = 0
    if root.is_dir():
        for namespace_dir in sorted(root.iterdir()):
            if not namespace_dir.is_dir():
                continue
            count = 0
            size = 0
            for path in namespace_dir.glob("*/*.json"):
                try:
                    size += path.stat().st_size
                except OSError:
                    continue
                count += 1
            if count:
                namespaces[namespace_dir.name] = {"entries": count, "bytes": size}
            entries += count
            total_bytes += size
    hits = _PROCESS["hits"]
    misses = _PROCESS["misses"]
    return {
        "schema": SCHEMA,
        "root": str(root),
        "enabled": enabled(),
        "process": dict(_PROCESS),
        "hitRate": round(hits / (hits + misses), 4) if hits + misses else None,
        "entries": entries,
        "bytes": total_bytes,
        "namespaces": namespaces,
    }


def reset_process_stats() -> dict[str, int]:
    """Zero the in-process counters (used by the benchmark to measure one phase)."""
    snapshot = dict(_PROCESS)
    for key in _PROCESS:
        _PROCESS[key] = 0
    return snapshot


def clear(namespace: str | None = None) -> dict[str, Any]:
    """Remove cached entries (one namespace, or all) and return what was removed."""
    root = cache_root()
    removed = 0
    removed_bytes = 0
    if not root.is_dir():
        return {"root": str(root), "namespace": namespace, "removedEntries": 0, "removedBytes": 0}
    targets: list[Path]
    if namespace is None:
        targets = [path for path in root.iterdir() if path.is_dir()]
    else:
        _check_namespace(namespace)
        targets = [root / namespace]
    for target in targets:
        # Delete only regular ``*.json`` entry files under the known root; never follow
        # a path outside the cache root.
        resolved = target.resolve()
        if root not in resolved.parents and resolved != root:
            continue
        for path in sorted(resolved.glob("*/*.json")) if resolved.is_dir() else []:
            try:
                size = path.stat().st_size
                path.unlink()
                removed += 1
                removed_bytes += size
            except OSError:
                continue
        # Remove now-empty namespace directories.
        if resolved.is_dir():
            for directory in (resolved, *resolved.glob("*")):
                try:
                    if directory.is_dir() and not any(directory.iterdir()):
                        directory.rmdir()
                except OSError:
                    continue
        if namespace is not None:
            try:
                if resolved.is_dir() and not any(resolved.iterdir()):
                    resolved.rmdir()
            except OSError:
                pass
    return {"root": str(root), "namespace": namespace, "removedEntries": removed, "removedBytes": removed_bytes}


# ---------------------------------------------------------------------------
# Diagnostics CLI (not a registered agent tool)
# ---------------------------------------------------------------------------
def _emit(payload: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(payload, sort_keys=True, ensure_ascii=False) + "\n")


def _cli(argv: list[str]) -> int:
    import argparse

    parser = argparse.ArgumentParser(prog="cache.py", description="ChemData deterministic cache diagnostics")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("stats", help="print process counters and on-disk inventory")
    clear_parser = sub.add_parser("clear", help="delete cached entries")
    clear_parser.add_argument("--namespace", default=None)
    key_parser = sub.add_parser("key", help="print the cache key for an input")
    key_parser.add_argument("--namespace", required=True)
    key_parser.add_argument("--version", required=True)
    key_parser.add_argument("--key", required=True, help="JSON value used as the cache key input")
    path_parser = sub.add_parser("path", help="print the entry path for an input")
    path_parser.add_argument("--namespace", required=True)
    path_parser.add_argument("--version", required=True)
    path_parser.add_argument("--key", required=True, help="JSON value used as the cache key input")
    args = parser.parse_args(argv)
    try:
        if args.command == "stats":
            _emit({"ok": True, "tool": "cache", "command": "stats", "data": stats()})
        elif args.command == "clear":
            _emit({"ok": True, "tool": "cache", "command": "clear", "data": clear(args.namespace)})
        else:
            key_input = json.loads(args.key)
            if args.command == "key":
                digest = cache_key(args.namespace, args.version, key_input)
                _emit({"ok": True, "tool": "cache", "command": "key", "data": {"key": digest, "namespace": args.namespace, "version": args.version}})
            else:
                _emit({"ok": True, "tool": "cache", "command": "path", "data": {"path": str(cache_path(args.namespace, args.version, key_input))}})
    except (ValueError, TypeError, json.JSONDecodeError) as exc:
        _emit({"ok": False, "tool": "cache", "command": args.command, "error": {"code": "missing_input", "message": str(exc)}})
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli(sys.argv[1:]))
