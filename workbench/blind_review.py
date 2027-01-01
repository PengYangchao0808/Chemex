"""Workbench-side blind-review state, packet, image, answer and export I/O.
Pure classification/sampling is in engine.blind_sample; HTTP/CLI is scripts.p6c_blind_review.
"""
from __future__ import annotations
import hashlib
import json
import math
import os
import sys
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from chemex import paths
from chemex.engine import blind_sample
from chemex.engine.blind_sample import (
    DEFAULT_HIGHRISK_N, DEFAULT_RANDOM_N, DEFAULT_SEED, GREEN, RED, YELLOW,
    _normalize_tier, as_float, build_graph_maps, classify_blind_unit, find_graph,
    highrisk_flags, select_cards, unit_outcome,
)
from chemex.paths import p6c_state_dir, state_root

ROOT = paths.ROOT
DEFAULT_STATE_ROOT = state_root()
DEFAULT_OUT_DIR = p6c_state_dir() / "blind_review_all10"
TEMPLATE_PATH = ROOT / "code" / "chemex" / "workbench" / "static" / "p6c_blind_review.html"

PACKET_SCHEMA = "chemex.p6c-blind-review.packet.v1"
MANIFEST_SCHEMA = "chemex.p6c-blind-review.manifest.v1"
EXPORTS_SCHEMA = "chemex.p6c-blind-review.exports.v1"

ERROR_CODE_LABELS = {
    1: "全对",
    2: "骨架或官能团错",
    3: "立体构型错",
    4: "跳步中间体错",
    5: "条件产率错",
}
VERDICT_BY_CODE = {1: "correct", 2: "wrong", 3: "wrong", 4: "wrong", 5: "wrong"}
HUMAN_RESULT_BY_CODE = {1: "correct", 2: "incorrect", 3: "incorrect", 4: "incorrect", 5: "unsure"}
STRUCTURE_CORRECT_BY_CODE = {1: True, 2: False, 3: False, 4: False, 5: True}

PROTECTED_OUT_DIRS = (
    ROOT / "data" / "reactions",
    ROOT / "data" / "literature" / "registry",
    ROOT / "data" / "exports",
    ROOT / "code" / "chemex",
)
_MAX_NOTE = 2000

def _utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _json_text(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def _read_json(path: str | Path) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _read_json_if_exists(path: str | Path) -> Any:
    p = Path(path)
    if not p.is_file():
        return None
    return _read_json(p)


def _write_text_if_changed(path: str | Path, text: str) -> bool:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    if p.is_file():
        try:
            if p.read_text(encoding="utf-8") == text:
                return False
        except OSError:
            pass
    tmp = p.with_name(p.name + ".tmp")
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)
    os.replace(tmp, p)
    return True


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def _display_path(path: str | Path) -> str:
    p = Path(path).expanduser()
    try:
        return p.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except Exception:
        return str(p.resolve())


def _quote_arg(value: str) -> str:
    return "\"" + str(value).replace("\"", "\\\"") + "\""


_TRIAGE_WORD_RE = re.compile(r"(?<![A-Za-z])(GREEN|YELLOW|RED)(?![A-Za-z])")


def _safe_text(value: Any, limit: int = 400) -> str:
    """Stringify and strip machine triage colour words (prevents anchoring)."""
    if value is None:
        return ""
    if isinstance(value, (dict, list, tuple)):
        s = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    else:
        s = str(value)
    s = " ".join(s.split())
    s = _TRIAGE_WORD_RE.sub("…", s)
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _clean_text(value: Any, limit: int = 1200) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _clean_value(value: Any, *, depth: int = 0) -> Any:
    """Make an arbitrary state value JSON-safe and bounded for the packet."""
    if depth > 4:
        return _clean_text(value, 160)
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return value
    if isinstance(value, str):
        return _clean_text(value, 800)
    if isinstance(value, Mapping):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(value.items()):
            if i >= 24:
                break
            out[str(k)] = _clean_value(v, depth=depth + 1)
        return out
    if isinstance(value, (list, tuple, set)):
        seq = list(value)
        items = [_clean_value(v, depth=depth + 1) for v in seq[:16]]
        if len(seq) > 16:
            items.append(f"… (+{len(seq) - 16} more)")
        return items
    return _clean_text(value, 200)
def guard_out_dir(out_dir: str | Path, state_roots: Sequence[str | Path]) -> Path:
    """Resolve out_dir and refuse state/production/code locations."""
    out = Path(out_dir).expanduser()
    if not out.is_absolute():
        out = Path.cwd() / out
    out = out.resolve()
    if out.exists() and not out.is_dir():
        raise ValueError(f"--out must be a directory, not a file: {out}")
    protected: list[tuple[Path, str]] = [(p, "protected production/code directory") for p in PROTECTED_OUT_DIRS]
    for raw in state_roots:
        rp = Path(str(raw)).expanduser()
        if not rp.is_absolute():
            rp = Path.cwd() / rp
        protected.append((rp.resolve(), "state root"))
    for parent, label in protected:
        if parent == ROOT / "data" / "reactions" and out == DEFAULT_OUT_DIR and label != "state root":
            continue
        if _is_within(out, parent):
            raise ValueError(f"--out must not be inside a {label}: {parent} (got {out})")
    return out


