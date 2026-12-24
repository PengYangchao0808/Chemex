"""ChemEx P6-C single-page blind review tool (build / serve / status).

This tool prepares a blind human review round for the isolated P6-C state:

* 25 GREEN machine-pass reactions sampled at random (all GREEN when fewer than
  25 exist; sample_size < 25 is reported explicitly, never padded), plus
* 12 high-risk reactions (stereo_flag / STEREO_FLAG, INFERRED_BRIDGED,
  multi-step via/skipped intermediates, W2023 T1-03/07/08, W309 30e/30f/39/40/1),
  filled from remaining GREEN/YELLOW with an explicit fill reason.

The random and high-risk layers are disjoint.  The served packet is sanitised:
it never exposes triage light, machine_pass, layer assignment or selection
reasons, so the reviewer is not anchored by the machine conclusion.

Commands (run from the workspace root that contains the chemex package)::

    python -m chemex.scripts.p6c_blind_review --build
    python -m chemex.scripts.p6c_blind_review --serve --port 8770
    python -m chemex.scripts.p6c_blind_review --status

Defaults: state root 02_reactions/p6c_state/skills, output directory
02_reactions/p6c_state/blind_review_all10.  --serve binds loopback only.

Guarantees / boundaries
------------------------
* Read-only on P6-C state: only state.json files are read; state is never
  written.  No production database or production export is opened or written.
* Only the blind_review output directory is written (refused if it lies inside
  a state root or protected production/code directory).
* --serve binds a loopback address only (127.0.0.1 / localhost / ::1);
  /api/save only writes answers.json / gold.json / sample.json /
  highrisk_sample.json in that output directory.
* The tool never unlocks state and never signs human_confirmed.

Answer semantics (error_code 1-5)
---------------------------------
    1  全对                  verdict=correct  human_blind_result=correct    structure correct=True
    2  骨架或官能团错         verdict=wrong    human_blind_result=incorrect  structure correct=False
    3  立体构型错             verdict=wrong    human_blind_result=incorrect  structure correct=False
    4  跳步中间体错           verdict=wrong    human_blind_result=incorrect  structure correct=False
    5  条件/产率错            verdict=wrong    human_blind_result=unsure     structure correct=True

Design notes for exports consumed by chemex.p6_gate / p6_acceptance:

* answers.json  : list of answered cards in manifest order (orphan answers from
  an older manifest are preserved but not exported).
* gold.json     : list of structure gold records, two per answered card (roles
  reactant and product), accepted by p6_gate.compute_structure_accuracy_from_gold
  and `p6_acceptance --gold`.  Code 5 is a conditions/yield error only, so the
  structures stay correct=True in gold.  Codes 2/3/4 mark both structure slots
  of the card incorrect (conservative: the UI has no per-slot correction).
  Both layers are included in gold; every record carries its layer.
* sample.json   : list for `p6_acceptance --sample`; only answered RANDOM-layer
  machine-pass (GREEN) cards.  Error codes 2/3/4 map to incorrect, code 1 to
  correct and code 5 to unsure.  p6_gate counts unsure conservatively inside
  effective_false_pass_count = false_pass_count + unsure_count, but code 5 is
  not a structural false pass.  Skipped cards are not written into the sample
  and therefore reduce sample_size (p6_gate fails closed below 20).
* highrisk_sample.json : the same shape for answered HIGH-RISK cards only; it
  is never mixed into the random-layer false-pass rate.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import ipaddress
import json
import math
import mimetypes
import os
import random
import re
import sys
import threading
from collections import Counter
from collections.abc import Mapping, Sequence
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from chemex.paths import p6c_state_dir, state_root

DEFAULT_STATE_ROOT = state_root()
DEFAULT_OUT_DIR = p6c_state_dir() / "blind_review_all10"
TEMPLATE_PATH = ROOT / "chemex" / "static" / "p6c_blind_review.html"

PACKET_SCHEMA = "chemex.p6c-blind-review.packet.v1"
MANIFEST_SCHEMA = "chemex.p6c-blind-review.manifest.v1"
EXPORTS_SCHEMA = "chemex.p6c-blind-review.exports.v1"

DEFAULT_SEED = 20261220
DEFAULT_RANDOM_N = 25
DEFAULT_HIGHRISK_N = 12
DEFAULT_PORT = 8770
DEFAULT_HOST = "127.0.0.1"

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

# Protected output roots: never write blind-review data into production/code.
PROTECTED_OUT_DIRS = (
    ROOT / "02_reactions",
    ROOT / "00_registry",
    ROOT / "04_exports",
    ROOT / "chemex",
)

# High-risk named targets requested by the P6-C blind-review protocol.
W2023_PAPER_IDS = {"W2023729038", "W2023"}
W2023_TARGETS = ("T1-03", "T1-07", "T1-08")
W309_PAPER_IDS = {"W3091539140", "W309"}
W309_TARGETS = ("30E", "30F", "39", "40", "1")

GREEN, YELLOW, RED = "GREEN", "YELLOW", "RED"
_LIGHTS = {GREEN, YELLOW, RED}
_MAX_NOTE = 2000
_MAX_BODY = 2_000_000


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------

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


def _as_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        return bool(value)
    if isinstance(value, str):
        s = value.strip().lower()
        if s in {"true", "1", "yes", "pass", "passed", "ok"}:
            return True
        if s in {"false", "0", "no", "fail", "failed"}:
            return False
    return None


def _as_float(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        f = float(value)
        return f if math.isfinite(f) else None
    if isinstance(value, str):
        s = value.strip().replace("ppm", "").strip()
        if not s:
            return None
        try:
            f = float(s)
        except ValueError:
            return None
        return f if math.isfinite(f) else None
    return None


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


# ---------------------------------------------------------------------------
# Output guard & loopback validation
# ---------------------------------------------------------------------------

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
        if parent == ROOT / "02_reactions" and out == DEFAULT_OUT_DIR and label != "state root":
            continue
        if _is_within(out, parent):
            raise ValueError(f"--out must not be inside a {label}: {parent} (got {out})")
    return out


def validate_loopback_host(host: str | None) -> str:
    """Return a bindable loopback host or raise ValueError."""
    raw = (host or "").strip()
    if not raw:
        raise ValueError("loopback host required (127.0.0.1, localhost or ::1)")
    low = raw.lower()
    if low == "localhost":
        return "127.0.0.1"
    if low.startswith("[") and low.endswith("]"):
        low = low[1:-1]
    try:
        addr = ipaddress.ip_address(low)
    except ValueError as exc:
        raise ValueError(f"--host must be a loopback address (127.0.0.1, localhost or ::1); got {host!r}") from exc
    if not addr.is_loopback:
        raise ValueError(f"--host must be a loopback address; refusing non-loopback bind {host!r}")
    return str(addr)


# ---------------------------------------------------------------------------
# State loading (read-only)
# ---------------------------------------------------------------------------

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


# ---------------------------------------------------------------------------
# Triage classification (p6c_triage when available, conservative fallback)
# ---------------------------------------------------------------------------

def _load_triage_module() -> Any:
    try:
        return importlib.import_module("chemex.p6c_triage")
    except Exception:
        return None


def _normalize_light(value: Any) -> str | None:
    if isinstance(value, Mapping):
        value = value.get("light") or value.get("triage") or value.get("color")
    if isinstance(value, str):
        s = value.strip().upper()
        if s in _LIGHTS:
            return s
    return None


def _persisted_light(unit: Mapping[str, Any]) -> str | None:
    for key in ("triage_light", "triage"):
        val = unit.get(key)
        light = _normalize_light(val)
        if light:
            return light
    return None


def _normalize_tier(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip().upper().replace("-", "_").replace(" ", "_")
    return s or None


def _normalize_outcome(value: Any) -> str | None:
    if value is None:
        return None
    s = str(value).strip().lower().replace("-", "_").replace(" ", "_")
    return s or None


def _unit_outcome(unit: Mapping[str, Any]) -> str | None:
    raw = unit.get("reaction_outcome")
    if raw is None:
        der = unit.get("derivation")
        if isinstance(der, Mapping):
            raw = der.get("reaction_outcome")
    return _normalize_outcome(raw)


def _hrms_status(unit: Mapping[str, Any]) -> str | None:
    hr = unit.get("hrms_result")
    status = None
    if isinstance(hr, Mapping):
        status = hr.get("status")
    if not status:
        status = unit.get("hrms_status")
    if status is None:
        return None
    s = str(status).strip().upper()
    return s or None


def _bridge_check(unit: Mapping[str, Any]) -> Mapping[str, Any] | None:
    bc = unit.get("bridge_check")
    return bc if isinstance(bc, Mapping) and bc else None


def _step_verify_passed(unit: Mapping[str, Any]) -> bool | None:
    sv = unit.get("step_verify")
    if isinstance(sv, bool):
        return sv
    if not isinstance(sv, Mapping) or not sv:
        return None
    if "passed" in sv:
        b = _as_bool(sv.get("passed"))
        if b is not None:
            return b
    layers = sv.get("layers")
    if isinstance(layers, Mapping) and layers:
        vals = [(_as_bool(v.get("passed")) if isinstance(v, Mapping) else _as_bool(v)) for v in layers.values()]
        if all(v is not None for v in vals):
            return all(v is True for v in vals)
    return None


def _step_failures(unit: Mapping[str, Any]) -> list[str]:
    sv = unit.get("step_verify")
    if isinstance(sv, Mapping):
        fails = sv.get("failures") or []
        if isinstance(fails, (list, tuple)):
            return [str(x) for x in fails]
    return []


def _stereo_flag_detected(unit: Mapping[str, Any]) -> bool:
    if unit.get("stereo_flag") is True:
        return True
    sv = unit.get("step_verify")
    if isinstance(sv, Mapping):
        if sv.get("stereo_flag") is True:
            return True
        if any("STEREO_FLAG" in str(x).upper() for x in (sv.get("failures") or [])):
            return True
        layers = sv.get("layers")
        if isinstance(layers, Mapping):
            sa = layers.get("stereo_audit")
            if isinstance(sa, Mapping) and sa.get("stereo_flag") is True:
                return True
    sa2 = unit.get("stereo_audit")
    if isinstance(sa2, Mapping) and (sa2.get("stereo_flag") is True or sa2.get("text_stereo_hint") is True):
        return True
    for key in ("gap_codes", "gap_history"):
        val = unit.get(key) or []
        seq = val if isinstance(val, (list, tuple)) else [val]
        if any("STEREO_FLAG" in str(x).upper() for x in seq):
            return True
    return False


def _visual_ok(unit: Mapping[str, Any]) -> bool:
    vg = unit.get("visual_gate")
    if isinstance(vg, Mapping) and vg:
        if vg.get("passed") is False or vg.get("ok") is False:
            return False
        verdict = str(vg.get("verdict") or vg.get("status") or "").strip().upper()
        if verdict in {"MATCH", "MATCHED", "PASS", "PASSED", "OK"}:
            return True
    vr = unit.get("visual_review")
    if isinstance(vr, Mapping):
        verdict = str(vr.get("verdict") or "").strip().upper()
        if verdict in {"MATCH", "MATCHED", "PASS", "PASSED"}:
            return True
    vs = str(unit.get("visual_state") or "").strip().lower()
    return vs in {"verified", "match", "matched", "pass", "passed"}


def _fallback_classify_unit(unit: Mapping[str, Any], persisted: str | None = None) -> dict[str, Any]:
    """Conservative local fallback mirroring p6c_triage rules for GREEN/YELLOW/RED."""
    if persisted is None:
        persisted = _persisted_light(unit)
    outcome = _unit_outcome(unit) or "formed"
    if persisted:
        return {
            "light": persisted, "triage": persisted,
            "reasons": ["persisted:triage_light"],
            "reaction_outcome": outcome,
            "positive": persisted == GREEN and outcome == "formed",
            "source": "persisted_triage_light",
        }
    tier = _normalize_tier(unit.get("provenance_tier"))
    hrms = _hrms_status(unit)
    bc = _bridge_check(unit)
    svp = _step_verify_passed(unit)
    red: list[str] = []
    yellow: list[str] = []
    if hrms and ("MISMATCH" in hrms or "CONFLICT" in hrms):
        red.append("hrms_mismatch")
    if tier == "UNRESOLVED_GAP":
        red.append("unresolved_gap")
    gaps = [str(g).upper() for g in (unit.get("gap_codes") or [])]
    if any("UNRESOLVED" in g for g in gaps):
        red.append("unresolved_gap")
    if bc is not None and bc.get("closed") is False:
        red.append("bridge_not_closed")
    if svp is False:
        red.append("step_verify_failed")
    fails = [f.upper() for f in _step_failures(unit)]
    if any("VALENCE" in f for f in fails):
        red.append("valence_invalid")
    if red:
        light = RED
        reasons = red
    else:
        if tier == "INFERRED_SINGLE":
            yellow.append("inferred_single")
        elif tier not in {"VERIFIED_DRAWN", "INFERRED_BRIDGED"}:
            yellow.append("tier_not_accuracy")
        if outcome != "formed":
            yellow.append(f"outcome:{outcome}")
        if _stereo_flag_detected(unit):
            yellow.append("stereo_flag")
        if svp is None:
            yellow.append("step_verify_missing")
        elif svp is False:
            yellow.append("step_verify_failed")
        if tier == "VERIFIED_DRAWN":
            if hrms != "MATCH":
                yellow.append("hrms_not_match" if hrms else "hrms_missing")
            if not _visual_ok(unit):
                yellow.append("visual_not_verified")
        elif tier == "INFERRED_BRIDGED":
            if bc is None or bc.get("closed") is not True:
                yellow.append("bridge_not_closed")
            if hrms and hrms != "MATCH":
                yellow.append("hrms_not_match")
        light = YELLOW if yellow else GREEN
        reasons = ["green:fallback_rules"] if light == GREEN else yellow
    return {
        "light": light, "triage": light, "reasons": reasons,
        "reaction_outcome": outcome,
        "positive": light == GREEN,
        "source": "fallback",
    }


def _classify_unit(unit: Mapping[str, Any], meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Use chemex.p6c_triage.classify_unit when importable; fall back otherwise."""
    persisted = _persisted_light(unit)
    mod = _load_triage_module()
    if mod is not None and hasattr(mod, "classify_unit"):
        try:
            raw = mod.classify_unit(unit, meta)
            if isinstance(raw, Mapping):
                light = _normalize_light(raw.get("light") or raw.get("triage") or raw.get("color"))
                if light:
                    reasons = [str(x) for x in (raw.get("reasons") or [])]
                    # p6c_triage is authoritative and always recomputes; a stale persisted
                    # triage_light never overrides the live classification (anti-leak).
                    if persisted and persisted != light:
                        reasons.append(f"persisted_triage_light_ignored:{persisted}")
                    return {
                        "light": light, "triage": light, "reasons": reasons,
                        "reaction_outcome": _normalize_outcome(raw.get("reaction_outcome")) or _unit_outcome(unit),
                        "positive": bool(raw.get("positive", light == GREEN)),
                        "source": "p6c_triage",
                    }
        except Exception:
            pass
    return _fallback_classify_unit(unit, persisted=persisted)


