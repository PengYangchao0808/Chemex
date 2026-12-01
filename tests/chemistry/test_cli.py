"""End-to-end CLI tests: one JSON object on stdout, one error object on stderr."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parents[2] / "skills" / "chemdata" / "scripts"


def _run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, *args],
        cwd=str(SCRIPTS_DIR),
        capture_output=True,
        timeout=180,
    )


def test_cli_success_envelopes_for_all_six_tools(text_pdf, png_image, tmp_path) -> None:
    out_svg = tmp_path / "cli.svg"
    cases = [
        ("chemistry.py", ["canonicalize", "--smiles", "CCO"], "chemistry", "canonicalize"),
        ("normalize.py", ["yield", "92%"], "normalize", "yield"),
        ("rgroup.py", ["detect-dummies", "--smiles", "[*:1]C(=O)O"], "rgroup", "detect-dummies"),
        ("render.py", ["molecule", "--smiles", "CCO", "-o", str(out_svg)], "render", "molecule"),
        ("document.py", ["sha256", "--file", str(text_pdf)], "document", "sha256"),
        ("ocsr.py", ["detect", "--image", str(png_image), "--dry-run"], "ocsr", "detect"),
    ]
    for script, args, tool, command in cases:
        result = _run(script, *args, "--json")
        assert result.returncode == 0, (script, result.stderr.decode("utf-8", "replace"))
        assert result.stderr == b"", (script, result.stderr)
        lines = result.stdout.decode("utf-8").splitlines()
        assert len(lines) == 1, (script, lines)
        payload = json.loads(lines[0])
        assert payload["ok"] is True
        assert payload["tool"] == tool
        assert payload["command"] == command
        assert isinstance(payload["data"], dict)
    assert out_svg.is_file() and out_svg.read_text(encoding="utf-8").startswith("<svg")


def test_cli_error_envelope_and_utf8_payload(tmp_path) -> None:
    bad = _run("chemistry.py", "canonicalize", "--smiles", "c1ccccc", "--json")
    assert bad.returncode == 1
    assert bad.stdout == b""
    error = json.loads(bad.stderr.decode("utf-8"))
    assert error["ok"] is False
    assert error["tool"] == "chemistry"
    assert error["error"]["code"] == "invalid_smiles"
    assert error["error"]["hint"]

    # UTF-8 is preserved through the process boundary (no Windows codepage damage).
    ok = _run("normalize.py", "temperature", "120 \u00b0C", "--json")
    assert ok.returncode == 0, ok.stderr.decode("utf-8", "replace")
    measure = json.loads(ok.stdout.decode("utf-8"))["data"]["measure"]
    assert measure["unit"] == "\u00b0C"
    assert measure["value"] == 120

    missing = _run("normalize.py", "yield", "--json")
    assert missing.returncode == 1
    assert json.loads(missing.stderr.decode("utf-8"))["error"]["code"] == "missing_input"

    unknown = _run("render.py", "svg-to-png", "--json")
    assert unknown.returncode == 1
    assert json.loads(unknown.stderr.decode("utf-8"))["error"]["code"] == "missing_input"