def discover_state_dirs(state_roots: Sequence[str | Path]) -> list[Path]:
    """Resolve state roots to paper state directories containing state.json."""
    found: list[Path] = []
    seen: set[Path] = set()
    for raw in state_roots:
        p = Path(str(raw)).expanduser()
        if not p.is_absolute():
            p = Path.cwd() / p
        p = p.resolve()
        if not p.exists():
            raise FileNotFoundError(f"state root not found: {raw}")
        if p.is_file():
            if p.name != "state.json":
                raise ValueError(f"state root file must be state.json: {p}")
            candidates = [p.parent]
        elif (p / "state.json").is_file():
            candidates = [p]
        else:
            candidates = sorted(
                [c for c in p.iterdir() if c.is_dir() and (c / "state.json").is_file()],
                key=lambda c: c.name,
            )
        if not candidates:
            raise FileNotFoundError(f"no state.json found under state root: {raw}")
        for cand in candidates:
            resolved = cand.resolve()
            if resolved not in seen:
                seen.add(resolved)
                found.append(resolved)
    return found


def load_state_units(state_roots: Sequence[str | Path]) -> tuple[list[dict[str, Any]], list[str], list[Path]]:
    """Read state.json files only and return (unit records, warnings, state dirs)."""
    state_dirs = discover_state_dirs(state_roots)
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen_keys: set[tuple[str, str]] = set()
    seen_rids: set[str] = set()
    order = 0
    for sd in state_dirs:
        state_path = sd / "state.json"
        try:
            state = _read_json(state_path)
        except Exception as exc:
            raise ValueError(f"failed to read state.json at {state_path}: {exc}") from exc
        if not isinstance(state, Mapping):
            warnings.append(f"state_not_mapping:{state_path}")
            continue
        meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
        paper_id = str(state.get("paper_id") or sd.name)
        units = state.get("units") or []
        if not isinstance(units, list):
            warnings.append(f"units_not_list:{state_path}")
            continue
        for idx, unit in enumerate(units):
            if not isinstance(unit, Mapping):
                continue
            uid = str(unit.get("unit_uid") or "").strip()
            label = str(unit.get("label") or unit.get("product_label") or uid or f"unit-{idx + 1}")
            if not uid:
                uid = hashlib.sha256(f"{paper_id}|{label}".encode("utf-8")).hexdigest()[:16]
            key = (paper_id, uid)
            if key in seen_keys:
                warnings.append(f"duplicate_unit_skipped:{paper_id}:{uid}")
                continue
            seen_keys.add(key)
            rid = f"{paper_id}:{label}"
            if rid in seen_rids:
                n = 2
                while f"{rid}#{n}" in seen_rids:
                    n += 1
                rid = f"{rid}#{n}"
            seen_rids.add(rid)
            records.append({
                "reaction_id": rid,
                "unit_uid": uid,
                "paper_id": paper_id,
                "label": label,
                "product_label": unit.get("product_label"),
                "unit": unit,
                "meta": meta,
                "state_dir": str(sd),
                "order": order,
            })
            order += 1
    if not records:
        raise ValueError("no units found in the given P6-C state roots: " + ", ".join(str(r) for r in state_roots))
    return records, warnings, state_dirs
def _resolve_asset(raw: Any, state_dir: str) -> Path | None:
    if raw is None:
        return None
    s = str(raw).strip()
    if not s:
        return None
    p = Path(s).expanduser()
    if p.is_absolute():
        return p
    for base in (Path(state_dir), ROOT, Path.cwd()):
        cand = base / p
        if cand.is_file():
            return cand
    return Path(state_dir) / p


_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".svg"}