# ---------------------------------------------------------------------------
# High-risk layer detection
# ---------------------------------------------------------------------------

def _via_nodes(unit: Mapping[str, Any]) -> list[str]:
    """Return via/skipped intermediate markers for a unit."""
    via = unit.get("via_node_ids") or []
    if isinstance(via, str):
        via = [via] if via.strip() else []
    if not isinstance(via, (list, tuple)):
        via = []
    der = unit.get("derivation")
    der = der if isinstance(der, Mapping) else {}
    if not via:
        dv = der.get("via_node_ids") or []
        if isinstance(dv, str):
            dv = [dv] if dv.strip() else []
        if isinstance(dv, (list, tuple)):
            via = list(dv)
    result = [str(x) for x in via if str(x).strip()]
    if result:
        return result
    skipped = der.get("skipped_steps")
    has_skip = False
    if isinstance(skipped, (list, tuple, dict, set)):
        has_skip = bool(skipped)
    elif isinstance(skipped, bool):
        has_skip = skipped
    elif isinstance(skipped, (int, float)):
        has_skip = skipped > 0
    elif isinstance(skipped, str):
        has_skip = skipped.strip().lower() not in {"", "0", "none", "[]", "{}"}
    return ["skipped_steps"] if has_skip else []


def _label_tokens(unit: Mapping[str, Any]) -> set[str]:
    raw_values: list[Any] = [unit.get("product_label"), unit.get("label")]
    for key in ("aliases", "labels"):
        val = unit.get(key)
        if isinstance(val, (list, tuple)):
            raw_values.extend(val)
        elif val is not None:
            raw_values.append(val)
    tokens: set[str] = set()
    for raw in raw_values:
        if raw is None:
            continue
        s = str(raw).strip()
        if not s:
            continue
        tokens.add(s.upper())
        for tok in re.split(r"[\s,;/()\[\]]+", s):
            if tok:
                tokens.add(tok.upper())
        m = re.match(r"^([A-Za-z0-9]+)", s)
        if m:
            tokens.add(m.group(1).upper())
    return tokens


