"""One-off patch 2: finish the V0.1.6 dummy-convention switch."""
from __future__ import annotations

from pathlib import Path

PATH = Path(__file__).resolve().parent / "decompose.py"
text = PATH.read_text(encoding="utf-8")

replacements = [
    (
        "        if atom.GetAtomicNum() != 0:\n            continue",
        "        if not is_dummy(atom):\n            continue",
    ),
    (
        "        if atom.GetAtomicNum() not in (0, 1)",
        "        if not is_dummy(atom) and atom.GetAtomicNum() != 1",
    ),
    (
        "    dummy_atoms = [atom.GetIdx() for atom in query.GetAtoms() if atom.GetAtomicNum() == 0]",
        "    dummy_atoms = [atom.GetIdx() for atom in query.GetAtoms() if is_dummy(atom)]",
    ),
    (
        "        markers = [atom for atom in fragment.GetAtoms() if atom.GetAtomicNum() == 0]",
        "        markers = [atom for atom in fragment.GetAtoms() if is_dummy(atom)]",
    ),
    (
        "        mol is not None and any(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms())",
        "        mol is not None and any(is_dummy(atom) for atom in mol.GetAtoms())",
    ),
    (
        "    from benchmark.v015.oracle_reconstruct import template_stratum  # noqa: PLC0415\n",
        "",
    ),
]
for old, new in replacements:
    if old not in text:
        raise SystemExit(f"missing pattern: {old[:70]!r}")
    text = text.replace(old, new)

PATH.write_text(text, encoding="utf-8")
print("patched", PATH)
