"""Isolated v2.3 dataset loader, filter, verdict store, and accuracy calculator.

This module powers the optional ``--v23-store`` mount on the existing
``:8765/blind`` workbench without touching the production SQLite database
(``data/reactions/chemex.sqlite3``) or the legacy
``blind_review_all10/answers.json`` file.
"""
from __future__ import annotations

import json
import os
import tempfile
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote

from chemex import paths

RECORDS_FILENAME = "v23_records_373.json"
BLIND_FILENAME = "v23_blind_60.json"
VERDICTS_FILENAME = "v23_human_verdicts.json"

ERROR_CODE_META: dict[int, tuple[str, str]] = {
    1: ("全对", "correct"),
    2: ("骨架或官能团错", "wrong"),
    3: ("立体构型错", "wrong"),
    4: ("跳步中间体错", "wrong"),
    5: ("条件产率错", "wrong"),
}

# Codes where the 2D skeleton/connectivity is correct:
_CODES_2D_CORRECT = {1, 3, 5}
# Codes where both 2D and stereochemistry are correct:
_CODES_STEREO_CORRECT = {1, 5}


class V23StoreError(ValueError):
    """Raised when a v2.3 review directory, path, or payload is invalid."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def guard_v23_dir(v23_dir: str | Path) -> Path:
    """Resolve and validate that ``v23_dir`` is isolated from production state."""
    target = Path(v23_dir).expanduser().resolve()
    prod_reactions = (paths.ROOT / "data" / "reactions").resolve()
    legacy_blind = (prod_reactions / "p6c_state" / "blind_review_all10").resolve()
    if target == prod_reactions or target.is_relative_to(prod_reactions):
        raise V23StoreError(
            f"Refusing to mount v2.3 store inside protected production directory: {target}",
            status=403,
        )
    if target == legacy_blind or target.is_relative_to(legacy_blind):
        raise V23StoreError(
            f"Refusing to mount v2.3 store inside legacy blind_review_all10: {target}",
            status=403,
        )
    if not (target / RECORDS_FILENAME).is_file():
        raise V23StoreError(f"Missing {RECORDS_FILENAME} in {target}", status=404)
    return target


def _load_json(path: Path, default: Any) -> Any:
    if not path.is_file():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _atomic_write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".v23-", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(obj, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass


def load_v23_bundle(v23_dir: str | Path) -> tuple[list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Return ``(records_373, blind_60_meta, human_verdicts)`` from ``v23_dir``."""
    base = guard_v23_dir(v23_dir)
    records = _load_json(base / RECORDS_FILENAME, [])
    blind_meta = _load_json(base / BLIND_FILENAME, {"record_keys": [], "strata": {}})
    verdicts = _load_json(base / VERDICTS_FILENAME, {})
    if not isinstance(records, list):
        raise V23StoreError(f"{RECORDS_FILENAME} must contain a JSON array")
    if not isinstance(verdicts, dict):
        raise V23StoreError(f"{VERDICTS_FILENAME} must contain a JSON object")
    return records, blind_meta, verdicts


def _allowed_image_roots(v23_dir: Path) -> tuple[Path, ...]:
    cache_root = (paths.ROOT / ".cache" / "chemex").resolve()
    return (v23_dir.resolve(), cache_root)


def resolve_v23_image(v23_dir: str | Path, record_key: str, kind: str) -> Path | None:
    """Resolve the PNG path for ``record_key`` (``kind`` = ``crop`` | ``compare``)."""
    base = guard_v23_dir(v23_dir)
    if kind not in {"crop", "compare"}:
        return None
    records, _, _ = load_v23_bundle(base)
    rec = next((r for r in records if r.get("record_key") == record_key), None)
    if rec is None:
        return None
    vr = rec.get("visual_review") or {}
    raw = (
        rec.get("crop_path") or vr.get("crop_path")
        if kind == "crop"
        else rec.get("compare_image") or vr.get("compare_image")
    )
    if not raw:
        return None
    candidate = Path(str(raw)).resolve()
    if candidate.suffix.lower() != ".png" or not candidate.is_file():
        return None
    if not any(candidate.is_relative_to(root) for root in _allowed_image_roots(base)):
        return None
    return candidate


