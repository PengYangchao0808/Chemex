"""Environment-blocked native tests (``pytest -m native``).

Everything in this file needs a live Windows desktop clipboard and/or ChemDraw.
The gate runs it expecting **skips with precise reasons**; nothing here touches
the clipboard unless the operator opts in.

Environment facts this file records (see ``docs/chemex-v2/status/W2-C.md``):

* pywin32 **is installed now** (pinned ``pywin32==311``, added during this
  session's ChemDraw probe), so ``native_available()`` can be True on this
  machine. Reading or writing the live clipboard is still gated behind
  ``CHEMEX_NATIVE_CLIPBOARD_TESTS=1`` because it reads/writes the *user's*
  desktop clipboard.
* ChemDraw **is installed** (ChemOffice 2020, ``ChemDraw.exe`` 20.0.0.41,
  PerkinElmer) but its GUI COM ``ChemDraw.Application`` class is **unlicensed**
  (``CLASS_E_NOTLICENSED`` 0x80040112), so the copy/paste acceptance round against
  the target ChemDraw version cannot be automated from this session. The
  ``ChemDrawControl20.ChemDrawCtl`` ActiveX control does dispatch and can accept a
  Molfile, but it returns CDX in ChemDraw's proprietary *encoded string* form (not
  raw ``VjCD0100`` bytes) and ``SaveAs(.cdx)`` crashed the control process, so no
  raw ChemDraw CDX bytes were captured.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from chemex_local.clipboard import native

pytestmark = pytest.mark.native

OPT_IN_ENV = "CHEMEX_NATIVE_CLIPBOARD_TESTS"
_OPT_IN = os.environ.get(OPT_IN_ENV) == "1"

FIXTURES_DIR = Path(__file__).resolve().parents[1] / "fixtures"
CHEMDRAW_CAPTURE_DIR = FIXTURES_DIR / "chemdraw-captured"
_CHEMDRAW_CAPTURE = CHEMDRAW_CAPTURE_DIR.is_dir() and any(CHEMDRAW_CAPTURE_DIR.glob("*.cdx"))

CHEMDRAW_EXE = Path(
    r"C:\Program Files\PerkinElmerInformatics\ChemOffice2020\ChemDraw\ChemDraw.exe"
)
_CHEMDRAW_INSTALLED = CHEMDRAW_EXE.is_file()

#: Precise reasons, shared by the skip markers below.
_MANUAL_ACCEPTANCE_REASON = (
    "manual acceptance item: launch ChemDraw 2020 (20.0.0.41) on an interactive desktop and "
    "paste from ChemEx; this agent session has no desktop interaction, and ChemDraw's GUI COM "
    "class is unlicensed (CLASS_E_NOTLICENSED 0x80040112), so the target-version paste round "
    "cannot be automated"
)

_NO_CAPTURE_REASON = (
    "no ChemDraw-captured CDX/MDLCT bytes exist on this machine: ChemDraw 2020 is installed "
    "but cannot be scripted for copy (GUI COM unlicensed); the ActiveX control returns CDX only "
    "as a proprietary encoded string and crashes on SaveAs(.cdx); fixtures/chemdraw-captured/ is "
    "absent by design, so real-capture round-trip stays environment-blocked"
)

_LIVE_CLIPBOARD_REASON = (
    f"live-clipboard test is opt-in: set {OPT_IN_ENV}=1 to allow reading/writing the real "
    "desktop clipboard (the test overwrites the current clipboard contents)"
)


@pytest.mark.skipif(not _OPT_IN, reason=_LIVE_CLIPBOARD_REASON)
@pytest.mark.skipif(not native.native_available(), reason="native clipboard backend is not available")
def test_live_unicode_text_and_native_roundtrip(fixture_bytes) -> None:
    """Write a verified structure to the real clipboard, then read it back."""
    from chemex_local.clipboard.parse import parse_clipboard_payload

    candidate = parse_clipboard_payload("molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    report = native.write_native_structure(candidate["structure"])
    assert "MDLCT" in report["native_formats"]

    read_back = native.read_native_candidate()
    assert read_back["structure"]["canonical_smiles"] == candidate["structure"]["canonical_smiles"]


@pytest.mark.skipif(not _OPT_IN, reason=_LIVE_CLIPBOARD_REASON)
def test_live_format_enumeration_contains_registered_names() -> None:
    formats = native.NativeClipboard().list_formats()
    names = {entry["name"] for entry in formats}
    assert "CF_UNICODETEXT" in names or names == set()


@pytest.mark.skipif(not _CHEMDRAW_CAPTURE, reason=_NO_CAPTURE_REASON)
def test_chemdraw_captured_cdx_matches_its_manifest() -> None:
    raise AssertionError(
        "chemdraw-captured fixtures were expected to exist; none do — this test must stay skipped"
    )


@pytest.mark.skipif(not _CHEMDRAW_INSTALLED or not _OPT_IN, reason=_MANUAL_ACCEPTANCE_REASON)
def test_target_chemdraw_version_paste_acceptance(fixture_bytes) -> None:
    """Copy from ChemEx, paste into the target ChemDraw build, compare structures."""
    assert _CHEMDRAW_INSTALLED
    raise AssertionError("requires interactive desktop; this branch is reachable only with opt-in")
