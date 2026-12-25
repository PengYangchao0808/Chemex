"""Local visual verification pipeline (Stage 2B).

Wires single-entry PDF crops (``crop_path``) + headless Ketcher side-by-side
comparison images (``compare_image``) + structured 4-item stereochemistry
review checklist to clear ``CHECK_STEREO`` explicitly as
``PASS`` / ``REPAIRED`` / ``UNRESOLVED`` (at most 2 repair rounds).
"""
from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any, Mapping, Sequence

from chemex.tools import render as render_mod
from chemex.tools import tool_cli
from chemex.tools.util import sha256_file

STEREO_CHECK_ITEMS = (
    "scaffold_rings",
    "substituent_positions",
    "double_bond_ez",
    "wedge_dash_stereo",
)
VISUAL_STATUSES = ("PASS", "REPAIRED", "UNRESOLVED")
MAX_VISUAL_REPAIR_ROUNDS = 2


def render_entry_crop(
    pdf_path: str | Path,
    page: int,
    bbox: Sequence[float] | None,
    out_path: str | Path,
    *,
    zoom: float = 2.5,
) -> dict[str, Any]:
    """Render one local PDF crop for a reaction entry or compound box."""
    import pymupdf

    pdf = Path(pdf_path).resolve()
    if not pdf.is_file():
        raise FileNotFoundError(f"PDF not found: {pdf}")
    doc = pymupdf.open(str(pdf))
    try:
        return tool_cli._render_one(doc, int(page), list(bbox) if bbox is not None else None, float(zoom), str(out_path))
    finally:
        doc.close()


def render_ketcher_compare_batch(
    items: Sequence[Mapping[str, Any]],
    *,
    ketcher_dir: str | Path | None = None,
    renderer: str = "ketcher",
) -> list[dict[str, Any]]:
    """Render side-by-side ``Original Crop | Ketcher Render`` images in one session."""
    rdir = render_mod._resolve_ketcher_dir(str(ketcher_dir) if ketcher_dir else None)
    results: list[dict[str, Any]] = []
    session = None
    try:
        for item in items:
            opts = {
                "smiles": item["smiles"],
                "out": str(item["out_path"]),
                "compare_crop": str(item["crop_path"]) if item.get("crop_path") else None,
                "label": item.get("label"),
                "renderer": item.get("renderer", renderer),
                "ketcher_dir": str(rdir),
                "rotate": item.get("rotate", 0.0),
                "flip_x": bool(item.get("flip_x", False)),
                "flip_y": bool(item.get("flip_y", False)),
                "align_template": item.get("align_template"),
            }
            cfg = render_mod._render_mol_config(opts)
            if cfg["renderer"] == "ketcher":
                if session is None:
                    session = render_mod._KetcherSession(cfg["ketcher_dir"])
                    session.start()
                png = session.render(cfg["molblock"])
            else:
                png = render_mod._rdkit_png(cfg["mol"])
            fin = render_mod._finish_render(cfg, png)
            results.append({
                "id": item.get("id") or str(uuid.uuid4())[:8],
                "ok": True,
                "compare_image": fin["out_path"],
                "compare_renderer": cfg["renderer"],
                "width": fin["width"],
                "height": fin["height"],
                "sha256": fin["sha256"],
                "canonical_smiles": fin["canonical_smiles"],
            })
    finally:
        if session is not None:
            session.close()
    return results


def build_stereo_checklist(
    *,
    crop_path: str | Path,
    compare_image: str | Path,
    smiles: str,
    compare_renderer: str = "ketcher",
) -> dict[str, Any]:
    """Create a pending 4-item VLM visual stereochemistry checklist."""
    return {
        "schema": "chemex.visual-stereo-checklist.v1",
        "crop_path": str(Path(crop_path).resolve()),
        "compare_image": str(Path(compare_image).resolve()),
        "compare_renderer": compare_renderer,
        "candidate_smiles": smiles,
        "max_repair_rounds": MAX_VISUAL_REPAIR_ROUNDS,
        "required_checks": list(STEREO_CHECK_ITEMS),
        "checks": {k: None for k in STEREO_CHECK_ITEMS},
        "visual_status": "PENDING",
        "repair_rounds": 0,
    }


def record_visual_review(
    *,
    crop_path: str | Path,
    compare_image: str | Path,
    checks: Mapping[str, bool],
    status: str,
    repair_rounds: int = 0,
    compare_renderer: str = "ketcher",
    note: str | None = None,
    unresolved_reason: str | None = None,
) -> dict[str, Any]:
    """Validate and freeze a structured visual review decision to clear CHECK_STEREO."""
    st = str(status or "").strip().upper()
    if st not in VISUAL_STATUSES:
        raise ValueError(f"visual review status must be one of {VISUAL_STATUSES}, got {status!r}")
    rr = int(repair_rounds)
    if rr < 0 or rr > MAX_VISUAL_REPAIR_ROUNDS:
        raise ValueError(f"repair_rounds must be in 0..{MAX_VISUAL_REPAIR_ROUNDS}, got {rr}")
    missing = [k for k in STEREO_CHECK_ITEMS if k not in checks or not isinstance(checks[k], bool)]
    if missing:
        raise ValueError(f"missing boolean visual check items: {missing}")
    all_ok = all(bool(checks[k]) for k in STEREO_CHECK_ITEMS)
    if st in ("PASS", "REPAIRED") and not all_ok:
        raise ValueError(f"status {st} requires all 4 checklist items to be True")
    if st == "REPAIRED" and rr < 1:
        raise ValueError("status REPAIRED requires repair_rounds >= 1")
    if st == "UNRESOLVED" and not (unresolved_reason or note):
        raise ValueError("status UNRESOLVED requires an explicit unresolved_reason or note")

    cp = Path(crop_path).resolve()
    ci = Path(compare_image).resolve()
    return {
        "schema": "chemex.visual-stereo-review.v1",
        "status": st,
        "checks": {k: bool(checks[k]) for k in STEREO_CHECK_ITEMS},
        "all_passed": all_ok,
        "repair_rounds": rr,
        "crop_path": str(cp),
        "crop_sha256": sha256_file(cp) if cp.is_file() else None,
        "compare_image": str(ci),
        "compare_sha256": sha256_file(ci) if ci.is_file() else None,
        "compare_renderer": compare_renderer,
        "clears_check_stereo": True,
        "unresolved_reason": unresolved_reason,
        "note": note,
    }
