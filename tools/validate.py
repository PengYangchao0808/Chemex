from __future__ import annotations
import copy, re
from pathlib import Path
from typing import Any
from chemex.tools.util import compact_ws, sha256_json, write_text_atomic
YIELD_OUTCOMES = {"product", "zero_yield", "no_reaction", "trace", "below_limit", "decomposition", "not_reported"}
def _number(text: str) -> int | float:
    value = float(text); return int(value) if value.is_integer() else value
def normalize_yield(raw: Any) -> dict[str, Any]:
    """Apply the V1.1 yield ledger without guessing missing results."""
    base = {"yield_raw": None if raw is None else str(raw), "yield_value": None, "yield_lower": None,
            "yield_upper": None, "outcome": "not_reported", "scope_hint": None, "warnings": []}
    if raw is None or not str(raw).strip(): return base
    text = compact_ws(str(raw)); low = text.casefold()
    if re.fullmatch(r"(nr|no reaction|no rxn|no product)\.?", low): base["outcome"] = "no_reaction"; return base
    if "decompos" in low: base["outcome"] = "decomposition"; return base
    if re.search(r"\btrace\b", low): base["outcome"] = "trace"; return base
    if re.search(r"(not reported|not reported\.|n\.?r\.?|未报告|—|–|-)$", low): return base
    if re.search(r"(?<![\w])(n\.?d\.?|not determined)(?![\w])", low): base["warnings"].append("not_determined_not_zero"); return base
    # P1-6/P2-1 parity with the legacy engine: "quant." is the convention for a
    # quantitative (≈100%) yield, flagged so it is never mistaken for a measured 100%.
    if re.fullmatch(r"quant\.?|quantitative", low):
        base.update({"outcome": "product", "yield_value": 100, "yield_lower": 100, "yield_upper": 100, "warnings": ["convention_quantitative_as_100"]}); return base
    m = re.match(r"^\s*(?:~|ca\.?|approx\.?|about|≈)?\s*([<>≤≥])\s*(\d+(?:\.\d+)?)\s*%", text)
    if m:
        limit = _number(m.group(2))
        if m.group(1) in {"<", "≤"}: base.update({"outcome": "below_limit", "yield_upper": limit, "warnings": ["below_limit_upper_only"]}); return base
        base.update({"outcome": "product", "yield_lower": limit, "warnings": ["open_lower_bound"]}); return base
    m = re.search(r"(\d+(?:\.\d+)?)\s*%?\s*(?:[–—~-]|to)\s*(\d+(?:\.\d+)?)\s*%", text)
    if m:
        lo, hi = _number(m.group(1)), _number(m.group(2))
        if lo > hi: base["warnings"].append("reversed_yield_range"); return base
        base.update({"outcome": "product", "yield_lower": lo, "yield_upper": hi}); return base
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", text)
    if m:
        value = _number(m.group(1))
        if value > 100: base["warnings"].append("yield_above_100"); return base
        base.update({"outcome": "zero_yield" if value == 0 else "product", "yield_value": value, "yield_lower": value, "yield_upper": value})
        if re.match(r"^\s*(?:~|ca\.?|approx\.?|about|≈)", text, flags=re.I): base["warnings"].append("approximate_value")   # legacy parity
        if re.search(r"(\d+(?:\.\d+)?)\s*(?:steps?|步)", text, flags=re.I): base["scope_hint"] = "sequence"
        return base
    base["warnings"].append("yield_unparsed"); return base
def standardize_yield(raw: Any, yield_type: str | None = None, yield_scope: str | None = None) -> dict[str, Any]:
    out = normalize_yield(raw); out["yield_type"] = yield_type
    out["yield_scope"] = yield_scope or out.pop("scope_hint") or ("unknown" if out["outcome"] == "product" else None)
    return out
def _canonical_smiles(smiles: str) -> str:
    from rdkit import Chem
    if not isinstance(smiles, str) or not smiles.strip(): raise ValueError("empty SMILES")
    mol = Chem.MolFromSmiles(smiles.strip())
    if mol is None: raise ValueError("RDKit could not parse SMILES")
    return Chem.MolToSmiles(mol, isomericSmiles=True)
def _component_list(value: Any) -> list[str] | None:
    if value is None: return None
    out = []
    for item in (value if isinstance(value, (list, tuple)) else [value]):
        if isinstance(item, dict): item = item.get("smiles")
        if item: out.append(str(item))
    return out
def _ring_sizes(products: list[str]) -> tuple[list[int], list[int]]:
    from rdkit import Chem
    ring_sizes: set[int] = set(); carbocycle_sizes: set[int] = set()
    for smi in products:
        mol = Chem.MolFromSmiles(smi)
        for ring in mol.GetRingInfo().AtomRings():
            ring_sizes.add(len(ring))
            if all(mol.GetAtomWithIdx(i).GetSymbol() == "C" for i in ring): carbocycle_sizes.add(len(ring))
    return sorted(ring_sizes), sorted(carbocycle_sizes)
