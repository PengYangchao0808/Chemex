"""FastAPI application factory for the ChemEx v0.2.0 local review service.

Wave 0 (W0-B) owns only the application shell:

- ``GET /api/v2/session`` — the frozen ``Session`` envelope.
- ``GET /api/v2/health`` — liveness probe used by the web build and CI.
- static hosting of ``apps/web/dist`` at ``/`` when the web app was built.

Workspace, review, watcher, PDF and chemistry routes are owned by W1-A / W2-*.
They plug in through the explicit registration point
``_register_workspace_layer`` below, which looks for
``chemex_local.workspace`` (``open_workspace`` plus ``register_routes`` or
``create_router``) and degrades loudly instead of crashing when that module is
not installed yet.

This module deliberately holds no workspace logic and no global state: every
app instance carries its own ``app.state`` (workspace path, feature flags).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

VERSION = "0.2.0"

#: Local development reviewer. The public build injects a Cloudflare Access
#: identity instead (W3-A); the wire shape is identical (see contracts/v2).
LOCAL_ACTOR: dict[str, str] = {
    "actor_id": "local-dev",
    "display_name": "Local Reviewer",
}

#: Capabilities the local service can honestly claim. The native clipboard stays
#: ``false`` until a Windows bridge is verified on a real ChemDraw (W2-C).
LOCAL_CAPABILITIES: dict[str, bool] = {
    "workspace_write": True,
    "review": True,
    "native_clipboard": False,
    "ocsr": True,
    "export_patch": True,
    "publish": True,
}

#: ``/api/v2`` prefix shared by every local REST route.
API_PREFIX = "/api/v2"


def web_dist_dir() -> Path:
    """Directory that holds the built web app (``apps/web/dist``)."""
    override = os.environ.get("CHEMEX_WEB_DIST")
    if override:
        return Path(override).expanduser().resolve()
    # .../apps/local/chemex_local/app.py -> .../apps
    apps_dir = Path(__file__).resolve().parents[2]
    return apps_dir / "web" / "dist"


def session_payload() -> dict[str, Any]:
    """The frozen ``Session`` value returned by ``GET /api/v2/session``."""
    return {
        "actor": dict(LOCAL_ACTOR),
        "mode": "local",
        "capabilities": dict(LOCAL_CAPABILITIES),
    }


def _ok(value: Any) -> JSONResponse:
    """Success envelope from TASKBOOK §3.3: ``{ok:true,value}``."""
    return JSONResponse({"ok": True, "value": value})


def _register_workspace_layer(app: FastAPI) -> None:
    """W1-A registration point.

    W1-A adds ``chemex_local/workspace/`` containing ``open_workspace`` and
    either ``register_routes(app)`` or ``create_router() -> APIRouter``.
    Until then the service answers ``/api/v2/session`` and ``/api/v2/health``
    only, and records the precise reason in ``app.state.features``.
    """
    try:  # pragma: no cover - the branch taken depends on the installed waves
        from . import workspace as workspace_module
    except ImportError as error:
        app.state.features["workspace"] = False
        app.state.features["workspace_reason"] = f"chemex_local.workspace is not installed yet: {error}"
        return

    open_workspace = getattr(workspace_module, "open_workspace", None)
    if not callable(open_workspace):
        app.state.features["workspace"] = False
        app.state.features["workspace_reason"] = "chemex_local.workspace exposes no open_workspace()"
        return

    app.state.workspace_opener = open_workspace
    app.state.features["workspace"] = True
    app.state.features["workspace_reason"] = None

    register_routes = getattr(workspace_module, "register_routes", None)
    if callable(register_routes):
        register_routes(app)
        return
    create_router = getattr(workspace_module, "create_router", None)
    if callable(create_router):
        app.include_router(create_router())
        return
    app.state.features["workspace"] = False
    app.state.features["workspace_reason"] = (
        "chemex_local.workspace exposes neither register_routes(app) nor create_router()"
    )


def _mount_web_assets(app: FastAPI) -> None:
    """Serve the built workbench at ``/`` (registered last so API wins)."""
    dist = web_dist_dir()
    if not dist.is_dir():
        app.state.features["web_assets"] = False
        app.state.features["web_assets_reason"] = f"{dist} does not exist; run: pnpm -C apps/web run build"
        return
    app.mount("/", StaticFiles(directory=str(dist), html=True), name="web")
    app.state.features["web_assets"] = True
    app.state.features["web_assets_reason"] = None


def create_app(workspace: Path | None = None) -> FastAPI:
    """Build the local service.

    Parameters
    ----------
    workspace:
        Workspace root the W1-A layer will open. ``None`` means "decide later"
        (the CLI defaults it to ``./workspace``); wave 0 only records it on
        ``app.state.workspace`` so the value is never silently invented.
    """
    app = FastAPI(
        title="ChemEx Local",
        version=VERSION,
        summary="ChemEx v0.2.0 local review service",
        docs_url=f"{API_PREFIX}/docs",
        redoc_url=None,
        openapi_url=f"{API_PREFIX}/openapi.json",
    )

    app.state.version = VERSION
    app.state.workspace = Path(workspace).expanduser().resolve() if workspace is not None else None
    app.state.workspace_opener = None
    # The acting subject for every review command. W1-A's ``session_actor()``
    # prefers this slot, so tests and multi-reviewer demos can inject a second
    # identity without patching a module constant; the cloud build injects an
    # Access JWT identity into the same field.
    app.state.actor = dict(LOCAL_ACTOR)
    app.state.features = {
        "session": True,
        "health": True,
        "workspace": False,
        "workspace_reason": None,
        "web_assets": False,
        "web_assets_reason": None,
    }

    @app.get(f"{API_PREFIX}/session")
    async def get_session() -> JSONResponse:
        """Current reviewer identity, mode and capability flags."""
        return _ok(session_payload())

    @app.get(f"{API_PREFIX}/health")
    async def get_health() -> JSONResponse:
        """Liveness probe: the service is up and knows its version."""
        return _ok({"status": "ok", "version": VERSION})

    # Later waves register their routers here, before the static mount.
    _register_workspace_layer(app)
    # Must stay last: StaticFiles(html=True) at "/" is the SPA fallback.
    _mount_web_assets(app)

    return app


def create_default_app() -> FastAPI:
    """Uvicorn target used by ``chemex-local serve`` and ``uvicorn --factory``."""
    default_workspace = os.environ.get("CHEMEX_WORKSPACE")
    return create_app(Path(default_workspace) if default_workspace else None)


__all__ = [
    "API_PREFIX",
    "LOCAL_ACTOR",
    "LOCAL_CAPABILITIES",
    "VERSION",
    "create_app",
    "create_default_app",
    "session_payload",
    "web_dist_dir",
]
