"""Native depiction: draw the coordinates the document already has.

Two deliverables live here:

* :func:`render_native` — the ``POST /api/v2/chem/render`` workhorse. A structure
  with a usable 2D conformer is drawn **verbatim** (``basis="native"``, the
  document's ``coordinate_origin`` untouched). Only a structure whose molblock is
  degenerate/3D, or which has no molblock at all, gets generated coordinates and
  is labelled ``basis="generated"`` / ``coordinate_origin="generated"``.
* :func:`render_reaction_card` — a reaction figure composed per participant role:
  substrates+reagents on the left, products on the right, the arrow and the
  condition text in their **own** SVG groups so a condition string can never be
  mistaken for a molecule label.
"""

from __future__ import annotations

import html
from typing import Any, Sequence

from rdkit import Chem

from ..document.render import load_renderer
from .molblocks import DepictionError, mol_from_molblock, prepare_depiction

__all__ = [
    "DEFAULT_HEIGHT",
    "DEFAULT_WIDTH",
    "LEFT_ROLES",
    "REACTION_DEFAULT_HEIGHT",
    "REACTION_DEFAULT_WIDTH",
    "RIGHT_ROLES",
    "render_native",
    "render_reaction_card",
    "validate_dimensions",
]

DEFAULT_WIDTH = 320
DEFAULT_HEIGHT = 240
REACTION_DEFAULT_WIDTH = 900
REACTION_DEFAULT_HEIGHT = 320

LEFT_ROLES = ("substrate", "reagent", "catalyst", "additive", "other")
RIGHT_ROLES = ("product", "byproduct")

_MIN_DIMENSION = 32
_MAX_DIMENSION = 4096


def validate_dimensions(width: Any, height: Any) -> tuple[int, int]:
    for name, value in (("width", width), ("height", height)):
        if isinstance(value, bool) or not isinstance(value, int):
            raise DepictionError(f"RenderRequest.{name} must be an integer")
        if not (_MIN_DIMENSION <= value <= _MAX_DIMENSION):
            raise DepictionError(f"RenderRequest.{name} must be in {_MIN_DIMENSION}..{_MAX_DIMENSION}")
    return int(width), int(height)


def _renderer() -> Any:
    return load_renderer()


def _root_tag(width: int, height: int, attrs: dict[str, Any]) -> str:
    data = " ".join(
        f'data-{name}="{html.escape(str(value), quote=True)}"' for name, value in sorted(attrs.items())
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" '
        f'width="{width}px" height="{height}px" viewBox="0 0 {width} {height}" '
        f'preserveAspectRatio="xMidYMid meet" {data}>'
    )


def render_native(request: dict[str, Any]) -> dict[str, Any]:
    """Produce a ``RenderResult`` without touching the request's coordinates.

    ``alignment`` is ``"native"`` when the document's own 2D conformer was drawn
    and ``"generated"`` when coordinates had to be computed.
    """
    if not isinstance(request, dict):
        raise DepictionError("RenderRequest must be an object")
    width, height = validate_dimensions(request.get("width"), request.get("height"))
    structure = request.get("structure")
    if not isinstance(structure, dict):
        raise DepictionError("RenderRequest.structure is required")
    prepared = prepare_depiction(structure)
    mol: Chem.Mol = prepared["mol"]
    depiction = prepared["depiction"]
    source = prepared["source"]
    svg = _renderer().mol_svg(
        mol,
        width=width,
        height=height,
        kind="molecule",
        data_attrs={
            "chemex": "depiction",
            "basis": depiction["basis"],
            "coordinate-origin": prepared["coordinate_origin"],
        },
    )
    return {
        "svg": svg,
        "depiction": depiction,
        "alignment": "native" if source == "native" else "generated",
        "matched_atoms": [],
        "coordinate_origin": prepared["coordinate_origin"],
        "source": source,
    }


def _placeholder(label: str, width: int, height: int) -> str:
    text = html.escape(label or "structure unresolved")
    return (
        f'<rect x="0.5" y="0.5" width="{max(width - 1, 1)}" height="{max(height - 1, 1)}" '
        'fill="none" stroke="currentColor" stroke-dasharray="4 3" opacity="0.6"/>'
        f'<text x="{width / 2:.1f}" y="{height / 2:.1f}" text-anchor="middle" '
        f'dominant-baseline="middle" font-size="{max(10, min(14, height // 4))}" '
        f'fill="currentColor">{text}</text>'
    )