def _named_target_codes(paper_id: str, unit: Mapping[str, Any]) -> list[str]:
    pid = str(paper_id).strip().upper()
    tokens = _label_tokens(unit)
    out: list[str] = []
    if pid in W2023_PAPER_IDS:
        norm = set(tokens)
        for tok in tokens:
            m = re.match(r"^T(\d+)-0?(\d+)$", tok)
            if m:
                norm.add(f"T{m.group(1)}-{int(m.group(2)):02d}")
        for target in W2023_TARGETS:
            if target in norm:
                out.append(f"named:W2023:{target}")
    if pid in W309_PAPER_IDS:
        for target in W309_TARGETS:
            if target in tokens:
                out.append(f"named:W309:{target.lower()}")
    return out


def _highrisk_flags(rec: Mapping[str, Any], classified: Mapping[str, Any]) -> list[dict[str, Any]]:
    unit = rec["unit"]
    reasons = [str(r).lower() for r in (classified.get("reasons") or [])]
    flags: list[dict[str, Any]] = []
    stereo = _stereo_flag_detected(unit) or any(("stereo" in r and "flag" in r) for r in reasons)
    if stereo:
        flags.append({"code": "stereo_flag", "weight": 30, "detail": "stereo_flag / STEREO_FLAG"})
    tier = _normalize_tier(unit.get("provenance_tier"))
    if tier == "INFERRED_BRIDGED":
        flags.append({"code": "inferred_bridged", "weight": 28, "detail": "provenance_tier=INFERRED_BRIDGED"})
    via = _via_nodes(unit)
    if via:
        flags.append({"code": "multi_step_via_intermediate", "weight": 26, "detail": "via/skipped=" + ",".join(via[:6])})
    for code in _named_target_codes(str(rec["paper_id"]), unit):
        flags.append({"code": code, "weight": 32, "detail": code})
    return flags


# ---------------------------------------------------------------------------
# Stratified sampling: random GREEN + disjoint high-risk layer
# ---------------------------------------------------------------------------

