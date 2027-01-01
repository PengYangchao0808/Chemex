from __future__ import annotations
"""Read-only workbench v2 helpers shared by the loopback editor HTTP layer.

This module contains no write paths.  It only computes derived response
shapes (paper grouping, review state labels, range parsing, evidence crop
containment and RDKit SMILES validation) from already-stored data so that
``chemex.editor`` stays a thin transport layer and existing extraction /
review / render functions keep their semantics unchanged.
"""
import re
from collections import Counter
from pathlib import Path
from typing import Any
from urllib.parse import quote

from chemex.workbench import store
from chemex import paths

PENDING_STATUSES = frozenset({"draft", "needs_review", "needs_fix"})
STRUCTURE_OK_STATUSES = frozenset({"valid", "needs_review"})
WORKBENCH_STATUSES = ("all", "pending", "flagged", "missing", "confirmed")
MAX_SMILES_LENGTH = 4096

_PAPER_SHORT_RE = re.compile(r"^([A-Za-z]+\d{1,3})")
_STATE_LABELS = {
    "machine_draft": "机器草稿",
    "machine_edit": "机器模板补全 rev{rev} (未人审)",
    "human_draft": "人工草稿 rev{rev} (未人审)",
    "human_confirmed": "已人工确认",
    "needs_fix": "需修正",
    "rejected": "已排除",
    "needs_review": "待复核",
}


def paper_short(paper_id: Any) -> str:
    """Stable short paper label: leading letters + up to three digits.

    ``W4401793206`` -> ``W440``; a short fixture id such as ``p1`` is kept
    as-is.  Long ids without the leading pattern fall back to four chars.
    """
    text = str(paper_id or "").strip()
    if not text:
        return ""
    match = _PAPER_SHORT_RE.match(text)
    if match:
        return match.group(1)
    return text[:4] if len(text) > 4 else text


def _flag_list(flags: Any) -> list[str]:
    if isinstance(flags, (list, tuple)):
        return [str(flag) for flag in flags if str(flag)]
    return []


def reaction_state(row: dict[str, Any], last_review: Any = None) -> tuple[str, str]:
    """Return ``(state_kind, state_label)`` for one decoded reaction row.

    Final review statuses keep their own kind.  A plain ``draft`` is split by
    the active payload and the last review source: a loopback-editor edit is
    a human draft; any other machine-side revision (for example the legacy
    ``w440-structure-completion`` template completion) is ``machine_edit``;
    no reviewed payload at all is the untouched ``machine_draft``.
    """
    status = str(row.get("review_status") or "draft")
    try:
        revision = int(row.get("revision") or 0)
    except (TypeError, ValueError):
        revision = 0
    if status == "human_confirmed":
        kind = "human_confirmed"
    elif status == "needs_fix":
        kind = "needs_fix"
    elif status == "rejected":
        kind = "rejected"
    elif status == "needs_review":
        kind = "needs_review"
    elif row.get("reviewed_payload") is not None:
        source = last_review.get("source") if isinstance(last_review, dict) else last_review
        kind = "human_draft" if str(source or "") == "loopback-editor" else "machine_edit"
    else:
        kind = "machine_draft"
    return kind, _STATE_LABELS[kind].format(rev=revision)


def structure_info(row: dict[str, Any]) -> tuple[Any, str]:
    """Return ``(structure_status, reaction_smiles)`` from the active payload."""
    payload = store.active_payload(row)
    structure = payload.get("structure") if isinstance(payload.get("structure"), dict) else {}
    smiles = structure.get("reaction_smiles")
    return structure.get("structure_status"), (str(smiles).strip() if smiles is not None else "")


def structure_missing(structure_status: Any, reaction_smiles: Any) -> bool:
    """A structure is missing unless its status is valid/needs_review AND it has SMILES."""
    return structure_status not in STRUCTURE_OK_STATUSES or not str(reaction_smiles or "").strip()


