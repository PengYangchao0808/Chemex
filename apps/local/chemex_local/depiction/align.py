"""Template alignment: orient a structure the way the paper drew its template.

Resolution order (frozen by ``docs/chemex-v2/00-decisions.md`` + TASKBOOK W2-A):

1. complete substructure match (``GetSubstructMatches``, including atom-map
   numbers already present on the wire structures);
2. otherwise an MCS search bounded to **2 seconds** with element / bond-order /
   ring matching (``rdFMCS``).

Every candidate mapping is scored by ``(matched heavy atoms, coordinate RMSD)``;
two distinct mappings with the same completeness and an RMSD gap below
:data:`AMBIGUITY_RMSD_EPS` are reported as ``ambiguous`` rather than silently
picking one. A mapping with fewer than 4 heavy atoms or below 60 % of the
smaller skeleton is ``no_match``; an MCS that runs out of time is
``timed_out``. All four outcomes are *returned*, never raised.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable, Sequence

import numpy as np
from rdkit import Chem, RDLogger
from rdkit.Chem import AllChem, rdDepictor, rdFMCS

from .molblocks import (
    DepictionError,
    conformer_positions,
    heavy_atom_indices,
    mol_from_molblock,
    normalise_depiction,
    prepare_depiction,
)

RDLogger.DisableLog("rdApp.*")

__all__ = [
    "AMBIGUITY_RMSD_EPS",
    "MCS_TIMEOUT_SECONDS",
    "MIN_COVERAGE",
    "MIN_MATCHED_HEAVY_ATOMS",
    "AlignResult",
    "align_to_template",
    "select_templates",
]

MCS_TIMEOUT_SECONDS = 2.0
MIN_MATCHED_HEAVY_ATOMS = 4
MIN_COVERAGE = 0.6
#: Two different mappings whose RMSDs differ by less than this are a tie.
AMBIGUITY_RMSD_EPS = 0.10
MAX_MATCHES = 64
MAX_MAPPINGS = 256

Pair = tuple[int, int]  # (target atom idx, template atom idx)


@dataclass
class AlignResult:
    """Explicit outcome of :func:`align_to_template`.

    ``alignment`` is one of ``"aligned" | "no_match" | "ambiguous" | "timed_out"``;
    the last three never raise and never claim a template.
    """

    alignment: str
    depiction: dict[str, Any]
    matched_atoms: list[Pair] = field(default_factory=list)
    aligned_molblock_v3000: str | None = None
    template_id: str | None = None
    template_revision: int | None = None
    rmsd: float | None = None
    reason: str = ""
    candidates: int = 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "alignment": self.alignment,
            "depiction": self.depiction,
            "matched_atoms": [[int(a), int(b)] for a, b in self.matched_atoms],
            "aligned_molblock_v3000": self.aligned_molblock_v3000,
            "template_id": self.template_id,
            "template_revision": self.template_revision,
            "rmsd": self.rmsd,
            "reason": self.reason,
            "candidates": self.candidates,
        }


@dataclass
class _Solution:
    pairs: list[Pair]
    count: int
    rmsd: float
    template: dict[str, Any]
    template_mol: Chem.Mol


def select_templates(
    templates: Iterable[dict[str, Any]] | None,
    *,
    template_id: str | None = None,
    template_revision: int | None = None,
    scope_label: str | None = None,
    role: str | None = None,
) -> list[dict[str, Any]]:
    """Filter the *paper's* templates by id/revision/scope/role (deterministic)."""
    selected: list[dict[str, Any]] = []
    for template in templates or []:
        if not isinstance(template, dict):
            continue
        if template_id is not None and template.get("template_id") != template_id:
            continue
        if template_revision is not None and template.get("revision") != template_revision:
            continue
        if scope_label is not None and template.get("scope_label") != scope_label:
            continue
        if role is not None and template.get("role") != role:
            continue
        selected.append(template)
    return sorted(selected, key=lambda item: (str(item.get("template_id")), int(item.get("revision") or 0)))


