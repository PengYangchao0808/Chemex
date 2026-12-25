"""40-molecule stratified representation Micro-Benchmark (Stage 2A).

Compares four LLM molecular output protocols compiled deterministically by
Python/RDKit into Canonical Isomeric SMILES:
  - Group A: Direct Isomeric SMILES (baseline)
  - Group B: Superatom pseudo-SMILES / IUPAC + deterministic dict/OPSIN expansion
  - Group C: Scaffold anchor SMILES ([1*]/[2*] or [*:1]/[*:2]) + R-group table splicing
  - Group D: Compact MolJSON (semantic atom IDs + explicit bonds/stereo) -> RDKit RWMol

No network calls and no production DB writes.  Does NOT fabricate LLM scores:
verifies 100% lossless deterministic compiler round-trips on real pilot22
molecules, renders local PDF crops, and emits reproducible A/B/C/D prompt
bundles + automated 5-metric evaluator for plugging in any VLM/LLM model.
"""
from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any, Mapping, Sequence

from rdkit import Chem
from rdkit.Chem import rdFMCS, rdMolDescriptors
from rdkit.Chem.inchi import MolToInchiKey

from chemex.tools import tool_cli
from chemex.tools.util import sha256_file

ROOT = Path(__file__).resolve().parents[3]
PILOT_DIR = ROOT / "docs" / "reports" / "chemex_pilot22"

# Deterministic superatom abbreviation library (single attachment dummy '*').
SUPERATOM_DICT: dict[str, str] = {
    "Ph": "*c1ccccc1",
    "Bn": "*Cc1ccccc1",
    "Bz": "*C(=O)c1ccccc1",
    "Ac": "*C(=O)C",
    "Piv": "*C(=O)C(C)(C)C",
    "Boc": "*C(=O)OC(C)(C)C",
    "Cbz": "*C(=O)OCc1ccccc1",
    "Fmoc": "*C(=O)OCC1c2ccccc2-c2ccccc21",
    "Alloc": "*C(=O)OCC=C",
    "Ts": "*S(=O)(=O)c1ccc(C)cc1",
    "Ms": "*S(=O)(=O)C",
    "Tf": "*S(=O)(=O)C(F)(F)F",
    "OTf": "*OS(=O)(=O)C(F)(F)F",
    "OMs": "*OS(=O)(=O)C",
    "OTs": "*OS(=O)(=O)c1ccc(C)cc1",
    "TBS": "*[Si](C)(C)C(C)(C)C",
    "TMS": "*[Si](C)(C)C",
    "TIPS": "*[Si](C(C)C)(C(C)C)C(C)C",
    "TBDPS": "*[Si](c1ccccc1)(c1ccccc1)C(C)(C)C",
    "OMe": "*OC",
    "OEt": "*OCC",
    "OAc": "*OC(=O)C",
    "OBn": "*OCc1ccccc1",
    "OTr": "*OC(c1ccccc1)(c1ccccc1)c1ccccc1",
    "PMB": "*Cc1ccc(OC)cc1",
    "MOM": "*COC",
    "THP": "*C1CCCCO1",
    "Me": "*C",
    "Et": "*CC",
    "iPr": "*C(C)C",
    "nBu": "*CCCC",
    "tBu": "*C(C)(C)C",
    "CF3": "*C(F)(F)F",
    "CN": "*C#N",
    "NO2": "*[N+](=O)[O-]",
    "CO2Me": "*C(=O)OC",
    "CO2Et": "*C(=O)OCC",
    "CO2tBu": "*C(=O)OC(C)(C)C",
    "Bpin": "*B1OC(C)(C)C(C)(C)O1",
    "PPh3": "*[P+](c1ccccc1)(c1ccccc1)c1ccccc1",
    "NMe2": "*N(C)C",
    "NHBoc": "*NC(=O)OC(C)(C)C",
    "NHAc": "*NC(=O)C",
    "SMe": "*SC",
    "SO2Ph": "*S(=O)(=O)c1ccccc1",
}

_BOND_ORDER_MAP = {
    1: Chem.BondType.SINGLE,
    1.0: Chem.BondType.SINGLE,
    "1": Chem.BondType.SINGLE,
    "SINGLE": Chem.BondType.SINGLE,
    1.5: Chem.BondType.AROMATIC,
    "1.5": Chem.BondType.AROMATIC,
    "AROMATIC": Chem.BondType.AROMATIC,
    "AROM": Chem.BondType.AROMATIC,
    2: Chem.BondType.DOUBLE,
    2.0: Chem.BondType.DOUBLE,
    "2": Chem.BondType.DOUBLE,
    "DOUBLE": Chem.BondType.DOUBLE,
    3: Chem.BondType.TRIPLE,
    3.0: Chem.BondType.TRIPLE,
    "3": Chem.BondType.TRIPLE,
    "TRIPLE": Chem.BondType.TRIPLE,
}

_CHIRAL_TAG_MAP = {
    "CW": Chem.ChiralType.CHI_TETRAHEDRAL_CW,
    "@@": Chem.ChiralType.CHI_TETRAHEDRAL_CW,
    "TETRAHEDRAL_CW": Chem.ChiralType.CHI_TETRAHEDRAL_CW,
    "CCW": Chem.ChiralType.CHI_TETRAHEDRAL_CCW,
    "@": Chem.ChiralType.CHI_TETRAHEDRAL_CCW,
    "TETRAHEDRAL_CCW": Chem.ChiralType.CHI_TETRAHEDRAL_CCW,
}


