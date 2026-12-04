"""render -- deterministic, theme-neutral SVG for molecules and reactions.

SVG generation uses RDKit 2D coordinates and RDKit's SVG writer, with:

* a `viewBox` on every root element and stable width/height for the same input,
* no white background rectangle (`clearBackground = False`),
* black strokes/labels rewritten to `currentColor`, so the Web UI can theme it,
* atom-map numbers drawn as atom notes; unmapped atoms in a reaction are flagged
  with a "?" note and a pale highlight,
* a strict sanitiser (no script/foreignObject/iframes, no event handlers, no
  href) and an XML well-formedness check before anything is written.

There is deliberately no `svg-to-png` subcommand: PIL cannot rasterise SVG and
this tool will not pretend that it can.

CLI:
    python render.py molecule --smiles "CCO" -o out.svg --json
    python render.py reaction --reaction-smiles "CC(=O)O.OCC>>CC(=O)OCC" -o rxn.svg --json
"""

from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from typing import Any

from rdkit import Chem, RDLogger, rdBase
from rdkit.Chem import AllChem
from rdkit.Chem.Draw import rdMolDraw2D

from _common import ChemDataError, cache_get_or_compute, main, parse_argv, write_bytes

RDLogger.DisableLog("rdApp.*")

TOOL = "render"

SUBCOMMANDS = ("molecule", "reaction")

# The deterministic SVG cache is only valid for one renderer implementation.  A new
# RDKit version, or a change to the drawing code below, must bump this string.
RENDER_VERSION = f"render-v1+rdkit:{rdBase.rdkitVersion}"

_MISSING_CRITICAL = re.compile(r"<\s*(script|foreignObject|iframe|object|embed)\b", re.IGNORECASE)
_XML_DECL = re.compile(r"<\?xml[^>]*\?>\s*")
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
_EVENT_HANDLER = re.compile(r"\son[a-zA-Z]+\s*=\s*(\"[^\"]*\"|'[^']*')")
_HREF = re.compile(r"\s(?:xlink:)?href\s*=\s*(\"[^\"]*\"|'[^']*')")
_HEADER = "<!-- END OF HEADER -->"

DEFAULT_MOLECULE_W = 320
DEFAULT_MOLECULE_H = 240
DEFAULT_REACTION_W = 900
DEFAULT_REACTION_H = 320


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------
def _mol(smiles: str, *, what: str = "SMILES") -> Chem.Mol:
    text = (smiles or "").strip()
    if not text:
        raise ChemDataError("invalid_smiles", f"empty {what}", hint="pass a non-empty SMILES")
    try:
        mol = Chem.MolFromSmiles(text)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit raised while parsing {what} {text!r}: {exc}",
            hint="check valence, ring closures and element symbols",
        ) from exc
    if mol is None or mol.GetNumAtoms() == 0:
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse {what} {text!r}",
            hint="check valence, ring closures and element symbols",
        )
    return mol


def _reaction(reaction_smiles: str) -> Any:
    text = (reaction_smiles or "").strip()
    if not text:
        raise ChemDataError(
            "invalid_smiles",
            "empty reaction SMILES",
            hint="expected 'reactants>>products' or 'reactants>agents>products'",
        )
    if text.count(">") != 2:
        raise ChemDataError(
            "invalid_smiles",
            f"reaction SMILES must contain exactly two '>' separators: {text!r}",
            hint="formats: 'reactants>>products' or 'reactants>agents>products'",
        )
    from rdkit.Chem import rdChemReactions  # noqa: PLC0415

    try:
        rxn = rdChemReactions.ReactionFromSmarts(text, useSmiles=True)
    except Exception as exc:  # noqa: BLE001
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse reaction SMILES {text!r}: {exc}",
            hint="each side is a dot-separated list of valid SMILES",
        ) from exc
    if rxn is None:
        raise ChemDataError(
            "invalid_smiles",
            f"RDKit cannot parse reaction SMILES {text!r}",
            hint="each side is a dot-separated list of valid SMILES",
        )
    return rxn


