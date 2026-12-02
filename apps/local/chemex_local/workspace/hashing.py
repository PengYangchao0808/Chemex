"""Cross-runtime hashing and id codecs used by the local service.

Decision D5 freezes the algorithms; ``contracts/v2/jcs.py`` is the Python
implementation of RFC 8785 that W0-A validated against ``runtime.mjs``. This
module loads that file (it is not an installed package) and re-exports the three
functions the service uses, plus a Python mirror of
``encodeReactionId``/``decodeReactionId`` from ``contracts/v2/runtime.mjs``.

The mirror is a deliberate duplicate: ``runtime.mjs`` is ESM and cannot be
imported from Python, and the encoding is a frozen wire rule, so it is
re-implemented here and asserted against the golden fixtures in
``apps/local/tests/w1_core``.
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from typing import Any

__all__ = [
    "ContractError",
    "canonical_json",
    "decode_reaction_id",
    "encode_reaction_id",
    "journal_line_hash",
    "sha256_hex",
    "utc_now",
]

#: Prefix frozen by ``contracts/v2/runtime.mjs`` (``RX_PREFIX``).
RX_PREFIX = "rx"

#: Characters kept verbatim by ``encodeComponent``; everything else is
#: percent-encoded byte-by-byte as uppercase UTF-8 hex.
_ID_SAFE_CHAR = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_")

_REPO_ROOT_MARKER = "contracts"


class ContractError(ValueError):
    """Fallback definition used only if ``contracts/v2/jcs.py`` is unavailable."""

    def __init__(self, code: str, message: str, path: str = "$") -> None:
        super().__init__(f"{code}: {message} (at {path})")
        self.code = code
        self.message = message
        self.path = path


def _contracts_jcs_path() -> Path:
    override = os.environ.get("CHEMEX_CONTRACTS_JCS")
    if override:
        candidate = Path(override).expanduser().resolve()
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(f"CHEMEX_CONTRACTS_JCS points at a missing file: {candidate}")
    # .../apps/local/chemex_local/workspace/hashing.py -> repo root is 5 levels up
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / _REPO_ROOT_MARKER / "v2" / "jcs.py"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "contracts/v2/jcs.py not found above "
        f"{here}; the workspace layer needs the frozen RFC 8785 implementation"
    )


def _load_jcs() -> Any:
    spec = importlib.util.spec_from_file_location("chemex_contracts_jcs", _contracts_jcs_path())
    if spec is None or spec.loader is None:  # pragma: no cover - defensive
        raise ImportError("cannot load contracts/v2/jcs.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_jcs = _load_jcs()

canonical_json = _jcs.canonical_json
sha256_hex = _jcs.sha256_hex
journal_line_hash = _jcs.journal_line_hash
ContractError = _jcs.ContractError  # type: ignore[misc,assignment]


def encode_component(value: str) -> str:
    """Mirror of ``encodeComponent`` in ``contracts/v2/runtime.mjs``."""
    if not isinstance(value, str) or not value:
        raise ContractError("invalid_id", "reaction id component must be a non-empty string")
    out: list[str] = []
    for character in value:
        if character in _ID_SAFE_CHAR:
            out.append(character)
            continue
        out.extend(f"%{byte:02X}" for byte in character.encode("utf-8"))
    return "".join(out)


def decode_component(value: str) -> str:
    """Mirror of ``decodeComponent``: only canonical ``%XX`` escapes accepted."""
    data = bytearray()
    index = 0
    while index < len(value):
        character = value[index]
        if character == "%":
            hex_pair = value[index + 1 : index + 3]
            if len(hex_pair) != 2 or any(digit not in "0123456789ABCDEF" for digit in hex_pair):
                raise ContractError("invalid_reaction_id", "malformed percent escape")
            data.append(int(hex_pair, 16))
            index += 3
            continue
        if character in _ID_SAFE_CHAR:
            data.append(ord(character))
            index += 1
            continue
        raise ContractError("invalid_reaction_id", f"unexpected character {character!r} in reaction id")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ContractError("invalid_reaction_id", "reaction id component is not valid UTF-8") from None


def encode_reaction_id(parts: dict[str, str]) -> str:
    """``encodeReactionId`` — ``rx.<project>.<paper>.<run>.<experiment>``."""
    keys = ("project_id", "paper_id", "run_id", "experiment_id")
    unknown = set(parts) - set(keys)
    if unknown:
        raise ContractError("unknown_field", f"unexpected reaction id keys: {sorted(unknown)}")
    missing = [key for key in keys if key not in parts]
    if missing:
        raise ContractError("missing_field", f"reaction id is missing {missing}")
    return ".".join([RX_PREFIX] + [encode_component(parts[key]) for key in keys])


def decode_reaction_id(reaction_id: str) -> dict[str, str]:
    """``decodeReactionId`` — rejects every non-canonical spelling."""
    if not isinstance(reaction_id, str) or not reaction_id:
        raise ContractError("invalid_reaction_id", "reaction id must be a non-empty string")
    segments = reaction_id.split(".")
    if len(segments) != 5 or segments[0] != RX_PREFIX:
        raise ContractError(
            "invalid_reaction_id", "reaction id must look like rx.<project>.<paper>.<run>.<experiment>"
        )
    values = [decode_component(segment) for segment in segments[1:]]
    parts = dict(zip(("project_id", "paper_id", "run_id", "experiment_id"), values))
    if encode_reaction_id(parts) != reaction_id:
        raise ContractError("invalid_reaction_id", "reaction id is not in canonical form")
    return parts


def utc_now() -> str:
    """RFC 3339 UTC timestamp with second precision (decision D8)."""
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