def _card_from_record(rec: dict[str, Any], *, in_blind: bool) -> dict[str, Any]:
    rk = str(rec.get("record_key") or "")
    vr = rec.get("visual_review") or {}
    qkey = quote(rk, safe="")
    has_crop = bool(rec.get("crop_path") or vr.get("crop_path"))
    has_cmp = bool(rec.get("compare_image") or vr.get("compare_image"))
    return {
        "reaction_id": rk,
        "record_key": rk,
        "paper_id": rec.get("paper_id"),
        "unit_id": rec.get("unit_id"),
        "group": rec.get("group"),
        "label": rec.get("label") or rec.get("unit_id"),
        "product_label": "",
        "in_blind_60": in_blind,
        "light": rec.get("light") or "YELLOW",
        "record_tier": rec.get("record_tier") or "unknown",
        "visual_status": vr.get("status") or "UNRESOLVED",
        "stereo_scope": vr.get("stereo_scope") or "relative",
        "repair_rounds": int(vr.get("repair_rounds") or 0),
        "unresolved_reason": vr.get("unresolved_reason") or "",
        "visual_note": vr.get("note") or "",
        "upgrade_source": rec.get("upgrade_source") or "",
        "product_smiles": rec.get("product_smiles") or "",
        "previous_product_smiles": rec.get("previous_product_smiles") or "",
        "crop_image": f"/api/v23/image?kind=crop&key={qkey}" if has_crop else None,
        "compare_image": f"/api/v23/image?kind=compare&key={qkey}" if has_cmp else None,
        "renderer": vr.get("compare_renderer") or "ketcher",
        "conflicts": list(rec.get("conflicts") or []),
        "gap_codes": list(rec.get("gap_codes") or []),
        "multi_product": bool(rec.get("multi_product")),
        "isomer_split": rec.get("isomer_split"),
        "formula_mismatch_attribution": rec.get("formula_mismatch_attribution"),
        "unlisted_rule_attribution": rec.get("unlisted_rule_attribution"),
        "hrms": {
            "status": rec.get("hrms_status"),
            "isotope_peak": rec.get("hrms_isotope_peak"),
            "delta_ppm": rec.get("hrms_delta_ppm"),
            "observed_formula": rec.get("hrms_observed_formula"),
            "calcd_mz": rec.get("hrms_calcd_mz"),
            "found_mz": rec.get("hrms_found_mz"),
            "adduct": rec.get("hrms_adduct"),
        },
        "reaction_path": {
            "unit_label": rec.get("label") or rec.get("unit_id"),
            "product_label": rec.get("unit_id"),
            "graph_id": rec.get("group") or "—",
            "conditions": {"conditions_raw": rec.get("conditions_raw") or "—"},
            "yield": {"raw": rec.get("yield_raw") or "未报告"},
            "reaction_outcome": rec.get("reaction_outcome") or "formed",
        },
    }


def review_status_for_entry(entry: dict[str, Any] | None) -> tuple[str, int, str, str]:
    """Return ``(review_status, revision, state_kind, state_label)`` for a verdict entry."""
    if not isinstance(entry, dict):
        return "draft", 0, "machine_draft", "机器草稿"
    rev = int(entry.get("revision") or (1 if entry.get("reviewed_payload") or entry.get("decision") else 0))
    dec = str(entry.get("decision") or "")
    code = entry.get("error_code")
    if dec == "confirm" or code == 1:
        status = "human_confirmed"
    elif dec == "needs_fix" or code in (2, 3, 4, 5):
        status = "needs_fix"
    elif dec == "reject":
        status = "rejected"
    elif dec == "reextract":
        status = "needs_review"
    else:
        status = "draft"
    if status == "human_confirmed":
        return status, rev, "human_confirmed", "已人工确认"
    if status == "needs_fix":
        return status, rev, "needs_fix", "需修正"
    if status == "rejected":
        return status, rev, "rejected", "已排除"
    if status == "needs_review":
        return status, rev, "needs_review", "待复核"
    if entry.get("reviewed_payload") is not None:
        return status, rev, "human_draft", f"人工草稿 rev{rev} (未人审)"
    return status, rev, "machine_draft", "机器草稿"


