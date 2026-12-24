"""Markush assembly pipeline for ChemEx V2 Stage 2.

This module connects three already-existing pieces without touching the main
ChemEx tables:

* Docling `document_assets.json` tables with R-group columns / inline R labels
  (`extract_substituent_table_rows`);
* MolParser E-SMILES or a mapped-dummy SMILES template plus substituent
  assignments (`substitute_markush_object`);
* RDKit canonicalisation/roundtrip validation, HRMS exact-mass verification and
  the additive `structure_candidates` pool (`assemble_and_validate`,
  `build_markush_candidates`).

No reaction, review or evidence row is ever written here.  A candidate is only
written with `status == "candidate"` when a single RDKit-validated product was
assembled and the supplied HRMS evidence does not contradict it.  Missing HRMS
evidence stays `hrms_status == "MS_MISSING"` -- it is never upgraded to a
match.  Ambiguous or multi-product Markush expansions are retained in the
return value (products + warnings) but never called valid and never written as
candidates.

Public API:
    extract_substituent_table_rows(assets)
    substitute_markush_object(obj, definitions, *, max_outputs=64)
    assemble_and_validate(obj, definitions, *, expected_mz_text=None,
                          hrms_records=None, ...
    build_markush_candidates(conn, reaction_id, objects, *,
                             substituent_rows=None, definitions=None, ...)
"""
from __future__ import annotations

import json
import re
import sqlite3
from typing import Any, Mapping, Sequence

from chemex.tools import candidate_store as _candidates
from chemex.tools.hrms import (
    DEFAULT_TOLERANCE_DA,
    DEFAULT_TOLERANCE_MODE,
    DEFAULT_TOLERANCE_PPM,
    STATUS_HRMS_MATCH,
    STATUS_HRMS_MISMATCH,
    STATUS_LOW_RES_MS_ONLY,
    STATUS_MS_MISSING,
    verify_hrms,
)
from chemex.tools.legacy import assemble_core

try:  # optional at import time so a missing/broken install reports as a warning
    from molparser.utils import substitute_markush as _molparser_substitute_markush
except Exception:  # pragma: no cover - molparser is installed in the project venv
    _molparser_substitute_markush = None

__all__ = [
    "extract_substituent_table_rows",
    "substitute_markush_object",
    "assemble_and_validate",
    "build_markush_candidates",
    "HRMS_NOT_EVALUATED",
]

HRMS_NOT_EVALUATED = "NOT_EVALUATED"
MAX_MOLPARSER_OUTPUTS = 64

# ---------------------------------------------------------------------------
# R-label / table helpers
# ---------------------------------------------------------------------------
_NUM_CHARS = "⁰¹²³⁴⁵⁶⁷⁸⁹₀₁₂₃₄₅₆₇₈₉"
_SUP_TRANS = {ord(ch): str(i % 10) for i, ch in enumerate(_NUM_CHARS)}
_R_TOKEN_PATTERN = r"(?<![A-Za-z0-9])R\s*(?:\^|\*\*)?\s*(?:\d{1,2}|[" + _NUM_CHARS + r"])(?![A-Za-z0-9])"
_R_TOKEN_RE = re.compile(_R_TOKEN_PATTERN)
_HEADER_RE = re.compile(
    r"\s*(" + _R_TOKEN_PATTERN + r")\s*(?:\(?[a-fA-F]\)?|group|substituent|substituents|entry|no\.?)?\s*"
)
_LEGACY_DUMMY_RE = re.compile(r"\[\s*(?:\*:\s*\d+|\d+\s*\*)\s*\]")


def _normalise_eq(text: Any) -> str:
    """Normalise OCR equality glyphs (e.g. Docling's '1⁄4' / '¼') to '='."""
    out = str(text if text is not None else "")
    for bad in ("1⁄4", "1/4", "¼", "＝", "\u00a0"):
        out = out.replace(bad, "=" if bad not in ("\u00a0",) else " ")
    return out


def _clean_value(text: Any) -> str:
    out = _normalise_eq(text).strip()
    out = re.sub(r"\s+", " ", out)
    return out.strip(" .;")


def _cell_text(value: Any) -> str:
    if isinstance(value, Mapping):
        return str(value.get("text") or "")
    return str(value if value is not None else "")


def _label_of_token(token: str) -> str:
    digits = re.sub(r"\D", "", token.translate(_SUP_TRANS))
    return "R" + digits


def _header_label(text: Any) -> str | None:
    """Return a canonical R label when *text* is an R-group column header."""
    raw = _normalise_eq(text).strip()
    if not raw:
        return None
    match = _R_TOKEN_RE.fullmatch(raw)
    if match:
        return _label_of_token(match.group(0))
    match = _HEADER_RE.fullmatch(raw)
    if match:
        return _label_of_token(match.group(1))
    return None


