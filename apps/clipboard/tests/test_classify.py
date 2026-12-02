"""Gate: clipboard format classification (W2-C deliverable 1).

Priority is CDXML -> V2000/V3000 Molfile -> SMILES with the binary CDX branch
beside it. The ambiguity cases are the point of this file:

* a SMILES that *contains* the literal ``V3000`` must not become a Molfile;
* a CDXML document that embeds a complete Molfile as text must stay CDXML;
* a counts line that is not at header depth (prose before it) must not count;
* a V3000 counts line without a ``M  V30`` CTAB block is broken, not a Molfile.

Every negative case must surface as a *structured* error (no uncaught parser
exception), which is asserted through ``ClipboardError.to_envelope()``.
"""

from __future__ import annotations

import pytest
from rdkit import Chem
from rdkit.Chem import AllChem

from chemex_local.clipboard import (
    CDX,
    CDXML,
    MOLFILE,
    SMILES,
    ClipboardError,
    classify_clipboard,
    classify_clipboard_text,
    detect_content_format,
)
from chemex_local.clipboard.formats import CDX_MAGIC

CHIRAL = "C[C@H](N)C(=O)O"


def _molblock(force_v3000: bool, name: str = "alanine-stereo") -> str:
    molecule = Chem.MolFromSmiles(CHIRAL)
    assert molecule is not None
    AllChem.Compute2DCoords(molecule)
    block = Chem.MolToMolBlock(molecule, forceV3000=force_v3000)
    lines = block.splitlines()
    lines[0] = name
    return "\n".join(lines) + "\n"


V2000 = _molblock(False)
V3000 = _molblock(True)

#: A complete V3000 Molfile used as *embedded text* inside a CDXML document.
EMBEDDED_MOLFILE = V3000.replace("--", "-")


def _cdxml(extra: str = "") -> str:
    """Minimal well-formed CDXML document (XML root is what classification needs)."""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<!DOCTYPE CDXML SYSTEM "http://www.cambridgesoft.com/xml/cdxml.dtd">\n'
        '<CDXML BondLength="30.0" LabelFont="3">\n'
        f"  {extra}\n"
        "</CDXML>\n"
    )


def test_v2000_molblock_is_molfile() -> None:
    result = classify_clipboard(V2000)
    assert result.format == MOLFILE
    assert result.evidence == "counts_line_v2000"
    assert result.error is None


def test_v3000_molblock_is_molfile() -> None:
    assert "V3000" in V3000.splitlines()[3]
    assert any(line.startswith("M  V30") for line in V3000.splitlines())
    result = classify_clipboard(V3000)
    assert result.format == MOLFILE
    assert result.evidence == "counts_line_v3000_with_m_v30"


def test_leading_blank_line_is_tolerated_padding() -> None:
    result = classify_clipboard("\n" + V2000)
    assert result.format == MOLFILE


def test_cdxml_is_detected_by_root_element() -> None:
    result = classify_clipboard(_cdxml())
    assert result.format == CDXML
    assert result.evidence == "xml_cdxml_element"


def test_cdxml_wins_over_embedded_molfile_text() -> None:
    """CDXML priority: the document contains a full V3000 CTAB inside a comment.

    A naive "V3000 anywhere" heuristic would classify this as a Molfile; the
    real format is CDXML and the embedded chemistry is a text object.
    """
    document = _cdxml(f"<!-- text object:\n{EMBEDDED_MOLFILE}\n-->")
    assert "V3000" in document and "M  V30" in document
    result = classify_clipboard(document)
    assert result.format == CDXML, f"expected CDXML, got {result.format} ({result.evidence})"


def test_smiles_payload_is_smiles() -> None:
    result = classify_clipboard("CCO")
    assert result.format == SMILES
    assert result.evidence == "rdkit_parsed_smiles"


def test_smiles_with_literal_v3000_is_not_molfile() -> None:
    """The named ambiguity: ``V3000`` substring inside a SMILES-looking string."""
    payload = "C1CC1V3000"
    result = classify_clipboard(payload)
    assert result.format != MOLFILE, "a bare 'V3000' substring must not make a Molfile"
    # RDKit cannot parse it either, so the honest outcome is a structured error.
    if result.format is None:
        assert result.error is not None
        assert result.error.code == "invalid_payload"


