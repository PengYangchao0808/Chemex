from __future__ import annotations
import json
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state import graph_types as p6_graph
from chemex import paths
from chemex.state.db import (
    EXPECTED_PAYLOAD,
    SUBAGENTS,
    _save_task,
    _slug,
    _utc_now,
)


def _payload_template(kind: str, paper: str, task_id: str, label: str | None = None, round_id: int = 1,
                      table_id: str | None = None) -> dict[str, Any]:
    base: dict[str, Any] = {"kind": kind, "paper_id": paper, "task_id": task_id}
    if label is not None:
        base["label"] = label
    if kind in {"agent2_structure_result", "agent2_visual_review", "recrop_result"}:
        base["round_id"] = round_id
    if table_id is not None:
        base["table_id"] = table_id
    if kind == "agent3_text_prior":
        base.update({"abbreviations": {}, "iupac": [], "hrms": []})
    elif kind == "agent2_table_read":
        base.update({"rows": [{"entry": "", "labels": [], "yield_raw": "", "conditions": {},
                               "evidence_refs": [{"doc_id": "", "page": 1, "quote": "", "bbox": []}]}]})
    elif kind == "agent2_structure_result":
        base.update({"provenance_tier": "", "derivation": {}, "reaction_outcome": "", "step_verify": {},
                     "crop_path": "", "compare_renderer": "", "visual_review": {},
                     "product_smiles": "", "reactant_smiles": [], "abbrev": [], "route_used": "",
                     "compare_image": "", "evidence_refs": [{"doc_id": "", "page": 1, "quote": "", "bbox": []}]})
    elif kind == "agent2_visual_review":
        base.update({"verdict": "MATCH", "issues": [], "suggested_action": "NONE"})
    elif kind == "recrop_result":
        base.update({"bbox_pdf_points": [], "reason": ""})
    elif kind == "audit":
        base.update({"findings": [{"label": "", "kind": "ok", "detail": ""}],
                     "dispatch": [{"label": "", "action": "none", "reason": ""}]})
    elif kind == "reaction_graph":
        base.update({"graphs": [{"graph_id": "scheme-001", "page": 1, "topology": "single_step",
                                  "applicable": True, "reason": "",
                                  "evidence_refs": [{"doc_id": "", "page": 1, "quote": ""}],
                                  "nodes": [{"node_id": "n1", "label": "1", "drawn": True, "roles": ["reactant"]},
                                             {"node_id": "n2", "label": "2", "drawn": True, "roles": ["product"]}],
                                  "edges": [{"arrow_id": "a1", "step_index": 1, "from": ["n1"], "to": ["n2"],
                                             "reaction_outcome": "", "conditions": {}, "yield_raw": None}]}]})
    return base


def _commit_tail(paper: str, payload_path: str) -> str:
    return (f"Write ONLY that JSON object to {payload_path} (UTF-8, no markdown fences), then the DSH main agent "
            f"commits it with: .\\.venv\\Scripts\\python.exe -m chemex skill-commit --paper {paper} --payload {payload_path}")


