"""V0.1.6 Attachment-Graph reconstruction: deterministic operator contract tests.

These tests pin the behaviour the V0.1.5 audit showed was missing:

* site-keyed assembly preserves chirality (the V0.1.5 ``AddBond``/``RemoveAtom`` path inverted
  158 of 1007 product stereocentres);
* an aromatic-nitrogen attachment (``*n1ccc(...)n1``) is repaired instead of dying in
  ``core_unsanitizable``;
* ``[Rf]`` is an R-group placeholder exactly like ``*`` and a lone placeholder means "the whole
  molecule is the group";
* a bare fragment is never silently attached at atom 0 -- it is resolved by semantic uniqueness
  or reported as ambiguous with candidates;
* ambiguous cross-arrow transfer returns candidates instead of inventing one product.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "skills" / "chemdata" / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import rgroup  # noqa: E402
from _common import ChemDataError  # noqa: E402

# acs.joc.3c00972 example 1: the figure whose products inverted under V0.1.5.
AMINE_TEMPLATE = "[2*]OC(=O)[C@H]([7*])NC(=O)c1ccccc1"
AMINE_PRODUCT = "CC(C)(C)OC(=O)[C@H](Cc1ccccc1)NC(=O)c1ccccc1"
AMINE_GROUPS = {"0": "*C(C)(C)C", "5": "*Cc1ccccc1"}


# ---------------------------------------------------------------------------
# assemble_sites
# ---------------------------------------------------------------------------
def test_assemble_sites_preserves_template_chirality() -> None:
    result = rgroup.assemble_sites(AMINE_TEMPLATE, AMINE_GROUPS)
    assert result["valid"] is True
    assert result["smiles"] == AMINE_PRODUCT
    # connectivity must never be traded for stereo
    assert result["smiles"] is not None


def test_assemble_sites_accepts_attachment_graph_object() -> None:
    graph = {
        "templateId": "tpl_01",
        "sites": [
            {"siteId": "p01_s00", "componentId": "molecule_1", "atomIndex": 0,
             "label": "R2", "bondType": "SINGLE", "neighbourIndex": 1},
            {"siteId": "p01_s05", "componentId": "molecule_1", "atomIndex": 5,
             "label": "R7", "bondType": "SINGLE", "neighbourIndex": 4},
        ],
        "assignments": {
            "p01_s00": {"smiles": "CC(C)C", "attachAtom": 1},
            "p01_s05": {"smiles": "Cc1ccccc1", "attachAtom": 0},
        },
    }
    result = rgroup.assemble_sites(AMINE_TEMPLATE, graph)
    assert result["valid"] is True
    assert result["smiles"] == AMINE_PRODUCT


def test_assemble_sites_repairs_aromatic_nitrogen() -> None:
    # V0.1.5 reported core_unsanitizable for this shape; removing the dummy from the aromatic
    # nitrogen is repaired with an explicit hydrogen instead of failing.
    result = rgroup.assemble_sites("*n1ccc(C(F)(F)F)n1", {"0": {"smiles": "C", "attachAtom": 0}})
    assert result["valid"] is True
    assert result["smiles"] == "Cn1ccc(C(F)(F)F)n1"


def test_assemble_sites_rejects_bare_fragment_ambiguity() -> None:
    unique = rgroup.assemble_sites("[*:1]c1ccccc1", {"0": "CC"})
    assert unique["valid"] is True, "ethyl is semantically unique (both ends are CH3)"
    ambiguous = rgroup.assemble_sites("[*:1]c1ccccc1", {"0": "CC(C)O"})
    assert ambiguous["valid"] is False
    assert ambiguous["ambiguous"] is True
    assert "attachAtom" in json.dumps(ambiguous["binding"])


def test_assemble_sites_explicit_hydrogen_group() -> None:
    result = rgroup.assemble_sites("[*:1]C([*:2])(C)N", {"0": "[H]", "2": "[H]"})
    assert result["valid"] is True
    assert result["smiles"] == "CCN"

    aromatic = rgroup.assemble_sites("[*:1]c1ccccc1", {"0": "[H]"})
    assert aromatic["valid"] is True
    assert aromatic["smiles"] == "c1ccccc1"


def test_assemble_sites_two_dummies_on_one_atom_mixed_hydrogen() -> None:
    # [1*]C([2*])=C: one site is a phenyl, the other is an explicit H
    result = rgroup.assemble_sites("[1*]C([2*])=Cc1ccccc1",
                                   {"0": {"smiles": "c1ccccc1", "attachAtom": 0},
                                    "2": "[H]"})
    assert result["valid"] is True
    assert rgroup._dummy_label  # module import sanity
    assert result["smiles"] is not None


def test_assemble_sites_preserves_isotope_and_charge() -> None:
    result = rgroup.assemble_sites("[*:1]C(=O)O", {"0": {"smiles": "[13CH3]C", "attachAtom": 1}})
    assert result["valid"] is True
    assert "[13CH3]" in (result["smiles"] or "")

    charged = rgroup.assemble_sites("[*:1]c1ccccc1",
                                    {"0": {"smiles": "[NH3+]C", "attachAtom": 1}})
    assert charged["valid"] is True
    assert "[NH3+]" in (charged["smiles"] or "")


def test_assemble_sites_missing_site_is_reported() -> None:
    result = rgroup.assemble_sites(AMINE_TEMPLATE, {"0": "*C"})
    assert result["valid"] is False
    assert any("missing" in problem for problem in result["problems"])


# ---------------------------------------------------------------------------
# [Rf] placeholder and lone-dummy conventions
# ---------------------------------------------------------------------------
def test_rf_placeholder_is_assembled_like_a_dummy() -> None:
    result = rgroup.assemble_sites("C#C[Rf]", {"2": "*c1ccccc1"})
    assert result["valid"] is True
    assert result["smiles"] == "C#Cc1ccccc1"


def test_lone_dummy_means_whole_molecule_group() -> None:
    result = rgroup.assemble_sites("*", {"0": {"smiles": "Cc1cccc(C)c1O"}})
    assert result["valid"] is True
    assert result["smiles"] == "Cc1cccc(C)c1O"

    rf = rgroup.assemble_sites("[Rf]", {"0": "CCO"})
    assert rf["valid"] is True
    assert rf["smiles"] == "CCO"


# ---------------------------------------------------------------------------
# bind_sites
# ---------------------------------------------------------------------------
def test_bind_sites_semantic_uniqueness() -> None:
    unique = rgroup.bind_sites("[*:1]c1ccccc1", {"R1": "c1ccccc1"})
    assert unique["status"] == "ok"
    assert unique["sites"]["site_0"]["unique"] is True
    assert unique["expansions"] == ["c1ccc(-c2ccccc2)cc1"]

    ambiguous = rgroup.bind_sites("[*:1]c1ccccc1", {"R1": "CC(C)O"})
    assert ambiguous["status"] == "ambiguous"
    candidates = ambiguous["sites"]["site_0"]["candidates"]
    assert len(candidates) >= 2
    assert len({entry["assembled"] for entry in candidates}) >= 2


def test_bind_sites_honours_attachment_graph_site_hint() -> None:
    hint = {
        "sites": [{"siteId": "s0", "atomIndex": 0, "label": "R1"}],
        "assignments": {"s0": {"smiles": "CC(C)O", "attachAtom": 2}},
    }
    bound = rgroup.bind_sites("[*:1]c1ccccc1", {"R1": "CC(C)O"}, site_hint=hint)
    assert bound["status"] == "ok"
    assert bound["sites"]["site_0"]["attachAtom"] == 2


# ---------------------------------------------------------------------------
# decompose_molecule (the reverse operator)
# ---------------------------------------------------------------------------
def test_decompose_molecule_roundtrips_the_stereo_case() -> None:
    result = rgroup.decompose_molecule(AMINE_TEMPLATE, AMINE_PRODUCT)
    assert result["status"] == "ok"
    best = result["decompositions"][0]
    assert best["exact"] is True
    assert best["siteGroups"]["0"] == "*C(C)(C)C"
    assert best["siteGroups"]["5"] == "*Cc1ccccc1"


def test_decompose_molecule_handles_aromatic_nitrogen() -> None:
    result = rgroup.decompose_molecule("*n1ccc(C(F)(F)F)n1", "Cn1ccc(C(F)(F)F)n1")
    assert result["status"] == "ok"
    assert result["tier"] in ("core", "smart")


def test_decompose_molecule_handles_rf_placeholder() -> None:
    result = rgroup.decompose_molecule("C#C[Rf]", "C#Cc1ccccc1")
    assert result["status"] == "ok"
    assert result["decompositions"][0]["siteGroups"]["2"] == "*c1ccccc1"


def test_decompose_molecule_handles_lone_dummy_template() -> None:
    result = rgroup.decompose_molecule("*", "Cc1cccc(C)c1O")
    assert result["status"] == "ok"
    assert result["decompositions"][0]["siteGroups"]["0"] == "Cc1cccc(C)c1O"


def test_decompose_molecule_reports_reference_inconsistency() -> None:
    # ester template vs acetal annotation: a genuine template/annotation mismatch, never guessed
    result = rgroup.decompose_molecule(
        "*c1ncccc1C(=O)OC",
        "COC(OC)c1cccnc1-c1ccc(-c2ncccc2C(OC)OC)cc1",
    )
    assert result["status"] == "no_core_match"


def test_decompose_molecule_reports_gold_unresolved_and_unsupported() -> None:
    gold = rgroup.decompose_molecule("*C(=O)O", "*C(=O)O")
    assert gold["status"] == "gold_unresolved"

    ring_closing = rgroup.decompose_molecule(
        "*C", "C1CC1"  # the "substituent" is the rest of a ring, bonded twice
    )
    assert ring_closing["status"] == "substituent_multi_attachment"


def test_decompose_molecule_is_deterministic() -> None:
    first = json.dumps(rgroup.decompose_molecule(AMINE_TEMPLATE, AMINE_PRODUCT),
                       sort_keys=True)
    second = json.dumps(rgroup.decompose_molecule(AMINE_TEMPLATE, AMINE_PRODUCT),
                        sort_keys=True)
    assert first == second


# ---------------------------------------------------------------------------
# roundtrip and transfer
# ---------------------------------------------------------------------------
def test_roundtrip_consistent_and_conflicting() -> None:
    good = rgroup.roundtrip(AMINE_TEMPLATE, AMINE_GROUPS)
    assert good["consistent"] is True
    assert good["differences"] == []

    # a group with two attachment markers cannot be expressed at one site
    unusable = rgroup.roundtrip("[*:1]c1ccccc1", {"0": "[*]CC[*]"})
    assert unusable["consistent"] is False
    assert unusable["status"] == "site_groups_unusable"


def test_transfer_sites_maps_by_label() -> None:
    result = rgroup.transfer_sites(
        "[*:1]C(=O)Oc1ccccc1", "[*:1]C(=O)Nc1ccccc1",
        {"labelGroups": {"R1": "*c1ccccc1"}},
    )
    assert result["status"] == "ok"
    assert result["ambiguous"] is False
    assert result["conservation"]["formulaBalanced"] is True
    assert result["candidates"][0]["assembled"] == "O=C(Nc1ccccc1)c1ccccc1"


def test_transfer_sites_graph_context_fallback_without_labels() -> None:
    # reactant uses a bare dummy, product a numbered one: the label rule cannot fire, the
    # shared-core correspondence must.
    result = rgroup.transfer_sites(
        "*C(=O)Oc1ccccc1", "[*:1]C(=O)Nc1ccccc1",
        {"siteGroups": {"0": "*c1ccccc1"}},
    )
    assert result["status"] in ("ok", "ambiguous")
    assert result["assignments"], "the transfer must not silently give up"


def test_transfer_sites_reports_missing_label() -> None:
    result = rgroup.transfer_sites(
        "[*:1]C(=O)O", "[*:2]C(=O)N", {"labelGroups": {}},
    )
    assert result["status"] in ("missing_label", "impossible")


# ---------------------------------------------------------------------------
# CLI: every new subcommand is reachable through the documented flags
# ---------------------------------------------------------------------------
def _run(script: str, *args: str) -> dict:
    completed = subprocess.run(
        [sys.executable, "-X", "utf8", str(SCRIPTS / script), *args, "--json"],
        capture_output=True, text=True, encoding="utf-8", cwd=str(SCRIPTS),
    )
    payload = completed.stdout.strip() or completed.stderr.strip()
    assert payload, completed.stderr
    return json.loads(payload)


def test_cli_rgroup_new_subcommands() -> None:
    assembled = _run("rgroup.py", "assemble-sites", "--template", AMINE_TEMPLATE,
                     "--sites", json.dumps(AMINE_GROUPS))
    assert assembled["ok"] is True
    assert assembled["data"]["valid"] is True

    decomposed = _run("rgroup.py", "decompose", "--template", AMINE_TEMPLATE,
                      "--concrete", AMINE_PRODUCT)
    assert decomposed["ok"] is True
    assert decomposed["data"]["status"] == "ok"

    bound = _run("rgroup.py", "bind", "--template", "[*:1]c1ccccc1",
                 "--rgroups", '{"R1": "c1ccccc1"}')
    assert bound["ok"] is True

    transferred = _run("rgroup.py", "transfer",
                       "--reactant-template", "[*:1]C(=O)Oc1ccccc1",
                       "--product-template", "[*:1]C(=O)Nc1ccccc1",
                       "--assignments", '{"labelGroups": {"R1": "*c1ccccc1"}}')
    assert transferred["ok"] is True

    trip = _run("rgroup.py", "roundtrip", "--template", AMINE_TEMPLATE,
                "--sites", json.dumps(AMINE_GROUPS))
    assert trip["ok"] is True
    assert trip["data"]["consistent"] is True


def test_cli_reconstruct_attachment_graph_and_new_subcommands() -> None:
    graph = {
        "sites": [{"siteId": "s0", "componentId": "product_1", "atomIndex": 0},
                  {"siteId": "s5", "componentId": "product_1", "atomIndex": 5}],
        "assignments": {"s0": {"smiles": "CC(C)C", "attachAtom": 1},
                        "s5": {"smiles": "Cc1ccccc1", "attachAtom": 0}},
    }
    template = {"reactants": [AMINE_TEMPLATE], "products": [AMINE_TEMPLATE]}
    assembled = _run("reconstruct.py", "assemble", "--template", json.dumps(template),
                     "--substituents", json.dumps(graph))
    assert assembled["ok"] is True
    assert assembled["data"]["products"] == [AMINE_PRODUCT]

    bound = _run("reconstruct.py", "bind", "--template", "[*:1]c1ccccc1",
                 "--rgroups", '{"R1": "c1ccccc1"}')
    assert bound["ok"] is True

    trip = _run("reconstruct.py", "roundtrip", "--template", AMINE_TEMPLATE,
                "--sites", json.dumps(AMINE_GROUPS))
    assert trip["ok"] is True

    transferred = _run("reconstruct.py", "transfer",
                       "--reactant-template", "[*:1]C(=O)Oc1ccccc1",
                       "--product-template", "[*:1]C(=O)Nc1ccccc1",
                       "--assignments", '{"labelGroups": {"R1": "*c1ccccc1"}}')
    assert transferred["ok"] is True


# ---------------------------------------------------------------------------
# Backward compatibility: the V0.1.5 tools still behave as documented
# ---------------------------------------------------------------------------
def test_legacy_expand_still_uses_atom0_and_says_so() -> None:
    result = rgroup.expand("[*:1]C(=O)N[*:2]", {"R1": "CC", "R2": "OCC"})
    assert result["productSmiles"] == "CCONC(=O)CC"
    assert any("legacy_bare_fragment_atom0" in warning for warning in result["warnings"])


def test_legacy_reverse_rgroup_still_works() -> None:
    data = rgroup.reverse_rgroup("CC(=O)NCC", "[*:1]C(=O)N[*:2]")
    assert data["matchCount"] == 1
    with pytest.raises(ChemDataError):
        rgroup.reverse_rgroup("CCCC", "[*:1]C(=O)N[*:2]")