def _species_inner(participant: dict[str, Any], width: int, height: int) -> str:
    structure = participant.get("structure")
    if isinstance(structure, dict):
        try:
            prepared = prepare_depiction(structure)
        except DepictionError:
            prepared = None
        if prepared is not None:
            return _renderer().molecule_svg_inner(prepared["mol"], width, height)
    label = participant.get("label") or participant.get("role") or "structure unresolved"
    return _placeholder(str(label), width, height)


def _split_participants(
    participants: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    left: list[dict[str, Any]] = []
    right: list[dict[str, Any]] = []
    for participant in participants:
        if not isinstance(participant, dict):
            raise DepictionError("participants must be objects")
        role = participant.get("role")
        if role in LEFT_ROLES:
            left.append(participant)
        elif role in RIGHT_ROLES:
            right.append(participant)
        else:
            raise DepictionError(f"unknown participant role {role!r}")
    if not left or not right:
        raise DepictionError("a reaction card needs at least one substrate and one product")
    return left, right


def render_reaction_card(
    participants: Sequence[dict[str, Any]],
    *,
    conditions: Sequence[str] | None = None,
    width: int = REACTION_DEFAULT_WIDTH,
    height: int = REACTION_DEFAULT_HEIGHT,
    entry_label: str | None = None,
) -> dict[str, Any]:
    """Compose a reaction figure from participant roles.

    The SVG has three independent groups — ``data-part="structures"``,
    ``data-part="arrow"`` and ``data-part="conditions"`` — so condition text is
    never part of a molecule panel. ``conditions`` are plain strings already
    normalised by the caller (``"80 °C, 12 h"``), never chemistry guesses.
    """
    width, height = validate_dimensions(width, height)
    left, right = _split_participants(list(participants or []))
    lines = [str(line) for line in (conditions or []) if str(line).strip()]
    condition_band = int(round(height * 0.16)) if lines else 0
    body_top = condition_band
    body_height = max(40, height - condition_band)
    arrow_width = int(min(max(width * 0.14, 70), 150))
    side_width = max(60, (width - arrow_width) // 2)
    parts: list[str] = []

    def side_group(species: list[dict[str, Any]], x_offset: int, side: str) -> str:
        panel = max(1, side_width // len(species))
        chunks: list[str] = [f'<g data-part="structures" data-side="{side}">']
        cursor = x_offset
        for index, participant in enumerate(species):
            if index:
                plus_x = cursor + panel / 2
                chunks.append(
                    f'<text x="{plus_x:.1f}" y="{body_top + body_height / 2:.1f}" '
                    f'text-anchor="middle" dominant-baseline="middle" '
                    f'font-size="{max(12, panel // 6)}" fill="currentColor">+</text>'
                )
            inner = _species_inner(participant, panel, body_height)
            chunks.append(f'<g transform="translate({cursor:.3f},{body_top:.3f})">{inner}</g>')
            cursor += panel
        chunks.append("</g>")
        return "".join(chunks)

    parts.append(side_group(left, 0.0, "left"))
    parts.append(side_group(right, float(side_width + arrow_width), "right"))

    arrow_y = body_top + body_height / 2
    arrow_x0 = side_width + 12
    arrow_x1 = side_width + arrow_width - 16
    head = 12
    parts.append(
        '<g data-part="arrow">'
        f'<line x1="{arrow_x0}" y1="{arrow_y:.1f}" x2="{arrow_x1}" y2="{arrow_y:.1f}" '
        'stroke="currentColor" stroke-width="2"/>'
        f'<polygon points="{arrow_x1},{arrow_y:.1f} {arrow_x1 - head},{arrow_y - head * 0.6:.1f} '
        f'{arrow_x1 - head},{arrow_y + head * 0.6:.1f}" fill="currentColor"/>'
        "</g>"
    )

    if lines:
        font = max(11, min(18, condition_band // 2))
        rendered: list[str] = []
        for index, line in enumerate(lines):
            y = font * (index + 1) + condition_band * 0.08
            rendered.append(
                f'<text x="{width / 2:.1f}" y="{y:.1f}" text-anchor="middle" '
                f'font-size="{font}" fill="currentColor">{html.escape(line)}</text>'
            )
        parts.append('<g data-part="conditions">' + "".join(rendered) + "</g>")

    root_attrs: dict[str, Any] = {
        "chemex": "depiction",
        "kind": "reaction-card",
        "substrates": len(left),
        "products": len(right),
    }
    if entry_label:
        root_attrs["entry-label"] = entry_label
    svg = _root_tag(width, height, root_attrs) + "".join(parts) + "</svg>"
    svg = _renderer().sanitize_svg(svg)
    return {
        "svg": svg,
        "kind": "reaction-card",
        "role_order": [participant.get("role") for participant in [*left, *right]],
        "substrates": len(left),
        "products": len(right),
        "conditions": lines,
    }