def _rate(num: int, den: int) -> float | None:
    if den <= 0:
        return None
    return round(num * 100.0 / den, 2)


def _bucket_stats(records: list[dict[str, Any]], verdicts: dict[str, Any]) -> dict[str, Any]:
    answered = 0
    ok_2d = 0
    ok_stereo = 0
    code_counts: Counter[str] = Counter()
    for rec in records:
        rk = str(rec.get("record_key") or "")
        ans = verdicts.get(rk)
        if not isinstance(ans, dict):
            continue
        code = int(ans.get("error_code") or 0)
        if code not in ERROR_CODE_META:
            continue
        answered += 1
        code_counts[str(code)] += 1
        if code in _CODES_2D_CORRECT:
            ok_2d += 1
        if code in _CODES_STEREO_CORRECT:
            ok_stereo += 1
    return {
        "total": len(records),
        "answered": answered,
        "unanswered": len(records) - answered,
        "correct_2d": ok_2d,
        "accuracy_2d_pct": _rate(ok_2d, answered),
        "correct_stereo": ok_stereo,
        "accuracy_stereo_pct": _rate(ok_stereo, answered),
        "error_code_counts": dict(sorted(code_counts.items())),
    }


def compute_v23_stats(v23_dir: str | Path) -> dict[str, Any]:
    """Compute live 2D and stereo accuracy metrics across blind60, all373, tiers, and lights."""
    base = guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = load_v23_bundle(base)
    blind_set = set(blind_meta.get("record_keys") or [])
    blind_recs = [r for r in records if r.get("record_key") in blind_set]

    by_tier: dict[str, dict[str, Any]] = {}
    for tier in sorted({str(r.get("record_tier") or "unknown") for r in records}):
        sub = [r for r in records if str(r.get("record_tier") or "unknown") == tier]
        by_tier[tier] = _bucket_stats(sub, verdicts)

    by_light: dict[str, dict[str, Any]] = {}
    for light in ("GREEN", "YELLOW", "RED"):
        sub = [r for r in records if str(r.get("light") or "") == light]
        by_light[light] = _bucket_stats(sub, verdicts)

    by_visual: dict[str, dict[str, Any]] = {}
    for vst in ("PASS", "REPAIRED", "UNRESOLVED"):
        sub = [r for r in records if str((r.get("visual_review") or {}).get("status") or "") == vst]
        by_visual[vst] = _bucket_stats(sub, verdicts)

    return {
        "store_dir": str(base),
        "verdicts_file": str(base / VERDICTS_FILENAME),
        "blind60": _bucket_stats(blind_recs, verdicts),
        "all373": _bucket_stats(records, verdicts),
        "by_tier": by_tier,
        "by_light": by_light,
        "by_visual_status": by_visual,
    }


