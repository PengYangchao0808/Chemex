"""attachment -- deterministic Attachment Graph representation and RDKit graph surgery.

Why this module exists
----------------------
A Markush template mixes two different things that the V0.1.5 tooling conflated:

* **labels** -- the printed text next to a dummy atom (``*``, ``[*:1]``, ``[1*]``);
* **sites** -- real chemical attachment points, identified by the template atom index.

One label may be printed on several sites, and one core atom may carry several dummies.
A label-keyed dict (the V0.1.5 interface) therefore cannot express every figure.  The
Attachment Graph splits them::

    {"templateId": "tpl_01",
     "sites": [{"siteId": "p01_s01", "componentId": "product_1", "atomIndex": 12,
                "atomMap": 3, "label": "R1", "bondType": "SINGLE",
                "neighbourIndex": 14}],
     "assignments": {"p01_s01": {"smiles": "c1ccccc1", "attachAtom": 0}}}

``atomIndex`` / ``neighbourIndex`` refer to the template molecule, ``attachAtom`` is the
atom index *inside the group SMILES* that forms the new bond.  Groups arrive in three
interchangeable forms, in this order of trust:

1. an Attachment-Graph assignment with an explicit ``attachAtom``;
2. a dummy-marked fragment SMILES (``[*]CC`` / ``[*:1]CC``) -- the single dummy marks the
   attachment atom;
3. a bare fragment SMILES -- the attachment atom is *unknown* and ``bind_sites`` has to
   resolve it by semantic uniqueness.

Design invariants
-----------------
* **No chemistry is guessed.**  Every operator returns a typed status and the candidates
  it considered; ambiguous input comes back as ``ambiguous`` with the alternatives, never
  silently resolved.
* **Stereo, isotope and formal charge survive graph surgery.**  Substitutent atoms are
  copied with their RDKit properties; the template is modified with ``RWMol.ReplaceAtom``
  so the attachment bond keeps its slot in the template atom's bond list (which is what
  RDKit's chiral parity refers to), and a parity correction is applied to a stereogenic
  attachment atom of the incoming group when the marker bond did not sit first.
* **Deterministic.**  Every enumeration is sorted by atom index / canonical SMILES; the
  same input produces byte-identical JSON.  No randomness, no network, no model.
* **Everything that cannot be expressed comes back labelled.**  Ring-closing / fused
  substituents (a fragment bonded to the core twice), substituted fixed positions and an
  unresolvable multi-component template are statuses, not fabricated molecules.

Only ``rgroup.py`` imports this module; the public operator functions live there so the
audit can call exactly ``rgroup.assemble_sites`` / ``bind_sites`` / ``transfer_sites`` /
``roundtrip`` / ``decompose_molecule``.
"""
from __future__ import annotations

import itertools
from collections import Counter, defaultdict
from typing import Any

from rdkit import Chem, RDLogger

RDLogger.DisableLog("rdApp.*")

MAX_MATCHES = 256
MAX_DECOMPOSITIONS = 8
MAX_BOND_ATOMS = 40
MAX_TRANSFER_COMBOS = 16

# OpenChemIE writes an R-group placeholder either as a dummy atom (``*``) or as
# ``[Rf]`` (rutherfordium, Z=104).  Both mean exactly the same thing at an attachment
# point and must be erased before a concrete structure is compared with an annotation.
PLACEHOLDER_ATOMIC_NUMS = (0, 104)

FORM_ATTACHMENT_GRAPH = "attachment-graph"
FORM_DUMMY_MARKED = "dummy-marked"
FORM_BARE = "bare"
FORM_WHOLE = "whole-molecule"

_TRUE_STRINGS = frozenset({"h", "hydrogen", "[h]"})


# ---------------------------------------------------------------------------
# Small chemistry helpers
# ---------------------------------------------------------------------------
def mol_of(smiles: str) -> Chem.Mol | None:
    """Parse a SMILES string; ``None`` when RDKit cannot."""
    if not messages_ok(smiles):
        return None
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception:  # noqa: BLE001 - invalid input is reported, never raised
        return None
    if mol is None or mol.GetNumAtoms() == 0:
        return None
    return mol


def messages_ok(smiles: Any) -> bool:
    return isinstance(smiles, str) and bool(smiles.strip())


def is_placeholder(atom_or_number: Any) -> bool:
    """True for a dummy atom or an ``[Rf]`` R-group placeholder."""
    number = (atom_or_number.GetAtomicNum()
              if isinstance(atom_or_number, Chem.Atom) else int(atom_or_number))
    return number in PLACEHOLDER_ATOMIC_NUMS


def copy_atom(atom: Chem.Atom) -> Chem.Atom:
    """Copy an atom with the properties that matter for reconstruction."""
    new = Chem.Atom(atom.GetAtomicNum())
    new.SetIsotope(atom.GetIsotope())
    new.SetFormalCharge(atom.GetFormalCharge())
    new.SetNumRadicalElectrons(atom.GetNumRadicalElectrons())
    new.SetChiralTag(atom.GetChiralTag())
    new.SetNoImplicit(atom.GetNoImplicit())
    new.SetNumExplicitHs(atom.GetNumExplicitHs())
    new.SetAtomMapNum(atom.GetAtomMapNum())
    new.SetIsAromatic(atom.GetIsAromatic())
    return new


def copy_bond(rw: Chem.RWMol, begin: int, end: int, bond: Chem.Bond) -> None:
    """Add a bond to ``rw`` copying order, aromaticity, direction and stereo."""
    rw.AddBond(begin, end, bond.GetBondType())
    added = rw.GetBondBetweenAtoms(begin, end)
    if added is None:  # pragma: no cover - defensive
        return
    added.SetIsAromatic(bond.GetIsAromatic())
    added.SetBondDir(bond.GetBondDir())
    if bond.GetStereo() != Chem.BondStereo.STEREONONE:
        added.SetStereo(bond.GetStereo())
        stereo_atoms = tuple(bond.GetStereoAtoms())
        if len(stereo_atoms) == 2:
            try:
                added.SetStereoAtoms(stereo_atoms[0], stereo_atoms[1])
            except Exception:  # noqa: BLE001 - stereo atoms are best effort
                pass


def remove_hs(mol: Chem.Mol) -> Chem.Mol:
    try:
        return Chem.RemoveHs(mol)
    except Exception:  # noqa: BLE001 - molecules without explicit H are already fine
        return Chem.Mol(mol)


def mol_key(mol: Chem.Mol | None, *, stereo: bool = True) -> str | None:
    """Canonical key with explicit hydrogens and atom-map annotations removed."""
    if mol is None:
        return None
    work = remove_hs(mol)
    try:
        Chem.SanitizeMol(work)
    except Exception:  # noqa: BLE001
        pass
    if not stereo:
        try:
            Chem.RemoveStereochemistry(work)
        except Exception:  # noqa: BLE001
            pass
    for atom in work.GetAtoms():
        if atom.GetAtomMapNum():
            atom.SetAtomMapNum(0)
    try:
        return Chem.MolToSmiles(work, isomericSmiles=stereo)
    except Exception:  # noqa: BLE001
        return None


def smiles_key(smiles: str | None, *, stereo: bool = True) -> str | None:
    return mol_key(mol_of(smiles or ""), stereo=stereo)


def formula_counts(mol: Chem.Mol | None) -> dict[str, int]:
    """Heavy-atom formula (element -> count); hydrogens and dummies are ignored."""
    counts: Counter[str] = Counter()
    if mol is None:
        return {}
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() in (0, 1):
            continue
        counts[atom.GetSymbol()] += 1
    return dict(sorted(counts.items()))


def formal_charge(mol: Chem.Mol | None) -> int:
    if mol is None:
        return 0
    return sum(atom.GetFormalCharge() for atom in mol.GetAtoms())


def formula_merge(*counts: dict[str, int]) -> dict[str, int]:
    total: Counter[str] = Counter()
    for block in counts:
        total.update(block)
    return dict(sorted(total.items()))


def _permutation_odd(sequence: list[Any], target: list[Any]) -> bool:
    """True when reordering ``sequence`` into ``target`` needs an odd permutation."""
    if len(sequence) != len(target):
        return False
    positions = {value: index for index, value in enumerate(sequence)}
    if len(positions) != len(sequence):
        return False
    try:
        permutation = [positions[value] for value in target]
    except KeyError:
        return False
    inversions = 0
    for i in range(len(permutation)):
        for j in range(i + 1, len(permutation)):
            if permutation[i] > permutation[j]:
                inversions += 1
    return inversions % 2 == 1


# ---------------------------------------------------------------------------
# Template -> sites
# ---------------------------------------------------------------------------
def dummy_label(atom: Chem.Atom) -> str:
    """Printed label of a dummy atom: ``R1`` for map/isotope 1, ``R`` when bare."""
    map_number = atom.GetAtomMapNum()
    if map_number > 0:
        return f"R{map_number}"
    isotope = atom.GetIsotope()
    if isotope > 0:
        return f"R{isotope}"
    return "R"


def template_info(smiles: str) -> dict[str, Any]:
    """Parse a Markush template into a molecule plus its Attachment Graph sites.

    A placeholder with **zero neighbours** (a lone ``*`` or ``[Rf]``) has no attachment
    bond at all: it stands for a whole free molecule.  ``bondType``/``neighbourIndex`` are
    ``None`` for such a site and ``kind`` is ``"whole-molecule"``.
    """
    if not messages_ok(smiles):
        return {"status": "template_unparseable", "smiles": smiles,
                "problems": ["empty template SMILES"]}
    mol = mol_of(smiles)
    if mol is None:
        return {"status": "template_unparseable", "smiles": smiles,
                "problems": [f"RDKit cannot parse template {smiles!r}"]}
    sites: list[dict[str, Any]] = []
    problems: list[str] = []
    for atom in mol.GetAtoms():
        if not is_placeholder(atom):
            continue
        neighbours = list(atom.GetNeighbors())
        entry: dict[str, Any] = {
            "index": atom.GetIdx(),
            "label": dummy_label(atom),
            "atomMap": atom.GetAtomMapNum() or None,
            "isotope": atom.GetIsotope() or None,
            "neighbourIndex": neighbours[0].GetIdx() if len(neighbours) == 1 else None,
            "bondType": None,
            "kind": "whole-molecule" if not neighbours else "bond",
            "placeholder": "dummy" if atom.GetAtomicNum() == 0 else "Rf",
        }
        if len(neighbours) > 1:
            problems.append(
                f"placeholder atom {atom.GetIdx()} ({entry['label']}) has {len(neighbours)} "
                "bonds; zero (whole-molecule) or exactly one attachment bond is required"
            )
        elif len(neighbours) == 1:
            bond = mol.GetBondBetweenAtoms(atom.GetIdx(), neighbours[0].GetIdx())
            entry["bondType"] = str(bond.GetBondType()) if bond is not None else "SINGLE"
        sites.append(entry)
    if problems:
        return {"status": "dummy_not_terminal", "smiles": smiles, "mol": mol,
                "sites": sites, "problems": problems}
    return {
        "status": "ok",
        "smiles": smiles,
        "mol": mol,
        "sites": sites,
        "hasDummies": bool(sites),
        "problems": [],
    }


