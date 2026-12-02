"""HTTP layer (W1-A): ``/api/v2`` REST + WebSocket for the local service.

``register_routes(app, ws=None)`` is what ``chemex_local.app`` calls; the router
modules are imported lazily so importing this package never pulls FastAPI into a
library-only context.
"""

from __future__ import annotations

from .errors import failure, install_error_handlers, ok, ok_value
from .live import LiveHub, backlog, resync_event
from .routes import API_PREFIX, register_routes, resolve_workspace, session_actor

__all__ = [
    "API_PREFIX",
    "LiveHub",
    "backlog",
    "failure",
    "install_error_handlers",
    "ok",
    "ok_value",
    "register_routes",
    "resolve_workspace",
    "resync_event",
    "session_actor",
]