def select_cards(records: Sequence[Mapping[str, Any]], cls_by_rid: Mapping[str, Mapping[str, Any]], *,
                 seed: int = DEFAULT_SEED, random_n: int = DEFAULT_RANDOM_N,
                 highrisk_n: int = DEFAULT_HIGHRISK_N) -> tuple[list[Mapping[str, Any]], list[dict[str, Any]], dict[str, Any], dict[str, Any]]:
    """Deterministically select the random and high-risk layers (disjoint)."""
    rng = random.Random(seed)
    green = [r for r in records if cls_by_rid[r["reaction_id"]]["light"] == GREEN]
    if len(green) <= random_n:
        random_sel = list(green)
    else:
        random_sel = rng.sample(green, random_n)
    random_sel.sort(key=lambda r: r["order"])
    random_ids = {r["reaction_id"] for r in random_sel}
    remaining = [r for r in records if r["reaction_id"] not in random_ids]
    rng_tie = random.Random(f"{seed}:highrisk")
    ties = {r["reaction_id"]: rng_tie.random() for r in remaining}
    flagged: list[tuple[Mapping[str, Any], list[dict[str, Any]], int]] = []
    flag_counts: Counter[str] = Counter()
    for r in remaining:
        flags = _highrisk_flags(r, cls_by_rid[r["reaction_id"]])
        if flags:
            flagged.append((r, flags, sum(int(f["weight"]) for f in flags)))
            for f in flags:
                flag_counts[f["code"]] += 1
    def _primary_category(codes: Sequence[str]) -> str:
        if any(c.startswith("named:") for c in codes):
            return "named"
        if "stereo_flag" in codes:
            return "stereo_flag"
        if "inferred_bridged" in codes:
            return "inferred_bridged"
        return "multi_step_via_intermediate"

    flagged.sort(key=lambda x: (-x[2], ties[x[0]["reaction_id"]], x[0]["order"]))
    chosen: list[dict[str, Any]] = []
    named_queue = [
        {"rec": r, "reasons": [f["code"] for f in flags], "score": int(score), "fill": False,
         "category": "named"}
        for r, flags, score in flagged
        if _primary_category([f["code"] for f in flags]) == "named"
    ]
    other_queues: list[list[dict[str, Any]]] = []
    for cat in ("stereo_flag", "inferred_bridged", "multi_step_via_intermediate"):
        q = [
            {"rec": r, "reasons": [f["code"] for f in flags], "score": int(score), "fill": False,
             "category": cat}
            for r, flags, score in flagged
            if _primary_category([f["code"] for f in flags]) == cat
        ]
        if q:
            other_queues.append(q)
    # Explicit named targets first (W2023 T1-03/07/08, W309 30e/30f/39/40/1, ...), then
    # round-robin across the other risk categories so one category cannot crowd out the
    # others (e.g. many multi-step via units vs stereo_flag units).
    for entry in named_queue:
        if len(chosen) >= highrisk_n:
            break
        chosen.append(entry)
    rr = 0
    while len(chosen) < highrisk_n and any(other_queues):
        q = other_queues[rr % len(other_queues)]
        if q:
            chosen.append(q.pop(0))
        rr += 1
    selected_flagged = list(chosen)
    need = max(0, highrisk_n - len(chosen))
    if need > 0:
        chosen_ids = {c["rec"]["reaction_id"] for c in chosen}
        fillers: list[tuple[Mapping[str, Any], str]] = []
        for r in remaining:
            rid = r["reaction_id"]
            if rid in chosen_ids:
                continue
            light = cls_by_rid[rid]["light"]
            if light in {GREEN, YELLOW}:
                fillers.append((r, light))
        fillers.sort(key=lambda x: (0 if x[1] == YELLOW else 1, ties[x[0]["reaction_id"]], x[0]["order"]))
        for r, light in fillers[:need]:
            chosen.append({"rec": r, "reasons": [f"fill:remaining_{light.lower()}"], "score": 0, "fill": True, "fill_light": light})
    flagged_chosen = selected_flagged
    fill_chosen = sorted(
        [c for c in chosen if c["fill"]],
        key=lambda c: (0 if c.get("fill_light") == YELLOW else 1, ties[c["rec"]["reaction_id"]], c["rec"]["order"]),
    )
    highrisk_sel = flagged_chosen + fill_chosen
    cat_counts: Counter[str] = Counter(str(c.get("category")) for c in flagged_chosen)
    random_info: dict[str, Any] = {
        "requested": int(random_n),
        "green_population": len(green),
        "sample_size": len(random_sel),
        "shortfall": len(random_sel) < int(random_n),
        "sample_size_lt_25": len(random_sel) < DEFAULT_RANDOM_N,
    }
    highrisk_info: dict[str, Any] = {
        "requested": int(highrisk_n),
        "flagged_population": len(flagged),
        "flagged_selected": len(flagged_chosen),
        "fillers_selected": len(fill_chosen),
        "sample_size": len(highrisk_sel),
        "shortfall": len(highrisk_sel) < int(highrisk_n),
        "flagged_candidate_codes": dict(sorted(flag_counts.items())),
        "selected_flag_categories": dict(sorted(cat_counts.items())),
        "eligible_fill_pool_after_random": sum(1 for r in remaining if cls_by_rid[r["reaction_id"]]["light"] in {GREEN, YELLOW}),
    }
    return random_sel, highrisk_sel, random_info, highrisk_info


# ---------------------------------------------------------------------------
# Packet builders (sanitised: no triage / machine_pass / layer / reasons)
# ---------------------------------------------------------------------------

def _build_graph_maps(records: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Mapping[str, Any]]]:
    maps: dict[str, dict[str, Mapping[str, Any]]] = {}
    for rec in records:
        pid = str(rec["paper_id"])
        if pid in maps:
            continue
        gm: dict[str, Mapping[str, Any]] = {}
        meta = rec.get("meta") if isinstance(rec.get("meta"), Mapping) else {}
        raw = meta.get("reaction_graphs") or []
        if isinstance(raw, list):
            for g in raw:
                if isinstance(g, Mapping) and g.get("graph_id") is not None:
                    gm[str(g["graph_id"])] = g
        maps[pid] = gm
    return maps


def _find_graph(rec: Mapping[str, Any], graph_map: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Any]:
    unit = rec["unit"]
    gid = unit.get("graph_id") or unit.get("scheme_id")
    g = graph_map.get(str(gid)) if gid is not None else None
    if g is None:
        for cand in graph_map.values():
            if rec["unit_uid"] in (cand.get("unit_uids") or []) or rec["label"] in (cand.get("unit_labels") or []):
                g = cand
                break
    return g if isinstance(g, Mapping) else {}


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