def query_v23_data(
    v23_dir: str | Path,
    *,
    mode: str = "blind60",
    paper: str = "",
    tier: str = "",
    light: str = "",
    status: str = "",
) -> dict[str, Any]:
    """Return filtered v2.3 cards, filter facets, existing verdicts, and live stats."""
    base = guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = load_v23_bundle(base)
    blind_keys = list(blind_meta.get("record_keys") or [])
    blind_set = set(blind_keys)
    by_key = {str(r.get("record_key") or ""): r for r in records}

    q_mode = (mode or "blind60").strip().lower()
    if q_mode not in {"blind60", "all373"}:
        q_mode = "blind60"

    if q_mode == "blind60":
        pool = [by_key[k] for k in blind_keys if k in by_key]
    else:
        pool = list(records)

    paper_f = (paper or "").strip()
    tier_f = (tier or "").strip()
    light_f = (light or "").strip().upper()
    status_f = (status or "").strip().upper()

    filtered = []
    for rec in pool:
        if paper_f and paper_f != "all" and rec.get("paper_id") != paper_f:
            continue
        if tier_f and tier_f != "all" and str(rec.get("record_tier") or "unknown") != tier_f:
            continue
        if light_f and light_f != "ALL" and str(rec.get("light") or "").upper() != light_f:
            continue
        vst = str((rec.get("visual_review") or {}).get("status") or "UNRESOLVED").upper()
        if status_f and status_f != "ALL" and vst != status_f:
            continue
        filtered.append(rec)

    cards = [_card_from_record(r, in_blind=(str(r.get("record_key") or "") in blind_set)) for r in filtered]
    papers = sorted({str(r.get("paper_id") or "") for r in records if r.get("paper_id")})
    tiers = sorted({str(r.get("record_tier") or "unknown") for r in records})

    return {
        "schema": "chemex.v23-workbench-data.v1",
        "mode": q_mode,
        "filters": {
            "paper": paper_f or "all",
            "tier": tier_f or "all",
            "light": light_f or "ALL",
            "status": status_f or "ALL",
        },
        "facets": {
            "papers": papers,
            "tiers": tiers,
            "lights": ["RED", "YELLOW", "GREEN"],
            "statuses": ["UNRESOLVED", "REPAIRED", "PASS"],
        },
        "blind_meta": {
            "seed": blind_meta.get("seed"),
            "total": len(blind_keys),
            "strata": blind_meta.get("strata") or {},
        },
        "cards": cards,
        "verdicts": verdicts,
        "stats": compute_v23_stats(base),
        "isolation": {
            "verdicts_file": str(base / VERDICTS_FILENAME),
            "production_db_touched": False,
            "legacy_answers_touched": False,
        },
    }


def save_v23_verdict(v23_dir: str | Path, body: dict[str, Any]) -> dict[str, Any]:
    """Validate and atomically persist one human verdict to ``v23_human_verdicts.json``."""
    base = guard_v23_dir(v23_dir)
    records, blind_meta, verdicts = load_v23_bundle(base)
    blind_set = set(blind_meta.get("record_keys") or [])
    rk = str(body.get("record_key") or body.get("reaction_id") or "").strip()
    rec = next((r for r in records if r.get("record_key") == rk), None)
    if not rk or rec is None:
        raise V23StoreError(f"Unknown record_key: {rk!r}", status=404)

    try:
        code = int(body.get("error_code"))
    except (TypeError, ValueError) as exc:
        raise V23StoreError("error_code must be an integer 1..5", status=400) from exc
    if code not in ERROR_CODE_META:
        raise V23StoreError(f"error_code must be 1..5, got {code}", status=400)
    if code == 1 and rk in verdicts:
        from chemex.workbench.compound_identity import collapsed_isomers
        structure = ((verdicts[rk] or {}).get("reviewed_payload") or {}).get("structure") or {}
        if collapsed_isomers(rec, structure):
            raise V23StoreError("产物异构体重复或缺失，请对照原文修正结构后再确认。", status=409)

    label, verdict_str = ERROR_CODE_META[code]
    note = str(body.get("note") or "")[:2000]
    ts = datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")
    entry = {
        "record_key": rk,
        "reaction_id": rk,
        "error_code": code,
        "label": label,
        "verdict": verdict_str,
        "structure_2d_correct": code in _CODES_2D_CORRECT,
        "stereo_correct": code in _CODES_STEREO_CORRECT,
        "in_blind_60": rk in blind_set,
        "note": note,
        "ts": ts,
    }
    verdicts[rk] = entry
    _atomic_write_json(base / VERDICTS_FILENAME, verdicts)
    return {
        "ok": True,
        "verdict": entry,
        "answer": entry,
        "stats": compute_v23_stats(base),
    }