def site_key(index: int) -> str:
    return f"site_{index}"


def site_lookup(info: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Map every addressable key (index, label, site_<idx>) to its site object."""
    lookup: dict[str, dict[str, Any]] = {}
    for site in info.get("sites") or []:
        value = {
            "siteId": site_key(site["index"]),
            "atomIndex": site["index"],
            "atomMap": site.get("atomMap"),
            "label": site.get("label"),
            "bondType": site.get("bondType"),
            "neighbourIndex": site.get("neighbourIndex"),
        }
        lookup[str(site["index"])] = value
        lookup[site_key(site["index"])] = value
        lookup.setdefault(str(site.get("label")), value)
    return lookup


def attachment_graph(template_smiles: str, *, template_id: str = "tpl_01",
                     component_id: str = "molecule_1") -> dict[str, Any]:
    """Build the public Attachment Graph for a template (no assignments)."""
    info = template_info(template_smiles)
    if info["status"] != "ok":
        return {"templateId": template_id, "status": info["status"],
                "sites": [], "assignments": {},
                "problems": info.get("problems") or [info["status"]]}
    sites = []
    for site in info["sites"]:
        sites.append(
            {
                "siteId": f"{template_id}_s{site['index']:02d}",
                "componentId": component_id,
                "atomIndex": site["index"],
                "atomMap": site.get("atomMap"),
                "label": site["label"],
                "bondType": site.get("bondType"),
                "neighbourIndex": site.get("neighbourIndex"),
            }
        )
    return {"templateId": template_id, "templateSmiles": template_smiles,
            "sites": sites, "assignments": {}, "status": "ok", "problems": []}


def _is_attachment_graph(value: Any) -> bool:
    return isinstance(value, dict) and "sites" in value and "assignments" in value


def normalise_site_groups(info: dict[str, Any], site_groups: Any) -> tuple[dict[int, Any], list[str]]:
    """Resolve any accepted group-container shape to ``{template dummy atom index: value}``.

    Accepted shapes::

        {12: "c1ccccc1", 15: {"smiles": "CC", "attachAtom": 0}}
        {"12": "...", "site_15": "..."}
        {"sites": [...], "assignments": {"p01_s01": {...}}}
        [{"siteId": ..., "smiles": ..., "attachAtom": ...}, ...]
    """
    groups: dict[int, Any] = {}
    problems: list[str] = []
    if site_groups is None:
        return groups, ["missing site group object"]
    if _is_attachment_graph(site_groups):
        by_site: dict[str, dict[str, Any]] = {}
        for site in site_groups.get("sites") or []:
            if not isinstance(site, dict):
                continue
            atom_index = site.get("atomIndex")
            if atom_index is None:
                continue
            by_site[str(site.get("siteId"))] = site
        for site_id, value in (site_groups.get("assignments") or {}).items():
            site = by_site.get(str(site_id))
            if site is None and str(site_id).isdigit():
                groups[int(site_id)] = value
            elif site is not None:
                groups[int(site["atomIndex"])] = value
            else:
                problems.append(f"assignment {site_id!r} does not name a template site")
        return groups, problems
    if isinstance(site_groups, list):
        for entry in site_groups:
            if not isinstance(entry, dict):
                problems.append("site group entries must be JSON objects")
                continue
            atom_index = entry.get("atomIndex")
            if atom_index is None and str(entry.get("siteId", "")).startswith("site_"):
                atom_index = str(entry.get("siteId")).split("_", 1)[1]
            if atom_index is None:
                problems.append(f"site group {entry!r} does not name a template atom index")
                continue
            try:
                groups[int(atom_index)] = entry
            except (TypeError, ValueError):
                problems.append(f"site group atom index {atom_index!r} is not an integer")
        return groups, problems
    if not isinstance(site_groups, dict):
        return groups, ["site groups must be a JSON object keyed by template dummy atom index"]
    lookup = site_lookup(info)
    for key, value in site_groups.items():
        text = str(key).strip()
        site = lookup.get(text)
        if site is None and text.startswith("site_"):
            site = lookup.get(text)
        if site is not None:
            groups[int(site["atomIndex"])] = value
            continue
        try:
            index = int(text)
        except (TypeError, ValueError):
            problems.append(f"site group key {key!r} is not a template dummy atom index")
            continue
        groups[index] = value
    return groups, problems


# ---------------------------------------------------------------------------
# Group -> attachment spec (the three interchangeable forms)
# ---------------------------------------------------------------------------
def resolve_group(value: Any, *, key: str = "", allow_bare: bool = True) -> dict[str, Any]:
    """Resolve one group value into a uniform spec.

    Returns ``{"status", "form", "smiles", "mol", "attachAtom", "markerAtoms",
    "wholeMolecule", "problems"}``.  A bare fragment keeps ``attachAtom = None`` until
    ``bind_sites`` (or the documented atom-0 fallback of ``assemble_sites``) decides.
    """
    problems: list[str] = []
    if isinstance(value, dict):
        smiles = value.get("smiles")
        if not isinstance(smiles, str) or not smiles.strip():
            return {"status": "unmappable", "form": None, "smiles": None, "mol": None,
                    "attachAtom": None, "markerAtoms": [], "wholeMolecule": False,
                    "problems": [f"group {key!r} needs a non-empty 'smiles' string"]}
        attach = value.get("attachAtom")
        if attach is not None:
            try:
                attach = int(attach)
            except (TypeError, ValueError):
                return {"status": "unmappable", "form": None, "smiles": smiles, "mol": None,
                        "attachAtom": None, "markerAtoms": [], "wholeMolecule": False,
                        "problems": [f"group {key!r} attachAtom {value.get('attachAtom')!r} "
                                     "is not an integer"]}
        spec = _resolve_smiles(smiles, key=key, forced_attach=attach)
        if value.get("wholeMolecule") or value.get("whole"):
            spec["wholeMolecule"] = True
        return spec
    if not isinstance(value, str) or not value.strip():
        return {"status": "unmappable", "form": None, "smiles": None, "mol": None,
                "attachAtom": None, "markerAtoms": [], "wholeMolecule": False,
                "problems": [f"group {key!r} must be a SMILES string or a JSON object"]}
    text = value.strip()
    if text.lower() in _TRUE_STRINGS:
        # convenient alias used by the V0.1.5 reconstruct CLI; [H] is the real SMILES
        text = "[H]"
    spec = _resolve_smiles(text, key=key, forced_attach=None)
    if spec["status"] == "ok" and spec.get("form") == FORM_BARE and not allow_bare:
        spec["status"] = "unmappable"
        spec["problems"].append(
            f"group {key!r} carries no attachment marker; pass {{'smiles': ..., 'attachAtom': k}}"
        )
    return spec


def _resolve_smiles(smiles: str, *, key: str, forced_attach: int | None) -> dict[str, Any]:
    mol = mol_of(smiles)
    spec: dict[str, Any] = {
        "status": "ok", "form": None, "smiles": smiles, "mol": mol,
        "attachAtom": None, "markerAtoms": [], "wholeMolecule": False, "problems": [],
    }
    if mol is None:
        spec["status"] = "unmappable"
        spec["problems"].append(f"group {key!r}: RDKit cannot parse {smiles!r}")
        return spec
    markers = [atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() == 0]
    spec["markerAtoms"] = markers
    for marker in markers:
        neighbours = list(mol.GetAtomWithIdx(marker).GetNeighbors())
        if len(neighbours) != 1:
            spec["status"] = "unmappable"
            spec["problems"].append(
                f"group {key!r}: attachment dummy {marker} has {len(neighbours)} bonds; "
                "the group SMILES must carry exactly one terminal dummy"
            )
            return spec
    if len(markers) > 1:
        spec["status"] = "unmappable"
        spec["problems"].append(
            f"group {key!r}: {len(markers)} attachment dummies; exactly one is supported"
        )
        return spec
    marker_neighbour = None
    if markers:
        marker_neighbour = list(mol.GetAtomWithIdx(markers[0]).GetNeighbors())[0].GetIdx()
    if not markers and mol.GetNumAtoms() == 1 and mol.GetAtomWithIdx(0).GetAtomicNum() == 1:
        # R = H: the attachment point is satisfied by a hydrogen, no bond is formed
        spec["form"] = "hydrogen"
        spec["attachAtom"] = 0
        spec["hydrogen"] = True
        return spec
    if forced_attach is not None:
        if forced_attach < 0 or forced_attach >= mol.GetNumAtoms():
            spec["status"] = "unmappable"
            spec["problems"].append(
                f"group {key!r}: attachAtom {forced_attach} is outside the group "
                f"({mol.GetNumAtoms()} atoms)"
            )
            return spec
        if forced_attach in markers:
            spec["status"] = "unmappable"
            spec["problems"].append(f"group {key!r}: attachAtom {forced_attach} is a dummy atom")
            return spec
        spec["form"] = FORM_ATTACHMENT_GRAPH
        spec["attachAtom"] = forced_attach
    elif marker_neighbour is not None:
        spec["form"] = FORM_DUMMY_MARKED
        spec["attachAtom"] = marker_neighbour
    else:
        spec["form"] = FORM_BARE
        spec["attachAtom"] = None
    return spec


def group_identity(spec: dict[str, Any]) -> str | None:
    """Canonical identity of a group, independent of its attachment convention."""
    mol = spec.get("mol")
    if mol is None:
        return None
    return mol_key(mol, stereo=True)


def group_bare_key(spec: dict[str, Any]) -> str | None:
    """Canonical identity of the group as a free molecule (attachment marker stripped)."""
    mol = spec.get("mol")
    if mol is None:
        return None
    markers = set(spec.get("markerAtoms") or [])
    if not markers:
        return mol_key(mol, stereo=True)
    keep = [index for index in range(mol.GetNumAtoms()) if index not in markers]
    if not keep:
        return None
    new_index = {old: position for position, old in enumerate(keep)}
    rw = Chem.RWMol()
    for old in keep:
        rw.AddAtom(copy_atom(mol.GetAtomWithIdx(old)))
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in new_index and end in new_index:
            copy_bond(rw, new_index[begin], new_index[end], bond)
    stripped = rw.GetMol()
    try:
        Chem.SanitizeMol(stripped)
    except Exception:  # noqa: BLE001
        pass
    return mol_key(stripped, stereo=True)


# ---------------------------------------------------------------------------
# Fragment extraction (concrete molecule -> substituent group)
# ---------------------------------------------------------------------------
def cut_fragment(concrete: Chem.Mol, atoms: set[int], root: int) -> str | None:
    """SMILES of ``atoms`` with a dummy on ``root``; the dummy replaces the core bond.

    The attachment dummy is inserted into ``root``'s bond list at the position where the
    severed core bond used to be, so RDKit's chiral parity (which refers to that list) is
    preserved without a separate correction pass.
    """
    if not atoms or root not in atoms:
        return None
    ordered = sorted(atoms)
    root_bonds = list(concrete.GetAtomWithIdx(root).GetBonds())
    root_bond_ids = {bond.GetIdx(): position for position, bond in enumerate(root_bonds)}
    rw = Chem.RWMol()
    dummy_index = rw.AddAtom(Chem.Atom(0))
    index_map: dict[int, int] = {}
    for old in ordered:
        index_map[old] = rw.AddAtom(copy_atom(concrete.GetAtomWithIdx(old)))
    # root's own bonds first, with the dummy occupying the severed bond's slot
    external_slot = None
    for position, bond in enumerate(root_bonds):
        other = bond.GetOtherAtomIdx(root)
        if other not in index_map:
            external_slot = position
    if external_slot is None:
        return None
    for position, bond in enumerate(root_bonds):
        other = bond.GetOtherAtomIdx(root)
        if position == external_slot:
            rw.AddBond(dummy_index, index_map[root], Chem.BondType.SINGLE)
            continue
        if other in index_map:
            copy_bond(rw, index_map[root], index_map[other], bond)
    for bond in concrete.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin == root or end == root:
            continue
        if begin in index_map and end in index_map:
            copy_bond(rw, index_map[begin], index_map[end], bond)
    fragment = rw.GetMol()
    try:
        Chem.SanitizeMol(fragment)
        return Chem.MolToSmiles(fragment, rootedAtAtom=dummy_index)
    except Exception:  # noqa: BLE001 - caller reports fragment_smiles_failed
        return None


def fragment_atoms(mol: Chem.Mol, root: int, *, rng: int = 6) -> set[int]:
    """Atoms reachable from ``root`` up to ``rng`` bonds plus any ring reachable found."""
    seen: set[int] = {root}
    frontier = [root]
    for _ in range(rng):
        next_frontier: list[int] = []
        for index in frontier:
            for neighbour in mol.GetAtomWithIdx(index).GetNeighbors():
                other = neighbour.GetIdx()
                if other not in seen:
                    seen.add(other)
                    next_frontier.append(other)
        frontier = next_frontier
    return seen


# ---------------------------------------------------------------------------
# Assembly (site-keyed graph surgery)
# ---------------------------------------------------------------------------
def _group_parts(spec: dict[str, Any]) -> dict[str, Any] | None:
    """Pre-compute the atom/bond copy program for one resolved group."""
    mol = spec.get("mol")
    attach = spec.get("attachAtom")
    if mol is None or attach is None:
        return None
    markers = set(spec.get("markerAtoms") or [])
    keep = [index for index in range(mol.GetNumAtoms()) if index not in markers]
    if attach not in keep:
        return None
    new_index = {old: position for position, old in enumerate(keep)}
    bonds = []
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in new_index and end in new_index:
            bonds.append((begin, end, bond))
    old_attach_order: list[Any] = []
    for bond in mol.GetAtomWithIdx(attach).GetBonds():
        other = bond.GetOtherAtomIdx(attach)
        old_attach_order.append("MARK" if other in markers else other)
    return {
        "mol": mol,
        "attach_old": attach,
        "attach_new": new_index[attach],
        "keep": keep,
        "index_map": new_index,
        "bonds": bonds,
        "old_attach_order": old_attach_order,
        "has_marker": bool(markers),
    }


def _apply_group(rw: Chem.RWMol, dummy_index: int, parts: dict[str, Any]) -> dict[str, Any]:
    """Replace one template dummy atom with the group, preserving stereo/isotope/charge."""
    mol = parts["mol"]
    attach_old = parts["attach_old"]
    old_attach_order = parts["old_attach_order"]
    rw.ReplaceAtom(dummy_index, copy_atom(mol.GetAtomWithIdx(attach_old)))
    index_map: dict[int, int] = {attach_old: dummy_index}
    reverse: dict[int, int] = {dummy_index: attach_old}
    for old in parts["keep"]:
        if old == attach_old:
            continue
        new = rw.AddAtom(copy_atom(mol.GetAtomWithIdx(old)))
        index_map[old] = new
        reverse[new] = old
    for begin, end, bond in parts["bonds"]:
        copy_bond(rw, index_map[begin], index_map[end], bond)
    flipped = False
    attach_atom = rw.GetAtomWithIdx(dummy_index)
    if attach_atom.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED:
        new_order: list[Any] = []
        for bond in attach_atom.GetBonds():
            other = bond.GetOtherAtomIdx(dummy_index)
            if other in reverse:
                new_order.append(reverse[other])
            else:
                new_order.append("MARK")
        if parts["has_marker"] and sorted(map(str, new_order)) == sorted(map(str, old_attach_order)):
            if _permutation_odd(list(map(str, old_attach_order)), list(map(str, new_order))):
                attach_atom.InvertChirality()
                flipped = True
    return {"flipped": flipped}


def _whole_molecule_mol(spec: dict[str, Any]) -> Chem.Mol | None:
    """Copy of a group as a free molecule (markers stripped); used by whole-molecule sites."""
    mol = spec.get("mol")
    if mol is None:
        return None
    markers = set(spec.get("markerAtoms") or [])
    if not markers:
        return Chem.Mol(mol)
    keep = [index for index in range(mol.GetNumAtoms()) if index not in markers]
    new_index = {old: position for position, old in enumerate(keep)}
    rw = Chem.RWMol()
    for old in keep:
        rw.AddAtom(copy_atom(mol.GetAtomWithIdx(old)))
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in new_index and end in new_index:
            copy_bond(rw, new_index[begin], new_index[end], bond)
    return rw.GetMol()


def _append_free_molecule(rw: Chem.RWMol, free_mol: Chem.Mol) -> None:
    """Append a disconnected molecule (no new bond) to an RWMol."""
    offset = rw.GetNumAtoms()
    for atom in free_mol.GetAtoms():
        rw.AddAtom(copy_atom(atom))
    for bond in free_mol.GetBonds():
        copy_bond(rw, offset + bond.GetBeginAtomIdx(), offset + bond.GetEndAtomIdx(), bond)


def assemble(info: dict[str, Any], groups: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Assemble a parsed template from resolved group specs keyed by placeholder atom index."""
    mol = info.get("mol")
    problems: list[str] = []
    if mol is None:
        return {"valid": False, "mol": None, "smiles": None, "problems": ["template_unparseable"]}
    sites = info.get("sites") or []
    dummies = [site["index"] for site in sites]
    if not dummies:
        key = mol_key(mol)
        return {"valid": key is not None, "mol": mol, "smiles": key, "problems": [],
                "dummiesReplaced": 0}
    missing = [index for index in dummies if index not in groups]
    if missing:
        labels = [next((s["label"] for s in sites if s["index"] == index), str(index))
                  for index in missing]
        return {"valid": False, "mol": None, "smiles": None,
                "problems": [f"missing group for site(s) {sorted(missing)} labels {labels}"],
                "dummiesReplaced": 0}
    bonded = [site for site in sites if site.get("kind") != "whole-molecule"]
    lone = [site for site in sites if site.get("kind") == "whole-molecule"]
    rw = Chem.RWMol(mol)
    flipped: list[int] = []
    hydrogen_sites = [
        site for site in sorted(bonded, key=lambda item: item["index"])
        if groups[site["index"]].get("hydrogen")
    ]
    for site in sorted(bonded, key=lambda item: item["index"]):
        index = site["index"]
        spec = groups[index]
        if spec.get("hydrogen"):
            continue
        if spec.get("attachAtom") is None:
            return {
                "valid": False, "mol": None, "smiles": None,
                "problems": [f"site {index} ({site.get('label')}): the group carries no "
                             "attachment marker and no attachAtom; resolve it with bind_sites "
                             "first (a bare fragment is never attached at atom 0 silently)"],
                "dummiesReplaced": 0, "needsBinding": True,
            }
        parts = _group_parts(spec)
        if parts is None:
            return {"valid": False, "mol": None, "smiles": None,
                    "problems": [f"site {index}: group is not attachable "
                                 f"({'; '.join(spec.get('problems') or ['no attachment atom'])})"],
                    "dummiesReplaced": 0}
        result = _apply_group(rw, index, parts)
        if result["flipped"]:
            flipped.append(index)
    # R = H sites: delete the placeholder so the hydrogen becomes implicit (this keeps the
    # concrete connection table clean); correct the neighbour's chiral parity when the deleted
    # bond was not first in its bond list.
    for site in sorted(hydrogen_sites, key=lambda item: item["index"], reverse=True):
        dummy_index = site["index"]
        dummy_atom = rw.GetAtomWithIdx(dummy_index)
        neighbours = list(dummy_atom.GetNeighbors())
        if len(neighbours) != 1:
            return {"valid": False, "mol": None, "smiles": None,
                    "problems": [f"hydrogen site {dummy_index} is not terminal"],
                    "dummiesReplaced": 0}
        neighbour_index = neighbours[0].GetIdx()
        neighbour = rw.GetAtomWithIdx(neighbour_index)
        position = 0
        for order, bond in enumerate(neighbour.GetBonds()):
            if bond.GetOtherAtomIdx(neighbour_index) == dummy_index:
                position = order
                break
        rw.RemoveAtom(dummy_index)
        if neighbour.GetChiralTag() != Chem.ChiralType.CHI_UNSPECIFIED and position % 2 == 1:
            rw.GetAtomWithIdx(neighbour_index).InvertChirality()
            flipped.append(site["index"])
    for site in sorted(lone, key=lambda item: item["index"], reverse=True):
        index = site["index"]
        spec = groups[index]
        free = _whole_molecule_mol(spec)
        if free is None:
            return {"valid": False, "mol": None, "smiles": None,
                    "problems": [f"site {index}: whole-molecule group is unparseable"],
                    "dummiesReplaced": 0}
        # remember the free molecule; the placeholder atom is removed after all bonded sites
        spec["_free_mol"] = free
    for site in sorted(lone, key=lambda item: item["index"], reverse=True):
        rw.RemoveAtom(site["index"])
    for site in lone:
        _append_free_molecule(rw, groups[site["index"]]["_free_mol"])
    out = rw.GetMol()
    try:
        Chem.SanitizeMol(out)
    except Exception as exc:  # noqa: BLE001 - reported, never hidden
        return {"valid": False, "mol": None, "smiles": None,
                "problems": [f"sanitization failed after assembly: {type(exc).__name__}: {exc}"],
                "dummiesReplaced": len(dummies)}
    return {"valid": True, "mol": out, "smiles": mol_key(out), "problems": [],
            "dummiesReplaced": len(dummies), "stereoCorrectedSites": flipped}


# ---------------------------------------------------------------------------
# Query construction for the reverse operator
# ---------------------------------------------------------------------------
def core_query(info: dict[str, Any]) -> dict[str, Any] | None:
    """Tier 1: template without dummies/hydrogens; attachment atoms repaired with H.

    Removing a placeholder strips one bond from its neighbour; the neighbour is repaired
    with an explicit hydrogen so the resulting query sanitizes.  That is also exactly the
    right reading for the aromatic-nitrogen case (``*n1ccc(...)n1`` becomes ``[nH]``),
    which is why this repair replaces the V0.1.5 "core_unsanitizable" dead end.
    """
    mol = info.get("mol")
    if mol is None:
        return None
    sites = info.get("sites") or []
    if any(site.get("kind") == "whole-molecule" for site in sites):
        return None
    cap: Counter[int] = Counter()
    for site in sites:
        if site.get("neighbourIndex") is not None:
            cap[site["neighbourIndex"]] += 1
    keep = [atom.GetIdx() for atom in mol.GetAtoms()
            if not is_placeholder(atom) and atom.GetAtomicNum() != 1]
    if not keep:
        return None
    h_count: Counter[int] = Counter()
    for atom in mol.GetAtoms():
        if atom.GetAtomicNum() != 1:
            continue
        neighbours = list(atom.GetNeighbors())
        if neighbours and neighbours[0].GetIdx() in keep:
            h_count[neighbours[0].GetIdx()] += 1
    rw = Chem.RWMol()
    trans: dict[int, int] = {}
    for old in keep:
        trans[old] = rw.AddAtom(copy_atom(mol.GetAtomWithIdx(old)))
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in trans and end in trans:
            copy_bond(rw, trans[begin], trans[end], bond)
    for old in keep:
        added = h_count.get(old, 0) + cap.get(old, 0)
        atom = rw.GetAtomWithIdx(trans[old])
        atom.SetNoImplicit(False)
        atom.SetNumExplicitHs(atom.GetNumExplicitHs() + added)
        if atom.GetAtomicNum() in (7, 8) or added:
            atom.SetNoImplicit(False)
    core = rw.GetMol()
    try:
        Chem.SanitizeMol(core)
    except Exception:  # noqa: BLE001 - tier 2 covers the aromatic-nitrogen case
        return None
    return {
        "tier": "core",
        "query": core,
        "trans": trans,
        "inverse": {query_index: original for original, query_index in trans.items()},
        "siteQueryAtom": {site["index"]: trans.get(site.get("neighbourIndex")) for site in sites},
        "mappedFromMatch": "core",
    }


def smart_query(info: dict[str, Any]) -> dict[str, Any] | None:
    """Tier 2: the template with placeholder atoms as wildcards.

    Covers the aromatic-nitrogen case but needs a real atom at every attachment point, so
    it cannot represent R = H.  ``[Rf]`` placeholders are converted to dummy wildcards
    here: an ``[Rf]`` query atom would otherwise only match rutherfordium in the target.
    """
    mol = info.get("mol")
    if mol is None:
        return None
    sites = info.get("sites") or []
    if any(site.get("kind") == "whole-molecule" for site in sites):
        return None
    keep = [atom.GetIdx() for atom in mol.GetAtoms() if atom.GetAtomicNum() != 1]
    trans: dict[int, int] = {}
    rw = Chem.RWMol()
    for old in keep:
        atom = mol.GetAtomWithIdx(old)
        if is_placeholder(atom):
            wildcard = Chem.Atom(0)
            trans[old] = rw.AddAtom(wildcard)
        else:
            trans[old] = rw.AddAtom(copy_atom(atom))
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in trans and end in trans:
            copy_bond(rw, trans[begin], trans[end], bond)
    query = rw.GetMol()
    try:
        Chem.SanitizeMol(query)
    except Exception:  # noqa: BLE001
        return None
    dummy_query_atoms = {site["index"]: trans.get(site["index"]) for site in sites}
    if any(value is None for value in dummy_query_atoms.values()):
        return None
    return {
        "tier": "smart",
        "query": query,
        "siteQueryAtom": dummy_query_atoms,
        "coreQueryAtoms": [
            trans[old] for old in keep if not is_placeholder(mol.GetAtomWithIdx(old))
        ],
        "mappedFromMatch": "dummy",
    }


def components(mol: Chem.Mol, excluded: set[int]) -> list[set[int]]:
    seen: set[int] = set()
    result: list[set[int]] = []
    for atom in mol.GetAtoms():
        start = atom.GetIdx()
        if start in excluded or start in seen:
            continue
        stack = [start]
        comp: set[int] = set()
        while stack:
            index = stack.pop()
            if index in seen or index in excluded:
                continue
            seen.add(index)
            comp.add(index)
            for neighbour in mol.GetAtomWithIdx(index).GetNeighbors():
                if neighbour.GetIdx() not in seen and neighbour.GetIdx() not in excluded:
                    stack.append(neighbour.GetIdx())
        result.append(comp)
    return result


def _labels_consistent(site_groups: dict[int, str], sites: list[dict[str, Any]]) -> bool:
    by_label: dict[str, str] = {}
    for site in sites:
        value = site_groups.get(site["index"])
        if value is None:
            continue
        label = str(site.get("label"))
        previous = by_label.get(label)
        if previous is not None and smiles_key(previous) != smiles_key(value):
            return False
        by_label[label] = value
    return True


def _evaluate_match(concrete: Chem.Mol, match: tuple[int, ...], info: dict[str, Any],
                    query_info: dict[str, Any]) -> dict[str, Any]:
    sites = info.get("sites") or []
    tier = query_info["tier"]
    site_query_atom = query_info["siteQueryAtom"]
    positions: dict[int, int] = {}
    for site in sites:
        query_atom = site_query_atom.get(site["index"])
        if query_atom is None:
            return {"status": "substituted_fixed_position",
                    "reason": "substituted_fixed_position"}
        positions[site["index"]] = match[query_atom]
    if tier == "core":
        mapped_core = set(match)
    else:
        mapped_core = set(match) - set(positions.values())
    # every substituent component must hang off the mapped core by one bond
    comps_at: dict[int, list[tuple[set[int], int]]] = defaultdict(list)
    site_positions = set(positions.values())
    for comp in components(concrete, mapped_core):
        external: list[tuple[int, int]] = []
        for atom_index in comp:
            for neighbour in concrete.GetAtomWithIdx(atom_index).GetNeighbors():
                if neighbour.GetIdx() in mapped_core:
                    external.append((neighbour.GetIdx(), atom_index))
        if len(external) != 1:
            return {"status": "substituent_multi_attachment",
                    "reason": "substituent_multi_attachment",
                    "detail": f"substituent with {len(external)} bonds to the template core"}
        core_atom, root_atom = external[0]
        if tier == "core":
            if core_atom not in site_positions:
                return {"status": "substituted_fixed_position",
                        "reason": "substituted_fixed_position",
                        "detail": f"substituent on template atom {core_atom} which has no dummy"}
            comps_at[core_atom].append((comp, root_atom))
        else:
            if root_atom not in site_positions:
                return {"status": "substituted_fixed_position",
                        "reason": "substituted_fixed_position"}
            comps_at[root_atom].append((comp, root_atom))
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for site in sites:
        grouped[positions[site["index"]]].append(site)
    # build the per-position candidate assignments: one substituent -> one site, the rest H
    options_by_position: dict[int, list[dict[int, str]]] = {}
    for position, position_sites in grouped.items():
        available = comps_at.get(position, [])
        if len(available) > len(position_sites):
            return {"status": "substituted_fixed_position",
                    "reason": "substituted_fixed_position",
                    "detail": f"{len(available)} substituents for {len(position_sites)} sites "
                              "on one core atom; the extra substituent has no template site"}
        fragments = []
        for comp, root in available:
            value = cut_fragment(concrete, set(comp), root)
            if value is None:
                return {"status": "fragment_smiles_failed", "reason": "fragment_smiles_failed"}
            fragments.append(value)
        if not available:
            options_by_position[position] = [
                {site["index"]: "[H]" for site in position_sites}
            ]
            continue
        if len(available) == len(position_sites):
            assignment_orders = itertools.permutations(range(len(fragments)), len(position_sites))
        else:
            assignment_orders = itertools.permutations(
                range(len(position_sites)), len(fragments)
            )
        options: list[dict[int, str]] = []
        for order in assignment_orders:
            trial = {site["index"]: "[H]" for site in position_sites}
            if len(available) == len(position_sites):
                for slot, comp_index in enumerate(order):
                    trial[position_sites[slot]["index"]] = fragments[comp_index]
            else:
                for comp_index, slot in enumerate(order):
                    trial[position_sites[slot]["index"]] = fragments[comp_index]
            options.append(trial)
            if len(options) >= 24:
                break
        options_by_position[position] = options
    positions_order = sorted(options_by_position)
    first_candidate: dict[int, str] | None = None
    best_candidate = None
    for combo in itertools.product(*(options_by_position[p] for p in positions_order)):
        trial: dict[int, str] = {}
        for block in combo:
            trial.update(block)
        if first_candidate is None:
            first_candidate = dict(trial)
        probe = _assemble_from_site_groups(info, trial)
        if probe.get("valid") and probe.get("smiles") == mol_key(concrete):
            best_candidate = dict(trial)
            break
        if len(trial) > 64:  # pragma: no cover - defensive cap
            break
    chosen = best_candidate or first_candidate or {}
    labels: dict[str, str] = {}
    for site in sites:
        if site["index"] in chosen:
            labels[site["label"]] = chosen[site["index"]]
    if not chosen:
        return {"status": "shared_attachment_atom", "reason": "shared_attachment_atom"}
    return {"status": "ok", "tier": tier, "siteGroups": chosen, "labelGroups": labels}


def _assemble_from_site_groups(info: dict[str, Any], site_groups: dict[int, str]) -> dict[str, Any]:
    """Convenience: resolve plain SMILES site groups then assemble."""
    specs: dict[int, dict[str, Any]] = {}
    for index, value in site_groups.items():
        spec = resolve_group(value, key=str(index), allow_bare=False)
        if spec["status"] != "ok":
            return {"valid": False, "problems": spec.get("problems") or ["unmappable"]}
        specs[index] = spec
    return assemble(info, specs)


# ---------------------------------------------------------------------------
# Reverse operator: exhaustive decomposition
# ---------------------------------------------------------------------------
def _decomposition_signature(site_groups: dict[int, str],
                             label_groups: dict[str, str]) -> tuple:
    return (
        tuple(sorted((int(k), smiles_key(v) or v) for k, v in site_groups.items())),
        tuple(sorted((str(k), smiles_key(v) or v) for k, v in label_groups.items())),
    )


def _decompose_single(info: dict[str, Any], concrete: Chem.Mol,
                      concrete_smiles: str) -> dict[str, Any]:
    sites = info.get("sites") or []
    concrete_key = mol_key(concrete)
    concrete_conn = mol_key(concrete, stereo=False)
    builder_options = (("core", core_query(info)), ("smart", smart_query(info)))
    decompositions: list[dict[str, Any]] = []
    wrong: list[dict[str, Any]] = []
    reasons: Counter[str] = Counter()
    matches_considered = 0
    seen: set = set()
    for tier, query_info in builder_options:
        if query_info is None:
            reasons["query_unavailable"] += 1
            continue
        try:
            matches = concrete.GetSubstructMatches(
                query_info["query"], uniquify=False, useChirality=False,
                maxMatches=MAX_MATCHES,
            )
        except Exception:  # noqa: BLE001 - a match failure is a reported reason
            reasons["match_failed"] += 1
            continue
        matches_considered += len(matches)
        for match in matches:
            result = _evaluate_match(concrete, match, info, query_info)
            if result["status"] != "ok":
                reasons[result["reason"]] += 1
                continue
            site_groups = result["siteGroups"]
            assembled = _assemble_from_site_groups(info, site_groups)
            if not assembled["valid"]:
                reasons["assembly_failed"] += 1
                continue
            exact = assembled["smiles"] == concrete_key
            exact_conn = (
                mol_key(assembled.get("mol"), stereo=False) == concrete_conn
            )
            entry = {
                "siteGroups": {str(key): value for key, value in site_groups.items()},
                "labelGroups": result["labelGroups"],
                "labelsConsistent": _labels_consistent(site_groups, sites),
                "assembled": assembled["smiles"],
                "exact": exact,
                "exactConnectivityOnly": exact_conn,
                "tier": tier,
            }
            if exact:
                signature = _decomposition_signature(site_groups, result["labelGroups"])
                if signature in seen:
                    continue
                seen.add(signature)
                decompositions.append(entry)
                if len(decompositions) >= MAX_DECOMPOSITIONS:
                    break
            elif exact_conn:
                reasons["stereo_unspecified"] += 1
                if len(wrong) < 4:
                    wrong.append(entry)
            else:
                reasons["assembled_but_wrong"] += 1
                if len(wrong) < 4:
                    wrong.append(entry)
        if decompositions:
            break
    if decompositions:
        return {
            "status": "ok",
            "reason": "ok",
            "decompositions": decompositions,
            "validCount": len(decompositions),
            "ambiguous": len(decompositions) > 1,
            "matches": matches_considered,
            "tier": decompositions[0]["tier"],
            "reasons": dict(reasons),
        }
    if wrong:
        status = "assembled_but_wrong"
        if any(entry["exactConnectivityOnly"] for entry in wrong):
            status = "assembled_but_wrong"
        return {
            "status": status,
            "reason": "assembled_but_wrong",
            "decompositions": wrong[:1],
            "matches": matches_considered,
            "stereoOnly": all(entry["exactConnectivityOnly"] for entry in wrong),
            "reasons": dict(reasons),
        }
    if not matches_considered:
        reason = "no_core_match"
    elif reasons:
        reason = reasons.most_common(1)[0][0]
    else:
        reason = "no_core_match"
    return {"status": reason, "reason": reason, "matches": matches_considered,
            "reasons": dict(reasons)}


def _fragment_site_indices(info: dict[str, Any]) -> dict[int, list[int]]:
    """Map fragment index (GetMolFrags order) -> template placeholder atom indices in it."""
    mol = info.get("mol")
    if mol is None:
        return {}
    fragment_of: dict[int, int] = {}
    for position, fragment in enumerate(Chem.GetMolFrags(mol, asMols=False, sanitizeFrags=False)):
        for atom_index in fragment:
            fragment_of[atom_index] = position
    mapping: dict[int, list[int]] = defaultdict(list)
    for site in info.get("sites") or []:
        mapping[fragment_of.get(site["index"], -1)].append(site["index"])
    return mapping


def _active_subtemplate(info: dict[str, Any]) -> tuple[dict[str, Any], list[int], list[str]]:
    """Keep only the placeholder-bearing template components (spectators reported, not used).

    Returns ``(sub_info, local_to_original, spectator_smiles)``.  ``sub_info`` is a template
    with compacted atom indices; ``local_to_original`` maps each compacted index back to the
    original template atom index so site groups can be handed to ``assemble`` on the full
    template.
    """
    mol = info.get("mol")
    if mol is None:
        return info, [], []
    fragment_atoms = list(Chem.GetMolFrags(mol, asMols=False, sanitizeFrags=False))
    fragments = list(Chem.GetMolFrags(mol, asMols=True, sanitizeFrags=False))
    active: list[int] = []
    spectators: list[str] = []
    for position, fragment in enumerate(fragments):
        if any(is_placeholder(atom) for atom in fragment.GetAtoms()):
            active.append(position)
        else:
            key = mol_key(fragment)
            if key:
                spectators.append(key)
    keep = sorted(index for position in active for index in fragment_atoms[position])
    local_of = {old: position for position, old in enumerate(keep)}
    rw = Chem.RWMol()
    for old in keep:
        rw.AddAtom(copy_atom(mol.GetAtomWithIdx(old)))
    taken: set[tuple[int, int]] = set()
    for bond in mol.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin in local_of and end in local_of:
            copy_bond(rw, local_of[begin], local_of[end], bond)
            taken.add((min(local_of[begin], local_of[end]), max(local_of[begin], local_of[end])))
    sub_mol = rw.GetMol()
    try:
        Chem.SanitizeMol(sub_mol)
    except Exception:  # noqa: BLE001 - reported by the caller as core_unsanitizable
        pass
    sites = []
    for site in info.get("sites") or []:
        local = local_of.get(site["index"])
        if local is None:
            continue
        neighbour = site.get("neighbourIndex")
        sites.append({
            **site,
            "index": local,
            "neighbourIndex": local_of.get(neighbour) if neighbour is not None else None,
            "originalIndex": site["index"],
        })
    sub_info = {"status": "ok", "smiles": Chem.MolToSmiles(sub_mol), "mol": sub_mol,
                "sites": sites, "hasDummies": bool(sites), "problems": []}
    return sub_info, keep, sorted(spectators)


def decompose_molecule(template_smiles: str, concrete_smiles: str) -> dict[str, Any]:
    """Exhaustively decompose ``concrete_smiles`` against ``template_smiles``.

    Every core match is enumerated (two matching tiers); a decomposition is kept only when
    it reassembles the concrete molecule *exactly*.  The result is the deterministic reverse
    operator that replaces the greedy ``reverse_rgroup`` for reconstruction.

    Handled template shapes:

    * one component with placeholder attachment bonds (the ordinary Markush case);
    * a component that is nothing but placeholders (``*`` / ``[Rf]`` alone) -- the whole
      free molecule is the group;
    * several components: placeholder-free spectator ions are reported as
      ``spectatorComponents`` and never guessed into the structure;
    * ``[Rf]`` placeholders are treated exactly like dummy atoms.
    """
    info = template_info(template_smiles)
    if info["status"] != "ok":
        return {"status": info["status"], "reason": info["status"],
                "decompositions": [], "problems": info.get("problems") or []}
    if not messages_ok(concrete_smiles):
        return {"status": "concrete_unparseable", "reason": "concrete_unparseable",
                "decompositions": []}
    concrete = mol_of(concrete_smiles)
    if concrete is None:
        return {"status": "concrete_unparseable", "reason": "concrete_unparseable",
                "decompositions": []}
    if any(is_placeholder(atom) for atom in concrete.GetAtoms()):
        return {"status": "gold_unresolved", "reason": "gold_unresolved",
                "decompositions": [],
                "problems": ["the concrete structure still contains dummy/Rf placeholders"]}
    concrete_num_frags = len(Chem.GetMolFrags(concrete, asMols=False, sanitizeFrags=False))
    concrete = remove_hs(concrete)
    sites = info.get("sites") or []
    if not sites:
        template_key = mol_key(info.get("mol"))
        concrete_key = mol_key(concrete)
        ok = template_key == concrete_key
        return {"status": "fixed_ok" if ok else "fixed_mismatch",
                "reason": "fixed" if ok else "fixed_mismatch", "decompositions": []}
    template_num_frags = len(
        Chem.GetMolFrags(info["mol"], asMols=False, sanitizeFrags=False)
    ) if info.get("mol") is not None else 1
    if template_num_frags > 1:
        return _decompose_multi_component(info, concrete, concrete_smiles)
    bonded_sites = [site for site in sites if site.get("kind") != "whole-molecule"]
    if not bonded_sites:
        return _decompose_dummy_only(info, concrete, concrete_smiles)
    if concrete_num_frags > 1:
        block = _decompose_single(info, concrete, concrete_smiles)
        block["concreteMultiComponent"] = True
        if block["status"] == "no_core_match":
            block["reason"] = "concrete_multicomponent"
            block["status"] = "concrete_multicomponent"
        return block
    return _decompose_single(info, concrete, concrete_smiles)


def _specs_from_values(info: dict[str, Any], groups: dict[int, Any]) -> dict[int, dict[str, Any]]:
    """Resolve plain site-group values for ``assemble`` (whole-molecule sites do not bind)."""
    kinds = {site["index"]: site.get("kind") for site in info.get("sites") or []}
    specs: dict[int, dict[str, Any]] = {}
    for index, value in groups.items():
        whole = kinds.get(index) == "whole-molecule"
        spec = resolve_group(value, key=str(index), allow_bare=whole)
        if spec["status"] != "ok":
            spec = dict(spec)
            spec["_problem"] = "; ".join(spec.get("problems") or ["unmappable"])
            return {index: spec}
        if whole:
            spec = dict(spec)
            spec["wholeMolecule"] = True
        specs[index] = spec
    return specs


def _assemble_and_check(info: dict[str, Any], groups: dict[int, Any],
                        concrete_key: str | None) -> dict[str, Any]:
    specs = _specs_from_values(info, groups)
    if any(spec.get("_problem") for spec in specs.values()):
        return {"valid": False, "smiles": None,
                "problems": [spec["_problem"] for spec in specs.values() if spec.get("_problem")],
                "exact": False}
    assembled = assemble(info, specs)
    return {"valid": assembled["valid"], "smiles": assembled.get("smiles"),
            "problems": assembled.get("problems") or [],
            "exact": bool(assembled["valid"] and assembled.get("smiles") == concrete_key)}


def _decompose_dummy_only(info: dict[str, Any], concrete: Chem.Mol,
                          concrete_smiles: str) -> dict[str, Any]:
    """Template is only placeholders: each one stands for a whole free molecule."""
    sites = info.get("sites") or []
    concrete_frags = list(Chem.GetMolFrags(concrete, asMols=True, sanitizeFrags=False))
    if not sites:
        return {"status": "no_core_match", "reason": "no_core_match", "decompositions": []}
    if any(site.get("kind") != "whole-molecule" for site in sites):
        return {"status": "dummy_not_terminal", "reason": "dummy_not_terminal",
                "decompositions": [],
                "problems": ["placeholder-only template has a bonded placeholder"]}
    if len(sites) != len(concrete_frags):
        return {"status": "no_core_match", "reason": "dummy_only_arity_mismatch",
                "decompositions": [],
                "reasons": {"placeholder_only_template": len(sites),
                            "concrete_components": len(concrete_frags)}}
    concrete_outputs = [mol_key(fragment) for fragment in concrete_frags]
    concrete_keys = [key for key in concrete_outputs if key]
    ordered_sites = sorted(sites, key=lambda item: item["index"])
    if len(ordered_sites) == 1:
        site_groups = {ordered_sites[0]["index"]: molecule
                       for molecule in concrete_outputs}
    else:
        site_groups = {
            site["index"]: molecule
            for site, molecule in zip(ordered_sites, sorted(concrete_keys))
        }
    assembled = _assemble_and_check(info, site_groups, mol_key(concrete))
    entry = {
        "siteGroups": {str(key): value for key, value in site_groups.items()},
        "labelGroups": {site["label"]: site_groups[site["index"]] for site in sites},
        "labelsConsistent": _labels_consistent(site_groups, sites),
        "assembled": assembled.get("smiles"),
        "exact": assembled["exact"],
        "exactConnectivityOnly": bool(
            assembled["exact"]
            or (assembled.get("smiles") and smiles_key(assembled["smiles"], stereo=False)
                == mol_key(concrete, stereo=False))
        ),
        "tier": "dummy-only",
        "dummyOnly": True,
    }
    status = "ok" if assembled["exact"] else "assembled_but_wrong"
    labels = [str(site["label"]) for site in sites]
    return {
        "status": status,
        "reason": "ok" if status == "ok" else "assembled_but_wrong",
        "decompositions": [entry],
        "validCount": 1 if assembled["exact"] else 0,
        "ambiguous": len(sites) > 1 and len(set(labels)) > 1,
        "tier": "dummy-only",
        "dummyOnly": True,
    }


def _decompose_multi_component(info: dict[str, Any], concrete: Chem.Mol,
                               concrete_smiles: str) -> dict[str, Any]:
    """Template has several components: decompose the placeholder-bearing ones.

    Placeholder-free components (counter-ions, reagents) are reported as
    ``spectatorComponents``; they are never guessed into or out of the annotated structure.
    """
    sub_info, local_to_original, spectators = _active_subtemplate(info)
    if not sub_info.get("sites"):
        return {"status": "no_core_match", "reason": "multi_component_template",
                "decompositions": [], "spectatorComponents": spectators}
    if not any(not is_placeholder(atom)
               for atom in (sub_info.get("mol").GetAtoms() if sub_info.get("mol") else [])):
        block = _decompose_dummy_only(sub_info, concrete, concrete_smiles)
    else:
        block = _decompose_single(sub_info, concrete, concrete_smiles)
    block["multiComponentTemplate"] = True
    block["spectatorComponents"] = spectators
    if block.get("status") != "ok":
        return block
    concrete_key = mol_key(concrete)
    strict_entries = []
    for decomposition in block.get("decompositions") or []:
        remapped: dict[int, Any] = {}
        for local_key, value in (decomposition.get("siteGroups") or {}).items():
            try:
                local_index = int(str(local_key))
            except (TypeError, ValueError):
                continue
            if local_index < 0 or local_index >= len(local_to_original):
                continue
            remapped[int(local_to_original[local_index])] = value
        full = _assemble_and_check(info, remapped, concrete_key)
        entry = dict(decomposition)
        entry["siteGroups"] = {str(key): value for key, value in remapped.items()}
        entry["assembled"] = full.get("smiles")
        entry["exact"] = bool(full["exact"])
        entry["exactConnectivityOnly"] = bool(
            entry["exact"]
            or (full.get("smiles") and smiles_key(full["smiles"], stereo=False) == concrete_key
                and smells_like_connectivity(full.get("smiles"), concrete))
        )
        entry["spectatorComponents"] = spectators
        entry["annotationOmitsSpectators"] = bool(spectators)
        if entry["exact"] or entry["exactConnectivityOnly"]:
            strict_entries.append(entry)
    exact_entries = [entry for entry in strict_entries if entry["exact"]]
    if not exact_entries:
        block["status"] = "assembled_but_wrong"
        block["reason"] = "assembled_but_wrong"
        if strict_entries:
            block["stereoOnly"] = True
        return block
    block["decompositions"] = exact_entries
    block["validCount"] = len(exact_entries)
    block["ambiguous"] = len(exact_entries) > 1
    if spectators:
        block["reason"] = "ok_spectator_ignored"
    return block


def smells_like_connectivity(smiles: str | None, concrete: Chem.Mol) -> bool:
    """True when ``smiles`` has the same connectivity as ``concrete`` ignoring stereo."""
    if not smiles or concrete is None:
        return False
    return smiles_key(smiles, stereo=False) == mol_key(concrete, stereo=False)


# ---------------------------------------------------------------------------
# Binding: bare fragment -> attachment atom by semantic uniqueness
# ---------------------------------------------------------------------------
def _candidate_attachment_atoms(spec: dict[str, Any]) -> list[int]:
    mol = spec.get("mol")
    if mol is None:
        return []
    markers = set(spec.get("markerAtoms") or [])
    candidates = []
    for atom in mol.GetAtoms():
        index = atom.GetIdx()
        if index in markers:
            continue
        if atom.GetAtomicNum() == 1:
            continue
        candidates.append(index)
        if len(candidates) >= MAX_BOND_ATOMS:
            break
    return candidates


def _normalise_group_key(key: Any) -> str:
    text = str(key).strip()
    if not text:
        return ""
    if text.lower() in ("r", "*", "[*]"):
        return "R"
    if text.startswith("[") and ":" in text:
        text = text.strip("[]").split(":", 1)[1] if ":" in text else text
    if text.lower().startswith("r") and text[1:].isdigit():
        return f"R{text[1:]}"
    if text.isdigit():
        return f"R{text}"
    return text


def match_group_keys(info: dict[str, Any], groups: dict[str, Any]) -> tuple[dict[int, Any], list[str]]:
    """Assign group values to template sites by their printed labels."""
    problems: list[str] = []
    normalised: dict[str, Any] = {}
    for key, value in groups.items():
        token = _normalise_group_key(key)
        if token in normalised:
            problems.append(f"duplicate group key {key!r}")
        normalised[token] = value
    sites = info.get("sites") or []
    assigned: dict[int, Any] = {}
    labels = [str(site.get("label")) for site in sites]
    for site in sites:
        label = str(site.get("label"))
        value = normalised.get(label)
        if value is None and label == "R" and labels.count("R") == 1:
            value = normalised.get("R")
        if value is None:
            problems.append(f"missing group for label {label!r}")
            continue
        assigned[site["index"]] = value
    used = {str(site.get("label")) for site in sites}
    for token in normalised:
        if token not in used and not (token == "R" and "R" in used):
            problems.append(f"group {token!r} does not appear on the template")
    return assigned, problems


def bind_sites(info: dict[str, Any], groups: dict[str, Any], *,
               site_hint: Any = None) -> dict[str, Any]:
    """Resolve group attachment atoms, using semantic uniqueness for bare fragments."""
    problems: list[str] = []
    hint_bindings: dict[int, int] = {}
    hint_specs: dict[int, dict[str, Any]] = {}
    if site_hint is not None:
        if _is_attachment_graph(site_hint):
            for site_id, assignment in (site_hint.get("assignments") or {}).items():
                for site in site_hint.get("sites") or []:
                    if str(site.get("siteId")) != str(site_id):
                        continue
                    index = site.get("atomIndex")
                    if index is None:
                        continue
                    spec = resolve_group(assignment, key=str(site_id))
                    if spec["status"] == "ok" and spec.get("attachAtom") is not None:
                        hint_specs[int(index)] = spec
        elif isinstance(site_hint, dict):
            if "attachAtom" in site_hint and "smiles" in site_hint:
                spec = resolve_group(site_hint, key="site_hint")
                if spec["status"] == "ok" and spec.get("attachAtom") is not None:
                    hint_bindings[-1] = int(spec["attachAtom"])
            else:
                for key, value in site_hint.items():
                    spec = resolve_group(value, key=str(key))
                    if spec["status"] != "ok" or spec.get("attachAtom") is None:
                        continue
                    try:
                        hint_specs[int(key)] = spec
                    except (TypeError, ValueError):
                        continue
    assigned, key_problems = match_group_keys(info, groups)
    problems.extend(key_problems)
    sites = info.get("sites") or []
    if not sites:
        return {"status": "unmappable", "sites": {}, "ambiguous": False, "expansions": [],
                "problems": problems + ["template has no attachment sites"]}
    sole_group = len(assigned) == 1
    resolved: dict[int, dict[str, Any]] = {}
    site_report: dict[str, Any] = {}
    ambiguous = False
    unmappable = False
    for site in sites:
        index = site["index"]
        label = str(site.get("label"))
        key = site_key(index)
        value = assigned.get(index)
        if value is None:
            site_report[key] = {"label": label, "smiles": None, "attachAtom": None,
                               "candidates": [], "unique": False,
                               "problems": [f"missing group for label {label!r}"]}
            unmappable = True
            continue
        spec = hint_specs.get(index)
        if spec is None and sole_group and -1 in hint_bindings:
            spec = resolve_group(value, key=label)
            if spec["status"] == "ok":
                spec["attachAtom"] = hint_bindings[-1]
                spec["form"] = FORM_ATTACHMENT_GRAPH
        if spec is None:
            spec = resolve_group(value, key=label)
        if spec["status"] != "ok":
            site_report[key] = {"label": label, "smiles": str(value), "attachAtom": None,
                               "candidates": [], "unique": False,
                               "problems": spec.get("problems") or ["unmappable"]}
            unmappable = True
            continue
        if spec.get("attachAtom") is not None:
            resolved[index] = spec
            site_report[key] = {
                "label": label, "smiles": spec["smiles"],
                "attachAtom": spec["attachAtom"], "form": spec["form"],
                "candidates": [{"attachAtom": spec["attachAtom"],
                                "assembled": None, "valid": True}],
                "unique": True, "needsBinding": False, "problems": [],
            }
            continue
        # bare fragment: enumerate every candidate attachment atom
        candidates: list[dict[str, Any]] = []
        structures: dict[str, int] = {}
        first_valid: int | None = None
        for attach in _candidate_attachment_atoms(spec):
            trial = dict(resolved)
            trial_spec = dict(spec)
            trial_spec["attachAtom"] = attach
            trial_spec["form"] = FORM_BARE
            trial[index] = trial_spec
            # other bare sites stay at the documented atom-0 fallback while probing
            for other_site in sites:
                other_index = other_site["index"]
                if other_index in trial or other_index not in assigned:
                    continue
                other_spec = resolve_group(assigned[other_index],
                                           key=str(other_site.get("label")))
                if other_spec["status"] == "ok" and other_spec.get("attachAtom") is None:
                    other_spec["attachAtom"] = 0
                if other_spec["status"] == "ok":
                    trial[other_index] = other_spec
            assembled = assemble(info, trial)
            entry = {"attachAtom": attach, "assembled": assembled.get("smiles"),
                     "valid": bool(assembled["valid"]),
                     "problems": assembled.get("problems") or []}
            candidates.append(entry)
            if assembled["valid"] and assembled.get("smiles"):
                structures.setdefault(assembled["smiles"], attach)
                if first_valid is None:
                    first_valid = attach
        unique = len(structures) == 1
        if unique and first_valid is not None:
            winner = next(iter(structures.values()))
            resolved[index] = dict(spec, attachAtom=winner, form=FORM_BARE)
        else:
            ambiguous = True
            fallback = first_valid if first_valid is not None else 0
            resolved[index] = dict(spec, attachAtom=fallback, form=FORM_BARE)
        site_report[key] = {
            "label": label,
            "smiles": spec["smiles"],
            "attachAtom": resolved[index]["attachAtom"],
            "form": FORM_BARE,
            "candidates": candidates,
            "unique": unique,
            "needsBinding": True,
            "problems": [] if unique else ["attachment atom is not semantically unique"],
        }
    expansions: list[str] = []
    if not unmappable:
        combined = assemble(info, resolved)
        if combined["valid"] and combined.get("smiles"):
            expansions.append(combined["smiles"])
        elif combined.get("problems"):
            problems.extend(combined["problems"])
    else:
        combined = {"valid": False, "problems": problems}
    status = "ok"
    if unmappable:
        status = "unmappable"
    elif ambiguous:
        status = "ambiguous"
    return {
        "status": status,
        "ambiguous": ambiguous,
        "sites": site_report,
        "expansions": expansions,
        "assembled": combined.get("smiles"),
        "problems": problems,
        "dummiesReplaced": len(sites),
    }


# ---------------------------------------------------------------------------
# Site context signatures (cross-arrow transfer)
# ---------------------------------------------------------------------------
def site_context_keys(info: dict[str, Any]) -> dict[int, str]:
    """Local environment of each attachment atom, label-independent.

    The signature is a Weisfeiler-Lehman refinement of the dummy-free template graph,
    keyed on element/charge/aromaticity/degree plus bond order.  Two sites share a context
    signature only when their attachment atoms are graph-symmetry equivalent, which is
    exactly the case where the labels (or atom maps) are needed to tell them apart.
    """
    mol = info.get("mol")
    if mol is None:
        return {}
    dummies = {site["index"] for site in info.get("sites") or []}
    keep = [atom.GetIdx() for atom in mol.GetAtoms()
            if atom.GetAtomicNum() != 0 and atom.GetIdx() not in dummies]
    keep_set = set(keep)
    colours: dict[int, str] = {}
    for index in keep:
        atom = mol.GetAtomWithIdx(index)
        colours[index] = (
            f"{atom.GetSymbol()}|{atom.GetFormalCharge()}|{int(atom.GetIsAromatic())}|"
            f"{atom.GetDegree()}|{atom.GetTotalNumHs()}"
        )
    for _ in range(3):
        updated: dict[int, str] = {}
        for index in keep:
            neighbourhood = []
            for bond in mol.GetAtomWithIdx(index).GetBonds():
                other = bond.GetOtherAtomIdx(index)
                if other not in keep_set:
                    continue
                neighbourhood.append(
                    f"{colours[other]}/{str(bond.GetBondType())}"
                )
            updated[index] = colours[index] + "(" + ",".join(sorted(neighbourhood)) + ")"
        colours = updated
    result: dict[int, str] = {}
    for site in info.get("sites") or []:
        attach = site.get("neighbourIndex")
        if attach is None:
            continue
        # include the atom-map of the attachment atom when the template carries one
        result[site["index"]] = colours.get(attach, "") + f"@map={site.get('atomMap') or 0}"
    return result


def site_label_keys(info: dict[str, Any]) -> dict[int, str]:
    return {site["index"]: str(site.get("label")) for site in info.get("sites") or []}


def site_map_keys(info: dict[str, Any]) -> dict[int, int]:
    return {
        site["index"]: int(site.get("atomMap") or 0)
        for site in info.get("sites") or []
    }


# ---------------------------------------------------------------------------
# Roundtrip: expand then re-decompose, compare the site sets
# ---------------------------------------------------------------------------
def roundtrip_check(template_smiles: str, site_groups: Any) -> dict[str, Any]:
    """Expand, re-decompose the expanded molecule, and compare the two site sets."""
    info = template_info(template_smiles)
    if info["status"] != "ok":
        return {"consistent": False, "status": info["status"], "differences": [],
                "problems": info.get("problems") or []}
    groups, problems = normalise_site_groups(info, site_groups)
    specs: dict[int, dict[str, Any]] = {}
    for site in info.get("sites") or []:
        index = site["index"]
        value = groups.get(index)
        if value is None:
            problems.append(f"missing group for site {index} ({site.get('label')})")
            continue
        whole = site.get("kind") == "whole-molecule"
        spec = resolve_group(value, key=str(index), allow_bare=whole)
        if spec["status"] != "ok":
            problems.extend(spec.get("problems") or [])
            continue
        if whole:
            spec = dict(spec)
            spec["wholeMolecule"] = True
        specs[index] = spec
    if problems:
        return {"consistent": False, "status": "site_groups_unusable", "differences": [],
                "problems": sorted(set(problems))}
    assembled = assemble(info, specs)
    if not assembled["valid"]:
        return {"consistent": False, "status": "assembly_failed", "differences": [],
                "problems": assembled.get("problems") or [],
                "assembled": assembled.get("smiles")}
    assembled_smiles = assembled["smiles"]
    decomposition = decompose_molecule(template_smiles, assembled_smiles or "")
    if decomposition["status"] != "ok":
        return {"consistent": False, "status": "not_redecomposable",
                "assembled": assembled_smiles,
                "decompositionStatus": decomposition["status"],
                "differences": [], "problems": decomposition.get("problems") or []}
    best = decomposition["decompositions"][0]
    recovered = {int(key): value for key, value in (best.get("siteGroups") or {}).items()}
    differences = []
    for index, spec in sorted(specs.items()):
        expected = group_bare_key(spec)
        recovered_spec = resolve_group(recovered.get(index), key=str(index))
        got = group_bare_key(recovered_spec) if recovered_spec["status"] == "ok" else None
        if expected != got:
            differences.append({"site": site_key(index), "atomIndex": index,
                                "expected": expected, "recovered": got,
                                "expectedSmiles": spec.get("smiles"),
                                "recoveredSmiles": recovered.get(index)})
    return {
        "consistent": not differences,
        "status": "ok" if not differences else "site_set_mismatch",
        "assembled": assembled_smiles,
        "differences": differences,
        "decompositionStatus": decomposition["status"],
        "decompositionAmbiguous": bool(decomposition.get("ambiguous")),
        "problems": [],
    }


# ---------------------------------------------------------------------------
# Cross-arrow transfer
# ---------------------------------------------------------------------------
def _assignment_site_groups(info: dict[str, Any],
                            assignments: Any) -> tuple[dict[int, Any], list[str]]:
    """Normalise any accepted assignment shape to ``{reactant site atom index: value}``."""
    problems: list[str] = []
    groups: dict[int, Any] = {}
    if assignments is None:
        return groups, ["missing reactant assignments"]
    if _is_attachment_graph(assignments):
        by_id = {str(site.get("siteId")): site for site in assignments.get("sites") or []}
        for site_id, value in (assignments.get("assignments") or {}).items():
            site = by_id.get(str(site_id))
            if site is None or site.get("atomIndex") is None:
                problems.append(f"assignment {site_id!r} does not name a template site")
                continue
            groups[int(site["atomIndex"])] = value
        return groups, problems
    if not isinstance(assignments, dict):
        return groups, ["reactant assignments must be a JSON object"]
    inner = assignments
    for container in ("siteGroups", "assignments"):
        if isinstance(assignments.get(container), dict):
            inner = assignments[container]
            break
    for key, value in inner.items():
        text = str(key)
        if text.startswith("site_"):
            text = text.split("_", 1)[1]
        elif ":" in text:
            text = text.split(":", 1)[1]
        try:
            groups[int(text)] = value
        except (TypeError, ValueError):
            continue  # a printed label; resolved by _normalise_transfer_input
    return groups, problems


def _normalise_transfer_input(info: dict[str, Any], assignments: Any) -> tuple[
        dict[int, Any], dict[str, Any], list[str]]:
    """Return (site_values, label_values, problems) for one template side."""
    site_groups, problems = _assignment_site_groups(info, assignments)
    by_label: dict[str, Any] = {}
    if isinstance(assignments, dict):
        block = assignments.get("labelGroups")
        if isinstance(block, dict):
            by_label.update({str(key): value for key, value in block.items()})
        elif not isinstance(assignments.get("siteGroups"), dict):
            # a plain {label: group} dict is the legacy label-keyed form
            for key, value in assignments.items():
                text = str(key)
                if text.startswith("site_") or text.isdigit() or ":" in text:
                    continue
                by_label.setdefault(text, value)
    by_site: dict[int, Any] = {}
    for site in info.get("sites") or []:
        if site["index"] in site_groups:
            by_site[site["index"]] = site_groups[site["index"]]
        elif str(site.get("label")) in by_label:
            by_site[site["index"]] = by_label[str(site.get("label"))]
    return by_site, by_label, problems


def _core_correspondences(r_info: dict[str, Any],
                          p_info: dict[str, Any]) -> list[dict[int, int]]:
    """Atom correspondences between the two dummy-free template cores (label-free fallback)."""
    r_query = core_query(r_info)
    p_query = core_query(p_info)
    if r_query is None or p_query is None:
        return []
    try:
        matches = r_query["query"].GetSubstructMatches(
            p_query["query"], uniquify=False, useChirality=False, maxMatches=8
        )
    except Exception:  # noqa: BLE001
        return []
    correspondences: list[dict[int, int]] = []
    for match in matches:
        mapping: dict[int, int] = {}
        for p_query_index, r_query_index in enumerate(match):
            p_original = p_query["inverse"].get(p_query_index)
            r_original = r_query["inverse"].get(r_query_index)
            if p_original is not None and r_original is not None:
                mapping[p_original] = r_original
        correspondences.append(mapping)
    return correspondences


def _transfer_candidates(r_info: dict[str, Any], p_info: dict[str, Any],
                         r_values: dict[int, Any]) -> dict[int, list[dict[str, Any]]]:
    """For every product site, the reactant sites that can feed it (four stages of trust)."""
    r_sites = r_info.get("sites") or []
    p_sites = p_info.get("sites") or []
    r_labels = site_label_keys(r_info)
    p_labels = site_label_keys(p_info)
    r_maps = site_map_keys(r_info)
    p_maps = site_map_keys(p_info)
    r_context = site_context_keys(r_info)
    p_context = site_context_keys(p_info)
    r_by_neighbour = {
        site.get("neighbourIndex"): site for site in r_sites
        if site.get("neighbourIndex") is not None
    }
    correspondences = _core_correspondences(r_info, p_info)
    candidates: dict[int, list[dict[str, Any]]] = {}
    for p_site in p_sites:
        p_index = p_site["index"]
        p_label = p_labels.get(p_index, "R")
        p_map = p_maps.get(p_index, 0)
        options: list[dict[str, Any]] = []
        seen: set[int] = set()

        def add(r_site: dict[str, Any], reason: str) -> None:
            r_index = r_site["index"]
            if r_index in seen or r_index not in r_values:
                return
            if (r_site.get("kind") == "whole-molecule") != (
                    p_site.get("kind") == "whole-molecule"):
                return
            seen.add(r_index)
            options.append({"reactantAtomIndex": r_index, "reactantSite": site_key(r_index),
                            "reason": reason, "value": r_values[r_index]})

        # (i) printed labels
        for r_site in r_sites:
            if r_labels.get(r_site["index"]) == p_label:
                add(r_site, "label")
        # product label may be R1 while the reactant prints a bare R (and vice versa)
        for r_site in r_sites:
            r_label = str(r_labels.get(r_site["index"], "R"))
            if p_label.startswith("R") and r_label == "R" and p_label[1:].isdigit():
                add(r_site, "label_default_number")
            elif r_label.startswith("R") and p_label == "R" and r_label[1:].isdigit():
                add(r_site, "label_default_number")
        # (ii) atom-map numbers
        if p_map:
            for r_site in r_sites:
                if r_maps.get(r_site["index"]) == p_map:
                    add(r_site, "atomMap")
        # (iii) graph context (symmetry-aware structural correspondence)
        p_key = p_context.get(p_index)
        if p_key is not None:
            for r_site in r_sites:
                if r_context.get(r_site["index"]) == p_key:
                    add(r_site, "graph_context")
        # (iv) core isomorphism: map the attachment atom through the shared template core
        p_neighbour = p_site.get("neighbourIndex")
        if p_neighbour is not None:
            for correspondence in correspondences:
                r_neighbour = correspondence.get(p_neighbour)
                if r_neighbour is None:
                    continue
                r_site = r_by_neighbour.get(r_neighbour)
                if r_site is not None:
                    add(r_site, "core_isomorphism")
        candidates[p_index] = options
    return candidates


def transfer_between(reactant_template: str, product_template: str,
                     reactant_assignments: Any,
                     *, require_consistency: bool = True) -> dict[str, Any]:
    """Migrate reactant-derived substituents onto the product template."""
    r_info = template_info(reactant_template)
    p_info = template_info(product_template)
    base: dict[str, Any] = {
        "status": "impossible", "ambiguous": False, "ambiguousSites": [],
        "assignments": {}, "siteGroups": {}, "labelGroups": {},
        "candidates": [], "conservation": {}, "problems": [],
        "reactantTemplate": reactant_template, "productTemplate": product_template,
    }
    for info, side in ((r_info, "reactant"), (p_info, "product")):
        if info["status"] != "ok":
            base["status"] = info["status"]
            base["problems"] = info.get("problems") or []
            base["failedSide"] = side
            return base
    r_sites = r_info.get("sites") or []
    p_sites = p_info.get("sites") or []
    if not p_sites:
        base["status"] = "impossible"
        base["problems"] = ["product template has no attachment site"]
        return base
    if not r_sites:
        base["status"] = "missing_label"
        base["problems"] = ["reactant template has no attachment site"]
        return base
    r_values, _r_label_values, problems = _normalise_transfer_input(r_info, reactant_assignments)
    base["problems"].extend(problems)
    if not r_values:
        base["status"] = "missing_label"
        base["problems"].append("no reactant assignment could be matched to a reactant site")
        return base
    candidates = _transfer_candidates(r_info, p_info, r_values)
    missing_labels: list[str] = []
    for p_site in p_sites:
        if not candidates.get(p_site["index"]):
            missing_labels.append(str(p_site.get("label")))
    if missing_labels:
        base["status"] = "missing_label"
        base["missing"] = sorted(set(missing_labels))
        base["problems"].append(
            "product site labels without a reactant counterpart anywhere: "
            + ", ".join(base["missing"])
        )
        return base
    p_site_list = sorted(p_sites, key=lambda item: item["index"])
    combos = list(itertools.islice(
        itertools.product(*[candidates[site["index"]] for site in p_site_list]),
        MAX_TRANSFER_COMBOS,
    ))
    products: dict[str, list[dict[str, Any]]] = {}
    ambiguous_sites: set[int] = set()
    for combo in combos:
        used: set[int] = set()
        ok = True
        site_groups: dict[int, Any] = {}
        mapping: dict[str, Any] = {}
        for p_site, choice in zip(p_site_list, combo):
            r_index = choice["reactantAtomIndex"]
            if require_consistency and r_index in used:
                ok = False
                break
            used.add(r_index)
            site_groups[p_site["index"]] = choice["value"]
            mapping[site_key(p_site["index"])] = {
                "atomIndex": p_site["index"],
                "reactantSite": site_key(r_index),
                "reactantAtomIndex": r_index,
                "reason": choice["reason"],
                "label": str(p_site.get("label")),
            }
        if not ok:
            continue
        assembled = _assemble_transferred(p_info, site_groups)
        if not assembled.get("valid"):
            continue
        key = assembled.get("smiles") or ""
        products.setdefault(key, []).append({
            "assignments": mapping,
            "siteGroups": {str(k): v for k, v in site_groups.items()},
            "assembled": assembled.get("smiles"),
        })
        for p_site in p_site_list:
            if len({choice["reactantAtomIndex"] for choice in candidates[p_site["index"]]}) > 1:
                ambiguous_sites.add(p_site["index"])
    if not products:
        base["status"] = "impossible"
        base["problems"].append("no consistent reactant->product site mapping produced a "
                                "chemically valid product")
        return base
    distinct = sorted(products)
    best = products[distinct[0]][0]
    ambiguous = len(distinct) > 1
    base.update({
        "status": "ambiguous" if ambiguous else "ok",
        "ambiguous": ambiguous,
        "ambiguousSites": [site_key(index) for index in sorted(ambiguous_sites)] if ambiguous
                          else [],
        "assignments": best["assignments"],
        "siteGroups": best["siteGroups"],
        "labelGroups": {str(p_site.get("label")): best["siteGroups"][str(p_site["index"])]
                        for p_site in p_site_list},
        "candidates": [
            {"assembled": key, "assignments": products[key][0]["assignments"],
             "siteGroups": products[key][0]["siteGroups"]}
            for key in distinct
        ],
        "conservation": _conservation_checks(p_info, best["siteGroups"], best["assembled"]),
    })
    if ambiguous:
        base["problems"].append("several reactant->product correspondences give different "
                                "products; read the figure before choosing one")
    return base


def _assemble_transferred(info: dict[str, Any], site_groups: dict[int, Any]) -> dict[str, Any]:
    specs: dict[int, dict[str, Any]] = {}
    problems: list[str] = []
    for site in info.get("sites") or []:
        index = site["index"]
        value = site_groups.get(index)
        if value is None:
            problems.append(f"missing transferred group for site {index}")
            continue
        whole = site.get("kind") == "whole-molecule"
        spec = resolve_group(value, key=str(index), allow_bare=whole)
        if spec["status"] != "ok":
            problems.extend(spec.get("problems") or [])
            continue
        if whole:
            spec = dict(spec)
            spec["wholeMolecule"] = True
        specs[index] = spec
    if problems:
        return {"valid": False, "smiles": None, "problems": problems}
    return assemble(info, specs)


def _conservation_checks(p_info: dict[str, Any], site_groups: dict[str, Any],
                         assembled_smiles: str | None) -> dict[str, Any]:
    """Necessary conditions the transferred product must satisfy (atom and charge balance)."""
    assembled = mol_of(assembled_smiles or "")
    template = p_info.get("mol")
    expected_formula: dict[str, int] = {}
    expected_charge = 0
    if template is not None:
        for atom in template.GetAtoms():
            if is_placeholder(atom) or atom.GetAtomicNum() == 1:
                continue
            expected_formula[atom.GetSymbol()] = expected_formula.get(atom.GetSymbol(), 0) + 1
            expected_charge += atom.GetFormalCharge()
    kinds = {site["index"]: site.get("kind") for site in p_info.get("sites") or []}
    for index, value in site_groups.items():
        whole = kinds.get(index) == "whole-molecule"
        spec = resolve_group(value, key=str(index), allow_bare=whole)
        if spec["status"] != "ok":
            continue
        expected_formula = formula_merge(expected_formula, formula_counts(spec.get("mol")))
        expected_charge += formal_charge(spec.get("mol"))
    observed_formula = formula_counts(assembled) if assembled is not None else {}
    observed_charge = formal_charge(assembled)
    return {
        "formulaBalanced": bool(assembled is not None and observed_formula == expected_formula),
        "chargeBalanced": bool(assembled is not None and observed_charge == expected_charge),
        "groupsConserved": bool(assembled is not None),
        "expectedFormula": expected_formula,
        "observedFormula": observed_formula,
    }
