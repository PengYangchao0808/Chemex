"""Inbox watcher: turn a dropped V1 package into an idempotent import.

TASKBOOK 3.1: the extraction agent writes a temp file and atomically renames it
into ``inbox/``; the same ``import_id`` replays idempotently. The watcher must
therefore

* ignore anything that is not a finished ``<id>.json`` (``.tmp``, ``.part``,
  ``~`` and hidden files are still being written);
* debounce on file age so a slow copy is not read mid-write;
* atomically rename the file into ``inbox/imported/`` *before* importing, so two
  watcher passes can never import the same file twice;
* hand the imported file to ``import_v1_package``, which is itself idempotent.

``awatch()`` is the async loop (``watchfiles`` when available, polling otherwise);
``InboxWatcher.scan_once()`` is the deterministic unit the tests drive.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, AsyncIterator, Callable

__all__ = [
    "DEFAULT_DEBOUNCE_SECONDS",
    "IGNORED_SUFFIXES",
    "InboxWatcher",
    "awatch",
    "is_complete_candidate",
]

DEFAULT_DEBOUNCE_SECONDS = 0.25
#: Suffixes that mean "still being written" (or not a package at all).
IGNORED_SUFFIXES = (".tmp", ".temp", ".part", ".partial", ".crdownload", ".swp", "~", ".lock")

Handler = Callable[[Path], Any]


def is_complete_candidate(path: Path, *, debounce_seconds: float, now: float | None = None) -> bool:
    """True when *path* is a finished ``<id>.json`` package that may be imported."""
    if not path.is_file():
        return False
    name = path.name
    if name.startswith("."):
        return False
    if any(name.endswith(suffix) for suffix in IGNORED_SUFFIXES):
        return False
    if path.suffix.lower() != ".json":
        return False
    if path.stat().st_size == 0:
        return False
    age = (time.time() if now is None else now) - path.stat().st_mtime
    return age >= debounce_seconds


@dataclass
class InboxWatcher:
    """Poll one paper's ``inbox/`` and import finished packages."""

    workspace: Any
    ref: dict[str, str]
    handler: Handler
    debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS
    processed: list[dict[str, Any]] = field(default_factory=list)

    @property
    def inbox_dir(self) -> Path:
        return self.workspace.inbox_dir(self.ref["project_id"], self.ref["paper_id"])

    @property
    def imported_dir(self) -> Path:
        return self.inbox_dir / "imported"

    def candidates(self) -> list[Path]:
        if not self.inbox_dir.is_dir():
            return []
        return sorted(
            path
            for path in self.inbox_dir.iterdir()
            if is_complete_candidate(path, debounce_seconds=self.debounce_seconds)
        )

    def claim_file(self, path: Path) -> Path:
        """Atomically move a finished package out of the inbox.

        ``os.replace`` within one directory tree is atomic, so a second watcher
        pass (or a second process) cannot pick the same file up.
        """
        self.imported_dir.mkdir(parents=True, exist_ok=True)
        target = self.imported_dir / path.name
        if target.exists():
            target = self.imported_dir / f"{path.stem}.{uuid.uuid4().hex[:8]}{path.suffix}"
        os.replace(path, target)
        return target

    def scan_once(self) -> list[dict[str, Any]]:
        """Import every finished package currently in the inbox."""
        results: list[dict[str, Any]] = []
        for path in self.candidates():
            claimed = self.claim_file(path)
            try:
                value = self.handler(claimed)
            except Exception as error:  # a bad package must not kill the watcher
                failed_dir = self.inbox_dir / "failed"
                failed_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(claimed), failed_dir / claimed.name)
                results.append({"file": claimed.name, "ok": False, "error": f"{type(error).__name__}: {error}"})
                self.processed.append(results[-1])
                continue
            record = {"file": claimed.name, "ok": True, "result": value}
            results.append(record)
            self.processed.append(record)
        return results


async def awatch(
    workspace: Any,
    ref: dict[str, str],
    handler: Handler,
    *,
    debounce_seconds: float = DEFAULT_DEBOUNCE_SECONDS,
    poll_seconds: float = 0.5,
) -> AsyncIterator[dict[str, Any]]:
    """Async generator yielding one record per imported inbox package.

    Uses ``watchfiles`` when it is installed and falls back to polling the
    directory, so the behaviour is identical (just slower) in a minimal install.
    """
    watcher = InboxWatcher(workspace, ref, handler, debounce_seconds=debounce_seconds)
    for record in watcher.scan_once():
        yield record

    inbox = watcher.inbox_dir
    inbox.mkdir(parents=True, exist_ok=True)
    try:
        import watchfiles
    except ImportError:  # pragma: no cover - watchfiles is a declared dependency
        watchfiles = None  # type: ignore[assignment]

    if watchfiles is not None:
        async for _changes in watchfiles.awatch(str(inbox), stop_event=None):
            for record in watcher.scan_once():
                yield record
            await asyncio.sleep(0)
        return

    while True:  # pragma: no cover - polling fallback
        await asyncio.sleep(poll_seconds)
        for record in watcher.scan_once():
            yield record
