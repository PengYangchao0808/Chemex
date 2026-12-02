"""Test bootstrap for the W2-C clipboard gate.

The implementation lives in ``apps/local/chemex_local/clipboard`` (the installed
``chemex_local`` package), because the FastAPI service must import it without an
extra install step. The fixtures and tests live here under ``apps/clipboard``.

``apps/clipboard`` is deliberately *not* a second Python package: one import path
(``chemex_local.clipboard``) serves both the service and the tests.
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
LOCAL_APP = REPO_ROOT / "apps" / "local"

for candidate in (REPO_ROOT, LOCAL_APP):
    if str(candidate) not in sys.path:
        sys.path.insert(0, str(candidate))
