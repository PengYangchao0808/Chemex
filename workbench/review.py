from __future__ import annotations
import copy, json, os, shutil, uuid
from pathlib import Path
from typing import Any
from chemex.workbench import store
from chemex.tools import validate
from chemex.tools.util import now_iso, sha256_bytes, sha256_file, sha256_json, write_json_atomic, write_text_atomic
DECISIONS = {"confirm", "needs_fix", "reject", "draft_edit", "reextract"}
#: Flags that describe a *previous* structure attempt and therefore become stale
#: as soon as the structure is re-validated (or, for PRODUCT_ONLY_STRUCTURE, once
#: a complete reactants>>products structure validates as ``valid``).
STRUCTURE_STALE_PREFIXES = ("STRUCTURE_", "BOND_MAPPING", "MISSING_")
PRODUCT_ONLY_STRUCTURE_FLAG = "PRODUCT_ONLY_STRUCTURE"
class ReviewConflict(RuntimeError): pass
class ReviewPermissionError(PermissionError): pass
def _normalise_decision(value: Any) -> str | None:
    if value is None or str(value).strip() == "": return None
    low = str(value).strip().casefold().replace("-", "_").replace(" ", "_")
    aliases = {"confirmed": "confirm", "approve": "confirm", "approved": "confirm", "needsfix": "needs_fix",
               "fix": "needs_fix", "rejected": "reject", "exclude": "reject", "re_extract": "reextract"}
    low = aliases.get(low, low); return low if low in DECISIONS else None
