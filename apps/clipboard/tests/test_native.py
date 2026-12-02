"""Gate: native clipboard bridge orchestration (W2-C deliverable 4, non-native half).

These tests never open the real clipboard: they inject ``FakeClipboardBackend``
and cover enumeration, read priority, MDLCT text fallback, verified writes and
the ``provider_unavailable`` contract. The live-desktop half is in
``test_native_live.py`` behind ``-m native`` and an explicit opt-in.
"""

from __future__ import annotations

import pytest

from chemex_local.clipboard import native, providers
from chemex_local.clipboard.errors import ClipboardError, ProviderUnavailable, UnsupportedContent
from chemex_local.clipboard.mdlct import pack_mdlct
from chemex_local.clipboard.parse import parse_clipboard_payload
from fake_clipboard import CDX_ID, CDF_ID, MDLCT_ID, TEXT_ID, FakeClipboardBackend

EXPECTED_SMILES = "C[C@H](N)C(=O)O"


def _requires_indigo() -> bool:
    try:  # pragma: no cover
        import indigo  # noqa: F401
    except Exception:  # pragma: no cover
        return False
    return True


requires_indigo = pytest.mark.skipif(
    not _requires_indigo(), reason="epam.indigo is not installed; CDX write verification is unavailable"
)


# --------------------------------------------------------------------------- #
# Availability contract
# --------------------------------------------------------------------------- #


def test_probe_is_self_consistent_and_never_raises() -> None:
    probe = native.native_probe()
    assert isinstance(probe.available, bool)
    assert probe.reason
    assert probe.platform
    if not probe.pywin32:
        assert "pywin32" in probe.reason
    payload = probe.as_dict()
    assert set(payload) == {"available", "reason", "platform", "python", "pywin32"}


def test_missing_backend_raises_provider_unavailable(monkeypatch) -> None:
    """Simulates the machine without pywin32: 503 with the precise reason."""
    from chemex_local.clipboard import win32_backend

    monkeypatch.setattr(win32_backend, "native_available", lambda: False)
    monkeypatch.setattr(win32_backend, "native_probe", lambda: win32_backend.NativeProbe(
        available=False,
        reason="pywin32 (win32clipboard/win32con) is not installed in this Python environment",
        platform="win32",
        python="3.12.14",
        pywin32=False,
    ))
    with pytest.raises(ProviderUnavailable) as excinfo:
        native.NativeClipboard()
    error = excinfo.value
    assert error.code == "provider_unavailable"
    assert error.status == 503
    assert "pywin32" in error.message
    envelope = error.to_envelope()
    assert envelope["ok"] is False
    assert envelope["error"]["code"] == "provider_unavailable"


# --------------------------------------------------------------------------- #
# Read paths
# --------------------------------------------------------------------------- #


def test_list_formats_reports_structure_formats(fixture_bytes) -> None:
    backend = FakeClipboardBackend({CDX_ID: fixture_bytes("indigo.alanine.cdx"), TEXT_ID: "CCO"})
    formats = native.NativeClipboard(backend).list_formats()
    names = {entry["name"]: entry for entry in formats}
    assert names["CDX"]["structure_format"] is True
    assert names["CF_UNICODETEXT"]["structure_format"] is True
    assert names["CDX"]["display_name"].startswith("ChemDraw CDX")
    assert backend.open_calls == 1 and backend.close_calls == 1


def test_read_prefers_cdx_over_text_and_mdlct(fixture_bytes) -> None:
    backend = FakeClipboardBackend(
        {
            TEXT_ID: "CCO",
            MDLCT_ID: fixture_bytes("indigo.alanine.mdlct"),
            CDX_ID: fixture_bytes("indigo.alanine.cdx"),
        }
    )
    payload = native.read_native_payload(backend)
    assert payload.format_kind == "cdx"
    assert payload.format_name == "CDX"
    assert set(payload.available_formats) == {"CDX", "MDLCT", "CF_UNICODETEXT"}
    assert any("clipboard-formats" in warning for warning in payload.warnings)


def test_read_unicode_text_fallback(fixture_bytes) -> None:
    molfile = fixture_bytes("alanine.stereo.v2000.mol").decode("utf-8")
    backend = FakeClipboardBackend({TEXT_ID: molfile})
    payload = native.read_native_payload(backend)
    assert payload.format_kind == "text"
    assert payload.data.decode("utf-8").startswith("alanine-stereo")


def test_read_mdlct_payload(fixture_bytes) -> None:
    backend = FakeClipboardBackend({MDLCT_ID: fixture_bytes("indigo.alanine.mdlct")})
    payload = native.read_native_payload(backend)
    assert payload.format_kind == "mdlct"
    candidate = native.read_native_candidate(backend)
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["warnings"][0].startswith("native:")


def test_mdlct_format_holding_plain_text_is_retried_as_text(fixture_bytes) -> None:
    molfile = fixture_bytes("alanine.stereo.v2000.mol")
    backend = FakeClipboardBackend({MDLCT_ID: molfile})
    payload = native.read_native_payload(backend)
    assert payload.format_kind == "text"
    assert payload.format_name.endswith("(not-pascal-framed)")
    assert any("retried-as-text" in warning for warning in payload.warnings)
    candidate = native.read_native_candidate(backend)
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES


