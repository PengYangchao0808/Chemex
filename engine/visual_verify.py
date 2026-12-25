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
STEREO_SCOPES = ("absolute", "relative")
VISUAL_STATUSES = ("PASS", "REPAIRED", "UNRESOLVED")
MAX_VISUAL_REPAIR_ROUNDS = 2


def _mirror_smiles(smiles: str) -> str | None:
    """Invert all tetrahedral chiral centers to produce the enantiomer SMILES."""
    from rdkit import Chem

    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    for a in mol.GetAtoms():
        ct = a.GetChiralTag()
        if ct == Chem.ChiralType.CHI_TETRAHEDRAL_CW:
            a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CCW)
        elif ct == Chem.ChiralType.CHI_TETRAHEDRAL_CCW:
            a.SetChiralTag(Chem.ChiralType.CHI_TETRAHEDRAL_CW)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)


def stereo_matches(cand_smiles: str, ref_smiles: str, stereo_scope: str) -> dict[str, Any]:
    """Compare candidate vs reference SMILES honoring ``absolute`` vs ``relative`` scope.

    - ``absolute``: exact full InChIKey match required (enantiopure).
    - ``relative``: full InChIKey matches either ``ref`` or its mirror enantiomer
      (racemic ``±``); diastereomers and 2D mismatches are strictly rejected.
    """
    from rdkit import Chem
    from rdkit.Chem.inchi import MolToInchiKey

    scope = str(stereo_scope or "").strip().lower()
    if scope not in STEREO_SCOPES:
        raise ValueError(f"stereo_scope must be one of {STEREO_SCOPES}, got {stereo_scope!r}")
    mc = Chem.MolFromSmiles(cand_smiles)
    mr = Chem.MolFromSmiles(ref_smiles)
    if mc is None or mr is None:
        return {"matched": False, "reason": "invalid_smiles", "stereo_scope": scope}
    ik_c = MolToInchiKey(mc)
    ik_r = MolToInchiKey(mr)
    if ik_c == ik_r:
        return {"matched": True, "relation": "exact", "stereo_scope": scope, "ik_cand": ik_c, "ik_ref": ik_r}
    if ik_c[:14] != ik_r[:14]:
        return {"matched": False, "relation": "connectivity_mismatch", "stereo_scope": scope, "ik_cand": ik_c, "ik_ref": ik_r}
    mir = _mirror_smiles(ref_smiles)
    ik_m = MolToInchiKey(Chem.MolFromSmiles(mir)) if mir else None
    is_enantiomer = bool(ik_m and ik_c == ik_m)
    if is_enantiomer and scope == "relative":
        return {"matched": True, "relation": "enantiomer_allowed_relative", "stereo_scope": scope, "ik_cand": ik_c, "ik_ref": ik_r}
    return {
        "matched": False,
        "relation": "enantiomer_rejected_absolute" if is_enantiomer else "diastereomer_mismatch",
        "stereo_scope": scope,
        "ik_cand": ik_c,
        "ik_ref": ik_r,
    }


def assert_scaffold_verified(scaffold_review: Mapping[str, Any]) -> None:
    """Group C hard gate: refuse R-group expansion unless scaffold passed Ketcher review."""
    if not isinstance(scaffold_review, Mapping):
        raise ValueError("Group C requires a verified scaffold visual review record")
    st = str(scaffold_review.get("status") or "").upper()
    if st not in ("PASS", "REPAIRED"):
        raise ValueError(f"Group C scaffold not verified (status={st!r}); must be PASS or REPAIRED before R-group expansion")
    if scaffold_review.get("compare_renderer") != "ketcher":
        raise ValueError("Group C scaffold must be visually verified with compare_renderer='ketcher'")
    if not scaffold_review.get("all_passed"):
        raise ValueError("Group C scaffold visual review must have all 4 stereo checklist items passed")
    if str(scaffold_review.get("stereo_scope") or "").lower() not in STEREO_SCOPES:
        raise ValueError("Group C scaffold visual review must declare stereo_scope ('absolute' or 'relative')")


