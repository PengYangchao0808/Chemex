"""OCSR HTTP layer (W2-D).

``register_ocsr_routes(app, workspace)`` is the single integration point
``chemex_local.api.routes.register_routes`` calls. The import of FastAPI stays
inside the shim so importing this package never requires FastAPI.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from fastapi import FastAPI

__all__ = ["load_ocsr_core", "register_ocsr_routes"]


def register_ocsr_routes(app: "FastAPI", workspace: Any | None = None) -> None:
    """Register ``POST /api/v2/chem/ocsr`` (multipart image or JSON crop box)."""
    from .routes import register_ocsr_routes as _register

    _register(app, workspace)


def load_ocsr_core() -> Any:
    """Import the ``apps.ocsr`` core used by the routes (once per process)."""
    from .routes import load_ocsr_core as _load

    return _load()
