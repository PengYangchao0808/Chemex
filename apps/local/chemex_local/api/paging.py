"""Stable cursor pagination for ``Page<T>`` (TASKBOOK 3.3).

The cursor is an opaque base64url token holding the offset, so the wire contract
never exposes an index and the implementation can change later. A malformed
cursor is an ``invalid_payload``, never a silent reset to page 1.
"""

from __future__ import annotations

import base64
import json
from typing import Any, Iterable

from ..review.errors import ReviewError

__all__ = [
    "decode_cursor",
    "encode_cursor",
    "paginate",
    "parse_limit",
    "parse_query",
]

DEFAULT_LIMIT = 50
MAX_LIMIT = 200


def encode_cursor(offset: int) -> str:
    payload = json.dumps({"o": offset}, separators=(",", ":")).encode("utf-8")
    return base64.urlsafe_b64encode(payload).decode("ascii").rstrip("=")


def decode_cursor(cursor: str | None) -> int:
    if cursor is None or cursor == "":
        return 0
    padded = cursor + "=" * (-len(cursor) % 4)
    try:
        payload = json.loads(base64.urlsafe_b64decode(padded.encode("ascii")))
        offset = payload["o"]
    except Exception:
        raise ReviewError("invalid_payload", "cursor is not a valid page cursor") from None
    if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
        raise ReviewError("invalid_payload", "cursor is not a valid page cursor")
    return offset


def parse_limit(raw: str | int | None, *, default: int = DEFAULT_LIMIT) -> int:
    if raw is None or raw == "":
        return default
    try:
        limit = int(raw)
    except (TypeError, ValueError):
        raise ReviewError("invalid_payload", "limit must be an integer") from None
    if limit < 1:
        raise ReviewError("invalid_payload", "limit must be >= 1")
    return min(limit, MAX_LIMIT)


def parse_query(raw: dict[str, Any], allowed: Iterable[str]) -> dict[str, Any]:
    """Validate that no unknown query parameter was supplied."""
    unknown = set(raw) - set(allowed)
    if unknown:
        raise ReviewError("invalid_payload", f"unknown query parameters: {sorted(unknown)}")
    return raw


def paginate(items: list[Any], cursor: str | None, limit: int) -> dict[str, Any]:
    offset = decode_cursor(cursor)
    if offset > len(items):
        offset = len(items)
    window = items[offset : offset + limit]
    next_offset = offset + len(window)
    return {
        "items": window,
        "next_cursor": encode_cursor(next_offset) if next_offset < len(items) else None,
    }
