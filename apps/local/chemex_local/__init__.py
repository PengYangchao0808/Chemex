"""ChemEx v0.2.0 local review service.

Public surface:

- ``chemex_local.__version__`` — package version (``"0.2.0"``).
- ``chemex_local.create_app`` — FastAPI application factory used by both the
  ``chemex-local serve`` CLI and the W1-A tests/Uvicorn entry points.
"""

from .app import VERSION as __version__
from .app import create_app

__all__ = ["__version__", "create_app"]