def _validate_dimensions(width: int, height: int) -> tuple[int, int]:
    if not isinstance(width, int) or not isinstance(height, int):
        raise ChemDataError("missing_input", "width/height must be integers", hint="e.g. --w 320 --h 240")
    if not (32 <= width <= 4000) or not (32 <= height <= 4000):
        raise ChemDataError(
            "missing_input",
            f"width/height out of range: {width}x{height}",
            hint="use integers between 32 and 4000",
        )
    return width, height


def _inner_svg(svg_text: str) -> str:
    """Return the drawing content of an RDKit SVG document."""
    body = _XML_DECL.sub("", svg_text)
    body = _COMMENT.sub("", body)
    start = body.find("<svg")
    if start < 0:
        raise ChemDataError("internal_error", "RDKit SVG output has no <svg> root")
    open_tag_end = body.find(">", start)
    if open_tag_end < 0:
        raise ChemDataError("internal_error", "RDKit SVG output has an unterminated <svg> tag")
    close_tag_start = body.rfind("</svg>")
    if close_tag_start < 0:
        raise ChemDataError("internal_error", "RDKit SVG output has no closing </svg>")
    return body[open_tag_end + 1 : close_tag_start].strip()


def _draw_molecule_svg(
    mol: Chem.Mol,
    width: int,
    height: int,
    *,
    atom_notes: dict[int, str] | None = None,
    highlight_atoms: list[int] | None = None,
    highlight_colours: dict[int, tuple[float, float, float]] | None = None,
) -> str:
    working = Chem.Mol(mol)
    if working.GetNumConformers() == 0:
        AllChem.Compute2DCoords(working)
    prepared = rdMolDraw2D.PrepareMolForDrawing(working)
    if atom_notes:
        for atom_index, note in atom_notes.items():
            if 0 <= atom_index < prepared.GetNumAtoms():
                prepared.GetAtomWithIdx(atom_index).SetProp("atomNote", note)
    drawer = rdMolDraw2D.MolDraw2DSVG(width, height)
    options = drawer.drawOptions()
    options.useBWAtomPalette()
    options.clearBackground = False
    drawer.DrawMolecule(
        prepared,
        highlightAtoms=list(highlight_atoms or []),
        highlightAtomColors=highlight_colours or {},
    )
    drawer.FinishDrawing()
    return drawer.GetDrawingText()


def _themed(inner: str) -> str:
    """Make the drawing inherit the surrounding theme."""
    return inner.replace("#000000", "currentColor")


def _root_tag(width: int, height: int, data_attrs: dict[str, str]) -> str:
    attrs = " ".join(
        f'data-{name}="{html.escape(str(value), quote=True)}"' for name, value in sorted(data_attrs.items())
    )
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" version="1.1" '
        f'width="{width}px" height="{height}px" viewBox="0 0 {width} {height}" '
        f'preserveAspectRatio="xMidYMid meet" {attrs}>'
    )


def sanitize_svg(text: str) -> str:
    """Reject active content, strip event handlers, guarantee valid XML."""
    if _MISSING_CRITICAL.search(text):
        raise ChemDataError(
            "internal_error",
            "generated SVG contains an active-content element and was rejected",
            hint="report this as a bug; the renderer never emits script/foreignObject",
        )
    cleaned = _XML_DECL.sub("", text)
    cleaned = _COMMENT.sub("", cleaned)
    cleaned = _EVENT_HANDLER.sub("", cleaned)
    cleaned = _HREF.sub("", cleaned)
    try:
        ET.fromstring(cleaned)
    except ET.ParseError as exc:
        raise ChemDataError(
            "internal_error",
            f"generated SVG is not well-formed XML: {exc}",
            hint="report this as a bug",
        ) from exc
    return cleaned


def _write_svg(path: str, text: str, extra: dict[str, Any]) -> dict[str, Any]:
    info = write_bytes(path, text.encode("utf-8"))
    data = {
        "path": info["path"],
        "bytes": info["bytes"],
        "sha256": info["sha256"],
    }
    data.update(extra)
    return data