def _mapping_is_consistent(target: Chem.Mol, template: Chem.Mol, pairs: Sequence[Pair]) -> bool:
    """Elements must agree and every mapped bond must exist with the same order."""
    mapping: dict[int, int] = {}
    for target_index, template_index in pairs:
        if not (0 <= target_index < target.GetNumAtoms()):
            return False
        if not (0 <= template_index < template.GetNumAtoms()):
            return False
        target_atom = target.GetAtomWithIdx(target_index)
        template_atom = template.GetAtomWithIdx(template_index)
        if target_atom.GetAtomicNum() != template_atom.GetAtomicNum():
            return False
        mapping[target_index] = template_index
    for bond in target.GetBonds():
        begin, end = bond.GetBeginAtomIdx(), bond.GetEndAtomIdx()
        if begin not in mapping or end not in mapping:
            continue
        counterpart = template.GetBondBetweenAtoms(mapping[begin], mapping[end])
        if counterpart is None:
            return False
        if counterpart.GetBondType() != bond.GetBondType():
            return False
        if counterpart.GetIsAromatic() != bond.GetIsAromatic():
            return False
    return True


def _pairs_from_atom_maps(target: Chem.Mol, template: Chem.Mol) -> list[Pair]:
    by_map: dict[int, int] = {}
    for atom in target.GetAtoms():
        number = atom.GetAtomMapNum()
        if number > 0:
            by_map[number] = atom.GetIdx()
    pairs: list[Pair] = []
    for atom in template.GetAtoms():
        number = atom.GetAtomMapNum()
        if number > 0 and number in by_map:
            pairs.append((by_map[number], atom.GetIdx()))
    return pairs


def _complete_mappings(target: Chem.Mol, template: Chem.Mol) -> list[list[Pair]]:
    """Full substructure correspondences, atom-map numbers first."""
    candidates: list[list[Pair]] = []
    mapped = _pairs_from_atom_maps(target, template)
    if mapped and _mapping_is_consistent(target, template, mapped):
        candidates.append(mapped)
    seen: set[frozenset[Pair]] = {frozenset(pairs) for pairs in candidates}
    for match in target.GetSubstructMatches(template, uniquify=False, maxMatches=MAX_MATCHES):
        pairs = [(int(mol_index), int(query_index)) for query_index, mol_index in enumerate(match)]
        key = frozenset(pairs)
        if key not in seen and _mapping_is_consistent(target, template, pairs):
            seen.add(key)
            candidates.append(pairs)
    if not candidates:
        for match in template.GetSubstructMatches(target, uniquify=False, maxMatches=MAX_MATCHES):
            pairs = [(int(query_index), int(mol_index)) for query_index, mol_index in enumerate(match)]
            key = frozenset(pairs)
            if key not in seen and _mapping_is_consistent(target, template, pairs):
                seen.add(key)
                candidates.append(pairs)
    return candidates


def _find_mcs(molecules: list[Chem.Mol], timeout_seconds: float) -> Any:
    """The single ``rdFMCS`` call site (stubbed by tests to exercise timeout)."""
    return rdFMCS.FindMCS(
        molecules,
        timeout=max(1, int(round(timeout_seconds))),
        atomCompare=rdFMCS.AtomCompare.CompareElements,
        bondCompare=rdFMCS.BondCompare.CompareOrderExact,
        ringMatchesRingOnly=True,
        completeRingsOnly=True,
        matchValences=False,
    )


def _mcs_mappings(
    target: Chem.Mol, template: Chem.Mol, timeout_seconds: float
) -> tuple[str, list[list[Pair]]]:
    """Return ``(status, mappings)`` with status ``ok|no_match|timed_out``."""
    try:
        result = _find_mcs([target, template], timeout_seconds)
    except Exception:  # noqa: BLE001 - RDKit failure must not escape as an exception
        return "no_match", []
    if getattr(result, "canceled", False):
        return "timed_out", []
    smarts = getattr(result, "smartsString", "") or ""
    query = Chem.MolFromSmarts(smarts) if smarts else None
    if query is None or query.GetNumAtoms() == 0:
        return "no_match", []
    target_matches = target.GetSubstructMatches(query, uniquify=False, maxMatches=MAX_MATCHES)
    template_matches = template.GetSubstructMatches(query, uniquify=False, maxMatches=MAX_MATCHES)
    mappings: list[list[Pair]] = []
    seen: set[frozenset[Pair]] = set()
    for target_match in target_matches:
        for template_match in template_matches:
            pairs = [(int(t), int(q)) for t, q in zip(target_match, template_match)]
            key = frozenset(pairs)
            if key in seen:
                continue
            if not _mapping_is_consistent(target, template, pairs):
                continue
            seen.add(key)
            mappings.append(pairs)
            if len(mappings) >= MAX_MAPPINGS:
                return "ok", mappings
    return ("ok" if mappings else "no_match"), mappings