def test_empty_clipboard_is_structured_error() -> None:
    with pytest.raises(UnsupportedContent) as excinfo:
        native.read_native_payload(FakeClipboardBackend())
    assert excinfo.value.code == "invalid_payload"
    assert "no structure format" in excinfo.value.message


def test_read_candidate_through_cdx(fixture_bytes) -> None:
    backend = FakeClipboardBackend({CDX_ID: fixture_bytes("indigo.alanine.cdx")})
    candidate = native.read_native_candidate(backend)
    assert candidate["provider"] == "indigo"
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["structure"]["coordinate_origin"] == "chemdraw"
    assert candidate["input_sha256"] == providers.sha256_hex(fixture_bytes("indigo.alanine.cdx"))
    assert backend.open_calls == 1 and backend.close_calls == 1


# --------------------------------------------------------------------------- #
# Verified write path
# --------------------------------------------------------------------------- #


@requires_indigo
def test_build_write_plan_verifies_native_payloads(fixture_bytes) -> None:
    candidate = parse_clipboard_payload("molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    plan = native.build_write_plan(candidate["structure"])
    assert "V3000" in plan.text and plan.text.rstrip().endswith("M  END")
    assert "M  V30" in plan.text
    assert set(plan.formats) == {"MDLCT", "CDX"}
    assert plan.verified["MDLCT"] == "mdlct-roundtrip-canonical-smiles-match"
    assert plan.verified["CDX"] == "cdx-roundtrip-canonical-smiles-match"
    assert plan.formats["CDX"].startswith(b"VjCD0100")
    assert plan.warnings == ()


@requires_indigo
def test_write_native_structure_writes_text_and_verified_formats(fixture_bytes) -> None:
    candidate = parse_clipboard_payload("molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    backend = FakeClipboardBackend()
    report = native.write_native_structure(candidate["structure"], backend)
    assert report["text_channel"] == "CF_UNICODETEXT"
    assert set(report["native_formats"]) == {"MDLCT", "CDX"}
    assert backend.empty_calls == 1
    assert TEXT_ID in backend.contents
    # Every written native payload round-trips to the same molecule.
    assert backend.contents[CDX_ID].startswith(b"VjCD0100")
    assert b"M  END" in backend.contents[MDLCT_ID]
    assert backend.open_calls == 1 and backend.close_calls == 1


def test_smiles_only_structure_writes_text_but_no_native_format() -> None:
    plan = native.build_write_plan({"canonical_smiles": "CCO", "molblock_v3000": None})
    assert plan.text == "CCO"
    assert plan.formats == {}
    assert any("native-formats-skipped" in warning for warning in plan.warnings)


def test_unusable_molblock_falls_back_to_smiles_text_only() -> None:
    plan = native.build_write_plan({"canonical_smiles": "CCO", "molblock_v3000": "not a molblock"})
    assert plan.text == "CCO"
    assert plan.formats == {}
    assert any("molblock:unusable" in warning for warning in plan.warnings)


def test_structure_without_chemistry_is_rejected() -> None:
    with pytest.raises(UnsupportedContent):
        native.build_write_plan({"molblock_v3000": None, "canonical_smiles": None})


def test_write_plan_records_non_verified_payloads_instead_of_writing_them(
    fixture_bytes, monkeypatch
) -> None:
    candidate = parse_clipboard_payload("molfile", fixture_bytes("alanine.stereo.v2000.mol"))

    def broken(_molecule):
        raise UnsupportedContent("indigo is unavailable for this test")

    monkeypatch.setattr(providers, "indigo_to_cdx", broken)
    plan = native.build_write_plan(candidate["structure"])
    assert "CDX" not in plan.formats
    assert any("cdx:not-written" in warning for warning in plan.warnings)
    assert "MDLCT" in plan.formats


def test_write_plan_detects_canonical_smiles_disagreement(fixture_bytes) -> None:
    candidate = parse_clipboard_payload("molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    structure = dict(candidate["structure"])
    structure["canonical_smiles"] = "CCO"
    plan = native.build_write_plan(structure)
    assert any("disagrees-with-molblock" in warning for warning in plan.warnings)


def test_write_never_sends_an_unverified_payload(fixture_bytes, monkeypatch) -> None:
    """A payload that fails in-process verification must not reach the clipboard."""
    candidate = parse_clipboard_payload("molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    backend = FakeClipboardBackend()

    def broken(_molecule):
        raise ClipboardError("unsupported", "boom")

    monkeypatch.setattr(providers, "indigo_to_cdx", broken)
    report = native.write_native_structure(candidate["structure"], backend)
    assert "CDX" not in report["native_formats"]
    assert "CDX" not in report["verified"]
    assert CDX_ID not in backend.contents
    assert TEXT_ID in backend.contents
    assert any("cdx:not-written" in warning for warning in report["warnings"])