def _table_grid(table: Mapping[str, Any]) -> list[list[str]]:
    """Build a rectangular string grid from `grid` or fall back to `cells`."""
    grid = table.get("grid")
    if isinstance(grid, (list, tuple)) and grid and any(isinstance(r, (list, tuple)) for r in grid):
        rows = [[_cell_text(c) for c in (r or [])] for r in grid]
        width = max((len(r) for r in rows), default=0)
        return [r + [""] * (width - len(r)) for r in rows]
    cells = [c for c in (table.get("cells") or []) if isinstance(c, Mapping)]
    if not cells:
        return []
    num_rows = int(table.get("num_rows") or 0)
    num_cols = int(table.get("num_cols") or 0)
    for c in cells:
        r = int(c.get("row", 0) or 0) + max(1, int(c.get("row_span", 1) or 1))
        col = int(c.get("col", 0) or 0) + max(1, int(c.get("col_span", 1) or 1))
        num_rows = max(num_rows, r)
        num_cols = max(num_cols, col)
    grid = [["" for _ in range(num_cols)] for _ in range(num_rows)]
    for c in cells:
        r = int(c.get("row", 0) or 0)
        col = int(c.get("col", 0) or 0)
        rs = max(1, int(c.get("row_span", 1) or 1))
        cs = max(1, int(c.get("col_span", 1) or 1))
        text = _cell_text(c.get("text"))
        for rr in range(r, min(num_rows, r + rs)):
            for cc in range(col, min(num_cols, col + cs)):
                if not grid[rr][cc]:
                    grid[rr][cc] = text
    return grid


def _union_bboxes(boxes: Sequence[Sequence[float]]) -> list[float] | None:
    good = [b for b in boxes if isinstance(b, (list, tuple)) and len(b) == 4
            and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in b)]
    if not good:
        return None
    return [min(float(b[0]) for b in good), min(float(b[1]) for b in good),
            max(float(b[2]) for b in good), max(float(b[3]) for b in good)]


def _row_bboxes(table: Mapping[str, Any], row_index: int) -> tuple[list[float] | None, list[float] | None]:
    cells = [c for c in (table.get("cells") or [])
             if isinstance(c, Mapping) and int(c.get("row", -1) or 0) == row_index]
    norm = _union_bboxes([c.get("bbox_norm") for c in cells if c.get("bbox_norm") is not None])
    points = _union_bboxes([c.get("bbox_pdf_points") for c in cells if c.get("bbox_pdf_points") is not None])
    return norm, points


def _parse_inline_substituents(text: Any) -> dict[str, str]:
    """Parse inline definitions such as 'R1 = R2 = H, R3 = R4 = CH3'.

    Both equality chains and single 'R1 = OMe' / 'R1: OMe' forms are supported.
    Values are kept verbatim (only whitespace-normalised) -- no chemical
    interpretation happens here.
    """
    src = _normalise_eq(text)
    if not src or not _R_TOKEN_RE.search(src):
        return {}
    # A comma/semicolon/newline terminates a clause; 'and' is a common prose
    # separator between R assignments (e.g. 'R1 = H and R2 = CH3').
    src = re.sub(r"\s+and\s+(?=R\s*(?:\^|\*\*)?\s*(?:\d|[" + _NUM_CHARS + r"]))", "; ", src, flags=re.I)
    out: dict[str, str] = {}
    chain = re.compile(
        r"(?P<labels>(?:" + _R_TOKEN_PATTERN + r")(?:\s*[:=]\s*(?:" + _R_TOKEN_PATTERN + r"))*)"
        r"\s*[:=]\s*(?P<value>[^,;\n]+)"
    )
    for m in chain.finditer(src):
        labels = [_label_of_token(t.group(0)) for t in _R_TOKEN_RE.finditer(m.group("labels"))]
        value = _clean_value(m.group("value"))
        if not value:
            continue
        for label in labels:
            out.setdefault(label, value)
    return out


def _row_label_and_label(row: Sequence[str], col_labels: Mapping[int, str], headers: Sequence[str],
                         label_col: int | None) -> tuple[str, str]:
    """Return (label, row_label) for one grid row."""
    ncols = len(row)
    label = None
    row_label = ""
    for j in range(ncols):
        if j in col_labels:
            continue
        txt = row[j].strip()
        if not txt:
            continue
        m = re.match(r"^\s*([A-Za-z]{0,2}\d+[a-z]?)\s*[:.]", txt)
        if m and label is None:
            label = m.group(1)
            row_label = row_label or txt
        if _R_TOKEN_RE.search(_normalise_eq(txt)):
            row_label = row_label or txt
    if label is None and label_col is not None and label_col < ncols and row[label_col].strip():
        label = _clean_value(row[label_col])
    if not row_label and label_col is not None and label_col < ncols and row[label_col].strip():
        row_label = row[label_col].strip()
    if not row_label:
        row_label = next((row[j].strip() for j in range(ncols) if j not in col_labels and row[j].strip()), "")
    if label is None:
        label = row_label
    return str(label).strip(), str(row_label).strip()


