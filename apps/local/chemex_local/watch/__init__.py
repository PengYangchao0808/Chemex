"""Watcher layer (W1-A): inbox de-bounce and atomic claim before import.

``InboxWatcher`` is the deterministic unit (``scan_once``); ``awatch`` is the
long-running async loop used by ``chemex-local serve --watch`` and the DSH bridge.
"""

from __future__ import annotations

from .inbox import (
    DEFAULT_DEBOUNCE_SECONDS,
    IGNORED_SUFFIXES,
    InboxWatcher,
    awatch,
    is_complete_candidate,
)

__all__ = [
    "DEFAULT_DEBOUNCE_SECONDS",
    "IGNORED_SUFFIXES",
    "InboxWatcher",
    "awatch",
    "is_complete_candidate",
]