def _prepare_images(rec: Mapping[str, Any], images_dir: Path) -> tuple[dict[str, str], list[str]]:
    unit = rec["unit"]
    out: dict[str, str] = {}
    warnings: list[str] = []
    for kind, key in (("compare", "compare_image"), ("crop", "crop_path")):
        raw = unit.get(key)
        if not raw and kind == "crop":
            sid = str(unit.get("scheme_id") or "")
            if re.fullmatch(r"(scheme|table)-[0-9]+", sid):
                crop = Path(rec["state_dir"]) / (sid.split("-")[0] + "_crops") / (sid + ".png")
                if crop.is_file():
                    raw = crop
        if not raw:
            continue
        src = _resolve_asset(raw, str(rec["state_dir"]))
        if src is None or not src.is_file():
            warnings.append(f"missing_{kind}_image:{rec['reaction_id']}:{raw}")
            continue
        try:
            data = src.read_bytes()
        except OSError as exc:
            warnings.append(f"unreadable_{kind}_image:{rec['reaction_id']}:{exc}")
            continue
        suffix = (src.suffix or ".png").lower()
        if suffix not in _IMAGE_SUFFIXES:
            suffix = ".png"
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", f"{rec['paper_id']}__{rec['label']}__{kind}").strip("_")[:80]
        digest = hashlib.sha256(data).hexdigest()[:10]
        dest_name = f"{digest}__{safe}{suffix}"
        dest = images_dir / dest_name
        images_dir.mkdir(parents=True, exist_ok=True)
        if not (dest.is_file() and dest.read_bytes() == data):
            dest.write_bytes(data)
        out[kind] = f"images/{dest_name}"
    if "compare" not in out and "crop" in out and unit.get("product_smiles"):
        # A product-only diagram is not a visual verification or a Ketcher overlay.
        from rdkit import Chem
        from rdkit.Chem.Draw import rdMolDraw2D
        mol = Chem.MolFromSmiles(str(unit["product_smiles"]))
        if mol is not None:
            draw = rdMolDraw2D.MolDraw2DCairo(780, 460)
            draw.DrawMolecule(mol, legend="Candidate product (RDKit)")
            draw.FinishDrawing()
            data = draw.GetDrawingText()
            name = hashlib.sha256(data).hexdigest()[:16] + "__candidate.png"
            dest = images_dir / name
            if not dest.is_file():
                dest.write_bytes(data)
            out.update(compare="images/" + name, renderer="rdkit_product")
    return out, warnings


def summarize_step_verify(unit: Mapping[str, Any]) -> dict[str, Any]:
    return blind_sample.summarize_step_verify(unit, safe_text=_safe_text)


def summarize_hrms(unit: Mapping[str, Any]) -> dict[str, Any]:
    return blind_sample.summarize_hrms(unit, clean_text=_clean_text, clean_value=_clean_value)


def _normalize_conditions(unit: Mapping[str, Any]) -> dict[str, Any]:
    raw = unit.get("conditions")
    if isinstance(raw, Mapping):
        out: dict[str, Any] = {}
        for i, (k, v) in enumerate(raw.items()):
            if i >= 24:
                break
            out[str(k)] = _clean_value(v)
        return out
    if isinstance(raw, str) and raw.strip():
        return {"conditions_raw": _clean_text(raw, 1200)}
    return {}


def _int_or_none(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value) and value.is_integer():
        return int(value)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value.strip())
    return None


def _build_reaction_path(rec: Mapping[str, Any], graph: Mapping[str, Any], outcome: str | None) -> dict[str, Any]:
    unit = rec["unit"]
    gid = unit.get("graph_id") or unit.get("scheme_id") or graph.get("graph_id")
    topo = unit.get("scheme_topology") or graph.get("topology")
    caption = graph.get("caption") or graph.get("title")
    yield_raw = unit.get("yield_raw")
    yield_raw_s = _clean_text(yield_raw, 80) if yield_raw is not None and str(yield_raw).strip() else None
    product_label = unit.get("product_label")
    return {
        "unit_label": rec["label"],
        "product_label": _clean_text(product_label, 120) if product_label is not None else None,
        "graph_id": str(gid) if gid is not None else None,
        "graph_caption": _clean_text(caption, 400) if caption is not None else None,
        "scheme_topology": str(topo) if topo is not None else None,
        "arrow_id": str(unit.get("arrow_id")) if unit.get("arrow_id") is not None else None,
        "step_index": _int_or_none(unit.get("step_index")),
        "reactant_labels": [str(x) for x in (unit.get("reactant_labels") or [])][:12],
        "conditions": _normalize_conditions(unit),
        "yield": {"raw": yield_raw_s, "percent": as_float(unit.get("yield_percent"))},
        "reaction_outcome": outcome,
    }


def _make_packet_card(index: int, rec: Mapping[str, Any], images: Mapping[str, str],
                      graph: Mapping[str, Any], classified: Mapping[str, Any]) -> dict[str, Any]:
    unit = rec["unit"]
    outcome = unit_outcome(unit) or classified.get("reaction_outcome")
    tier = _normalize_tier(unit.get("provenance_tier"))
    product_label = unit.get("product_label")
    return {
        "index": index,
        "reaction_id": rec["reaction_id"],
        "paper_id": rec["paper_id"],
        "label": rec["label"],
        "product_label": _clean_text(product_label, 120) if product_label is not None else None,
        "compare_image": images.get("compare"),
        **({"renderer": images["renderer"]} if images.get("renderer") else {}),
        "crop_image": images.get("crop"),
        "reaction_path": _build_reaction_path(rec, graph, outcome),
        "step_verify": summarize_step_verify(unit),
        "hrms": summarize_hrms(unit),
        "provenance_tier": tier,
        "review_status": "待盲检",
    }