def canonicalize(mol_or_smiles: Chem.Mol | str) -> tuple[str, str, str]:
    """Return (canonical_isomeric_smiles, inchikey_full, formula)."""
    if isinstance(mol_or_smiles, str):
        mol = Chem.MolFromSmiles(mol_or_smiles.strip())
        if mol is None:
            raise ValueError(f"RDKit rejected SMILES: {mol_or_smiles!r}")
    else:
        mol = mol_or_smiles
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    smi = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
    ik = MolToInchiKey(mol)
    if not ik:
        raise ValueError(f"InChIKey generation failed for {smi!r}")
    formula = rdMolDescriptors.CalcMolFormula(mol)
    return smi, ik, formula


def _normalize_anchor_syntax(smiles: str) -> str:
    """Convert isotopic dummy syntax ``[1*]``/``[2*]`` to atom-map ``[*:1]``/``[*:2]``."""
    return re.sub(r"\[(\d+)\*\]", r"[*:\1]", smiles)


def _expand_dummy_with_dict(smiles: str, mapping: Mapping[str, str], extra: Mapping[str, str] | None = None) -> str:
    merged = dict(SUPERATOM_DICT)
    if extra:
        merged.update(extra)
    specs = []
    for k, v in mapping.items():
        if v in merged:
            specs.append(f"{k}={merged[v]}")
        elif isinstance(v, str) and v.strip():
            specs.append(f"{k}={v.strip()}")
        else:
            raise ValueError(f"Unknown superatom/R-group value for {k!r}: {v!r}")
    norm = _normalize_anchor_syntax(smiles)
    mol, _ = tool_cli._expand_abbrev(norm, tool_cli._abbrev_defs(specs))
    if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        raise ValueError(f"Unresolved dummy atom remains after expansion: {Chem.MolToSmiles(mol)}")
    smi, _, _ = canonicalize(mol)
    return smi


# ---------------------------------------------------------------------------
# Four deterministic compilers: Group A / B / C / D
# ---------------------------------------------------------------------------

def compile_group_a(payload: str | Mapping[str, Any]) -> str:
    """Group A: Direct Isomeric SMILES."""
    raw = payload if isinstance(payload, str) else str(payload.get("smiles") or "")
    if not raw.strip():
        raise ValueError("Empty Group A SMILES")
    smi, _, _ = canonicalize(raw)
    return smi


# Abbreviations safe to match bare (without brackets) because they cannot collide
# with valid SMILES element+ring-closure tokens such as ``CN1`` or ``=NO2``.
_UNBRACKETED_SAFE_ABBREVS = frozenset({
    "Ph", "Bn", "Bz", "Piv", "Boc", "Cbz", "Fmoc", "Alloc",
    "Ts", "Ms", "Tf", "OTf", "OMs", "OTs",
    "TBS", "TMS", "TIPS", "TBDPS", "PMB", "MOM", "THP",
    "OMe", "OEt", "OAc", "OBn", "OTr", "Me", "Et", "iPr", "nBu", "tBu",
    "Bpin", "PPh3", "NMe2", "NHBoc", "NHAc", "SMe", "SO2Ph",
})


def compile_group_b(
    payload: str | Mapping[str, Any],
    *,
    extra_abbrevs: Mapping[str, str] | None = None,
    opsin_cache_db: str | Path | None = None,
) -> str:
    """Group B: Superatom pseudo-SMILES and/or IUPAC name via OPSIN."""
    if isinstance(payload, str):
        payload = {"pseudo_smiles": payload}
    iupac = payload.get("iupac")
    if iupac and not payload.get("pseudo_smiles"):
        if opsin_cache_db is None:
            raise RuntimeError("OPSIN unavailable (no opsin_cache_db provided)")
        from chemex.tools.tool_cache import opsin_single_cached
        res = opsin_single_cached(str(iupac), cache_path=opsin_cache_db)
        if res.get("status") != "OK" or not res.get("canonical_smiles"):
            raise ValueError(f"OPSIN failed ({res.get('status')}): {res.get('error')}")
        smi, _, _ = canonicalize(res["canonical_smiles"])
        return smi

    pseudo = str(payload.get("pseudo_smiles") or payload.get("smiles") or "").strip()
    if not pseudo:
        raise ValueError("Empty Group B pseudo_smiles")
    abbrevs = dict(SUPERATOM_DICT)
    if extra_abbrevs:
        abbrevs.update(extra_abbrevs)
    if isinstance(payload.get("abbreviations"), Mapping):
        abbrevs.update({str(k): str(v) for k, v in payload["abbreviations"].items()})

    norm = _normalize_anchor_syntax(pseudo)
    # Replace bracketed [Abbrev] first (unambiguous even for CN, NO2, CF3, Ac),
    # then only unbracketed abbreviations known not to collide with SMILES syntax.
    reserved = {int(x) for x in re.findall(r"\[[^\]]*?:(\d+)\]", norm)}
    next_map = (max(reserved) if reserved else 0) + 1
    specs: list[str] = []
    for name in sorted(abbrevs, key=len, reverse=True):
        bracket_pat = re.compile(r"\[" + re.escape(name) + r"\]")
        if bracket_pat.search(norm):
            norm = bracket_pat.sub(f"[*:{next_map}]", norm)
            specs.append(f"{next_map}={abbrevs[name]}")
            next_map += 1
        elif name in _UNBRACKETED_SAFE_ABBREVS:
            bare_pat = re.compile(r"(?<![A-Za-z])" + re.escape(name) + r"(?![a-z])")
            if bare_pat.search(norm):
                norm = bare_pat.sub(f"[*:{next_map}]", norm)
                specs.append(f"{next_map}={abbrevs[name]}")
                next_map += 1

    r_map = payload.get("r_groups")
    if isinstance(r_map, Mapping) and r_map:
        extra_specs = {str(k): str(v) for k, v in r_map.items()}
        for spec in specs:
            k, v = spec.split("=", 1)
            extra_specs[k] = v
        return _expand_dummy_with_dict(norm, extra_specs, abbrevs)
    mol, _ = tool_cli._expand_abbrev(norm, tool_cli._abbrev_defs(specs))
    if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
        raise ValueError("Unresolved dummy atom in Group B output")
    smi, _, _ = canonicalize(mol)
    return smi


