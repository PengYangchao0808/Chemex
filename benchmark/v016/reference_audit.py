"""Mechanical audit of template <-> concrete inconsistencies in the OpenChemIE annotations.

Some annotated reactions cannot be reproduced *by construction*: the printed Markush template does
not describe the annotated concrete structures.  Those cases must be reported as reference issues,
not as extraction failures, and never "fixed" by guessing chemistry.

The classification is by the decomposition reason (mechanically determined), and the element /
charge delta between the template side and the concrete side is attached as evidence:

* ``substituent_multi_attachment`` — two R groups of the template are joined into one ring in the
  concrete structure (e.g. template ``*/N=N/*`` with a tricyclic azobenzene).  A genuine Markush
  form, but not expressible as independent one-bond substituents: a representational limit.
* ``no_core_match`` / ``fixed_mismatch`` / ``substituted_fixed_position`` — the template side and
  the concrete side differ in whole atoms: the annotation pairs two different molecules.
* ``stereo_transfer`` — same connectivity, the assembler flips the descriptor (a tool bug).
* ``annotation_still_contains_dummies`` — the "concrete" structure still carries dummy atoms.

Usage::

    python -X utf8 -m benchmark.v016.reference_audit
"""
from __future__ import annotations

import json
from collections import Counter

from rdkit import RDLogger

RDLogger.DisableLog("rdApp.*")

from benchmark.v016.common import DATA, DATASETS, REPORTS, mol_of  # noqa: E402
from benchmark.v016.decompose import decompose_side, is_dummy  # noqa: E402
from benchmark.v015.common import read_json, utc_now, write_json  # noqa: E402

# reason -> (label, is_representational_limit)
REASON_LABELS = {
    "substituent_multi_attachment": "ring_closing_rgroup_pair",
    "no_core_match": "template_concrete_mismatch",
    "fixed_mismatch": "template_concrete_mismatch",
    "substituted_fixed_position": "template_concrete_mismatch",
    "stereo_transfer": "stereo_tool_bug",
    "assembled_but_wrong": "assembly_mismatch",
    "substituent_multi_attachment": "ring_closing_rgroup_pair",
    "shared_attachment_atom": "shared_attachment_limit",
    "gold_unresolved": "annotation_still_contains_dummies",
}


def _element_histogram(smiles_list: list[str]) -> Counter | None:
    histogram: Counter = Counter()
    for smiles in smiles_list:
        mol = mol_of(smiles) if isinstance(smiles, str) else None
        if mol is None:
            return None
        for atom in mol.GetAtoms():
            if is_dummy(atom):
                continue
            histogram[atom.GetSymbol()] += 1
    return histogram


def _charge(smiles_list: list[str]) -> int | None:
    total = 0
    for smiles in smiles_list:
        mol = mol_of(smiles) if isinstance(smiles, str) else None
        if mol is None:
            return None
        total += sum(atom.GetFormalCharge() for atom in mol.GetAtoms())
    return total


def _format_delta(left: Counter, right: Counter) -> dict:
    keys = sorted(set(left) | set(right))
    delta = {key: right.get(key, 0) - left.get(key, 0) for key in keys}
    return {key: value for key, value in delta.items() if value}


def split_of() -> dict[str, str]:
    path = DATASETS / "SPLITS_RECON_V016.json"
    if not path.exists():
        return {}
    payload = read_json(path)
    mapping: dict[str, str] = {}
    for split in ("dev", "test"):
        for figure in payload.get(split, {}).get("figureKeys") or []:
            mapping[figure] = split
    return mapping


def main() -> int:
    gts = read_json(DATA / "derived" / "GT_RECON.json")["figures"]
    splits = split_of()
    buckets: dict[str, Counter] = {}
    by_reason: Counter = Counter()
    evidence: list[dict] = []
    for figure, entry in sorted(gts.items()):
        split = splits.get(figure, "unsplit")
        buckets.setdefault(split, Counter())
        template = entry.get("reactionTemplate") or {}
        for label, reaction in sorted((entry.get("detailedReactions") or {}).items()):
            gold_dummy = False
            for values in (reaction.get("reactants") or [], reaction.get("products") or []):
                for smiles in values:
                    mol = mol_of(smiles) if isinstance(smiles, str) else None
                    if mol is not None and any(is_dummy(atom) for atom in mol.GetAtoms()):
                        gold_dummy = True
            if gold_dummy:
                buckets[split]["annotation_still_contains_dummies"] += 1
                continue
            for side in ("reactants", "products"):
                block = decompose_side(template.get(side), reaction.get(side))
                if block.get("structureValid") or block.get("connectivityRepresentable"):
                    continue
                reason = block.get("reason") or "unknown"
                label_name = REASON_LABELS.get(reason, reason)
                buckets[split][f"{side}:{label_name}"] += 1
                by_reason[reason] += 1
                left = _element_histogram(template.get(side) or [])
                right = _element_histogram(reaction.get(side) or [])
                charge_left = _charge(template.get(side) or [])
                charge_right = _charge(reaction.get(side) or [])
                same_histogram = left is not None and right is not None and left == right
                delta = _format_delta(left, right) if left is not None and right is not None else {}
                entry_evidence = {
                    "figure": figure,
                    "example": label,
                    "split": split,
                    "side": side,
                    "bucket": label_name,
                    "decompositionReason": reason,
                    "sameElementHistogram": bool(same_histogram),
                    "elementDelta": delta,
                    "chargeDelta": (
                        charge_right - charge_left
                        if charge_left is not None and charge_right is not None
                        else None
                    ),
                    "templateSmiles": template.get(side),
                    "concreteSmiles": reaction.get(side),
                }
                if len(evidence) < 80:
                    evidence.append(entry_evidence)
    reason_stats = {
        reason: {
            "count": count,
            "label": REASON_LABELS.get(reason, reason),
            "meaning": (
                "the template core is not a substructure of the concrete structure: this proves a "
                "template/concrete mismatch independently of the unknown R groups"
                if REASON_LABELS.get(reason) == "template_concrete_mismatch"
                else "the Markush form joins two R groups into a ring: not expressible as "
                "independent one-bond substituents"
                if REASON_LABELS.get(reason) == "ring_closing_rgroup_pair"
                else "assembly-level defect, not a chemistry limit"
            ),
        }
        for reason, count in sorted(by_reason.items(), key=lambda item: -item[1])
    }
    report = {
        "schema": "chemex.v016.reference-inconsistency/2",
        "generatedAt": utc_now(),
        "method": (
            "every side that the exhaustive attachment-graph decomposition cannot represent is "
            "classified by the decomposition reason; the element histogram and total formal charge "
            "of the template side and the annotated concrete side are recorded as evidence.  A "
            "different element histogram proves the annotation pairs two different molecules; an "
            "identical histogram with a representational limit means the Markush form itself is not "
            "expressible as independent one-bond substituents."
        ),
        "dataset": "OpenChemIE 78 figures / 1007 annotated reactions",
        "buckets": {split: dict(counter) for split, counter in sorted(buckets.items())},
        "byReason": reason_stats,
        "evidence": evidence,
    }
    out = REPORTS / "REFERENCE_INCONSISTENCIES.json"
    write_json(out, report)
    print(json.dumps({"buckets": report["buckets"], "byReason": reason_stats}, indent=2))
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