# ---------------------------------------------------------------------------
# Public Mol -> SVG helpers (W2-A)
#
# ``render_molecule`` takes a SMILES string, which forces a fresh SMILES parse.
# The v0.2.0 depiction layer already holds an RDKit ``Mol`` (often carrying the
# document's own 2D coordinates) and must not re-parse it through SMILES, so the
# drawing core is exposed here as two thin, additive wrappers. Existing V1
# behaviour above is untouched.
# ---------------------------------------------------------------------------
def molecule_svg_inner(
    mol: Chem.Mol,
    width: int,
    height: int,
    *,
    atom_notes: dict[int, str] | None = None,
    highlight_atoms: list[int] | None = None,
) -> str:
    """Themed drawing content *without* the ``<svg>`` root element.

    Existing conformer coordinates are used as-is; coordinates are generated
    only when the molecule has no conformer at all (same rule as
    ``_draw_molecule_svg``). Used to compose reaction cards from panels.
    """
    width, height = _validate_dimensions(int(width), int(height))
    inner = _draw_molecule_svg(
        mol,
        width,
        height,
        atom_notes=atom_notes,
        highlight_atoms=highlight_atoms,
    )
    return _themed(_inner_svg(inner))


def mol_svg(
    mol: Chem.Mol,
    *,
    width: int = DEFAULT_MOLECULE_W,
    height: int = DEFAULT_MOLECULE_H,
    kind: str = "molecule",
    data_attrs: dict[str, Any] | None = None,
    atom_notes: dict[int, str] | None = None,
    highlight_atoms: list[int] | None = None,
) -> str:
    """Complete, sanitised, theme-neutral SVG document for an RDKit ``Mol``."""
    width, height = _validate_dimensions(int(width), int(height))
    inner = molecule_svg_inner(
        mol, width, height, atom_notes=atom_notes, highlight_atoms=highlight_atoms
    )
    attrs: dict[str, Any] = {"tool": "chemdata-render", "kind": kind}
    attrs.update(data_attrs or {})
    return sanitize_svg(_root_tag(width, height, attrs) + inner + "</svg>")


# ---------------------------------------------------------------------------
# molecule
# ---------------------------------------------------------------------------
def _parse_highlight(text: str | None) -> list[int]:
    if not text:
        return []
    parts = [part for part in re.split(r"[,\s]+", text.strip()) if part]
    indices: list[int] = []
    for part in parts:
        try:
            index = int(part)
        except ValueError as exc:
            raise ChemDataError(
                "missing_input",
                f"--highlight values must be integer atom indices, got {part!r}",
                hint="example: --highlight 1,2,3",
            ) from exc
        if index < 0:
            raise ChemDataError(
                "missing_input",
                "--highlight atom indices are 0-based and must be non-negative",
                hint="example: --highlight 0,1,2",
            )
        indices.append(index)
    return sorted(set(indices))


def _build_molecule_document(
    mol: Chem.Mol,
    smiles: str,
    width: int,
    height: int,
    highlight_atoms: list[int],
) -> str:
    """Full sanitised SVG document for ``(smiles, width, height, highlight)``."""
    inner = _themed(
        _inner_svg(_draw_molecule_svg(mol, width, height, highlight_atoms=highlight_atoms or None))
    )
    attrs = {
        "tool": "chemdata-render",
        "kind": "molecule",
        "smiles": smiles,
        "highlight": ",".join(str(index) for index in highlight_atoms),
        "atom-count": str(mol.GetNumAtoms()),
    }
    return sanitize_svg(_root_tag(width, height, attrs) + inner + "</svg>")