def _apply_changes(payload: dict[str, Any], changes: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], bool]:
    merged = copy.deepcopy(payload); struct_changed = False; structural = changes.get("structure")
    plain = {k: v for k, v in changes.items() if k != "structure"}
    analysis_flags = plain.pop("analysis_flags", None)
    if isinstance(structural, dict): merged.setdefault("structure", {}).update(structural); struct_changed = True
    smiles_change = plain.pop("reaction_smiles", "__absent__")
    if smiles_change != "__absent__":
        merged.setdefault("structure", {})["reaction_smiles"] = smiles_change if smiles_change not in {"", None} else None; struct_changed = True
    if isinstance(merged.get("structure"), dict) and not merged["structure"].get("formed_bonds"):
        from chemex.tools import chem
        auto = chem.analyze_reaction_general(merged["structure"].get("reaction_smiles"), allow_retro_template=False)
        if not auto["ok"]:
            auto = None
        if auto:
            merged["structure"].update({k: auto[k] for k in ("formed_bonds", "broken_bonds", "formed_ring_sizes", "target_carbocycle_sizes", "ring_assignment")})
            analysis_flags = sorted(set((analysis_flags or []) + auto["flags"]))
    for key, value in plain.items():
        if key in {"solvent", "temperature_c", "time_h"}: merged.setdefault("conditions", {})[key] = value
        elif key in {"dr", "ee"}: merged.setdefault("selectivity", {})[key] = value
        elif key == "scale_mmol":
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or value > 1_000_000):
                raise ValueError("scale_mmol must be a non-negative number or null")
            merged.setdefault("conditions", {})["scale_mmol"] = value
            merged["scale_mmol"] = value
            continue
        elif key == "reagents":
            if value is None: value = []
            if not isinstance(value, list) or len(value) > 200: raise ValueError("reagents must be a list of strings")
            cleaned = []
            for item in value:
                if not isinstance(item, str): raise ValueError("reagents must be a list of strings")
                cleaned.append(item.strip())
            if any(not item for item in cleaned): raise ValueError("reagents entries must not be empty")
            if any(len(item) > 300 for item in cleaned): raise ValueError("reagent entry is too long")
            merged.setdefault("conditions", {})["reagents"] = cleaned
            continue
        merged[key] = value
    # A raw yield change re-derives numeric fields; explicit edits in the same patch win.
    if any(k in changes for k in ("yield_raw", "yield_type", "yield_scope")):
        y = validate.standardize_yield(merged.get("yield_raw"), merged.get("yield_type"), merged.get("yield_scope"))
        for key in ("yield_value", "yield_lower", "yield_upper", "outcome", "yield_scope"): merged[key] = y[key]
    for key in ("outcome", "yield_value", "yield_lower", "yield_upper", "yield_type", "yield_scope"):
        if key in plain: merged[key] = plain[key]
    if any(k in changes for k in ("yield_raw", "yield_value", "yield_lower", "yield_upper", "outcome", "yield_type", "yield_scope")):
        if merged.get("outcome") not in validate.YIELD_OUTCOMES: raise ValueError(f"invalid outcome: {merged.get('outcome')}")
        if merged.get("outcome") in {"no_reaction", "trace", "below_limit", "decomposition", "not_reported"} and merged.get("yield_value") not in {None, 0, 0.0}:
            merged["yield_value"] = None  # a qualifier must never silently become a numeric yield
    before = (payload.get("structure") or {}).get("structure_hash")
    new_structure, s_flags, _status = validate.validate_structure(merged.get("structure") or {})
    merged["structure"] = new_structure
    if before != new_structure.get("structure_hash"): struct_changed = True
    for key in ("dipole_class", "dipolarophile_class", "formed_bonds", "broken_bonds", "formed_ring_sizes",
                "target_carbocycle_sizes", "author_ring_description", "ring_assignment"): merged[key] = new_structure.get(key)
    prior_flags = set(payload.get("flags") or [])
    if struct_changed or _status == "valid":
        # A parseable human mapping makes old structure/unmapped-bond warnings stale;
        # a fully valid structure also retires any leftover structure-status flags.
        # author ring-assignment warnings still need review.
        prior_flags = {flag for flag in prior_flags if not flag.startswith(STRUCTURE_STALE_PREFIXES)}
    if _status == "valid":
        # Completion (retro-template or a human SMILES edit) turns a product-only
        # precursor into a complete reaction; keeping the old warning would be false.
        prior_flags.discard(PRODUCT_ONLY_STRUCTURE_FLAG)
    prior_flags.update(s_flags); prior_flags.update(merged.get("_yield_warnings") or [])
    if isinstance(analysis_flags, list):
        prior_flags = {f for f in prior_flags if not str(f).startswith("RING_ASSIGNMENT_")}
        prior_flags.update(str(x) for x in analysis_flags)
    merged["flags"] = sorted(prior_flags)
    return merged, new_structure, struct_changed
def ensure_structure_image(data_dir: str | Path, row: dict[str, Any]) -> str | None:
    """Render the active structure to a content-addressed SVG. Relative to data_dir."""
    data_dir = Path(data_dir).resolve(); structure = (store.active_payload(row)).get("structure") or {}
    if structure.get("structure_status") not in {"valid", "needs_review", "partial"}: return None
    digest = str(structure.get("structure_hash") or sha256_json(structure))[:12]
    rel = f"assets/structures/{row['reaction_id']}-{digest}.svg"; out = data_dir / rel
    if not out.is_file() and validate.render_structure(structure, out) is None: return None
    return rel
def _copy_if_changed(src: Path, dest: Path) -> None:
    if not src.is_file(): return
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_file() and sha256_file(src) == sha256_file(dest): return
    tmp = dest.with_suffix(dest.suffix + f".{uuid.uuid4().hex[:8]}.tmp"); shutil.copyfile(src, tmp); os.replace(tmp, dest)
def _yaml_scalar(value: Any) -> str:
    if value is None: return "null"
    if isinstance(value, bool): return "true" if value else "false"
    if isinstance(value, (int, float)): return str(value)
    return json.dumps(str(value), ensure_ascii=False)
def _md_value(value: Any) -> str:
    if value is None or value == "": return "—"
    return str(value).replace("|", "\\|").replace("\n", " ")
