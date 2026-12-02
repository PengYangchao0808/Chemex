"""Lazy pywin32 clipboard backend (W2-C deliverable 4, backend half).

Nothing in this module imports pywin32 at import time: the imports happen inside
the methods, and only after :func:`native_probe` says the bridge can work. That
keeps ``import chemex_local.clipboard`` safe on Linux/macOS/CI and on this
machine, where pywin32 is not installed.

The :class:`ClipboardBackend` protocol is the seam tests use: a fake backend
exercises read/write orchestration without opening a real clipboard.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from typing import Any, Protocol

from .errors import ProviderUnavailable

__all__ = [
    "ClipboardBackend",
    "NativeProbe",
    "PyWin32Backend",
    "clipboard_backend_available",
    "native_available",
    "native_probe",
    "require_native_backend",
]

_STANDARD_FORMATS = {
    1: "CF_TEXT",
    2: "CF_BITMAP",
    3: "CF_METAFILEPICT",
    4: "CF_SYLK",
    5: "CF_DIF",
    6: "CF_TIFF",
    7: "CF_OEMTEXT",
    8: "CF_DIB",
    9: "CF_PALETTE",
    10: "CF_PENDATA",
    11: "CF_RIFF",
    12: "CF_WAVE",
    13: "CF_UNICODETEXT",
    14: "CF_ENHMETAFILE",
    15: "CF_HDROP",
    16: "CF_LOCALE",
    17: "CF_DIBV5",
}


class ClipboardBackend(Protocol):
    """The slice of the Win32 clipboard API the bridge uses."""

    def open(self) -> None: ...
    def close(self) -> None: ...
    def empty(self) -> None: ...
    def enum_formats(self) -> list[int]: ...
    def format_name(self, fmt: int) -> str | None: ...
    def register_format(self, name: str) -> int: ...
    def find_format(self, name: str) -> int | None: ...
    def has_format(self, fmt: int) -> bool: ...
    def get_bytes(self, fmt: int) -> bytes: ...
    def get_text(self) -> str: ...
    def set_bytes(self, fmt: int, data: bytes) -> None: ...
    def set_text(self, text: str) -> None: ...


@dataclass(frozen=True)
class NativeProbe:
    """Availability answer that never raises (safe for /session capabilities)."""

    available: bool
    reason: str
    platform: str
    python: str
    pywin32: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "reason": self.reason,
            "platform": self.platform,
            "python": self.python,
            "pywin32": self.pywin32,
        }


def _pywin32_importable() -> bool:
    try:  # pragma: no cover - import probe
        import win32clipboard  # noqa: F401
        import win32con  # noqa: F401
    except Exception:  # pragma: no cover
        return False
    return True


def native_probe() -> NativeProbe:
    """Explain precisely whether the native bridge can work on this machine."""
    platform = sys.platform
    pywin32 = _pywin32_importable()
    if platform != "win32":
        reason = f"native clipboard bridge requires Windows (sys.platform={platform!r})"
    elif not pywin32:
        reason = (
            "pywin32 (win32clipboard/win32con) is not installed in this Python environment; "
            "install pywin32 and run ChemEx inside an interactive Windows desktop session"
        )
    else:
        reason = "pywin32 available"
    return NativeProbe(
        available=platform == "win32" and pywin32,
        reason=reason,
        platform=platform,
        python=sys.version.split()[0],
        pywin32=pywin32,
    )


def native_available() -> bool:
    """True only when the real Win32 clipboard can be reached."""
    return native_probe().available


def clipboard_backend_available() -> bool:
    return os.name == "nt" and _pywin32_importable()


def unavailable_error() -> ProviderUnavailable:
    probe = native_probe()
    return ProviderUnavailable(
        f"native Windows clipboard is unavailable: {probe.reason}",
        details={"probe": probe.as_dict()},
    )


def require_native_backend(backend: "ClipboardBackend | None") -> "ClipboardBackend":
    """Return the injected backend, else the real one iff the probe passes."""
    if backend is not None:
        return backend
    if not native_available():
        raise unavailable_error()
    return PyWin32Backend()


def _os_error(action: str, error: Exception) -> ProviderUnavailable:
    return ProviderUnavailable(
        f"Windows clipboard error while {action}: {error}",
        details={
            "provider": "win32clipboard",
            "exception": type(error).__name__,
            "message": str(error)[:200],
        },
    )


class PyWin32Backend:
    """Real clipboard access. Constructing this does **not** open the clipboard."""

    def __init__(self) -> None:
        self._handle_open = False

    @staticmethod
    def _clipboard():
        try:
            import win32clipboard  # type: ignore[import-not-found]
        except Exception as error:  # pragma: no cover - guarded by native_probe
            raise unavailable_error() from error
        return win32clipboard

    @staticmethod
    def _constants():
        import win32con  # type: ignore[import-not-found]

        return win32con

    def open(self) -> None:
        clipboard = self._clipboard()
        try:
            clipboard.OpenClipboard()
        except Exception as error:
            raise _os_error("opening", error) from error
        self._handle_open = True

    def close(self) -> None:
        if not self._handle_open:
            return
        clipboard = self._clipboard()
        try:
            clipboard.CloseClipboard()
        except Exception as error:  # pragma: no cover - never shadow a real error
            raise _os_error("closing", error) from error
        finally:
            self._handle_open = False

    def empty(self) -> None:
        clipboard = self._clipboard()
        try:
            clipboard.EmptyClipboard()
        except Exception as error:
            raise _os_error("emptying", error) from error

    def enum_formats(self) -> list[int]:
        clipboard = self._clipboard()
        formats: list[int] = []
        current = 0
        while True:
            try:
                current = clipboard.EnumClipboardFormats(current)
            except Exception as error:
                raise _os_error("enumerating formats", error) from error
            if not current:
                return formats
            formats.append(current)

    def format_name(self, fmt: int) -> str | None:
        if fmt in _STANDARD_FORMATS:
            return _STANDARD_FORMATS[fmt]
        clipboard = self._clipboard()
        try:
            return clipboard.GetClipboardFormatName(fmt)
        except Exception:  # not a registered format
            return None

    def register_format(self, name: str) -> int:
        clipboard = self._clipboard()
        try:
            return int(clipboard.RegisterClipboardFormat(name))
        except Exception as error:
            raise _os_error(f"registering format {name!r}", error) from error

    def find_format(self, name: str) -> int | None:
        for fmt in self.enum_formats():
            if (self.format_name(fmt) or "").lower() == name.lower():
                return fmt
        return None

    def has_format(self, fmt: int) -> bool:
        clipboard = self._clipboard()
        try:
            return bool(clipboard.IsClipboardFormatAvailable(fmt))
        except Exception as error:
            raise _os_error("checking format availability", error) from error

    def get_bytes(self, fmt: int) -> bytes:
        clipboard = self._clipboard()
        try:
            value = clipboard.GetClipboardData(fmt)
        except Exception as error:
            raise _os_error("reading clipboard bytes", error) from error
        if isinstance(value, bytes):
            return value
        if isinstance(value, str):
            return value.encode("utf-8")
        return bytes(value)

    def get_text(self) -> str:
        clipboard = self._clipboard()
        try:
            value = clipboard.GetClipboardData(self._constants().CF_UNICODETEXT)
        except Exception as error:
            raise _os_error("reading clipboard text", error) from error
        return value if isinstance(value, str) else str(value)

    def set_bytes(self, fmt: int, data: bytes) -> None:
        clipboard = self._clipboard()
        try:
            clipboard.SetClipboardData(fmt, data)
        except Exception as error:
            raise _os_error("writing clipboard bytes", error) from error

    def set_text(self, text: str) -> None:
        clipboard = self._clipboard()
        try:
            clipboard.SetClipboardData(self._constants().CF_UNICODETEXT, text)
        except Exception as error:
            raise _os_error("writing clipboard text", error) from error
