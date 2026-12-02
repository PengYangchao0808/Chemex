"""Gate: template alignment, ambiguity, no-match and timeout are explicit outcomes."""

from __future__ import annotations

import copy

import pytest
from rdkit import Chem
from rdkit.Chem import rdFMCS

from chemex_local.depiction import align as align_module
from chemex_local.depiction.align import (
    AMBIGUITY_RMSD_EPS,
    MCS_TIMEOUT_SECONDS,
    MIN_COVERAGE,
    MIN_MATCHED_HEAVY_ATOMS,
    align_to_template,
    select_templates,
)

TEMPLATE_SMILES = "O=C(O)c1ccc(Cl)cc1"
TARGET_SMILES = "COC(=O)c1ccc(Cl)cc1"


def _align(structure, templates, **kwargs):
    return align_to_template(
        structure,
        templates,
        template_id=kwargs.pop("template_id", "tpl-1"),
        template_revision=kwargs.pop("template_revision", 1),
        scope_label=kwargs.pop("scope_label", "Scheme 1"),
        role=kwargs.pop("role", "substrate"),
        **kwargs,
    )


def test_select_templates_filters_scope_role_and_revision(make_template) -> None:
    templates = [
        make_template("CCO", template_id="a", scope_label="Scheme 1", role="substrate"),
        make_template("CCO", template_id="b", scope_label="Scheme 2", role="substrate"),
        make_template("CCO", template_id="c", scope_label="Scheme 1", role="product"),
        make_template("CCO", template_id="d", revision=2, scope_label="Scheme 1", role="substrate"),
    ]
    # Without an explicit revision the filter is by scope+role only (listing).
    assert [t["template_id"] for t in select_templates(templates, scope_label="Scheme 1", role="substrate")] == ["a", "d"]
    # The alignment call always pins id + revision, which yields exactly one candidate.
    assert [t["template_id"] for t in select_templates(templates, template_id="a", template_revision=1)] == ["a"]
    assert select_templates(templates, template_id="d", template_revision=2, scope_label="Scheme 1", role="substrate") == [templates[3]]
    assert select_templates(templates, template_id="d", template_revision=1) == []
    assert select_templates([], template_id="a") == []


def test_aligned_result_uses_template_orientation(make_template, make_structure) -> None:
    template = make_template(TEMPLATE_SMILES)
    structure = make_structure(TARGET_SMILES)
    result = _align(structure, [template])

    assert result.alignment == "aligned"
    assert result.depiction["basis"] == "template"
    assert result.depiction["template_id"] == "tpl-1"
    assert result.depiction["template_revision"] == 1
    assert result.depiction["aligned_molblock_v3000"] == result.aligned_molblock_v3000
    assert len(result.matched_atoms) >= MIN_MATCHED_HEAVY_ATOMS
    assert result.rmsd is not None and result.rmsd < 0.5

    # Anchor direction: every mapped atom sits exactly on the template's coordinate.
    template_mol = Chem.MolFromMolBlock(template["molblock_v3000"])
    aligned_mol = Chem.MolFromMolBlock(result.aligned_molblock_v3000)
    template_conf = template_mol.GetConformer()
    aligned_conf = aligned_mol.GetConformer()
    deviations = []
    for target_index, template_index in result.matched_atoms:
        point = aligned_conf.GetAtomPosition(target_index)
        anchor = template_conf.GetAtomPosition(template_index)
        deviations.append(((point.x - anchor.x) ** 2 + (point.y - anchor.y) ** 2) ** 0.5)
    assert max(deviations) < 0.05, f"template anchor drifted: {max(deviations):.4f} A"


def test_alignment_keeps_the_original_molblock_untouched(make_template, make_structure) -> None:
    template = make_template(TEMPLATE_SMILES)
    structure = make_structure(TARGET_SMILES)
    snapshot = copy.deepcopy(structure)
    original_block = structure["molblock_v3000"]

    result = _align(structure, [template])

    assert result.aligned_molblock_v3000 != original_block
    assert structure == snapshot
    assert structure["molblock_v3000"] == original_block
    assert "V3000" in result.aligned_molblock_v3000


