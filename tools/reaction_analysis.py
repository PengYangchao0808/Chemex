from __future__ import annotations
from typing import Any
from chemex.tools.chem_core import (
    _GENERAL_STATUS_FLAGS,
    _GeneralInputError,
    _general_base_result,
    _general_prepare_reaction,
)
from chemex.tools.mapping import (
    _general_mapping,
    _general_retro_candidate,
)


def _general_mcs_ring_text(
    *,
    mcs_atoms: int,
    mcs_bonds: int,
    mapped_pairs: int,
    formed_bonds: int,
    broken_bonds: int,
    formed_ring_sizes: list[int],
    target_carbocycle_sizes: list[int],
    ambiguous: bool,
) -> str:
    ambiguity = "ambiguous mapping; " if ambiguous else ""
    return (
        f"RDKit MCS graph-difference mapping ({ambiguity}MCS {mcs_atoms} atoms/{mcs_bonds} bonds; "
        f"mapped atom pairs={mapped_pairs}; mapping_source=rdkit_mcs): "
        f"formed bonds={formed_bonds}, broken/order-changed bonds={broken_bonds}, "
        f"formed rings={formed_ring_sizes}, new carbocycles={target_carbocycle_sizes}. "
        "Auto-derived; requires human review."
    )


def _general_build_views(
    *,
    reactants: list[str],
    products: list[str],
    reaction_smiles: str,
    mapping_source: str,
    formed_bonds: list[dict[str, Any]],
    broken_bonds: list[dict[str, Any]],
    bond_order_changes: list[dict[str, Any]],
    formed_ring_sizes: list[int],
    target_carbocycle_sizes: list[int],
    new_rings: list[dict[str, Any]],
    broken_rings: list[dict[str, Any]],
    broken_ring_sizes: list[int],
    dipole_class: str | None,
    dipolarophile_class: str | None,
    author_ring_description: str | None,
    ring_assignment: str | None,
    mcs_smarts: str | None,
    mcs_atoms: list[dict[str, Any]],
    mcs_num_atoms: int,
    mcs_num_bonds: int,
    atom_mapping: list[dict[str, Any]],
    unmatched_reactant_atoms: list[dict[str, Any]],
    unmatched_product_atoms: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    structure: dict[str, Any] = {
        "reaction_smiles": reaction_smiles,
        "reactants": reactants,
        "products": products,
        "dipole_class": dipole_class,
        "dipolarophile_class": dipolarophile_class,
        "formed_bonds": formed_bonds,
        "broken_bonds": broken_bonds,
        "bond_order_changes": bond_order_changes,
        "formed_ring_sizes": formed_ring_sizes,
        "target_carbocycle_sizes": target_carbocycle_sizes,
        "new_rings": new_rings,
        "broken_rings": broken_rings,
        "broken_ring_sizes": broken_ring_sizes,
        "author_ring_description": author_ring_description,
        "ring_assignment": ring_assignment,
        "mapping_source": mapping_source,
        "mcs_smarts": mcs_smarts,
        "mcs_atoms": mcs_atoms,
        "mcs_num_atoms": mcs_num_atoms,
        "mcs_num_bonds": mcs_num_bonds,
        "atom_mapping": atom_mapping,
        "unmatched_reactant_atoms": unmatched_reactant_atoms,
        "unmatched_product_atoms": unmatched_product_atoms,
    }
    analysis: dict[str, Any] = {
        "formed_bonds": formed_bonds,
        "broken_bonds": broken_bonds,
        "bond_order_changes": bond_order_changes,
        "formed_ring_sizes": formed_ring_sizes,
        "target_carbocycle_sizes": target_carbocycle_sizes,
        "new_rings": new_rings,
        "broken_rings": broken_rings,
        "broken_ring_sizes": broken_ring_sizes,
        "mapping_source": mapping_source,
        "mcs_smarts": mcs_smarts,
        "mcs_atoms": mcs_atoms,
    }
    return structure, analysis


def _general_mcs_result(
    prepared: dict[str, Any], reaction_smiles: str, mapping: dict[str, Any], warnings: list[str]
) -> dict[str, Any]:
    out = _general_base_result()
    out["ok"] = True
    out["status"] = "ok"
    out["error"] = None
    out["mapping_source"] = "rdkit_mcs"
    out["method"] = "rdkit_mcs_graph_difference"
    out["reactants"] = list(prepared["reactants"])
    out["products"] = list(prepared["products"])
    out["reaction_smiles"] = reaction_smiles
    out["agents"] = list(prepared["agents"])
    out["warnings"] = list(warnings) + list(mapping.get("warnings") or [])
    out["flags"] = list(mapping.get("flags") or [])
    out["ambiguous"] = bool(mapping.get("ambiguous"))
    out["mcs_smarts"] = mapping.get("mcs_smarts")
    out["mcs_atoms"] = mapping.get("mcs_atoms") or []
    out["mcs_num_atoms"] = int(mapping.get("mcs_num_atoms") or 0)
    out["mcs_num_bonds"] = int(mapping.get("mcs_num_bonds") or 0)
    out["mcs_canceled"] = bool(mapping.get("mcs_canceled"))
    out["mcs_coverage"] = mapping.get("mcs_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mapping_coverage"] = mapping.get("mapping_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mcs_match_counts"] = mapping.get("mcs_match_counts")
    out["mcs_extension_rounds"] = list(mapping.get("mcs_extension_rounds") or [])
    out["atom_mapping"] = mapping.get("atom_mapping") or []
    out["unmatched_reactant_atoms"] = mapping.get("unmatched_reactant_atoms") or []
    out["unmatched_product_atoms"] = mapping.get("unmatched_product_atoms") or []
    out["atom_balance_ok"] = mapping.get("atom_balance_ok")
    out["atom_balance"] = mapping.get("atom_balance")

    formed = mapping["formed_bonds"]
    broken = mapping["broken_bonds"]
    order_changes = mapping["bond_order_changes"]
    new_rings = mapping["new_rings"]
    broken_rings = mapping["broken_rings"]
    formed_sizes = mapping["formed_ring_sizes"]
    carbocycle_sizes = mapping["target_carbocycle_sizes"]
    broken_sizes = mapping["broken_ring_sizes"]
    out["formed_bonds"] = formed
    out["broken_bonds"] = broken
    out["bond_order_changes"] = order_changes
    out["new_rings"] = new_rings
    out["broken_rings"] = broken_rings
    out["formed_ring_sizes"] = formed_sizes
    out["target_carbocycle_sizes"] = carbocycle_sizes
    out["broken_ring_sizes"] = broken_sizes

    mapped_pairs = sum(
        1 for item in out["atom_mapping"] if item.get("source") in {"mcs", "extended", "residual"}
    )
    out["dipole_class"] = None
    out["dipolarophile_class"] = None
    out["author_ring_description"] = "Not extracted; ring fields are computed by RDKit MCS graph-difference analysis."
    out["ring_assignment"] = _general_mcs_ring_text(
        mcs_atoms=out["mcs_num_atoms"],
        mcs_bonds=out["mcs_num_bonds"],
        mapped_pairs=mapped_pairs,
        formed_bonds=len(formed),
        broken_bonds=len(broken),
        formed_ring_sizes=formed_sizes,
        target_carbocycle_sizes=carbocycle_sizes,
        ambiguous=out["ambiguous"],
    )

    structure, analysis = _general_build_views(
        reactants=out["reactants"],
        products=out["products"],
        reaction_smiles=reaction_smiles,
        mapping_source="rdkit_mcs",
        formed_bonds=formed,
        broken_bonds=broken,
        bond_order_changes=order_changes,
        formed_ring_sizes=formed_sizes,
        target_carbocycle_sizes=carbocycle_sizes,
        new_rings=new_rings,
        broken_rings=broken_rings,
        broken_ring_sizes=broken_sizes,
        dipole_class=None,
        dipolarophile_class=None,
        author_ring_description=out["author_ring_description"],
        ring_assignment=out["ring_assignment"],
        mcs_smarts=out["mcs_smarts"],
        mcs_atoms=out["mcs_atoms"],
        mcs_num_atoms=out["mcs_num_atoms"],
        mcs_num_bonds=out["mcs_num_bonds"],
        atom_mapping=out["atom_mapping"],
        unmatched_reactant_atoms=out["unmatched_reactant_atoms"],
        unmatched_product_atoms=out["unmatched_product_atoms"],
    )
    out["structure"] = structure
    out["analysis"] = analysis
    return out


def _general_retro_result(
    prepared: dict[str, Any],
    reaction_smiles: str,
    retro: dict[str, Any],
    mapping: dict[str, Any],
    warnings: list[str],
) -> dict[str, Any]:
    out = _general_base_result()
    structure = retro["structure"]
    analysis = retro["analysis"]
    dipole = retro.get("dipole")
    partner = retro.get("partner")

    out["ok"] = True
    out["status"] = "ok"
    out["error"] = None
    out["mapping_source"] = "retro_template"
    out["method"] = f"rdkit_retro_template_{dipole}_{partner}"
    out["dipole"] = dipole
    out["partner"] = partner
    out["match_count"] = retro.get("match_count")
    out["ambiguous"] = retro.get("ambiguous")
    out["retro_template"] = {
        "dipole": dipole,
        "partner": partner,
        "match_count": retro.get("match_count"),
        "ambiguous": retro.get("ambiguous"),
        "dipole_class": structure.get("dipole_class"),
        "dipolarophile_class": structure.get("dipolarophile_class"),
    }
    out["reactants"] = list(prepared["reactants"])
    out["products"] = list(prepared["products"])
    out["reaction_smiles"] = reaction_smiles
    out["agents"] = list(prepared["agents"])
    out["warnings"] = list(warnings) + list(mapping.get("warnings") or [])

    extra_flags = {
        f for f in (mapping.get("flags") or [])
        if f in {"ATOM_BALANCE_MISMATCH", "MCS_TIMEOUT", "MCS_MATCHES_TRUNCATED"}
    }
    out["flags"] = sorted(set(retro.get("flags") or []) | {"RING_ASSIGNMENT_AUTO_DERIVED"} | extra_flags)

    out["mcs_smarts"] = mapping.get("mcs_smarts")
    out["mcs_atoms"] = mapping.get("mcs_atoms") or []
    out["mcs_num_atoms"] = int(mapping.get("mcs_num_atoms") or 0)
    out["mcs_num_bonds"] = int(mapping.get("mcs_num_bonds") or 0)
    out["mcs_canceled"] = bool(mapping.get("mcs_canceled"))
    out["mcs_coverage"] = mapping.get("mcs_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mapping_coverage"] = mapping.get("mapping_coverage") or {"reactants": 0.0, "products": 0.0}
    out["mcs_match_counts"] = mapping.get("mcs_match_counts")
    out["mcs_extension_rounds"] = list(mapping.get("mcs_extension_rounds") or [])
    out["atom_mapping"] = mapping.get("atom_mapping") or []
    out["unmatched_reactant_atoms"] = mapping.get("unmatched_reactant_atoms") or []
    out["unmatched_product_atoms"] = mapping.get("unmatched_product_atoms") or []
    out["atom_balance_ok"] = mapping.get("atom_balance_ok")
    out["atom_balance"] = mapping.get("atom_balance")

    formed = structure.get("formed_bonds") or []
    broken = structure.get("broken_bonds") or []
    order_changes = []
    for bond in broken:
        if bond.get("to_order") is not None and bond.get("to_order") != bond.get("from_order"):
            order_changes.append({
                "atoms": list(bond["atoms"]),
                "symbols": list(bond["symbols"]),
                "from_order": bond["from_order"],
                "to_order": bond["to_order"],
                "direction": "decrease" if bond["to_order"] < bond["from_order"] else "increase",
            })
    out["formed_bonds"] = formed
    out["broken_bonds"] = broken
    out["bond_order_changes"] = order_changes
    out["new_rings"] = analysis.get("new_rings") or []
    out["broken_rings"] = mapping.get("broken_rings") or []
    out["formed_ring_sizes"] = structure.get("formed_ring_sizes") or []
    out["target_carbocycle_sizes"] = structure.get("target_carbocycle_sizes") or []
    out["broken_ring_sizes"] = mapping.get("broken_ring_sizes") or []

    out["dipole_class"] = structure.get("dipole_class")
    out["dipolarophile_class"] = structure.get("dipolarophile_class")
    out["author_ring_description"] = structure.get("author_ring_description")
    out["ring_assignment"] = structure.get("ring_assignment")

    structure_view, analysis_view = _general_build_views(
        reactants=out["reactants"],
        products=out["products"],
        reaction_smiles=reaction_smiles,
        mapping_source="retro_template",
        formed_bonds=formed,
        broken_bonds=broken,
        bond_order_changes=order_changes,
        formed_ring_sizes=out["formed_ring_sizes"],
        target_carbocycle_sizes=out["target_carbocycle_sizes"],
        new_rings=out["new_rings"],
        broken_rings=out["broken_rings"],
        broken_ring_sizes=out["broken_ring_sizes"],
        dipole_class=out["dipole_class"],
        dipolarophile_class=out["dipolarophile_class"],
        author_ring_description=out["author_ring_description"],
        ring_assignment=out["ring_assignment"],
        mcs_smarts=out["mcs_smarts"],
        mcs_atoms=out["mcs_atoms"],
        mcs_num_atoms=out["mcs_num_atoms"],
        mcs_num_bonds=out["mcs_num_bonds"],
        atom_mapping=out["atom_mapping"],
        unmatched_reactant_atoms=out["unmatched_reactant_atoms"],
        unmatched_product_atoms=out["unmatched_product_atoms"],
    )
    out["structure"] = structure_view
    out["analysis"] = analysis_view
    return out


def analyze_reaction_general(
    reactants_smiles: Any,
    products_smiles: Any = None,
    *,
    timeout: int = 10,
    allow_retro_template: bool = True,
    extend_mapping: bool = True,
    residual_element_mapping: bool = True,
    min_mcs_atoms: int = 2,
    min_mcs_bonds: int = 1,
    max_matches: int = 128,
    max_pair_evaluations: int = 50000,
) -> dict[str, Any]:
    """General reaction analysis with RDKit MCS + reaction-centre graph difference.

    Parameters
    ----------
    reactants_smiles:
        A SMILES string (dot-separated components allowed), a list/tuple of
        SMILES strings, RDKit Mol objects (never modified), or a complete
        reaction SMILES 'reactants>>products' / 'reactants>agents>products'
        (in which case products_smiles is optional and ignored if given).
    products_smiles:
        Same forms as reactants_smiles for the product side; required when
        the first argument is not a reaction SMILES.
    timeout:
        Seconds passed to rdFMCS.FindMCS per mapping round.
    allow_retro_template:
        Try the existing retro-[3+2] templates (nitrone / nitrile oxide) first.
        They are used only when the product is a matching isoxazoline /
        isoxazolidine / isoxazole and the supplied reactants canonically equal
        the retro-disconnection; mapping_source is then 'retro_template'.
    extend_mapping:
        Extend the seed MCS over leftover fragments with further MCS rounds.
    residual_element_mapping:
        After bond-bearing extension, pair equal-count leftover atoms of the
        same element by environment (atom_mapping source 'residual').
    min_mcs_atoms, min_mcs_bonds:
        Minimum size of the seed MCS for a usable common scaffold.
    max_matches, max_pair_evaluations:
        Caps on substructure-match enumeration / pair scoring to bound runtime.

    Returns
    -------
    dict
        Always a JSON-serialisable dict (no exception for bad chemistry).
        Successful results have ok=True, status='ok' and mapping_source either
        'retro_template' or 'rdkit_mcs'.  Keys include formed_bonds (list of
        {atoms, symbols, order}), broken_bonds ({atoms, symbols, from_order,
        to_order}; also contains bond-order-decreased bonds, mirroring the
        retro analyser), bond_order_changes (all order increases/decreases),
        ring fields (formed_ring_sizes, target_carbocycle_sizes, new_rings,
        broken_rings, broken_ring_sizes), MCS diagnostics (mcs_smarts, mcs_atoms,
        mcs_num_atoms, mcs_num_bonds, coverage), the complete atom_mapping
        (sources 'mcs' / 'extended' / 'residual' / 'unmatched_reactant' /
        'unmatched_product') and unmatched_reactant_atoms /
        unmatched_product_atoms.  Atoms are identified by a shared integer label:
        product atom i gets label i + 1; its mapped reactant atom shares that
        label; leftover reactant atoms get labels after the product atoms.
        'structure' and 'analysis' are nested duck-type views compatible with
        the existing retro structure payload (same formed_bonds / broken_bonds /
        ring fields / reaction_smiles etc.).  Failures (invalid SMILES/input,
        missing side, no usable common scaffold, MCS failure) are returned as
        ok=False with an explainable status / error and empty bond/ring fields;
        mapping_source is then None.
    """
    try:
        prepared = _general_prepare_reaction(reactants_smiles, products_smiles)
    except _GeneralInputError as exc:
        out = _general_base_result()
        out["status"] = exc.status
        out["error"] = str(exc)
        out["flags"] = sorted({_GENERAL_STATUS_FLAGS.get(exc.status, "MCS_ANALYSIS_FAILED")})
        out["warnings"] = [str(exc)]
        return out

    reactant_smiles = prepared["reactants"]
    product_smiles = prepared["products"]
    reaction_smiles = ".".join(reactant_smiles) + ">>" + ".".join(product_smiles)
    warnings: list[str] = list(prepared["warnings"])

    retro: dict[str, Any] | None = None
    retro_mismatch = False
    if allow_retro_template:
        retro, retro_mismatch = _general_retro_candidate(reactant_smiles, product_smiles)
        if retro is None and retro_mismatch:
            warnings.append(
                "A retro-[3+2] template matched the product but not the supplied reactants; "
                "the general MCS path was used instead."
            )

    mapping = _general_mapping(
        prepared["reactant_mols"],
        prepared["product_mols"],
        timeout=timeout,
        max_matches=max_matches,
        max_pair_evaluations=max_pair_evaluations,
        extend_mapping=extend_mapping,
        residual_element_mapping=residual_element_mapping,
        min_mcs_atoms=min_mcs_atoms,
        min_mcs_bonds=min_mcs_bonds,
    )

    if not mapping["ok"] and retro is None:
        out = _general_base_result()
        for key, value in mapping.items():
            if key in {"ok", "status", "error"}:
                continue
            out[key] = value
        out["status"] = mapping["status"]
        out["error"] = mapping["error"]
        out["warnings"] = warnings + list(mapping.get("warnings") or [])
        out["flags"] = sorted(
            set(mapping.get("flags") or []) | {_GENERAL_STATUS_FLAGS.get(mapping["status"], "MCS_ANALYSIS_FAILED")}
        )
        return out

    if retro is not None:
        return _general_retro_result(prepared, reaction_smiles, retro, mapping, warnings)
    return _general_mcs_result(prepared, reaction_smiles, mapping, warnings)


# British-spelling alias for consistency with the older analyse_reaction.
analyse_reaction_general = analyze_reaction_general