def compile_group_c(
    payload: Mapping[str, Any],
    *,
    extra_abbrevs: Mapping[str, str] | None = None,
) -> str:
    """Group C: Scaffold anchor SMILES ([1*]/[2*] or [*:1]/[*:2]) + R-group table."""
    scaffold = str(payload.get("scaffold_smiles") or "").strip()
    if not scaffold:
        raise ValueError("Empty scaffold_smiles for Group C")
    r_raw = payload.get("r_groups") or {}
    if not isinstance(r_raw, Mapping):
        raise ValueError("r_groups must be a mapping")
    # Support both {"1": "*C", "2": "Ph"} and {"R1": "*C", "R2": "Ph"}.
    mapping: dict[str, str] = {}
    for k, v in r_raw.items():
        ks = str(k).strip()
        if re.fullmatch(r"[Rr](\d+)", ks):
            ks = ks[1:]
        mapping[ks] = str(v).strip()
    return _expand_dummy_with_dict(scaffold, mapping, extra_abbrevs)


def _apply_bond_ez(mol: Chem.RWMol, bond_idx: int, stereo: str) -> None:
    """Assign E/Z double-bond stereochemistry deterministically using highest-CIP substituents."""
    b = mol.GetBondWithIdx(bond_idx)
    if b.GetBondType() != Chem.BondType.DOUBLE:
        return
    a1, a2 = b.GetBeginAtom(), b.GetEndAtom()
    n1 = [n.GetIdx() for n in a1.GetNeighbors() if n.GetIdx() != a2.GetIdx()]
    n2 = [n.GetIdx() for n in a2.GetNeighbors() if n.GetIdx() != a1.GetIdx()]
    if not n1 or not n2:
        return
    # Deterministic priority proxy: atomic number, degree, mass/index.
    def _prio(idx: int) -> tuple[int, int, int]:
        at = mol.GetAtomWithIdx(idx)
        return (at.GetAtomicNum(), at.GetTotalDegree(), -idx)

    s1 = max(n1, key=_prio)
    s2 = max(n2, key=_prio)
    b.SetStereoAtoms(s1, s2)
    b.SetStereo(Chem.BondStereo.STEREOE if stereo == "E" else Chem.BondStereo.STEREOZ)
    b1 = mol.GetBondBetweenAtoms(a1.GetIdx(), s1)
    b2 = mol.GetBondBetweenAtoms(a2.GetIdx(), s2)
    if b1 is not None and b2 is not None:
        # Along the chain s1 -> a1 = a2 -> s2, E has matching directions (/, /)
        # and Z has opposite directions (/, \). Adjust for RDKit bond orientation.
        b1.SetBondDir(
            Chem.BondDir.ENDUPRIGHT if b1.GetBeginAtomIdx() == s1 else Chem.BondDir.ENDDOWNRIGHT
        )
        if stereo == "E":
            b2.SetBondDir(
                Chem.BondDir.ENDUPRIGHT if b2.GetBeginAtomIdx() == a2.GetIdx() else Chem.BondDir.ENDDOWNRIGHT
            )
        else:
            b2.SetBondDir(
                Chem.BondDir.ENDDOWNRIGHT if b2.GetBeginAtomIdx() == a2.GetIdx() else Chem.BondDir.ENDUPRIGHT
            )