def _layer_detail(name: str, item: Mapping[str, Any]) -> str:
    lname = str(name).lower()
    parts: list[str] = []

    def add(label: str, val: Any, limit: int = 160) -> None:
        if val is None or val == "":
            return
        if isinstance(val, bool):
            text = "true" if val else "false"
        elif isinstance(val, float):
            text = f"{val:.3f}".rstrip("0").rstrip(".")
        elif isinstance(val, (list, tuple, dict)):
            text = json.dumps(val, ensure_ascii=False, sort_keys=True, default=str)
        else:
            text = str(val)
        parts.append(f"{label}={text}"[:limit])

    if lname == "stereo_audit":
        for key in ("stereo_flag", "text_stereo_hint", "unspecified_centers", "unspecified_double_bonds"):
            add(key, item.get(key))
        if not parts and item.get("detail"):
            add("detail", item.get("detail"), 260)
    elif lname == "formula_rule":
        delta = item.get("delta")
        delta_formula = item.get("delta_formula")
        if delta_formula:
            add("Δ", delta_formula)
        elif isinstance(delta, Mapping) and delta:
            add("Δ", delta)
        else:
            add("Δ", {})
        add("type", item.get("reaction_type"))
        if item.get("allowed_unchecked"):
            parts.append("allowed_unchecked")
        add("detail", item.get("detail"), 220)
    elif lname == "closure":
        add("verdict", item.get("verdict"))
        add("canonical", item.get("canonical_match"))
        add("connectivity", item.get("connectivity_match"))
        add("stereo", item.get("stereo_match"))
        add("detail", item.get("detail"), 200)
    elif lname == "stereo_lock":
        add("locked_centers", item.get("locked_tetrahedral_centers"))
        add("mcs_atoms", item.get("mcs_atoms"))
        changed = item.get("non_reaction_stereo_changed")
        if changed:
            add("changed", changed, 220)
        else:
            parts.append("non-reaction stereo locked")
    else:
        raw_detail = item.get("detail") or item.get("message") or item.get("reason") or item.get("error")
        if raw_detail:
            parts.append(str(raw_detail)[:260])
    return _safe_text("; ".join(p for p in parts if p), 380)


def summarize_step_verify(unit: Mapping[str, Any]) -> dict[str, Any]:
    """Summarise the unit step-verify payload for display (sanitised, bounded)."""
    raw: Mapping[str, Any] | None = None
    for key in ("step_verify", "step_verification"):
        v = unit.get(key)
        if isinstance(v, Mapping) and v:
            raw = v
            break
        if isinstance(v, bool):
            raw = {"passed": v}
            break
    if raw is None:
        der = unit.get("derivation")
        if isinstance(der, Mapping) and isinstance(der.get("step_verify"), Mapping) and der.get("step_verify"):
            raw = der["step_verify"]
    if not raw:
        return {
            "available": False, "passed": None, "layers": [], "failures": [], "warnings": [],
            "stereo_flag": bool(_stereo_flag_detected(unit)), "summary": "未记录 step-verify",
        }
    checks: list[dict[str, Any]] = []
    layers_raw = raw.get("layers")
    if isinstance(layers_raw, Mapping):
        order = [k for k in ("valence", "stereo_lock", "formula_rule", "stereo_audit", "closure") if k in layers_raw]
        order += [k for k in layers_raw if k not in order]
        for k in order:
            item = layers_raw[k]
            if isinstance(item, Mapping):
                passed = _as_bool(item.get("passed"))
                status = _safe_text(item.get("status"), 40) if item.get("status") is not None else None
                checks.append({"name": str(k), "passed": passed, "status": status, "detail": _layer_detail(str(k), item)})
            else:
                checks.append({"name": str(k), "passed": _as_bool(item), "status": None, "detail": ""})
    else:
        checks_raw = raw.get("checks") or raw.get("steps")
        if isinstance(checks_raw, Mapping):
            for k, item in list(checks_raw.items())[:16]:
                if isinstance(item, Mapping):
                    passed = _as_bool(item.get("passed") if "passed" in item else item.get("ok"))
                    detail = _safe_text(item.get("detail") or item.get("message") or item.get("reason") or "", 300)
                    checks.append({"name": str(k), "passed": passed, "status": _safe_text(item.get("status"), 40) if item.get("status") is not None else None, "detail": detail})
                else:
                    checks.append({"name": str(k), "passed": _as_bool(item), "status": None, "detail": ""})
        elif isinstance(checks_raw, list):
            for i, item in enumerate(checks_raw[:16]):
                if isinstance(item, Mapping):
                    name = str(item.get("name") or item.get("step") or item.get("check") or i + 1)
                    passed = _as_bool(item.get("passed") if "passed" in item else item.get("ok"))
                    detail = _safe_text(item.get("detail") or item.get("message") or item.get("reason") or "", 300)
                    checks.append({"name": name, "passed": passed, "status": _safe_text(item.get("status"), 40) if item.get("status") is not None else None, "detail": detail})
        else:
            for k, v in raw.items():
                if k in {"ok", "schema", "passed", "failures", "warnings", "stereo_flag", "formula_delta", "delta_formula", "reaction_type_recognized"}:
                    continue
                b = _as_bool(v)
                if b is not None:
                    checks.append({"name": str(k), "passed": b, "status": None, "detail": ""})
    passed = _as_bool(raw.get("passed"))
    if passed is None and checks:
        vals = [c.get("passed") for c in checks]
        if vals and all(v is not None for v in vals):
            passed = all(v is True for v in vals)
    fails_raw = raw.get("failures") or []
    if isinstance(fails_raw, str):
        fails_raw = [fails_raw]
    warn_raw = raw.get("warnings") or []
    if isinstance(warn_raw, str):
        warn_raw = [warn_raw]
    failures = [_safe_text(x, 100) for x in list(fails_raw)[:12]]
    warnings = [_safe_text(x, 160) for x in list(warn_raw)[:8]]
    stereo_flag = bool(raw.get("stereo_flag") is True or _stereo_flag_detected(unit))
    return {
        "available": True, "passed": passed, "layers": checks, "failures": failures,
        "warnings": warnings, "stereo_flag": stereo_flag, "summary": None,
    }


_ELEM_RE = re.compile(r"([A-Z][a-z]?)(\d*)")
_CHARGE_RE = re.compile(r"[+-]\d*$")


def _formula_counts(formula: Any) -> dict[str, int] | None:
    if not isinstance(formula, str):
        return None
    s = formula.strip().replace(" ", "")
    if not s:
        return None
    s = _CHARGE_RE.sub("", s)
    counts: dict[str, int] = {}
    pos = 0
    for m in _ELEM_RE.finditer(s):
        if m.start() != pos:
            return None
        el = m.group(1)
        n = int(m.group(2) or "1")
        counts[el] = counts.get(el, 0) + n
        pos = m.end()
    if pos != len(s):
        return None
    return counts