def render_card(data_dir: str | Path, vault_dir: str | Path, reaction_id: str) -> Path:
    """Project one reaction to a READ-ONLY Obsidian card (plus copied display assets)."""
    data_dir = Path(data_dir).resolve(); vault_dir = Path(vault_dir).resolve(); conn = store.connect(data_dir)
    try:
        row = store.get_reaction(conn, reaction_id)
        if row is None: raise KeyError(reaction_id)
        evidence = store.get_evidence(conn, reaction_id); docs = {d["doc_id"]: d for d in store.get_documents(conn)}
    finally: conn.close()
    payload = store.active_payload(row); structures = payload.get("structure") or {}; project_root = data_dir.parent.parent if data_dir.parts[-2:] == ("data", "reactions") else data_dir.parent
    card_dir = vault_dir / "30_Reactions"; assets_dir = vault_dir / "90_Assets" / "Reactions" / reaction_id
    card_dir.mkdir(parents=True, exist_ok=True); assets_dir.mkdir(parents=True, exist_ok=True)
    struct_hash = structures.get("structure_hash") or ""; structure_md = "_结构尚未解析或校验，需人工处理；不以占位结构冒充真实结构。_"
    struct_rel = ensure_structure_image(data_dir, row)
    if struct_rel:
        vault_struct = f"90_Assets/Reactions/{reaction_id}/structure-{struct_hash[:12]}.svg"
        _copy_if_changed(data_dir / struct_rel, vault_dir / vault_struct); structure_md = f"![[{vault_struct}|520]]"
    evidence_blocks: list[str] = []
    for idx, ev in enumerate(evidence, 1):
        doc = docs.get(ev["doc_id"], {}); label = f"{doc.get('doc_type', 'doc').upper()} p.{ev.get('physical_page')}"
        pdf_abs = (project_root / doc.get("source_path", "")).resolve() if doc.get("source_path") else None; link = ""
        if pdf_abs is not None and pdf_abs.is_file():
            link = f" · [原文跳转](<{os.path.relpath(pdf_abs, card_dir).replace(os.sep, '/')}#page={ev.get('physical_page')}>)"
        crop_md = "_无可显示裁图_"; crop = ev.get("crop_path")
        if crop:
            vault_crop = f"90_Assets/Reactions/{reaction_id}/evidence-{idx:02d}.png"
            _copy_if_changed(data_dir / crop, vault_dir / vault_crop); crop_md = f"![[{vault_crop}|520]]"
        quote = str(ev.get("source_text", "")).replace("\n", " ").strip().replace("|", "\\|")
        if len(quote) > 700: quote = quote[:700] + "…"
        evidence_blocks.append(f"#### {label} · {ev.get('evidence_type')} · `{ev.get('field_path')}`{link}\n\n{crop_md}\n\n> {quote}\n")
    field_rows = [("产率原文", "yield_raw"), ("outcome", "outcome"), ("产率数值", "yield_value"), ("yield_type", "yield_type"),
                  ("yield_scope", "yield_scope"), ("产率下限", "yield_lower"), ("产率上限", "yield_upper"), ("溶剂", "solvent"),
                  ("温度 °C", "temperature_c"), ("时间 h", "time_h"), ("dr", "dr"), ("ee", "ee"), ("notes", "notes")]
    table = ["| 字段 | 当前值 |", "|---|---|"] + [f"| {label} | {_md_value(payload.get(key))} |" for label, key in field_rows]
    table.append(f"| reaction SMILES | {_md_value(structures.get('reaction_smiles'))} |")
    title = payload.get("reaction_title") or payload.get("entry_label") or "Reaction"
    machine_hash = sha256_json(row["machine_payload"])[:16] + "…"
    reviewed_hash = (sha256_json(row["reviewed_payload"])[:16] + "…") if row.get("reviewed_payload") else "—"
    body = [
        f"# {reaction_id} · {title}", "",
        "> 只读展示卡：本页不接受编辑。人工修改一律在右侧「审核工作台」提交，保存成功后本卡与结构图自动重绘。", "",
        f"- 文献：**{row['paper_id']}** · 层级：Tier-{payload.get('tier')} · 角色：{payload.get('reaction_role') or '未注明'}",
        f"- 定位：{payload.get('entry_label') or '—'} · 结构状态：**{structures.get('structure_status', 'unresolved')}**",
        f"- 审核状态：**{row['review_status']}** · revision：`{row['revision']}`",
        f"- 打开审核工作台：<http://127.0.0.1:8765/?rxn={reaction_id}>（先在本机运行 `start_review.bat` 或 `python -m chemex editor`）", "",
        "## 原文证据", "", "\n".join(evidence_blocks) if evidence_blocks else "_尚无证据裁图_", "",
        "## RDKit 反应结构图（矢量 SVG）", "", structure_md, "",
        "## 当前字段（只读）", "", "\n".join(table), "",
        "## 化学校验与边界", "",
        f"- flags: `{json.dumps(payload.get('flags') or [], ensure_ascii=False)}`",
        f"- 作者环描述：{_md_value(payload.get('author_ring_description'))}",
        f"- ring_assignment：{_md_value(payload.get('ring_assignment'))}",
        f"- formed_ring_sizes / target_carbocycle_sizes：{_md_value(payload.get('formed_ring_sizes'))} / {_md_value(payload.get('target_carbocycle_sizes'))}", "",
        "## 版本与哈希", "", f"- structure_hash: `{struct_hash or '—'}`",
        f"- machine / reviewed payload SHA-256: `{machine_hash}` / `{reviewed_hash}`", "",
    ]
    fm_keys = ["reaction_id", "paper_id", "base_revision", "review_status", "structure_status", "reaction_smiles",
               "outcome", "yield_raw", "yield_value", "yield_type", "yield_scope", "yield_lower", "yield_upper",
               "solvent", "temperature_c", "time_h", "dr", "ee", "notes"]
    def fm_value(key):
        return {"reaction_id": reaction_id, "paper_id": row["paper_id"], "base_revision": row["revision"],
                "review_status": row["review_status"], "structure_status": structures.get("structure_status") or "unresolved",
                "reaction_smiles": structures.get("reaction_smiles")}.get(key, payload.get(key))
    fm_lines = ["---", "type: reaction"] + [f"{key}: {_yaml_scalar(fm_value(key))}" for key in fm_keys] + ["---"]
    out = card_dir / f"{reaction_id}.md"
    write_text_atomic(out, "\n".join(fm_lines) + "\n\n" + "\n".join(body)); return out