def extract_substituent_table_rows(assets: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Extract substrate rows from Docling `tables[]` with R-group columns.

    A table qualifies only when at least one column header is an R label
    (`R1`, `R2`, `R3`, `R^1`, superscript variants, ...).  Tables without
    an R-group column (yields, NMR, HPLC, crystal data, ...) are ignored.

    For each data row the strict column values are combined with inline
    definitions found in the row label cell (`R1 = R2 = R3 = R4 = H`), which
    is how the real W217 substrate tables encode most R groups while `R5` is
    a true column.  OCR '1⁄4' / '¼' is normalised to '='.  Values are returned
    verbatim for downstream validation; no SMILES is invented here.

    Returns a list of dicts with (at least): `label`, `row_label`,
    `substituents`, `page`, `table_id`, `row_bbox_norm`,
    `row_bbox_pdf_points`, `source_text`, plus doc/page/caption provenance,
    `row_index`, `column_labels` and `warnings`.
    """
    if not isinstance(assets, Mapping):
        raise TypeError("assets must be a mapping with a 'tables' list")
    tables = assets.get("tables") or []
    if not isinstance(tables, (list, tuple)):
        raise TypeError("assets['tables'] must be a list")
    out: list[dict[str, Any]] = []
    doc_id = assets.get("doc_id")
    paper_id = assets.get("paper_id")
    for ti, table in enumerate(tables):
        if not isinstance(table, Mapping):
            continue
        grid = _table_grid(table)
        if not grid:
            continue
        ncols = max(len(r) for r in grid)
        header_rows = sorted({int(r) for r in (table.get("header_rows") or [])
                              if isinstance(r, (int, float)) and not isinstance(r, bool)})
        headers = [str(h if h is not None else "").strip() for h in (table.get("headers") or [])]
        if len(headers) < ncols:
            headers += [""] * (ncols - len(headers))
        if not any(headers):
            hr = header_rows or [0]
            derived = []
            for j in range(ncols):
                parts = [grid[r][j] for r in hr if r < len(grid) and j < len(grid[r]) and grid[r][j].strip()]
                derived.append(" ".join(dict.fromkeys(parts)))
            headers = derived
        col_labels: dict[int, str] = {}
        for j, header in enumerate(headers[:ncols]):
            lab = _header_label(header)
            if lab and lab not in col_labels.values():
                col_labels[j] = lab
        if not col_labels:
            continue  # no substituent column -> not a substrate table
        # Data starts after header rows; if header_rows is absent, skip a
        # first row that looks like the header (repeated column labels).
        if header_rows:
            start = max(header_rows) + 1
        else:
            first = grid[0]
            first_is_header = any(_header_label(c) for c in first)
            start = 1 if first_is_header else 0
            if not first_is_header and headers:
                same = sum(1 for a, b in zip(first, headers) if a.strip() and a.strip() == b.strip())
                if same >= 2:
                    start = 1
        label_col = None
        for j, header in enumerate(headers[:ncols]):
            if j in col_labels:
                continue
            if re.fullmatch(r"(entry|entry no\.?|no\.?|compound|compound no\.?|product|product no\.?|substrate|label|#|id)",
                            header.strip(), flags=re.I):
                label_col = j
                break
        table_id = str(table.get("table_id") or f"table-{ti + 1:03d}")
        page = table.get("page")
        page = int(page) if isinstance(page, (int, float)) and not isinstance(page, bool) else None
        for ri in range(start, len(grid)):
            row = list(grid[ri]) + [""] * (ncols - len(grid[ri]))
            if not any(c.strip() for c in row):
                continue
            # Skip a repeated header row embedded in the body.
            if all(row[c].strip() and _header_label(row[c]) == lab for c, lab in col_labels.items()):
                continue
            subs: dict[str, str] = {}
            warnings: list[str] = []
            for c, lab in col_labels.items():
                val = _clean_value(row[c])
                if val:
                    subs[lab] = val
                else:
                    warnings.append(f"empty_substituent_column:{lab}")
            inline: dict[str, str] = {}
            for j in range(ncols):
                if j in col_labels:
                    continue
                txt = row[j]
                inline.update(_parse_inline_substituents(txt))
            for lab, val in inline.items():
                val = _clean_value(val)
                if not val:
                    continue
                if lab in subs and subs[lab] and subs[lab] != val:
                    warnings.append(f"inline_column_conflict:{lab}:column={subs[lab]!r}:inline={val!r}")
                elif not subs.get(lab):
                    subs[lab] = val
            if not subs:
                continue
            label, row_label = _row_label_and_label(row, col_labels, headers, label_col)
            ordered = {k: subs[k] for k in sorted(subs, key=lambda s: (int(re.sub(r"\D", "", s) or 0), s))}
            norm, points = _row_bboxes(table, ri)
            out.append({
                "label": label,
                "row_label": row_label,
                "substituents": ordered,
                "page": page,
                "table_id": table_id,
                "row_index": ri,
                "row_bbox_norm": norm,
                "row_bbox_pdf_points": points,
                "table_bbox_norm": table.get("bbox_norm"),
                "table_bbox_pdf_points": table.get("bbox_pdf_points"),
                "source_text": " | ".join(c.strip() for c in row if c.strip()),
                "caption": table.get("caption") or "",
                "column_labels": list(col_labels.values()),
                "doc_id": doc_id,
                "paper_id": paper_id,
                "warnings": warnings,
            })
    return out


# ---------------------------------------------------------------------------
# Markush substitution (MolParser E-SMILES first, legacy mapped-dummy fallback)
# ---------------------------------------------------------------------------
def _canonicalise_product(smiles: str) -> tuple[str | None, bool, str | None]:
    """RDKit-parse, reject dummy atoms, canonicalise and roundtrip-check."""
    try:
        from rdkit import Chem
    except Exception as exc:  # pragma: no cover
        return None, False, f"rdkit_unavailable:{type(exc).__name__}"
    try:
        mol = Chem.MolFromSmiles(str(smiles))
    except Exception as exc:
        return None, False, f"rdkit_parse_error:{type(exc).__name__}"
    if mol is None:
        return None, False, "rdkit_parse_failed"
    if any(atom.GetAtomicNum() == 0 for atom in mol.GetAtoms()):
        return None, False, "unsubstituted_dummy_atom"
    try:
        canonical = Chem.MolToSmiles(mol, isomericSmiles=True)
        again = Chem.MolFromSmiles(canonical)
        if again is None:
            return None, False, "rdkit_roundtrip_parse_failed"
        if Chem.MolToSmiles(again, isomericSmiles=True) != canonical:
            return None, False, "rdkit_roundtrip_mismatch"
        return canonical, True, None
    except Exception as exc:
        return None, False, f"rdkit_roundtrip_error:{type(exc).__name__}"


def _is_legacy_template(smi: Any, definitions: Mapping[str, Any]) -> bool:
    if not isinstance(smi, str) or not smi.strip():
        return False
    if _LEGACY_DUMMY_RE.search(smi):
        return True
    # one unlabelled dummy is also a legacy assemble_core template
    return "*" in smi and any(k in definitions for k in ("R", "*", "r"))


def _canonicalise_many(raws: Sequence[str], warnings: list[str]) -> tuple[list[str], list[dict[str, Any]], bool]:
    products: list[str] = []
    invalid: list[dict[str, Any]] = []
    all_roundtrip = True
    for raw in raws:
        canon, ok, reason = _canonicalise_product(raw)
        if ok and canon:
            if canon not in products:
                products.append(canon)
        else:
            all_roundtrip = False
            invalid.append({"smiles": raw, "reason": reason})
            warnings.append(f"invalid_product:{reason}:{raw}")
    return products, invalid, all_roundtrip and bool(products)


def substitute_markush_object(obj: Mapping[str, Any], definitions: Mapping[str, Any], *,
                              max_outputs: int = MAX_MOLPARSER_OUTPUTS) -> dict[str, Any]:
    """Expand one MolParser result object into RDKit-validated product SMILES.

    Strategy:
      1. If `obj["esmi"]` is a non-empty E-SMILES, call
         `molparser.utils.substitute_markush(esmi, definitions, ...)`.
      2. If that path is unavailable/fails and `obj["smi"]` is a mapped-dummy
         template (`[*:1]c1ccccc1`), call `chemex.legacy.assemble_core`.
      3. Every product is RDKit-parsed, canonicalised, and parsed again
         (roundtrip).  Products that still carry `*` dummy atoms are rejected.

    Returns a dict:
        products          canonical product SMILES (unique, sorted)
        mapping_source    "molparser_esmi" | "legacy_assemble_core" | "none"
        valid             True only for exactly one unique RDKit-validated product
        warnings          list[str]
        rdkit_roundtrip   bool
        ambiguous         bool (multi-product / ambiguous binding)
        raw_products      pre-canonical outputs
        invalid_products  [{smiles, reason}]
        status            "ok" | "ambiguous" | "invalid" | "no_template"
    """
    if not isinstance(obj, Mapping):
        raise TypeError("obj must be a MolParser result mapping")
    if definitions is None:
        definitions = {}
    if not isinstance(definitions, Mapping):
        raise TypeError("definitions must be a mapping of R labels to substituent SMILES")
    warnings: list[str] = []
    raw_products: list[str] = []
    invalid_products: list[dict[str, Any]] = []
    mapping_source = "none"
    ambiguous = False
    rdkit_roundtrip = False
    products: list[str] = []

    esmi = obj.get("esmi")
    smi = obj.get("smi")
    esmi_attempted = False

    if isinstance(esmi, str) and esmi.strip():
        esmi_attempted = True
        if _molparser_substitute_markush is None:
            warnings.append("molparser_unavailable")
        else:
            try:
                out = _molparser_substitute_markush(str(esmi), dict(definitions), max_outputs=max_outputs)
                raws = [out] if isinstance(out, str) else [str(x) for x in (out or [])]
                raw_products = raws
                mapping_source = "molparser_esmi"
                products, invalid_products, rdkit_roundtrip = _canonicalise_many(raws, warnings)
                if len(products) > 1:
                    ambiguous = True
                    warnings.append("multiple_products_ambiguous")
                if not raws:
                    warnings.append("molparser_returned_no_products")
            except Exception as exc:
                warnings.append(f"molparser_substitute_failed:{type(exc).__name__}:{exc}")
                mapping_source = "molparser_esmi"
                products = []
                invalid_products = []

    # Fallback to legacy only if the E-SMILES path did not yield a canonical
    # product (or was not applicable at all) and a mapped-dummy template exists.
    if not products and _is_legacy_template(smi, definitions):
        if esmi_attempted and mapping_source != "none":
            warnings.append("esmi_path_failed_fallback_legacy")
        try:
            legacy = assemble_core(str(smi), dict(definitions))
        except Exception as exc:
            warnings.append(f"legacy_assemble_core_failed:{type(exc).__name__}:{exc}")
            legacy = None
        if isinstance(legacy, Mapping):
            mapping_source = "legacy_assemble_core"
            for problem in (legacy.get("problems") or []):
                warnings.append(f"legacy_problem:{problem}")
            if legacy.get("ambiguous"):
                ambiguous = True
                warnings.append("legacy_binding_ambiguous")
            candidates_raw: list[str] = []
            if legacy.get("valid") and legacy.get("canonical_smiles"):
                candidates_raw.append(str(legacy["canonical_smiles"]))
            elif legacy.get("product_smiles"):
                candidates_raw.append(str(legacy["product_smiles"]))
            if not candidates_raw:
                candidates_raw = [str(x) for x in (legacy.get("candidate_products") or [])]
                if candidates_raw:
                    ambiguous = True
                    warnings.append("legacy_candidate_products_only")
            raw_products = candidates_raw
            products, invalid_products, rdkit_roundtrip = _canonicalise_many(candidates_raw, warnings)
            if len(products) > 1:
                ambiguous = True
                warnings.append("multiple_products_ambiguous")
            if legacy.get("valid") is not True:
                # legacy's own valid flag already requires roundtrip consistency
                if products and not ambiguous:
                    warnings.append(f"legacy_not_valid:{legacy.get('status')}")

    products = sorted(set(products))
    valid = bool(len(products) == 1 and rdkit_roundtrip and not ambiguous)
    if len(products) > 1:
        ambiguous = True
    if valid:
        status = "ok"
    elif ambiguous and products:
        status = "ambiguous"
    elif not products:
        status = "no_template" if mapping_source == "none" else "invalid"
    else:
        status = "invalid"
    return {
        "products": products,
        "mapping_source": mapping_source,
        "valid": valid,
        "warnings": warnings,
        "rdkit_roundtrip": bool(rdkit_roundtrip),
        "ambiguous": bool(ambiguous),
        "raw_products": raw_products,
        "invalid_products": invalid_products,
        "status": status,
    }


# ---------------------------------------------------------------------------
# Candidate assembly + validation
# ---------------------------------------------------------------------------
def _jsonable(value: Any) -> Any:
    """Recursively coerce to JSON-safe primitives (no numpy / Path / NaN)."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if value != value or value in (float("inf"), float("-inf")):
            return str(value)
        return value
    if isinstance(value, Mapping):
        return {str(k): _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "item"):
        try:
            return _jsonable(value.item())
        except Exception:
            pass
    if hasattr(value, "to_dict"):
        try:
            return _jsonable(value.to_dict())
        except Exception:
            pass
    return str(value)


def _canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _base_confidence(confidence: Any, obj: Mapping[str, Any]) -> float:
    base = confidence if confidence is not None else obj.get("confidence")
    try:
        val = float(base)
    except (TypeError, ValueError):
        val = 0.5
    if val != val:
        val = 0.5
    return max(0.0, min(1.0, val))


def _hrms_brief(result: Mapping[str, Any] | None) -> dict[str, Any] | None:
    if result is None:
        return None
    keys = ("status", "status_reason", "ion_type", "expected_formula", "neutral_formula",
            "expected_mz", "calcd", "found", "delta_da", "delta_ppm", "within_tolerance",
            "flags", "raw_text", "n_hrms_records", "n_low_res_records")
    brief = {k: result.get(k) for k in keys}
    brief["page"] = result.get("page")
    brief["bbox"] = result.get("bbox")
    brief["evidence"] = result.get("evidence")
    return _jsonable(brief)


def assemble_and_validate(
    obj: Mapping[str, Any],
    definitions: Mapping[str, Any],
    *,
    expected_mz_text: str | None = None,
    hrms_records: Any = None,
    reaction_id: str | None = None,
    paper_id: str | None = None,
    doc_id: str | None = None,
    page: int | None = None,
    bbox_norm: Any = None,
    bbox_points: Any = None,
    crop_path: str | None = None,
    provider: str = "molparser",
    model_version: str | None = None,
    input_sha256: str | None = None,
    confidence: float | None = None,
    reaction_smiles: str | None = None,
    tolerance_da: float = DEFAULT_TOLERANCE_DA,
    tolerance_ppm: float = DEFAULT_TOLERANCE_PPM,
    tolerance_mode: str = DEFAULT_TOLERANCE_MODE,
    substituent_row: Mapping[str, Any] | None = None,
    extra_warnings: Sequence[str] = (),
) -> dict[str, Any]:
    """Assemble one Markush object and return a structure-candidate record.

    The returned mapping is directly usable with
    `chemex.candidates.seed_from_objects` (the helper
    :func:`build_markush_candidates` does that persistence).  It contains
    `reaction_smiles` (canonical product SMILES for a single validated
    product), `mapping` / `mapping_json`, `hrms_status`, `status`,
    `warnings`, `confidence`, `objects`, and `valid`.

    Lifecycle rules:
      * single RDKit-valid product + HRMS_MATCH / MS_MISSING /
        LOW_RES_MS_ONLY -> `status="candidate"`, `valid=True`.
        MS_MISSING is explicit and produces a warning; it is never a match.
      * HRMS_MISMATCH -> `status="needs_review"`, `valid=False`.
      * multiple products / ambiguous binding -> `status="needs_review"`,
        `valid=False`; products are still returned in `substitution`.
      * invalid structure -> `status="rejected"`, `valid=False`.

    If neither `hrms_records` nor `expected_mz_text` is supplied, no HRMS
    verification is performed and `hrms_status="MS_MISSING"` is reported with
    an `hrms_missing` warning.  When the structure is invalid no HRMS check is
    attempted (`hrms_status="NOT_EVALUATED"`).
    """
    if not isinstance(obj, Mapping):
        raise TypeError("obj must be a MolParser result mapping")
    row = substituent_row if isinstance(substituent_row, Mapping) else None
    if row is not None:
        if page is None:
            page = row.get("page")
        if bbox_norm is None:
            bbox_norm = row.get("row_bbox_norm")
        if bbox_points is None:
            bbox_points = row.get("row_bbox_pdf_points")
        if doc_id is None:
            doc_id = row.get("doc_id")
        if paper_id is None:
            paper_id = row.get("paper_id")
    page = int(page) if isinstance(page, (int, float)) and not isinstance(page, bool) else None

    warnings: list[str] = [str(w) for w in (extra_warnings or [])]
    subst = substitute_markush_object(obj, definitions)
    warnings.extend(str(w) for w in subst.get("warnings") or [])
    structure_valid = bool(subst.get("valid")) and len(subst.get("products") or []) == 1
    product = subst["products"][0] if structure_valid else None
    ambiguous = bool(subst.get("ambiguous"))

    hrms_result: dict[str, Any] | None = None
    hrms_status: str
    if not structure_valid:
        hrms_status = HRMS_NOT_EVALUATED
        warnings.append("hrms_not_evaluated_no_valid_structure")
    elif hrms_records is not None or expected_mz_text is not None:
        source = hrms_records if hrms_records is not None else expected_mz_text
        try:
            hrms_result = verify_hrms(product, source, tolerance_da=tolerance_da,
                                      tolerance_ppm=tolerance_ppm, tolerance_mode=tolerance_mode,
                                      page=page, bbox=bbox_points)
            hrms_status = str(hrms_result.get("status") or STATUS_MS_MISSING)
        except Exception as exc:
            hrms_status = HRMS_NOT_EVALUATED
            warnings.append(f"hrms_verification_failed:{type(exc).__name__}:{exc}")
    else:
        hrms_status = STATUS_MS_MISSING
        warnings.append("hrms_missing")

    if hrms_status == STATUS_MS_MISSING and hrms_result is not None:
        warnings.append("hrms_no_ms_evidence_in_supplied_text")
    if hrms_status == STATUS_LOW_RES_MS_ONLY:
        warnings.append("low_res_ms_only_not_hrms_match")
    if hrms_status == STATUS_HRMS_MISMATCH:
        warnings.append("hrms_mismatch")

    if not structure_valid:
        status = "needs_review" if (ambiguous and subst.get("products")) else "rejected"
        valid = False
    elif hrms_status == STATUS_HRMS_MISMATCH:
        status, valid = "needs_review", False
    elif hrms_status in (STATUS_HRMS_MATCH, STATUS_MS_MISSING, STATUS_LOW_RES_MS_ONLY):
        status, valid = "candidate", True
    else:
        status, valid = "needs_review", False

    base = _base_confidence(confidence, obj)
    if not structure_valid:
        conf = round(base * (0.25 if ambiguous and subst.get("products") else 0.0), 4)
    elif hrms_status == STATUS_HRMS_MATCH:
        conf = round(min(1.0, base + (1.0 - base) * 0.5), 4)
    elif hrms_status == STATUS_MS_MISSING:
        conf = round(base * 0.8, 4)
    elif hrms_status == STATUS_LOW_RES_MS_ONLY:
        conf = round(base * 0.85, 4)
    elif hrms_status == STATUS_HRMS_MISMATCH:
        conf = round(base * 0.2, 4)
    else:
        conf = round(base * 0.5, 4)

    reaction_smiles_out = None
    if status == "candidate" and product is not None:
        reaction_smiles_out = str(reaction_smiles) if reaction_smiles else product

    mapping: dict[str, Any] = {
        "mapping_source": subst.get("mapping_source"),
        "definitions": _jsonable(dict(definitions or {})),
        "products": list(subst.get("products") or []),
        "ambiguous": ambiguous,
        "rdkit_roundtrip": bool(subst.get("rdkit_roundtrip")),
        "substitution_status": subst.get("status"),
        "substitution_valid": bool(subst.get("valid")),
        "hrms_status": hrms_status,
        "hrms": _hrms_brief(hrms_result),
        "object_smiles": obj.get("smi"),
        "object_esmi": obj.get("esmi"),
    }
    if row is not None:
        mapping["substituent_row"] = _jsonable({
            "label": row.get("label"),
            "row_label": row.get("row_label"),
            "table_id": row.get("table_id"),
            "page": row.get("page"),
            "source_text": row.get("source_text"),
            "row_bbox_norm": row.get("row_bbox_norm"),
            "row_bbox_pdf_points": row.get("row_bbox_pdf_points"),
        })

    objects_jsonable = [_jsonable(dict(obj))]
    record: dict[str, Any] = {
        "reaction_id": reaction_id,
        "paper_id": paper_id,
        "doc_id": doc_id,
        "page": page,
        "bbox_norm": _jsonable(bbox_norm),
        "bbox_points": _jsonable(bbox_points),
        "crop_path": crop_path,
        "provider": provider,
        "model_version": model_version if model_version is not None else obj.get("model_version"),
        "input_sha256": input_sha256 if input_sha256 is not None else obj.get("input_sha256"),
        "objects": objects_jsonable,
        "reaction_smiles": reaction_smiles_out,
        "product_smiles": product,
        "mapping": mapping,
        "mapping_json": _canonical_json(mapping),
        "hrms_status": hrms_status,
        "confidence": conf,
        "status": status,
        "warnings": warnings,
        "warnings_json": _canonical_json(warnings),
        "valid": valid,
        "structure_valid": structure_valid,
        "substitution": subst,
        "hrms": _jsonable(hrms_result) if hrms_result is not None else None,
    }
    return record


def _normalise_objects(objects: Any) -> list[dict[str, Any]]:
    if isinstance(objects, Mapping):
        return [dict(objects)]
    if not isinstance(objects, (list, tuple)):
        raise TypeError("objects must be a MolParser result mapping or a list of them")
    out = []
    for i, obj in enumerate(objects):
        if not isinstance(obj, Mapping):
            raise TypeError(f"objects[{i}] must be a MolParser result mapping")
        out.append(dict(obj))
    if not out:
        raise ValueError("objects must not be empty")
    return out


def build_markush_candidates(
    conn: sqlite3.Connection,
    reaction_id: str,
    objects: Any,
    *,
    definitions: Mapping[str, Any] | None = None,
    substituent_rows: Sequence[Mapping[str, Any]] | None = None,
    expected_mz_text: str | None = None,
    hrms_records: Any = None,
    provider: str = "molparser",
    model_version: str | None = None,
    paper_id: str | None = None,
    doc_id: str | None = None,
    page: int | None = None,
    bbox_norm: Any = None,
    bbox_points: Any = None,
    crop_path: str | None = None,
    input_sha256: str | None = None,
    confidence: float | None = None,
    tolerance_da: float = DEFAULT_TOLERANCE_DA,
    tolerance_ppm: float = DEFAULT_TOLERANCE_PPM,
    tolerance_mode: str = DEFAULT_TOLERANCE_MODE,
    extra_warnings: Sequence[str] = (),
    commit: bool = True,
) -> dict[str, Any]:
    """Batch entry: expand Markush objects, validate, and persist candidates.

    For each definition set (a row's `substituents` when `substituent_rows` is
    supplied, optionally merged over `definitions`; otherwise `definitions`
    itself) and each MolParser object, call :func:`assemble_and_validate`.
    Only records with `valid is True` and `status == "candidate"` are written,
    via `chemex.candidates.seed_from_objects` with `status="candidate"`.
    Nothing else (reactions/reviews/evidence) is ever touched.

    Returns `{"reaction_id", "written", "candidate_ids", "skipped",
    "records", "attempted", "n_written", "n_skipped", "counts"}`.
    Candidate ids are deterministic; rerunning the same inputs is idempotent.
    """
    if not isinstance(reaction_id, str) or not reaction_id.strip():
        raise ValueError("reaction_id is required")
    reaction_id = reaction_id.strip()
    objs = _normalise_objects(objects)
    if substituent_rows is not None:
        rows = [dict(r) for r in substituent_rows if isinstance(r, Mapping)]
        if not rows:
            raise ValueError("substituent_rows was supplied but contains no rows")
        plan: list[tuple[dict[str, Any], Mapping[str, Any] | None]] = []
        for row in rows:
            subs = row.get("substituents")
            if not isinstance(subs, Mapping) or not subs:
                continue
            merged = {**(definitions or {}), **subs}
            plan.append((dict(merged), row))
        if not plan:
            raise ValueError("substituent_rows contains no non-empty 'substituents' mappings")
    else:
        if not isinstance(definitions, Mapping) or not definitions:
            raise ValueError("definitions or substituent_rows with substituents is required")
        plan = [(dict(definitions), None)]

    records: list[dict[str, Any]] = []
    written: list[str] = []
    skipped: list[dict[str, Any]] = []
    for defs, row in plan:
        for obj in objs:
            rec = assemble_and_validate(
                obj, defs,
                expected_mz_text=expected_mz_text, hrms_records=hrms_records,
                reaction_id=reaction_id, paper_id=paper_id, doc_id=doc_id,
                page=page, bbox_norm=bbox_norm, bbox_points=bbox_points,
                crop_path=crop_path, provider=provider, model_version=model_version,
                input_sha256=input_sha256, confidence=confidence,
                tolerance_da=tolerance_da, tolerance_ppm=tolerance_ppm,
                tolerance_mode=tolerance_mode, substituent_row=row,
                extra_warnings=extra_warnings,
            )
            if rec.get("valid") is True and rec.get("status") == "candidate" and rec.get("reaction_smiles"):
                candidate_id = _candidates.seed_from_objects(
                    conn,
                    reaction_id=reaction_id,
                    objects=rec["objects"],
                    provider=provider,
                    model_version=rec.get("model_version"),
                    paper_id=rec.get("paper_id"),
                    doc_id=rec.get("doc_id"),
                    page=rec.get("page"),
                    bbox_norm=rec.get("bbox_norm"),
                    bbox_points=rec.get("bbox_points"),
                    crop_path=rec.get("crop_path"),
                    input_sha256=rec.get("input_sha256"),
                    reaction_smiles=rec["reaction_smiles"],
                    mapping=rec.get("mapping"),
                    hrms_status=rec.get("hrms_status"),
                    confidence=rec.get("confidence"),
                    warnings=rec.get("warnings") or [],
                    status="candidate",
                )
                rec["candidate_id"] = candidate_id
                written.append(candidate_id)
            else:
                skipped.append({
                    "reaction_id": reaction_id,
                    "label": row.get("label") if row else None,
                    "status": rec.get("status"),
                    "valid": rec.get("valid"),
                    "warnings": rec.get("warnings") or [],
                })
            records.append(rec)
    if commit:
        conn.commit()
    counts = {"attempted": len(records), "written": len(written), "skipped": len(skipped)}
    return {
        "reaction_id": reaction_id,
        "written": written,
        "candidate_ids": list(written),
        "skipped": skipped,
        "records": records,
        "attempted": len(records),
        "n_written": len(written),
        "n_skipped": len(skipped),
        "counts": counts,
    }