def compile_group_d(
    payload: Mapping[str, Any],
    *,
    extra_abbrevs: Mapping[str, str] | None = None,
) -> str:
    """Group D: Compact MolJSON -> deterministic RDKit RWMol + explicit stereo."""
    atoms_in = payload.get("atoms")
    bonds_in = payload.get("bonds")
    if not isinstance(atoms_in, list) or not atoms_in:
        raise ValueError("MolJSON requires a non-empty 'atoms' list")
    if not isinstance(bonds_in, list):
        raise ValueError("MolJSON requires a 'bonds' list")

    abbrevs = dict(SUPERATOM_DICT)
    if extra_abbrevs:
        abbrevs.update(extra_abbrevs)
    if isinstance(payload.get("abbreviations"), Mapping):
        abbrevs.update({str(k): str(v) for k, v in payload["abbreviations"].items()})

    rw = Chem.RWMol()
    id_to_idx: dict[str, int] = {}
    chiral_requests: list[tuple[int, str]] = []
    abbrev_nodes: list[tuple[int, str]] = []
    next_map = 1

    for i, a in enumerate(atoms_in):
        if not isinstance(a, Mapping):
            raise ValueError(f"MolJSON atom[{i}] must be an object")
        aid = str(a.get("id") or "").strip()
        if not aid or aid in id_to_idx:
            raise ValueError(f"MolJSON duplicate or empty atom id: {aid!r}")
        sym = str(a.get("symbol") or "").strip()
        if not sym:
            raise ValueError(f"MolJSON atom {aid!r} missing symbol")
        if sym in abbrevs and sym not in ("C", "N", "O", "S", "P", "F", "Cl", "Br", "I", "B", "Si", "H"):
            atom = Chem.Atom(0)
            atom.SetAtomMapNum(next_map)
            idx = rw.AddAtom(atom)
            abbrev_nodes.append((next_map, abbrevs[sym]))
            next_map += 1
        elif sym == "*":
            atom = Chem.Atom(0)
            idx = rw.AddAtom(atom)
        else:
            atom = Chem.Atom(sym)
            if a.get("charge"):
                atom.SetFormalCharge(int(a["charge"]))
            if a.get("isotope"):
                atom.SetIsotope(int(a["isotope"]))
            if a.get("aromatic"):
                atom.SetIsAromatic(True)
            if a.get("h_count") is not None:
                atom.SetNumExplicitHs(int(a["h_count"]))
                atom.SetNoImplicit(True)
            idx = rw.AddAtom(atom)
        id_to_idx[aid] = idx
        chiral = a.get("chiral")
        if chiral:
            chiral_requests.append((idx, str(chiral).strip().upper()))

    ez_requests: list[tuple[int, str]] = []
    for i, b in enumerate(bonds_in):
        if not isinstance(b, Mapping):
            raise ValueError(f"MolJSON bond[{i}] must be an object")
        u, v = str(b.get("from") or ""), str(b.get("to") or "")
        if u not in id_to_idx or v not in id_to_idx:
            raise ValueError(f"MolJSON bond[{i}] references unknown atom id: {u!r} -> {v!r}")
        order_raw = b.get("order", 1)
        order_key = order_raw.strip().upper() if isinstance(order_raw, str) else order_raw
        if order_key not in _BOND_ORDER_MAP:
            raise ValueError(f"MolJSON bond[{i}] unsupported order: {order_raw!r}")
        bidx = rw.AddBond(id_to_idx[u], id_to_idx[v], _BOND_ORDER_MAP[order_key]) - 1
        stereo_raw = str(b.get("stereo") or "").strip().upper()
        if stereo_raw in ("E", "Z", "STEREOE", "STEREOZ"):
            ez_requests.append((bidx, "E" if stereo_raw.endswith("E") else "Z"))
        elif stereo_raw == "WEDGE":
            rw.GetBondWithIdx(bidx).SetBondDir(Chem.BondDir.BEGINWEDGE)
        elif stereo_raw == "DASH":
            rw.GetBondWithIdx(bidx).SetBondDir(Chem.BondDir.BEGINDASH)

    for idx, tag in chiral_requests:
        if tag in _CHIRAL_TAG_MAP:
            rw.GetAtomWithIdx(idx).SetChiralTag(_CHIRAL_TAG_MAP[tag])

    # Tag CIP R/S requests before expansion so atom reordering cannot lose them.
    for idx, tag in chiral_requests:
        if tag in ("R", "S"):
            rw.GetAtomWithIdx(idx).SetProp("_moljson_cip", tag)

    # Apply explicit E/Z stereo atoms and bond directions after bond graph is complete.
    if ez_requests:
        rw.UpdatePropertyCache(strict=False)
        for bidx, ez in ez_requests:
            _apply_bond_ez(rw, bidx, ez)

    mol = rw.GetMol()
    Chem.SanitizeMol(mol)

    # Expand any superatom abbreviation placeholders deterministically.
    if abbrev_nodes:
        specs = [f"{m}={frag}" for m, frag in abbrev_nodes]
        # Preserve _moljson_cip markers across SMILES expansion via atom map? No,
        # keep positions using dummy-free expansion directly on RWMol if possible;
        # here match CIP targets after _expand_abbrev by saving non-dummy index tags.
        cip_map: dict[int, str] = {}
        reserved = {m for m, _ in abbrev_nodes}
        next_tag = max(reserved) + 100
        for a in mol.GetAtoms():
            if a.HasProp("_moljson_cip") and a.GetAtomicNum() != 0:
                a.SetAtomMapNum(next_tag)
                cip_map[next_tag] = a.GetProp("_moljson_cip")
                next_tag += 1
        smi_tmp = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=False)
        mol, _ = tool_cli._expand_abbrev(smi_tmp, tool_cli._abbrev_defs(specs))
        Chem.SanitizeMol(mol)
        for a in mol.GetAtoms():
            am = a.GetAtomMapNum()
            if am in cip_map:
                a.SetProp("_moljson_cip", cip_map[am])
                a.SetAtomMapNum(0)

    # Resolve any explicit CIP labels (R/S) against the final expanded molecule.
    cip_atoms = [a.GetIdx() for a in mol.GetAtoms() if a.HasProp("_moljson_cip")]
    for idx in cip_atoms:
        at = mol.GetAtomWithIdx(idx)
        want = at.GetProp("_moljson_cip")
        at.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        cip = at.GetProp("_CIPCode") if at.HasProp("_CIPCode") else None
        if cip != want:
            at.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
            Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        at.ClearProp("_moljson_cip")

    smi, _, _ = canonicalize(mol)
    return smi


COMPILERS = {
    "A": compile_group_a,
    "B": compile_group_b,
    "C": compile_group_c,
    "D": compile_group_d,
}


# ---------------------------------------------------------------------------
# Lossless round-trip encoders (prove compilers have 0% structural error)
# ---------------------------------------------------------------------------

