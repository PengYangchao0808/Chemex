"""Generate the W2-C clipboard byte fixtures.

Run from the repository root::

    python apps/clipboard/fixtures/generate.py

Provenance is recorded per file in ``manifest.json`` and must stay honest:

* ``rdkit`` — Molblocks/SMILES written by RDKit 2026.03.3.
* ``indigo-writer`` — CDX/CDXML/MDLCT bytes written by epam.indigo 1.27.0's own
  reference writers (``b64cdx()`` / ``cdxml()`` / ``saveMDLCT()``). These are real
  format-compliant bytes, **not** captured from ChemDraw: this machine has no
  ChemDraw installation, so ChemDraw-captured fixtures remain an environment
  blocked item.
* ``constructed`` — hand-framed containers assembled from documented rules to
  exercise framing edge cases (multi-CTAB, literal ``MDLCT`` prefix).

The chiral molecule is L-alanine (RDKit canonical ``C[C@H](N)C(=O)O``) so stereo
identity and 2D coordinates are observable after every round-trip.
"""

from __future__ import annotations

import base64
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

FIXTURES_DIR = Path(__file__).resolve().parent
REPO_ROOT = FIXTURES_DIR.parents[2]
if str(REPO_ROOT / "apps" / "local") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "apps" / "local"))

SMILES = "C[C@H](N)C(=O)O"
NAME = "alanine-stereo"


def _versions() -> dict[str, str]:
    import rdkit
    from indigo import Indigo

    return {"rdkit": rdkit.__version__, "indigo": Indigo().version()}


def build() -> dict[str, dict]:
    """Return ``{filename: {"bytes": bytes, "manifest": {...}}}``."""
    from rdkit import Chem
    from rdkit.Chem import AllChem

    from chemex_local.clipboard import providers
    from chemex_local.clipboard.mdlct import pack_mdlct

    molecule = Chem.MolFromSmiles(SMILES)
    assert molecule is not None
    AllChem.Compute2DCoords(molecule)
    molecule.SetProp("_Name", NAME)
    canonical = Chem.MolToSmiles(molecule, canonical=True, isomericSmiles=True)

    v2000 = Chem.MolToMolBlock(molecule, forceV3000=False)
    v3000 = Chem.MolToMolBlock(molecule, forceV3000=True)
    v2000 = _rename(v2000, NAME)
    v3000 = _rename(v3000, NAME)

    from indigo import Indigo

    indigo = Indigo()
    indigo.setOption("molfile-saving-skip-date", "true")
    indigo_molecule = indigo.loadMolecule(v2000)
    cdx = base64.b64decode(indigo_molecule.b64cdx())
    cdxml = indigo_molecule.cdxml()
    buffer = indigo.writeBuffer()
    indigo_molecule.saveMDLCT(buffer)
    mdlct = buffer.toBuffer()

    second = Chem.MolFromSmiles("CCO")
    assert second is not None
    AllChem.Compute2DCoords(second)
    pack_second = _rename(Chem.MolToMolBlock(second, forceV3000=False), "ethanol")
    multi = pack_mdlct([v2000, pack_second])
    prefixed = b"MDLCT" + multi

    common = {
        "expected": {
            "canonical_smiles": canonical,
            "atom_count": molecule.GetNumAtoms(),
            "has_2d_coordinates": True,
        },
        "versions": _versions(),
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
    }

    def entry(data: bytes, *, fmt: str, provenance: str, note: str) -> dict:
        return {
            "bytes": data,
            "manifest": {
                **common,
                "format": fmt,
                "provenance": provenance,
                "bytes": len(data),
                "sha256": providers.sha256_hex(data),
                "note": note,
            },
        }

    return {
        "alanine.stereo.v2000.mol": entry(
            v2000.encode("utf-8"),
            fmt="molfile",
            provenance="rdkit",
            note="RDKit V2000 Molblock, 2D coordinates, wedge stereo",
        ),
        "alanine.stereo.v3000.mol": entry(
            v3000.encode("utf-8"),
            fmt="molfile",
            provenance="rdkit",
            note="RDKit V3000 Molblock, 2D coordinates, wedge stereo",
        ),
        "alanine.stereo.smi": entry(
            (SMILES + "\n").encode("utf-8"),
            fmt="smiles",
            provenance="rdkit",
            note="SMILES; the parser generates 2D coordinates for this input",
        ),
        "indigo.alanine.cdx": entry(
            cdx,
            fmt="cdx",
            provenance="indigo-writer",
            note="CDX stream written by Indigo 1.27.0 b64cdx(); NOT captured from ChemDraw",
        ),
        "indigo.alanine.cdxml": entry(
            cdxml.encode("utf-8"),
            fmt="cdxml",
            provenance="indigo-writer",
            note="CDXML written by Indigo 1.27.0 cdxml(); NOT captured from ChemDraw",
        ),
        "indigo.alanine.mdlct": entry(
            mdlct,
            fmt="mdlct",
            provenance="indigo-writer",
            note="MDLCT container written by Indigo 1.27.0 saveMDLCT(); reference framing",
        ),
        "constructed.multi.mdlct": entry(
            multi,
            fmt="mdlct",
            provenance="constructed",
            note="Two CTABs concatenated with pack_mdlct (Pascal records, no separators)",
        ),
        "constructed.prefixed.mdlct": entry(
            prefixed,
            fmt="mdlct",
            provenance="constructed",
            note="Same two CTABs, with the optional literal 'MDLCT' prefix",
        ),
    }


def _rename(molblock: str, name: str) -> str:
    lines = molblock.splitlines()
    lines[0] = name
    return "\n".join(lines) + "\n"


def verify(files: dict[str, dict]) -> list[str]:
    """Round-trip every fixture through the parser before writing it to disk."""
    from rdkit import Chem

    from chemex_local.clipboard import providers
    from chemex_local.clipboard.mdlct import unpack_mdlct_detail
    from chemex_local.clipboard.parse import parse_clipboard_payload

    problems: list[str] = []
    for filename, payload in files.items():
        data = payload["bytes"]
        fmt = payload["manifest"]["format"]
        expected = payload["manifest"]["expected"]["canonical_smiles"]
        if fmt == "mdlct":
            detail = unpack_mdlct_detail(data)
            first = detail.documents["molfile"]
            molecule = Chem.MolFromMolBlock(first.decode("utf-8"), sanitize=True)
            if molecule is None:
                problems.append(f"{filename}: MDLCT first CTAB does not parse")
                continue
            if Chem.MolToSmiles(molecule, isomericSmiles=True) != expected:
                problems.append(f"{filename}: MDLCT stereo/identity mismatch")
            continue
        candidate = parse_clipboard_payload(fmt, data)
        if candidate["structure"]["canonical_smiles"] != expected:
            problems.append(f"{filename}: canonical SMILES mismatch")
        if "V3000" not in candidate["structure"]["molblock_v3000"]:
            problems.append(f"{filename}: no V3000 output")
        if candidate["input_sha256"] != providers.sha256_hex(data):
            problems.append(f"{filename}: input_sha256 mismatch")
    return problems


def main() -> int:
    files = build()
    problems = verify(files)
    if problems:
        for problem in problems:
            print(f"FIXTURE PROBLEM: {problem}", file=sys.stderr)
        return 1
    manifest = {}
    for filename, payload in files.items():
        path = FIXTURES_DIR / filename
        path.write_bytes(payload["bytes"])
        manifest[filename] = payload["manifest"]
        print(f"wrote {filename} ({payload['manifest']['bytes']} bytes)")
    (FIXTURES_DIR / "manifest.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print("wrote manifest.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
