"""``POST /api/v2/chem/render`` — bridge to the existing V1 SVG renderer.

The renderer itself is ``skills/chemdata/scripts/render.py`` (W2-A owns it); this
module only adapts the frozen ``RenderRequest``/``RenderResult`` wire types to it,
so the local service never grows a second depiction implementation.

Honest capability boundary: template alignment (``alignment``) and atom mapping
are W2-A's deliverable. A request that asks for alignment answers
``501 unsupported`` instead of pretending to have matched a template.
"""

from __future__ import annotations

import importlib
import sys
import tempfile
from pathlib import Path
from typing import Any

from ..review.errors import ReviewError

__all__ = ["load_renderer", "render_request", "render_svg_for_smiles"]

_RENDERER_MODULE = "render"


def _scripts_dir() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "skills" / "chemdata" / "scripts"
        if (candidate / f"{_RENDERER_MODULE}.py").is_file():
            return candidate
    raise ReviewError(
        "provider_unavailable",
        "skills/chemdata/scripts/render.py was not found; the SVG renderer is not installed",
    )


def load_renderer() -> Any:
    """Import the V1 renderer (its sibling modules need the scripts dir on sys.path)."""
    scripts = _scripts_dir()
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    try:
        return importlib.import_module(_RENDERER_MODULE)
    except ImportError as error:  # pragma: no cover - RDKit is a hard dependency
        raise ReviewError("provider_unavailable", f"cannot import the SVG renderer: {error}") from None


def render_svg_for_smiles(smiles: str, *, width: int, height: int) -> str:
    """Render one SMILES to theme-neutral SVG text."""
    renderer = load_renderer()
    with tempfile.TemporaryDirectory(prefix="chemex-render-") as directory:
        out = Path(directory) / "structure.svg"
        try:
            renderer.render_molecule(smiles, str(out), width=width, height=height)
        except Exception as error:
            raise ReviewError("invalid_payload", f"structure cannot be rendered: {error}") from None
        return out.read_text(encoding="utf-8")


def _smiles_from_structure(structure: dict[str, Any]) -> str:
    smiles = structure.get("canonical_smiles")
    if isinstance(smiles, str) and smiles.strip():
        return smiles.strip()
    molblock = structure.get("molblock_v3000")
    if isinstance(molblock, str) and molblock.strip():
        from rdkit import Chem

        molecule = Chem.MolFromMolBlock(molblock, sanitize=True)
        if molecule is None:
            raise ReviewError("invalid_payload", "molblock_v3000 cannot be parsed by RDKit")
        return Chem.MolToSmiles(molecule)
    raise ReviewError("invalid_payload", "structure has neither canonical_smiles nor molblock_v3000")


def render_request(request: object) -> dict[str, Any]:
    """Validate a ``RenderRequest`` and produce a ``RenderResult``."""
    if not isinstance(request, dict):
        raise ReviewError("invalid_payload", "RenderRequest must be an object")
    structure = request.get("structure")
    if not isinstance(structure, dict):
        raise ReviewError("invalid_payload", "RenderRequest.structure is required")
    width = request.get("width")
    height = request.get("height")
    for name, value in (("width", width), ("height", height)):
        if not isinstance(value, int) or isinstance(value, bool) or value < 32 or value > 4096:
            raise ReviewError("invalid_payload", f"RenderRequest.{name} must be an integer in 32..4096")
    alignment = request.get("alignment")
    if alignment is not None:
        raise ReviewError(
            "unsupported",
            "template alignment is delivered by W2-A (depiction); this service renders native depictions only",
        )
    depiction = structure.get("depiction")
    if not isinstance(depiction, dict):
        raise ReviewError("invalid_payload", "structure.depiction is required")
    smiles = _smiles_from_structure(structure)
    svg = render_svg_for_smiles(smiles, width=width, height=height)
    return {
        "svg": svg,
        "depiction": depiction,
        "alignment": "native",
        "matched_atoms": [],
    }
