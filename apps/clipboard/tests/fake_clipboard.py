"""In-memory ``ClipboardBackend`` for the W2-C native-bridge tests.

The point: the read/write orchestration of ``chemex_local.clipboard.native`` is
fully testable without pywin32 and — more importantly — **without touching the
user's live desktop clipboard**. The real backend is only exercised by the
opt-in ``-m native`` tests.
"""

from __future__ import annotations

from typing import Iterable

CDX_ID = 0xC001
MDLCT_ID = 0xC002
CDF_ID = 0xC003
TEXT_ID = 13  # CF_UNICODETEXT

_NAMES = {
    CDX_ID: "CDX",
    MDLCT_ID: "MDLCT",
    CDF_ID: "ChemDraw Interchange Format",
    TEXT_ID: "CF_UNICODETEXT",
}


class FakeClipboardBackend:
    """Implements ``chemex_local.clipboard.win32_backend.ClipboardBackend``."""

    def __init__(self, contents: dict[int, bytes | str] | None = None) -> None:
        self.contents: dict[int, bytes | str] = dict(contents or {})
        self.opened = False
        self.open_calls = 0
        self.close_calls = 0
        self.empty_calls = 0
        self.set_calls: list[tuple[int, bytes | str]] = []
        self.registered: dict[str, int] = {}
        self._next_registered = 0xC100

    # -- lifecycle ---------------------------------------------------------
    def open(self) -> None:
        self.opened = True
        self.open_calls += 1

    def close(self) -> None:
        self.opened = False
        self.close_calls += 1

    def empty(self) -> None:
        assert self.opened, "EmptyClipboard called without an open clipboard"
        self.empty_calls += 1
        self.contents.clear()

    # -- enumeration -------------------------------------------------------
    def enum_formats(self) -> list[int]:
        assert self.opened, "EnumClipboardFormats called without an open clipboard"
        return sorted(self.contents)

    def format_name(self, fmt: int) -> str | None:
        return self.registered.get(fmt, _NAMES.get(fmt))

    def register_format(self, name: str) -> int:
        if name not in self.registered:
            self._next_registered += 1
            self.registered[name] = self._next_registered
        return self.registered[name]

    def find_format(self, name: str) -> int | None:
        wanted = name.lower()
        names: dict[int, str] = dict(_NAMES)
        names.update({fmt: registered for registered, fmt in self.registered.items()})
        for fmt, known in names.items():
            if known.lower() == wanted:
                return fmt
        return None

    def has_format(self, fmt: int) -> bool:
        return fmt in self.contents

    # -- payloads ----------------------------------------------------------
    def get_bytes(self, fmt: int) -> bytes:
        assert self.opened, "GetClipboardData called without an open clipboard"
        value = self.contents[fmt]
        return value.encode("utf-8") if isinstance(value, str) else value

    def get_text(self) -> str:
        assert self.opened, "GetClipboardData called without an open clipboard"
        value = self.contents[TEXT_ID]
        return value if isinstance(value, str) else value.decode("utf-8")

    def set_bytes(self, fmt: int, data: bytes) -> None:
        assert self.opened, "SetClipboardData called without an open clipboard"
        self.contents[fmt] = data
        self.set_calls.append((fmt, data))

    def set_text(self, text: str) -> None:
        assert self.opened, "SetClipboardData called without an open clipboard"
        self.contents[TEXT_ID] = text
        self.set_calls.append((TEXT_ID, text))


def with_formats(items: Iterable[tuple[int, bytes | str]]) -> FakeClipboardBackend:
    backend = FakeClipboardBackend()
    backend.contents.update(dict(items))
    return backend
