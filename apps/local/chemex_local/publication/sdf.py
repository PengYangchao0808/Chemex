"""Verified-structure SDF writer (W3-C).

``verified-sdf`` is the only export format the V1 exporter does not implement
(``EXPORT_FORMATS`` stops at ``rph``). It is built here from **verified** v2
reactions only, and every record carries its provenance properties so the file
can be traced back to the review event that produced it:

``reaction_id``, ``version``, ``event_id``, ``next_version``, ``publication_id``,
``entry_label``, ``role``, ``participant_id``.

No structure is invented: a participant whose structure is ``unresolved`` /
``not_reported``, or whose molblock cannot be parsed, is skipped and reported.
"""

from __future__ import annotations

import hashlib
import io
from pathlib import Path
from typing import Any


def _structures(reaction: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """The reported participant structures of one reaction (role, participant)."""
    found: list[tuple[str, dict[str, Any]]] = []
    for group in ("reactants", "reagents", "products"):
        for participant in reaction.get(group) or []:
            if not isinstance(participant, dict):
                continue
            structure = participant.get("structure") or {}
            if structure.get("state") != "reported":
                continue
            value = structure.get("value")
            if not isinstance(value, dict):
                continue
            found.append((participant.get("role") or group.rstrip("s"), participant))
    return found


def _molecule(value: dict[str, Any]) -> Any:
    from rdkit import Chem

    molblock = value.get("molblock_v3000")
    if isinstance(molblock, str) and molblock:
        molecule = Chem.MolFromMolBlock(molblock, sanitize=True, removeHs=False)
        if molecule is not None:
            return molecule
    smiles = value.get("canonical_smiles")
    if isinstance(smiles, str) and smiles:
        return Chem.MolFromSmiles(smiles)
    return None


def write_verified_sdf(
    path: Path,
    reactions: list[dict[str, Any]],
    *,
    trace: dict[str, dict[str, Any]] | None = None,
    publication_id: str | None = None,
    project_id: str | None = None,
    paper_id: str | None = None,
) -> dict[str, Any]:
    """Write an SD file of the verified structures; return a digest record."""
    from rdkit import Chem

    trace = trace or {}
    path.parent.mkdir(parents=True, exist_ok=True)
    written = 0
    skipped: list[dict[str, Any]] = []
    # RDKit's C++ writer cannot open non-ASCII paths (this workspace's temp roots
    # contain Chinese characters), so records are serialised into a buffer and the
    # bytes are written by Python.
    buffer = io.StringIO()
    writer = Chem.SDWriter(buffer)
    try:
        for reaction in sorted(reactions, key=lambda item: item.get("reaction_id") or ""):
            if reaction.get("status") != "verified":
                continue
            reaction_trace = trace.get(reaction.get("reaction_id") or "") or {}
            for role, participant in _structures(reaction):
                structure = participant.get("structure") or {}
                molecule = _molecule(structure.get("value") or {})
                if molecule is None:
                    skipped.append(
                        {
                            "reaction_id": reaction.get("reaction_id"),
                            "participant_id": participant.get("participant_id"),
                            "reason": "structure could not be parsed by RDKit",
                        }
                    )
                    continue
                molecule.SetProp("reaction_id", str(reaction.get("reaction_id") or ""))
                molecule.SetProp("reaction_version", str(reaction.get("version")))
                molecule.SetProp("participant_id", str(participant.get("participant_id") or ""))
                molecule.SetProp("role", str(role))
                molecule.SetProp("entry_label", str(reaction.get("entry_label") or ""))
                molecule.SetProp("project_id", str(project_id or reaction.get("project_id") or ""))
                molecule.SetProp("paper_id", str(paper_id or reaction.get("paper_id") or ""))
                molecule.SetProp("event_id", str(reaction_trace.get("event_id") or ""))
                molecule.SetProp("next_version", str(reaction_trace.get("next_version") or ""))
                molecule.SetProp("publication_id", str(publication_id or ""))
                writer.write(molecule)
                written += 1
    finally:
        writer.close()

    payload = buffer.getvalue().encode("utf-8")
    path.write_bytes(payload)
    return {
        "name": path.name,
        "path": str(path),
        "format": "verified-sdf",
        "records": written,
        "sha256": hashlib.sha256(payload).hexdigest(),
        "bytes": len(payload),
        "skipped": skipped,
    }