def _prompt_text_prior(paper: str, text_paths: Sequence[Mapping[str, Any]], labels: Sequence[str], task_id: str,
                       payload_path: str, template: Mapping[str, Any]) -> str:
    lines = "\n".join(f"- {t['doc_id']} p{t['page']}: {t['text_path']}" for t in text_paths[:80])
    return (
        f"You are {SUBAGENTS['agent3_text_prior']}, a DSH native TEXT subagent for paper {paper}. Read the listed page text files "
        "(main text and SI) and extract ONLY verbatim-grounded evidence:\n"
        f"1) abbreviations: name -> {{expansion, doc_id, page, quote}} where quote contains the definition verbatim;\n"
        f"2) iupac: known systematic names for labels {list(labels)[:40]} -> {{label, name, doc_id, page, quote}} (quote contains the name verbatim);\n"
        "3) hrms: reported HRMS targets -> {label, observed_mz, adduct, observed_formula, ppm_tol, doc_id, page, quote} "
        "(copy m/z, adduct, formula exactly; expected ion formula or neutral formula as printed).\n"
        "Every quote MUST be a verbatim substring of the cited page text; whitespace is ignored, characters/numbers are not. "
        "Never invent names, numbers, pages or quotes; if a value is absent return an empty list. Do not output SMILES or structures.\n"
        "Text pages:\n" + lines + "\n"
        "Required JSON schema (fill values; remove placeholder items that are not found):\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_table_read(paper: str, fam: Mapping[str, Any], task_id: str, payload_path: str, template: Mapping[str, Any]) -> str:
    imgs = "\n".join(f"- {p}" for p in (fam.get("image_paths") or []))
    return (
        f"You are {SUBAGENTS['agent2_table_read']}, a DSH native MULTIMODAL subagent for paper {paper}. Read the table image(s) "
        f"for {fam.get('table_id')} (page {fam.get('page')}, caption: {fam.get('caption')!r}) and transcribe rows faithfully.\n"
        "Images:\n" + imgs + "\n"
        "Rules: preserve printed labels and yield_raw exactly (keep %, ~, >, <, NR); record conditions (reagents, solvent, temperature, "
        "time, atmosphere) and footnotes per row; if a label is not printed say so in entry_note and use the row entry/order only; "
        "never guess chemical structures or SMILES. Each row needs evidence_refs with doc_id, positive page, quote (row transcription) "
        "and bbox in PDF points when available. Include molecule-cell bbox_pdf_points when a single product molecule is clearly boxed "
        "(optional; use crop_path only if the main agent rendered a crop).\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_graph_survey(paper: str, page_images: Sequence[str], archived_labels: Sequence[str], task_id: str,
                          payload_path: str, template: Mapping[str, Any]) -> str:
    imgs = "\n".join(f"- {p}" for p in page_images)
    return (
        f"You are {SUBAGENTS['agent1_graph_survey']}, a DSH native MULTIMODAL paper-graph reader for {paper}. "
        "Read ALL main-text page images and build a Reaction Graph survey, not one flat unit per Scheme.\n"
        "Images (90-DPI pages):\n" + imgs + "\n"
        f"Prior graph labels (may help you name graphs; do not copy stale structures): {list(archived_labels)[:80]}\n"
        "For every Scheme/Figure/Table that depicts reactions, assign one graph_id (reuse scheme-001/table-001 etc. where possible) and topology:\n"
        "  * not_applicable: retrosynthetic open arrows (=>), mechanism/TS cycles, conceptual background, TOC cartoon. reason required; edges MUST be [].\n"
        "  * single_step: exactly ONE reaction arrow -> exactly one edge.\n"
        "  * multi_step_route: full synthesis/multi-step route -> one edge PER reaction arrow, ordered step_index; "
        "reagents/conditions/yield on each edge; create explicit drawn=false nodes and separate edges for undrawn steps. Never use via or skipped_steps. Every edge requires reaction_outcome (formed, not_formed, trace, complex_mixture).\n"
        "  * scope_or_divergent: one common arrow with multiple substrate/product rows or branches -> N independent edges sharing "
        "common reactant nodes + conditions; list every product. Non-reaction tables (e.g. DFT conformer rows) are not_applicable.\n"
        "Node rules: label = printed compound number (or unlabelled-* with uncertainty), drawn=true only if the structure is actually drawn; "
        "undrawn intermediates drawn=false and roles include intermediate; anchor_hint may quote an exact IUPAC/commercial name only; "
        "is_anchor=true for high-confidence starting materials / named compounds. NEVER output SMILES, InChI or formulas here.\n"
        "Edge rules: arrow_id unique within graph; from/to are node_id arrays; record conditions (reagents/solvent/temperature/time/atmosphere/"
        "conditions_raw) and yield_raw exactly as printed (null if absent), evidence_refs per graph and preferred per edge (doc_id,page,quote=caption/"
        "readable text). Do not invent page numbers or quotes. uncertain items go in uncertainty/notes.\n"
        "Required JSON schema (fill actual values; graphs may include all pages):\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _p6_anchor_context(unit: Mapping[str, Any], units: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    out = []
    gid = unit.get("graph_id")
    for u in units:
        if u.get("unit_uid") == unit.get("unit_uid"):
            continue
        if not u.get("product_smiles") or u.get("structure_state") != "verified":
            continue
        if u.get("provenance_tier") not in (p6_graph.TIER_VERIFIED, p6_graph.TIER_BRIDGED):
            continue
        out.append({"label": u.get("label"), "product_label": u.get("product_label"), "smiles": u.get("product_smiles"),
                    "tier": u.get("provenance_tier"), "page": u.get("page"), "arrow_id": u.get("arrow_id"),
                    "graph_id": u.get("graph_id"), "same_graph": bool(gid and u.get("graph_id") == gid)})
    out.sort(key=lambda x: (not x["same_graph"], str(x.get("label") or "")))
    return out


def _prompt_structure_p6(paper: str, unit: Mapping[str, Any], images: Sequence[str], task_id: str, payload_path: str,
                         template: Mapping[str, Any], round_id: int, units: Sequence[Mapping[str, Any]]) -> str:
    imgs = "\n".join(f"- {p}" for p in images) or "- (no crop; page image unavailable)"
    names = unit.get("iupac_names") or []
    anchors = _p6_anchor_context(unit, units)
    ctx = {
        "label": unit.get("label"), "graph_id": unit.get("graph_id"), "arrow_id": unit.get("arrow_id"),
        "step_index": unit.get("step_index"), "scheme_topology": unit.get("scheme_topology"),
        "product_node_ids": unit.get("product_node_ids"), "reactant_node_ids": unit.get("reactant_node_ids"),
        "product_label": unit.get("product_label"), "reactant_labels": unit.get("reactant_labels"),
        "via_node_ids": unit.get("via_node_ids"), "provenance_hint": unit.get("provenance_hint"),
        "drawn_product": unit.get("drawn_product"), "conditions": unit.get("conditions"), "yield_raw": unit.get("yield_raw"),
        "anchor_hints": unit.get("anchor_hints") or [], "anchor_labels": unit.get("anchor_labels") or [],
    }
    return (
        f"You are {SUBAGENTS['agent2_structure_plan']}, a DSH native MULTIMODAL subagent for paper {paper}, label {unit.get('label')!r} "
        f"(product label {unit.get('product_label')!r}), round_id={round_id}, page {unit.get('page')}.\n"
        "P6 reaction-graph context:\n" + json.dumps(ctx, ensure_ascii=False, indent=1) + "\n"
        "Images (clean crop first, then page):\n" + imgs + "\n"
        f"Known systematic names: {names or 'none'}.\n"
        f"Already VERIFIED_DRAWN/INFERRED_BRIDGED anchors in this paper graph (use them for anchor propagation): {json.dumps(anchors, ensure_ascii=False)[:6000]}\n"
        "P6-C: submit reaction_outcome, step_verify with all five layers, and crop_path with compare_renderer=ketcher for drawn structures.\n"
        "  - You MAY (and for multi-step routes SHOULD) propose a chemically reasoned structure from anchors/conditions; prohibition is on unverified hand-written SMILES, not on chemical reasoning.\n"
        "  - Use verify-chem for every product and reactant; reactant_smiles is REQUIRED. First inherit shared reactants (reactant_labels) then infer missing substrates from the scheme/crop/product; never leave a drawn substrate out.\n"
        "  - For a drawn product submit provenance_tier='VERIFIED_DRAWN': render a Ketcher side-by-side compare image (render-mol --renderer ketcher with compare_crop); HRMS match (when available) + visual MATCH are deterministic gates.\n"
        "  - For a genuinely undrawn product/intermediate set provenance_tier='INFERRED_BRIDGED' only when you can close the loop: derivation must include anchor_labels (>=2 existing VERIFIED_DRAWN anchors), rationale, steps, and a bridge closure "
        "(bridge_terminal_smiles + bridge_target_smiles, or bridge_target_smiles/bridge_target_label). The commit re-runs bridge-check; canonical SMILES with stereochemistry must be 100% identical (a stereo mismatch is rejected). No compare image is required for an undrawn node.\n"
        "  - Use provenance_tier='INFERRED_SINGLE' when only one anchor supports the structure and no endpoint closure exists: include derivation.anchor_labels (>=1) + rationale; it stays yellow for sampling and never counts as correct.\n"
        "  - check-hrms MISMATCH now returns formula_delta exact element differences + chemistry hints; feed those into your repair instead of guessing. Use formula-delta and bridge-check tools on ambiguous cases. "
        "For common protecting-group abbreviations use '.\\.venv\\Scripts\\python.exe -m chemex.tool_cli abbrev-library' before asking verify-chem with abbrev specs (NAME=*FRAGMENT); never guess an abbreviation expansion.\n"
        "  - If the crop is incomplete or mis-anchored, set suggested_action='RECROP' with recrop_bbox_pdf_points. If the graph edge is truly not a reaction, use suggested_action='NOT_A_REACTION' and gap_codes so the topology is sent back rather than fabricating.\n"
        "Required JSON schema (add provenance_tier and derivation; remove placeholders):\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )

def _prompt_visual(paper: str, unit: Mapping[str, Any], compare_image: str, payload_path: str,
                   template: Mapping[str, Any], round_id: int) -> str:
    return (
        f"You are {SUBAGENTS['agent2_visual_review']}, a DSH native MULTIMODAL subagent for paper {paper}, label {unit.get('label')!r}, "
        f"round_id={round_id}. View this Ketcher side-by-side image (left = original crop, right = rendered candidate):\n- {compare_image}\n"
        f"Candidate canonical SMILES (tool-verified): {unit.get('product_smiles')}\n"
        "Check scaffold, substituents, bond orders, stereochemistry and crop completeness. Return verdict MATCH or MISMATCH; "
        "list issues; suggest_action NONE | RECROP | REPAIR_STRUCTURE; if the crop is incomplete give recrop_bbox_pdf_points (PDF points). "
        "Do not write or edit SMILES in this review; a MISMATCH is routed to the repair/recrop loop (max_repair=2).\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_recrop(paper: str, unit: Mapping[str, Any], images: Sequence[str], payload_path: str,
                   template: Mapping[str, Any], round_id: int) -> str:
    imgs = "\n".join(f"- {p}" for p in images) or "- (page image unavailable)"
    return (
        f"You are {SUBAGENTS['recrop']}, a DSH native MULTIMODAL subagent for paper {paper}, label {unit.get('label')!r}, round_id={round_id}. "
        "The previous crop was judged incomplete or mis-anchored. View the images and identify a tighter single-molecule bounding box "
        "in PDF points (x0,y0,x1,y1, top-left origin) for the product structure:\n" + imgs + "\n"
        "Return bbox_pdf_points (and optional zoom) and a short reason. Alternatively, if the main agent already rendered a tighter crop, "
        "give its existing crop_path. Do not output SMILES; the next structure task will re-read the recropped image.\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _prompt_audit(paper: str, summary: Mapping[str, Any], review_packets_path: str, payload_path: str,
                  template: Mapping[str, Any]) -> str:
    return (
        f"You are {SUBAGENTS['audit']}, a DSH native reasoning subagent for paper {paper}. Review the compact ledger summary and "
        "review packets; do not read whole PDFs unless needed. Produce findings[] (label, kind: ok|warn|conflict|gap, detail) and "
        "dispatch[] (label, action: none|reread_text|read_table|repair_structure|recrop|flag, reason). "
        "Never confirm human review, never mark human_confirmed, never write production DB; human confirmation happens only in the "
        "loopback review workbench. This audit only reports gaps/conflicts and whether anything needs to be sent back.\n"
        f"Review packets: {review_packets_path}\n"
        "Ledger summary:\n" + json.dumps(summary, ensure_ascii=False, indent=1)[:12000] + "\n"
        "Required JSON schema:\n" + json.dumps(template, ensure_ascii=False, indent=1) + "\n"
        + _commit_tail(paper, payload_path)
    )


def _next_seq(tasks: Sequence[Mapping[str, Any]]) -> int:
    return max([int(t.get("seq") or 0) for t in tasks] + [0]) + 1


def _task_id(paper: str, kind: str, key: str | None, round_id: int = 1) -> str:
    return f"{paper}.{kind}.{_slug(key or 'paper')}.r{int(round_id)}"


def _task_exists(tasks: Sequence[Mapping[str, Any]], kind: str, *, label: str | None = None, table_id: str | None = None,
                 unit_uid: str | None = None, round_id: int | None = None) -> bool:
    for t in tasks:
        if t.get("kind") != kind:
            continue
        if label is not None and t.get("label") != label:
            continue
        if table_id is not None and t.get("table_id") != table_id:
            continue
        if unit_uid is not None and t.get("unit_uid") != unit_uid:
            continue
        if round_id is not None and int(t.get("round_id") or 1) != int(round_id):
            continue
        return True
    return False


def _open_task(tasks: Sequence[Mapping[str, Any]], kind: str, *, label: str | None = None, table_id: str | None = None,
               unit_uid: str | None = None, round_id: int | None = None) -> dict[str, Any] | None:
    for t in tasks:
        if t.get("status") != "open" or t.get("kind") != kind:
            continue
        if label is not None and t.get("label") != label:
            continue
        if table_id is not None and t.get("table_id") != table_id:
            continue
        if unit_uid is not None and t.get("unit_uid") != unit_uid:
            continue
        if round_id is not None and int(t.get("round_id") or 1) != int(round_id):
            continue
        return t
    return None


def _create_task(conn: sqlite3.Connection, paper: str, tasks: list[dict[str, Any]], state_dir: Path, *,
                 kind: str, label: str | None = None, unit_uid: str | None = None, doc_id: str | None = None,
                 page: int | None = None, round_id: int = 1, table_id: str | None = None,
                 prompt: str = "", image_paths: Sequence[str] | None = None, target: Mapping[str, Any] | None = None,
                 task_id: str | None = None) -> dict[str, Any]:
    tid = task_id or _task_id(paper, kind, label or table_id or "paper", round_id)
    existing = next((t for t in tasks if t.get("task_id") == tid), None)
    if existing is not None:
        return existing
    payload_dir = state_dir / "payloads"
    payload_dir.mkdir(parents=True, exist_ok=True)
    payload_path = str((payload_dir / f"{tid}.json").resolve())
    now = _utc_now()
    task = {
        "task_id": tid, "paper": paper, "seq": _next_seq(tasks), "kind": kind, "status": "open",
        "label": label, "unit_uid": unit_uid, "doc_id": doc_id, "page": page, "round_id": int(round_id),
        "table_id": table_id, "expected_payload_kind": EXPECTED_PAYLOAD[kind], "prompt": prompt,
        "image_paths": [str(p) for p in (image_paths or []) if p], "payload_path": payload_path,
        "target": dict(target or {}), "result": None, "payload_sha256": None,
        "created_at": now, "committed_at": None, "updated_at": now,
    }
    tasks.append(task)
    _save_task(conn, paper, task)
    return task


def _task_public(task: Mapping[str, Any], unit: Mapping[str, Any] | None = None) -> dict[str, Any]:
    kind = str(task["kind"])
    out: dict[str, Any] = {
        "task_id": task["task_id"], "kind": kind, "paper": task["paper"],
        "subagent": SUBAGENTS.get(kind, "chemex-subagent"),
        "expected_payload_kind": task.get("expected_payload_kind") or EXPECTED_PAYLOAD.get(kind),
        "label": task.get("label"), "unit_uid": task.get("unit_uid"),
        "doc_id": task.get("doc_id"), "page": task.get("page"), "round_id": int(task.get("round_id") or 1),
        "image_paths": list(task.get("image_paths") or []),
        "payload_path": task.get("payload_path"), "prompt": task.get("prompt") or "",
        "dispatch": (
            f"Dispatch DSH native subagent role '{SUBAGENTS.get(kind, 'chemex-subagent')}' "
            + ("with the listed image_paths " if task.get("image_paths") else "")
            + f"and save its structured JSON answer to {task.get('payload_path')}; then commit via "
            f"chemex skill-commit --paper {task['paper']} --payload {task.get('payload_path')}. "
            "Do NOT call any HTTP VLM endpoint."
        ),
    }
    if unit is not None:
        out["labels"] = list(unit.get("labels") or [])
        out["aliases"] = list(unit.get("aliases") or [])
    if task.get("table_id"):
        out["table_id"] = task["table_id"]
    target = task.get("target") or {}
    if target.get("text_paths"):
        out["text_paths"] = list(target["text_paths"])
    if target.get("compare_image"):
        out["compare_image"] = target["compare_image"]
    if target.get("recrop_bbox_pdf_points"):
        out["recrop_bbox_pdf_points"] = target["recrop_bbox_pdf_points"]
    if target.get("expected_rows") is not None:
        out["expected_rows"] = target["expected_rows"]
    if target.get("caption"):
        out["caption"] = target["caption"]
    return out
