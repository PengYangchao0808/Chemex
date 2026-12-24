from __future__ import annotations
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state.db import (
    TERMINAL_STATUSES,
    _load_tasks,
    _resolve_asset,
    _save_task,
    _save_unit,
)
from chemex.state.graph import (
    _review_packet,
)
from chemex.state.documents import (
    _ensure_page_image,
    _text_paths_from_meta,
)
from chemex.state.tasks import (
    _create_task,
    _open_task,
    _payload_template,
    _prompt_audit,
    _prompt_graph_survey,
    _prompt_recrop,
    _prompt_structure_p6,
    _prompt_table_read,
    _prompt_text_prior,
    _prompt_visual,
    _task_exists,
    _task_id,
)
from chemex.state.structure import (
    _finalize_unit,
    _register_failure,
)
from chemex.engine.summary import (
    _compute_summary,
    _write_review_packets,
)


def _plan_tasks(conn: sqlite3.Connection, meta: dict[str, Any], units: list[dict[str, Any]], state_dir: Path,
                workspace: Path) -> dict[str, Any]:
    """Create any missing open tasks from current unit/family state (idempotent)."""
    paper = meta["paper_id"]
    tasks = _load_tasks(conn, paper)
    created: list[str] = []
    changed_units: set[str] = set()
    text_paths = _text_paths_from_meta(meta)
    tp = meta.get("text_prior") or {}

    unit_by_uid = {u["unit_uid"]: u for u in units}

    def _page_img(u: Mapping[str, Any], zoom: float = 2.0) -> str | None:
        return _ensure_page_image(meta, state_dir, u.get("doc_id"), u.get("page"), zoom=zoom)


    # Refresh prompts of still-open P6 structure tasks so newly verified anchors
    # (VERIFIED_DRAWN / closed INFERRED_BRIDGED) become visible to the next worker.
    for t in tasks:
        if t.get("status") != "open" or t.get("kind") != "agent2_structure_plan" or not t.get("unit_uid"):
            continue
        u = unit_by_uid.get(t.get("unit_uid"))
        if u is None or u.get("status") not in {"pending", "repair_pending", "awaiting_visual_review"}:
            continue
        try:
            new_prompt = _prompt_structure_p6(paper, u, list(t.get("image_paths") or []), t.get("task_id") or "",
                                              t.get("payload_path") or "", _payload_template("agent2_structure_result", paper, t.get("task_id") or "", u.get("label"), int(t.get("round_id") or 1)),
                                              int(t.get("round_id") or 1), units)
        except Exception:
            continue
        if new_prompt != t.get("prompt"):
            t["prompt"] = new_prompt
            _save_task(conn, paper, t)
    for _pass in range(5):
        progressed = False
        if not meta.get("p6_graphs_committed") and not _task_exists(tasks, "agent1_graph_survey"):
            page_images = [p for p in (meta.get("agent1_page_images") or []) if Path(str(p)).is_file()]
            archived = list((meta.get("p5_seed_archive") or {}).get("labels") or [])
            tid = _task_id(paper, "agent1_graph_survey", "paper", 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("reaction_graph", paper, tid)
            prompt = _prompt_graph_survey(paper, page_images, archived, tid, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="agent1_graph_survey", label=None, round_id=1,
                             prompt=prompt, image_paths=page_images,
                             target={"doc_id": next((d.get("doc_id") for d in meta.get("documents") or [] if d.get("doc_type") == "main"), None),
                                     "page": 1, "image_paths": page_images, "archived_labels": archived,
                                     "scheme_ids": archived}, task_id=tid)
            created.append(t["task_id"]); progressed = True
        has_nonterminal = any(u.get("status") not in TERMINAL_STATUSES for u in units)
        pending_table = any(f.get("kind") in {"scope_table", "table"} and f.get("read_status") == "pending" for f in (meta.get("families") or []))
        if not tp.get("committed") and text_paths and (has_nonterminal or pending_table) and not _task_exists(tasks, "agent3_text_prior"):
            tid = _task_id(paper, "agent3_text_prior", "paper", 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("agent3_text_prior", paper, tid)
            labels = [u.get("label") for u in units if u.get("label")]
            prompt = _prompt_text_prior(paper, text_paths, labels, tid, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="agent3_text_prior", label=None, doc_id=None, page=None, round_id=1,
                             prompt=prompt, image_paths=[], target={"text_paths": [x["text_path"] for x in text_paths]}, task_id=tid)
            created.append(t["task_id"]); progressed = True
        for fam in meta.get("families") or []:
            if fam.get("kind") not in {"scope_table", "table"} or fam.get("read_status") in {"read", "seeded"}:
                continue
            tid_table = str(fam.get("table_id") or "")
            if not tid_table or _task_exists(tasks, "agent2_table_read", table_id=tid_table):
                continue
            if not fam.get("image_paths"):
                img = _ensure_page_image(meta, state_dir, fam.get("doc_id"), fam.get("page"), zoom=2.0)
                if img:
                    fam["image_paths"] = [img]
            tid = _task_id(paper, "agent2_table_read", tid_table, 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("agent2_table_read", paper, tid, table_id=tid_table)
            prompt = _prompt_table_read(paper, fam, tid, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="agent2_table_read", label=None, doc_id=fam.get("doc_id"),
                             page=fam.get("page"), round_id=1, table_id=tid_table, prompt=prompt,
                             image_paths=fam.get("image_paths") or [], target={"table_id": tid_table, "caption": fam.get("caption"),
                                                                                "expected_rows": fam.get("expected_units")}, task_id=tid)
            created.append(t["task_id"]); progressed = True
        for u in sorted(units, key=lambda x: (int(x.get("page") or 0), str(x.get("label") or x["unit_uid"]))):
            uid = u["unit_uid"]
            status = u.get("status")
            if status in TERMINAL_STATUSES:
                continue
            label = u.get("label") or uid
            if status in {"pending", "repair_pending"}:
                if u.get("pending_action") == "recrop":
                    if not _open_task(tasks, "recrop", unit_uid=uid, round_id=u.get("round_id")):
                        images: list[str] = []
                        crop = _resolve_asset(u.get("crop_path"), workspace, state_dir)
                        if crop: images.append(crop)
                        page_img = _page_img(u, 1.25) or _page_img(u, 2.0)
                        if page_img and page_img not in images: images.append(page_img)
                        rnd = int(u.get("round_id") or 1)
                        tid = _task_id(paper, "recrop", label, rnd)
                        payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
                        template = _payload_template("recrop_result", paper, tid, label, rnd)
                        hint = None
                        for h in reversed(u.get("repair_history") or []):
                            if isinstance(h, Mapping) and h.get("recrop_hint") is not None:
                                hint = h["recrop_hint"]; break
                        target = {"recrop_bbox_pdf_points": hint} if hint is not None else {}
                        t = _create_task(conn, paper, tasks, state_dir, kind="recrop", label=label, unit_uid=uid,
                                         doc_id=u.get("doc_id"), page=u.get("page"), round_id=rnd,
                                         prompt=_prompt_recrop(paper, u, images, payload_path, template, rnd),
                                         image_paths=images, target=target, task_id=tid)
                        created.append(t["task_id"]); progressed = True
                else:
                    if not _open_task(tasks, "agent2_structure_plan", unit_uid=uid, round_id=u.get("round_id")):
                        images = []
                        crop = _resolve_asset(u.get("crop_path"), workspace, state_dir)
                        if crop: images.append(crop)
                        page_img = _page_img(u, 2.0) or _page_img(u, 1.25)
                        if page_img and page_img not in images: images.append(page_img)
                        if not images:
                            meta.setdefault("warnings", []).append(f"NO_IMAGES_FOR_STRUCTURE:{label}")
                        rnd = int(u.get("round_id") or 1)
                        tid = _task_id(paper, "agent2_structure_plan", label, rnd)
                        payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
                        template = _payload_template("agent2_structure_result", paper, tid, label, rnd)
                        prompt_s = _prompt_structure_p6(paper, u, images, tid, payload_path, template, rnd, units)

                        t = _create_task(conn, paper, tasks, state_dir, kind="agent2_structure_plan", label=label, unit_uid=uid,
                                         doc_id=u.get("doc_id"), page=u.get("page"), round_id=rnd,
                                         prompt=prompt_s,
                                         image_paths=images, target={"unit_uid": uid, "labels": list(u.get("aliases") or []),
                                                                     "round_id": rnd, "crop_path": crop,
                                                                     "graph_id": u.get("graph_id"), "arrow_id": u.get("arrow_id"),
                                                                     "provenance_hint": u.get("provenance_hint")}, task_id=tid)
                        created.append(t["task_id"]); progressed = True
            elif status == "awaiting_visual_review":
                compare = _resolve_asset(u.get("compare_image"), workspace, state_dir)
                if not compare:
                    _register_failure(u, meta, "COMPARE_IMAGE_MISSING")
                    changed_units.add(uid); progressed = True
                    continue
                if not _open_task(tasks, "agent2_visual_review", unit_uid=uid, round_id=u.get("round_id")):
                    rnd = int(u.get("round_id") or 1)
                    tid = _task_id(paper, "agent2_visual_review", label, rnd)
                    payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
                    template = _payload_template("agent2_visual_review", paper, tid, label, rnd)
                    t = _create_task(conn, paper, tasks, state_dir, kind="agent2_visual_review", label=label, unit_uid=uid,
                                     doc_id=u.get("doc_id"), page=u.get("page"), round_id=rnd,
                                     prompt=_prompt_visual(paper, u, compare, payload_path, template, rnd),
                                     image_paths=[compare], target={"compare_image": compare, "unit_uid": uid}, task_id=tid)
                    created.append(t["task_id"]); progressed = True
            elif status == "awaiting_hrms":
                open_tp = _open_task(tasks, "agent3_text_prior")
                tp_possible = bool(text_paths) and (open_tp is not None or not _task_exists(tasks, "agent3_text_prior"))
                if tp_possible:
                    continue
                before = (u.get("status"), u.get("hrms_status"), u.get("round_id"))
                _finalize_unit(u, meta)
                if (u.get("status"), u.get("hrms_status"), u.get("round_id")) != before:
                    changed_units.add(uid); progressed = True
            else:
                u["status"] = "needs_review"; u["stop_reason"] = f"unknown_status:{status}"
                u["review_packet"] = _review_packet({**u, "paper_id": paper}, u["stop_reason"])
                changed_units.add(uid); progressed = True
        if not progressed:
            break
    for uid in changed_units:
        u = unit_by_uid.get(uid)
        if u is not None:
            _save_unit(conn, paper, u)
    all_terminal = all(u.get("status") in TERMINAL_STATUSES for u in units)
    audit = meta.get("audit") or {}
    if units and all_terminal and not audit.get("committed"):
        if not _task_exists(tasks, "audit") and not _open_task(tasks, "audit"):
            summary = _compute_summary(meta, units, tasks)
            _write_review_packets(meta, units, state_dir)
            packets_path = str((state_dir / "review_packets.json").resolve())
            tid = _task_id(paper, "audit", "paper", 1)
            payload_path = str((state_dir / "payloads" / f"{tid}.json").resolve())
            template = _payload_template("audit", paper, tid)
            prompt = _prompt_audit(paper, summary, packets_path, payload_path, template)
            t = _create_task(conn, paper, tasks, state_dir, kind="audit", label=None, round_id=1, prompt=prompt,
                             image_paths=[], target={"review_packets_path": packets_path}, task_id=tid)
            created.append(t["task_id"])
    return {"created": created, "tasks": tasks}