def _formula_diff(observed: Any, calculated: Any) -> dict[str, int] | None:
    """Element delta observed - calculated; {} when formulas are equal; None if unparsable."""
    a = _formula_counts(observed)
    b = _formula_counts(calculated)
    if a is None or b is None:
        return None
    diff: dict[str, int] = {}
    for el in sorted(set(a) | set(b)):
        d = a.get(el, 0) - b.get(el, 0)
        if d:
            diff[el] = d
    return diff


def summarize_hrms(unit: Mapping[str, Any]) -> dict[str, Any]:
    """Extract HRMS status / delta_ppm / formula_delta (and context) for a card."""
    hr = unit.get("hrms_result")
    hr = hr if isinstance(hr, Mapping) else {}
    target = unit.get("hrms_target")
    target = target if isinstance(target, Mapping) else {}
    status = hr.get("status") or unit.get("hrms_status")
    delta_ppm = hr.get("delta_ppm")
    if delta_ppm is None:
        delta_ppm = hr.get("reported_delta_ppm")
    delta_da = hr.get("delta_da")
    if delta_da is None:
        delta_da = hr.get("reported_delta_da")
    observed_formula = hr.get("observed_formula") or target.get("observed_formula")
    calc_formula = hr.get("calc_formula") or hr.get("candidate_formula") or target.get("calc_formula")
    raw_fd: Any = hr.get("formula_delta")
    if raw_fd is None:
        bc = _bridge_check(unit) or {}
        raw_fd = bc.get("formula_delta")
    if raw_fd is None:
        der = unit.get("derivation")
        der = der if isinstance(der, Mapping) else {}
        hc = der.get("hrms_check")
        hc = hc if isinstance(hc, Mapping) else {}
        raw_fd = hc.get("formula_delta")
    fd_delta: dict[str, int] | None = None
    fd_detail: Any = None
    if isinstance(raw_fd, Mapping):
        if isinstance(raw_fd.get("delta"), Mapping):
            fd_delta = {str(k): int(v) for k, v in raw_fd["delta"].items() if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) != 0}
            fd_detail = _clean_value(raw_fd)
        else:
            fd_delta = {str(k): int(v) for k, v in raw_fd.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) != 0}
    elif raw_fd is not None:
        fd_detail = _clean_text(raw_fd, 200)
    if fd_delta is None and observed_formula and calc_formula:
        computed = _formula_diff(str(observed_formula), str(calc_formula))
        if computed is not None:
            fd_delta = computed
    observed_mz = hr.get("observed_mz") if hr.get("observed_mz") is not None else target.get("observed_mz")
    adduct = hr.get("adduct") or target.get("adduct")
    formula_match = hr.get("formula_match")
    mass_match = hr.get("mass_match")
    return {
        "available": bool(hr or status or target),
        "status": _clean_text(status, 60) if status is not None else None,
        "delta_ppm": _as_float(delta_ppm),
        "delta_da": _as_float(delta_da),
        "formula_delta": fd_delta,
        "formula_delta_detail": fd_detail,
        "observed_formula": _clean_text(observed_formula, 80) if observed_formula is not None else None,
        "calc_formula": _clean_text(calc_formula, 80) if calc_formula is not None else None,
        "observed_mz": _as_float(observed_mz),
        "calc_mz": _as_float(hr.get("calc_mz")),
        "adduct": _clean_text(adduct, 40) if adduct is not None else None,
        "formula_match": formula_match if isinstance(formula_match, bool) else None,
        "mass_match": mass_match if isinstance(mass_match, bool) else None,
    }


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
        "yield": {"raw": yield_raw_s, "percent": _as_float(unit.get("yield_percent"))},
        "reaction_outcome": outcome,
    }


def _make_packet_card(index: int, rec: Mapping[str, Any], images: Mapping[str, str],
                      graph: Mapping[str, Any], classified: Mapping[str, Any]) -> dict[str, Any]:
    unit = rec["unit"]
    outcome = _unit_outcome(unit) or classified.get("reaction_outcome")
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
    parts = [r".\.venv\Scripts\python.exe", "-m", "chemex.scripts.p6_acceptance"]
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
        cls_by_rid[rec["reaction_id"]] = _classify_unit(rec["unit"], rec["meta"])
    random_sel, highrisk_sel, random_info, highrisk_info = select_cards(
        records, cls_by_rid, seed=seed, random_n=random_n, highrisk_n=highrisk_n,
    )
    out.mkdir(parents=True, exist_ok=True)
    images_dir = out / "images"
    graph_maps = _build_graph_maps(records)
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
        graph = _find_graph(rec, graph_maps.get(str(rec["paper_id"]), {}))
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
        for flag in _highrisk_flags(rec, cls_by_rid[rec["reaction_id"]]):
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
    try:
        existing_packet = _read_json_if_exists(packet_path)
    except Exception:
        existing_packet = None
    gen_packet = now
    if isinstance(existing_packet, Mapping):
        ex_wo = {k: v for k, v in existing_packet.items() if k != "generated_at"}
        if ex_wo == packet_rest:
            gen_packet = str(existing_packet.get("generated_at") or now)
    packet = {"schema": PACKET_SCHEMA, "packet_id": packet_id, "generated_at": gen_packet}
    packet.update({k: v for k, v in packet_rest.items() if k not in ("schema", "packet_id")})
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
    try:
        existing_manifest = _read_json_if_exists(manifest_path)
    except Exception:
        existing_manifest = None
    gen_manifest = now
    if isinstance(existing_manifest, Mapping):
        ex_wo = {k: v for k, v in existing_manifest.items() if k != "generated_at"}
        if ex_wo == manifest_rest:
            gen_manifest = str(existing_manifest.get("generated_at") or now)
    manifest = {"schema": MANIFEST_SCHEMA, "packet_id": packet_id, "generated_at": gen_manifest}
    manifest.update({k: v for k, v in manifest_rest.items() if k not in ("schema", "packet_id")})
    tpl = Path(template_path) if template_path is not None else TEMPLATE_PATH
    if not tpl.is_file():
        raise FileNotFoundError(f"HTML template not found: {tpl}")
    template_text = tpl.read_text(encoding="utf-8")
    changed = {
        "blind_packet.json": _write_text_if_changed(packet_path, _json_text(packet)),
        "manifest.json": _write_text_if_changed(manifest_path, _json_text(manifest)),
        "index.html": _write_text_if_changed(out / "index.html", template_text),
    }
    answers_loaded = 0
    exports_refreshed = False
    answers_path = out / "answers.json"
    if answers_path.is_file():
        try:
            existing_answers = _read_json(answers_path)
        except Exception as exc:
            raise ValueError(f"existing answers.json is not valid JSON; refusing to overwrite: {exc}") from exc
        if not isinstance(existing_answers, list):
            raise ValueError("existing answers.json must be a JSON list; refusing to overwrite")
        answers_loaded = len(existing_answers)
        if answers_loaded > 0:
            exports = compute_exports(manifest, existing_answers)
            _write_exports(out, exports)
            exports_refreshed = True
    return {
        "ok": True,
        "out_dir": str(out),
        "packet_id": packet_id,
        "generated_at": gen_packet,
        "total": len(packet_cards),
        "random": random_info,
        "highrisk": highrisk_info,
        "counts": manifest_rest["counts"],
        "warnings": warnings,
        "changed": changed,
        "answers_loaded": answers_loaded,
        "exports_refreshed": exports_refreshed,
        "acceptance_command": acceptance["command"],
    }


