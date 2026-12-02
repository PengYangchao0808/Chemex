"""Gate: MDLCT container framing (W2-C deliverable 5).

The MDLCT fixtures come in two provenances and the tests treat them differently:

* ``indigo.alanine.mdlct`` — bytes written by Indigo 1.27.0's reference
  ``saveMDLCT`` implementation. This is the framing oracle.
* ``constructed.*.mdlct`` — hand-framed containers from ``pack_mdlct`` used to
  exercise the optional ``MDLCT`` prefix and multi-CTAB concatenation.

No ChemDraw-captured MDLCT exists on this machine (no ChemDraw installed), which
is recorded as an environment blocked item in the status report.
"""

from __future__ import annotations

import pytest
from rdkit import Chem

from chemex_local.clipboard.mdlct import (
    MdlctError,
    is_mdlct,
    pack_mdlct,
    unpack_mdlct,
    unpack_mdlct_detail,
)


def test_reference_mdlct_fixture_unpacks_to_one_molfile(fixture_bytes) -> None:
    data = fixture_bytes("indigo.alanine.mdlct")
    documents = unpack_mdlct(data)
    assert list(documents) == ["molfile"]
    block = documents["molfile"].decode("utf-8")
    assert "V2000" in block or "V3000" in block
    assert block.rstrip().endswith("M  END")
    molecule = Chem.MolFromMolBlock(block, sanitize=True)
    assert molecule is not None
    assert Chem.MolToSmiles(molecule, isomericSmiles=True) == "C[C@H](N)C(=O)O"


def test_reference_mdlct_preserves_coordinates_and_stereo(fixture_bytes) -> None:
    reference = Chem.MolFromMolBlock(
        fixture_bytes("alanine.stereo.v2000.mol").decode("utf-8"), sanitize=True
    )
    assert reference is not None
    parsed = Chem.MolFromMolBlock(
        unpack_mdlct(fixture_bytes("indigo.alanine.mdlct"))["molfile"].decode("utf-8"),
        sanitize=True,
    )
    assert parsed is not None
    assert Chem.MolToSmiles(parsed, isomericSmiles=True) == Chem.MolToSmiles(
        reference, isomericSmiles=True
    )
    # Atom order is not guaranteed across providers; compare the coordinate set.
    def _coords(molecule):
        conformer = molecule.GetConformer()
        return sorted(
            (round(conformer.GetAtomPosition(i).x, 2), round(conformer.GetAtomPosition(i).y, 2))
            for i in range(molecule.GetNumAtoms())
        )

    assert _coords(parsed) == _coords(reference)


def test_constructed_multi_ctab_yields_indexed_documents(fixture_bytes) -> None:
    documents = unpack_mdlct(fixture_bytes("constructed.multi.mdlct"))
    assert list(documents) == ["molfile", "molfile#2"]
    first = Chem.MolFromMolBlock(documents["molfile"].decode("utf-8"))
    second = Chem.MolFromMolBlock(documents["molfile#2"].decode("utf-8"))
    assert first is not None and second is not None
    assert Chem.MolToSmiles(first) == "C[C@H](N)C(=O)O"
    assert Chem.MolToSmiles(second) == "CCO"


def test_literal_mdlct_prefix_is_reported_not_required(fixture_bytes) -> None:
    payload = fixture_bytes("constructed.prefixed.mdlct")
    assert payload.startswith(b"MDLCT")
    detail = unpack_mdlct_detail(payload)
    assert detail.header_stripped is True
    assert list(detail.documents) == ["molfile", "molfile#2"]
    assert unpack_mdlct_detail(fixture_bytes("constructed.multi.mdlct")).header_stripped is False


def test_pack_unpack_round_trip(fixture_bytes) -> None:
    first = fixture_bytes("alanine.stereo.v3000.mol").decode("utf-8")
    second = fixture_bytes("alanine.stereo.v2000.mol").decode("utf-8")
    packed = pack_mdlct([first, second])
    assert is_mdlct(packed)
    detail = unpack_mdlct_detail(packed)
    assert list(detail.documents) == ["molfile", "molfile#2"]
    assert detail.record_count > 8
    assert detail.documents["molfile"].decode("utf-8").splitlines()[0] == "alanine-stereo"
    assert detail.documents["molfile#2"].decode("utf-8").splitlines()[0] == "alanine-stereo"


def test_pack_accepts_string_and_appends_m_end(fixture_bytes) -> None:
    block = fixture_bytes("alanine.stereo.v2000.mol").decode("utf-8")
    trimmed = "\n".join(
        line for line in block.splitlines() if line.strip() != "M  END"
    )
    packed = pack_mdlct(trimmed)
    assert unpack_mdlct(packed)["molfile"].decode("utf-8").rstrip().endswith("M  END")


def test_empty_lines_are_zero_length_records() -> None:
    block = "name\n  program\n\n  1  0  0  0  0  0  0  0  0  0999 V2000\nM  END\n"
    packed = pack_mdlct(block)
    # line 3 is empty -> a single 0x00 byte between the program and counts records
    assert b"\x00" in packed
    unpacked = unpack_mdlct(packed)["molfile"].decode("utf-8").splitlines()
    assert unpacked[2] == ""


def test_truncated_record_is_structured_error() -> None:
    with pytest.raises(MdlctError) as excinfo:
        unpack_mdlct(b"\x09abc")
    error = excinfo.value
    assert error.code == "invalid_payload"
    assert error.status == 400
    assert "truncated" in error.message
    assert error.details["declared"] == 9


def test_missing_ctab_terminator_is_structured_error() -> None:
    packed = b"\x04name" + b"\x03abc"
    with pytest.raises(MdlctError) as excinfo:
        unpack_mdlct(packed)
    assert "M  END" in excinfo.value.message


def test_incomplete_trailing_ctab_is_reported() -> None:
    def record(text: str) -> bytes:
        return bytes([len(text)]) + text.encode("ascii")

    payload = record("name") + record("  program") + record("  1  0  0  0  0  0  0  0  0  0999 V2000")
    payload += record("M  END") + record("second molecule")
    with pytest.raises(MdlctError) as excinfo:
        unpack_mdlct(payload)
    assert "never reaches" in excinfo.value.message


def test_empty_and_non_bytes_payloads_are_structured_errors() -> None:
    for payload in (b"", 42, None):
        with pytest.raises(MdlctError):
            unpack_mdlct(payload)  # type: ignore[arg-type]


def test_overlong_line_cannot_be_framed() -> None:
    with pytest.raises(MdlctError) as excinfo:
        pack_mdlct(["x" * 300, "M  END"])
    assert excinfo.value.details["line_bytes"] == 300


def test_is_mdlct_rejects_plain_molfile_text(fixture_bytes) -> None:
    assert is_mdlct(fixture_bytes("indigo.alanine.mdlct")) is True
    assert is_mdlct(fixture_bytes("alanine.stereo.v2000.mol")) is False
    assert is_mdlct(b"CCO") is False


def test_error_envelope_is_the_frozen_five_field_shape() -> None:
    with pytest.raises(MdlctError) as excinfo:
        unpack_mdlct(b"\xff")
    envelope = excinfo.value.to_envelope()
    assert envelope["ok"] is False
    assert set(envelope["error"]) == {
        "code",
        "message",
        "current_version",
        "claim_expires_at",
        "conflict_event_ids",
    }