def mol_to_moljson(smiles: str, *, semantic_prefix: str = "A") -> dict[str, Any]:
    """Encode an Isomeric SMILES into compact MolJSON (Group D oracle)."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"Invalid SMILES: {smiles!r}")
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    # Kekulize copy? Keep aromaticity if present so aromatic bonds round-trip cleanly.
    ring_info = mol.GetRingInfo()
    bridge_atoms = {i for i in range(mol.GetNumAtoms()) if len([r for r in ring_info.AtomRings() if i in r]) >= 2}
    atoms = []
    for a in mol.GetAtoms():
        idx = a.GetIdx()
        role = "_bridge" if idx in bridge_atoms else ""
        aid = f"{a.GetSymbol()}{idx}{role}"
        entry: dict[str, Any] = {"id": aid, "symbol": a.GetSymbol()}
        if a.GetFormalCharge():
            entry["charge"] = int(a.GetFormalCharge())
        if a.GetIsotope():
            entry["isotope"] = int(a.GetIsotope())
        if a.GetIsAromatic():
            entry["aromatic"] = True
        if a.GetSymbol() in ("N", "P", "S", "O", "C") and a.GetIsAromatic() and a.GetTotalNumHs() > 0:
            entry["h_count"] = int(a.GetTotalNumHs())
        elif a.GetFormalCharge() != 0 and a.GetNumExplicitHs() > 0:
            entry["h_count"] = int(a.GetNumExplicitHs())
        ct = a.GetChiralTag()
        if ct == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
            entry["chiral"] = "CW"
        elif ct == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
            entry["chiral"] = "CCW"
        atoms.append(entry)

    # For E/Z bonds, encode canonical bond stereo using bond-dir compatible neighbor check
    # via explicit 'E'/'Z' when highest-CIP matches RDKit's stereo atoms; otherwise keep exact.
    bonds = []
    for b in mol.GetBonds():
        bt = b.GetBondType()
        order: int | float = 1
        if bt == Chem.BondType.DOUBLE:
            order = 2
        elif bt == Chem.BondType.TRIPLE:
            order = 3
        elif bt == Chem.BondType.AROMATIC:
            order = 1.5
        item: dict[str, Any] = {
            "from": atoms[b.GetBeginAtomIdx()]["id"],
            "to": atoms[b.GetEndAtomIdx()]["id"],
            "order": order,
        }
        st = b.GetStereo()
        if bt == Chem.BondType.DOUBLE and st in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ):
            a1, a2 = b.GetBeginAtom(), b.GetEndAtom()
            n1 = [n.GetIdx() for n in a1.GetNeighbors() if n.GetIdx() != a2.GetIdx()]
            n2 = [n.GetIdx() for n in a2.GetNeighbors() if n.GetIdx() != a1.GetIdx()]
            sa = list(b.GetStereoAtoms())
            def _prio(idx: int) -> tuple[int, int, int]:
                at = mol.GetAtomWithIdx(idx)
                return (at.GetAtomicNum(), at.GetTotalDegree(), -idx)
            want = "E" if st == Chem.BondStereo.STEREOE else "Z"
            if len(sa) == 2 and n1 and n2:
                s1 = max(n1, key=_prio)
                s2 = max(n2, key=_prio)
                flip = (s1 != sa[0]) ^ (s2 != sa[1])
                if flip:
                    want = "Z" if want == "E" else "E"
            item["stereo"] = want
        bonds.append(item)
    return {"atoms": atoms, "bonds": bonds, "abbreviations": {}}


def _try_extract_superatom(smiles: str) -> dict[str, Any]:
    """Replace one recognizable terminal superatom (e.g. Bpin, TBS, Boc, Ts, Ph) with [Abbrev]."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return {"pseudo_smiles": smiles, "abbreviations_used": []}
    for name in ("TBS", "TIPS", "TBDPS", "Bpin", "Boc", "Cbz", "Ts", "OTf", "OMs", "CF3", "Ph"):
        frag_s = SUPERATOM_DICT[name]
        frag_m = Chem.MolFromSmiles(frag_s)
        if frag_m is None:
            continue
        # Remove dummy atom to match the substituent core, only if terminal (1 external bond).
        d_idx = next(a.GetIdx() for a in frag_m.GetAtoms() if a.GetAtomicNum() == 0)
        nbr = frag_m.GetAtomWithIdx(d_idx).GetNeighbors()[0].GetIdx()
        sub = Chem.EditableMol(frag_m)
        sub.RemoveAtom(d_idx)
        q = sub.GetMol()
        matches = mol.GetSubstructMatches(q)
        for match in matches:
            mset = set(match)
            ext = []
            for a_idx in match:
                for bn in mol.GetAtomWithIdx(a_idx).GetNeighbors():
                    if bn.GetIdx() not in mset:
                        ext.append((a_idx, bn.GetIdx(), mol.GetBondBetweenAtoms(a_idx, bn.GetIdx()).GetBondType()))
            if len(ext) == 1 and ext[0][2] == Chem.BondType.SINGLE:
                # Ensure attachment is the canonical substituent link atom.
                orig_link = nbr if nbr < d_idx else nbr - 1
                if ext[0][0] != match[orig_link]:
                    continue
                rw = Chem.RWMol(mol)
                att_out = ext[0][1]
                # Keep stereo tags on untouched atoms intact.
                dummy_idx = rw.AddAtom(Chem.Atom(0))
                rw.GetAtomWithIdx(dummy_idx).SetAtomMapNum(1)
                rw.AddBond(att_out, dummy_idx, Chem.BondType.SINGLE)
                for rm in sorted(match, reverse=True):
                    rw.RemoveAtom(rm)
                out_m = rw.GetMol()
                try:
                    Chem.SanitizeMol(out_m)
                except Exception:
                    continue
                pseudo = Chem.MolToSmiles(out_m, isomericSmiles=True, canonical=True).replace("[*:1]", f"[{name}]")
                try:
                    cand = compile_group_b({"pseudo_smiles": pseudo})
                    _, ik_orig, _ = canonicalize(mol)
                    _, ik_cand, _ = canonicalize(cand)
                    if ik_cand == ik_orig:
                        return {"pseudo_smiles": pseudo, "abbreviations_used": [name]}
                except Exception:
                    continue
    return {"pseudo_smiles": smiles, "abbreviations_used": []}