# ---------------------------------------------------------------------------
# Answers, gold and sample exports (p6_gate / p6_acceptance compatible)
# ---------------------------------------------------------------------------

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


def _validate_answer_item(item: Any, card_by_rid: Mapping[str, Mapping[str, Any]], ts: str) -> dict[str, Any]:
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


def _load_manifest(out_dir: str | Path) -> dict[str, Any]:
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


def _load_answers_file(out_dir: str | Path) -> list[dict[str, Any]]:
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
    manifest = _load_manifest(out)
    cards = [c for c in manifest["cards"] if isinstance(c, Mapping)]
    card_by_rid = {str(c.get("reaction_id")): c for c in cards}
    existing = _load_answers_file(out)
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
    saved = [_validate_answer_item(item, card_by_rid, ts) for item in items]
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
    manifest = _load_manifest(out)
    cards = [c for c in manifest["cards"] if isinstance(c, Mapping)]
    card_ids = {str(c.get("reaction_id")) for c in cards}
    answers = _load_answers_file(out)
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


# ---------------------------------------------------------------------------
# Loopback HTTP server
# ---------------------------------------------------------------------------

_MAX_BODY = 2_000_000
_LOOPBACK_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}


def _hostname_is_loopback(hostname: str | None) -> bool:
    if not hostname:
        return False
    h = hostname.strip().lower()
    if h in _LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _host_header_allowed(host_header: str | None) -> bool:
    if not host_header:
        return True
    try:
        parsed = urlsplit("//" + host_header.strip())
    except ValueError:
        return False
    return _hostname_is_loopback(parsed.hostname)


def _origin_allowed(origin: str | None) -> bool:
    if not origin:
        return True
    try:
        parsed = urlsplit(origin.strip())
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and _hostname_is_loopback(parsed.hostname)


class _BlindReviewHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr: tuple[str, int], handler: type[BaseHTTPRequestHandler], out_dir: str | Path, quiet: bool = True) -> None:
        self.out_dir = Path(out_dir).resolve()
        self.quiet = bool(quiet)
        super().__init__(addr, handler)


class _BlindReviewHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "ChemExBlindReview/1.0"
    server: _BlindReviewHTTPServer

    def log_message(self, fmt: str, *args: Any) -> None:
        if not getattr(self.server, "quiet", True):
            super().log_message(fmt, *args)

    def _send(self, status: int, body: bytes | str = b"", content_type: str = "application/json; charset=utf-8") -> None:
        data = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Connection", "close")
        self.end_headers()
        if data and self.command != "HEAD":
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
        self.close_connection = True

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False), "application/json; charset=utf-8")

    def _check_request_origin(self) -> bool:
        if not _host_header_allowed(self.headers.get("Host")):
            self._json(403, {"ok": False, "error": "forbidden_host"})
            return False
        if not _origin_allowed(self.headers.get("Origin")):
            self._json(403, {"ok": False, "error": "forbidden_origin"})
            return False
        return True

    def do_GET(self) -> None:
        if not self._check_request_origin():
            return
        path = unquote(urlsplit(self.path).path)
        out = self.server.out_dir
        if path in ("/", "/index.html"):
            f = out / "index.html"
            if not f.is_file():
                self._json(404, {"ok": False, "error": "index_missing"})
                return
            self._send(200, f.read_bytes(), "text/html; charset=utf-8")
            return
        if path == "/api/packet":
            try:
                resp = packet_for_client(out)
            except SaveError as exc:
                self._json(exc.status, {"ok": False, "error": exc.message})
                return
            except Exception as exc:
                self._json(500, {"ok": False, "error": f"packet_failed:{type(exc).__name__}:{exc}"})
                return
            self._json(200, resp)
            return
        if path == "/api/health":
            self._json(200, {"ok": True, "service": "chemex-p6c-blind-review"})
            return
        if path.startswith("/images/"):
            name = path[len("/images/"):]
            if not name or "/" in name or "\\" in name or ".." in name or name != Path(name).name:
                self._json(404, {"ok": False, "error": "not_found"})
                return
            images_dir = (out / "images").resolve()
            f = (images_dir / name).resolve()
            if not _is_within(f, images_dir) or not f.is_file():
                self._json(404, {"ok": False, "error": "not_found"})
                return
            ctype = mimetypes.guess_type(str(f))[0] or "application/octet-stream"
            self._send(200, f.read_bytes(), ctype)
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
            return
        self._json(404, {"ok": False, "error": "not_found"})

    do_HEAD = do_GET

    def do_POST(self) -> None:
        if not self._check_request_origin():
            return
        path = unquote(urlsplit(self.path).path)
        if path != "/api/save":
            self._json(404, {"ok": False, "error": "not_found"})
            return
        cl = self.headers.get("Content-Length")
        try:
            length = int(cl) if cl is not None else -1
        except ValueError:
            length = -1
        if length < 0:
            self._json(411, {"ok": False, "error": "content_length_required"})
            return
        if length > _MAX_BODY:
            self._json(413, {"ok": False, "error": "payload_too_large"})
            return
        raw = self.rfile.read(length) if length else b""
        try:
            payload = json.loads(raw.decode("utf-8-sig"))
        except Exception:
            self._json(400, {"ok": False, "error": "invalid_json"})
            return
        try:
            result = save_answer(self.server.out_dir, payload)
        except SaveError as exc:
            self._json(exc.status, {"ok": False, "error": exc.message})
            return
        except Exception as exc:
            self._json(500, {"ok": False, "error": f"save_failed:{type(exc).__name__}:{exc}"})
            return
        self._json(200, result)


def make_server(out_dir: str | Path, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *, quiet: bool = True) -> _BlindReviewHTTPServer:
    """Create a loopback-only blind-review HTTP server (not yet serving)."""
    host_norm = validate_loopback_host(host)
    out = Path(out_dir).expanduser().resolve()
    if not (out / "blind_packet.json").is_file() or not (out / "index.html").is_file():
        raise FileNotFoundError(f"blind review not built in {out}; run --build first")
    port_i = int(port)
    if port_i < 0 or port_i > 65535:
        raise ValueError("--port must be between 0 and 65535")
    return _BlindReviewHTTPServer((host_norm, port_i), _BlindReviewHandler, out, quiet=quiet)


