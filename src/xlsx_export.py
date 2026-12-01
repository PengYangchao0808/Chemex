"""Write the ChemData xlsx export with openpyxl.

Run by the Host plugin through its Python gateway:

    python src/xlsx_export.py --input payload.json --out dataset.xlsx

The payload is `{"sheets": [{"name": "ml-dataset", "rows": [[...], ...]}],
"metadata": {...}}`. One JSON envelope is printed on stdout on success and one
on stderr on failure, matching skills/chemdata/scripts/_common.py.
"""

from __future__ import annotations

import hashlib
import json
import os
import sys
from typing import Any

TOOL = "chemdata-export"
COMMAND = "xlsx"


class ToolError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint

    @property
    def exit_code(self) -> int:
        return 2 if self.code == "internal_error" else 1


def _write(stream: Any, payload: dict[str, Any]) -> None:
    data = (json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        try:
            stream.flush()
        except Exception:
            pass
        buffer.write(data)
        buffer.flush()
    else:  # pragma: no cover
        stream.write(data.decode("utf-8"))
        stream.flush()


def _ok(data: dict[str, Any]) -> int:
    _write(sys.stdout, {"ok": True, "tool": TOOL, "command": COMMAND, "data": data})
    return 0


def _error(exc: ToolError) -> int:
    error: dict[str, Any] = {"code": exc.code, "message": exc.message}
    if exc.hint:
        error["hint"] = exc.hint
    _write(sys.stderr, {"ok": False, "tool": TOOL, "command": COMMAND, "error": error})
    return exc.exit_code


def parse_argv(argv: list[str]) -> dict[str, str]:
    options: dict[str, str] = {}
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in ("--input", "--out"):
            index += 1
            if index >= len(argv):
                raise ToolError("missing_input", f"option {token} requires a value")
            options[token] = argv[index]
        else:
            raise ToolError("missing_input", f"unknown option {token}", hint="usage: --input payload.json --out out.xlsx")
        index += 1
    return options


def cell_value(value: Any) -> Any:
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def main(argv: list[str]) -> int:
    try:
        options = parse_argv(argv)
        input_path = options.get("--input")
        out_path = options.get("--out")
        if not input_path:
            raise ToolError("missing_input", "missing --input", hint="pass the JSON payload path")
        if not out_path:
            raise ToolError("missing_input", "missing --out", hint="pass the .xlsx output path")
        if not os.path.isfile(input_path):
            raise ToolError("missing_input", f"payload not found: {input_path}")
        try:
            with open(input_path, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
        except (OSError, json.JSONDecodeError) as exc:
            raise ToolError("missing_input", f"cannot read payload {input_path}: {exc}") from exc
        sheets = payload.get("sheets")
        if not isinstance(sheets, list) or not sheets:
            raise ToolError("missing_input", "payload must carry a non-empty 'sheets' array")
        try:
            from openpyxl import Workbook  # noqa: PLC0415 - optional dependency
            from openpyxl.styles import Font  # noqa: PLC0415
        except ImportError as exc:  # pragma: no cover - depends on the machine
            raise ToolError(
                "provider_not_configured",
                "openpyxl is not installed, so xlsx export is unavailable",
                hint="pip install openpyxl, or export ml-dataset/experiments CSV instead",
            ) from exc

        workbook = Workbook()
        workbook.remove(workbook.active)
        for sheet in sheets:
            title = str(sheet.get("name") or "Sheet")[:31]
            rows = sheet.get("rows") or []
            if not isinstance(rows, list):
                raise ToolError("missing_input", f"sheet '{title}' rows must be an array")
            worksheet = workbook.create_sheet(title=title)
            for row_index, row in enumerate(rows, start=1):
                if not isinstance(row, list):
                    raise ToolError("missing_input", f"sheet '{title}' row {row_index} must be an array")
                for column_index, value in enumerate(row, start=1):
                    worksheet.cell(row=row_index, column=column_index, value=cell_value(value))
            if rows:
                for cell in worksheet[1]:
                    cell.font = Font(bold=True)
                worksheet.freeze_panes = "A2"

        parent = os.path.dirname(os.path.abspath(out_path))
        if parent and not os.path.isdir(parent):
            os.makedirs(parent, exist_ok=True)
        try:
            workbook.save(out_path)
        except OSError as exc:
            raise ToolError("missing_input", f"cannot write {out_path}: {exc}") from exc

        with open(out_path, "rb") as handle:
            data = handle.read()
        return _ok(
            {
                "path": os.path.abspath(out_path),
                "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(),
                "sheets": [str(sheet.get("name") or "Sheet")[:31] for sheet in sheets],
            }
        )
    except ToolError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - CLI boundary
        return _error(ToolError("internal_error", f"{type(exc).__name__}: {exc}"))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