def test_vanadium_smiles_containing_v_is_smiles() -> None:
    result = classify_clipboard("C1CC1[V]")
    assert result.format in (SMILES, None)
    assert result.format != MOLFILE


def test_bare_v3000_token_is_not_molfile() -> None:
    result = classify_clipboard("V3000")
    assert result.format != MOLFILE
    assert result.format is None
    assert result.error is not None


def test_smiles_candidate_is_first_non_empty_line() -> None:
    result = classify_clipboard("\nCCO\ncopied at 2026-12-01 10:00\n")
    assert result.format == SMILES


def test_counts_line_below_prose_is_not_molfile() -> None:
    prose = "\n".join(
        [
            "Title: something",
            "Copy-pasted paragraph",
            "Third line",
            "Fourth line",
            "Fifth line",
            V2000.splitlines()[3],  # counts line, but at index 5
            "  0  0  0  0  0  0  0  0  0  0  0  0",
            "M  END",
        ]
    )
    result = classify_clipboard(prose)
    assert result.format != MOLFILE


def test_v3000_counts_line_without_ctab_is_not_molfile() -> None:
    broken = "\n".join(
        [
            "name",
            "  program",
            "  comment",
            "  0  0  0  0  0  0  0  0  0  0999 V3000",
            "no ctab here",
            "M  END",
        ]
    )
    result = classify_clipboard(broken)
    assert result.format != MOLFILE
    assert result.format is None


def test_well_formed_non_cdxml_xml_is_structured_error() -> None:
    result = classify_clipboard("<root><item>hello</item></root>")
    assert result.format is None
    assert result.error is not None
    assert result.error.code == "invalid_payload"
    assert result.error.details.get("root_local_name") == "root"


def test_truncated_cdxml_still_classifies_as_cdxml() -> None:
    result = classify_clipboard('<CDXML BondLength="30"><n>truncated')
    assert result.format == CDXML


def test_arbitrary_text_is_structured_error() -> None:
    result = classify_clipboard("aspirin tablets, 500 mg, take twice daily")
    assert result.format is None
    assert result.error is not None
    assert result.error.code == "invalid_payload"
    envelope = result.error.to_envelope()
    assert envelope["ok"] is False
    assert set(envelope["error"]) == {
        "code",
        "message",
        "current_version",
        "claim_expires_at",
        "conflict_event_ids",
    }


def test_empty_content_is_structured_error() -> None:
    for payload in ("", "   \n\t\n", b""):
        result = classify_clipboard(payload)
        assert result.format is None
        assert result.error is not None


def test_binary_cdx_branch() -> None:
    result = classify_clipboard(CDX_MAGIC + b"\x04\x03\x02\x01" + b"\x00" * 16)
    assert result.format == CDX
    assert result.evidence == "cdx_signature"


def test_non_utf8_binary_is_structured_error() -> None:
    result = classify_clipboard(b"\xff\xfe\x00\x01binary")
    assert result.format is None
    assert result.error is not None
    assert result.error.code == "invalid_payload"


def test_classify_text_raises_structured_error_not_valueerror() -> None:
    with pytest.raises(ClipboardError) as excinfo:
        classify_clipboard_text("not a structure at all")
    error = excinfo.value
    assert error.code == "invalid_payload"
    assert error.status == 400
    assert "CDXML" in error.message


def test_classify_text_never_raises_for_odd_input_types() -> None:
    for payload in (42, None, {"a": 1}, ["CCO"]):
        result = classify_clipboard(payload)  # type: ignore[arg-type]
        assert result.format is None
        assert result.error is not None


def test_detect_content_format_accepts_real_bytes() -> None:
    assert detect_content_format(V2000.encode()).format == MOLFILE
    assert detect_content_format(_cdxml().encode()).format == CDXML
    assert detect_content_format(b"CCO").format == SMILES
    assert detect_content_format(CDX_MAGIC + b"payload").format == CDX