def _kabsch_rmsd(left: np.ndarray, right: np.ndarray) -> float:
    """Optimal proper-rotation RMSD between two Nx2 point sets."""
    if len(left) == 0 or len(left) != len(right):
        return float("nan")
    left_centred = left - left.mean(axis=0)
    right_centred = right - right.mean(axis=0)
    covariance = left_centred.T @ right_centred
    u, _, vt = np.linalg.svd(covariance)
    if np.linalg.det(vt.T @ u.T) < 0:
        vt[-1, :] *= -1.0
    rotation = vt.T @ u.T
    rotated = (rotation @ left_centred.T).T
    return float(np.sqrt(((rotated - right_centred) ** 2).sum() / len(left)))


def _score(
    target: Chem.Mol, template: Chem.Mol, pairs: Sequence[Pair]
) -> tuple[int, int, float] | None:
    """``(matched heavy atoms, min skeleton heavy atoms, RMSD)`` or None."""
    heavy_pairs = [
        (t, q)
        for t, q in pairs
        if target.GetAtomWithIdx(t).GetAtomicNum() > 1 and template.GetAtomWithIdx(q).GetAtomicNum() > 1
    ]
    matched = len(heavy_pairs)
    if matched == 0:
        return None
    target_heavy = len(heavy_atom_indices(target))
    template_heavy = len(heavy_atom_indices(template))
    smaller = max(1, min(target_heavy, template_heavy))
    target_positions = conformer_positions(target)
    template_positions = conformer_positions(template)
    if not target_positions or not template_positions:
        return matched, smaller, float("inf")
    left = np.array([[target_positions[t][0], target_positions[t][1]] for t, _ in heavy_pairs])
    right = np.array([[template_positions[q][0], template_positions[q][1]] for _, q in heavy_pairs])
    return matched, smaller, _kabsch_rmsd(left, right)


def _same_mapping(returned: Iterable[Any], pairs: Sequence[Pair]) -> bool:
    """``returned`` is RDKit's ``(refIdx, molIdx)`` tuple sequence."""
    normalised = {(int(reference), int(other)) for reference, other in returned}
    expected = {(int(template), int(target)) for target, template in pairs}
    return normalised == expected


def _rigid_transform(target: Chem.Mol, template: Chem.Mol, pairs: Sequence[Pair]) -> Chem.Mol:
    """Fallback: rigidly move the target's own depiction onto the template core."""
    work = Chem.Mol(target)
    if work.GetNumConformers() == 0:
        AllChem.Compute2DCoords(work)
    target_positions = conformer_positions(work)
    reference_positions = conformer_positions(template)
    left = np.array([[target_positions[t][0], target_positions[t][1]] for t, _ in pairs])
    right = np.array([[reference_positions[q][0], reference_positions[q][1]] for _, q in pairs])
    left_centre = left.mean(axis=0)
    right_centre = right.mean(axis=0)
    covariance = (left - left_centre).T @ (right - right_centre)
    u, _, vt = np.linalg.svd(covariance)
    if np.linalg.det(vt.T @ u.T) < 0:
        vt[-1, :] *= -1.0
    rotation = vt.T @ u.T
    conformer = work.GetConformer()
    for index in range(work.GetNumAtoms()):
        point = np.array([target_positions[index][0], target_positions[index][1]])
        moved = rotation @ (point - left_centre) + right_centre
        conformer.SetAtomPosition(index, Chem.rdGeometry.Point3D(float(moved[0]), float(moved[1]), 0.0))
    return work


def _generate_aligned(target: Chem.Mol, template: Chem.Mol, pairs: Sequence[Pair]) -> Chem.Mol:
    """``GenerateDepictionMatching2DStructure`` on a copy, verified against our mapping."""
    work = Chem.Mol(target)
    try:
        params = rdDepictor.ConstrainedDepictionParams()
        params.acceptFailure = False
        params.adjustMolBlockWedging = True
        returned = rdDepictor.GenerateDepictionMatching2DStructure(work, template, -1, None, params)
    except Exception:  # noqa: BLE001 - fall back to an explicit rigid transform
        returned = None
    if returned is None or not _same_mapping(returned, pairs) or work.GetNumConformers() == 0:
        work = _rigid_transform(target, template, pairs)
    conformer = work.GetConformer()
    Chem.WedgeMolBonds(work, conformer)
    Chem.AssignStereochemistry(work, cleanIt=True, force=True)
    return work


