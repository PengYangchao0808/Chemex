"""Prompts and strict response contracts for the four P4 VLM roles.

Agent 1 is a *navigation + audit* role: it may propose families, strategies,
anchor maps and gaps, but never a structure answer.  Agent 3 is a text-only
prior role: it extracts abbreviations, names and HRMS targets with verbatim
quotes.  Agent 2 is the only role that looks at high-resolution structure
crops; it may propose a route (OPSIN name, template graft, OCSR raw structure or
initial SMILES) but the deterministic tool chain and a separate visual review
decide whether that proposal is accepted.
"""
from __future__ import annotations

from typing import Any, Mapping


AGENT1_GLOBAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["families"],
    "properties": {
        "families": {"type": "array"},
        "tables": {"type": "array"},
        "skipped": {"type": "array"},
        "notes": {"type": "string"},
    },
}

AGENT3_PRIOR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["abbreviations", "iupac", "hrms"],
    "properties": {
        "abbreviations": {"type": "object"},
        "iupac": {"type": "array"},
        "hrms": {"type": "array"},
        "warnings": {"type": "array"},
    },
}

AGENT2_REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["reviews"],
    "properties": {"reviews": {"type": "array"}},
}

AGENT2_PLAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["proposals"],
    "properties": {"proposals": {"type": "array"}},
}

AGENT2_TABLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["task_id", "abstain", "rows"],
    "properties": {"task_id": {"type": "string"}, "rows": {"type": "array"},
                 "footnotes": {"type": "object"}, "headers": {"type": "array"}},
}

AGENT2_REPAIR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["label"],
    "properties": {"label": {"type": "string"}, "proposal": {"type": "object"}},
}

AGENT1_AUDIT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["findings"],
    "properties": {
        "findings": {"type": "array"},
        "dispatch": {"type": "array"},
        "notes": {"type": "string"},
    },
}


def agent1_global_prompt(*, paper_id: str, ledger_summary: Mapping[str, Any], page_files: list[str]) -> str:
    return (
        "You are Agent 1 (global PDF navigator) for ChemEx. Read the supplied low-resolution "
        "page images (72-100 DPI) plus the deterministic ledger summary. Identify only the reaction "
        "scope tables and key schemes relevant to product yield/structure extraction. For each "
        "family propose: family_anchor (must exist in summary.families), page, bbox_pdf_points, "
        "strategy (one of: template_graft, name_opsin, ocsr_cell, visual_table, manual), "
        "core_template_hint (a short textual chemical description, not SMILES), "
        "route_by_label {label: route}, notes, and any exception such as an aromatised ring. "
        "For image-only tables list table_id, page and crop/bbox hints in `tables`. "
        "Skip NMR/DFT/crystal/spectroscopy pages. Never emit SMILES, InChI, molecular formula or HRMS. "
        "Output JSON only, matching this shape: {\"families\":[{...}],\"tables\":[...],\"skipped\":[...],\"notes\":\"...\"}.\n\n"
        f"paper_id: {paper_id}\n"
        f"page_image_files (order matches images): {page_files}\n"
        "ledger_summary:" + _json(ledger_summary)
    )


def agent3_prior_prompt(*, paper_id: str, text_excerpts: list[dict[str, Any]], labels: list[str]) -> str:
    docs = "\n\n".join(
        f"--- doc_id={d.get('doc_id')} page={d.get('page')} ---\n{d.get('text')}" for d in text_excerpts
    )
    return (
        "You are Agent 3 (text-only chemistry prior extractor) for ChemEx. Read the supplied source "
        "text excerpts (verbatim, OCR line breaks preserved). Extract ONLY what is printed. Return JSON:\n"
        "1) abbreviations: name -> {expansion, quote, doc_id, page}; include the table footnote definition, "
        "   e.g. Bt = benzotriazol-1-yl.\n"
        "2) iupac: [{label, name, quote, doc_id, page}] for systematic product names usable by OPSIN. "
        "   Copy the name exactly as printed except normalise whitespace and replace the isoxazoline "
        "   locant notation Δ2 by '2-' when that is unambiguous. Do not invent a name.\n"
        "3) hrms: [{label, observed_mz (number), adduct (e.g. [M+H]+/[M+Na]+), observed_formula (the "
        "   neutral molecular formula printed after 'requires', if present), quote, doc_id, page}]. "
        "   Copy the found/observed m/z; do not use the calculated value for observed_mz.\n"
        "4) warnings: things you could not read.\n"
        "Every non-empty value must carry a verbatim quote copied from the supplied text. "
        "Do NOT propose SMILES, draw structures, or compute anything. Output JSON only.\n\n"
        f"paper_id: {paper_id}\nlabels_in_ledger: {labels}\n\nSOURCE TEXT:\n{docs}"
    )


