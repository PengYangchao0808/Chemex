"""ChemEx v0.2.0 workspace layer (W1-A).

Public surface frozen by TASKBOOK 3.1:

``open_workspace(root)``
    Open/create a workspace root.
``append_transaction(ws, ref, body)``
    One durable transaction under the single writer lock.
``replay_paper(ws, ref)``
    Rebuild a paper's projection from its journal.
``serialize_projection(state)``
    The ``paper.json`` / ``reactions.json`` documents.

``register_routes(app, ws=None)`` is the FastAPI integration point consumed by
``chemex_local.app.create_app``; it is a thin shim over ``chemex_local.api`` so
that importing this package never requires FastAPI.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .hashing import (
    ContractError,
    canonical_json,
    decode_reaction_id,
    encode_reaction_id,
    journal_line_hash,
    sha256_hex,
    utc_now,
)
from .import_v1 import (
    ImportValidationError,
    compute_import_id,
    import_v1_package,
    import_v1_package_bytes,
    validate_v1_package,
)
from .journal import JournalCorrupt, build_line, scan_journal
from .migrate_v1 import migrate_package, migrate_paper, migrate_reaction
from .paths import PathEscapeError, content_address, resolve_under, safe_segment
from .projection import PaperState, apply_body, empty_state, serialize_projection, status_counts
from .store import (
    TransactionDuplicate,
    TransactionNoop,
    TransactionOutcome,
    Workspace,
    append_guarded,
    append_transaction,
    append_transaction_ex,
    archive_bytes,
    atomic_write_bytes,
    atomic_write_json,
    live_event,
    open_workspace,
    replay_paper,
    subscribe,
)

if TYPE_CHECKING:  # pragma: no cover - typing only
    from fastapi import FastAPI

__all__ = [
    "ContractError",
    "ImportValidationError",
    "JournalCorrupt",
    "PaperState",
    "PathEscapeError",
    "TransactionDuplicate",
    "TransactionNoop",
    "TransactionOutcome",
    "Workspace",
    "append_guarded",
    "append_transaction",
    "append_transaction_ex",
    "apply_body",
    "archive_bytes",
    "build_line",
    "canonical_json",
    "compute_import_id",
    "content_address",
    "decode_reaction_id",
    "empty_state",
    "encode_reaction_id",
    "import_v1_package",
    "import_v1_package_bytes",
    "journal_line_hash",
    "live_event",
    "migrate_package",
    "migrate_paper",
    "migrate_reaction",
    "open_workspace",
    "register_routes",
    "replay_paper",
    "resolve_under",
    "safe_segment",
    "scan_journal",
    "serialize_projection",
    "sha256_hex",
    "status_counts",
    "subscribe",
    "utc_now",
    "validate_v1_package",
]


def register_routes(app: "FastAPI", ws: Workspace | None = None) -> None:
    """Register every ``/api/v2`` workspace route on *app*.

    ``chemex_local.app._register_workspace_layer`` calls this with one argument,
    so *ws* is resolved from ``app.state`` when omitted: an already-open
    ``app.state.chemex_workspace`` wins, then ``app.state.workspace`` via the
    injected opener. A workspace that is still ``None`` registers the routes but
    answers ``503 workspace_not_configured`` instead of inventing a directory.
    """
    from ..api.routes import register_routes as _register_routes

    _register_routes(app, ws)


def open_workspace_from_app(app: "FastAPI") -> Any:
    """Helper for callers that only have the FastAPI app."""
    existing = getattr(app.state, "chemex_workspace", None)
    if existing is not None:
        return existing
    root = getattr(app.state, "workspace", None)
    if root is None:
        return None
    opener = getattr(app.state, "workspace_opener", None) or open_workspace
    return opener(root)
