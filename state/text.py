from __future__ import annotations
import math
import re
from pathlib import Path
from typing import Any, Mapping, Sequence
from chemex.state.db import (
    SkillError,
    TERMINAL_STATUSES,
    _norm_quote,
    _parse_formula_ok,
    _resolve_asset,
    _slug,
    _utc_now,
)
from chemex.state.graph import (
    _apply_prior_to_unit,
    _family_id,
    _find_unit,
    _new_unit,
    _normalise_evidence,
    _unit_uid,
)
from chemex.state.documents import (
    _ensure_page_image,
    _render_crop_png,
)
from chemex.state.structure import (
    _check_unit_hrms,
    _finalize_unit,
    _norm_bbox,
    _register_failure,
)


def _apply_hrms_targets_to_unit(unit: dict[str, Any], meta: Mapping[str, Any], target: Mapping[str, Any],
                                evidence: list[dict[str, Any]]) -> None:
    unit["hrms_target"] = dict(target)
    existing = {(e.get("doc_id"), e.get("page"), _norm_quote(e.get("quote"))) for e in unit.get("evidence") or []}
    for e in evidence:
        key = (e.get("doc_id"), e.get("page"), _norm_quote(e.get("quote")))
        if key not in existing:
            unit["evidence"].append(e); existing.add(key)
    for alias in unit.get("aliases") or []:
        meta.setdefault("hrms_targets", {})[alias] = dict(target)


def _load_text_index(state_dir: Path) -> dict[tuple[str, int], str]:
    idx: dict[tuple[str, int], str] = {}
    tdir = state_dir / "texts"
    if tdir.is_dir():
        for f in sorted(tdir.glob("*.txt")):
            m = re.match(r"^(?P<doc>.+)__p(?P<page>\d+)\.txt$", f.name)
            if not m:
                continue
            try:
                idx[(m.group("doc"), int(m.group("page")))] = f.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
    return idx


def _ground_quote(idx: Mapping[tuple[str, int], str], quote: Any, doc_id: Any = None, page: Any = None) -> tuple[bool, str | None, int | None, str | None]:
    q = _norm_quote(quote)
    if not q:
        return False, None, None, "EMPTY_QUOTE"
    pg: int | None = None
    try:
        pg = int(page) if page is not None else None
    except (TypeError, ValueError):
        pg = None
    did = str(doc_id).strip() if doc_id not in (None, "") else None

    def hit(d: str, p: int) -> bool:
        t = idx.get((d, int(p)))
        return t is not None and q in _norm_quote(t)

    if did and pg is not None:
        if hit(did, pg):
            return True, did, pg, None
        for d, p in sorted(idx):
            if hit(d, p):
                return False, d, p, f"QUOTE_PAGE_MISMATCH: quote found in {d} p{p}, not {did} p{pg}"
        return False, None, None, "QUOTE_NOT_GROUNDED"
    if did:
        for d, p in sorted(idx):
            if d == did and hit(d, p):
                return True, d, p, None
        for d, p in sorted(idx):
            if hit(d, p):
                return False, d, p, f"QUOTE_PAGE_MISMATCH: quote found in {d} p{p}, not {did}"
        return False, None, None, "QUOTE_NOT_GROUNDED"
    if pg is not None:
        for d, p in sorted(idx):
            if p == pg and hit(d, p):
                return True, d, p, None
    for d, p in sorted(idx):
        if hit(d, p):
            return True, d, p, None
    return False, None, None, "QUOTE_NOT_GROUNDED"