def agent2_review_prompt(*, paper_id: str, items: list[dict[str, Any]]) -> str:
    lines = []
    for i, it in enumerate(items):
        lines.append(f"image_index={i} label={it.get('label')} page={it.get('page')} candidate_smiles={it.get('smiles')}")
    return (
        "You are Agent 2 (local high-resolution visual reviewer) for ChemEx. Each supplied image is a "
        "side-by-side Ketcher comparison: LEFT = original paper crop, RIGHT = rendering of the candidate "
        "SMILES. Check atom connectivity, ring size/saturation, heteroatoms, substituents, spiro/fused "
        "connectivity, charges and stereochemistry only where wedges are visible. Do not accept because the "
        "labels look plausible. IMPORTANT: if the LEFT crop is cut off so a ring or substituent needed to "
        "confirm the candidate is outside the frame, mark verdict=MISMATCH with issue CROP_CLIPPED and "
        "suggested_action=RECROP plus recrop_bbox_pdf_points=[x0,y0,x1,y1] (PDF points, page top-left origin) "
        "covering the whole molecule. Only mark MATCH when the visible left structure agrees with the right "
        "and is not clipped.\n"
        "Return JSON: {\"reviews\":[{\"label\":\"12a\",\"verdict\":\"MATCH|MISMATCH\",\"confidence\":0.0-1.0,"
        "\"issues\":[...],\"suggested_action\":\"NONE|RECROP|REVISE\",\"recrop_bbox_pdf_points\":null,"
        "\"notes\":\"...\"}]}. Also inspect the supplied table crop for the shared core if provided.\n\n"
        f"paper_id: {paper_id}\n" + "\n".join(lines)
    )


def agent2_plan_prompt(*, paper_id: str, unit_summary: Mapping[str, Any],
                       agent3_prior: Mapping[str, Any], agent1_global: Mapping[str, Any],
                       crops: list[dict[str, Any]]) -> str:
    return (
        "You are Agent 2 (local high-resolution structure solver) for ChemEx. Agent 1 identified the "
        "scope strategy and Agent 3 supplied hard text constraints (names, abbreviations, HRMS). Read "
        "the supplied 300-DPI molecule crops and return one structure-route proposal per product label. "
        "Available routes:\n"
        "- opsin: systematic name from Agent 3; fields name, optional fallback object. Prefer this first "
        "  whenever a systematic name is present. If OPSIN may fail (e.g. a spiro name), provide fallback.\n"
        "- ocsr: run local OCSR on source_crop; fields source_crop, abbrev (map name -> *fragment for plain "
        "  dummy atoms, e.g. {\"Bt\":\"*n1nnc2ccccc12\"}). Use when the crop is a clean single molecule.\n"
        "- template_graft: fields template_smiles with [*:1]/[*:2]/[*:1] same-site dummy atoms and abbrev "
        "  map (e.g. {\"1\":\"*c1ccccc1\"}, or {\"1\":\"*CCCCC*\"} for a same-site spiro carbon). Use for "
        "  homologues sharing the HRMS-confirmed core, or as an OPSIN fallback.\n"
        "- vlm_smiles: fields smiles (initial hypothesis only; verify-chem must canonicalise it).\n"
        "Every proposal must also include: label, compare_crop (same as source_crop), align_template "
        "(common core SMARTS/SMILES for homologues if applicable, else null), rotate (0/90/180/270), "
        "flip_x, flip_y, reasoning, evidence. Never claim a structure is verified; the tool loop and "
        "Ketcher visual review gate it. Do not put atom-map numbers on the final molecule.\n"
        "Pay attention to clipping: if a crop cuts off a ring/substituent, say so in reasoning.\n"
        "Return JSON: {\"proposals\":[{...}]}, one per label listed in unit_summary, in the same order.\n\n"
        f"paper_id: {paper_id}\n"
        f"available_crops (order matches images; path/label/page): {_json(crops)}\n"
        "agent1_global:" + _json(agent1_global) + "\n"
        "agent3_prior:" + _json(agent3_prior) + "\n"
        "unit_summary:" + _json(unit_summary)
    )