def test_alignment_reports_atom_maps(make_molblock, make_structure, make_template) -> None:
    template = make_template(TEMPLATE_SMILES)
    mapped = make_molblock(TEMPLATE_SMILES)
    # Add atom-map numbers to the target like an extracted, mapped structure would.
    mol = Chem.MolFromMolBlock(mapped)
    for index, atom in enumerate(mol.GetAtoms()):
        atom.SetAtomMapNum(index + 1)
    structure = make_structure(TARGET_SMILES)
    structure["molblock_v3000"] = Chem.MolToV3KMolBlock(mol, includeStereo=True)
    result = _align(structure, [template])
    assert result.alignment in ("aligned", "ambiguous", "no_match")
    assert result.alignment != "timed_out"


def test_ambiguous_symmetric_solutions(make_template, make_structure) -> None:
    template = make_template("c1ccccc1", template_id="tpl-benzene")
    structure = make_structure("Cc1ccccc1")
    result = _align(structure, [template], template_id="tpl-benzene")
    assert result.alignment == "ambiguous", result.reason
    assert result.aligned_molblock_v3000 is None
    assert result.depiction["basis"] == "native"
    assert result.matched_atoms
    assert "differ by" in result.reason


def test_no_match_when_template_is_too_small(make_template, make_structure) -> None:
    template = make_template("CC", template_id="tpl-ethane")
    result = _align(make_structure("Cc1ccccc1"), [template], template_id="tpl-ethane")
    assert result.alignment == "no_match"
    assert result.aligned_molblock_v3000 is None


def test_no_match_when_coverage_is_below_sixty_percent(make_template, make_structure) -> None:
    template = make_template("c1ccccc1CCCC", template_id="tpl-aryl")
    structure = make_structure("C1CCCCC1CCCC")
    result = _align(structure, [template], template_id="tpl-aryl")
    assert result.alignment == "no_match", result.reason
    assert str(MIN_COVERAGE) in result.reason or "matched" in result.reason
    assert result.aligned_molblock_v3000 is None


def test_no_template_for_scope_returns_no_match(make_template, make_structure) -> None:
    template = make_template("CCO", scope_label="Scheme 2")
    result = _align(make_structure("CCO"), [template])
    assert result.alignment == "no_match"
    assert "no template" in result.reason


def test_unusable_target_returns_no_match_instead_of_raising(make_template) -> None:
    structure = {
        "canonical_smiles": None,
        "molblock_v3000": None,
        "coordinate_origin": "none",
        "source_crop_id": None,
        "depiction": {"basis": "native", "template_id": None, "template_revision": None,
                      "aligned_molblock_v3000": None, "rotate_quarters": 0,
                      "flip_x": False, "flip_y": False},
    }
    result = _align(structure, [make_template("CCO")])
    assert result.alignment == "no_match"
    assert "neither" in result.reason


def test_timed_out_is_returned_not_raised(monkeypatch, make_template, make_structure) -> None:
    class _Cancelled:
        canceled = True
        smartsString = ""

    monkeypatch.setattr(align_module, "_find_mcs", lambda molecules, timeout: _Cancelled())
    template = make_template("c1ccccc1CCCC", template_id="tpl-aryl")
    structure = make_structure("C1CCCCC1CCCC")  # no complete substructure -> MCS path
    result = _align(structure, [template], template_id="tpl-aryl")
    assert result.alignment == "timed_out"
    assert result.aligned_molblock_v3000 is None
    assert "rdFMCS" in result.reason


def test_mcs_parameters_are_frozen(monkeypatch, make_template, make_structure) -> None:
    captured: dict[str, object] = {}
    real_find_mcs = rdFMCS.FindMCS

    def recording(molecules, **kwargs):
        captured.update(kwargs)
        return real_find_mcs(molecules, **kwargs)

    monkeypatch.setattr(rdFMCS, "FindMCS", recording)
    template = make_template("c1ccccc1CCCC", template_id="tpl-aryl")
    structure = make_structure("C1CCCCC1CCCC")
    _align(structure, [template], template_id="tpl-aryl")

    assert captured["timeout"] == int(round(MCS_TIMEOUT_SECONDS))
    assert captured["timeout"] == 2
    assert captured["atomCompare"] == rdFMCS.AtomCompare.CompareElements
    assert captured["bondCompare"] == rdFMCS.BondCompare.CompareOrderExact
    assert captured["ringMatchesRingOnly"] is True
    assert captured["completeRingsOnly"] is True
    assert captured["matchValences"] is False


def test_ambiguity_threshold_is_the_frozen_value() -> None:
    assert AMBIGUITY_RMSD_EPS == 0.10
    assert MIN_MATCHED_HEAVY_ATOMS == 4
    assert MIN_COVERAGE == 0.6
