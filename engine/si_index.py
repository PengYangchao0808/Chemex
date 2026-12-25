"""P6-C SI HRMS inverted index + unit binding + intermediate formula lookup.

Pure, read-only over a P6 state text directory.  No network, no production DB.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

from chemex.tools import hrms as hrms_mod


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


_HRMS_TRIGGER = re.compile(r"HRMS", re.I)
_ADDUCT_RE = re.compile(r"\[\s*(M[^\]]{0,24}?)\s*\]\s*([+-])")
_FOUND_RE = re.compile(r"\bfound\s*[:,=\s]*(\d+\.\d+)", re.I)
_FORMULA_RES = [
    re.compile(r"(?:calcd|calculated)(?:\s+for)?\s+([A-Z][A-Za-z0-9]{1,30})", re.I),
    re.compile(r"exact mass\s+calculated\s+for\s+([A-Z][A-Za-z0-9]{1,30})", re.I),
    re.compile(r"for\s+([A-Z][A-Za-z0-9]{1,30})\s*(?:\[|\[?M)", re.I),
]
_TABLE_ENTRY_RE = re.compile(r"Table\s+(\d+)\s*,\s*entry\s*(\d+[a-z]?)", re.I)
_HEADING_RE = re.compile(r"\(([A-Za-z0-9][A-Za-z0-9\-]{0,14})\)")


def _base_label(value: Any) -> str | None:
    s = str(value or "").strip()
    if not s:
        return None
    s = re.sub(r"\s*\(.*?\)\s*$", "", s).strip()
    return s or None


def _unit_label_tokens(unit: Mapping[str, Any]) -> set[str]:
    out: set[str] = set()
    for key in ("label", "product_label"):
        b = _base_label(unit.get(key))
        if b:
            out.add(b)
            if b.upper().startswith("T") and "-" in b:
                out.add(b.upper())
    for a in unit.get("aliases") or []:
        b = _base_label(a)
        if b and not b.startswith("unlabelled-"):
            out.add(b)
    return out


def _iter_text_pages(meta: Mapping[str, Any], state_dir: Path) -> list[dict[str, Any]]:
    docs = {str(d.get("doc_id")): d for d in (meta.get("documents") or []) if d.get("doc_id")}
    out = []
    tdir = state_dir / "texts"
    if not tdir.is_dir():
        return out
    for f in sorted(tdir.glob("*.txt")):
        m = re.match(r"^(?P<doc>.+)__p(?P<page>\d+)\.txt$", f.name)
        if not m:
            continue
        doc_id = m.group("doc")
        d = docs.get(doc_id) or {}
        out.append({"doc_id": doc_id, "doc_type": str(d.get("doc_type") or ""),
                    "page": int(m.group("page")), "path": f, "text": f.read_text(encoding="utf-8", errors="replace")})
    return out


def _heading_events(flat: str, doc_type: str) -> list[tuple[int, str]]:
    ev: list[tuple[int, str]] = []
    for m in _TABLE_ENTRY_RE.finditer(flat):
        try:
            tno = int(m.group(1)); ent = int(re.match(r"\d+", m.group(2)).group(0))
            suffix = m.group(2).lstrip("0123456789")
        except Exception:
            continue
        ev.append((m.start(), f"T{tno}-{ent:02d}{suffix}"))
    for m in _HEADING_RE.finditer(flat):
        cand = m.group(1)
        if re.fullmatch(r"S?\d+[a-z]{0,3}|trans-\d+|cis-\d+|T[12]-\d{2}", cand):
            ev.append((m.start(), cand))
    ev.sort()
    return ev


def _parse_hrms_window(window: str) -> dict[str, Any] | None:
    if not window or not _HRMS_TRIGGER.search(window):
        return None
    am = _ADDUCT_RE.search(window)
    adduct_raw = (am.group(1).strip() + am.group(2)) if am else None
    if am:
        a = re.sub(r"\s+", "", am.group(1))
        a = a.replace("−", "-").replace("–", "-")
        adduct = f"[{a}]{am.group(2)}"
    else:
        adduct = None
        pm = re.search(r"\(\s*(M[^)]{0,24})\s*\)\s*([+-])?", window)
        if pm:
            raw_a = re.sub(r"\s+", "", pm.group(1)).replace("−", "-").replace("–", "-")
            charge = pm.group(2) or ("+" if "+" in raw_a else "-" if "-" in raw_a else "+")
            core = raw_a.rstrip("+-")
            adduct = f"[{core}]{charge}"
            adduct_raw = pm.group(0)
    formula = None
    for rx in _FORMULA_RES:
        fm = rx.search(window)
        if fm:
            formula = fm.group(1).strip()
            if formula.endswith("+") or formula.endswith("-"):
                formula = formula[:-1]
            break
    fm2 = _FOUND_RE.search(window)
    found = float(fm2.group(1)) if fm2 else None
    loss = bool(adduct and re.search(r"[-\u2212–](?:CH3|tBu|t-Bu|C4H9|Me|Bn|OMe|MOM|CO2|H2O)", adduct, re.I))
    return {"adduct": adduct, "adduct_raw": adduct_raw, "observed_formula": formula,
            "observed_mz": found, "loss_adduct": loss, "normalized_window": window.strip()[:900]}


def build_hrms_index(meta: Mapping[str, Any], state_dir: str | Path) -> dict[str, Any]:
    state_dir = Path(state_dir)
    pages = _iter_text_pages(meta, state_dir)
    # HRMS records from SI first, then main (main often only has selected HRMS)
    pages.sort(key=lambda p: (0 if p["doc_type"] == "si" else 1, p["doc_id"], p["page"]))
    current_label: str | None = None
    current_heading: str = ""
    records: list[dict[str, Any]] = []
    last_doc = None
    for pg in pages:
        if pg["doc_id"] != last_doc:
            current_label, current_heading, last_doc = None, "", pg["doc_id"]
        text = pg["text"]
        flat = re.sub(r"\s+", " ", text)
        heads = _heading_events(flat, pg["doc_type"])
        hi = 0
        # windows: from each HRMS trigger to next HRMS (or +600 chars)
        starts = [m.start() for m in _HRMS_TRIGGER.finditer(flat)]
        for si, st in enumerate(starts):
            end = starts[si + 1] if si + 1 < len(starts) else min(len(flat), st + 800)
            win = flat[st:end]
            # heading that appears BEFORE this HRMS on the same page, or latest from previous page
            while hi < len(heads) and heads[hi][0] < st:
                current_label = heads[hi][1]; current_heading = flat[max(0, heads[hi][0] - 160):heads[hi][0] + 60]
                hi += 1
            parsed = _parse_hrms_window(win)
            if not parsed or found_bad(parsed):
                continue
            rec = {"record_id": f"{pg['doc_id']}:p{pg['page']}:{si + 1}", "doc_id": pg["doc_id"],
                   "doc_type": pg["doc_type"], "page": pg["page"], "label_guess": current_label,
                   "heading": current_heading, "quote": win[:500], "raw_text": win[:900], **parsed}
            rec["label_candidates"] = [current_label] if current_label else []
            records.append(rec)
        # Trailing headings on this page become the current label for the next page
        # (SI often prints the HRMS of compound N at the top of the page whose
        # bottom announces compound N+1).
        while hi < len(heads):
            current_label = heads[hi][1]
            current_heading = flat[max(0, heads[hi][0] - 160):heads[hi][0] + 60]
            hi += 1
    # Also support main-document HRMS (W200 has no SI): if no SI records, keep main records.
    # Build indices
    by_label: dict[str, list[dict[str, Any]]] = {}
    by_formula: dict[str, list[dict[str, Any]]] = {}
    for r in records:
        if r.get("loss_adduct"):
            r["status"] = "HRMS_NOT_APPLICABLE_LOSS"
            continue
        if not r.get("observed_mz") or not r.get("observed_formula"):
            r["status"] = "INCOMPLETE"
            continue
        r["status"] = "candidate"
        for lab in r.get("label_candidates") or []:
            by_label.setdefault(str(lab), []).append(r)
        by_formula.setdefault(str(r.get("observed_formula") or ""), []).append(r)
    return {"schema": "chemex.p6c.si-hrms-index.v1", "generated_at": _utc_now(),
            "records": records, "by_label": by_label, "by_formula": by_formula,
            "stats": {"records": len(records), "targets": sum(1 for r in records if r.get("status") == "candidate"),
                      "loss": sum(1 for r in records if r.get("status") == "HRMS_NOT_APPLICABLE_LOSS"),
                      "incomplete": sum(1 for r in records if r.get("status") == "INCOMPLETE"),
                      "labels": sorted(by_label)}}


def found_bad(p: Mapping[str, Any]) -> bool:
    return p.get("observed_mz") is None or p.get("observed_formula") is None or not p.get("adduct")


def save_hrms_index(meta: Mapping[str, Any], state_dir: str | Path, *, filename: str = "si_hrms_index.json") -> dict[str, Any]:
    idx = build_hrms_index(meta, Path(state_dir))
    (Path(state_dir) / filename).write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
    return idx


def load_hrms_index(state_dir: str | Path, *, filename: str = "si_hrms_index.json") -> dict[str, Any] | None:
    p = Path(state_dir) / filename
    if not p.is_file():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


def _candidate_score(unit: Mapping[str, Any], rec: Mapping[str, Any]) -> int:
    toks = _unit_label_tokens(unit)
    labels = {str(x) for x in (rec.get("label_candidates") or [])}
    if not toks or not labels:
        return 0
    score = 0
    for t in toks:
        for lab in labels:
            if t == lab:
                score = max(score, 100)
            elif t.upper() == lab.upper():
                score = max(score, 90)
    return score


HRMS_MATCH = "HRMS_MATCH"
HRMS_MISMATCH = "HRMS_MISMATCH"
HRMS_UNBOUND = "HRMS_UNBOUND"
HRMS_NOT_REPORTED = "HRMS_NOT_REPORTED"


def reporting_status(unit, *, verdict=None, has_target=False):
    """An empty index, missing label or unsupported ion never proves absence."""
    target = unit.get("hrms_target") or {}
    result = unit.get("hrms_result") or {}
    if not isinstance(result, Mapping):
        result = {}
    flags = {str(v).upper() for v in (unit.get("hrms_status"), result.get("status"), verdict)}
    if flags & {"AUTHOR_SI_FORMULA_TYPO", "HRMS_AUTHOR_SI_FORMULA_TYPO"}:
        return "AUTHOR_SI_FORMULA_TYPO"
    if flags & {"MARGINAL_MASS", "HRMS_MARGINAL_MASS"}:
        return "MARGINAL_MASS"
    if (flags & {"MISMATCH", HRMS_MISMATCH, "CONFLICT"} or result.get("formula_match") is False
            or result.get("mass_match") is False):
        return HRMS_MISMATCH
    if flags & {"MATCH", HRMS_MATCH, "MATCHED"} and isinstance(target, Mapping) and (
        target.get("observed_mz") or target.get("mz")
    ):
        return HRMS_MATCH
    binding = unit.get("si_hrms_match") or {}
    if has_target or target or verdict == "pending" or (isinstance(binding, Mapping) and (
        binding.get("status") == "ambiguous" or binding.get("record_id")
    )):
        return HRMS_UNBOUND
    proof = unit.get("hrms_reporting_evidence") or {}
    if (isinstance(proof, Mapping) and proof.get("status") == HRMS_NOT_REPORTED
            and proof.get("doc_id") and proof.get("pages") and proof.get("reason")
            and proof.get("product_label") and proof["product_label"] == unit.get("product_label")):
        return HRMS_NOT_REPORTED
    return HRMS_UNBOUND


def _binding_status(unit, target):
    if not unit.get("product_smiles") or not target.get("observed_mz"):
        return HRMS_UNBOUND
    from chemex.tools.tool_cli import CliError, _check_hrms_one
    try:
        result = _check_hrms_one(unit["product_smiles"], target["observed_mz"],
                                 target.get("adduct"), target.get("observed_formula"),
                                 target.get("ppm_tol", 5.0), True)
    except (CliError, ValueError, TypeError, RuntimeError):
        return HRMS_UNBOUND
    return {
        "MATCH": HRMS_MATCH,
        "MISMATCH": HRMS_MISMATCH,
        "MARGINAL_MASS": "MARGINAL_MASS",
        "AUTHOR_SI_FORMULA_TYPO": "AUTHOR_SI_FORMULA_TYPO",
    }.get(result.get("status"), HRMS_UNBOUND)


def match_unit_hrms(index: Mapping[str, Any], unit: Mapping[str, Any]) -> dict[str, Any]:
    recs = index.get("records") or []
    scored = []
    for r in recs:
        if r.get("status") != "candidate":
            continue
        sc = _candidate_score(unit, r)
        if sc > 0:
            scored.append((sc, r))
    scored.sort(key=lambda x: (-x[0], str(x[1].get("record_id"))))
    best = scored[0][0] if scored else 0
    top = [r for sc, r in scored if sc == best] if scored else []
    # remove duplicate records that represent the same formula/adduct/mz (e.g. repeated paragraph)
    uniq = {}
    for r in top:
        k = (r.get("observed_formula"), r.get("adduct"), round(float(r.get("observed_mz") or 0), 4))
        uniq.setdefault(k, r)
    top = list(uniq.values())
    if len(top) > 1 and unit.get("product_smiles"):
        # Disambiguate same-label SI sections by deterministic check-hrms against
        # the already verified product structure (e.g. TBS-protected isoxazoline
        # vs its ring-opened product).
        try:
            from chemex.tools import tool_cli as _tc
            matched = []
            for cand in top:
                try:
                    chk = _tc._check_hrms_one(str(unit["product_smiles"]), cand.get("observed_mz"), cand.get("adduct"),
                                               cand.get("observed_formula"), 5.0, True)
                    if chk.get("status") == "MATCH":
                        matched.append((cand, chk))
                except Exception:
                    continue
            if len(matched) == 1:
                top = [matched[0][0]]
        except Exception:
            pass
    label_source = "si_hrms_index"
    all_matched = False

    def _product_matches(cands):
        from chemex.tools import tool_cli as _tc
        seen = set(); matched = []
        for cand in cands:
            try:
                chk = _tc._check_hrms_one(str(unit["product_smiles"]), cand.get("observed_mz"), cand.get("adduct"),
                                           cand.get("observed_formula"), 5.0, True)
            except Exception:
                continue
            if chk.get("status") == "MATCH":
                # Replicate SI paragraphs of the same ion can differ by a few
                # 0.0001 Da; collapse them at 0.01 Da so one compound is not
                # declared ambiguous with itself.
                k = (cand.get("observed_formula"), cand.get("adduct"), round(float(cand.get("observed_mz") or 0), 2))
                if k not in seen:
                    seen.add(k); matched.append(cand)
        return matched

    if len(top) > 1 and unit.get("product_smiles"):
        pm = _product_matches(top)
        if len(pm) == 1:
            top = pm
        elif len(pm) == 0:
            top = []
    if not top and unit.get("product_smiles"):
        # Label extraction for W228/W309 SI headings is fragile; exact structure
        # HRMS agreement across all candidate records is a conservative fallback.
        pm_all = _product_matches([r for r in (index.get("records") or []) if r.get("status") == "candidate"])
        if len(pm_all) == 1:
            top = pm_all; label_source = "product_hrms_exact_match"; all_matched = True
    if len(top) > 1:
        return {"status": "ambiguous", "hrms_status": HRMS_UNBOUND, "target": None, "candidates": top, "reason": "MULTIPLE_HRMS_FOR_LABEL"}
    if not top:
        return {"status": "unbound", "hrms_status": reporting_status(unit) if not scored else HRMS_UNBOUND, "target": None, "candidates": [], "reason": "NO_HRMS_MATCH"}
    r = top[0]
    conflicting = bool(r.get("label_candidates")) and not (_unit_label_tokens(unit) & set(r.get("label_candidates") or []))
    target = {"observed_mz": r.get("observed_mz"), "adduct": r.get("adduct"),
              "observed_formula": r.get("observed_formula"), "ppm_tol": 5.0,
              "doc_id": r.get("doc_id"), "page": r.get("page"), "quote": r.get("quote"),
              "label_source": label_source, "record_id": r.get("record_id"),
              "match_score": 200 if all_matched else best, "adduct_raw": r.get("adduct_raw"),
              "label_conflict": conflicting, "si_label_guess": (r.get("label_candidates") or [None])[0]}
    return {"status": "bound", "hrms_status": _binding_status(unit, target), "target": target, "record": r, "candidates": top,
            "reason": "PRODUCT_HRMS_EXACT_MATCH" if all_matched else "LABEL_MATCH"}


def lookup_by_formula(index: Mapping[str, Any], formula: str, *, tolerance: float | None = None) -> dict[str, Any]:
    key = str(formula or "").strip()
    recs = list((index.get("by_formula") or {}).get(key) or [])
    # also try by_label->formula through parsed neutral? exact formula only is deterministic
    uniq = {}
    for r in recs:
        if r.get("status") != "candidate":
            continue
        k = (r.get("observed_formula"), r.get("adduct"), round(float(r.get("observed_mz") or 0), 4))
        uniq.setdefault(k, r)
    recs = list(uniq.values())
    return {"formula": key, "count": len(recs), "unique": len(recs) == 1, "records": recs,
            "backing": bool(recs)}


def bind_hrms_targets_to_units(meta: Mapping[str, Any], units: Sequence[dict[str, Any]], state_dir: str | Path, *,
                               force: bool = False) -> dict[str, Any]:
    """Attach high-confidence SI HRMS targets to unbound units; idempotent."""
    idx = load_hrms_index(state_dir)
    if idx is None:
        idx = save_hrms_index(meta, state_dir)
    bound = ambiguous = 0
    for u in units:
        if not force and isinstance(u.get("hrms_target"), Mapping) and u["hrms_target"].get("observed_mz") is not None:
            u["si_hrms_status"] = _binding_status(u, u["hrms_target"])
            bound += 1
            continue
        res = match_unit_hrms(idx, u)
        u["si_hrms_status"] = res["hrms_status"]
        if res["status"] == "bound":
            target = dict(res["target"])
            # Do not overwrite when unit already has a different target unless force
            u["hrms_target"] = target
            u["si_hrms_match"] = {"record_id": target.get("record_id"), "label_source": target.get("label_source"),
                                  "match_score": target.get("match_score"), "bound_at": _utc_now()}
            ev = {"doc_id": target.get("doc_id"), "page": target.get("page"), "quote": target.get("quote"),
                  "field_path": "si_hrms_index", "source": "p6c_si_hrms"}
            if not any(x.get("doc_id") == ev["doc_id"] and x.get("page") == ev["page"] and x.get("quote") == ev["quote"] for x in (u.get("evidence") or [])):
                u.setdefault("evidence", []).append(ev)
            bound += 1
        elif res["status"] == "ambiguous":
            u["si_hrms_match"] = {"status": "ambiguous", "candidate_count": len(res.get("candidates") or [])}
            ambiguous += 1
    counts = {k: sum(u["si_hrms_status"] == k for u in units)
              for k in (HRMS_MATCH, HRMS_MISMATCH, HRMS_UNBOUND, HRMS_NOT_REPORTED)}
    return {"bound": bound, "ambiguous": ambiguous, "unbound": counts[HRMS_UNBOUND],
            "hrms_status_counts": counts, "index_stats": idx.get("stats")}


__all__ = ["build_hrms_index", "save_hrms_index", "load_hrms_index", "match_unit_hrms",
           "lookup_by_formula", "bind_hrms_targets_to_units"]