def agent2_table_prompt(*, task: Mapping[str, Any]) -> str:
    return (
        "You are Agent 2 reading an image-only chemistry table crop for ChemEx. Transcribe ONLY what is "
        "visible in the image. Do not output SMILES, InChI, formulas, HRMS or structure guesses. Return JSON:\n"
        '{"task_id":"<task_id>","abstain":false,"headers":[...],"rows":[{"entry":"1",'
        '"labels":[],"conditions":"","yield_raw":"66%","footnote_markers":[]}],'
        '"footnotes":{"a":"verbatim footnote text"},"entry_note":"optional note"}.\n'
        "Rules: copy the printed entry identifier; if no entry column is printed, use row ordinals 1..N and say "
        "so in entry_note. Never invent compound labels from structure images (labels must be [] unless "
        "expected_labels are provided and visible). Put table-level conditions (temperature, reagents, "
        "solvent, atmosphere) in the corresponding footnote text verbatim; do not summarise into guessed "
        "condition JSON. Include every data row, in order, including any footnote superscript on the yield. "
        "If the image is unreadable set abstain=true and rows=[].\n\n"
        f"task_id: {task.get('task_id')}\ncaption: {task.get('caption')}\n"
        f"expected_labels: {task.get('expected_labels') or []}\ndoc_id: {task.get('doc_id')}\npage: {task.get('page')}"
    )


def agent2_repair_prompt(*, paper_id: str, item: Mapping[str, Any]) -> str:
    return (
        "You are Agent 2 repairing one failed structure attempt. The image is the Ketcher side-by-side "
        "comparison (LEFT original crop, RIGHT current candidate). The deterministic checks below report "
        "what is wrong: verify-chem status, HRMS formula/ppm delta or visual-review issues. If HRMS is "
        "close but differs by a small formula delta, explicitly inspect the saturation/bond order or atom "
        "count called out. Propose ONE revised route: either a systematic chemical name (route=opsin), a "
        "numbered template + fragments (route=template_graft), an OCSR crop rerun (route=ocsr), or an initial "
        "structure SMILES hypothesis (route=vlm_smiles). Never claim the proposal is verified; it must pass "
        "verify-chem, check-hrms and a fresh Ketcher review. If you cannot see enough, request recrop with "
        "recrop_bbox_pdf_points or return {\"label\":...,\"decline\":true}.\n"
        "Return JSON: {\"label\":\"...\",\"proposal\":{...}} with the same proposal fields as the plan.\n\n"
        f"paper_id: {paper_id}\n" + _json(item)
    )


def agent1_audit_prompt(*, paper_id: str, ledger_summary: Mapping[str, Any]) -> str:
    return (
        "You are Agent 1 in audit mode. You do NOT reread whole pages unless needed. Using only this "
        "incremental ledger summary, check: expected vs anchored reaction count, missing required slots, "
        "HRMS conflicts, visual mismatches, unverified structures and exceptions to the shared template. "
        "Return JSON: {\"findings\":[{\"label\":...,\"kind\":\"gap|conflict|ok\",\"detail\":...}],"
        "\"dispatch\":[{\"label\":...,\"action\":\"repair_structure|reread_text|read_table|none\","
        "\"reason\":...}],\"notes\":...}. Do not mark anything verified; final gating is deterministic.\n\n"
        f"paper_id: {paper_id}\nledger_summary:" + _json(ledger_summary)
    )


def _json(value: Any) -> str:
    import json
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


__all__ = ["AGENT1_GLOBAL_SCHEMA", "AGENT3_PRIOR_SCHEMA", "AGENT2_REVIEW_SCHEMA",
           "AGENT2_PLAN_SCHEMA", "AGENT2_TABLE_SCHEMA",
           "AGENT2_REPAIR_SCHEMA", "AGENT1_AUDIT_SCHEMA", "agent1_global_prompt",
           "agent3_prior_prompt", "agent2_review_prompt", "agent2_repair_prompt",
           "agent1_audit_prompt", "agent2_plan_prompt", "agent2_table_prompt"]