def run_server(out_dir: str | Path, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *, quiet: bool = False) -> int:
    server = make_server(out_dir, host, port, quiet=quiet)
    addr = server.server_address
    bind_host = str(addr[0])
    bind_port = int(addr[1])
    url_host = f"[{bind_host}]" if ":" in bind_host else bind_host
    url = f"http://{url_host}:{bind_port}/"
    print(f"ChemEx P6-C blind review: {url}")
    print(f"output dir: {Path(out_dir).expanduser().resolve()}")
    print("loopback only; answers persist via /api/save into the output dir; Ctrl+C to stop.")
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        server.server_close()
    return 0


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------

def status_info(out_dir: str | Path) -> dict[str, Any]:
    out = Path(out_dir).expanduser().resolve()
    manifest = _load_manifest(out)
    answers = _load_answers_file(out)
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


def status_main(out_dir: str | Path) -> int:
    try:
        info = status_info(out_dir)
    except (SaveError, ValueError, OSError) as exc:
        print(f"p6c_blind_review status error: {exc}", file=sys.stderr)
        return 2
    prog = info["progress"]
    lines = [
        f"P6-C 盲检状态  out={info['out_dir']}",
        f"packet_id={info['packet_id']}  seed={info['seed']}  总数={info['total']}",
        f"已答: {info['answered']} / {info['total']}   未答: {info['unanswered']}",
        f"随机层已答: {prog['random_answered']}/{prog['random_total']} (sample_size={prog['sample_size']}, 需 >=20 才满足 p6_gate 最小样本)",
        f"高危层已答: {prog['highrisk_answered']}/{prog['highrisk_total']} (单独导出 highrisk_sample.json，不计入随机层假通过率)",
    ]
    err_counts = prog.get("error_code_counts") or {}
    if err_counts:
        lines.append("答案分布(error_code): " + ", ".join(f"{k}={v}" for k, v in err_counts.items()))
    if prog.get("orphans"):
        lines.append(f"孤立答案(不在当前 manifest): {prog['orphans']}")
    lines.append("已答条目:" if info["answered_ids"] else "已答条目: (无)")
    for item in info["answered_items"]:
        note = f" note={item['note']!r}" if item.get("note") else ""
        lines.append(f"  - {item['reaction_id']} [{item['layer']}] code={item['error_code']} {item['verdict']}{note}")
    lines.append("未答条目:" if info["unanswered_ids"] else "未答条目: (无)")
    for rid in info["unanswered_ids"]:
        lines.append(f"  - {rid}")
    if info.get("acceptance_command"):
        lines.append("验收命令: " + str(info["acceptance_command"]))
    print("\n".join(lines))
    return 0


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m chemex.scripts.p6c_blind_review",
        description=("ChemEx P6-C single-page blind review: --build packet, --serve loopback page, --status progress. "
                     "Read-only on P6-C state; never writes production or signs human_confirmed."),
    )
    parser.add_argument("--build", action="store_true", help="read P6-C state and build blind_packet.json + index.html + images (idempotent; existing answers preserved)")
    parser.add_argument("--serve", action="store_true", help="serve the built page on loopback (auto-builds if missing); saves answers via /api/save")
    parser.add_argument("--status", action="store_true", help="show answered / unanswered progress for the built blind review")
    parser.add_argument("--state-root", "--state-dir", dest="state_root", action="append", default=None,
                        help="P6-C state root or paper state dir (repeatable; default: 02_reactions/p6c_state/skills)")
    parser.add_argument("--out", default=None, help="blind review output directory (default: 02_reactions/p6c_state/blind_review_all10)")
    parser.add_argument("--host", default=DEFAULT_HOST, help="loopback bind host only: 127.0.0.1 (default), localhost or ::1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="loopback port (default 8770; 0 picks a free port)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"random seed for sampling (default {DEFAULT_SEED})")
    parser.add_argument("--random-n", type=int, default=DEFAULT_RANDOM_N, help=f"random GREEN sample target (default {DEFAULT_RANDOM_N})")
    parser.add_argument("--highrisk-n", type=int, default=DEFAULT_HIGHRISK_N, help=f"high-risk layer target (default {DEFAULT_HIGHRISK_N})")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if not (args.build or args.serve or args.status):
        parser.error("one of --build, --serve or --status is required")
    if args.port < 0 or args.port > 65535:
        parser.error("--port must be between 0 and 65535")
    if args.random_n < 0 or args.highrisk_n < 0:
        parser.error("--random-n and --highrisk-n must be non-negative")
    state_roots = list(args.state_root) if args.state_root else [str(DEFAULT_STATE_ROOT)]
    out_dir = Path(args.out).expanduser() if args.out else DEFAULT_OUT_DIR
    try:
        host = validate_loopback_host(args.host) if args.serve else None
        if args.build:
            summary = build_review(state_roots, out_dir, seed=args.seed, random_n=args.random_n, highrisk_n=args.highrisk_n)
            rnd = summary["random"]
            hr = summary["highrisk"]
            print(f"[build] out={summary['out_dir']} packet_id={summary['packet_id']} total={summary['total']}")
            print(f"        随机层 {rnd['sample_size']}/{rnd['requested']} (GREEN population={rnd['green_population']}, shortfall={rnd['shortfall']})")
            print(f"        高危层 {hr['sample_size']}/{hr['requested']} (flagged={hr['flagged_selected']}, fillers={hr['fillers_selected']}, shortfall={hr['shortfall']})")
            if summary["warnings"]:
                for w in summary["warnings"][:20]:
                    print(f"        warning: {w}")
            print(f"        已答保留: {summary['answers_loaded']} 条; exports refreshed={summary['exports_refreshed']}")
            print(f"        验收命令: {summary['acceptance_command']}")
        if args.serve:
            assert host is not None
            resolved_out = Path(out_dir).expanduser().resolve()
            if not (resolved_out / "blind_packet.json").is_file() or not (resolved_out / "index.html").is_file():
                summary = build_review(state_roots, out_dir, seed=args.seed, random_n=args.random_n, highrisk_n=args.highrisk_n)
                print(f"[build] out={summary['out_dir']} packet_id={summary['packet_id']} total={summary['total']}")
            run_server(out_dir, host, args.port)
            return 0
        if args.status:
            return status_main(out_dir)
        return 0
    except (FileNotFoundError, ValueError, SaveError, OSError) as exc:
        print(f"p6c_blind_review: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