#: Canonical flags for an unresolved structure (no reactants AND no products).
#: Single source of truth for extract, the backfill and the UI label map (P1-3).
UNRESOLVED_FLAGS = ("STRUCTURE_INCOMPLETE", "STRUCTURE_UNRESOLVED_NO_SMILES")

def molecule_sanity_flags(smiles: str) -> list[str]:
    """Flag single-molecule topological anomalies typical of LLM SMILES errors.

    - ``NONAROM_POLYENE_RING``: non-aromatic ring of size >= 7 with >= 2 endocyclic C=C bonds.
    - ``SUSPICIOUS_6RING_NO``: non-aromatic, non-bridged (max shared atoms <= 2) 6-membered
      ring containing an N-O bond (catches 5->6 ring-expansion errors without false-firing
      on bridged azepane-isoxazolidine SSSR paths).
    """
    from rdkit import Chem
    mol = Chem.MolFromSmiles(str(smiles or "").strip())
    if mol is None:
        return []
    atom_rings = [set(r) for r in mol.GetRingInfo().AtomRings()]
    out: list[str] = []
    for idx, rset in enumerate(atom_rings):
        n = len(rset)
        if all(mol.GetAtomWithIdx(a).GetIsAromatic() for a in rset):
            continue
        if n >= 7:
            db_cc = sum(
                1 for b in mol.GetBonds()
                if b.GetBeginAtomIdx() in rset and b.GetEndAtomIdx() in rset
                and b.GetBondType() == Chem.BondType.DOUBLE
                and b.GetBeginAtom().GetSymbol() == "C" and b.GetEndAtom().GetSymbol() == "C"
            )
            if db_cc >= 2:
                out.append("NONAROM_POLYENE_RING")
        elif n == 6:
            has_no = any(
                b.GetBeginAtomIdx() in rset and b.GetEndAtomIdx() in rset
                and {b.GetBeginAtom().GetSymbol(), b.GetEndAtom().GetSymbol()} == {"N", "O"}
                for b in mol.GetBonds()
            )
            if has_no:
                max_shared = max(
                    (len(rset & other) for j, other in enumerate(atom_rings) if j != idx),
                    default=0,
                )
                if max_shared <= 2:
                    out.append("SUSPICIOUS_6RING_NO")
    return sorted(set(out))

def structure_sanity_flags(reactants: list[str], products: list[str]) -> list[str]:
    """Flag gross topological, aromaticity, and duplicate errors missed by formula/HRMS checks.

    Scans BOTH reactants and products (single-side and reaction-level):
    - ``NONAROM_POLYENE_RING``: broken-aryl polyene ring (size >= 7, >= 2 C=C) on either side.
    - ``SUSPICIOUS_6RING_NO``: non-bridged 6-membered N-O ring on either side.
    - ``UNEXPECTED_MACROCYCLE``: product has a ring of size >= 8 absent in reactants.
    - ``AROMATIC_RING_LOST``: total aromatic rings drop by >= 2 from reactants to products.
    - ``REACTANT_AROMATIC_MISMATCH``: aromatic count rises while a reactant has a polyene ring.
    - ``DUPLICATE_PRODUCT_ISOMERS``: multi-product list contains identical full InChIKeys.
    """
    from rdkit import Chem
    from rdkit.Chem import rdMolDescriptors
    r_list = [x for x in (reactants or []) if str(x or "").strip()]
    p_list = [x for x in (products or []) if str(x or "").strip()]
    if not r_list and not p_list:
        return []
    r_mols = [Chem.MolFromSmiles(x) for x in r_list]
    p_mols = [Chem.MolFromSmiles(x) for x in p_list]
    if any(m is None for m in r_mols) or any(m is None for m in p_mols):
        return []
    out: set[str] = set()
    r_polyene = False
    for s in r_list:
        mf = molecule_sanity_flags(s)
        if "NONAROM_POLYENE_RING" in mf:
            r_polyene = True
        out.update(mf)
    for s in p_list:
        out.update(molecule_sanity_flags(s))
    if r_mols and p_mols:
        r_max_ring = max((len(ring) for m in r_mols for ring in m.GetRingInfo().AtomRings()), default=0)
        p_max_ring = max((len(ring) for m in p_mols for ring in m.GetRingInfo().AtomRings()), default=0)
        if p_max_ring >= 8 and r_max_ring < 8:
            out.add("UNEXPECTED_MACROCYCLE")
        r_arom = sum(rdMolDescriptors.CalcNumAromaticRings(m) for m in r_mols)
        p_arom = sum(rdMolDescriptors.CalcNumAromaticRings(m) for m in p_mols)
        if r_arom - p_arom >= 2:
            out.add("AROMATIC_RING_LOST")
        if r_polyene and r_arom < p_arom:
            out.add("REACTANT_AROMATIC_MISMATCH")
    if len(p_mols) > 1:
        p_iks = [Chem.MolToInchiKey(m) for m in p_mols]
        if len(set(p_iks)) < len(p_iks):
            out.add("DUPLICATE_PRODUCT_ISOMERS")
    return sorted(out)