def export_cards(data_dir: str | Path, vault_dir: str | Path | None = None) -> list[Path]:
    data_dir = Path(data_dir).resolve(); vault_dir = Path(vault_dir).resolve() if vault_dir else (data_dir.parent.parent if data_dir.parts[-2:] == ("data", "reactions") else data_dir.parent) / "vault"
    conn = store.connect(data_dir)
    try: ids = [r[0] for r in conn.execute("SELECT reaction_id FROM reactions ORDER BY reaction_id")]
    finally: conn.close()
    return [render_card(data_dir, vault_dir, rid) for rid in ids]


def preview_structure_patch(data_dir: str | Path, reaction_id: str, reaction_smiles: str) -> dict[str, Any]:
    """Validate a canvas draft in memory and render a preview without writing DB rows.

    This deliberately uses ``_apply_changes`` so the preview follows exactly the
    same RDKit validation, flags and invalidation semantics as the real write.
    The caller must still invoke ``apply_structure_patch`` to persist anything.
    """
    if not isinstance(reaction_smiles, str) or not reaction_smiles.strip():
        raise ValueError("reaction_smiles is required")
    data_dir = Path(data_dir).resolve(); conn = store.connect(data_dir)
    try:
        row = store.get_reaction(conn, reaction_id)
        if row is None: raise KeyError(reaction_id)
        active = store.active_payload(row)
    finally:
        conn.close()
    merged, new_structure, changed = _apply_changes(active, {"reaction_smiles": reaction_smiles.strip()})
    svg = validate.render_structure_svg(new_structure)
    return {"ok": True, "reaction_id": reaction_id, "structure": new_structure,
            "flags": merged.get("flags") or [], "structure_changed": changed,
            "preview_svg": svg, "structure_status": new_structure.get("structure_status")}


