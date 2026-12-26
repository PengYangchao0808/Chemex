"""Unicode-safe condition, selectivity, and multi-step reaction parser.

Shared by ``v23_adapter`` (and future extraction/audit helpers) so that:
- Unicode minus signs (``−``, ``–``, ``—``, ``－``) are normalized before
  temperature parsing (preventing ``−78 °C`` from flipping to ``+78 °C``).
- Multi-step sequences written as ``then``, ``1) ... 2) ...``, ``i) ... ii) ...``
  or flagged by ``notes: "2 steps"`` / ``reaction_type: "A then B"`` are split
  into explicit ``substeps[]`` without losing reagents, solvents, or temps.
- ``E:Z`` / ``Z:E`` selectivity is preserved alongside ``ee`` and ``dr``.
"""
from __future__ import annotations

import re
from typing import Any

_DASH_TRANSLATION = str.maketrans({
    "\u2212": "-",  # Unicode minus sign −
    "\u2013": "-",  # en dash –
    "\u2014": "-",  # em dash —
    "\u2012": "-",  # figure dash
    "\ufe63": "-",  # small hyphen-minus
    "\uff0d": "-",  # fullwidth hyphen-minus
})

_TEMP_RANGE_RE = re.compile(
    r"(?<![A-Za-z0-9])(-?\d+(?:\.\d+)?)\s*°\s*C\s*(?:→|->|to)\s*(rt|r\.t\.|-?\d+(?:\.\d+)?\s*°\s*C?)",
    re.I,
)
_TEMP_RE = re.compile(
    r"(?<![A-Za-z0-9])(-?\d+(?:\.\d+)?)\s*°\s*C|\b(rt|r\.t\.|room\s*temp(?:erature)?|reflux)\b",
    re.I,
)
_TIME_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(h|hr|hrs|hour|hours|min|mins|d|day|days)\b|\b(overnight)\b",
    re.I,
)
_SCALE_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(mmol|mol)(?!\s*%)\b", re.I)
_VOL_RE = re.compile(r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(mL|uL|µL|L)\b")
_ATMO_RE = re.compile(r"\b(N2|Ar|argon|nitrogen|O2|oxygen|air|H2|CO)\b", re.I)
_EE_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*ee\b|\bee\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%?", re.I)
_DR_RE = re.compile(r"(>?\s*\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?)\s*dr\b|\bdr\s*[:=]?\s*(>?\s*\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?)", re.I)
_EZ_RE = re.compile(r"(>?\s*\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?)\s*(E\s*:\s*Z|Z\s*:\s*E)\b|\b(E\s*:\s*Z|Z\s*:\s*E)\s*[:=]?\s*(>?\s*\d+(?:\.\d+)?\s*:\s*\d+(?:\.\d+)?)", re.I)
_STEP_COUNT_RE = re.compile(r"\b(\d+)\s*steps?\b|over\s+(two|three|four|\d+)\s+steps?", re.I)
_NUMBERED_STEP_SPLIT_RE = re.compile(r"(?:^|[\s;,]+)(?:[1-9]\)|\b(?:i{1,3}|iv|v)\))\s+", re.I)
_THEN_SPLIT_RE = re.compile(r"\s*,?\s*\bthen\b\s+", re.I)
_WORD_NUM = {"two": 2, "three": 3, "four": 4, "five": 5}

_SOLVENTS = (
    "t-BuOH-H2O", "t-BuOH/H2O", "tBuOH/H2O", "tBuOH-H2O", "ACN/H2O", "THF/H2O",
    "MeOH-H2O", "EtOAc/hexane", "1,2-DCE", "1,2-DCB", "1,4-dioxane", "CH2Cl2",
    "pyridine", "toluene", "dioxane", "acetone", "benzene", "CH3CN", "CHCl3",
    "EtOAc", "hexane", "xylene", "water", "t-BuOH", "tBuOH", "i-PrOH", "iPrOH",
    "o-DCB", "MeCN", "MeOH", "EtOH", "DMSO", "Et2O", "PhMe", "PhCl", "HOAc",
    "AcOH", "HFIP", "MTBE", "CCl4", "CF3CH2OH", "DCM", "THF", "DMF", "DCE",
    "DCB", "PhH", "H2O", "TFE", "NMP",
)


def normalize_dashes(text: str | None) -> str:
    """Normalize Unicode minus/dash variants to ASCII hyphen-minus."""
    return str(text or "").translate(_DASH_TRANSLATION)


def _format_temp(match_num: str | None, match_word: str | None) -> Any:
    if match_num is not None:
        val = float(match_num)
        return int(val) if val.is_integer() else val
    low = str(match_word or "").lower()
    if low in ("rt", "r.t.", "room temp", "room temperature"):
        return "r.t."
    return low or None


def _is_locant_comma(text: str, idx: int) -> bool:
    """Return True when comma at ``idx`` is inside a chemical locant like ``2,6-lutidine`` or ``N,N-DMF``."""
    if idx <= 0 or idx >= len(text) - 1:
        return False
    prev_ch = text[idx - 1]
    next_ch = text[idx + 1]
    if next_ch.isspace():
        return False
    # e.g. 2,6-lutidine / 1,4-dioxane / 2,2'-bipyridine / 1,2-DCB
    if prev_ch.isdigit() and next_ch.isdigit():
        return True
    # e.g. N,N-dimethylformamide / O,O'-diethyl / N,N'-...
    if prev_ch in "NOSPnosp" and next_ch in "NOSPnosp":
        before = text[idx - 2] if idx >= 2 else " "
        after = text[idx + 2] if idx + 2 < len(text) else " "
        if not before.isalnum() and (after in "-'" or not after.isalnum()):
            return True
    return False


def _split_top_level(text: str) -> list[str]:
    """Split on ``,`` or ``;`` outside parentheses, preserving chemical locant commas."""
    parts: list[str] = []
    buf: list[str] = []
    depth = 0
    for i, ch in enumerate(text):
        if ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch in ",;" and depth == 0 and not (ch == "," and _is_locant_comma(text, i)):
            seg = "".join(buf).strip()
            if seg:
                parts.append(seg)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip()
    if tail:
        parts.append(tail)
    return parts


def _parse_single_step_conditions(raw_segment: str) -> dict[str, Any]:
    """Parse one step's condition string without dropping space-separated reagents."""
    text = normalize_dashes(raw_segment).strip().strip(";,")
    out: dict[str, Any] = {
        "conditions_raw": text,
        "solvent": None,
        "temperature_c": None,
        "time_h": None,
        "scale_mmol": None,
        "atmosphere": None,
        "reagents": [],
    }
    if not text:
        return out

    tokens = _split_top_level(text)
    reagents: list[str] = []
    _HAS_QTY_RE = re.compile(r"\(\s*(?:eq|equiv|mol\s*%|wt\s*%|M\b)|\b\d+(?:\.\d+)?\s*(?:eq|equiv|mol\s*%)", re.I)
    _TIME_RANGE_SERIES_RE = re.compile(
        r"(?<![A-Za-z0-9])(\d+(?:\.\d+)?)\s*(h|hr|hrs|min|d|day|days)\s*-\s*(\d+(?:\.\d+)?)\s*(h|hr|hrs|min|d|day|days)(?:\s*\(\s*series\s*\))?",
        re.I,
    )
    for tok in tokens:
        rem = re.sub(r"\(\s*series\s*\)", " ", tok, flags=re.I)
        # Mixed solvent pairs written with spaces like "t-BuOH H2O"
        rem = re.sub(r"\b(t-BuOH|tBuOH|THF|MeOH|EtOH|MeCN|CH3CN|ACN)\s+H2O\b", r"\1-H2O", rem, flags=re.I)
        # Solvent (match whole word, prefer longest multi-solvent tokens like t-BuOH-H2O).
        # If the token carries a reagent quantity (e.g. "pyridine (eq)"), preserve it as a reagent too.
        tok_has_qty = bool(_HAS_QTY_RE.search(rem))
        matched_solv = None
        for solv in _SOLVENTS:
            pat = re.compile(rf"(?<![A-Za-z0-9/]){re.escape(solv)}(?![A-Za-z0-9/])", re.I)
            if pat.search(rem):
                if not tok_has_qty:
                    if out["solvent"] is None:
                        out["solvent"] = solv
                    rem = pat.sub(" ", rem)
                    matched_solv = solv
                    break
                else:
                    matched_solv = solv
                    break
        # Time range like "1 h-2 d (series)" — keep first bound cleanly without leaking "2 d (series)"
        trs = _TIME_RANGE_SERIES_RE.search(rem)
        if trs:
            if out["time_h"] is None:
                val = float(trs.group(1))
                u = trs.group(2).lower()
                if u.startswith("min"):
                    val = round(val / 60.0, 2)
                elif u.startswith("d"):
                    val = round(val * 24.0, 2)
                out["time_h"] = int(val) if float(val).is_integer() else val
            rem = rem[:trs.start()] + " " + rem[trs.end():]
        # Temperature range (e.g. 0 °C -> rt)
        tr = _TEMP_RANGE_RE.search(rem)
        if tr:
            if out["temperature_c"] is None:
                out["temperature_c"] = f"{tr.group(1)} °C→{tr.group(2).strip()}"
            rem = rem[:tr.start()] + " " + rem[tr.end():]
        else:
            tm = _TEMP_RE.search(rem)
            if tm:
                if out["temperature_c"] is None:
                    out["temperature_c"] = _format_temp(tm.group(1), tm.group(2))
                rem = rem[:tm.start()] + " " + rem[tm.end():]
        # Time
        ti = _TIME_RE.search(rem)
        if ti:
            if out["time_h"] is None:
                if ti.group(3):
                    out["time_h"] = "overnight"
                else:
                    val = float(ti.group(1))
                    unit = ti.group(2).lower()
                    if unit.startswith("min"):
                        val = round(val / 60.0, 2)
                    elif unit.startswith("d"):
                        val = round(val * 24.0, 2)
                    out["time_h"] = int(val) if float(val).is_integer() else val
            rem = rem[:ti.start()] + " " + rem[ti.end():]
        # Atmosphere (standalone word)
        at = _ATMO_RE.search(rem)
        if at:
            if out["atmosphere"] is None:
                out["atmosphere"] = at.group(1)
            rem = rem[:at.start()] + " " + rem[at.end():]
        # Solvent volumes (e.g. "2 mL", "5 mL")
        rem = _VOL_RE.sub(" ", rem)
        # Scale (capture mmol if present; keep token text if attached to a labeled reagent like "1a 0.1 mmol")
        sc = _SCALE_RE.search(rem)
        if sc and out["scale_mmol"] is None:
            sval = float(sc.group(1))
            if sc.group(2).lower() == "mol":
                sval *= 1000.0
            if 0 < sval <= 10000:
                out["scale_mmol"] = int(sval) if float(sval).is_integer() else sval

        cleaned = re.sub(r"\s+", " ", rem).strip(" ,;—-")
        # Skip empty leftovers or pure numeric/ratio remnants or "none"/"no catalyst"
        if not cleaned or re.match(r"^(?:none|no\s+catalyst|\(\d+:\d+\)|0\.\d+\s*M|\d+(?:\.\d+)?\s*(?:mmol|mol))$", cleaned, re.I):
            continue
        if len(cleaned) <= 280 and cleaned not in reagents:
            reagents.append(cleaned)
        # If no separate solvent token existed but a solvent word with (eq) was used, leave solvent intact only if duplicated elsewhere
        _ = matched_solv

    out["reagents"] = reagents[:40]
    return out


def parse_reaction_steps(
    conditions_raw: str | None,
    *,
    reaction_type: str | None = None,
    notes: str | None = None,
    explicit_substeps: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Parse flat or multi-step condition text into structured substeps + top summary."""
    raw = normalize_dashes(conditions_raw).strip()
    rt_norm = normalize_dashes(reaction_type).strip()
    notes_norm = normalize_dashes(notes).strip()

    # Use explicit structured substeps when provided by extractor
    if isinstance(explicit_substeps, list) and explicit_substeps:
        parsed_steps = []
        for i, st in enumerate(explicit_substeps, 1):
            cdict = st.get("conditions") if isinstance(st.get("conditions"), dict) else {}
            s_raw = str(cdict.get("conditions_raw") or st.get("conditions_raw") or "")
            p = _parse_single_step_conditions(s_raw) if s_raw else {
                "conditions_raw": "",
                "solvent": cdict.get("solvent"),
                "temperature_c": cdict.get("temperature_c"),
                "time_h": cdict.get("time_h"),
                "scale_mmol": cdict.get("scale_mmol"),
                "atmosphere": cdict.get("atmosphere"),
                "reagents": list(cdict.get("reagents") or []),
            }
            parsed_steps.append({
                "step_index": int(st.get("step_index") or i),
                "reaction_type": st.get("reaction_type") or "",
                "intermediate_label": st.get("intermediate_label") or "",
                "intermediate_drawn": st.get("intermediate_drawn"),
                "yield_raw": st.get("yield_raw"),
                "conditions": p,
            })
        top = _merge_step_summary(raw, parsed_steps)
        return {
            "is_multistep": len(parsed_steps) > 1,
            "step_count": len(parsed_steps),
            "substeps": parsed_steps,
            "conditions": top,
        }

    # Heuristic splitting on "then" or numbered "1) ... 2) ..." / "i) ... ii) ..."
    chunks: list[str] = []
    if _NUMBERED_STEP_SPLIT_RE.search(raw):
        chunks = [c.strip() for c in _NUMBERED_STEP_SPLIT_RE.split(raw) if c.strip()]
    elif _THEN_SPLIT_RE.search(raw):
        chunks = [c.strip() for c in _THEN_SPLIT_RE.split(raw) if c.strip()]
    elif raw:
        chunks = [raw]

    # Split reaction_type labels on "then" when counts align
    rt_parts = [p.strip() for p in re.split(r"\s*\bthen\b\s*", rt_norm, flags=re.I) if p.strip()] if rt_norm else []
    declared_steps = 1
    m_sc = _STEP_COUNT_RE.search(notes_norm + " " + raw)
    if m_sc:
        tok = m_sc.group(1) or m_sc.group(2)
        declared_steps = int(tok) if tok.isdigit() else _WORD_NUM.get(tok.lower(), 1)
    if len(rt_parts) > declared_steps:
        declared_steps = len(rt_parts)

    substeps: list[dict[str, Any]] = []
    for i, ch in enumerate(chunks, 1):
        parsed = _parse_single_step_conditions(ch)
        if len(rt_parts) == len(chunks):
            step_rt = rt_parts[i - 1]
        elif len(chunks) == 1:
            step_rt = rt_norm
        else:
            step_rt = ""
        substeps.append({
            "step_index": i,
            "reaction_type": step_rt,
            "intermediate_label": "",
            "intermediate_drawn": None,
            "yield_raw": None,
            "conditions": parsed,
        })

    step_count = max(len(substeps), declared_steps)
    is_multi = step_count > 1
    top = _merge_step_summary(raw, substeps)
    return {
        "is_multistep": is_multi,
        "step_count": step_count,
        "substeps": substeps,
        "conditions": top,
    }


def _merge_step_summary(raw: str, substeps: list[dict[str, Any]]) -> dict[str, Any]:
    """Build top-level flat conditions dict from step 1..N without losing step reagents."""
    if not substeps:
        return {
            "conditions_raw": raw,
            "solvent": None,
            "temperature_c": None,
            "time_h": None,
            "scale_mmol": None,
            "atmosphere": None,
            "reagents": [],
        }
    if len(substeps) == 1:
        c = dict(substeps[0]["conditions"])
        c["conditions_raw"] = raw or c.get("conditions_raw", "")
        return c

    solvents = []
    reagents = []
    temps = []
    times = []
    scale = None
    atmo = None
    for st in substeps:
        c = st["conditions"]
        idx = st["step_index"]
        if c.get("solvent") and c["solvent"] not in solvents:
            solvents.append(c["solvent"])
        if c.get("temperature_c") is not None:
            temps.append(f"S{idx}: {c['temperature_c']}°C" if isinstance(c["temperature_c"], (int, float)) else f"S{idx}: {c['temperature_c']}")
        if c.get("time_h") is not None:
            times.append(f"S{idx}: {c['time_h']}h" if isinstance(c["time_h"], (int, float)) else f"S{idx}: {c['time_h']}")
        if c.get("scale_mmol") is not None and scale is None:
            scale = c["scale_mmol"]
        if c.get("atmosphere") and atmo is None:
            atmo = c["atmosphere"]
        for r in c.get("reagents") or []:
            tag = f"[S{idx}] {r}"
            if tag not in reagents:
                reagents.append(tag)
    # Keep top-level scalar fields schema-valid (fields.js validates temperature_c & time_h as scalars);
    # per-step temperatures and times are displayed in full inside the Step 1 / Step 2 cards.
    uniq_temps = []
    uniq_times = []
    for st in substeps:
        tv = st["conditions"].get("temperature_c")
        hv = st["conditions"].get("time_h")
        if tv is not None and tv not in uniq_temps:
            uniq_temps.append(tv)
        if hv is not None and hv not in uniq_times:
            uniq_times.append(hv)
    return {
        "conditions_raw": raw,
        "solvent": " / ".join(solvents) if solvents else None,
        "temperature_c": uniq_temps[0] if len(uniq_temps) == 1 else None,
        "time_h": uniq_times[0] if len(uniq_times) == 1 else None,
        "scale_mmol": scale,
        "atmosphere": atmo,
        "reagents": reagents[:40],
    }


def parse_selectivity(raw: Any) -> dict[str, Any]:
    """Parse ``ee``, ``dr``, and ``E:Z`` / ``Z:E`` selectivity strings."""
    text = normalize_dashes(raw).strip()
    ee = None
    dr = None
    ez = None
    if text:
        m_ee = _EE_RE.search(text)
        if m_ee:
            ee = m_ee.group(1) or m_ee.group(2)
        m_dr = _DR_RE.search(text)
        if m_dr:
            dr = (m_dr.group(1) or m_dr.group(2)).strip()
        m_ez = _EZ_RE.search(text)
        if m_ez:
            ratio = (m_ez.group(1) or m_ez.group(4) or "").strip()
            lbl = re.sub(r"\s+", "", (m_ez.group(2) or m_ez.group(3) or "E:Z").upper())
            ez = f"{ratio} {lbl}"
    return {"ee": ee, "dr": dr, "ez": ez, "raw": text or None}


def detect_collapsed_multistep(
    *,
    conditions_raw: str | None = None,
    reaction_type: str | None = None,
    notes: str | None = None,
    substeps: list[dict[str, Any]] | None = None,
    is_one_pot_tandem: bool = False,
) -> list[str]:
    """Return ``['MULTISTEP_COLLAPSED']`` when multi-step cues lack structured ``substeps``."""
    if is_one_pot_tandem or (isinstance(substeps, list) and len(substeps) > 1):
        return []
    raw = normalize_dashes(conditions_raw)
    rt = normalize_dashes(reaction_type)
    nt = normalize_dashes(notes)
    has_cue = bool(
        _THEN_SPLIT_RE.search(raw)
        or _NUMBERED_STEP_SPLIT_RE.search(raw)
        or re.search(r"\bthen\b", rt, re.I)
        or _STEP_COUNT_RE.search(nt)
    )
    return ["MULTISTEP_COLLAPSED"] if has_cue else []