def _sorted_solutions(solutions: list[_Solution]) -> list[_Solution]:
    unique: dict[frozenset[Pair], _Solution] = {}
    for solution in solutions:
        key = frozenset(solution.pairs)
        current = unique.get(key)
        if current is None or solution.rmsd < current.rmsd:
            unique[key] = solution
    return sorted(unique.values(), key=lambda item: (-item.count, item.rmsd, str(item.template.get("template_id"))))


def align_to_template(
    structure: dict[str, Any],
    templates: Iterable[dict[str, Any]] | None,
    *,
    template_id: str | None = None,
    template_revision: int | None = None,
    scope_label: str | None = None,
    role: str | None = None,
    timeout_seconds: float = MCS_TIMEOUT_SECONDS,
) -> AlignResult:
    """Align ``structure`` to the best eligible template; never raises for the four outcomes."""
    depiction = normalise_depiction(structure.get("depiction") if isinstance(structure, dict) else None)
    if not isinstance(structure, dict):
        return AlignResult("no_match", depiction, reason="RenderRequest.structure is required")
    try:
        prepared = prepare_depiction(structure)
    except DepictionError as error:
        return AlignResult("no_match", depiction, reason=str(error))
    target: Chem.Mol = prepared["mol"]
    selected = select_templates(
        templates,
        template_id=template_id,
        template_revision=template_revision,
        scope_label=scope_label,
        role=role,
    )
    if not selected:
        return AlignResult(
            "no_match",
            depiction,
            reason="no template with this paper/scope/role/revision",
            candidates=0,
        )
    solutions: list[_Solution] = []
    timed_out = False
    reasons: list[str] = []
    for template in selected:
        template_id = str(template.get("template_id"))
        template_mol = mol_from_molblock(template.get("molblock_v3000") or "")
        if template_mol is None:
            reasons.append(f"template {template_id!r} has no usable molblock")
            continue
        mappings = _complete_mappings(target, template_mol)
        if not mappings:
            status, mappings = _mcs_mappings(target, template_mol, timeout_seconds)
            if status == "timed_out":
                timed_out = True
                continue
            if status == "no_match":
                reasons.append(f"template {template_id!r} MCS is empty")
                continue
        for pairs in mappings:
            scored = _score(target, template_mol, pairs)
            if scored is None:
                continue
            count, smaller, rmsd = scored
            if count < MIN_MATCHED_HEAVY_ATOMS or count < MIN_COVERAGE * smaller:
                reason = f"template {template_id!r} matched {count}/{smaller} heavy atoms"
                if reason not in reasons:
                    reasons.append(reason)
                continue
            solutions.append(_Solution(list(pairs), count, rmsd, template, template_mol))
    if not solutions:
        if timed_out:
            return AlignResult(
                "timed_out",
                depiction,
                reason=f"rdFMCS exceeded {timeout_seconds:g}s",
                candidates=len(selected),
            )
        return AlignResult(
            "no_match",
            depiction,
            reason="; ".join(reasons) or "no usable template mapping",
            candidates=len(selected),
        )
    ranked = _sorted_solutions(solutions)
    best = ranked[0]
    best_completeness = [item for item in ranked if item.count == best.count]
    if len(best_completeness) >= 2:
        runner_up = best_completeness[1]
        if abs(best.rmsd - runner_up.rmsd) < AMBIGUITY_RMSD_EPS:
            return AlignResult(
                "ambiguous",
                depiction,
                matched_atoms=best.pairs,
                template_id=str(best.template.get("template_id")) if best.template.get("template_id") else None,
                template_revision=int(best.template.get("revision")) if best.template.get("revision") is not None else None,
                rmsd=best.rmsd,
                reason=(
                    "two distinct mappings of equal completeness differ by "
                    f"{abs(best.rmsd - runner_up.rmsd):.3f} A (< {AMBIGUITY_RMSD_EPS} A)"
                ),
                candidates=len(selected),
            )
    work = _generate_aligned(target, best.template_mol, best.pairs)
    aligned_block = Chem.MolToV3KMolBlock(work, includeStereo=True)
    merged = dict(depiction)
    merged.update(
        {
            "basis": "template",
            "template_id": str(best.template.get("template_id")),
            "template_revision": int(best.template.get("revision") or 0),
            "aligned_molblock_v3000": aligned_block,
        }
    )
    return AlignResult(
        "aligned",
        merged,
        matched_atoms=best.pairs,
        aligned_molblock_v3000=aligned_block,
        template_id=str(best.template.get("template_id")),
        template_revision=int(best.template.get("revision") or 0),
        rmsd=best.rmsd,
        reason=f"matched {best.count} heavy atoms",
        candidates=len(selected),
    )