# ---- agent3_text_prior ----
def _handle_text_prior(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    paper = meta["paper_id"]
    warnings: list[str] = []
    idx = _load_text_index(state_dir)
    if not idx:
        raise SkillError("TEXT_INDEX_EMPTY", "no page texts are indexed for this paper; cannot ground quotes")

    def ground(item: Mapping[str, Any], what: str) -> tuple[str, int, str]:
        quote = item.get("quote")
        if not isinstance(quote, str) or not quote.strip():
            raise SkillError("QUOTE_REQUIRED", f"{what}: a verbatim quote is required", {"item": dict(item)})
        ok, gdoc, gpage, why = _ground_quote(idx, quote, item.get("doc_id"), item.get("page"))
        if not ok:
            code = "QUOTE_PAGE_MISMATCH" if why and why.startswith("QUOTE_PAGE_MISMATCH") else "QUOTE_NOT_GROUNDED"
            raise SkillError(code, f"{what}: {why or 'quote not found verbatim in indexed page text'}", {"item": dict(item), "hint": why})
        return str(gdoc), int(gpage), quote

    abbrevs_raw = payload.get("abbreviations") or {}
    if not isinstance(abbrevs_raw, Mapping):
        raise SkillError("INVALID_PAYLOAD", "abbreviations must be an object mapping name -> {expansion, quote, doc_id, page}")
    abbrevs: dict[str, str] = {}
    abbrev_items: list[dict[str, Any]] = []
    for name, raw in abbrevs_raw.items():
        nm = str(name).strip()
        if not nm:
            raise SkillError("INVALID_PAYLOAD", "abbreviation name must be non-empty")
        if isinstance(raw, str):
            raise SkillError("ABBREVIATION_QUOTE_REQUIRED", f"abbreviation {nm!r}: provide {{expansion, quote, doc_id, page}} (plain string is ungrounded)")
        if not isinstance(raw, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"abbreviation {nm!r} must be an object")
        exp = str(raw.get("expansion") or raw.get("value") or "").strip()
        if not exp:
            raise SkillError("INVALID_PAYLOAD", f"abbreviation {nm!r} needs a non-empty expansion")
        gdoc, gpage, quote = ground(raw, f"abbreviation {nm!r}")
        abbrevs[nm] = exp
        abbrev_items.append({"name": nm, "expansion": exp, "doc_id": gdoc, "page": gpage, "quote": quote})

    iupac_raw = payload.get("iupac") or []
    if not isinstance(iupac_raw, list):
        raise SkillError("INVALID_PAYLOAD", "iupac must be a list")
    iupac_items: list[dict[str, Any]] = []
    for i, raw in enumerate(iupac_raw):
        if not isinstance(raw, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"iupac[{i}] must be an object")
        label = str(raw.get("label") or "").strip()
        name = str(raw.get("name") or "").strip()
        if not label or not name:
            raise SkillError("INVALID_PAYLOAD", f"iupac[{i}] requires label and name")
        gdoc, gpage, quote = ground(raw, f"iupac {label}")
        iupac_items.append({"label": label, "name": name, "doc_id": gdoc, "page": gpage, "quote": quote})

    hrms_raw = payload.get("hrms") or []
    if not isinstance(hrms_raw, list):
        raise SkillError("INVALID_PAYLOAD", "hrms must be a list")
    hrms_items: list[dict[str, Any]] = []
    for i, raw in enumerate(hrms_raw):
        if not isinstance(raw, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"hrms[{i}] must be an object")
        label = str(raw.get("label") or "").strip()
        if not label:
            raise SkillError("INVALID_PAYLOAD", f"hrms[{i}] requires label")
        try:
            mz = float(raw.get("observed_mz"))
        except (TypeError, ValueError):
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: observed_mz must be a positive number")
        if not math.isfinite(mz) or mz <= 0:
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: observed_mz must be a positive number")
        adduct = str(raw.get("adduct") or raw.get("ion") or "").strip()
        if not adduct:
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: adduct is required (e.g. '[M+H]+')")
        formula = raw.get("observed_formula")
        formula = str(formula).strip() if formula not in (None, "") else None
        if formula and not _parse_formula_ok(formula):
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: cannot parse observed_formula {formula!r}")
        try:
            tol = float(raw.get("ppm_tol", 5.0))
        except (TypeError, ValueError):
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: ppm_tol must be > 0")
        if not math.isfinite(tol) or tol <= 0:
            raise SkillError("INVALID_HRMS_TARGET", f"hrms {label}: ppm_tol must be > 0")
        gdoc, gpage, quote = ground(raw, f"hrms {label}")
        hrms_items.append({"label": label, "observed_mz": mz, "adduct": adduct, "observed_formula": formula,
                           "ppm_tol": tol, "doc_id": gdoc, "page": gpage, "quote": quote})

    if not abbrev_items and not iupac_items and not hrms_items:
        warnings.append("TEXT_PRIOR_EMPTY")
    now = _utc_now()
    meta["abbreviations"] = dict(abbrevs)
    meta.setdefault("iupac_by_label", {})
    meta.setdefault("hrms_targets", {})
    for it in abbrev_items:
        for u in units:
            u["abbreviations"][it["name"]] = it["expansion"]
    for it in iupac_items:
        names = meta["iupac_by_label"].setdefault(it["label"], [])
        if it["name"] not in names:
            names.append(it["name"])
        ev = {"doc_id": it["doc_id"], "page": it["page"], "quote": it["quote"], "field_path": "agent3_prior", "source": "dsh_text_prior"}
        for u in units:
            if it["label"] in (u.get("aliases") or []):
                if it["name"] not in u["iupac_names"]:
                    u["iupac_names"].append(it["name"])
                if not any(e.get("doc_id") == ev["doc_id"] and e.get("page") == ev["page"] and _norm_quote(e.get("quote")) == _norm_quote(ev["quote"]) and e.get("field_path") == "agent3_prior" for e in u["evidence"]):
                    u["evidence"].append(ev)
        if not any(it["label"] in (u.get("aliases") or []) for u in units):
            warnings.append(f"IUPAC_LABEL_PENDING:{it['label']}")
    for it in hrms_items:
        target = {k: it[k] for k in ("observed_mz", "adduct", "observed_formula", "ppm_tol", "doc_id", "page", "quote")}
        meta["hrms_targets"][it["label"]] = dict(target)
        ev = {"doc_id": it["doc_id"], "page": it["page"], "quote": it["quote"], "field_path": "agent3_prior", "source": "dsh_text_prior"}
        matched = False
        for u in units:
            if it["label"] in (u.get("aliases") or []):
                matched = True
                _apply_hrms_targets_to_unit(u, meta, target, [ev])
                if u.get("product_smiles") and u.get("status") not in TERMINAL_STATUSES:
                    outcome = _check_unit_hrms(u, meta)
                    if outcome == "match":
                        _finalize_unit(u, meta)
                    elif outcome == "mismatch":
                        _register_failure(u, meta, "HRMS_MISMATCH", suggested_action="REPAIR_STRUCTURE")
                else:
                    _finalize_unit(u, meta)
        if not matched:
            warnings.append(f"HRMS_LABEL_PENDING:{it['label']}")
    meta["text_prior"] = {"committed": True, "source": "commit", "committed_at": now, "legacy_seed": False,
                          "abbreviations": abbrevs, "iupac": iupac_items, "hrms": hrms_items, "warnings": warnings}
    meta["text_prior_committed_at"] = now
    result = {"abbreviations": len(abbrev_items), "iupac": len(iupac_items), "hrms": len(hrms_items),
              "warnings": warnings}
    return result, warnings


# ---- agent2_table_read ----
def _handle_table_read(conn, meta, payload, task, units, state_dir, ws) -> tuple[dict[str, Any], list[str]]:
    paper = meta["paper_id"]
    warnings: list[str] = []
    task_table = task.get("table_id")
    table_id = str(payload.get("table_id") or task_table or "").strip()
    if not table_id:
        raise SkillError("INVALID_PAYLOAD", "table read payload requires table_id")
    if task_table and table_id != task_table:
        raise SkillError("TASK_MISMATCH", f"payload table_id {table_id!r} does not match task table {task_table!r}")
    rows_raw = payload.get("rows", payload.get("entries", payload.get("items")))
    if not isinstance(rows_raw, list) or not rows_raw:
        raise SkillError("INVALID_PAYLOAD", "table read payload requires a non-empty rows list")
    fam = next((f for f in (meta.get("families") or []) if str(f.get("table_id") or "") == table_id), None)
    fam_idx = next((i for i, f in enumerate(meta.get("families") or []) if str(f.get("table_id") or "") == table_id), None)
    doc_default = payload.get("doc_id") or (fam or {}).get("doc_id") or task.get("doc_id") or ""
    page_default = payload.get("page") if payload.get("page") is not None else ((fam or {}).get("page") or task.get("page"))
    new_family = False
    if fam is None:
        fam = {"family_id": _family_id(paper, f"{doc_default}:{table_id}"), "kind": "scope_table", "table_id": table_id,
               "anchor": f"{doc_default}:{table_id}", "caption": str(payload.get("caption") or ""), "doc_id": doc_default,
               "page": page_default, "expected_units": None, "count_confidence": "unknown", "read_status": "pending",
               "source": "table_read_commit", "crop_path": None, "image_paths": []}
        new_family = True
    top_ev = _normalise_evidence(payload.get("evidence_refs"))
    norm_rows: list[dict[str, Any]] = []
    seen_labels: set[str] = set()
    for i, r in enumerate(rows_raw):
        if not isinstance(r, Mapping):
            raise SkillError("INVALID_PAYLOAD", f"rows[{i}] must be an object")
        raw_labels = r.get("labels") or []
        labels = [str(x).strip() for x in raw_labels if str(x).strip()] if isinstance(raw_labels, (list, tuple)) else ([str(raw_labels).strip()] if str(raw_labels).strip() else [])
        product_label = str(r.get("product_label") or r.get("label") or "").strip()
        entry = str(r.get("entry") if r.get("entry") is not None else "").strip()
        primary = product_label or (labels[0] if labels else "") or (f"{table_id}-{entry}" if entry else "")
        if not primary:
            primary = f"row-{i + 1:02d}"
        if not product_label and labels:
            product_label = labels[0]
        if primary in seen_labels:
            raise SkillError("DUPLICATE_LABEL", f"duplicate row label {primary!r} in table read payload")
        if _find_unit(units, primary) is not None:
            raise SkillError("DUPLICATE_UNIT_LABEL", f"unit {primary!r} already exists; table read cannot overwrite it")
        seen_labels.add(primary)
        ev = _normalise_evidence(r.get("evidence_refs")) or top_ev
        if not ev:
            raise SkillError("EVIDENCE_REQUIRED", f"rows[{i}] ({primary}) requires evidence_refs with doc_id and positive page")
        norm_rows.append({"entry": entry or None, "labels": labels or [primary], "product_label": product_label or primary,
                          "substrate_label": str(r.get("substrate_label") or "").strip() or None,
                          "primary": primary, "yield_raw": r.get("yield_raw", r.get("yield")),
                          "yield_percent": r.get("yield_percent", r.get("yield_value")),
                          "conditions": r.get("conditions") if isinstance(r.get("conditions"), Mapping) else {},
                          "reagents": r.get("reagents"), "solvent": r.get("solvent"), "temperature": r.get("temperature"),
                          "time": r.get("time"), "atmosphere": r.get("atmosphere"),
                          "footnotes": r.get("footnotes") or r.get("footnote_refs") or [],
                          "row_text": r.get("row_text") or r.get("text"), "entry_note": r.get("entry_note"),
                          "crop_path": r.get("crop_path"), "bbox": r.get("bbox_pdf_points") or r.get("bbox"),
                          "evidence": ev})
    if new_family:
        meta.setdefault("families", []).append(fam)
        fam_idx = len(meta["families"]) - 1
    now = _utc_now()
    created_units: list[dict[str, Any]] = []
    main_pdf = next((d.get("pdf_path") for d in (meta.get("documents") or []) if d.get("doc_id") == doc_default and d.get("pdf_path")), None)
    if not main_pdf:
        main_pdf = next((d.get("pdf_path") for d in (meta.get("documents") or []) if d.get("doc_type") == "main" and d.get("pdf_path")), None)
    for row in norm_rows:
        label = row["primary"]
        u = _new_unit(unit_uid=_unit_uid(paper, fam["family_id"], label), label=label, labels=row["labels"],
                      family_id=fam["family_id"], doc_id=doc_default or None,
                      page=int(page_default) if page_default is not None else None, kind="table_row", status="pending")
        u["row_text"] = row["row_text"]
        u["yield_raw"] = None if row["yield_raw"] is None else str(row["yield_raw"])
        try:
            u["yield_percent"] = float(row["yield_percent"]) if row["yield_percent"] is not None else None
        except (TypeError, ValueError):
            u["yield_percent"] = None
        cond = dict(row["conditions"])
        for k in ("reagents", "solvent", "temperature", "time", "atmosphere"):
            if row.get(k) is not None and k not in cond:
                cond[k] = row[k]
        u["conditions"] = cond
        u["evidence"] = row["evidence"]
        u["provenance"] = {"paper_id": paper, "source": "table_read_commit", "table_id": table_id,
                           "entry": row["entry"], "substrate_label": row["substrate_label"],
                           "footnotes": row["footnotes"], "entry_note": row["entry_note"]}
        crop = _resolve_asset(row.get("crop_path"), ws, state_dir)
        if crop is None and row.get("bbox") and main_pdf:
            bbox = _norm_bbox(row["bbox"])
            if bbox and u.get("page"):
                out = state_dir / "crops" / f"{_slug(label)}.png"
                try:
                    crop = _render_crop_png(main_pdf, int(u["page"]), bbox, out, zoom=4.5, padding=2.0)
                    u["crop_bbox_pdf_points"] = bbox
                except Exception as exc:
                    warnings.append(f"CROP_RENDER_FAILED:{label}:{type(exc).__name__}")
        u["crop_path"] = crop
        _apply_prior_to_unit(u, meta)
        for alias in u.get("aliases") or []:
            tgt = (meta.get("hrms_targets") or {}).get(alias)
            if isinstance(tgt, Mapping) and tgt.get("observed_mz") is not None and not u.get("hrms_target"):
                u["hrms_target"] = dict(tgt)
            for nm in (meta.get("iupac_by_label") or {}).get(alias, []) or []:
                if nm not in u["iupac_names"]:
                    u["iupac_names"].append(nm)
        u["page_image"] = _ensure_page_image(meta, state_dir, u.get("doc_id"), u.get("page"), zoom=1.25)
        units.append(u); created_units.append(u)
    if fam_idx is not None and fam_idx < len(meta.get("families") or []):
        meta["families"][fam_idx]["read_status"] = "read"
        meta["families"][fam_idx]["rows_read"] = len(created_units)
        meta["families"][fam_idx]["read_at"] = now
    expected = (fam or {}).get("expected_units")
    if expected is not None:
        try:
            if int(expected) != len(created_units):
                warnings.append(f"ROW_COUNT_MISMATCH:expected={expected},read={len(created_units)}")
        except (TypeError, ValueError):
            pass
    result = {"table_id": table_id, "rows_read": len(created_units), "units_created": [u["label"] for u in created_units],
              "warnings": warnings}
    return result, warnings