def _make_manifest_card(index: int, rec: Mapping[str, Any], layer: str, reasons: Sequence[str],
                        score: int, classified: Mapping[str, Any], images: Mapping[str, str]) -> dict[str, Any]:
    unit = rec["unit"]
    rs = unit.get("reactant_smiles") or []
    if isinstance(rs, str):
        rs = [rs]
    if not isinstance(rs, (list, tuple)):
        rs = []
    reactant_smiles = [str(x) for x in rs if x]
    ps = unit.get("product_smiles")
    product_smiles = str(ps) if ps else None
    tier = _normalize_tier(unit.get("provenance_tier"))
    product_label = unit.get("product_label")
    light = str(classified.get("light") or "")
    return {
        "index": index,
        "reaction_id": rec["reaction_id"],
        "unit_uid": rec["unit_uid"],
        "paper_id": rec["paper_id"],
        "label": rec["label"],
        "product_label": _clean_text(product_label, 120) if product_label is not None else None,
        "layer": layer,
        "selection_reasons": list(reasons),
        "priority_score": int(score),
        "triage": light,
        "triage_reasons": [str(x) for x in (classified.get("reasons") or [])],
        "triage_source": classified.get("source"),
        "machine_pass": light == GREEN,
        "positive": bool(classified.get("positive", light == GREEN)),
        "provenance_tier": tier,
        "legacy_cache": bool(unit.get("legacy_cache")),
        "reactant_smiles": reactant_smiles,
        "product_smiles": product_smiles,
        "compare_image": images.get("compare"),
        **({"renderer": images["renderer"]} if images.get("renderer") else {}),
        "crop_image": images.get("crop"),
    }


def _state_root_display(raw: str) -> str:
    p = Path(str(raw)).expanduser()
    if not p.is_absolute():
        return str(raw).replace("\\", "/")
    try:
        return p.resolve().relative_to(Path.cwd().resolve()).as_posix()
    except Exception:
        return str(p.resolve())


def build_acceptance_info(state_roots: Sequence[str], out_dir: Path) -> dict[str, Any]:
    gold = _display_path(out_dir / "gold.json")
    sample = _display_path(out_dir / "sample.json")
    highrisk = _display_path(out_dir / "highrisk_sample.json")
    answers = _display_path(out_dir / "answers.json")
    parts = [r".\.venv\Scripts\python.exe" if os.name == "nt" else _quote_arg(sys.executable), "-m", "chemex.scripts.p6_acceptance"]
    for raw in state_roots:
        parts.extend(["--state-root", _quote_arg(_state_root_display(raw))])
    parts.extend(["--gold", _quote_arg(gold), "--sample", _quote_arg(sample)])
    return {
        "command": " ".join(parts),
        "gold": gold,
        "sample": sample,
        "highrisk_sample": highrisk,
        "answers": answers,
        "notes": [
            "p6_acceptance 只读：仅读取 P6-C state 与显式 gold/sample 生成验收报告；不会解锁或写 state，human_confirmed 始终为 false。",
            "sample.json 只包含随机层已答、machine_pass=true（GREEN）的条目，用于假通过率；高危层单独写入 highrisk_sample.json，不混入随机层率。",
            "error_code 5（条件/产率错）在 sample 中记为 unsure（不是结构假通过；p6_gate 仍按保守口径计入 effective_false_pass_count），在 gold 中结构记为 correct；2/3/4 记为结构错，1 记为 correct。",
            "跳过/未答的卡不写入 sample/gold，会减少样本量；随机层已答样本量不足 20 时 p6_acceptance 按硬门禁 fail-closed。",
            "gold.json 来自已答卡片的两类结构槽位（reactant/product），包含随机层与高危层，每条记录带 layer 便于下游分层。",
        ],
    }


# ---------------------------------------------------------------------------
# Build: packet + manifest + images + index.html (idempotent; answers kept)
# ---------------------------------------------------------------------------

