"""Gate: clipboard payload -> StructureCandidate (W2-C deliverable 2).

For every fixture the gate asserts the four contract invariants:

1. the candidate validates against
   ``contracts/v2/schemas/api.structure-candidate.schema.json``;
2. ``structure.molblock_v3000`` is a V3000 CTAB that RDKit reads back to the same
   canonical SMILES;
3. ``input_sha256`` is the digest of the original bytes;
4. coordinates and stereo identity survive the provider round-trip.

CDX/CDXML fixtures are Indigo-written reference bytes (no ChemDraw on this
machine); see ``docs/chemex-v2/status/W2-C.md`` for that blocked item.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rdkit import Chem

from chemex_local.clipboard import parse as parse_module
from chemex_local.clipboard.errors import ClipboardError
from chemex_local.clipboard.parse import (
    MAX_CONTENT_BYTES,
    parse_clipboard_payload,
    parse_clipboard_payload_safe,
    parse_mdlct_content,
)
from chemex_local.clipboard.providers import sha256_hex

REPO_ROOT = Path(__file__).resolve().parents[3]
SCHEMA = json.loads(
    (REPO_ROOT / "contracts" / "v2" / "schemas" / "api.structure-candidate.schema.json").read_text(
        encoding="utf-8"
    )
)
EXPECTED_SMILES = "C[C@H](N)C(=O)O"


def _requires_indigo() -> bool:
    try:  # pragma: no cover - import probe
        import indigo  # noqa: F401
    except Exception:  # pragma: no cover
        return False
    return True


requires_indigo = pytest.mark.skipif(
    not _requires_indigo(),
    reason="epam.indigo is not installed; CDX/CDXML cannot be decoded",
)


def _assert_contract(candidate: dict) -> None:
    import jsonschema

    jsonschema.validate(candidate, SCHEMA)
    structure = candidate["structure"]
    block = structure["molblock_v3000"]
    assert "V3000" in block and "M  V30" in block
    assert block.rstrip().endswith("M  END")
    reread = Chem.MolFromMolBlock(block, sanitize=True)
    assert reread is not None, "the emitted V3000 Molblock is not readable"
    assert Chem.MolToSmiles(reread, isomericSmiles=True) == structure["canonical_smiles"]
    assert candidate["provider"] in ("rdkit", "indigo")
    assert len(candidate["input_sha256"]) == 64


def _coordinate_set(molblock: str) -> list[tuple[float, float]]:
    molecule = Chem.MolFromMolBlock(molblock, sanitize=True)
    assert molecule is not None
    conformer = molecule.GetConformer()
    return sorted(
        (round(conformer.GetAtomPosition(i).x, 1), round(conformer.GetAtomPosition(i).y, 1))
        for i in range(molecule.GetNumAtoms())
    )


def _geometry(molblock: str) -> tuple[list[tuple[float, float]], list[float]]:
    """Translation-invariant 2D geometry: centroid-relative coordinates + distances.

    The CDX/CDXML writers normalise the drawing origin (Indigo translates the
    structure so its bounding box starts at 0,0), which is a rigid translation and
    not a loss of coordinates. Pairwise distances prove the geometry survived;
    canonical SMILES (asserted separately) proves stereo survived.
    """
    molecule = Chem.MolFromMolBlock(molblock, sanitize=True)
    assert molecule is not None
    conformer = molecule.GetConformer()
    positions = [
        (conformer.GetAtomPosition(i).x, conformer.GetAtomPosition(i).y)
        for i in range(molecule.GetNumAtoms())
    ]
    cx = sum(x for x, _ in positions) / len(positions)
    cy = sum(y for _, y in positions) / len(positions)
    relative = sorted((round(x - cx, 1), round(y - cy, 1)) for x, y in positions)
    distances = sorted(
        round(
            ((positions[i][0] - positions[j][0]) ** 2 + (positions[i][1] - positions[j][1]) ** 2) ** 0.5,
            1,
        )
        for i in range(len(positions))
        for j in range(i + 1, len(positions))
    )
    return relative, distances


def test_v2000_molfile_parses_with_provenance(fixture_bytes) -> None:
    payload = fixture_bytes("alanine.stereo.v2000.mol")
    candidate = parse_clipboard_payload("molfile", payload)
    _assert_contract(candidate)
    assert candidate["provider"] == "rdkit"
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["structure"]["coordinate_origin"] == "document"
    assert candidate["input_sha256"] == sha256_hex(payload)
    assert _coordinate_set(candidate["structure"]["molblock_v3000"]) == _coordinate_set(
        payload.decode("utf-8")
    ), "2D coordinates were not preserved"
    assert candidate["confidence"] is None


def test_v3000_molfile_parses_with_provenance(fixture_bytes) -> None:
    payload = fixture_bytes("alanine.stereo.v3000.mol")
    candidate = parse_clipboard_payload("molfile", payload)
    _assert_contract(candidate)
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert _coordinate_set(candidate["structure"]["molblock_v3000"]) == _coordinate_set(
        payload.decode("utf-8")
    )


def test_smiles_generates_deterministic_2d_coordinates(fixture_bytes) -> None:
    payload = fixture_bytes("alanine.stereo.smi")
    candidate = parse_clipboard_payload("smiles", payload)
    _assert_contract(candidate)
    assert candidate["provider"] == "rdkit"
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["structure"]["coordinate_origin"] == "generated"
    assert "smiles:2d-coordinates-generated" in candidate["warnings"]
    coordinates = _coordinate_set(candidate["structure"]["molblock_v3000"])
    assert any(abs(x) > 0.1 or abs(y) > 0.1 for x, y in coordinates)
    # Same bytes -> same structure (determinism, not just equality).
    again = parse_clipboard_payload("smiles", payload)
    assert again["structure"]["molblock_v3000"] == candidate["structure"]["molblock_v3000"]


@requires_indigo
def test_cdx_parses_through_indigo(fixture_bytes) -> None:
    payload = fixture_bytes("indigo.alanine.cdx")
    candidate = parse_clipboard_payload("cdx", payload)
    _assert_contract(candidate)
    assert candidate["provider"] == "indigo"
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["structure"]["coordinate_origin"] == "chemdraw"
    assert "cdx:decoded-by-indigo" in candidate["warnings"]
    assert candidate["input_sha256"] == sha256_hex(payload)
    assert _geometry(candidate["structure"]["molblock_v3000"]) == _geometry(
        fixture_bytes("alanine.stereo.v2000.mol").decode("utf-8")
    ), "CDX round-trip lost the 2D geometry"


@requires_indigo
def test_cdxml_parses_through_indigo(fixture_bytes) -> None:
    payload = fixture_bytes("indigo.alanine.cdxml")
    candidate = parse_clipboard_payload("cdxml", payload)
    _assert_contract(candidate)
    assert candidate["provider"] == "indigo"
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["structure"]["coordinate_origin"] == "chemdraw"
    assert candidate["input_sha256"] == sha256_hex(payload)
    assert _geometry(candidate["structure"]["molblock_v3000"]) == _geometry(
        fixture_bytes("alanine.stereo.v2000.mol").decode("utf-8")
    ), "CDXML round-trip lost the 2D geometry"


@pytest.mark.parametrize(
    "fixture_name, expected_format",
    [
        ("alanine.stereo.v2000.mol", "molfile"),
        ("alanine.stereo.v3000.mol", "molfile"),
        ("alanine.stereo.smi", "smiles"),
        ("indigo.alanine.cdx", "cdx"),
        ("indigo.alanine.cdxml", "cdxml"),
    ],
)
@requires_indigo
def test_auto_format_detection_matches_explicit_format(fixture_bytes, fixture_name, expected_format) -> None:
    payload = fixture_bytes(fixture_name)
    auto = parse_clipboard_payload("auto", payload)
    explicit = parse_clipboard_payload(expected_format, payload)
    assert auto["structure"]["canonical_smiles"] == explicit["structure"]["canonical_smiles"]
    assert auto["input_sha256"] == explicit["input_sha256"]


def test_mdlct_content_parses_first_ctab(fixture_bytes) -> None:
    payload = fixture_bytes("indigo.alanine.mdlct")
    candidate = parse_mdlct_content(payload)
    _assert_contract(candidate)
    assert candidate["provider"] == "rdkit"
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert candidate["structure"]["coordinate_origin"] == "document"
    assert candidate["input_sha256"] == sha256_hex(payload)


def test_multi_ctab_mdlct_keeps_first_and_warns(fixture_bytes) -> None:
    candidate = parse_mdlct_content(fixture_bytes("constructed.multi.mdlct"))
    _assert_contract(candidate)
    assert candidate["structure"]["canonical_smiles"] == EXPECTED_SMILES
    assert any("multiple-ctabs" in warning for warning in candidate["warnings"])


def test_prefixed_mdlct_records_header_in_warnings(fixture_bytes) -> None:
    candidate = parse_mdlct_content(fixture_bytes("constructed.prefixed.mdlct"))
    assert any("header-stripped" in warning for warning in candidate["warnings"])


def test_unknown_format_is_structured_error(fixture_bytes) -> None:
    with pytest.raises(ClipboardError) as excinfo:
        parse_clipboard_payload("xyz", fixture_bytes("alanine.stereo.v2000.mol"))
    assert excinfo.value.code == "invalid_payload"
    assert "xyz" in excinfo.value.message


def test_empty_content_is_structured_error() -> None:
    with pytest.raises(ClipboardError) as excinfo:
        parse_clipboard_payload("molfile", b"")
    assert excinfo.value.code == "invalid_payload"


def test_oversized_payload_is_structured_error(fixture_bytes, monkeypatch) -> None:
    monkeypatch.setattr(parse_module, "MAX_CONTENT_BYTES", 16)
    with pytest.raises(ClipboardError) as excinfo:
        parse_clipboard_payload("molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    assert excinfo.value.code == "invalid_payload"
    assert "32 MiB" in excinfo.value.message


def test_bad_cdx_bytes_are_structured_error() -> None:
    with pytest.raises(ClipboardError) as excinfo:
        parse_clipboard_payload("cdx", b"VjCD0100" + b"\x00" * 24)
    assert excinfo.value.code in ("invalid_payload", "provider_unavailable")
    assert excinfo.value.to_envelope()["ok"] is False


def test_invalid_smiles_is_structured_error() -> None:
    with pytest.raises(ClipboardError) as excinfo:
        parse_clipboard_payload("smiles", b"C1CC1V3000 not a smiles")
    assert excinfo.value.code == "invalid_payload"


def test_non_cdxml_xml_is_structured_error() -> None:
    with pytest.raises(ClipboardError) as excinfo:
        parse_clipboard_payload("cdxml", b"<root><item/></root>")
    assert excinfo.value.code == "invalid_payload"


def test_safe_variant_returns_frozen_envelope(fixture_bytes) -> None:
    good = parse_clipboard_payload_safe("molfile", fixture_bytes("alanine.stereo.v2000.mol"))
    assert good["ok"] is True and "value" in good
    bad = parse_clipboard_payload_safe("molfile", b"")
    assert bad["ok"] is False
    assert set(bad["error"]) == {
        "code",
        "message",
        "current_version",
        "claim_expires_at",
        "conflict_event_ids",
    }


def test_safe_variant_never_raises_for_odd_input() -> None:
    for format_name, payload in (
        ("molfile", b"\xff\xfe binary"),
        ("cdxml", b"<CDXML><n>truncated"),
        ("auto", b"\x00\x01\x02"),
        (None, b"CCO"),  # type: ignore[arg-type]
        ("molfile", "CCO"),  # str is coerced to bytes, becomes invalid Molfile
    ):
        envelope = parse_clipboard_payload_safe(format_name, payload)  # type: ignore[arg-type]
        assert envelope["ok"] in (True, False)
        if envelope["ok"] is False:
            assert set(envelope["error"]) == {
                "code",
                "message",
                "current_version",
                "claim_expires_at",
                "conflict_event_ids",
            }


def test_max_content_bytes_is_the_documented_limit() -> None:
    assert MAX_CONTENT_BYTES == 32 * 1024 * 1024
