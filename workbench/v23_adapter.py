"""Project the isolated v2.3 review store onto the original Figure-3 workbench API.

Zero writes ever touch ``data/reactions/chemex.sqlite3`` or legacy
``blind_review_all10/answers.json``.  All human edits, confirmations, flags,
and structured error-set diffs persist exclusively to
``<v23_dir>/v23_human_verdicts.json``.
"""
from __future__ import annotations

import base64
import copy
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

from chemex import paths
from chemex.tools import validate
from chemex.tools.util import now_iso, sha256_json
from chemex.workbench import compound_registry as creg
from chemex.workbench.compound_identity import fill_stereo, has_structure_conflict
from chemex.workbench import condition_parser as cparse
from chemex.workbench import review as rev_mod
from chemex.workbench import v23_review as v23
from chemex.workbench import workbench_api as wb

_PILOT_DIR = paths.ROOT / "docs" / "reports" / "chemex_pilot22"
_VAULT_LIT_DIR = paths.ROOT / "vault" / "90_Assets" / "Literature"

_DIFF_FIELDS = (
    "reaction_smiles", "yield_raw", "yield_value", "outcome",
    "ee", "dr", "ez", "temperature_c", "time_h", "scale_mmol",
    "solvent", "reagents", "reaction_role", "notes",
)

# Simple in-process cache keyed by (paper_id, rev) / file mtime
_PILOT_CACHE: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_DOC_CACHE: dict[str, list[dict[str, Any]]] = {}


def _load_pilot_items(paper_id: str) -> dict[str, dict[str, Any]]:
    p = _PILOT_DIR / f"{paper_id}.json"
    if not p.is_file():
        return {}
    mt = p.stat().st_mtime
    hit = _PILOT_CACHE.get(paper_id)
    if hit and hit[0] == mt:
        return hit[1]
    import json
    raw = json.loads(p.read_text(encoding="utf-8"))
    by_id = {str(it.get("id") or ""): it for it in (raw.get("items") or []) if isinstance(it, dict)}
    _PILOT_CACHE[paper_id] = (mt, by_id)
    return by_id


def paper_documents(paper_id: str) -> list[dict[str, Any]]:
    """Discover Main + SI PDFs for ``paper_id`` under ``vault/90_Assets/Literature``."""
    cached = _DOC_CACHE.get(paper_id)
    if cached is not None:
        return cached
    base = _VAULT_LIT_DIR / paper_id
    out: list[dict[str, Any]] = []
    if base.is_dir():
        main_pdf = base / "main" / "paper.pdf"
        if main_pdf.is_file():
            did = f"{paper_id}__main__paper.pdf"
            out.append({
                "doc_id": did,
                "doc_type": "main",
                "source_url": f"/documents/{quote(did, safe='')}",
                "filename": "paper.pdf",
                "title": f"{paper_id} Main",
                "abs_path": str(main_pdf.resolve()),
            })
        si_dir = base / "si"
        if si_dir.is_dir():
            for pdf in sorted(si_dir.glob("*.pdf")):
                did = f"{paper_id}__si__{pdf.name}"
                out.append({
                    "doc_id": did,
                    "doc_type": "si",
                    "source_url": f"/documents/{quote(did, safe='')}",
                    "filename": pdf.name,
                    "title": f"{paper_id} SI ({pdf.name})",
                    "abs_path": str(pdf.resolve()),
                })
    _DOC_CACHE[paper_id] = out
    return out


def resolve_v23_document(doc_id: str) -> Path | None:
    """Resolve a ``<paper_id>__<kind>__<filename>`` doc_id inside vault literature."""
    if not doc_id or any(ch in doc_id for ch in ("/", "\\", "..", "\x00")):
        return None
    parts = doc_id.split("__", 2)
    if len(parts) != 3:
        return None
    paper_id, kind, fname = parts
    if kind not in {"main", "si"} or not fname.lower().endswith(".pdf"):
        return None
    target = (_VAULT_LIT_DIR / paper_id / kind / fname).resolve()
    root = _VAULT_LIT_DIR.resolve()
    if not target.is_relative_to(root) or not target.is_file():
        return None
    return target


def _match_doc(paper_id: str, raw_doc_id: str | None) -> dict[str, Any] | None:
    docs = paper_documents(paper_id)
    if not docs:
        return None
    rid = str(raw_doc_id or "").lower()
    if "si" in rid or "suppl" in rid:
        si = next((d for d in docs if d["doc_type"] == "si"), None)
        if si:
            return si
    return next((d for d in docs if d["doc_type"] == "main"), docs[0])


