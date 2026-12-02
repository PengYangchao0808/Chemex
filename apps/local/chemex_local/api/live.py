"""``GET R/live`` — committed-change streaming with a resume cursor.

TASKBOOK 3.3 protocol 5: a client reconnects with the last applied ``after_seq``;
the server replays the committed journal above that cursor. If the cursor cannot
be continued (client claims a future seq, or the journal is no longer contiguous
because a torn tail was recovered) the server sends a single ``resync`` event and
the client re-reads the paper snapshot instead of guessing.

Only **committed** changes are broadcast: the workspace notifies subscribers
after the journal line is durable (``workspace.store.append_guarded``).
"""

from __future__ import annotations

import asyncio
import threading
from typing import Any

from ..workspace import Workspace, live_event

__all__ = ["LiveHub", "backlog", "resync_event"]

#: Bound on a per-connection queue. A slow client is dropped and must resync
#: rather than growing server memory without limit.
MAX_QUEUE = 256


def resync_event(ref: dict[str, str], seq: int) -> dict[str, Any]:
    return {
        "project_id": ref["project_id"],
        "paper_id": ref["paper_id"],
        "seq": seq,
        "kind": "resync",
        "reaction_ids": [],
        "event_ids": [],
    }


def backlog(workspace: Workspace, ref: dict[str, str], after_seq: int) -> dict[str, Any]:
    """Replay committed events after *after_seq*, or ask the client to resync."""
    if after_seq < 0:
        raise ValueError("after_seq must be >= 0")
    state = workspace.paper_state(ref)
    if after_seq > state.seq:
        return {"events": [], "resync": True, "seq": state.seq}
    events: list[dict[str, Any]] = []
    expected = after_seq + 1
    for line in state.journal_lines:
        if line["seq"] <= after_seq:
            continue
        if line["seq"] != expected:
            # A hole in the committed log (recovered torn tail / external edit):
            # replaying a partial chain would silently skip a change.
            return {"events": [], "resync": True, "seq": state.seq}
        events.append(live_event(line))
        expected += 1
    return {"events": events, "resync": False, "seq": state.seq}


class LiveHub:
    """Fan-out of committed events to WebSocket connections."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace
        self._queues: dict[tuple[str, str], set[asyncio.Queue]] = {}
        self._lock = threading.Lock()

    def subscribe(self, ref: dict[str, str]) -> tuple[asyncio.Queue, callable]:
        """Register the current event loop and return ``(queue, unsubscribe)``."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue(maxsize=MAX_QUEUE)
        key = (ref["project_id"], ref["paper_id"])

        def listener(event: dict[str, Any]) -> None:
            def put() -> None:
                if queue.full():
                    # Drop the oldest event: the client will resync from the
                    # cursor it did apply, which is still correct.
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:  # pragma: no cover - racy but harmless
                        pass
                queue.put_nowait(event)

            loop.call_soon_threadsafe(put)

        unsubscribe_workspace = self.workspace.subscribe(ref, listener)
        with self._lock:
            self._queues.setdefault(key, set()).add(queue)

        def unsubscribe() -> None:
            unsubscribe_workspace()
            with self._lock:
                queues = self._queues.get(key)
                if queues is not None:
                    queues.discard(queue)
                    if not queues:
                        self._queues.pop(key, None)

        return queue, unsubscribe

    def connection_count(self, ref: dict[str, str]) -> int:
        with self._lock:
            return len(self._queues.get((ref["project_id"], ref["paper_id"])) or ())