def render_molecule(
    smiles: str,
    out_path: str,
    *,
    width: int = DEFAULT_MOLECULE_W,
    height: int = DEFAULT_MOLECULE_H,
    highlight: list[int] | None = None,
) -> dict[str, Any]:
    width, height = _validate_dimensions(int(width), int(height))
    mol = _mol(smiles)
    highlight_atoms = sorted(set(highlight or []))
    for index in highlight_atoms:
        if index >= mol.GetNumAtoms():
            raise ChemDataError(
                "missing_input",
                f"highlight atom index {index} is out of range for a {mol.GetNumAtoms()}-atom molecule",
                hint=f"valid indices are 0..{mol.GetNumAtoms() - 1}",
            )
    # v0.1.6: RDKit 2D coordinate generation + SVG serialisation is the expensive part of
    # this tool and is a pure function of the inputs below, so the document is cached.
    svg, _cache_hit = cache_get_or_compute(
        "render.molecule",
        RENDER_VERSION,
        {"smiles": smiles, "width": width, "height": height, "highlight": highlight_atoms},
        lambda: _build_molecule_document(mol, smiles, width, height, highlight_atoms),
    )
    data = _write_svg(
        out_path,
        svg,
        {
            "kind": "molecule",
            "smiles": smiles,
            "width": width,
            "height": height,
            "viewBox": f"0 0 {width} {height}",
            "highlightAtoms": highlight_atoms,
            "atomCount": mol.GetNumAtoms(),
            "sanitized": True,
        },
    )
    return data


# ---------------------------------------------------------------------------
# reaction
# ---------------------------------------------------------------------------
def _atom_notes_for_template(
    mol: Chem.Mol,
) -> tuple[dict[int, str], list[int], dict[int, tuple[float, float, float]], int, int]:
    notes: dict[int, str] = {}
    unmapped: list[int] = []
    colours: dict[int, tuple[float, float, float]] = {}
    mapped_count = 0
    for atom in mol.GetAtoms():
        map_number = atom.GetAtomMapNum()
        if map_number > 0:
            notes[atom.GetIdx()] = str(map_number)
            mapped_count += 1
        else:
            notes[atom.GetIdx()] = "?"
            unmapped.append(atom.GetIdx())
            colours[atom.GetIdx()] = (1.0, 0.82, 0.82)
    return notes, unmapped, colours, mapped_count, len(unmapped)


