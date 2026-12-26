"""Pure P6-C blind-review sampling and high-risk stratification.

This module has no filesystem, HTTP, answer or sanitisation logic.  It is the
single classification entry point for the blind-review CLI/workbench: formal
flow always calls :func:`chemex.engine.classification.classify_unit`; there is
no dynamic import and no second local rule set.
"""
from __future__ import annotations

import json
import math
import random
import re
from collections import Counter
from itertools import zip_longest
from collections.abc import Mapping, Sequence
from typing import Any

from chemex.engine.classification import classify_unit
from chemex.tools.mass import element_counts

GREEN, YELLOW, RED = "GREEN", "YELLOW", "RED"
_LIGHTS = {GREEN, YELLOW, RED}

DEFAULT_SEED = 20261220
DEFAULT_RANDOM_N = 25
DEFAULT_HIGHRISK_N = 12

# High-risk named targets requested by the P6-C blind-review protocol.
W2023_PAPER_IDS = {"W2023729038", "W2023"}
W2023_TARGETS = ("T1-03", "T1-07", "T1-08")
W309_PAPER_IDS = {"W3091539140", "W309"}
W309_TARGETS = ("30E", "30F", "39", "40", "1")

# Manifest compatibility label for the old shim that re-exported the same
# engine.classification.classify_unit implementation.  Keeping the label makes
# an idempotent rebuild of an existing 37-card packet byte-identical.
TRIAGE_SOURCE = "p6c_triage"


def _normalize_light(value: Any) -> str | None:
    if isinstance(value, Mapping):
        value = value.get("light") or value.get("triage") or value.get("color")
    if isinstance(value, str):
        s = value.strip().upper()
        if s in _LIGHTS:
            return s
    return None


def persisted_light(unit: Mapping[str, Any]) -> str | None:
    for key in ("triage_light", "triage"):
        light = _normalize_light(unit.get(key))
        if light:
            return light
    return None


