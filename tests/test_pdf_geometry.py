"""Local PDF.js vendor assets + pure PyMuPDF-bbox -> viewport geometry.

The ESM geometry suite (`chemex/static/js/pdf_geometry.test.mjs`) runs under
`node --test`; node is located with the same convention as `test_parity.py`
(`CHEMEX_NODE`, then PATH, then the DSH runtime node.exe; skip without node).
The vendored pdfjs-dist files are pinned here so the workbench stays offline.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
STATIC_JS = ROOT / "code" / "chemex" / "workbench" / "static" / "js"
VENDOR = ROOT / "code" / "chemex" / "workbench" / "static" / "vendor" / "pdfjs"
NODE_TEST = STATIC_JS / "pdf_geometry.test.mjs"
_DSH_NODE = Path(os.path.expanduser("~")) / ".dsh" / "dsh-runtimes" / "dsh-primary-runtime" / "dependencies" / "node" / "bin" / "node.exe"

# Byte-level pins for the vendored pdfjs-dist@3.11.174 files (see PROVENANCE.md).
VENDOR_PINS = {
    "build/pdf.min.js": (320004, "5b5799e6f8c680663207ac5b42ee14eed2a406fa7af48f50c154f0c0b1566946"),
    "build/pdf.worker.min.js": (1087212, "feabdf309770ed24bba31a5467836cdc8cf639c705af27d52b585b041bb8527b"),
    "web/pdf_viewer.css": (56588, "3aed41dbfb4957d82ff7fa6ffa5b92936a18322b152fb51dee2292c9b7ca8363"),
    "LICENSE": (10174, "0d542e0c8804e39aa7f37eb00da5a762149dc682d7829451287e11b938e94594"),
    "package.json": (738, "824d52a1908fa5dcece5a0495146c5b2f19f64cd881f2728901fb5c62606b9ab"),
}


def _node() -> str | None:
    """Same node lookup order as tests/test_parity.py."""
    env = os.environ.get("CHEMEX_NODE")
    if env:
        return env
    found = shutil.which("node")
    if found:
        return found
    return str(_DSH_NODE) if _DSH_NODE.is_file() else None


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_pdf_geometry_node_suite():
    node = _node()
    if node is None:
        pytest.skip("node not available (set CHEMEX_NODE)")
    proc = subprocess.run(
        [node, "--test", "--test-reporter=tap", str(NODE_TEST)],
        cwd=str(STATIC_JS), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
    )
    assert proc.returncode == 0, f"node --test failed\nstdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
    passed = re.search(r"^# pass (\d+)$", proc.stdout, re.M)
    failed = re.search(r"^# fail (\d+)$", proc.stdout, re.M)
    assert passed is not None and int(passed.group(1)) >= 10, proc.stdout
    assert failed is not None and int(failed.group(1)) == 0, proc.stdout


def test_vendor_pdfjs_files_are_present_and_byte_pinned():
    for rel, (size, digest) in VENDOR_PINS.items():
        path = VENDOR / rel
        assert path.is_file(), f"missing vendored file: {rel}"
        assert path.stat().st_size == size, f"{rel}: unexpected size {path.stat().st_size}"
        assert _sha256(path) == digest, f"{rel}: content differs from vendored pdfjs-dist@3.11.174"


def test_vendor_pdfjs_version_license_and_support_dirs():
    package = json.loads((VENDOR / "package.json").read_text(encoding="utf-8"))
    assert (package["name"], package["version"], package["license"]) == ("pdfjs-dist", "3.11.174", "Apache-2.0")
    license_text = (VENDOR / "LICENSE").read_text(encoding="utf-8")
    assert "Apache License" in license_text and "Version 2.0" in license_text

    cmap_files = [p for p in (VENDOR / "cmaps").iterdir() if p.is_file()]
    assert len(cmap_files) == 169, len(cmap_files)      # 168 *.bcmap + the CMap LICENSE
    cmaps = sorted(p.name for p in (VENDOR / "cmaps").glob("*.bcmap"))
    assert len(cmaps) == 168, len(cmaps)
    assert {"UniGB-UCS2-H.bcmap", "UniJIS-UCS2-H.bcmap", "UniKS-UCS2-H.bcmap", "UniCNS-UCS2-H.bcmap"} <= set(cmaps)
    assert (VENDOR / "cmaps" / "LICENSE").is_file()

    fonts = sorted(p.name for p in (VENDOR / "standard_fonts").iterdir() if p.is_file())
    assert len(fonts) == 16, len(fonts)
    assert {"FoxitSerif.pfb", "LiberationSans-Regular.ttf", "LICENSE_FOXIT", "LICENSE_LIBERATION"} <= set(fonts)

    css = (VENDOR / "web" / "pdf_viewer.css").read_text(encoding="utf-8")
    assert ".textLayer" in css, "pdf_viewer.css must provide the standard textLayer styling"
    assert (VENDOR / "web" / "images" / "loading-icon.gif").is_file()
    assert (VENDOR / "PROVENANCE.md").is_file()


def test_vendor_pdfjs_has_no_cdn_dependency():
    for rel in ("build/pdf.min.js", "build/pdf.worker.min.js", "web/pdf_viewer.css"):
        text = (VENDOR / rel).read_text(encoding="utf-8", errors="ignore")
        for token in ("unpkg.com", "cdnjs.cloudflare.com", "cdn.jsdelivr.net"):
            assert token not in text, f"{rel} references {token}"
    geometry = (STATIC_JS / "pdf_geometry.js").read_text(encoding="utf-8")
    assert "http://" not in geometry and "https://" not in geometry
    assert "document." not in geometry and "window." not in geometry, "pdf_geometry.js must stay DOM-free"
    assert not re.search(r"(?m)^\s*import\b|\brequire\s*\(|\bimport\s*\(", geometry), "pdf_geometry.js must stay dependency-free ESM"