def build_review(state_roots: Sequence[str | Path] | None = None, out_dir: str | Path | None = None, *,
                 seed: int = DEFAULT_SEED, random_n: int = DEFAULT_RANDOM_N,
                 highrisk_n: int = DEFAULT_HIGHRISK_N,
                 template_path: str | Path | None = None) -> dict[str, Any]:
    """Build (or idempotently rebuild) the blind-review packet in out_dir."""
    if int(random_n) < 0 or int(highrisk_n) < 0:
        raise ValueError("--random-n and --highrisk-n must be non-negative")
    seed = int(seed)
    random_n = int(random_n)
    highrisk_n = int(highrisk_n)
    roots_in = [str(r) for r in (state_roots if state_roots else [DEFAULT_STATE_ROOT])]
    out = guard_out_dir(out_dir if out_dir is not None else DEFAULT_OUT_DIR, roots_in)
    records, load_warnings, state_dirs = load_state_units(roots_in)
    cls_by_rid: dict[str, dict[str, Any]] = {}
    for rec in records:
        cls_by_rid[rec["reaction_id"]] = classify_blind_unit(rec["unit"], rec["meta"])
    random_sel, highrisk_sel, random_info, highrisk_info = select_cards(
        records, cls_by_rid, seed=seed, random_n=random_n, highrisk_n=highrisk_n,
    )
    out.mkdir(parents=True, exist_ok=True)
    images_dir = out / "images"
    graph_maps = build_graph_maps(records)
    warnings: list[str] = list(load_warnings)
    entries: list[dict[str, Any]] = []
    for rec in random_sel:
        entries.append({"rec": rec, "layer": "random", "reasons": ["random_green_sample"], "score": 0})
    for sel in highrisk_sel:
        entries.append({"rec": sel["rec"], "layer": "highrisk", "reasons": list(sel["reasons"]), "score": int(sel["score"])})
    packet_cards: list[dict[str, Any]] = []
    manifest_cards: list[dict[str, Any]] = []
    for i, entry in enumerate(entries, start=1):
        rec = entry["rec"]
        rid = rec["reaction_id"]
        images, img_warnings = _prepare_images(rec, images_dir)
        warnings.extend(img_warnings)
        graph = find_graph(rec, graph_maps.get(str(rec["paper_id"]), {}))
        cls = cls_by_rid[rid]
        packet_cards.append(_make_packet_card(i, rec, images, graph, cls))
        manifest_cards.append(_make_manifest_card(i, rec, entry["layer"], entry["reasons"], entry["score"], cls, images))
    pid_src = {
        "cards": packet_cards,
        "random_ids": [r["reaction_id"] for r in random_sel],
        "highrisk_ids": [s["rec"]["reaction_id"] for s in highrisk_sel],
        "seed": seed, "random_n": random_n, "highrisk_n": highrisk_n,
    }
    packet_id = hashlib.sha256(_canonical_json(pid_src).encode("utf-8")).hexdigest()[:16]
    light_counts = Counter(str(c.get("light")) for c in cls_by_rid.values())
    flag_counts: Counter[str] = Counter()
    for rec in records:
        for flag in highrisk_flags(rec, cls_by_rid[rec["reaction_id"]]):
            flag_counts[flag["code"]] += 1
    acceptance = build_acceptance_info(roots_in, out)
    now = _utc_now()
    packet_path = out / "blind_packet.json"
    manifest_path = out / "manifest.json"
    packet_rest: dict[str, Any] = {
        "schema": PACKET_SCHEMA,
        "packet_id": packet_id,
        "total": len(packet_cards),
        "cards": packet_cards,
        "answer_scale": [{"code": c, "label": ERROR_CODE_LABELS[c]} for c in sorted(ERROR_CODE_LABELS)],
        "acceptance": acceptance,
        "notes": [
            "盲检页不展示机器分诊结论；每张卡仅呈现原图/Ketcher 回画、反应路径、step-verify 摘要、HRMS 偏差与 provenance tier。",
            "答案通过 /api/save 写入 blind_review/answers.json，并派生 gold.json / sample.json / highrisk_sample.json。",
        ],
    }
    def stamped(path, content):
        try:
            previous = _read_json_if_exists(path)
        except (OSError, ValueError):
            previous = None
        timestamp = now
        if isinstance(previous, dict):
            old_timestamp = previous.pop("generated_at", None)
            if previous == content and old_timestamp:
                timestamp = str(old_timestamp)
        return {"schema": content["schema"], "packet_id": packet_id, "generated_at": timestamp, **content}

    packet = stamped(packet_path, packet_rest)
    by_triage = {GREEN: int(light_counts.get(GREEN, 0)), YELLOW: int(light_counts.get(YELLOW, 0)), RED: int(light_counts.get(RED, 0))}
    manifest_rest: dict[str, Any] = {
        "schema": MANIFEST_SCHEMA,
        "packet_id": packet_id,
        "seed": seed,
        "state_roots": roots_in,
        "state_dirs": [str(s) for s in state_dirs],
        "counts": {
            "units_total": len(records),
            "by_triage": by_triage,
            "random_selected": len(random_sel),
            "highrisk_selected": len(highrisk_sel),
        },
        "random": random_info,
        "highrisk": highrisk_info,
        "highrisk_flag_counts": dict(sorted(flag_counts.items())),
        "cards": manifest_cards,
        "warnings": warnings,
    }
    manifest = stamped(manifest_path, manifest_rest)
    existing_answers = load_answers_file(out)
    if existing_answers:
        previous = load_manifest(out)
        if previous.get("packet_id") != packet_id or previous["cards"] != manifest_cards:
            raise SaveError("Stale answers: build the changed packet in a separate directory", 409)
    tpl = Path(template_path) if template_path is not None else TEMPLATE_PATH
    if not tpl.is_file():
        raise FileNotFoundError(f"HTML template not found: {tpl}")
    from chemex.workbench.assets import asset_text
    template_text = asset_text(tpl.name) if tpl == TEMPLATE_PATH else tpl.read_text(encoding="utf-8")
    changed = {
        "blind_packet.json": _write_text_if_changed(packet_path, _json_text(packet)),
        "manifest.json": _write_text_if_changed(manifest_path, _json_text(manifest)),
        "index.html": _write_text_if_changed(out / "index.html", template_text),
    }
    if existing_answers:
        _write_exports(out, compute_exports(manifest, existing_answers))
    return {
        "ok": True,
        "out_dir": str(out),
        "packet_id": packet_id,
        "generated_at": packet["generated_at"],
        "total": len(packet_cards),
        "random": random_info,
        "highrisk": highrisk_info,
        "counts": manifest_rest["counts"],
        "warnings": warnings,
        "changed": changed,
        "answers_loaded": len(existing_answers),
        "exports_refreshed": bool(existing_answers),
        "acceptance_command": acceptance["command"],
    }