def _build_reaction_payload(
    rxn: Any,
    reaction_smiles: str,
    width: int,
    height: int,
) -> dict[str, Any]:
    """Build the reaction SVG document and its metadata (pure function of its inputs)."""
    reactants = [rxn.GetReactantTemplate(i) for i in range(rxn.GetNumReactantTemplates())]
    agents = [rxn.GetAgentTemplate(i) for i in range(rxn.GetNumAgentTemplates())]
    products = [rxn.GetProductTemplate(i) for i in range(rxn.GetNumProductTemplates())]
    if not reactants or not products:
        raise ChemDataError(
            "missing_input",
            "a reaction drawing needs at least one reactant and one product",
            hint="pass e.g. 'CC(=O)O.OCC>>CC(=O)OCC'",
        )
    arrow_width = int(min(max(width * 0.12, 90), 150))
    species_count = len(reactants) + len(products)
    panel_width = max(60, int((width - arrow_width) / species_count))
    arrow_y = height * 0.5
    font_size = max(14, int(height * 0.08))
    parts: list[str] = []
    total_mapped = 0
    total_unmapped = 0
    drawn_reactants = 0

    def draw_template(
        mol: Chem.Mol,
        x: float,
        panel_w: int,
        panel_h: int,
    ) -> None:
        nonlocal total_mapped, total_unmapped
        notes, unmapped, colours, mapped_count, unmapped_count = _atom_notes_for_template(mol)
        total_mapped += mapped_count
        total_unmapped += unmapped_count
        inner = _themed(
            _inner_svg(
                _draw_molecule_svg(
                    mol,
                    panel_w,
                    panel_h,
                    atom_notes=notes,
                    highlight_atoms=unmapped or None,
                    highlight_colours=colours or None,
                )
            )
        )
        parts.append(f'<g transform="translate({x:.1f},0)">{inner}</g>')

    for index, template in enumerate(reactants):
        draw_template(template, index * panel_width, panel_width, height)
        drawn_reactants += 1
        if index < len(reactants) - 1:
            center = (index + 1) * panel_width
            parts.append(_plus_glyph(center, arrow_y + font_size * 0.35, font_size))
    product_start = len(reactants) * panel_width + arrow_width
    for index, template in enumerate(products):
        draw_template(template, product_start + index * panel_width, panel_width, height)
        if index < len(products) - 1:
            center = product_start + (index + 1) * panel_width
            parts.append(_plus_glyph(center, arrow_y + font_size * 0.35, font_size))
    arrow_start = len(reactants) * panel_width + 8
    arrow_end = len(reactants) * panel_width + arrow_width - 8
    parts.append(
        f'<line x1="{arrow_start:.1f}" y1="{arrow_y:.1f}" x2="{arrow_end - 10:.1f}" '
        f'y2="{arrow_y:.1f}" stroke="currentColor" stroke-width="{max(2.0, height * 0.007):.2f}" />'
    )
    head = max(8.0, height * 0.03)
    parts.append(
        f'<polygon points="{arrow_end:.1f},{arrow_y:.1f} {arrow_end - head * 1.6:.1f},'
        f'{arrow_y - head:.1f} {arrow_end - head * 1.6:.1f},{arrow_y + head:.1f}" fill="currentColor" />'
    )
    if agents:
        agent_height = int(height * 0.28)
        agent_width = max(40, int(arrow_width / len(agents)))
        for index, template in enumerate(agents):
            notes, unmapped, colours, mapped_count, unmapped_count = _atom_notes_for_template(template)
            total_mapped += mapped_count
            total_unmapped += unmapped_count
            inner = _themed(
                _inner_svg(
                    _draw_molecule_svg(
                        template,
                        agent_width,
                        agent_height,
                        atom_notes=notes,
                        highlight_atoms=unmapped or None,
                        highlight_colours=colours or None,
                    )
                )
            )
            x = len(reactants) * panel_width + index * agent_width
            parts.append(
                f'<g transform="translate({x:.1f},{max(0, int(height * 0.02))})">{inner}</g>'
            )
    attrs = {
        "tool": "chemdata-render",
        "kind": "reaction",
        "reaction-smiles": reaction_smiles,
        "mapped-atoms": str(total_mapped),
        "unmapped-atoms": str(total_unmapped),
        "species-count": str(species_count + len(agents)),
    }
    svg = _root_tag(width, height, attrs) + "".join(parts) + "</svg>"
    svg = sanitize_svg(svg)
    warnings: list[str] = []
    if total_mapped == 0:
        warnings.append("reaction_has_no_atom_map_numbers")
    if total_unmapped:
        warnings.append("unmapped_atoms_flagged_with_question_mark")
    return {
        "svg": svg,
        "counts": {
            "reactants": len(reactants),
            "agents": len(agents),
            "products": len(products),
        },
        "mappedAtoms": total_mapped,
        "unmappedAtoms": total_unmapped,
        "warnings": warnings,
    }


def render_reaction(
    reaction_smiles: str,
    out_path: str,
    *,
    width: int = DEFAULT_REACTION_W,
    height: int = DEFAULT_REACTION_H,
) -> dict[str, Any]:
    width, height = _validate_dimensions(int(width), int(height))
    rxn = _reaction(reaction_smiles)
    reactants = [rxn.GetReactantTemplate(i) for i in range(rxn.GetNumReactantTemplates())]
    products = [rxn.GetProductTemplate(i) for i in range(rxn.GetNumProductTemplates())]
    if not reactants or not products:
        raise ChemDataError(
            "missing_input",
            "a reaction drawing needs at least one reactant and one product",
            hint="pass e.g. 'CC(=O)O.OCC>>CC(=O)OCC'",
        )
    # v0.1.6: deterministic SVG cache keyed on the reaction text and the canvas size.
    payload, _cache_hit = cache_get_or_compute(
        "render.reaction",
        RENDER_VERSION,
        {"reactionSmiles": reaction_smiles, "width": width, "height": height},
        lambda: _build_reaction_payload(rxn, reaction_smiles, width, height),
    )
    return _write_svg(
        out_path,
        payload["svg"],
        {
            "kind": "reaction",
            "reactionSmiles": reaction_smiles,
            "width": width,
            "height": height,
            "viewBox": f"0 0 {width} {height}",
            "counts": payload["counts"],
            "mappedAtoms": payload["mappedAtoms"],
            "unmappedAtoms": payload["unmappedAtoms"],
            "sanitized": True,
            "warnings": payload["warnings"],
        },
    )