def matches_status(item: dict[str, Any], status: str) -> bool:
    if status == "all":
        return True
    if status == "pending":
        return item.get("review_status") in PENDING_STATUSES
    if status == "flagged":
        return bool(item.get("has_flag"))
    if status == "missing":
        return bool(item.get("structure_missing"))
    if status == "confirmed":
        return item.get("review_status") == "human_confirmed"
    return False


def resolve_inside(base_dir: str | Path, rel_path: Any, *, suffix: str | None = None) -> Path | None:
    """Resolve ``rel_path`` under ``base_dir``; return None on escape or suffix mismatch."""
    text = str(rel_path or "").strip()
    if not text:
        return None
    try:
        base = Path(base_dir).resolve()
        candidate = paths.local_input(text, base).resolve()
    except (OSError, ValueError):
        return None
    if not candidate.is_relative_to(base):
        return None
    if suffix is not None and candidate.suffix.lower() != suffix.lower():
        return None
    return candidate


_BYTE_RANGE_RE = re.compile(r"^bytes\s*=\s*(\d*)\s*-\s*(\d*)$", re.IGNORECASE)


def parse_single_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Parse one satisfiable ``Range: bytes=...`` segment into inclusive bounds.

    Supports ``bytes=start-end``, ``bytes=start-`` and ``bytes=-suffix``.
    Multiple ranges, other units, reversed/empty ranges and ranges starting at
    or past EOF are unsatisfiable (None -> HTTP 416).  An end past EOF is
    clamped to the last byte per RFC 7233.  A missing/blank header returns
    None as well; callers decide 200 vs 416 from header presence.
    """
    if not isinstance(header, str) or size < 0:
        return None
    match = _BYTE_RANGE_RE.match(header.strip())
    if not match:
        return None
    first, last = match.group(1), match.group(2)
    if not first and not last:
        return None
    if size == 0:
        return None
    if not first:
        suffix = int(last)
        if suffix <= 0:
            return None
        start = max(0, size - suffix)
        return start, size - 1
    start = int(first)
    if start >= size:
        return None
    if not last:
        return start, size - 1
    end = int(last)
    if end < start:
        return None
    return start, min(end, size - 1)


def reaction_documents(conn: Any, paper_id: Any) -> list[dict[str, Any]]:
    """Registered documents for a paper, main document first."""
    docs = store.get_documents(conn, paper_id)
    docs.sort(key=lambda doc: (0 if doc.get("doc_type") == "main" else 1, str(doc.get("doc_id") or "")))
    out: list[dict[str, Any]] = []
    for doc in docs:
        source = str(doc.get("source_path") or "")
        filename = source.replace("\\", "/").rsplit("/", 1)[-1] if source else ""
        doc_id = str(doc.get("doc_id") or "")
        out.append({"doc_id": doc_id, "doc_type": doc.get("doc_type"),
                    "source_url": f"/documents/{quote(doc_id, safe='')}",
                    "filename": filename, "title": doc.get("title")})
    return out


def _last_review_sources(conn: Any) -> dict[str, str]:
    rows = conn.execute("SELECT reaction_id, source FROM reviews WHERE review_id IN (SELECT MAX(review_id) FROM reviews GROUP BY reaction_id)").fetchall()
    return {str(row[0]): str(row[1] or "") for row in rows}


def workbench_item(row: dict[str, Any], *, last_source: str | None = None, evidence_count: int = 0) -> dict[str, Any]:
    """One workbench reaction: the /api/reactions light fields plus v2 flags."""
    payload = store.active_payload(row)
    structure = payload.get("structure") if isinstance(payload.get("structure"), dict) else {}
    structure_status = structure.get("structure_status")
    smiles = structure.get("reaction_smiles")
    flags = _flag_list(row.get("flags"))
    state_kind, state_label = reaction_state(row, {"source": last_source})
    return {
        "reaction_id": row["reaction_id"], "paper_id": row["paper_id"], "revision": row["revision"],
        "review_status": row["review_status"], "tier": payload.get("tier"),
        "entry_label": payload.get("entry_label"), "reaction_title": payload.get("reaction_title"),
        "yield_raw": payload.get("yield_raw"), "outcome": payload.get("outcome"),
        "structure_status": structure_status, "updated_at": row["updated_at"],
        "flags": flags, "flag_count": len(flags), "has_flag": bool(flags),
        "structure_missing": structure_missing(structure_status, smiles),
        "evidence_count": int(evidence_count or 0),
        "state_kind": state_kind, "state_label": state_label,
        "paper_short": paper_short(row["paper_id"]),
    }


def build_workbench(data_dir: str | Path, paper: str = "", status: str = "all") -> dict[str, Any]:
    """Aggregate the read-only workbench payload.

    Scope rules: ``papers`` is the stable global per-paper total (sorted by
    count desc then paper_id) so navigation does not jump while filtering.
    ``paper`` selects a full paper id or its short label (W440).  ``total``
    and ``status_counts`` describe every reaction of the selected paper (all
    papers when none selected), independent of ``status``; ``count`` and
    ``reactions`` are the status-filtered view.  ``status_counts.all`` equals
    ``total``.  Unknown paper/status values are simply empty filters, never
    errors, and nothing here writes to the database.
    """
    data_dir = Path(data_dir).resolve()
    requested_paper = str(paper or "").strip()
    requested_status = str(status or "").strip() or "all"
    conn = store.connect(data_dir)
    try:
        rows = store.list_reactions(conn)
        evidence_counts = {str(r[0]): int(r[1]) for r in conn.execute("SELECT reaction_id, COUNT(*) FROM evidence GROUP BY reaction_id")}
        last_sources = _last_review_sources(conn)
    finally:
        conn.close()
    all_paper_ids = sorted({str(row["paper_id"]) for row in rows})
    if requested_paper:
        folded = requested_paper.casefold()
        matched_papers = [pid for pid in all_paper_ids
                          if pid.casefold() == folded or paper_short(pid).casefold() == folded]
    else:
        matched_papers = list(all_paper_ids)
    matched_set = set(matched_papers)
    if not requested_paper:
        canonical_paper = ""
    elif len(matched_papers) == 1:
        canonical_paper = matched_papers[0]
    else:
        canonical_paper = requested_paper
    scoped = [row for row in rows if not requested_paper or str(row["paper_id"]) in matched_set]
    items = [workbench_item(row, last_source=last_sources.get(str(row["reaction_id"])),
                            evidence_count=evidence_counts.get(str(row["reaction_id"]), 0)) for row in scoped]
    status_counts = {name: sum(1 for item in items if matches_status(item, name)) for name in WORKBENCH_STATUSES}
    filtered = [item for item in items if matches_status(item, requested_status)]
    paper_counts = Counter(str(row["paper_id"]) for row in rows)
    papers = [{"paper_id": pid, "short": paper_short(pid), "count": paper_counts[pid]}
              for pid in sorted(paper_counts, key=lambda pid: (-paper_counts[pid], pid))]
    return {"count": len(filtered), "total": len(items), "papers": papers, "paper": canonical_paper,
            "status": requested_status, "status_counts": status_counts, "reactions": filtered}


def _smiles_error(message: str) -> dict[str, Any]:
    return {"ok": False, "valid": False, "error": message, "code": "INVALID_SMILES"}


def _canonical_components(side: str, chem: Any) -> tuple[list[str] | None, str | None]:
    parts = side.split(".")
    if any(not part.strip() for part in parts):
        return None, "SMILES 中存在空的反应组分"
    canonical: list[str] = []
    for part in parts:
        clean = part.strip()
        mol = chem.MolFromSmiles(clean)
        if mol is None:
            return None, f"RDKit 无法解析反应组分：{clean[:80]}"
        canonical.append(chem.MolToSmiles(mol, isomericSmiles=True, canonical=True))
    return canonical, None


def _render_mol_svg(mol: Any, draw: Any) -> str | None:
    try:
        drawer = draw.MolDraw2DSVG(420, 300)
        drawer.DrawMolecule(mol)
        drawer.FinishDrawing()
        svg = drawer.GetDrawingText()
        return svg if isinstance(svg, str) and "<svg" in svg else None
    except Exception:
        return None


def _render_reaction_svg(rxn: Any, draw: Any) -> str | None:
    try:
        drawer = draw.MolDraw2DSVG(1080, 300)
        drawer.DrawReaction(rxn)
        drawer.FinishDrawing()
        svg = drawer.GetDrawingText()
        return svg if isinstance(svg, str) and "<svg" in svg else None
    except Exception:
        return None


def _render_partial_svg(mols: list[Any], draw: Any) -> str | None:
    """Render the present side of a one-sided reaction (one or several components)."""
    try:
        if len(mols) == 1:
            drawer = draw.MolDraw2DSVG(420, 300)
            drawer.DrawMolecule(mols[0])
        else:
            cols = min(3, len(mols)); rows = (len(mols) + cols - 1) // cols
            drawer = draw.MolDraw2DSVG(360 * cols, 240 * rows, 360, 240)
            drawer.DrawMolecules(mols)
        drawer.FinishDrawing()
        svg = drawer.GetDrawingText()
        return svg if isinstance(svg, str) and "<svg" in svg else None
    except Exception:
        return None


def validate_smiles_request(body: Any) -> dict[str, Any]:
    """Validate/canonicalize one molecule, A>>B reaction or one-sided reaction SMILES.

    Always returns a JSON-serialisable object; every failure is a clear
    ``INVALID_SMILES`` result and no RDKit exception/traceback escapes.
    A one-sided ``>>B`` / ``A>>`` is accepted for draft completion: it stays an
    ``is_reaction`` result with ``partial: True`` and only the present side is
    canonicalised and rendered; ``>>`` (both sides empty) remains invalid.
    """
    try:
        raw = body.get("smiles") if isinstance(body, dict) else None
        if not isinstance(raw, str):
            return _smiles_error("smiles 必须是字符串")
        text = raw.strip()
        if not text:
            return _smiles_error("SMILES 不能为空")
        if len(text) > MAX_SMILES_LENGTH:
            return _smiles_error(f"SMILES 过长（最多 {MAX_SMILES_LENGTH} 个字符）")
        if any(ch.isspace() for ch in text):
            return _smiles_error("SMILES 不能包含空白或换行字符")
        try:
            from rdkit import Chem, rdBase
            from rdkit.Chem import rdChemReactions
            from rdkit.Chem.Draw import rdMolDraw2D
        except Exception:
            return _smiles_error("RDKit 不可用，无法校验 SMILES")
        blocker = rdBase.BlockLogs() if hasattr(rdBase, "BlockLogs") else None
        try:
            if blocker is not None:
                blocker.__enter__()
            try:
                if ">>" in text:
                    parts = text.split(">>")
                    if len(parts) != 2:
                        return _smiles_error("仅支持 A>>B 单步反应 SMILES（或单边 A>> / >>B），不支持三段及以上写法")
                    left, right = parts[0].strip(), parts[1].strip()
                    if not left and not right:
                        return _smiles_error("反应 SMILES 的底物侧与产物侧不能同时为空")
                    if ">" in left or ">" in right:
                        return _smiles_error("仅支持 A>>B 单步反应 SMILES 或单边 A>> / >>B，不支持 A>B>C 或带试剂的三部分写法")
                    if not left or not right:
                        # One-sided draft completion for an unresolved structure:
                        # accept exactly one empty side, validate/render the other.
                        present = right or left
                        comps, error = _canonical_components(present, Chem)
                        if error:
                            return _smiles_error(error)
                        mols = []
                        for comp in comps or []:
                            mol = Chem.MolFromSmiles(comp)
                            if mol is None:
                                return _smiles_error(f"RDKit 无法解析反应组分：{comp[:80]}")
                            mols.append(mol)
                        svg = _render_partial_svg(mols, rdMolDraw2D)
                        if not svg:
                            return _smiles_error("RDKit 单边反应结构预览渲染失败")
                        side = ".".join(comps or [])
                        if right:
                            return {"ok": True, "valid": True, "is_reaction": True, "partial": True,
                                    "canonical_smiles": f">>{side}", "svg": svg,
                                    "message": "SMILES 合法（单边部分结构：仅产物侧），已用 RDKit 规范化"}
                        return {"ok": True, "valid": True, "is_reaction": True, "partial": True,
                                "canonical_smiles": f"{side}>>", "svg": svg,
                                "message": "SMILES 合法（单边部分结构：仅底物侧），已用 RDKit 规范化"}
                    reactants, error = _canonical_components(left, Chem)
                    if error:
                        return _smiles_error(error)
                    products, error = _canonical_components(right, Chem)
                    if error:
                        return _smiles_error(error)
                    canonical = f"{'.'.join(reactants or [])}>>{'.'.join(products or [])}"
                    rxn = rdChemReactions.ReactionFromSmarts(canonical, useSmiles=True)
                    if rxn is None:
                        return _smiles_error("RDKit 无法构建反应 SMILES")
                    svg = _render_reaction_svg(rxn, rdMolDraw2D)
                    if not svg:
                        return _smiles_error("RDKit 反应结构预览渲染失败")
                    return {"ok": True, "valid": True, "is_reaction": True, "canonical_smiles": canonical,
                            "svg": svg, "message": "SMILES 合法（A>>B 反应），已用 RDKit 规范化"}
                if ">" in text:
                    return _smiles_error("仅支持 A>>B 反应 SMILES（或单边 A>> / >>B）或单个分子 SMILES，不支持 A>B>C 三部分写法")
                mol = Chem.MolFromSmiles(text)
                if mol is None:
                    return _smiles_error(f"RDKit 无法解析 SMILES：{text[:80]}")
                canonical = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
                svg = _render_mol_svg(mol, rdMolDraw2D)
                if not svg:
                    return _smiles_error("RDKit 分子结构预览渲染失败")
                return {"ok": True, "valid": True, "is_reaction": False, "canonical_smiles": canonical,
                        "svg": svg, "message": "SMILES 合法（单分子），已用 RDKit 规范化"}
            finally:
                if blocker is not None:
                    blocker.__exit__(None, None, None)
        except Exception:
            return _smiles_error("SMILES 校验失败：输入无法被 RDKit 解析")
    except Exception:
        return _smiles_error("SMILES 校验失败：输入无法解析")


def candidate_listing(data_dir: str | Path, reaction_id: str) -> dict[str, Any] | None:
    """Read-only ``GET /api/reactions/{reaction_id}/candidates`` payload.

    Opens SQLite in ``mode=ro`` and never calls the candidate schema migration;
    a production database without ``structure_candidates`` stays byte-identical
    and simply returns an empty list with ``migrated: false``.  Returns ``None``
    when the reaction itself does not exist so the HTTP layer can answer 404.
    """
    import sqlite3
    from chemex.tools import candidate_store as candidates

    rid = str(reaction_id or "").strip()
    if not rid or len(rid) > 128:
        return None
    db = Path(data_dir).resolve() / "chemex.sqlite3"
    if not db.is_file():
        return None
    conn = sqlite3.connect("file:" + str(db) + "?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute("SELECT reaction_id,paper_id FROM reactions WHERE reaction_id=?", (rid,)).fetchone()
        if row is None:
            return None
        rows = candidates.list_candidates(conn, rid)
        summary = candidates.candidate_summary(conn, rid)
    finally:
        conn.close()
    return {"schema": "chemex.structure-candidates-response.v1", "reaction_id": rid,
            "paper_id": row["paper_id"], "candidates": rows, "count": len(rows),
            "summary": summary, "readonly": True,
            "migration": "not_applied_in_readonly_endpoint",
            "note": "Machine candidates only; never auto-applied to reactions/reviewed_payload."}
