"""RDKit and Indigo adapters for the clipboard parser (W2-C deliverable 2).

Provider policy:

* CXSMILES/text formats are parsed by **RDKit** (canonical SMILES + V3000 are its
  output of record).
* CDX and CDXML are parsed by **Indigo** (RDKit has no CDX/CDXML reader); Indigo's
  Molfile is then normalised through RDKit so every successful parse returns the
  same ``Mol`` shape.
* Every external exception is converted into a structured
  :class:`~.errors.ClipboardError`; callers never see ``IndigoException`` or an
  RDKit ``ValueError``.

Both providers are optional at import time: the module imports RDKit lazily and
Indigo behind an availability probe, so the service keeps working (with a
``provider_unavailable`` answer) on a machine that has only one of them.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .errors import ClipboardError, ProviderUnavailable, UnsupportedContent

__all__ = [
    "MolProvider",
    "canonical_smiles",
    "coordinates_present",
    "generate_2d_coordinates",
    "indigo_available",
    "indigo_from_bytes",
    "indigo_from_text",
    "indigo_to_molfile",
    "rdkit_available",
    "rdkit_from_molblock",
    "rdkit_from_smiles",
    "sha256_hex",
    "structure_candidate",
    "v3000_molblock",
]

MolProvider = str  # "rdkit" | "indigo" (contracts/v2/model.ts MOL_PROVIDERS)


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def rdkit_available() -> bool:
    try:  # pragma: no cover - import probe
        from rdkit import Chem  # noqa: F401
    except Exception:  # pragma: no cover
        return False
    return True


def indigo_available() -> bool:
    try:  # pragma: no cover - import probe
        import indigo  # noqa: F401
    except Exception:  # pragma: no cover
        return False
    return True


# --------------------------------------------------------------------------- #
# RDKit
# --------------------------------------------------------------------------- #


def _chem():
    try:
        from rdkit import Chem

        return Chem
    except Exception as error:  # pragma: no cover - RDKit is a hard runtime dep
        raise ProviderUnavailable(
            "RDKit is not importable; the clipboard parser needs it for every text format",
            details={"provider": "rdkit", "exception": type(error).__name__},
        )


def rdkit_from_molblock(block: str) -> Any:
    Chem = _chem()
    try:
        molecule = Chem.MolFromMolBlock(block, sanitize=True, removeHs=False)
    except Exception as error:
        raise UnsupportedContent(
            "RDKit rejected the Molfile",
            details={"provider": "rdkit", "exception": str(error)[:200]},
        )
    if molecule is None or molecule.GetNumAtoms() == 0:
        raise UnsupportedContent(
            "Molfile contains no atoms that RDKit can read",
            details={"provider": "rdkit"},
        )
    return molecule


def rdkit_from_smiles(text: str) -> Any:
    Chem = _chem()
    candidate = text.strip()
    if not candidate:
        raise UnsupportedContent("SMILES payload is empty")
    try:
        molecule = Chem.MolFromSmiles(candidate)
    except Exception as error:
        raise UnsupportedContent(
            "RDKit rejected the SMILES payload",
            details={"provider": "rdkit", "exception": str(error)[:200]},
        )
    if molecule is None or molecule.GetNumAtoms() == 0:
        raise UnsupportedContent("SMILES payload does not parse into any atom", details={"provider": "rdkit"})
    return molecule


def generate_2d_coordinates(molecule: Any) -> Any:
    """Deterministic 2D layout for coordinate-free inputs (SMILES)."""
    from rdkit.Chem import AllChem

    try:
        AllChem.Compute2DCoords(molecule)
    except Exception as error:
        raise UnsupportedContent(
            "could not generate 2D coordinates for the structure",
            details={"provider": "rdkit", "exception": str(error)[:200]},
        )
    return molecule


def coordinates_present(molecule: Any) -> bool:
    if molecule.GetNumConformers() == 0:
        return False
    conformer = molecule.GetConformer()
    return any(
        abs(conformer.GetAtomPosition(index).x) > 1e-9
        or abs(conformer.GetAtomPosition(index).y) > 1e-9
        for index in range(molecule.GetNumAtoms())
    )


def canonical_smiles(molecule: Any) -> str:
    Chem = _chem()
    try:
        value = Chem.MolToSmiles(molecule, canonical=True, isomericSmiles=True)
    except Exception as error:
        raise UnsupportedContent(
            "RDKit could not canonicalise the parsed molecule",
            details={"provider": "rdkit", "exception": str(error)[:200]},
        )
    if not value:
        raise UnsupportedContent("canonical SMILES is empty", details={"provider": "rdkit"})
    return value


def v3000_molblock(molecule: Any, name: str = "chemex-clipboard") -> str:
    """V3000 Molblock (the frozen contract requires V3000 + trailing ``M  END``)."""
    Chem = _chem()
    try:
        block = Chem.MolToMolBlock(molecule, forceV3000=True, kekulize=False)
    except Exception as error:
        raise UnsupportedContent(
            "RDKit could not serialise the molecule to V3000",
            details={"provider": "rdkit", "exception": str(error)[:200]},
        )
    lines = block.splitlines()
    if len(lines) >= 1:
        lines[0] = name
    block = "\n".join(lines) + "\n"
    if "V3000" not in block or "M  V30" not in block:
        raise UnsupportedContent(
            "RDKit produced a Molblock that is not V3000",
            details={"provider": "rdkit", "head": block.splitlines()[3][:80] if len(block.splitlines()) > 3 else ""},
        )
    return block


# --------------------------------------------------------------------------- #
# Indigo
# --------------------------------------------------------------------------- #


def _indigo():
    try:
        from indigo import Indigo
    except Exception as error:
        raise ProviderUnavailable(
            "epam.indigo is not installed; CDX/CDXML decoding is unavailable",
            details={"provider": "indigo", "exception": type(error).__name__, "hint": "pip install epam.indigo"},
        )
    try:
        return Indigo()
    except Exception as error:  # pragma: no cover - broken install
        raise ProviderUnavailable(
            "epam.indigo is installed but its native library failed to load",
            details={"provider": "indigo", "exception": str(error)[:200]},
        )


def _indigo_call(label: str, callback):
    try:
        return callback()
    except ClipboardError:
        raise
    except Exception as error:
        # IndigoException and friends are not part of our error vocabulary.
        raise UnsupportedContent(
            f"Indigo could not decode the {label} payload",
            details={"provider": "indigo", "exception": str(error)[:300]},
        )


def indigo_from_bytes(data: bytes):
    """Decode a CDX stream (the only binary format Indigo reads here)."""
    engine = _indigo()
    return _indigo_call("CDX", lambda: engine.loadMoleculeFromBuffer(bytes(data)))


def indigo_from_text(text: str, *, label: str = "CDXML"):
    engine = _indigo()
    return _indigo_call(label, lambda: engine.loadMolecule(text))


def indigo_to_molfile(molecule: Any) -> str:
    block = _indigo_call("structure", lambda: molecule.molfile())
    if not isinstance(block, str) or "M  END" not in block:
        raise UnsupportedContent(
            "Indigo produced an incomplete Molfile",
            details={"provider": "indigo"},
        )
    return block


def indigo_to_cdx(molecule: Any) -> bytes:
    """Serialise to a CDX stream with Indigo's writer (``b64cdx`` avoids files).

    Indigo writes to a *path* with ``saveCdx``; paths with non-ASCII components
    fail on this machine (locale-encoded C API), so the in-memory base64 form is
    the supported route.
    """
    import base64

    encoded = _indigo_call("CDX", lambda: molecule.b64cdx())
    try:
        data = base64.b64decode(encoded, validate=True)
    except Exception as error:  # pragma: no cover - defensive
        raise UnsupportedContent(
            "Indigo returned an undecodable CDX payload",
            details={"provider": "indigo", "exception": str(error)[:120]},
        )
    if not data.startswith(b"VjCD0100"):
        raise UnsupportedContent(
            "Indigo CDX output lacks the VjCD0100 signature",
            details={"provider": "indigo", "head": data[:8].hex()},
        )
    return data


# --------------------------------------------------------------------------- #
# StructureCandidate assembly (contracts/v2/schemas/api.structure-candidate.json)
# --------------------------------------------------------------------------- #


def structure_candidate(
    molecule: Any,
    *,
    provider: MolProvider,
    input_sha256: str,
    coordinate_origin: str,
    warnings: list[str],
    confidence: float | None = None,
    name: str = "chemex-clipboard",
) -> dict[str, Any]:
    """Build the frozen ``StructureCandidate`` body from a parsed molecule."""
    structure = {
        "canonical_smiles": canonical_smiles(molecule),
        "molblock_v3000": v3000_molblock(molecule, name=name),
        "coordinate_origin": coordinate_origin,
        "source_crop_id": None,
        "depiction": {
            "basis": "native",
            "template_id": None,
            "template_revision": None,
            "aligned_molblock_v3000": None,
            "rotate_quarters": 0,
            "flip_x": False,
            "flip_y": False,
        },
    }
    return {
        "structure": structure,
        "provider": provider,
        "input_sha256": input_sha256,
        "confidence": confidence,
        "warnings": list(warnings),
    }
