"""Shared helpers for the ChemData deterministic CLI tools (v0.1.0).

Every tool prints exactly one JSON object on stdout on success and exactly one
JSON error object on stderr on failure.  This module owns the envelope, the
closed error-code set, deterministic JSON dumping, CLI argv parsing, unit
constants and a couple of small file helpers.

Import API and CLI are both supported:

    from chemistry import canonicalize          # Python import API
    python chemistry.py canonicalize --smiles CCO --json
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import sys
from typing import Any, Callable, Iterable

TOOL_VERSION = "0.1.0"

# ---------------------------------------------------------------------------
# Error model: a small, closed set of codes.  Do not add codes here without a
# contract change; every tool maps its failures onto this set.
# ---------------------------------------------------------------------------
ERROR_CODES = frozenset(
    {
        "invalid_smiles",
        "cannot_map",
        "provider_not_configured",
        "unsupported_unit",
        "missing_input",
        "internal_error",
    }
)

EXIT_OK = 0
EXIT_ERROR = 1  # expected, typed failure (invalid input, unsupported unit, ...)
EXIT_INTERNAL = 2  # unexpected exception; a bug, never user error

# ---------------------------------------------------------------------------
# Canonical units for parsed measures.  Contract: units are canonicalised only
# in parsed form (degC, h, min, mol/L, %, equiv).
# ---------------------------------------------------------------------------
UNIT_TEMPERATURE_C = "\u00b0C"  # °C
UNIT_TIME_H = "h"
UNIT_TIME_MIN = "min"
UNIT_YIELD_PERCENT = "%"
UNIT_CONCENTRATION = "mol/L"
UNIT_EQUIVALENTS = "equiv"
UNIT_PRESSURE_ATM = "atm"

UNIT_CONSTANTS = {
    "temperature": UNIT_TEMPERATURE_C,
    "timeHours": UNIT_TIME_H,
    "timeMinutes": UNIT_TIME_MIN,
    "yield": UNIT_YIELD_PERCENT,
    "concentration": UNIT_CONCENTRATION,
    "equivalents": UNIT_EQUIVALENTS,
    "pressureAtm": UNIT_PRESSURE_ATM,
}


class ChemDataError(Exception):
    """A typed, user-facing failure carrying a closed-set error code."""

    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        if code not in ERROR_CODES:
            code = "internal_error"
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    @property
    def exit_code(self) -> int:
        return EXIT_INTERNAL if self.code == "internal_error" else EXIT_ERROR

    def to_dict(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.hint:
            err["hint"] = self.hint
        return err


# ---------------------------------------------------------------------------
# Deterministic JSON
# ---------------------------------------------------------------------------
def _finite_or_raise(obj: Any) -> None:
    """Reject NaN/Infinity so JSON stays valid and deterministic."""
    if isinstance(obj, float):
        if obj != obj or obj in (float("inf"), float("-inf")):
            raise ValueError("non-finite float in payload")
    elif isinstance(obj, dict):
        for value in obj.values():
            _finite_or_raise(value)
    elif isinstance(obj, (list, tuple)):
        for value in obj:
            _finite_or_raise(value)


def dumps(obj: Any) -> str:
    """Deterministic JSON: sorted keys, UTF-8, compact, no NaN."""
    _finite_or_raise(obj)
    return json.dumps(
        obj,
        sort_keys=True,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )


def ok_envelope(tool: str, command: str, data: dict[str, Any]) -> dict[str, Any]:
    return {"ok": True, "tool": tool, "command": command, "data": data}


def error_envelope(tool: str, command: str | None, error: ChemDataError) -> dict[str, Any]:
    return {
        "ok": False,
        "tool": tool,
        "command": command,
        "error": error.to_dict(),
    }


def _write_utf8(stream: Any, text: str) -> None:
    """Write UTF-8 bytes regardless of the console codepage."""
    data = text.encode("utf-8")
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        try:
            stream.flush()
        except Exception:
            pass
        buffer.write(data)
        buffer.flush()
    else:  # pragma: no cover - only for exotic streams
        stream.write(text)
        stream.flush()


def main(
    tool: str,
    dispatch: Callable[[list[str]], tuple[str | None, dict[str, Any]]],
    argv: list[str] | None = None,
) -> int:
    """Run one CLI command, emitting the JSON envelope and returning exit code."""
    args = list(sys.argv[1:] if argv is None else argv)
    command = args[0] if args and not args[0].startswith("-") else None
    try:
        command, data = dispatch(args)
        if not isinstance(data, dict):
            raise ChemDataError(
                "internal_error",
                f"{tool}.{command} returned a non-object payload",
                hint="tool implementation bug; payload must be a JSON object",
            )
        _write_utf8(sys.stdout, dumps(ok_envelope(tool, command or "", data)) + "\n")
        return EXIT_OK
    except ChemDataError as exc:
        _write_utf8(sys.stderr, dumps(error_envelope(tool, command, exc)) + "\n")
        return exc.exit_code
    except BrokenPipeError:  # pragma: no cover
        return EXIT_ERROR
    except KeyboardInterrupt:  # pragma: no cover
        return 130
    except Exception as exc:  # noqa: BLE001 - CLI boundary converts everything
        err = ChemDataError(
            "internal_error",
            f"{type(exc).__name__}: {exc}",
            hint="unexpected failure; verify the input and report this as a bug",
        )
        _write_utf8(sys.stderr, dumps(error_envelope(tool, command, err)) + "\n")
        return EXIT_INTERNAL


# ---------------------------------------------------------------------------
# CLI argv parsing.  argparse is avoided so that raw text arguments such as
# "-78 \u00b0C" and "\u2014" can be passed without quoting tricks.
# ---------------------------------------------------------------------------
_NEGATIVE_NUMBER = re.compile(r"^-\d")


def parse_argv(
    argv: Iterable[str],
    value_flags: Iterable[str] = (),
    bool_flags: Iterable[str] = (),
    short_flags: dict[str, str] | None = None,
) -> tuple[list[str], dict[str, Any]]:
    """Split argv into positionals and long options.

    --name=value and --name value are both accepted; negative numbers
    ("-78") are treated as positionals; "--" ends option parsing.  Short flags
    (-o, -w, -h) are mapped to their long names through `short_flags`.
    """
    values = set(value_flags)
    bools = set(bool_flags) | {"--json"}
    aliases = dict(short_flags or {})
    positionals: list[str] = []
    options: dict[str, Any] = {}
    tokens = list(argv)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            positionals.extend(tokens[index + 1 :])
            break
        if token.startswith("--") or token in aliases:
            if token in aliases:
                name, sep, inline = aliases[token], "", ""
            else:
                name, sep, inline = token.partition("=")
            if name in values:
                if sep:
                    options[name] = inline
                else:
                    index += 1
                    if index >= len(tokens):
                        raise ChemDataError(
                            "missing_input",
                            f"option {token} requires a value",
                            hint=_flag_hint(values, bools),
                        )
                    options[name] = tokens[index]
            elif name in bools:
                if sep:
                    options[name] = inline.strip().lower() not in {"0", "false", "no", "off"}
                else:
                    options[name] = True
            else:
                raise ChemDataError(
                    "missing_input",
                    f"unknown option {token}",
                    hint=_flag_hint(values, bools),
                )
        elif _NEGATIVE_NUMBER.match(token):
            positionals.append(token)
        elif token.startswith("-") and token != "-":
            raise ChemDataError(
                "missing_input",
                f"unknown option {token}",
                hint=_flag_hint(values, bools) + "; pass raw text after -- or as the positional argument",
            )
        else:
            positionals.append(token)
        index += 1
    return positionals, options


def _flag_hint(values: set[str], bools: set[str]) -> str:
    value_list = ", ".join(sorted(values)) if values else "(none)"
    bool_list = ", ".join(sorted(bools))
    return f"value options: {value_list}; flags: {bool_list}"


def option(options: dict[str, Any], *names: str, default: Any = None) -> Any:
    for name in names:
        if name in options:
            return options[name]
    return default


def require_option(options: dict[str, Any], name: str, *, what: str, example: str) -> Any:
    value = options.get(name)
    if value is None or value == "":
        raise ChemDataError("missing_input", f"missing {what}", hint=f"example: {example}")
    return value


def require_positional(
    positionals: list[str],
    index: int,
    *,
    what: str,
    example: str,
) -> str:
    if len(positionals) <= index or positionals[index] == "":
        raise ChemDataError("missing_input", f"missing {what}", hint=f"example: {example}")
    return positionals[index]


# ---------------------------------------------------------------------------
# File helpers
# ---------------------------------------------------------------------------
def read_bytes(path: str, *, what: str = "file") -> bytes:
    if not path:
        raise ChemDataError("missing_input", f"missing {what} path", hint="pass a path")
    if not os.path.isfile(path):
        raise ChemDataError(
            "missing_input",
            f"{what} not found: {path}",
            hint="check the path; the file must exist and be readable",
        )
    try:
        with open(path, "rb") as handle:
            return handle.read()
    except OSError as exc:
        raise ChemDataError(
            "missing_input",
            f"cannot read {what} {path}: {exc}",
            hint="check file permissions and that the path is a file",
        ) from exc


def read_text(path: str, *, encoding: str = "utf-8", what: str = "file") -> str:
    raw = read_bytes(path, what=what)
    try:
        return raw.decode(encoding)
    except UnicodeDecodeError as exc:
        raise ChemDataError(
            "missing_input",
            f"{what} {path} is not valid {encoding}: {exc}",
            hint="convert the file to UTF-8 and retry",
        ) from exc


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: str) -> dict[str, Any]:
    data = read_bytes(path)
    return {
        "path": os.path.abspath(path),
        "bytes": len(data),
        "sha256": sha256_bytes(data),
    }


def ensure_parent(path: str) -> None:
    parent = os.path.dirname(os.path.abspath(path))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)


def write_bytes(path: str, data: bytes) -> dict[str, Any]:
    if not path:
        raise ChemDataError("missing_input", "missing output path", hint="pass -o/--out")
    ensure_parent(path)
    try:
        with open(path, "wb") as handle:
            handle.write(data)
    except OSError as exc:
        raise ChemDataError(
            "missing_input",
            f"cannot write output file {path}: {exc}",
            hint="check the parent directory exists and is writable",
        ) from exc
    return {"path": os.path.abspath(path), "bytes": len(data), "sha256": sha256_bytes(data)}


def parse_bbox(text: str) -> tuple[float, float, float, float]:
    """Parse 'x0,y0,x1,y1' (commas, semicolons or whitespace)."""
    if not text:
        raise ChemDataError("missing_input", "missing bbox", hint="pass --bbox x0,y0,x1,y1")
    parts = re.split(r"[,;\s]+", text.strip())
    if len(parts) != 4:
        raise ChemDataError(
            "missing_input",
            f"bbox must have 4 numbers, got {len(parts)}: {text!r}",
            hint="bbox format: x0,y0,x1,y1 (pixels; x1>x0, y1>y0)",
        )
    try:
        box = tuple(float(part) for part in parts)
    except ValueError as exc:
        raise ChemDataError(
            "missing_input",
            f"bbox contains a non-numeric value: {text!r}",
            hint="bbox format: x0,y0,x1,y1 (pixels)",
        ) from exc
    return box  # type: ignore[return-value]


def crop_image(
    image_path: str,
    bbox: tuple[float, float, float, float],
    out_path: str,
    *,
    normalized: bool = False,
) -> dict[str, Any]:
    """Crop a raster image with PIL and write a PNG."""
    try:
        from PIL import Image  # noqa: PLC0415 - optional dependency, lazy import
        from PIL import __version__ as pillow_version
    except ImportError as exc:  # pragma: no cover - PIL is present on this machine
        raise ChemDataError(
            "provider_not_configured",
            "PIL/Pillow is not installed, so image cropping is unavailable",
            hint="install Pillow (pip install Pillow) and rerun",
        ) from exc

    data = read_bytes(image_path, what="image")
    try:
        image = Image.open(__import__("io").BytesIO(data))
        image.load()
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "missing_input",
            f"cannot decode image {image_path}: {exc}",
            hint="supported raster formats: PNG, JPEG, WebP, GIF, BMP, TIFF",
        ) from exc

    width, height = image.size
    x0, y0, x1, y1 = bbox
    if normalized:
        if not all(0.0 <= value <= 1.0 for value in bbox):
            raise ChemDataError(
                "missing_input",
                "normalized bbox values must be within [0, 1]",
                hint="use pixel coordinates without --bbox-normalized, or fractions with it",
            )
        x0, x1 = x0 * width, x1 * width
        y0, y1 = y0 * height, y1 * height
    left, upper, right, lower = int(round(x0)), int(round(y0)), int(round(x1)), int(round(y1))
    if left < 0 or upper < 0 or right > width or lower > height or right <= left or lower <= upper:
        raise ChemDataError(
            "missing_input",
            f"bbox {list(bbox)} is outside image bounds {width}x{height}",
            hint="bbox must satisfy 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height",
        )
    crop = image.crop((left, upper, right, lower))
    if crop.mode not in ("RGB", "RGBA", "L"):
        crop = crop.convert("RGB")
    ensure_parent(out_path)

    # v0.1.6 deterministic cache: a crop is a pure function of the source bytes and the
    # pixel bbox, so an identical crop is written from the cache instead of re-encoding.
    def _encode_png() -> dict[str, str]:
        buffer = __import__("io").BytesIO()
        crop.save(buffer, format="PNG")
        return {"pngBase64": base64_bytes(buffer.getvalue())}

    payload, _cache_hit = cache_get_or_compute(
        "document.crop",
        f"crop-v1+pillow:{pillow_version}",
        {
            "sourceSha256": sha256_bytes(data),
            "bbox": [left, upper, right, lower],
            "sourceSize": [width, height],
        },
        _encode_png,
    )
    written = write_bytes(out_path, base64.b64decode(payload["pngBase64"]))
    return {
        "out": os.path.abspath(out_path),
        "source": os.path.abspath(image_path),
        "sourceSize": [width, height],
        "bbox": [left, upper, right, lower],
        "size": [right - left, lower - upper],
        "provider": "PIL",
        "bytes": written["bytes"],
        "sha256": written["sha256"],
    }


def image_ref(path: str) -> dict[str, Any]:
    """Metadata for an image file (no pixel decoding required)."""
    data = read_bytes(path, what="image")
    ref: dict[str, Any] = {
        "path": os.path.abspath(path),
        "name": os.path.basename(path),
        "bytes": len(data),
        "sha256": sha256_bytes(data),
    }
    try:
        from PIL import Image  # noqa: PLC0415

        with Image.open(path) as image:
            ref["format"] = image.format
            ref["size"] = [image.size[0], image.size[1]]
            ref["mode"] = image.mode
    except Exception:  # noqa: BLE001 - metadata is best effort, never fabricated
        ref["format"] = None
        ref["size"] = None
        ref["mode"] = None
    return ref


def base64_bytes(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# ---------------------------------------------------------------------------
# Deterministic cache hook (v0.1.6)
#
# ``cache.py`` is the shared, versioned, hash-keyed cache.  A deterministic
# derivation that is expensive (page rasterisation, OPSIN parsing, RDKit drawing,
# template assembly) should be wrapped as:
#
#     from cache import get_or_compute
#     value, cache_hit = get_or_compute(
#         "document.render-page", f"render-page-v1+{provider}", {"pdfSha256": sha, "page": page, "dpi": dpi},
#         builder)
#
# ``version`` MUST change when the derivation changes (parser/backend algorithm), and
# the key must contain every input that can change the result.  Values must be
# JSON-serialisable.  The helpers below keep the import optional and give callers a
# single tested entry point.
# ---------------------------------------------------------------------------
def cache_get_or_compute(namespace: str, version: str, key: Any, builder: Callable[[], Any]) -> tuple[Any, bool]:
    """Cache wrapper: return ``(value, cache_hit)`` using the shared deterministic cache."""
    from cache import get_or_compute  # noqa: PLC0415 - local import keeps cache.py optional

    return get_or_compute(namespace, version, key, builder)


def cache_stats() -> dict[str, Any]:
    """Return cache counters and on-disk inventory (diagnostics only)."""
    from cache import stats  # noqa: PLC0415

    return stats()


def cache_clear(namespace: str | None = None) -> dict[str, Any]:
    """Delete cached entries, optionally for one namespace (diagnostics only)."""
    from cache import clear  # noqa: PLC0415

    return clear(namespace)


# ---------------------------------------------------------------------------
# Small value formatting helpers
# ---------------------------------------------------------------------------
def number(value: float) -> int | float:
    """Return an int for integral values, else a rounded float.

    Rounding to 10 decimal places removes binary float noise so payloads are
    byte-stable (e.g. 0.1 + 0.2 cannot leak into a measure).
    """
    rounded = round(float(value), 10)
    if rounded == int(rounded):
        return int(rounded)
    return rounded


def sorted_unique(items: Iterable[str]) -> list[str]:
    return sorted({item for item in items if item})