def apply_structure_patch(data_dir: str | Path, reaction_id: str, expected_revision: int,
                          reaction_smiles: str, *, reviewer: str, request_id: str,
                          vault_dir: str | Path | None = None) -> dict[str, Any]:
    """Persist ONLY the structure draft through the existing review write path.

    It never confirms and never writes unrelated client-side field drafts: the
    ``changes`` object contains the reaction SMILES and nothing else. A caller
    that wants to commit other fields must explicitly use ``apply_review_patch``.
    """
    if not isinstance(reaction_smiles, str) or not reaction_smiles.strip():
        raise ValueError("reaction_smiles is required")
    return apply_review_patch(data_dir, reaction_id, expected_revision, "draft_edit",
                              changes={"reaction_smiles": reaction_smiles.strip()},
                              reviewer=reviewer, trusted=False, source="loopback-editor",
                              request_id=request_id, vault_dir=vault_dir)
def apply_review_patch(data_dir: str | Path, reaction_id: str, expected_revision: int, decision: str, *,
                       changes: dict[str, Any] | None = None, reviewer: str = "", trusted: bool = False,
                       source: str = "unknown", request_id: str | None = None, vault_dir: str | Path | None = None) -> dict[str, Any]:
    """The one write path for review decisions and human field edits.
    Trust model (stated precisely): ``trusted=True`` is a process capability, not a
    CLI switch and NOT an authentication credential. Only the loopback review server
    (bound to 127.0.0.1, same-Origin checked) passes it, which reliably keeps external
    web pages from confirming; it does not stop another local process that spoofs the
    loopback origin, and ``reviewer`` is supplied by the client. ``human_confirmed`` is
    therefore a local trust-boundary record, not cryptographic proof of a human review.
    A non-trusted caller can never confirm; ordinary draft edits still go through here.
    """
    decision = _normalise_decision(decision) or decision
    if decision not in DECISIONS: raise ValueError(f"unknown review decision: {decision}")
    if not reviewer or not str(reviewer).strip(): raise ValueError("reviewer is required")
    if decision == "confirm" and not trusted: raise ReviewPermissionError("human_confirmed requires a trusted loopback review-server session")
    data_dir = Path(data_dir).resolve(); changes = dict(changes or {})
    vault_dir = Path(vault_dir).resolve() if vault_dir else (data_dir.parent.parent if data_dir.parts[-2:] == ("data", "reactions") else data_dir.parent) / "vault"
    conn = store.connect(data_dir); request_id = request_id or uuid.uuid4().hex
    try:
        conn.execute("BEGIN IMMEDIATE"); row = store.get_reaction(conn, reaction_id)
        if row is None: raise KeyError(reaction_id)
        if int(row["revision"]) != int(expected_revision):
            raise ReviewConflict(f"revision conflict for {reaction_id}: base {expected_revision}, current {row['revision']}")
        if conn.execute("SELECT 1 FROM reviews WHERE request_id=?", (request_id,)).fetchone():
            raise ReviewConflict(f"duplicate review request: {request_id}")
        active = store.active_payload(row); merged, new_structure, struct_changed = _apply_changes(active, changes)
        old_status = row["review_status"]
        if decision == "confirm": new_status = "human_confirmed"
        elif decision == "needs_fix": new_status = "needs_fix"
        elif decision == "reject": new_status = "rejected"
        elif decision == "reextract": new_status = "needs_review"
        else: new_status = "needs_review" if old_status == "human_confirmed" else (old_status if old_status in {"draft", "needs_review"} else "needs_review")
        merged["review_status"] = new_status; invalidation_rel = None; timestamp = now_iso(); new_revision = row["revision"] + 1
        if struct_changed:
            old_structure = active.get("structure") or {}
            old_hash = old_structure.get("structure_hash"); new_hash = new_structure.get("structure_hash")
            if old_hash != new_hash and old_structure.get("structure_status") == "valid":
                flags = set(merged.get("flags") or []); flags.add("CALCULATION_INPUT_INVALIDATED"); merged["flags"] = sorted(flags)
                invalidation_rel = f"invalidations/{reaction_id}-{new_hash[:12]}.json"
                write_json_atomic(data_dir / invalidation_rel, {"reaction_id": reaction_id, "revision": new_revision,
                    "previous_structure_hash": old_hash, "new_structure_hash": new_hash,
                    "action": "invalidate_downstream_calculation_inputs", "at": timestamp})
        if decision == "reextract":
            write_json_atomic(data_dir / "reextract_requests" / f"{reaction_id}-rev{new_revision}.json", {
                "reaction_id": reaction_id, "base_revision": row["revision"], "requested_by": reviewer,
                "reviewed_at": timestamp, "decision": "reextract"})
        conn.execute("INSERT INTO reviews(reaction_id,base_revision,revision,decision,changes,reviewer,reviewed_at,source,request_id) VALUES(?,?,?,?,?,?,?,?,?)",
            (reaction_id, row["revision"], new_revision, decision, json.dumps(changes, ensure_ascii=False, sort_keys=True), reviewer, timestamp, source, request_id))
        conn.execute("UPDATE reactions SET reviewed_payload=?,review_status=?,revision=?,outcome=?,yield_value=?,flags=?,structure_hash=?,updated_at=? WHERE reaction_id=?",
            (json.dumps(merged, ensure_ascii=False, sort_keys=True), new_status, new_revision,
             merged.get("outcome") if merged.get("outcome") in validate.YIELD_OUTCOMES else row["outcome"],
             merged.get("yield_value"), json.dumps(merged.get("flags") or [], ensure_ascii=False), new_structure.get("structure_hash"), timestamp, reaction_id))
        conn.commit()
    except Exception:
        conn.rollback(); conn.close(); raise
    conn.close(); card = render_card(data_dir, vault_dir, reaction_id)
    return {"reaction_id": reaction_id, "revision": new_revision, "review_status": new_status, "decision": decision,
            "structure_changed": struct_changed, "invalidation": invalidation_rel, "card": str(card)}