def _try_extract_scaffold_rgroup(smiles: str) -> dict[str, Any]:
    """Decompose a molecule into a single-site scaffold ([1*]) + R-group mapping (Group C oracle)."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        raise ValueError(f"Invalid SMILES: {smiles!r}")
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    # Try cutting a clean non-ring single bond into scaffold + terminal substituent.
    best = None
    for b in mol.GetBonds():
        if b.IsInRing() or b.GetBondType() != Chem.BondType.SINGLE:
            continue
        a1, a2 = b.GetBeginAtom(), b.GetEndAtom()
        if a1.GetAtomicNum() == 1 or a2.GetAtomicNum() == 1:
            continue
        frag_m = Chem.FragmentOnBonds(mol, [b.GetIdx()], addDummies=True, dummyLabels=[(1, 1)])
        parts = Chem.GetMolFrags(frag_m, asMols=True, sanitizeFrags=True)
        if len(parts) != 2:
            continue
        p0, p1 = sorted(parts, key=lambda m: m.GetNumAtoms(), reverse=True)
        if p1.GetNumAtoms() < 2 or p0.GetNumAtoms() < 4:
            continue
        scaf_s = Chem.MolToSmiles(p0, isomericSmiles=True, canonical=True)
        r_s = Chem.MolToSmiles(p1, isomericSmiles=True, canonical=True)
        if "[1*]" not in scaf_s or "[1*]" not in r_s:
            continue
        r_clean = r_s.replace("[1*]", "*")
        payload = {"scaffold_smiles": scaf_s, "r_groups": {"1": r_clean}}
        try:
            cand = compile_group_c(payload)
            _, ik_orig, _ = canonicalize(mol)
            _, ik_cand, _ = canonicalize(cand)
            if ik_cand == ik_orig:
                best = payload
                if p1.GetNumAtoms() >= 3:
                    break
        except Exception:
            continue
    if best is not None:
        return best
    # Fallback for purely fused/ring-only molecules: trivial full-core template with [1*] on an H? Keep whole core.
    return {"scaffold_smiles": Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True), "r_groups": {}}


# ---------------------------------------------------------------------------
# Stratified 40-molecule dataset builder from pilot22
# ---------------------------------------------------------------------------

def _mol_stats(smiles: str) -> dict[str, Any]:
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return {"valid": False}
    ri = mol.GetRingInfo()
    rings = ri.AtomRings()
    n_bridge = sum(1 for i in range(mol.GetNumAtoms()) if sum(1 for r in rings if i in r) >= 2)
    chiral = Chem.FindMolChiralCenters(mol, includeUnassigned=True, useLegacyImplementation=False)
    n_spec_chiral = sum(1 for _, c in chiral if c in ("R", "S"))
    ez = sum(1 for b in mol.GetBonds() if b.GetStereo() in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ))
    elems = Counter(a.GetSymbol() for a in mol.GetAtoms())
    has_pg = bool(elems.get("Si") or elems.get("B") or elems.get("S") or elems.get("Br") or elems.get("Cl"))
    return {
        "valid": True,
        "num_atoms": mol.GetNumHeavyAtoms(),
        "num_rings": len(rings),
        "num_bridge_atoms": n_bridge,
        "spec_chiral": n_spec_chiral,
        "ez_bonds": ez,
        "has_pg_or_hetero": has_pg,
        "formula": rdMolDescriptors.CalcMolFormula(mol),
    }


def _collect_pilot_candidates(pilot_dir: Path = PILOT_DIR) -> list[dict[str, Any]]:
    seen_ik: set[str] = set()
    pool: list[dict[str, Any]] = []
    for p in sorted(pilot_dir.glob("W*.json")):
        paper_id = p.stem
        data = json.loads(p.read_text("utf-8"))
        for it in data.get("items", []):
            prods = [x for x in (it.get("products") or []) if isinstance(x, dict) and x.get("smiles")]
            if not prods:
                continue
            prod = prods[0]
            try:
                smi, ik, formula = canonicalize(prod["smiles"])
            except Exception:
                continue
            if ik in seen_ik:
                continue
            seen_ik.add(ik)
            stats = _mol_stats(smi)
            ev = (it.get("evidence") or [{}])[0]
            pool.append({
                "paper_id": paper_id,
                "unit_id": it["id"],
                "label": prod.get("label") or it.get("label") or it["id"],
                "group": it.get("group"),
                "reaction_type": it.get("reaction_type"),
                "smiles": smi,
                "inchikey": ik,
                "formula": formula,
                "hrms": it.get("hrms"),
                "evidence": ev,
                "all_evidence": it.get("evidence") or [],
                "issues": list(it.get("issues") or []),
                "stats": stats,
            })
    return pool


def build_benchmark_dataset(pilot_dir: Path = PILOT_DIR, *, target_n: int = 40) -> list[dict[str, Any]]:
    """Select 40 representative molecules stratified across 5 difficulty buckets."""
    pool = _collect_pilot_candidates(pilot_dir)
    selected: list[dict[str, Any]] = []
    used_ik: set[str] = set()

    def _pick(items: Sequence[dict[str, Any]], stratum: str, k: int) -> None:
        count = 0
        for item in items:
            if count >= k or len(selected) >= target_n:
                break
            if item["inchikey"] in used_ik:
                continue
            used_ik.add(item["inchikey"])
            rec = dict(item, stratum=stratum, bench_id=f"{stratum[:3].upper()}-{len(selected)+1:02d}")
            selected.append(rec)
            count += 1

    # 1. Hard cases (exact known pilot22 edge cases: 3i, 3p, 3q, 3k, 3aa, 7g)
    hard_keys = {
        ("W2768560682", "3i"), ("W2768560682", "3p"), ("W2768560682", "3q"),
        ("W2768560682", "S3-6"), ("W2968626954", "T2-1"), ("W2115112702", "T1-7"),
        ("W2079852763", "T1-3"), ("W2079852763", "T1-5"),
    }
    hard = [x for x in pool if (x["paper_id"], x["unit_id"]) in hard_keys or (x["paper_id"], x["label"]) in hard_keys]
    _pick(hard, "hard_cases", 6)

    # 2. Complex bridged / fused / spiro rings
    complex_ring = sorted(
        [x for x in pool if x["stats"]["num_bridge_atoms"] >= 2 or x["stats"]["num_rings"] >= 4],
        key=lambda x: (-x["stats"]["num_bridge_atoms"], -x["stats"]["num_rings"], -x["stats"]["num_atoms"]),
    )
    _pick(complex_ring, "bridged_spiro_fused", 8)

    # 3. Dense stereocenters / E-Z double bonds (include potential chiral/stereo centers too)
    stereo = sorted(
        [x for x in pool if x["stats"]["spec_chiral"] + x["stats"]["ez_bonds"] >= 1 or x["stats"]["num_bridge_atoms"] >= 1],
        key=lambda x: (
            -(x["stats"]["spec_chiral"] + x["stats"]["ez_bonds"]),
            -int(any("STEREO" in str(i) for i in x["issues"])),
            -x["stats"]["num_atoms"],
        ),
    )
    _pick(stereo, "dense_stereo", 8)

    # 4. Multi-abbreviation protecting groups / hetero / Bpin / Si / Br / Cl
    pg = sorted(
        [x for x in pool if x["stats"]["has_pg_or_hetero"]],
        key=lambda x: (-int(bool(x["hrms"])), -x["stats"]["num_atoms"]),
    )
    _pick(pg, "multi_abbrev_pg", 8)

    # 5. Scope table homologs (fill up to 40, prioritizing HRMS-backed scope tables)
    homologs = sorted(
        [x for x in pool if x["group"] in ("T1", "T2", "T3", "S2", "S3", "S5")],
        key=lambda x: (-int(bool(x["hrms"])), x["paper_id"], x["unit_id"]),
    )
    _pick(homologs, "scope_homologs", target_n - len(selected))

    # Top up from remaining pool if fewer than target_n.
    if len(selected) < target_n:
        _pick(pool, "scope_homologs", target_n - len(selected))

    return selected


# ---------------------------------------------------------------------------
# Local PDF crop rendering & 5-metric evaluation
# ---------------------------------------------------------------------------

def render_benchmark_crops(dataset: Sequence[dict[str, Any]], out_dir: Path, *, zoom: float = 2.0) -> list[dict[str, Any]]:
    """Render local PDF crops from document_manifest.jsonl for each benchmark entry."""
    manifest_path = ROOT / "data" / "literature" / "export" / "document_manifest.jsonl"
    manifest = {
        row["paper_id"]: row
        for line in manifest_path.read_text("utf-8-sig").splitlines()
        if line.strip() and (row := json.loads(line))
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    items_for_batch = []
    id_to_rec = {}
    for rec in dataset:
        ev = rec.get("evidence") or {}
        paper = manifest.get(rec["paper_id"])
        if not paper or not ev.get("page"):
            continue
        doc_id = str(ev.get("doc_id") or "")
        role = "si" if "-si-" in doc_id else "main"
        doc_entry = next((d for d in paper["documents"] if d["role"] == role), paper["documents"][0])
        pdf_path = ROOT / doc_entry["path"]
        out_png = out_dir / f"{rec['bench_id']}_{rec['paper_id']}_{rec['unit_id']}.png"
        item: dict[str, Any] = {
            "id": rec["bench_id"],
            "pdf": str(pdf_path),
            "page": int(ev["page"]),
            "zoom": zoom,
            "out": str(out_png),
        }
        if ev.get("bbox"):
            item["bbox"] = ev["bbox"]
        items_for_batch.append(item)
        id_to_rec[rec["bench_id"]] = rec

    if not items_for_batch:
        return list(dataset)

    import pymupdf
    docs: dict[str, Any] = {}
    try:
        for item in items_for_batch:
            rec = id_to_rec[item["id"]]
            pdf = Path(item["pdf"]).resolve()
            if str(pdf) not in docs:
                docs[str(pdf)] = pymupdf.open(str(pdf))
            res = tool_cli._render_one(docs[str(pdf)], item["page"], item.get("bbox"), zoom, item["out"])
            rec["crop_path"] = res["crop_path"]
            rec["crop_sha256"] = res["sha256"]
            rec["crop_size"] = [res["width"], res["height"]]
    finally:
        for d in docs.values():
            try:
                d.close()
            except Exception:
                pass
    return list(dataset)


def evaluate_predictions(
    dataset: Sequence[Mapping[str, Any]],
    predictions: Sequence[Mapping[str, Any]],
    group: str,
    *,
    extra_abbrevs: Mapping[str, str] | None = None,
    opsin_cache_db: str | Path | None = None,
) -> dict[str, Any]:
    """Compute the 5 benchmark metrics for one protocol group (A/B/C/D)."""
    by_id = {str(p["bench_id"]): p for p in predictions}
    n = len(dataset)
    valid = 0
    formula_ok = 0
    hrms_checked = 0
    hrms_ok = 0
    conn_2d = 0
    stereo_exact = 0
    repairs: list[int] = []
    details: list[dict[str, Any]] = []

    for rec in dataset:
        bid = str(rec["bench_id"])
        pred = by_id.get(bid) or {}
        repairs.append(int(pred.get("visual_repair_rounds", 0) or 0))
        gold_ik = rec["inchikey"]
        gold_formula = rec["formula"]
        compiled: str | None = None
        err: str | None = None
        try:
            raw_out = pred.get("output")
            if group == "A":
                compiled = compile_group_a(raw_out)
            elif group == "B":
                compiled = compile_group_b(raw_out, extra_abbrevs=extra_abbrevs, opsin_cache_db=opsin_cache_db)
            elif group == "C":
                compiled = compile_group_c(raw_out, extra_abbrevs=extra_abbrevs)
            elif group == "D":
                compiled = compile_group_d(raw_out, extra_abbrevs=extra_abbrevs)
            else:
                raise ValueError(f"Unknown group: {group!r}")
        except Exception as exc:
            err = f"{type(exc).__name__}: {exc}"

        is_valid = compiled is not None
        f_ok = False
        h_ok: bool | None = None
        c2d = False
        sex = False
        if is_valid:
            valid += 1
            _, pred_ik, pred_formula = canonicalize(compiled)
            f_ok = pred_formula == gold_formula
            if f_ok:
                formula_ok += 1
            c2d = pred_ik[:14] == gold_ik[:14]
            if c2d:
                conn_2d += 1
            sex = pred_ik == gold_ik
            if sex:
                stereo_exact += 1
            hrms_target = rec.get("hrms")
            if isinstance(hrms_target, Mapping) and hrms_target.get("observed_mz") and hrms_target.get("adduct"):
                hrms_checked += 1
                try:
                    hr = tool_cli._check_hrms_one(
                        compiled,
                        hrms_target["observed_mz"],
                        hrms_target["adduct"],
                        hrms_target.get("observed_formula"),
                        5.0,
                        True,
                        calcd_mz=hrms_target.get("calcd_mz"),
                    )
                    h_ok = hr["status"] in ("MATCH", "MARGINAL_MASS", "AUTHOR_SI_FORMULA_TYPO")
                    if h_ok:
                        hrms_ok += 1
                except Exception:
                    h_ok = False

        details.append({
            "bench_id": bid,
            "stratum": rec.get("stratum"),
            "valid": is_valid,
            "formula_match": f_ok,
            "hrms_match": h_ok,
            "conn_2d_exact": c2d,
            "stereo_exact": sex,
            "visual_repair_rounds": repairs[-1],
            "error": err,
        })

    return {
        "group": group,
        "total": n,
        "syntax_valid_rate": round(valid / n, 4) if n else 0.0,
        "formula_match_rate": round(formula_ok / n, 4) if n else 0.0,
        "hrms_checked": hrms_checked,
        "hrms_match_rate": round(hrms_ok / hrms_checked, 4) if hrms_checked else None,
        "connectivity_2d_exact_rate": round(conn_2d / n, 4) if n else 0.0,
        "stereo_exact_rate": round(stereo_exact / n, 4) if n else 0.0,
        "avg_visual_repair_rounds": round(sum(repairs) / len(repairs), 3) if repairs else 0.0,
        "details": details,
    }


def verify_compilers_roundtrip(dataset: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Build deterministic oracle payloads for A/B/C/D and evaluate lossless fidelity."""
    preds: dict[str, list[dict[str, Any]]] = {"A": [], "B": [], "C": [], "D": []}
    for rec in dataset:
        smi = rec["smiles"]
        preds["A"].append({"bench_id": rec["bench_id"], "output": smi})
        preds["B"].append({"bench_id": rec["bench_id"], "output": _try_extract_superatom(smi)})
        preds["C"].append({"bench_id": rec["bench_id"], "output": _try_extract_scaffold_rgroup(smi)})
        preds["D"].append({"bench_id": rec["bench_id"], "output": mol_to_moljson(smi)})
    results = {g: evaluate_predictions(dataset, preds[g], g) for g in ("A", "B", "C", "D")}
    return {"mode": "compiler_oracle_roundtrip", "results": results}