class SaveError(ValueError):
    """Validation or persistence error for /api/save (carries an HTTP status)."""

    def __init__(self, message: str, status: int = 400) -> None:
        super().__init__(message)
        self.message = str(message)
        self.status = int(status)


def _norm_error_code(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        n = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        n = int(value)
    elif isinstance(value, str) and value.strip().isdigit():
        n = int(value.strip())
    else:
        return None
    return n if n in ERROR_CODE_LABELS else None


def validate_answer_item(item: Any, card_by_rid: Mapping[str, Mapping[str, Any]], ts: str) -> dict[str, Any]:
    if not isinstance(item, Mapping):
        raise SaveError("answer must be a JSON object", 400)
    rid = str(item.get("reaction_id") or "").strip()
    if not rid:
        raise SaveError("missing reaction_id", 400)
    card = card_by_rid.get(rid)
    if card is None:
        raise SaveError(f"unknown reaction_id: {rid}", 400)
    code = _norm_error_code(item.get("error_code"))
    if code is None:
        raise SaveError("error_code must be an integer 1-5", 400)
    derived = VERDICT_BY_CODE[code]
    verdict_in = item.get("verdict")
    if verdict_in is None or str(verdict_in).strip() == "":
        verdict = derived
    else:
        verdict = str(verdict_in).strip().lower()
        if verdict not in {"correct", "wrong"}:
            raise SaveError("verdict must be correct or wrong", 400)
        if verdict != derived:
            raise SaveError(f"verdict {verdict!r} conflicts with error_code {code} (expected {derived!r})", 400)
    note_raw = item.get("note", "")
    if note_raw is None:
        note = ""
    elif isinstance(note_raw, str):
        note = note_raw.strip()
    else:
        raise SaveError("note must be a string", 400)
    if len(note) > _MAX_NOTE:
        raise SaveError(f"note exceeds {_MAX_NOTE} characters", 400)
    return {
        "reaction_id": rid,
        "label": card.get("label"),
        "paper_id": card.get("paper_id"),
        "layer": card.get("layer"),
        "verdict": verdict,
        "error_code": code,
        "note": note,
        "ts": ts,
    }


def load_manifest(out_dir: str | Path) -> dict[str, Any]:
    mp = Path(out_dir) / "manifest.json"
    if not mp.is_file():
        raise SaveError(f"blind review not built yet (missing {mp}); run --build first", 409)
    try:
        manifest = _read_json(mp)
    except Exception as exc:
        raise SaveError(f"manifest.json unreadable: {exc}", 500) from exc
    if not isinstance(manifest, Mapping) or not isinstance(manifest.get("cards"), list):
        raise SaveError("manifest.json is invalid", 500)
    return dict(manifest)


def load_answers_file(out_dir: str | Path) -> list[dict[str, Any]]:
    ap = Path(out_dir) / "answers.json"
    if not ap.is_file():
        return []
    try:
        data = _read_json(ap)
    except Exception as exc:
        raise SaveError(f"existing answers.json is invalid; refusing to overwrite: {exc}", 500) from exc
    if not isinstance(data, list):
        raise SaveError("existing answers.json must be a JSON list; refusing to overwrite", 500)
    return [dict(a) for a in data if isinstance(a, Mapping)]


def _progress(manifest: Mapping[str, Any], answers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    cards = [c for c in (manifest.get("cards") or []) if isinstance(c, Mapping)]
    card_ids = {str(c.get("reaction_id")) for c in cards}
    ans_map = {str(a.get("reaction_id")): a for a in answers if isinstance(a, Mapping)}
    random_cards = [c for c in cards if c.get("layer") == "random"]
    highrisk_cards = [c for c in cards if c.get("layer") == "highrisk"]
    random_answered = [c for c in random_cards if str(c.get("reaction_id")) in ans_map]
    highrisk_answered = [c for c in highrisk_cards if str(c.get("reaction_id")) in ans_map]
    random_pass_answered = [c for c in random_answered if bool(c.get("machine_pass"))]
    code_counts: Counter[str] = Counter()
    for c in random_answered + highrisk_answered:
        code = _norm_error_code(ans_map[str(c.get("reaction_id"))].get("error_code"))
        if code is not None:
            code_counts[str(code)] += 1
    return {
        "answered": sum(1 for c in cards if str(c.get("reaction_id")) in ans_map),
        "total": len(cards),
        "random_total": len(random_cards),
        "random_answered": len(random_answered),
        "random_machine_pass_answered": len(random_pass_answered),
        "sample_size": len(random_pass_answered),
        "highrisk_total": len(highrisk_cards),
        "highrisk_answered": len(highrisk_answered),
        "error_code_counts": dict(sorted(code_counts.items(), key=lambda kv: int(kv[0]))),
        "orphans": sum(1 for rid in ans_map if rid not in card_ids and rid),
    }


def compute_exports(manifest: Mapping[str, Any], answers: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Derive gold / random sample / high-risk sample from answers and manifest."""
    cards = [c for c in (manifest.get("cards") or []) if isinstance(c, Mapping)]
    ans_map: dict[str, Mapping[str, Any]] = {}
    for a in answers:
        if isinstance(a, Mapping):
            rid = str(a.get("reaction_id") or "").strip()
            if rid:
                ans_map[rid] = a
    gold: list[dict[str, Any]] = []
    sample: list[dict[str, Any]] = []
    highrisk_sample: list[dict[str, Any]] = []
    for card in cards:
        rid = str(card.get("reaction_id") or "")
        ans = ans_map.get(rid)
        if ans is None:
            continue
        code = _norm_error_code(ans.get("error_code"))
        if code is None:
            continue
        verdict = VERDICT_BY_CODE[code]
        human = HUMAN_RESULT_BY_CODE[code]
        structure_correct = STRUCTURE_CORRECT_BY_CODE[code]
        tier = card.get("provenance_tier")
        legacy = bool(card.get("legacy_cache"))
        rs = card.get("reactant_smiles") or []
        if isinstance(rs, str):
            rs = [rs]
        if not isinstance(rs, (list, tuple)):
            rs = []
        react_expected = ".".join(str(x) for x in rs if x) or None
        prod_expected = str(card.get("product_smiles")) if card.get("product_smiles") else None
        note = str(ans.get("note") or "")
        ts = ans.get("ts")
        for role, expected in (("reactant", react_expected), ("product", prod_expected)):
            gold.append({
                "reaction_id": rid,
                "unit_uid": card.get("unit_uid"),
                "paper_id": card.get("paper_id"),
                "layer": card.get("layer"),
                "role": role,
                "verdict": verdict,
                "error_code": code,
                "expected": expected,
                "correct": bool(structure_correct),
                "provenance_tier": tier,
                "legacy_cache": legacy,
                "count": 1,
                "source": "p6c_blind_review",
                "human_blind_result": human,
                "note": note,
                "ts": ts,
            })
        entry = {
            "reaction_id": rid,
            "machine_pass": bool(card.get("machine_pass")),
            "human_blind_result": human,
            "error_code": code,
            "verdict": verdict,
            "layer": card.get("layer"),
            "label": card.get("label"),
            "paper_id": card.get("paper_id"),
            "unit_uid": card.get("unit_uid"),
            "note": note,
            "ts": ts,
        }
        if card.get("layer") == "random":
            if entry["machine_pass"]:
                sample.append(entry)
        elif card.get("layer") == "highrisk":
            highrisk_sample.append(entry)
    return {
        "schema": EXPORTS_SCHEMA,
        "gold": gold,
        "sample": sample,
        "highrisk_sample": highrisk_sample,
    }


def _write_exports(out_dir: str | Path, exports: Mapping[str, Any]) -> None:
    out = Path(out_dir)
    _write_text_if_changed(out / "gold.json", _json_text(exports["gold"]))
    _write_text_if_changed(out / "sample.json", _json_text(exports["sample"]))
    _write_text_if_changed(out / "highrisk_sample.json", _json_text(exports["highrisk_sample"]))


def save_answer(out_dir: str | Path, payload: Any, *, now: str | None = None) -> dict[str, Any]:
    """Validate, merge and persist one/bulk blind-review answers, then export.

    Writes only inside out_dir: answers.json (prior answers preserved, orphans
    kept), gold.json, sample.json and highrisk_sample.json.
    """
    out = Path(out_dir).expanduser().resolve()
    manifest = load_manifest(out)
    cards = [c for c in manifest["cards"] if isinstance(c, Mapping)]
    card_by_rid = {str(c.get("reaction_id")): c for c in cards}
    existing = load_answers_file(out)
    ts = now or _utc_now()
    single = False
    if isinstance(payload, Mapping) and "answers" in payload and "reaction_id" not in payload:
        items = payload.get("answers")
        if not isinstance(items, list):
            raise SaveError("answers must be a list", 400)
    elif isinstance(payload, list):
        items = payload
    else:
        items = [payload]
        single = True
    if not items:
        raise SaveError("no answers supplied", 400)
    if len(items) > 10000:
        raise SaveError("too many answers in one request", 400)
    for item in [payload, *items]:
        if isinstance(item, Mapping) and item.get("packet_id", manifest["packet_id"]) != manifest["packet_id"]:
            raise SaveError("Stale blind-review packet. Reload before saving.", 409)
    saved = [validate_answer_item(item, card_by_rid, ts) for item in items]
    by_rid: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for a in existing:
        rid = str(a.get("reaction_id") or "")
        if not rid:
            continue
        if rid not in by_rid:
            order.append(rid)
        by_rid[rid] = dict(a)
    for rec in saved:
        rid = rec["reaction_id"]
        if rid not in by_rid:
            order.append(rid)
        by_rid[rid] = rec
    card_order = [str(c.get("reaction_id")) for c in cards]
    final: list[dict[str, Any]] = []
    used: set[str] = set()
    for rid in card_order:
        if rid in by_rid and rid not in used:
            final.append(by_rid[rid])
            used.add(rid)
    for rid in order:
        if rid not in used and rid in by_rid:
            final.append(by_rid[rid])
            used.add(rid)
    answers_path = out / "answers.json"
    answers_text = _json_text(final)
    _write_text_if_changed(answers_path, answers_text)
    exports = compute_exports(manifest, final)
    _write_exports(out, exports)
    progress = _progress(manifest, final)
    result: dict[str, Any] = {
        "ok": True,
        "saved": saved,
        "answers_count": len(final),
        "progress": progress,
        "gold_records": len(exports["gold"]),
        "sample_size": len(exports["sample"]),
        "highrisk_sample_size": len(exports["highrisk_sample"]),
        "exports": {
            "answers": str(answers_path),
            "gold": str(out / "gold.json"),
            "sample": str(out / "sample.json"),
            "highrisk_sample": str(out / "highrisk_sample.json"),
        },
    }
    if single:
        result["answer"] = saved[0]
    return result


def packet_for_client(out_dir: str | Path) -> dict[str, Any]:
    """Return the sanitised packet merged with existing answers and progress."""
    out = Path(out_dir).expanduser().resolve()
    packet_path = out / "blind_packet.json"
    if not packet_path.is_file():
        raise SaveError(f"blind packet not built (missing {packet_path}); run --build first", 409)
    try:
        packet = _read_json(packet_path)
    except Exception as exc:
        raise SaveError(f"blind_packet.json unreadable: {exc}", 500) from exc
    if not isinstance(packet, Mapping):
        raise SaveError("blind_packet.json is invalid", 500)
    manifest = load_manifest(out)
    if packet.get("packet_id") != manifest.get("packet_id"):
        raise SaveError("Blind-review packet and manifest disagree", 409)
    cards = [c for c in manifest["cards"] if isinstance(c, Mapping)]
    card_ids = {str(c.get("reaction_id")) for c in cards}
    answers = load_answers_file(out)
    ans_map: dict[str, dict[str, Any]] = {}
    for a in answers:
        rid = str(a.get("reaction_id") or "")
        if rid in card_ids:
            ans_map[rid] = {
                "verdict": a.get("verdict"),
                "error_code": _norm_error_code(a.get("error_code")),
                "note": a.get("note") or "",
                "ts": a.get("ts"),
            }
    resp = dict(packet)
    resp["answers"] = ans_map
    resp["answered_count"] = len(ans_map)
    resp["total"] = len(cards)
    resp["progress"] = _progress(manifest, answers)
    return resp


def status_info(out_dir: str | Path) -> dict[str, Any]:
    out = Path(out_dir).expanduser().resolve()
    manifest = load_manifest(out)
    answers = load_answers_file(out)
    cards = [c for c in manifest["cards"] if isinstance(c, Mapping)]
    ans_map = {str(a.get("reaction_id")): a for a in answers if isinstance(a, Mapping)}
    answered = [c for c in cards if str(c.get("reaction_id")) in ans_map]
    unanswered = [c for c in cards if str(c.get("reaction_id")) not in ans_map]
    progress = _progress(manifest, answers)
    answered_items: list[dict[str, Any]] = []
    for c in answered:
        rid = str(c.get("reaction_id"))
        a = ans_map[rid]
        answered_items.append({"reaction_id": rid, "layer": c.get("layer"), "label": c.get("label"), "paper_id": c.get("paper_id"), "error_code": _norm_error_code(a.get("error_code")), "verdict": a.get("verdict"), "note": a.get("note") or ""})
    command = None
    try:
        packet = _read_json_if_exists(out / "blind_packet.json")
        if isinstance(packet, Mapping) and isinstance(packet.get("acceptance"), Mapping):
            command = packet["acceptance"].get("command")
    except Exception:
        command = None
    return {
        "ok": True,
        "out_dir": str(out),
        "packet_id": manifest.get("packet_id"),
        "seed": manifest.get("seed"),
        "total": len(cards),
        "answered": len(answered),
        "unanswered": len(unanswered),
        "progress": progress,
        "answered_ids": [str(c.get("reaction_id")) for c in answered],
        "unanswered_ids": [str(c.get("reaction_id")) for c in unanswered],
        "answered_items": answered_items,
        "acceptance_command": command,
    }