def export_verified(data_dir: str | Path, out_path: str | Path) -> dict[str, Any]:
    """Atomically export only human-confirmed rows and their evidence."""
    data_dir = Path(data_dir).resolve(); conn = store.connect(data_dir); lines: list[str] = []
    try:
        ids = [r[0] for r in conn.execute("SELECT reaction_id FROM reactions WHERE review_status='human_confirmed' ORDER BY reaction_id")]
        for rid in ids:
            row = store.get_reaction(conn, rid)
            if row is None or row["reviewed_payload"] is None: continue
            last = conn.execute("SELECT reviewer,reviewed_at FROM reviews WHERE reaction_id=? AND decision='confirm' ORDER BY review_id DESC LIMIT 1", (rid,)).fetchone()
            lines.append(json.dumps({"reaction_id": rid, "paper_id": row["paper_id"], "revision": row["revision"],
                "review_status": "human_confirmed", "reviewer": last["reviewer"] if last else None,
                "reviewed_at": last["reviewed_at"] if last else None, "payload": row["reviewed_payload"],
                "evidence": store.get_evidence(conn, rid)}, ensure_ascii=False, sort_keys=True))
    finally: conn.close()
    body = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    out = Path(out_path).resolve(); out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp"); tmp.write_bytes(body); os.replace(tmp, out)
    return {"verified_only": True, "count": len(lines), "out": str(out), "sha256": sha256_bytes(body)}