def _plus_glyph(x: float, y: float, font_size: int) -> str:
    return (
        f'<text x="{x:.1f}" y="{y:.1f}" font-size="{font_size}" fill="currentColor" '
        f'text-anchor="middle" font-family="sans-serif">+</text>'
    )


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
_VALUE_FLAGS = ("--smiles", "--reaction-smiles", "--out", "--w", "--h", "--highlight")


def _int_option(options: dict[str, Any], name: str, default: int) -> int:
    value = options.get(name)
    if value is None:
        return default
    try:
        return int(value)
    except (TypeError, ValueError) as exc:
        raise ChemDataError(
            "missing_input",
            f"{name} must be an integer, got {value!r}",
            hint=f"example: {name} {default}",
        ) from exc


def _out_option(options: dict[str, Any]) -> str:
    value = options.get("--out")
    if not value:
        raise ChemDataError(
            "missing_input",
            "missing output path",
            hint="pass -o out.svg (or --out out.svg)",
        )
    return str(value)


def _handle_molecule(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    smiles = options.get("--smiles") or (" ".join(positionals) if positionals else None)
    if not smiles:
        raise ChemDataError("missing_input", "missing SMILES", hint='example: molecule --smiles "CCO" -o out.svg')
    return render_molecule(
        smiles,
        _out_option(options),
        width=_int_option(options, "--w", DEFAULT_MOLECULE_W),
        height=_int_option(options, "--h", DEFAULT_MOLECULE_H),
        highlight=_parse_highlight(options.get("--highlight")),
    )


def _handle_reaction(positionals: list[str], options: dict[str, Any]) -> dict[str, Any]:
    reaction_smiles = options.get("--reaction-smiles") or (
        " ".join(positionals) if positionals else None
    )
    if not reaction_smiles:
        raise ChemDataError(
            "missing_input",
            "missing reaction SMILES",
            hint='example: reaction --reaction-smiles "CC(=O)O.OCC>>CC(=O)OCC" -o rxn.svg',
        )
    return render_reaction(
        reaction_smiles,
        _out_option(options),
        width=_int_option(options, "--w", DEFAULT_REACTION_W),
        height=_int_option(options, "--h", DEFAULT_REACTION_H),
    )


_HANDLERS = {"molecule": _handle_molecule, "reaction": _handle_reaction}

_SHORT_FLAGS = {"-o": "--out", "-w": "--w", "-h": "--h"}


def dispatch(argv: list[str]) -> tuple[str, dict[str, Any]]:
    positionals, options = parse_argv(
        argv,
        value_flags=_VALUE_FLAGS,
        bool_flags={"--json"},
        short_flags=_SHORT_FLAGS,
    )
    if not positionals:
        raise ChemDataError(
            "missing_input",
            "missing render subcommand",
            hint="subcommands: " + ", ".join(SUBCOMMANDS),
        )
    command = positionals[0].lower()
    if command not in _HANDLERS:
        raise ChemDataError(
            "missing_input",
            f"unknown render subcommand {command!r}",
            hint="subcommands: " + ", ".join(SUBCOMMANDS) + " (svg-to-png is intentionally not provided)",
        )
    return command, _HANDLERS[command](positionals[1:], options)


def main_cli(argv: list[str] | None = None) -> int:
    return main(TOOL, dispatch, argv)


if __name__ == "__main__":
    raise SystemExit(main_cli())