def _machine_payload_for_record(
    rec: dict[str, Any],
    *,
    resolved_comp: dict[str, Any] | None = None,
    group_scheme: dict[str, list[str]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    pid = str(rec.get("paper_id") or "")
    uid = str(rec.get("unit_id") or "")
    pilot_item = _load_pilot_items(pid).get(uid) or {}
    r_ov = (resolved_comp or {}).get("reactants") or {}
    p_ov = (resolved_comp or {}).get("products") or {}

    reactant_smiles: list[str] = []
    for idx, r in enumerate(pilot_item.get("reactants") or []):
        if isinstance(r, dict):
            s = str(r_ov.get(str(idx)) or r.get("smiles") or "").strip()
            if s:
                reactant_smiles.append(s)

    prod_smi = str(rec.get("product_smiles") or "").strip()
    prod_list = [p for p in prod_smi.split(".") if p.strip()] if prod_smi else []
    # For multi-product reactions (e.g., 18a / 19a), display all distinct isomer_split products on canvas.
    iso_split = rec.get("isomer_split")
    if isinstance(iso_split, dict) and isinstance(iso_split.get("products"), list):
        iso_smis = [str(p_ov.get(str(i)) or p.get("smiles") or "").strip() for i, p in enumerate(iso_split["products"]) if isinstance(p, dict) and str(p.get("smiles") or "").strip()]
        if len(iso_smis) > 1:
            prod_list = iso_smis
    elif prod_list and "0" in p_ov and p_ov["0"]:
        prod_list = [str(p_ov["0"]).strip()] + prod_list[1:]

    inherited_group_scheme = False
    if not prod_list and group_scheme and group_scheme.get("products"):
        prod_list = list(group_scheme["products"])
        inherited_group_scheme = True
        if not reactant_smiles and group_scheme.get("reactants"):
            reactant_smiles = list(group_scheme["reactants"])

    rxn_smiles = (
        f"{'.'.join(reactant_smiles)}>>{'.'.join(prod_list)}"
        if reactant_smiles and prod_list
        else (f">>{'.'.join(prod_list)}" if prod_list else (f"{'.'.join(reactant_smiles)}>>" if reactant_smiles else ""))
    )

    struct_in = {"reaction_smiles": rxn_smiles} if rxn_smiles else {}
    structure, s_flags, _st = validate.validate_structure(struct_in)

    cond_raw = str(rec.get("conditions_raw") or (pilot_item.get("conditions") or {}).get("conditions_raw") or "").strip()
    parsed_steps = cparse.parse_reaction_steps(
        cond_raw,
        reaction_type=rec.get("reaction_type") or pilot_item.get("reaction_type"),
        notes=pilot_item.get("notes"),
        explicit_substeps=pilot_item.get("substeps"),
    )
    conds = parsed_steps["conditions"]
    sel_raw = rec.get("selectivity_raw") or pilot_item.get("selectivity")
    sel_parsed = cparse.parse_selectivity(sel_raw)
    sel = {"ee": sel_parsed["ee"], "dr": sel_parsed["dr"], "ez": sel_parsed["ez"]}

    y_raw = rec.get("yield_raw")
    y_std = validate.standardize_yield(y_raw)
    outcome = y_std.get("outcome") or rec.get("outcome") or "not_reported"
    if outcome == "formed":
        outcome = "single_step_product" if y_std.get("yield_value") is not None else "not_reported"
    if outcome not in validate.YIELD_OUTCOMES:
        outcome = "not_reported"
    is_multistep = bool(parsed_steps["is_multistep"])
    step_count = int(parsed_steps["step_count"])
    yield_scope = "sequence" if is_multistep else (y_std.get("yield_scope") or "single_step")
    yield_scope_label = f"{step_count} 步总收率" if is_multistep else "单步"

    tier = str(rec.get("record_tier") or "scope")
    role_map = {
        "primary_scope": "scope",
        "condition_screening": "optimisation",
        "scale_up": "core_step",
        "negative_outcome": "scope",
    }
    collapsed_flags = cparse.detect_collapsed_multistep(
        conditions_raw=cond_raw,
        reaction_type=rec.get("reaction_type") or pilot_item.get("reaction_type"),
        notes=pilot_item.get("notes"),
        substeps=pilot_item.get("substeps"),
    )
    flags = sorted(set(s_flags + list(rec.get("gap_codes") or []) + collapsed_flags))
    notes_parts = []
    if pilot_item.get("notes"):
        notes_parts.append(str(pilot_item["notes"]))

    payload: dict[str, Any] = {
        "reaction_id": rec.get("record_key"),
        "paper_id": pid,
        "entry_label": rec.get("label") or uid,
        "reaction_title": f"{rec.get('label') or uid} ({rec.get('reaction_type') or 'reaction'})",
        "tier": tier,
        "reaction_role": role_map.get(tier, "scope"),
        "yield_raw": y_raw,
        "yield_value": y_std.get("yield_value"),
        "yield_lower": y_std.get("yield_lower"),
        "yield_upper": y_std.get("yield_upper"),
        "yield_type": y_std.get("yield_type") or "isolated",
        "yield_scope": yield_scope,
        "outcome": outcome,
        "selectivity": sel,
        "conditions": conds,
        "scale_mmol": conds.get("scale_mmol"),
        "structure": structure,
        "flags": flags,
        "notes": " | ".join(notes_parts),
        "_v23_parsed_steps": {
            "is_multistep": is_multistep,
            "step_count": step_count,
            "substeps": parsed_steps["substeps"],
            "yield_scope_label": yield_scope_label,
            "selectivity_raw": sel_parsed["raw"],
            "selectivity_ez": sel_parsed["ez"],
            "collapsed_warning": bool(collapsed_flags),
            "inherited_group_scheme": inherited_group_scheme,
        },
    }

    docs = [{k: v for k, v in d.items() if k != "abs_path"} for d in paper_documents(pid)]
    evidence: list[dict[str, Any]] = []
    seen_ev: set[tuple[str, int, str]] = set()
    raw_evs = pilot_item.get("evidence") or []
    for idx, ev in enumerate(raw_evs):
        doc = _match_doc(pid, ev.get("doc_id"))
        did = doc["doc_id"] if doc else f"{pid}__main__paper.pdf"
        dtype = doc["doc_type"] if doc else "main"
        page = int(ev.get("page") or rec.get("page") or 1)
        fpath = "conditions" if idx == 0 else "yield_raw"
        sig = (did, page, fpath)
        if sig in seen_ev:
            continue
        seen_ev.add(sig)
        bbox = ev.get("bbox")
        evidence.append({
            "evidence_id": 1000 + len(evidence),
            "doc_id": did,
            "doc_type": dtype,
            "physical_page": page,
            "bbox": bbox if isinstance(bbox, list) and len(bbox) == 4 else None,
            "field_path": fpath,
            "quote": f"{rec.get('label') or uid} · {cond_raw[:120]}" if cond_raw else str(rec.get("label") or uid),
            "quote_hash": sha256_json({"k": rec.get("record_key"), "i": len(evidence)})[:16],
            "source_url": f"/documents/{quote(did, safe='')}?page={page}",
            "crop_url": None,
        })
    if not evidence:
        doc = _match_doc(pid, None)
        if doc:
            page = int(rec.get("page") or 1)
            evidence.append({
                "evidence_id": 1000,
                "doc_id": doc["doc_id"],
                "doc_type": doc["doc_type"],
                "physical_page": page,
                "bbox": None,
                "field_path": "conditions",
                "quote": str(rec.get("label") or uid),
                "quote_hash": sha256_json({"k": rec.get("record_key"), "i": 0})[:16],
                "source_url": f"/documents/{quote(doc['doc_id'], safe='')}?page={page}",
                "crop_url": None,
            })
    return payload, evidence, docs


def _render_vertical_reaction_svg(structure: dict[str, Any]) -> str | None:
    """Render reactants on top row, downward arrow, and large product(s) below."""
    from rdkit import Chem
    reactant_smis = [s for s in (structure.get("reactants") or []) if s]
    product_smis = [s for s in (structure.get("products") or []) if s]
    if not reactant_smis and not product_smis:
        return None
    r_mols = [Chem.MolFromSmiles(s) for s in reactant_smis]
    p_mols = [Chem.MolFromSmiles(s) for s in product_smis]
    if any(m is None for m in r_mols) or any(m is None for m in p_mols):
        return validate.render_structure_svg(structure)

    # Compute crisp tight-cropped molecule panels (products slightly larger for stereo clarity)
    def _mol_box(mol: Any, w: int, h: int, bl: float) -> dict[str, Any] | None:
        from rdkit.Chem import rdDepictor
        from rdkit.Chem.Draw import rdMolDraw2D
        if mol.GetNumConformers() == 0:
            rdDepictor.Compute2DCoords(mol)
        drawer = rdMolDraw2D.MolDraw2DSVG(w, h)
        opts = drawer.drawOptions()
        opts.padding = 0.05
        opts.fixedBondLength = bl
        opts.bondLineWidth = 2.0
        opts.clearBackground = False
        drawer.DrawMolecule(mol)
        drawer.FinishDrawing()
        svg = drawer.GetDrawingText()
        s_idx = svg.find(">", svg.find("<svg"))
        e_idx = svg.rfind("</svg>")
        if s_idx < 0 or e_idx < 0:
            return None
        body = svg[s_idx + 1:e_idx]
        body = re.sub(r"<rect\b[^>]*fill:#FFFFFF[^>]*/>\s*", "", body)
        # Estimate tight ink bounds from SVG path/text coordinates
        xs: list[float] = []
        ys: list[float] = []
        for xm, ym in re.findall(r"[ML]\s*(-?\d+(?:\.\d+)?)[,\s]+(-?\d+(?:\.\d+)?)", body):
            xs.append(float(xm)); ys.append(float(ym))
        for xm, ym in re.findall(r"x='(-?\d+(?:\.\d+)?)'\s+y='(-?\d+(?:\.\d+)?)'", body):
            xs.append(float(xm)); ys.append(float(ym))
        if xs and ys:
            pad = 20.0
            min_x = max(0.0, min(xs) - pad)
            min_y = max(0.0, min(ys) - pad)
            max_x = min(float(w), max(xs) + pad)
            max_y = min(float(h), max(ys) + pad)
        else:
            min_x, min_y, max_x, max_y = 0.0, 0.0, float(w), float(h)
        cw = max(80.0, max_x - min_x)
        ch = max(70.0, max_y - min_y)
        return {"body": body, "min_x": min_x, "min_y": min_y, "w": cw, "h": ch}

    # If only one side is present (e.g. product-only), render it big and tight!
    r_boxes = [b for m in r_mols if (b := _mol_box(m, 520, 320, 30.0))]
    p_boxes = [b for m in p_mols if (b := _mol_box(m, 760, 420, 36.0))]
    if not r_boxes and not p_boxes:
        return None

    plus_gap = 44.0
    arrow_h = 54.0
    pad_x = 22.0
    pad_y = 14.0

    def _row_size(boxes: list[dict[str, Any]]) -> tuple[float, float]:
        if not boxes:
            return 0.0, 0.0
        rw = sum(b["w"] for b in boxes) + plus_gap * (len(boxes) - 1)
        rh = max(b["h"] for b in boxes)
        return rw, rh

    top_w, top_h = _row_size(r_boxes)
    bot_w, bot_h = _row_size(p_boxes)
    canvas_w = max(top_w, bot_w, 320.0) + pad_x * 2
    canvas_h = (top_h if r_boxes else 0.0) + (arrow_h if (r_boxes and p_boxes) else 0.0) + (bot_h if p_boxes else 0.0) + pad_y * 2

    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {canvas_w:.1f} {canvas_h:.1f}" '
        f'width="{canvas_w:.0f}" height="{canvas_h:.0f}" style="background:#ffffff">',
        f'<rect width="{canvas_w:.1f}" height="{canvas_h:.1f}" fill="#ffffff"/>',
    ]

    def _draw_row(boxes: list[dict[str, Any]], row_w: float, row_h: float, y_top: float) -> None:
        cur_x = (canvas_w - row_w) / 2.0
        for i, b in enumerate(boxes):
            if i > 0:
                px = cur_x - plus_gap / 2.0
                py = y_top + row_h / 2.0
                parts.append(
                    f'<text x="{px:.1f}" y="{py + 8:.1f}" text-anchor="middle" '
                    f'font-family="sans-serif" font-size="26" font-weight="600" fill="#475569">+</text>'
                )
            ox = cur_x - b["min_x"]
            oy = y_top + (row_h - b["h"]) / 2.0 - b["min_y"]
            parts.append(f'<g transform="translate({ox:.1f},{oy:.1f})">{b["body"]}</g>')
            cur_x += b["w"] + plus_gap

    y_cur = pad_y
    if r_boxes:
        _draw_row(r_boxes, top_w, top_h, y_cur)
        y_cur += top_h
    if r_boxes and p_boxes:
        cx = canvas_w / 2.0
        y1 = y_cur + 8.0
        y2 = y_cur + arrow_h - 10.0
        parts.append(
            f'<g stroke="#0f172a" stroke-width="2.2" fill="none" stroke-linecap="round" stroke-linejoin="round">'
            f'<line x1="{cx:.1f}" y1="{y1:.1f}" x2="{cx:.1f}" y2="{y2:.1f}"/>'
            f'<polyline points="{cx - 7:.1f},{y2 - 8:.1f} {cx:.1f},{y2:.1f} {cx + 7:.1f},{y2 - 8:.1f}"/>'
            f'</g>'
        )
        y_cur += arrow_h
    if p_boxes:
        _draw_row(p_boxes, bot_w, bot_h, y_cur)
    parts.append("</svg>")
    return "\n".join(parts)


def _render_svg_b64(v23_dir: Path, structure: dict[str, Any]) -> str | None:
    if structure.get("structure_status") not in {"valid", "needs_review", "partial"}:
        return None
    svg_dir = v23_dir / "svgs_v2"
    svg_dir.mkdir(parents=True, exist_ok=True)
    digest = str(structure.get("structure_hash") or sha256_json(structure))[:16]
    svg_path = svg_dir / f"{digest}.svg"
    if not svg_path.is_file():
        svg_text = _render_vertical_reaction_svg(structure) or validate.render_structure_svg(structure)
        if not svg_text:
            return None
        svg_path.write_text(svg_text, encoding="utf-8")
    return "data:image/svg+xml;base64," + base64.b64encode(svg_path.read_bytes()).decode("ascii")


def _extract_comparable(payload: dict[str, Any]) -> dict[str, Any]:
    cond = payload.get("conditions") or {}
    sel = payload.get("selectivity") or {}
    st = payload.get("structure") or {}
    return {
        "reaction_smiles": str(st.get("reaction_smiles") or "").strip(),
        "yield_raw": str(payload.get("yield_raw") or "").strip(),
        "yield_value": payload.get("yield_value"),
        "outcome": str(payload.get("outcome") or "").strip(),
        "ee": str(sel.get("ee") or "").strip(),
        "dr": str(sel.get("dr") or "").strip(),
        "ez": str(sel.get("ez") or "").strip(),
        "temperature_c": cond.get("temperature_c"),
        "time_h": cond.get("time_h"),
        "scale_mmol": cond.get("scale_mmol") if cond.get("scale_mmol") is not None else payload.get("scale_mmol"),
        "solvent": str(cond.get("solvent") or "").strip(),
        "reagents": list(cond.get("reagents") or []),
        "reaction_role": str(payload.get("reaction_role") or "").strip(),
        "notes": str(payload.get("notes") or "").strip(),
    }


def _diff_fields(machine: dict[str, Any], human: dict[str, Any]) -> list[str]:
    cm = _extract_comparable(machine)
    ch = _extract_comparable(human)
    return [k for k in _DIFF_FIELDS if cm.get(k) != ch.get(k)]


def _derive_error_tags(edited: list[str], explicit_tags: list[str] | None, decision: str) -> list[str]:
    tags = {str(t).strip() for t in (explicit_tags or []) if str(t).strip()}
    if "reaction_smiles" in edited:
        tags.add("structure_smiles")
    if any(k in edited for k in ("yield_raw", "yield_value", "outcome")):
        tags.add("yield_outcome")
    if any(k in edited for k in ("ee", "dr", "ez")):
        tags.add("selectivity")
    if any(k in edited for k in ("temperature_c", "time_h", "scale_mmol")):
        tags.add("conditions_params")
    if any(k in edited for k in ("solvent", "reagents")):
        tags.add("conditions_reagents")
    if decision == "needs_fix" and not tags:
        tags.add("needs_fix_unspecified")
    if decision == "reject" and not tags:
        tags.add("rejected")
    return sorted(tags)


_review_status_for_entry = v23.review_status_for_entry


def build_v23_workbench(
    v23_dir: str | Path,
    *,
    paper: str = "",
    status: str = "all",
    subset: str = "all",
) -> dict[str, Any]:
    """Return the exact ``/api/workbench`` JSON contract backed by v2.3 store."""
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    blind_set = set(blind_meta.get("record_keys") or [])
    req_paper = str(paper or "").strip()
    req_status = str(status or "all").strip() or "all"
    req_subset = str(subset or "all").strip().lower()

    def _in_subset(rec: dict[str, Any], entry: dict[str, Any] | None) -> bool:
        rk = str(rec.get("record_key") or "")
        if req_subset == "blind60":
            return rk in blind_set
        if req_subset == "primary":
            return rec.get("record_tier") == "primary_scope"
        if req_subset == "unresolved":
            return str((rec.get("visual_review") or {}).get("status") or "") == "UNRESOLVED"
        if req_subset == "error_set":
            return bool(isinstance(entry, dict) and (entry.get("edited_fields") or entry.get("decision") in ("needs_fix", "reject") or entry.get("error_code") in (2, 3, 4, 5)))
        return True

    paper_counts: Counter[str] = Counter()
    all_items: list[dict[str, Any]] = []
    for rec in records:
        rk = str(rec.get("record_key") or "")
        pid = str(rec.get("paper_id") or "")
        entry = verdicts.get(rk) if isinstance(verdicts.get(rk), dict) else None
        if not _in_subset(rec, entry):
            continue
        paper_counts[pid] += 1
        r_status, rev, kind, label = _review_status_for_entry(entry)
        reviewed = entry.get("reviewed_payload") if entry else None
        st = (reviewed.get("structure") if isinstance(reviewed, dict) else None) or {}
        if st:
            s_status = st.get("structure_status")
            smi = st.get("reaction_smiles") or ""
        else:
            smi = str(rec.get("product_smiles") or "")
            s_status = "partial" if smi else "unresolved"
        flags = list(rec.get("gap_codes") or [])
        if creg.collapsed_isomers(rec, st):
            flags.append("COLLAPSED_PRODUCT_ISOMERS")
        item = {
            "reaction_id": rk,
            "paper_id": pid,
            "revision": rev,
            "review_status": r_status,
            "tier": rec.get("record_tier"),
            "entry_label": rec.get("label") or rec.get("unit_id"),
            "reaction_title": f"{rec.get('label') or rec.get('unit_id')} ({rec.get('reaction_type') or ''})",
            "yield_raw": (reviewed.get("yield_raw") if isinstance(reviewed, dict) else rec.get("yield_raw")),
            "outcome": (reviewed.get("outcome") if isinstance(reviewed, dict) else rec.get("outcome")),
            "structure_status": s_status,
            "updated_at": (entry.get("ts") if entry else ""),
            "flags": flags,
            "flag_count": len(flags),
            "has_flag": bool(flags),
            "structure_missing": wb.structure_missing(s_status, smi),
            "evidence_count": 1,
            "state_kind": kind,
            "state_label": label,
            "paper_short": wb.paper_short(pid),
            "in_blind_60": rk in blind_set,
            "light": rec.get("light"),
            "visual_status": (rec.get("visual_review") or {}).get("status"),
        }
        all_items.append(item)

    if req_paper:
        folded = req_paper.casefold()
        scoped = [it for it in all_items if it["paper_id"].casefold() == folded or it["paper_short"].casefold() == folded]
        matched_pids = sorted({it["paper_id"] for it in scoped})
        canonical_paper = matched_pids[0] if len(matched_pids) == 1 else req_paper
    else:
        scoped = all_items
        canonical_paper = ""

    status_counts = {name: sum(1 for it in scoped if wb.matches_status(it, name)) for name in wb.WORKBENCH_STATUSES}
    filtered = [it for it in scoped if wb.matches_status(it, req_status)]
    papers = [
        {"paper_id": pid, "short": wb.paper_short(pid), "count": paper_counts[pid]}
        for pid in sorted(paper_counts, key=lambda p: (-paper_counts[p], p))
    ]
    return {
        "mode": "v23",
        "subset": req_subset,
        "count": len(filtered),
        "total": len(scoped),
        "papers": papers,
        "paper": canonical_paper,
        "status": req_status,
        "status_counts": status_counts,
        "reactions": filtered,
        "verdicts_file": str(base / v23.VERDICTS_FILENAME),
    }


def build_v23_reaction_detail(v23_dir: str | Path, record_key: str) -> dict[str, Any] | None:
    """Return the exact ``/api/reaction`` JSON contract (+ compact ``v23_meta``)."""
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    rec = next((r for r in records if r.get("record_key") == record_key), None)
    if rec is None:
        return None
    pid = str(rec.get("paper_id") or "")
    blind_set = set(blind_meta.get("record_keys") or [])
    resolved_comp = creg.resolve_reaction_compounds(base, pid, record_key)
    group_scheme = None
    group_info: dict[str, Any] = {}
    if not str(rec.get("product_smiles") or "").strip():
        from chemex.workbench import v23_groups as vg
        gdata = vg.build_v23_groups(base, subset="all", paper=pid)
        gid = gdata["reaction_to_group"].get(record_key)
        grp = next((g for g in gdata["groups"] if g["group_id"] == gid), None) if gid else None
        if grp and grp.get("group_structure"):
            group_scheme = grp["group_structure"]
            group_info = {"group_id": gid, "group_kind": grp["kind"], "selectivity_header": grp.get("selectivity_header") or ""}

    machine, evidence, docs = _machine_payload_for_record(rec, resolved_comp=resolved_comp, group_scheme=group_scheme)
    entry = verdicts.get(record_key) if isinstance(verdicts.get(record_key), dict) else None
    active_payload = copy.deepcopy(entry["reviewed_payload"]) if (entry and isinstance(entry.get("reviewed_payload"), dict)) else copy.deepcopy(machine)
    r_status, rev, kind, label = _review_status_for_entry(entry)
    structure = active_payload.get("structure") or {}
    collapsed = creg.collapsed_isomers(rec, structure)
    if collapsed:
        active_payload["flags"] = sorted(set(active_payload.get("flags") or []) | {"COLLAPSED_PRODUCT_ISOMERS"})
    svg_url = _render_svg_b64(base, structure)
    vr = rec.get("visual_review") or {}
    last_review = None
    if entry:
        last_review = {
            "decision": entry.get("decision") or ("confirm" if entry.get("error_code") == 1 else "needs_fix"),
            "reviewer": entry.get("reviewer") or "local-human",
            "reviewed_at": entry.get("ts") or "",
            "source": "loopback-editor-v23",
            "base_revision": int(entry.get("base_revision") or 0),
            "revision": rev,
        }
    step_meta = machine.pop("_v23_parsed_steps", {})
    active_payload.pop("_v23_parsed_steps", None)
    si_available = any(d.get("doc_type") == "si" for d in docs)
    return {
        "reaction_id": record_key,
        "paper_id": pid,
        "revision": rev,
        "review_status": r_status,
        "reviewed": bool(entry and isinstance(entry.get("reviewed_payload"), dict)),
        "payload": active_payload,
        "machine_payload": machine,
        "structure_image": svg_url,
        "evidence": evidence,
        "last_review": last_review,
        "review_count": 1 if entry else 0,
        "flags": list(active_payload.get("flags") or []),
        "flag_count": len(active_payload.get("flags") or []),
        "structure_status": structure.get("structure_status") or "unresolved",
        "paper_short": wb.paper_short(pid),
        "state_kind": kind,
        "state_label": label,
        "documents": docs,
        "v23_meta": {
            "record_tier": rec.get("record_tier"),
            "light": rec.get("light"),
            "in_blind_60": record_key in blind_set,
            "visual_status": vr.get("status") or "UNRESOLVED",
            "stereo_scope": vr.get("stereo_scope") or "relative",
            "repair_rounds": int(vr.get("repair_rounds") or 0),
            "unresolved_reason": vr.get("unresolved_reason") or "",
            "hrms_status": rec.get("hrms_status"),
            "hrms_isotope_peak": rec.get("hrms_isotope_peak"),
            "hrms_delta_ppm": rec.get("hrms_delta_ppm"),
            "hrms_observed_formula": rec.get("hrms_observed_formula"),
            "hrms_calc_formula": rec.get("hrms_calc_formula"),
            "conflicts": list(rec.get("conflicts") or []),
            "multi_product": bool(rec.get("multi_product")),
            "collapsed_isomers": collapsed,
            "isomer_split": rec.get("isomer_split"),
            "formula_mismatch_attribution": rec.get("formula_mismatch_attribution"),
            "unlisted_rule_attribution": rec.get("unlisted_rule_attribution"),
            "upgrade_source": rec.get("upgrade_source") or "",
            "previous_product_smiles": rec.get("previous_product_smiles") or "",
            "edited_fields": list((entry or {}).get("edited_fields") or []),
            "error_tags": list((entry or {}).get("error_tags") or []),
            "is_multistep": bool(step_meta.get("is_multistep")),
            "step_count": int(step_meta.get("step_count") or 1),
            "substeps": list(step_meta.get("substeps") or []),
            "yield_scope_label": step_meta.get("yield_scope_label") or "单步",
            "selectivity_raw": step_meta.get("selectivity_raw"),
            "selectivity_ez": step_meta.get("selectivity_ez"),
            "collapsed_warning": bool(step_meta.get("collapsed_warning")),
            "inherited_group_scheme": bool(step_meta.get("inherited_group_scheme")),
            "has_own_product": bool(str(rec.get("product_smiles") or "").strip()),
            "compound_refs": list(resolved_comp.get("refs") or []),
            "si_available": si_available,
            **group_info,
        },
    }


def apply_v23_patch(v23_dir: str | Path, body: dict[str, Any]) -> dict[str, Any]:
    """Apply a review decision/edit strictly to ``v23_human_verdicts.json``."""
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    rid = str(body.get("reaction_id") or "").strip()
    rec = next((r for r in records if r.get("record_key") == rid), None)
    if rec is None:
        raise v23.V23StoreError(f"Unknown reaction_id: {rid!r}", status=404)
    decision = rev_mod._normalise_decision(body.get("decision"))
    if decision is None:
        raise ValueError(f"invalid decision: {body.get('decision')!r}")
    prev = verdicts.get(rid) if isinstance(verdicts.get(rid), dict) else None
    cur_rev = int((prev or {}).get("revision") or 0)
    expected = body.get("expected_revision")
    if expected is not None and int(expected) != cur_rev:
        raise rev_mod.ReviewConflict(f"revision conflict: expected {expected}, actual {cur_rev}")

    machine, _, _ = _machine_payload_for_record(rec)
    current = copy.deepcopy(prev["reviewed_payload"]) if (prev and isinstance(prev.get("reviewed_payload"), dict)) else copy.deepcopy(machine)
    changes = dict(body.get("changes") or {})
    explicit_tags = changes.pop("error_tags", None)
    ez_change = changes.pop("ez", "__absent__")
    if decision == "reject" and not str(changes.get("notes") or current.get("notes") or "").strip():
        raise ValueError("rejection reason is required in changes.notes")

    merged, _struct, struct_changed = rev_mod._apply_changes(current, changes)
    if decision == "confirm" and creg.collapsed_isomers(rec, _struct):
        raise v23.V23StoreError("产物异构体重复或缺失，请对照原文修正结构后再确认。", status=409)
    if ez_change != "__absent__":
        ez_val = str(ez_change).strip() if ez_change not in (None, "") else None
        if ez_val and len(ez_val) > 200:
            raise ValueError("ez value is too long")
        merged.setdefault("selectivity", {})["ez"] = ez_val
    edited = _diff_fields(machine, merged)
    error_tags = _derive_error_tags(edited, explicit_tags, decision)
    new_rev = cur_rev + 1
    blind_set = set(blind_meta.get("record_keys") or [])

    entry: dict[str, Any] = {
        "record_key": rid,
        "reaction_id": rid,
        "decision": decision,
        "reviewer": str(body.get("reviewer") or "local-human"),
        "base_revision": cur_rev,
        "revision": new_rev,
        "in_blind_60": rid in blind_set,
        "structure_changed": struct_changed,
        "edited_fields": edited,
        "error_tags": error_tags,
        "note": str(merged.get("notes") or "")[:2000],
        "reviewed_payload": merged,
        "ts": now_iso(),
    }
    if decision == "confirm" and not edited:
        entry["error_code"] = 1
        entry["label"] = "全对"
        entry["verdict"] = "correct"
        entry["structure_2d_correct"] = True
        entry["stereo_correct"] = True
    elif decision == "confirm" and edited:
        entry["error_code"] = 2 if "reaction_smiles" in edited else 5
        entry["label"] = "人工修正后确认"
        entry["verdict"] = "wrong"
        entry["structure_2d_correct"] = "reaction_smiles" not in edited
        entry["stereo_correct"] = "reaction_smiles" not in edited
    elif decision in ("needs_fix", "reject"):
        entry["error_code"] = 2 if "reaction_smiles" in edited else 5
        entry["label"] = "需修正" if decision == "needs_fix" else "已排除"
        entry["verdict"] = "wrong"
        entry["structure_2d_correct"] = False
        entry["stereo_correct"] = False

    verdicts[rid] = entry
    pid = str(rec.get("paper_id") or "")
    auto_synced_ids: list[str] = []
    if decision == "confirm" or (decision == "draft_edit" and struct_changed):
        auto_synced_ids = _sync_drafts(base, records, blind_set, verdicts, rec)
    # Source and drafts must either all persist or all fail. Never cache a
    # tentative registry against the previous verdict file's timestamp.
    v23._atomic_write_json(base / v23.VERDICTS_FILENAME, verdicts)
    creg.invalidate_registry_cache(pid)
    return {
        "ok": True,
        "reaction_id": rid,
        "decision": decision,
        "revision": new_rev,
        "edited_fields": edited,
        "error_tags": error_tags,
        "review_status": _review_status_for_entry(entry)[0],
        "previous_entry": copy.deepcopy(prev),
        "auto_synced_ids": auto_synced_ids,
        "auto_synced_count": len(auto_synced_ids),
        "affected_compound_refs": [],
    }


def _sync_drafts(
    base: Path, records: list[dict[str, Any]], blind_set: set[str],
    verdicts: dict[str, Any], source: dict[str, Any], *,
    requested: set[str] | None = None, targets: set[str] | None = None,
) -> list[str]:
    """Fill missing stereo only at labelled occurrences. Stage each target once."""
    source_id, pid = source["record_key"], source["paper_id"]
    if has_structure_conflict(source):
        return []
    origin = verdicts.get(source_id) or {}
    if _review_status_for_entry(origin)[0] not in ("draft", "human_confirmed"):
        return []
    src_struct = (origin.get("reviewed_payload") or {}).get("structure") or {}
    if creg.collapsed_isomers(source, src_struct):
        return []
    reg = creg.build_paper_registry(
        base, pid, records=records, verdicts=verdicts, persist=False, cache=False,
    )
    by_rxn = reg["resolved_by_reaction"]
    allowed = set()
    for ref in by_rxn.get(source_id, {}).get("refs", []):
        cid = ref["canonical_cid"]
        node = reg["nodes"].get(cid)
        if (node and ref["match_mode"] == "label" and not ref["stereo_conflict"]
                and ref["original_parent"] == node["canonical_smiles"]
                and (requested is None or cid in requested)):
            allowed.add(cid)
    if not allowed:
        return []

    updated = []
    for rec in records:
        rid = rec["record_key"]
        if rid == source_id or rec.get("paper_id") != pid or (targets and rid not in targets):
            continue
        if has_structure_conflict(rec):
            continue
        refs = [r for r in by_rxn.get(rid, {}).get("refs", [])
                if r["canonical_cid"] in allowed and r["match_mode"] == "label"
                and r["upgrade_kind"] and not r["stereo_conflict"]]
        if not refs:
            continue
        prev = verdicts.get(rid)
        # Manual sync uses exactly the same protections as auto-sync.
        if prev and (_review_status_for_entry(prev)[0] != "draft"
                     or "reaction_smiles" in (prev.get("edited_fields") or [])
                     or prev.get("sync_origin")):
            continue
        machine = _machine_payload_for_record(rec)[0]
        current = (prev or {}).get("reviewed_payload") or machine
        structure = current.get("structure") or {}
        rxn = str(structure.get("reaction_smiles") or "")
        if creg.collapsed_isomers(rec, structure):
            continue
        new_smi, changes = fill_stereo(rxn, refs, reg["nodes"])
        if not changes:
            continue
        merged, st, _ = rev_mod._apply_changes(current, {"reaction_smiles": new_smi})
        if not st.get("reaction_smiles") or creg.collapsed_isomers(rec, st):
            continue
        rev = int((prev or {}).get("revision") or 0)
        entry = copy.deepcopy(prev) if prev else {
            "record_key": rid, "reaction_id": rid, "decision": "draft_edit",
            "reviewer": "compound-sync", "in_blind_60": rid in blind_set,
            "error_tags": ["compound_sync"], "note": f"Synced from {source_id}",
        }
        entry.update(base_revision=rev, revision=rev + 1, reviewed_payload=merged,
                     edited_fields=_diff_fields(machine, merged), ts=now_iso())
        entry["sync_origin"] = {
            "source_id": source_id, "source_revision": int(origin.get("revision") or 0),
            "positions": changes, "previous_entry": prev, "after_hash": sha256_json(entry),
        }
        verdicts[rid] = entry
        updated.append(rid)
    return updated


def sync_compound_v23(v23_dir: str | Path, body: dict[str, Any]) -> dict[str, Any]:
    """Manually sync only the requested references actually present in the source."""
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    source_id = str(body.get("source_reaction_id") or "").strip()
    source = next((r for r in records if r.get("record_key") == source_id), None)
    if source is None:
        raise v23.V23StoreError(f"Unknown source_reaction_id: {source_id!r}", status=404)
    updated = _sync_drafts(
        base, records, set(blind_meta.get("record_keys") or []), verdicts, source,
        requested={str(x).strip() for x in body.get("canonical_cids") or []},
        targets={str(x).strip() for x in body.get("target_reaction_ids") or []},
    )
    pid = source["paper_id"]
    if updated:
        v23._atomic_write_json(base / v23.VERDICTS_FILENAME, verdicts)
        creg.invalidate_registry_cache(pid)
    return {"ok": True, "paper_id": pid, "updated_ids": updated, "count": len(updated)}


def apply_v23_structure(v23_dir: str | Path, body: dict[str, Any]) -> dict[str, Any]:
    """Save a Ketcher / SMILES edit strictly into ``v23_human_verdicts.json``."""
    return apply_v23_patch(
        v23_dir,
        {
            "reaction_id": body.get("reaction_id"),
            "expected_revision": body.get("expected_revision"),
            "decision": "draft_edit",
            "reviewer": body.get("reviewer") or "local-human",
            "changes": {"reaction_smiles": body.get("reaction_smiles")},
        },
    )


def build_v23_error_set(v23_dir: str | Path) -> dict[str, Any]:
    """Aggregate human-reviewed accuracy and field-level error-set diagnostics."""
    base = v23.guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = v23.load_v23_bundle(base)
    by_key = {str(r.get("record_key") or ""): r for r in records}
    field_counts: Counter[str] = Counter()
    tag_counts: Counter[str] = Counter()
    by_paper: dict[str, Counter[str]] = {}
    by_tier: dict[str, Counter[str]] = {}
    by_formula_attr: Counter[str] = Counter()
    by_unlisted: Counter[str] = Counter()
    summary = {
        "total_records": len(records),
        "blind60_total": len(blind_meta.get("record_keys") or []),
        "reviewed": 0,
        "confirmed_clean": 0,
        "edited_and_confirmed": 0,
        "needs_fix": 0,
        "rejected": 0,
        "draft_edited": 0,
    }
    error_items: list[dict[str, Any]] = []

    for rk, entry in sorted(verdicts.items()):
        if not isinstance(entry, dict) or rk not in by_key:
            continue
        rec = by_key[rk]
        dec = str(entry.get("decision") or "")
        edited = list(entry.get("edited_fields") or [])
        tags = list(entry.get("error_tags") or [])
        summary["reviewed"] += 1
        if dec == "confirm" and not edited:
            summary["confirmed_clean"] += 1
        elif dec == "confirm" and edited:
            summary["edited_and_confirmed"] += 1
        elif dec == "needs_fix":
            summary["needs_fix"] += 1
        elif dec == "reject":
            summary["rejected"] += 1
        elif edited:
            summary["draft_edited"] += 1

        pid = str(rec.get("paper_id") or "")
        tier = str(rec.get("record_tier") or "unknown")
        by_paper.setdefault(pid, Counter())["reviewed"] += 1
        by_tier.setdefault(tier, Counter())["reviewed"] += 1

        is_error = bool(edited or dec in ("needs_fix", "reject") or entry.get("error_code") in (2, 3, 4, 5))
        if is_error:
            by_paper[pid]["errors"] += 1
            by_tier[tier]["errors"] += 1
            for f in edited:
                field_counts[f] += 1
            for t in tags:
                tag_counts[t] += 1
            fa = rec.get("formula_mismatch_attribution")
            if isinstance(fa, dict) and fa.get("category"):
                by_formula_attr[str(fa["category"])] += 1
            ua = rec.get("unlisted_rule_attribution")
            if isinstance(ua, dict) and ua.get("category"):
                by_unlisted[str(ua["category"])] += 1
            machine, _, _ = _machine_payload_for_record(rec)
            reviewed = entry.get("reviewed_payload") if isinstance(entry.get("reviewed_payload"), dict) else machine
            cm = _extract_comparable(machine)
            ch = _extract_comparable(reviewed)
            error_items.append({
                "record_key": rk,
                "paper_id": pid,
                "label": rec.get("label") or rec.get("unit_id"),
                "record_tier": tier,
                "light": rec.get("light"),
                "visual_status": (rec.get("visual_review") or {}).get("status"),
                "decision": dec,
                "edited_fields": edited,
                "error_tags": tags,
                "note": entry.get("note") or "",
                "diffs": {k: {"machine": cm.get(k), "human": ch.get(k)} for k in edited},
            })

    return {
        "schema": "chemex.v23-error-set.v1",
        "verdicts_file": str(base / v23.VERDICTS_FILENAME),
        "summary": summary,
        "field_error_counts": dict(field_counts.most_common()),
        "error_tag_counts": dict(tag_counts.most_common()),
        "by_paper": {k: dict(v) for k, v in sorted(by_paper.items())},
        "by_tier": {k: dict(v) for k, v in sorted(by_tier.items())},
        "by_formula_attr": dict(by_formula_attr.most_common()),
        "by_unlisted_rule": dict(by_unlisted.most_common()),
        "items": error_items,
    }