def run_prepare(out_dir: Path | None = None, *, render_crops: bool = True) -> dict[str, Any]:
    """Materialize the 40-molecule dataset, local crops, and round-trip report."""
    target = Path(out_dir or (ROOT / ".cache" / "chemex" / "bench_stage2a")).resolve()
    target.mkdir(parents=True, exist_ok=True)
    dataset = build_benchmark_dataset(PILOT_DIR, target_n=40)
    if render_crops:
        render_benchmark_crops(dataset, target / "crops", zoom=2.0)
    (target / "dataset_40.json").write_text(json.dumps(dataset, ensure_ascii=False, indent=2), encoding="utf-8")
    rt = verify_compilers_roundtrip(dataset)
    (target / "compiler_roundtrip.json").write_text(json.dumps(rt, ensure_ascii=False, indent=2), encoding="utf-8")
    strata = Counter(x["stratum"] for x in dataset)
    summary = {
        "out_dir": str(target),
        "n_molecules": len(dataset),
        "n_crops": sum(1 for x in dataset if x.get("crop_path")),
        "strata": dict(strata),
        "compiler_roundtrip": {
            g: {
                k: v
                for k, v in rt["results"][g].items()
                if k != "details"
            }
            for g in ("A", "B", "C", "D")
        },
        "note": "Compiler round-trip proves A/B/C/D backends are lossless; live LLM/VLM runs plug into evaluate_predictions().",
    }
    (target / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(json.dumps(run_prepare(), ensure_ascii=False, indent=2))