def expand_group_c_table(
    scaffold_smiles: str,
    scaffold_review: Mapping[str, Any],
    rows: Sequence[Mapping[str, Any]],
    *,
    extra_abbrevs: Mapping[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Expand a Group C R-group table ONLY after scaffold passes Ketcher visual gate.

    Uses ``chemex.tools.tool_cli`` directly (no dependency on ``chemex.benchmarks``)
    to keep the mainline free of the experimental MolJSON module.
    """
    import re
    from rdkit import Chem
    from rdkit.Chem import rdMolDescriptors
    from rdkit.Chem.inchi import MolToInchiKey

    assert_scaffold_verified(scaffold_review)
    common_abbrevs: dict[str, str] = {
        "Ph": "*c1ccccc1", "Bn": "*Cc1ccccc1", "Bz": "*C(=O)c1ccccc1",
        "Ac": "*C(=O)C", "Piv": "*C(=O)C(C)(C)C", "Boc": "*C(=O)OC(C)(C)C",
        "Cbz": "*C(=O)OCc1ccccc1", "Ts": "*S(=O)(=O)c1ccc(C)cc1",
        "Ms": "*S(=O)(=O)C", "Tf": "*S(=O)(=O)C(F)(F)F",
        "OTf": "*OS(=O)(=O)C(F)(F)F", "OMs": "*OS(=O)(=O)C", "OTs": "*OS(=O)(=O)c1ccc(C)cc1",
        "TBS": "*[Si](C)(C)C(C)(C)C", "TMS": "*[Si](C)(C)C",
        "TIPS": "*[Si](C(C)C)(C(C)C)C(C)C", "TBDPS": "*[Si](c1ccccc1)(c1ccccc1)C(C)(C)C",
        "OMe": "*OC", "OEt": "*OCC", "OAc": "*OC(=O)C", "OBn": "*OCc1ccccc1",
        "Me": "*C", "Et": "*CC", "iPr": "*C(C)C", "nBu": "*CCCC", "tBu": "*C(C)(C)C",
        "CF3": "*C(F)(F)F", "CN": "*C#N", "NO2": "*[N+](=O)[O-]",
        "CO2Me": "*C(=O)OC", "CO2Et": "*C(=O)OCC", "CO2tBu": "*C(=O)OC(C)(C)C",
        "Bpin": "*B1OC(C)(C)C(C)(C)O1", "NMe2": "*N(C)C", "SMe": "*SC",
        "SO2Ph": "*S(=O)(=O)c1ccccc1",
    }
    if extra_abbrevs:
        common_abbrevs.update(extra_abbrevs)
    norm_scaf = re.sub(r"\[(\d+)\*\]", r"[*:\1]", str(scaffold_smiles or "").strip())
    if not norm_scaf:
        raise ValueError("Empty scaffold_smiles for Group C")

    out: list[dict[str, Any]] = []
    for row in rows:
        r_raw = row.get("r_groups") or {}
        specs: list[str] = []
        for k, v in r_raw.items():
            ks = str(k).strip()
            if re.fullmatch(r"[Rr](\d+)", ks):
                ks = ks[1:]
            vs = str(v).strip()
            specs.append(f"{ks}={common_abbrevs.get(vs, vs)}")
        mol, _ = tool_cli._expand_abbrev(norm_scaf, tool_cli._abbrev_defs(specs))
        if any(a.GetAtomicNum() == 0 for a in mol.GetAtoms()):
            raise ValueError(f"Unresolved dummy atom remains after expansion for {row.get('label') or row.get('id')}")
        Chem.SanitizeMol(mol)
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        can = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
        ik = MolToInchiKey(mol)
        formula = rdMolDescriptors.CalcMolFormula(mol)
        out.append({
            "id": row.get("id"),
            "label": row.get("label"),
            "smiles": can,
            "inchikey": ik,
            "formula": formula,
            "scaffold_smiles": scaffold_smiles,
            "r_groups": dict(r_raw),
            "stereo_scope": scaffold_review["stereo_scope"],
            "inherited_scaffold_status": scaffold_review["status"],
            "inherited_compare_image": scaffold_review.get("compare_image"),
        })
    return out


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
    stereo_scope: str = "relative",
    compare_renderer: str = "ketcher",
) -> dict[str, Any]:
    """Create a pending 4-item VLM visual stereochemistry checklist."""
    scope = str(stereo_scope or "").strip().lower()
    if scope not in STEREO_SCOPES:
        raise ValueError(f"stereo_scope must be one of {STEREO_SCOPES}, got {stereo_scope!r}")
    return {
        "schema": "chemex.visual-stereo-checklist.v1",
        "stereo_scope": scope,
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
    stereo_scope: str = "relative",
    repair_rounds: int = 0,
    compare_renderer: str = "ketcher",
    note: str | None = None,
    unresolved_reason: str | None = None,
) -> dict[str, Any]:
    """Validate and freeze a structured visual review decision to clear CHECK_STEREO."""
    scope = str(stereo_scope or "").strip().lower()
    if scope not in STEREO_SCOPES:
        raise ValueError(f"stereo_scope must be one of {STEREO_SCOPES}, got {stereo_scope!r}")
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
        "stereo_scope": scope,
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