def classify_blind_unit(unit: Mapping[str, Any], meta: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Classify with the sole formal classifier, never a local fallback.

    A historical persisted triage_light is echoed in the reasons only when it
    disagrees with the live result; it can never override the formal colour.
    Invalid classifier output is rejected instead of silently recoloured.
    """
    raw = classify_unit(unit, meta)
    if not isinstance(raw, Mapping):
        raise ValueError("classify_unit returned a non-mapping result")
    light = _normalize_light(raw.get("light") or raw.get("triage") or raw.get("color"))
    if light is None:
        raise ValueError("classify_unit returned no GREEN/YELLOW/RED light")
    reasons = [str(x) for x in (raw.get("reasons") or [])]
    persisted = persisted_light(unit)
    if persisted and persisted != light:
        reasons.append(f"persisted_triage_light_ignored:{persisted}")
    outcome = _normalize_outcome(raw.get("reaction_outcome")) or unit_outcome(unit)
    return {
        "light": light, "triage": light, "reasons": reasons,
        "reaction_outcome": outcome,
        "positive": bool(raw.get("positive", light == GREEN)),
        "source": TRIAGE_SOURCE,
    }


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


def unit_outcome(unit: Mapping[str, Any]) -> str | None:
    raw = unit.get("reaction_outcome")
    if raw is None:
        der = unit.get("derivation")
        if isinstance(der, Mapping):
            raw = der.get("reaction_outcome")
    return _normalize_outcome(raw)


def stereo_flag_detected(unit: Mapping[str, Any]) -> bool:
    # The historical sample uses literal booleans and specific layers. The
    # formal classifier already includes the broader diagnostics in its reasons.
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


def via_nodes(unit: Mapping[str, Any]) -> list[str]:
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


def label_tokens(unit: Mapping[str, Any]) -> set[str]:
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


def named_target_codes(paper_id: str, unit: Mapping[str, Any]) -> list[str]:
    pid = str(paper_id).strip().upper()
    tokens = label_tokens(unit)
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


def highrisk_flags(rec: Mapping[str, Any], classified: Mapping[str, Any]) -> list[dict[str, Any]]:
    unit = rec["unit"]
    reasons = [str(r).lower() for r in (classified.get("reasons") or [])]
    flags: list[dict[str, Any]] = []
    if stereo_flag_detected(unit) or any("stereo" in r and "flag" in r for r in reasons):
        flags.append({"code": "stereo_flag", "weight": 30, "detail": "stereo_flag / STEREO_FLAG"})
    tier = _normalize_tier(unit.get("provenance_tier"))
    if tier == "INFERRED_BRIDGED":
        flags.append({"code": "inferred_bridged", "weight": 28, "detail": "provenance_tier=INFERRED_BRIDGED"})
    via = via_nodes(unit)
    if via:
        flags.append({"code": "multi_step_via_intermediate", "weight": 26, "detail": "via/skipped=" + ",".join(via[:6])})
    for code in named_target_codes(str(rec["paper_id"]), unit):
        flags.append({"code": code, "weight": 32, "detail": code})
    return flags


def select_cards(records: Sequence[Mapping[str, Any]], cls_by_rid: Mapping[str, Mapping[str, Any]], *,
                 seed: int = DEFAULT_SEED, random_n: int = DEFAULT_RANDOM_N,
                 highrisk_n: int = DEFAULT_HIGHRISK_N):
    """Deterministically select the random GREEN and disjoint high-risk layers."""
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
        flags = highrisk_flags(r, cls_by_rid[r["reaction_id"]])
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
    queues = {name: [] for name in ("named", "stereo_flag", "inferred_bridged", "multi_step_via_intermediate")}
    for rec, flags, score in flagged:
        reasons = [f["code"] for f in flags]
        category = _primary_category(reasons)
        queues[category].append({"rec": rec, "reasons": reasons, "score": score, "fill": False,
                                 "category": category})
    # Named targets first, then take one from each remaining category per round.
    chosen.extend(queues.pop("named")[:highrisk_n])
    for row in zip_longest(*queues.values()):
        if len(chosen) >= highrisk_n:
            break
        chosen.extend([entry for entry in row if entry][:highrisk_n - len(chosen)])
    flagged_chosen = list(chosen)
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
        "fillers_selected": len(chosen) - len(flagged_chosen),
        "sample_size": len(chosen),
        "shortfall": len(chosen) < int(highrisk_n),
        "flagged_candidate_codes": dict(sorted(flag_counts.items())),
        "selected_flag_categories": dict(sorted(cat_counts.items())),
        "eligible_fill_pool_after_random": sum(1 for r in remaining if cls_by_rid[r["reaction_id"]]["light"] in {GREEN, YELLOW}),
    }
    return random_sel, chosen, random_info, highrisk_info


def formula_counts(formula: Any) -> dict[str, int] | None:
    """Display-only notation allows unknown symbols, spaces and a trailing +2 or -."""
    if not isinstance(formula, str) or not formula.strip():
        return None
    text = re.sub(r"[+-]\d*$", "", formula.strip().replace(" ", ""))
    return element_counts(text, require_mass=False) if text else {}


def formula_diff(observed: Any, calculated: Any) -> dict[str, int] | None:
    """Element delta observed - calculated; {} when equal; None if unparsable."""
    a = formula_counts(observed)
    b = formula_counts(calculated)
    if a is None or b is None:
        return None
    diff: dict[str, int] = {}
    for el in sorted(set(a) | set(b)):
        d = a.get(el, 0) - b.get(el, 0)
        if d:
            diff[el] = d
    return diff


# ---------------------------------------------------------------------------
# Presentation-neutral summaries; the caller supplies sanitisation callbacks.
# ---------------------------------------------------------------------------

def as_bool(value: Any) -> bool | None:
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

def as_float(value: Any) -> float | None:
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

def _bridge_check(unit: Mapping[str, Any]) -> Mapping[str, Any] | None:
    bc = unit.get("bridge_check")
    return bc if isinstance(bc, Mapping) and bc else None

def build_graph_maps(records: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Mapping[str, Any]]]:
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


def find_graph(rec: Mapping[str, Any], graph_map: Mapping[str, Mapping[str, Any]]) -> Mapping[str, Any]:
    unit = rec["unit"]
    gid = unit.get("graph_id") or unit.get("scheme_id")
    g = graph_map.get(str(gid)) if gid is not None else None
    if g is None:
        for cand in graph_map.values():
            if rec["unit_uid"] in (cand.get("unit_uids") or []) or rec["label"] in (cand.get("unit_labels") or []):
                g = cand
                break
    return g if isinstance(g, Mapping) else {}

def layer_detail(name: str, item: Mapping[str, Any], *, safe_text) -> str:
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
        elif item.get("status") == "pass":
            parts.append("non-reaction stereo locked")
        else:
            add("stereo", item.get("status"))
            add("search", item.get("search_status"))
            add("review", item.get("reason_codes"), 160)
    else:
        raw_detail = item.get("detail") or item.get("message") or item.get("reason") or item.get("error")
        if raw_detail:
            parts.append(str(raw_detail)[:260])
    return safe_text("; ".join(p for p in parts if p), 380)

def summarize_step_verify(unit: Mapping[str, Any], *, safe_text) -> dict[str, Any]:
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
            "stereo_flag": bool(stereo_flag_detected(unit)), "summary": "未记录 step-verify",
        }
    checks: list[dict[str, Any]] = []
    layers_raw = raw.get("layers")
    if isinstance(layers_raw, Mapping):
        order = [k for k in ("valence", "stereo_lock", "formula_rule", "stereo_audit", "closure") if k in layers_raw]
        order += [k for k in layers_raw if k not in order]
        for k in order:
            item = layers_raw[k]
            if isinstance(item, Mapping):
                passed = as_bool(item.get("passed"))
                status = safe_text(item.get("status"), 40) if item.get("status") is not None else None
                checks.append({"name": str(k), "passed": passed, "status": status, "detail": layer_detail(str(k), item, safe_text=safe_text)})
            else:
                checks.append({"name": str(k), "passed": as_bool(item), "status": None, "detail": ""})
    else:
        checks_raw = raw.get("checks") or raw.get("steps")
        if isinstance(checks_raw, Mapping):
            for k, item in list(checks_raw.items())[:16]:
                if isinstance(item, Mapping):
                    passed = as_bool(item.get("passed") if "passed" in item else item.get("ok"))
                    detail = safe_text(item.get("detail") or item.get("message") or item.get("reason") or "", 300)
                    checks.append({"name": str(k), "passed": passed, "status": safe_text(item.get("status"), 40) if item.get("status") is not None else None, "detail": detail})
                else:
                    checks.append({"name": str(k), "passed": as_bool(item), "status": None, "detail": ""})
        elif isinstance(checks_raw, list):
            for i, item in enumerate(checks_raw[:16]):
                if isinstance(item, Mapping):
                    name = str(item.get("name") or item.get("step") or item.get("check") or i + 1)
                    passed = as_bool(item.get("passed") if "passed" in item else item.get("ok"))
                    detail = safe_text(item.get("detail") or item.get("message") or item.get("reason") or "", 300)
                    checks.append({"name": name, "passed": passed, "status": safe_text(item.get("status"), 40) if item.get("status") is not None else None, "detail": detail})
        else:
            for k, v in raw.items():
                if k in {"ok", "schema", "passed", "failures", "warnings", "stereo_flag", "formula_delta", "delta_formula", "reaction_type_recognized"}:
                    continue
                b = as_bool(v)
                if b is not None:
                    checks.append({"name": str(k), "passed": b, "status": None, "detail": ""})
    passed = as_bool(raw.get("passed"))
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
    failures = [safe_text(x, 100) for x in list(fails_raw)[:12]]
    warnings = [safe_text(x, 160) for x in list(warn_raw)[:8]]
    stereo_flag = bool(raw.get("stereo_flag") is True or stereo_flag_detected(unit))
    return {
        "available": True, "passed": passed, "layers": checks, "failures": failures,
        "warnings": warnings, "stereo_flag": stereo_flag, "summary": None,
    }

def summarize_hrms(unit: Mapping[str, Any], *, clean_text, clean_value) -> dict[str, Any]:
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
            fd_detail = clean_value(raw_fd)
        else:
            fd_delta = {str(k): int(v) for k, v in raw_fd.items() if isinstance(v, (int, float)) and not isinstance(v, bool) and int(v) != 0}
    elif raw_fd is not None:
        fd_detail = clean_text(raw_fd, 200)
    if fd_delta is None and observed_formula and calc_formula:
        computed = formula_diff(str(observed_formula), str(calc_formula))
        if computed is not None:
            fd_delta = computed
    observed_mz = hr.get("observed_mz") if hr.get("observed_mz") is not None else target.get("observed_mz")
    adduct = hr.get("adduct") or target.get("adduct")
    formula_match = hr.get("formula_match")
    mass_match = hr.get("mass_match")
    return {
        "available": bool(hr or status or target),
        "status": clean_text(status, 60) if status is not None else None,
        "delta_ppm": as_float(delta_ppm),
        "delta_da": as_float(delta_da),
        "formula_delta": fd_delta,
        "formula_delta_detail": fd_detail,
        "observed_formula": clean_text(observed_formula, 80) if observed_formula is not None else None,
        "calc_formula": clean_text(calc_formula, 80) if calc_formula is not None else None,
        "observed_mz": as_float(observed_mz),
        "calc_mz": as_float(hr.get("calc_mz")),
        "adduct": clean_text(adduct, 40) if adduct is not None else None,
        "formula_match": formula_match if isinstance(formula_match, bool) else None,
        "mass_match": mass_match if isinstance(mass_match, bool) else None,
    }