def validate_structure(structure: dict[str, Any] | None) -> tuple[dict[str, Any], list[str], str]:
    """Validate/canonicalize structures, retaining every V1.1 ring claim field."""
    s = copy.deepcopy(structure or {}); flags: list[str] = []
    required = ["dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes",
                "target_carbocycle_sizes", "author_ring_description", "ring_assignment"]
    for key in required:
        if key not in s: s[key] = None; flags.append(f"MISSING_{key.upper()}")
    for key in ("reactants", "products", "formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes"):
        if isinstance(s.get(key), str): s[key] = [s[key]]
    reaction = s.get("reaction_smiles")
    if isinstance(reaction, str) and reaction.strip():
        s["reaction_smiles"] = reaction.strip()
        if reaction.count(">>") != 1: raise ValueError("reaction_smiles must contain exactly one >>")
        left, right = reaction.split(">>", 1)
        # An explicit reaction SMILES is authoritative over stale reactants/products.
        s["reactants"] = [x for x in left.split(".") if x]; s["products"] = [x for x in right.split(".") if x]
    try:
        s["reactants"] = [_canonical_smiles(x) for x in (_component_list(s.get("reactants")) or [])]
        s["products"] = [_canonical_smiles(x) for x in (_component_list(s.get("products")) or [])]
        missing_left = not s["reactants"]; missing_right = not s["products"]
        if not missing_left and not missing_right:
            from rdkit.Chem import rdChemReactions
            rxn_smiles = f"{'.'.join(s['reactants'])}>>{'.'.join(s['products'])}"
            if rdChemReactions.ReactionFromSmarts(rxn_smiles, useSmiles=True) is None: raise ValueError("RDKit reaction could not be created")
            flags.extend(structure_sanity_flags(s["reactants"], s["products"]))
            s["reaction_smiles"] = rxn_smiles; s["structure_status"] = "valid" if not flags else "needs_review"
        else:
            s["reaction_smiles"] = None
            if missing_left and missing_right: flags.extend(UNRESOLVED_FLAGS); s["structure_status"] = "unresolved"
            elif missing_left: flags.append("STRUCTURE_PARTIAL_NO_REACTANTS"); s["structure_status"] = "partial"
            else: flags.append("STRUCTURE_PARTIAL_NO_PRODUCTS"); s["structure_status"] = "partial"
        if s["products"]: s["product_ring_sizes"], s["product_carbocycle_sizes"] = _ring_sizes(s["products"])
        if s["structure_status"] in {"unresolved", "invalid", "needs_review", "partial"}: flags.append("STRUCTURE_NEEDS_REVIEW")
    except Exception:
        s["structure_status"] = "invalid"; flags.append("STRUCTURE_INVALID")
    s["structure_hash"] = sha256_json({k: s.get(k) for k in sorted(s) if k != "structure_hash"})
    return s, sorted(set(flags)), s["structure_status"]
def render_structure_svg(structure: dict[str, Any]) -> str | None:
    """Render a validated/partial structure to a safe vector SVG string."""
    if structure.get("structure_status") not in {"valid", "needs_review", "partial"}: return None
    try:
        from rdkit import Chem
        from rdkit.Chem import rdChemReactions
        from rdkit.Chem.Draw import rdMolDraw2D
        if structure.get("structure_status") == "partial" and not structure.get("reactants"):
            mols = [Chem.MolFromSmiles(x) for x in structure.get("products") or []]
            if not mols or any(m is None for m in mols): return None
            cols = min(3, len(mols)); rows = (len(mols) + cols - 1) // cols
            drawer = rdMolDraw2D.MolDraw2DSVG(360 * cols, 240 * rows, 360, 240); drawer.DrawMolecules(mols)
        else:
            rxn_smiles = f"{'.'.join(structure.get('reactants') or [])}>>{'.'.join(structure.get('products') or [])}"
            rxn = rdChemReactions.ReactionFromSmarts(rxn_smiles, useSmiles=True)
            if rxn is None: return None
            # A wider fixed canvas plus RDKit's own padding keeps long reactions
            # and wedge bonds inside the viewBox; the browser scales it with
            # object-fit:contain instead of clipping it.
            drawer = rdMolDraw2D.MolDraw2DSVG(1080, 300); drawer.DrawReaction(rxn)
        drawer.FinishDrawing(); svg = drawer.GetDrawingText()
        return svg if "<svg" in svg else None
    except Exception:
        return None


def render_structure(structure: dict[str, Any], out_path: str | Path) -> str | None:
    """Persist a validated/partial structure as vector SVG using MolDraw2DSVG."""
    svg = render_structure_svg(structure)
    if svg is None: return None
    out = Path(out_path); write_text_atomic(out, svg); return str(out)
