"""Navigator contract and the deterministic fake for P0/P1.

No real VLM is called in P0/P1.  `FakeNavigator` always answers
`UNAVAILABLE`; the pilot therefore exercises the explicit blocked branch.
A future real provider must return evidence-grounded proposals and pass the
L1 (text quote) and L2 (image-crop) validators below.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from collections.abc import Mapping
import hashlib
import json
import re

from .. import cache, table_conditions as tc
from ..conditions import parse_conditions
from . import anchors


@dataclass
class L1Validation:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    level: str = "L1_TEXT"

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "level": self.level, "reasons": self.reasons, "checks": self.checks}


@dataclass
class L2Validation:
    ok: bool
    reasons: list[str] = field(default_factory=list)
    checks: list[dict[str, Any]] = field(default_factory=list)
    level: str = "L2_IMAGE_CROP"

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "level": self.level, "reasons": self.reasons, "checks": self.checks}


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def validate_l1_text_proposal(proposal: dict[str, Any], page_text: str | dict[str, str] | list[dict[str, Any]]) -> L1Validation:
    """Validate a text-only navigator proposal against source text.

    A proposal must name its document/page and include a quote that actually
    occurs in that page's text.  Optional labels must be normalisable and the
    proposal must not include disallowed chemistry fields (SMILES/formula).
    This is the L1 contract for Inventory / SI-locate proposals.
    """
    reasons: list[str] = []
    checks: list[dict[str, Any]] = []
    if not isinstance(proposal, dict):
        return L1Validation(False, ["proposal_not_object"])
    if not proposal.get("doc_id") or proposal.get("page") is None:
        reasons.append("missing_doc_or_page")
    quote = proposal.get("quote")
    if not quote or not _norm(quote):
        reasons.append("missing_quote")
    # page_text may be plain text or a {doc:page -> text} mapping.
    hay = ""
    if isinstance(page_text, dict):
        key = f"{proposal.get('doc_id')}:{proposal.get('page')}"
        hay = str(page_text.get(key) or page_text.get(str(proposal.get("page"))) or "")
    elif isinstance(page_text, list):
        hay = "\n".join(str(b.get("text") or b.get("page_text") or "") for b in page_text
                         if isinstance(b, dict) and (b.get("page") in (None, proposal.get("page"))))
    else:
        hay = str(page_text or "")
    found = bool(_norm(quote) and _norm(quote) in _norm(hay))
    checks.append({"check": "quote_in_page_text", "ok": found})
    if quote and not found:
        reasons.append("quote_not_found_in_source_text")
    for banned in ("smiles", "reaction_smiles", "molecular_formula", "formula"):
        if proposal.get(banned) not in (None, "", []):
            reasons.append(f"disallowed_chemistry_field:{banned}")
    return L1Validation(not reasons, reasons, checks)


def validate_l2_crop_proposal(proposal: dict[str, Any], *, allowed_root: str | Path | None = None) -> L2Validation:
    """Validate an image-crop proposal (file exists, decodable, bbox in range).

    Used by a future read_table response.  At L2 the model may only return raw
    cell text and numeric bboxes; it may not return SMILES or a final formula.
    """
    reasons: list[str] = []
    checks: list[dict[str, Any]] = []
    if not isinstance(proposal, dict):
        return L2Validation(False, ["proposal_not_object"])
    crop = proposal.get("crop_path")
    if not crop:
        reasons.append("missing_crop_path")
    else:
        p = Path(str(crop))
        if allowed_root is not None:
            try:
                if not p.resolve().is_relative_to(Path(allowed_root).resolve()):
                    reasons.append("crop_outside_allowed_root")
            except Exception:
                reasons.append("crop_path_unresolvable")
        if not p.is_file():
            reasons.append("crop_file_missing")
        else:
            try:
                from PIL import Image
                with Image.open(p) as im:
                    w, h = im.size
                    im.verify()
                checks.append({"check": "image_decodable", "ok": True, "size": [w, h]})
            except Exception as exc:
                reasons.append(f"image_not_decodable:{type(exc).__name__}")
    rows = proposal.get("rows") or []
    for i, row in enumerate(rows):
        for key in ("bbox_norm", "cell_bbox_norm"):
            b = row.get(key) if isinstance(row, dict) else None
            if b is None:
                continue
            if not (isinstance(b, (list, tuple)) and len(b) == 4 and all(isinstance(x, (int, float)) for x in b)
                    and 0.0 <= float(b[0]) <= 1.0 and 0.0 <= float(b[1]) <= 1.0
                    and 0.0 <= float(b[2]) <= 1.0 and 0.0 <= float(b[3]) <= 1.0
                    and float(b[2]) >= float(b[0]) and float(b[3]) >= float(b[1])):
                reasons.append(f"row_{i}_bbox_out_of_range")
    for banned in ("smiles", "reaction_smiles", "molecular_formula", "formula"):
        if proposal.get(banned) not in (None, "", []):
            reasons.append(f"disallowed_chemistry_field:{banned}")
    return L2Validation(not reasons, reasons, checks)


@runtime_checkable
class Navigator(Protocol):
    """Provider contract for navigation/table reading (never a chemistry oracle)."""

    def inventory_proposal(self, page_bundles: list[dict[str, Any]]) -> dict[str, Any]: ...
    def read_table(self, crop_path: str, caption: str, expected_labels: list[str]) -> dict[str, Any]: ...
    def locate_si_section(self, assets: list[dict[str, Any]], label: str) -> dict[str, Any]: ...


class FakeNavigator:
    """No-network placeholder: always reports explicit VLM_UNAVAILABLE."""

    provider = "fake"
    available = False

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def _unavailable(self, method: str, **kwargs: Any) -> dict[str, Any]:
        self.requests.append({"method": method, "kwargs": kwargs})
        return {"status": "UNAVAILABLE", "reason": "VLM_UNAVAILABLE", "provider": "fake",
                "proposal": None, "navigator": "FakeNavigator",
                "validation": {"l1": {"ok": False, "reasons": ["navigator_unavailable"]},
                               "l2": {"ok": False, "reasons": ["navigator_unavailable"]}}}

    def inventory_proposal(self, page_bundles: list[dict[str, Any]]) -> dict[str, Any]:
        return self._unavailable("inventory_proposal", bundles=len(page_bundles))

    def read_table(self, crop_path: str, caption: str, expected_labels: list[str]) -> dict[str, Any]:
        return self._unavailable("read_table", crop_path=str(crop_path), caption=caption[:200],
                                 expected_labels=list(expected_labels))

    def locate_si_section(self, assets: list[dict[str, Any]], label: str) -> dict[str, Any]:
        return self._unavailable("locate_si_section", documents=len(assets), label=label)



# ---------------------------------------------------------------------------
# P2 DSH Skill table-task/result contract (file based; no VLM client)
# ---------------------------------------------------------------------------
BANNED_RESULT_FIELDS = {
    "smiles", "reaction_smiles", "esmi", "esmiles", "inchi", "inchikey", "formula",
    "molecular_formula", "hrms", "exact_mass", "mz", "mol", "molecule", "structure",
}
TASK_SCHEMA = "chemex.vlm-table-task.v1"
INTAKE_SCHEMA = "chemex.dsh-skill-intake.v1"
_RESULT_SCHEMA = "chemex.vlm-table-result.v1"


def _norm_caption(text: Any) -> str:
    return " ".join(str(text or "").split())


def strip_banned_fields(value: Any) -> tuple[Any, list[str]]:
    """Deep-copy value without chemistry-answer fields; record dotted paths."""
    removed: list[str] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, Mapping):
            out: dict[str, Any] = {}
            for key, val in node.items():
                key_s = str(key)
                child = f"{path}.{key_s}" if path else key_s
                if key_s.strip().casefold() in BANNED_RESULT_FIELDS:
                    removed.append(child)
                else:
                    out[key] = walk(val, child)
            return out
        if isinstance(node, (list, tuple)):
            return [walk(v, f"{path}[{i}]") for i, v in enumerate(node)]
        return node

    return walk(value, ""), removed


_strip_banned_fields = strip_banned_fields


def compute_task_id(*, pdf_sha256: Any, doc_id: Any, table_id: Any, page: Any,
                    bbox_pdf_points: Any, caption: Any) -> str:
    """16-hex id from PDF identity + table metadata only (crop-bytes independent)."""
    try:
        page_i = int(page) if page is not None and page != "" else None
    except (TypeError, ValueError):
        page_i = None
    bbox: list[float] = []
    for x in bbox_pdf_points or []:
        try:
            bbox.append(round(float(x), 3))
        except (TypeError, ValueError):
            continue
    body = {"schema": TASK_SCHEMA, "pdf_sha256": pdf_sha256, "doc_id": doc_id,
            "table_id": table_id, "page": page_i, "bbox_pdf_points": bbox,
            "caption": _norm_caption(caption)}
    raw = json.dumps(body, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _find_asset_table(asset: Mapping[str, Any] | None, table_id: Any) -> Any:
    return next((t for t in ((asset or {}).get("tables") or [])
                 if isinstance(t, Mapping) and str(t.get("table_id") or "") == str(table_id or "")), None)


def _bbox_points(exp: Any, table: Any) -> list[float]:
    cands = [getattr(exp, "bbox_pdf_points", None)]
    cands += [getattr(ev, "bbox_pdf_points", None) for ev in (getattr(exp, "evidence", None) or [])]
    if table is not None:
        cands.append(table.get("bbox_pdf_points"))
    for raw in cands:
        if raw:
            try:
                return [float(x) for x in raw]
            except (TypeError, ValueError):
                continue
    return []


def _pdf_identity(asset: Mapping[str, Any] | None, ledger: Any, doc_id: str) -> tuple[str, str | None]:
    pdf = str((asset or {}).get("_pdf_path") or (asset or {}).get("source_pdf") or "")
    sha = (asset or {}).get("pdf_sha256")
    if not sha:
        for d in (getattr(ledger, "documents", None) or []):
            if isinstance(d, Mapping) and str(d.get("doc_id") or "") == doc_id:
                pdf = pdf or str(d.get("source_pdf") or "")
                sha = d.get("pdf_sha256")
                break
    if not sha and pdf:
        try:
            p = Path(pdf)
            sha = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None
        except OSError:
            sha = None
    return pdf, str(sha) if sha else None


def _caption_footnote_markers(caption: Any, headers: Any) -> list[str]:
    """Trailing single-letter footnote markers on caption/header text."""
    out: list[str] = []
    for value in [caption] + list(headers or []):
        m = re.search(r"(?:^|\s)([a-z])\s*(?:\[[^\]]*\])?\s*$", str(value or "").strip())
        if m and m.group(1) not in out:
            out.append(m.group(1))
    return out


def _crop_bbox_with_footnotes(pdf_path: str, page: Any, bbox: list[float], markers: list[str]) -> list[float]:
    """Extend a table crop over adjacent footnote blocks only (+80 pt max).

    W2023 Table 1/2 footnotes (a, b) sit just below Docling's table bbox; a
    crop-only DSH Skill cannot transcribe them otherwise. Blocks must start
    with a caption/header marker and overlap the table horizontally; body
    prose is never pulled in.
    """
    if not markers or not pdf_path or len(bbox) != 4:
        return list(bbox)
    try:
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        try:
            pg = doc[int(page) - 1]
            limit = min(float(pg.rect.height), float(bbox[3]) + 80.0)
            blocks = sorted(pg.get_text("blocks"), key=lambda b: float(b[1]))
        finally:
            doc.close()
    except Exception:
        return list(bbox)
    bottom = float(bbox[3]); found = False
    for block in blocks:
        try:
            x0, y0, x1, y1 = (float(v) for v in block[:4])
        except Exception:
            continue
        text = " ".join(str(block[4] if len(block) > 4 else "").split())
        if y0 < bottom - 1.0 or y0 > limit or x1 < float(bbox[0]) - 6 or x0 > float(bbox[2]) + 6:
            continue
        m = re.match(r"^([a-z])\s+", text)
        if m and m.group(1) in markers:
            bottom = max(bottom, min(limit, y1 + 2.0)); found = True
        elif found and y0 > bottom + 1.0:
            break
    return [float(bbox[0]), float(bbox[1]), float(bbox[2]), round(bottom, 3)] if bottom > float(bbox[3]) else list(bbox)


def build_pending_vlm_tasks(ledger: Any, assets: Any, out_dir: Any) -> list[dict[str, Any]]:
    """Create one crop + task dict per unresolved scope/optimization table."""
    out_root = Path(out_dir).resolve()
    paper_id = str(getattr(ledger, "paper_id", "") or "")
    asset_by_doc = {str(a.get("doc_id") or ""): a for a in (assets or []) if isinstance(a, Mapping)}
    tasks: list[dict[str, Any]] = []
    for exp in (getattr(ledger, "table_expectations", None) or []):
        if str(getattr(exp, "read_status", "") or "") != "PRESENT_NO_CELLS":
            continue
        if str(getattr(exp, "intent", "") or "") not in {"SCOPE_TABLE", "OPTIMIZATION_TABLE"}:
            continue
        doc_id = str(getattr(exp, "doc_id", "") or ""); table_id = str(getattr(exp, "table_id", "") or "")
        asset = asset_by_doc.get(doc_id); table = _find_asset_table(asset, table_id)
        page = getattr(exp, "page", None)
        if page is None and isinstance(table, Mapping):
            page = table.get("page")
        bbox = _bbox_points(exp, table); caption = _norm_caption(getattr(exp, "caption", ""))
        pdf_path, pdf_sha = _pdf_identity(asset, ledger, doc_id)
        task_id = compute_task_id(pdf_sha256=pdf_sha, doc_id=doc_id, table_id=table_id,
                                  page=page, bbox_pdf_points=bbox, caption=caption)
        headers = table.get("headers") if isinstance(table, Mapping) else []
        markers = _caption_footnote_markers(caption, headers)
        crop_bbox = _crop_bbox_with_footnotes(pdf_path, page, bbox, markers) if len(bbox) == 4 else bbox
        sig = hashlib.sha256(",".join(f"{float(x):.3f}" for x in crop_bbox).encode()).hexdigest()[:8]
        crop_path = (out_root / "table_crops" / paper_id / f"{doc_id}__{table_id}__{sig}.png").resolve()
        task: dict[str, Any] = {
            "schema": TASK_SCHEMA, "task_id": task_id, "paper_id": paper_id, "doc_id": doc_id,
            "table_id": table_id,
            "expectation_id": str(getattr(exp, "expectation_id", "") or f"{doc_id}:{table_id}"),
            "page": int(page) if page is not None else None,
            "bbox_pdf_points": [round(float(x), 3) for x in bbox],
            "crop_bbox_pdf_points": [round(float(x), 3) for x in crop_bbox],
            "footnote_markers_in_scope": markers,
            "crop_path": str(crop_path), "crop_sha256": None, "crop_size": None,
            "caption": caption, "expected_labels": list(getattr(exp, "labels", None) or []),
        }
        try:
            if page is None or len(bbox) != 4:
                raise ValueError(f"missing page or 4-point bbox (page={page}, bbox={bbox})")
            if not pdf_path:
                raise FileNotFoundError("missing _pdf_path/source_pdf")
            cache.crop_region(pdf_path, int(page), crop_bbox, crop_path, padding=4.0, zoom=3.0)
            from PIL import Image
            with Image.open(crop_path) as im:
                task["crop_size"] = [int(im.size[0]), int(im.size[1])]
            task["crop_sha256"] = hashlib.sha256(Path(crop_path).read_bytes()).hexdigest()
        except Exception as exc:
            task["crop_error"] = f"{type(exc).__name__}: {exc}"
        tasks.append(task)
    return tasks


def _fail(reason: str, *, status: str = "UNAVAILABLE", warnings: list[str] | None = None,
          removed: list[str] | None = None) -> dict[str, Any]:
    return {"ok": False, "status": status, "reason": reason, "rows": [], "footnotes": {}, "headers": [],
            "validation": {"warnings": list(warnings or []), "disallowed_fields_removed": list(removed or []),
                           "footnote_scopes": {"header": [], "row": {}}, "task_id_verified": reason != "TASK_ID_MISMATCH"}}


def validate_skill_result(payload: Any, *, task: Any, expected_labels: Any) -> dict[str, Any]:
    """Validate one DSH Skill JSON object against its deterministic task.

    Chemistry-answer fields are stripped recursively before parsing; labels are
    accepted only from expected_labels; yield/conditions are parsed by existing
    deterministic helpers. Footnote scope: caption/header markers are defaults
    for every row; row-marked footnotes are later overrides (see ledger/diffusion).
    """
    task = task if isinstance(task, Mapping) else {}
    tid = task.get("task_id")
    if not isinstance(payload, Mapping) or not isinstance(tid, str) or not tid or payload.get("task_id") != tid:
        return _fail("TASK_ID_MISMATCH")
    cleaned, removed = strip_banned_fields(payload)
    warnings = [f"disallowed_field_removed:{p}" for p in removed]
    abstain = cleaned.get("abstain")
    if not isinstance(abstain, bool):
        return _fail("INVALID_ABSTAIN", warnings=warnings + ["abstain_missing_or_not_bool"], removed=removed)
    if abstain:
        return _fail("SKILL_ABSTAINED", status="ABSTAINED", warnings=warnings, removed=removed)
    raw_rows = cleaned.get("rows")
    if not isinstance(raw_rows, list) or not raw_rows:
        return _fail("EMPTY_TABLE", warnings=warnings + ["rows_not_list_or_empty"], removed=removed)
    if len(raw_rows) > 200:
        warnings.append(f"rows_truncated:{len(raw_rows)}->200"); raw_rows = raw_rows[:200]

    footnotes: dict[str, str] = {}
    raw_foot = cleaned.get("footnotes")
    if isinstance(raw_foot, Mapping):
        for k, v in list(raw_foot.items())[:32]:
            marker = str(k).strip()
            if marker and isinstance(v, str) and v.strip():
                text = v.strip()
                if len(text) > 4000:
                    text = text[:4000]; warnings.append(f"footnote_text_truncated:{marker}")
                footnotes[marker] = text
    elif raw_foot is not None:
        warnings.append("footnotes_not_mapping")
    headers: list[str] = [str(x).strip() for x in (cleaned.get("headers") or []) if isinstance(x, str) and str(x).strip()][:100] if isinstance(cleaned.get("headers"), list) else []

    expected = expected_labels if expected_labels is not None else task.get("expected_labels", [])
    if isinstance(expected, str):
        expected = [expected]
    expected_norm = {lab for x in (expected or []) if (lab := anchors.normalize_label(x))}

    rows: list[dict[str, Any]] = []; seen: set[str] = set()
    for i, raw in enumerate(raw_rows):
        if not isinstance(raw, Mapping):
            return _fail("INVALID_ENTRY", warnings=warnings + [f"row_not_object:{i}"], removed=removed)
        raw_entry = raw.get("entry")
        if not isinstance(raw_entry, (str, int, float)) or isinstance(raw_entry, bool):
            return _fail("INVALID_ENTRY", warnings=warnings + [f"invalid_entry:{i}"], removed=removed)
        entry = str(raw_entry).strip()
        if not entry or len(entry) > 16:
            return _fail("INVALID_ENTRY", warnings=warnings + [f"invalid_entry:{i}"], removed=removed)
        if entry in seen:
            return _fail("DUPLICATE_ENTRY", warnings=warnings + [f"duplicate_entry:{entry}"], removed=removed)
        seen.add(entry)
        labels: list[str] = []
        raw_labels = raw.get("labels") if isinstance(raw.get("labels"), list) else []
        for x in raw_labels:
            lab = anchors.normalize_label(x)
            if lab is None or lab not in expected_norm:
                warnings.append(f"UNEXPECTED_LABEL_REJECTED:{entry}:{x}")
            elif lab not in labels:
                labels.append(lab)
        yval, yraw = tc.parse_yield_text(raw.get("yield_raw"))
        if yraw is not None and yval is None:
            warnings.append(f"yield_unparsed:{entry}:{yraw[:60]}")
        ctext = str(raw.get("conditions") or "").strip() if isinstance(raw.get("conditions"), str) else ""
        if raw.get("conditions") is not None and not isinstance(raw.get("conditions"), str):
            warnings.append(f"conditions_not_string:{entry}")
        parsed: dict[str, Any] = {}
        if ctext:
            if len(ctext) > 4000:
                ctext = ctext[:4000]; warnings.append(f"conditions_truncated:{entry}")
            parsed = {k: v for k, v in (parse_conditions(ctext) or {}).items() if v not in (None, "", [], {})}
            if not parsed:
                warnings.append(f"condition_unparsed:{entry}")
        markers: list[str] = []
        raw_markers = raw.get("footnote_markers") if isinstance(raw.get("footnote_markers"), list) else []
        for m in raw_markers:
            if isinstance(m, (str, int, float)) and not isinstance(m, bool):
                ms = str(m).strip()
                if ms and len(ms) <= 16 and ms not in markers:
                    markers.append(ms)
        rows.append({"entry": entry, "labels": labels, "conditions": ctext, "parsed_conditions": parsed,
                     "yield_raw": yraw, "yield_value": yval, "footnote_markers": markers[:16]})

    # Header-level footnotes = caption/header trailing marker, else (when every
    # row carries a marker) the common marker, else all footnotes when no row
    # has any marker.  Remaining row markers are per-row overrides.
    header: list[str] = []
    for value in [_norm_caption(task.get("caption", ""))] + headers:
        m = tc._header_footnote_marker(value)
        if m and m in footnotes and m not in header:
            header.append(m)
    if not header:
        if all(r["footnote_markers"] for r in rows):
            common = set(rows[0]["footnote_markers"])
            for r in rows[1:]:
                common &= set(r["footnote_markers"])
            header = [m for m in footnotes if m in common]
        elif not any(r["footnote_markers"] for r in rows):
            header = list(footnotes)
    row_scopes: dict[str, list[str]] = {}
    for r in rows:
        specific = [m for m in r["footnote_markers"] if m not in set(header)]
        specific = list(dict.fromkeys(specific))
        if specific:
            row_scopes[r["entry"]] = specific
            for m in specific:
                if m not in footnotes:
                    warnings.append(f"footnote_marker_not_in_footnotes:{r['entry']}:{m}")
    referenced = set(header) | {m for r in rows for m in r["footnote_markers"]}
    warnings += [f"unreferenced_footnote_marker:{m}" for m in footnotes if m not in referenced]
    return {"ok": True, "status": "OK", "reason": None, "rows": rows, "footnotes": footnotes,
            "headers": headers, "validation": {"warnings": warnings, "disallowed_fields_removed": removed,
                                               "footnote_scopes": {"header": header, "row": row_scopes},
                                               "task_id_verified": True}}


class DshSkillNavigator:
    """File-delivery navigator: consumes Skill JSON by task id; never calls a VLM.

    results_dir files are primary; an optional host skill_fn(task) callback is
    used only when a file is absent.  No subprocess, HTTP, SDK or API-key code.
    """

    provider = "dsh_skill"
    available = True

    def __init__(self, results_dir: Any = None, *, tasks: Any = None, skill_fn: Any = None) -> None:
        self.results_dir = Path(results_dir).resolve() if results_dir is not None else None
        self.tasks = [dict(t) for t in (tasks or []) if isinstance(t, Mapping)]
        self.skill_fn = skill_fn
        self.requests: list[dict[str, Any]] = []
        self.consumed_tasks: list[dict[str, Any]] = []
        self.rejected: list[dict[str, Any]] = []
        self.pending_tasks: list[dict[str, Any]] = []
        self.skill_fn_calls = 0

    def _unavailable(self, method: str, **kwargs: Any) -> dict[str, Any]:
        self.requests.append({"method": method, "kwargs": kwargs})
        return {"status": "UNAVAILABLE", "reason": "VLM_UNAVAILABLE", "provider": self.provider,
                "proposal": None, "navigator": type(self).__name__}

    def inventory_proposal(self, page_bundles: list[dict[str, Any]]) -> dict[str, Any]:
        return self._unavailable("inventory_proposal", bundles=len(page_bundles or []))

    def read_table(self, crop_path: str, caption: str, expected_labels: list[str]) -> dict[str, Any]:
        return self._unavailable("read_table", crop_path=str(crop_path),
                                 caption=str(caption or "")[:200], expected_labels=list(expected_labels or []))

    def locate_si_section(self, assets: list[dict[str, Any]], label: str) -> dict[str, Any]:
        return self._unavailable("locate_si_section", documents=len(assets or []), label=label)

    def consume(self, ledger: Any, assets: Any) -> dict[str, Any]:
        from . import ledger as ledger_mod
        self.consumed_tasks = []; self.rejected = []; self.pending_tasks = []; self.skill_fn_calls = 0
        paper_id = str(getattr(ledger, "paper_id", "") or "")
        exp_list = list(getattr(ledger, "table_expectations", None) or [])
        exp_by_id = {str(getattr(e, "expectation_id", "")): e for e in exp_list}
        asset_by_doc = {str(a.get("doc_id") or ""): a for a in (assets or []) if isinstance(a, Mapping)}
        warnings: list[str] = []; removed_all: list[str] = []; per_table: list[dict[str, Any]] = []
        consumed = 0; calls = 0

        def find_exp(task: Mapping[str, Any]) -> Any:
            exp = exp_by_id.get(str(task.get("expectation_id") or ""))
            if exp is None:
                exp = next((e for e in exp_list if str(getattr(e, "doc_id", "") or "") == str(task.get("doc_id") or "")
                            and str(getattr(e, "table_id", "") or "") == str(task.get("table_id") or "")), None)
            return exp

        def reject(task_id: str, exp: Any, reason: str, **extra: Any) -> None:
            item = {"task_id": task_id, "reason": reason,
                    "expectation_id": str(getattr(exp, "expectation_id", "") or ""),
                    "doc_id": str(getattr(exp, "doc_id", "") or ""),
                    "table_id": str(getattr(exp, "table_id", "") or ""), **extra}
            self.rejected.append(item)
            per_table.append({k: item.get(k) for k in ("task_id", "expectation_id", "doc_id", "table_id")}
                             | {"paper_id": paper_id, "status": extra.get("status") or "UNAVAILABLE",
                                "reason": reason, "rows": 0, "warnings": list(extra.get("warnings") or []),
                                "disallowed_fields_removed": list(extra.get("disallowed_fields_removed") or [])})

        for raw_task in self.tasks:
            task = dict(raw_task); task_id = str(task.get("task_id") or "")
            exp = find_exp(task)
            if exp is None or str(getattr(exp, "read_status", "") or "") != "PRESENT_NO_CELLS":
                continue
            doc_id = str(getattr(exp, "doc_id", "") or task.get("doc_id") or "")
            asset = asset_by_doc.get(doc_id)
            if asset is None:
                reject(task_id, exp, "ASSET_NOT_FOUND"); continue
            payload: Any = None; file_present = False; path: Path | None = None
            if self.results_dir is not None and re.fullmatch(r"[0-9a-f]{16}", task_id):
                cand = (self.results_dir / f"{task_id}.json").resolve()
                if not cand.is_relative_to(self.results_dir):
                    reject(task_id, exp, "TASK_ID_MISMATCH", detail="result_path_escapes_results_dir"); continue
                path = cand
                if path.is_file():
                    file_present = True
                    try:
                        payload = json.loads(path.read_text(encoding="utf-8-sig"))
                    except Exception as exc:
                        reject(task_id, exp, "JSON_INVALID", detail=f"{type(exc).__name__}: {exc}"); continue
            if not file_present and callable(self.skill_fn):
                calls += 1; self.skill_fn_calls = calls
                try:
                    returned = self.skill_fn(dict(task))
                except Exception as exc:
                    warnings.append(f"skill_fn_error:{task_id}:{type(exc).__name__}: {exc}"); returned = None
                if isinstance(returned, Mapping):
                    payload = dict(returned)
                    if self.results_dir is not None and re.fullmatch(r"[0-9a-f]{16}", task_id):
                        try:
                            self.results_dir.mkdir(parents=True, exist_ok=True)
                            (self.results_dir / f"{task_id}.json").write_text(
                                json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
                                encoding="utf-8")
                        except Exception as exc:
                            warnings.append(f"skill_result_write_failed:{task_id}:{type(exc).__name__}: {exc}")
                elif returned is not None:
                    warnings.append(f"skill_fn_non_dict:{task_id}:{type(returned).__name__}")
            if payload is None:
                if not file_present:
                    reject(task_id, exp, "RESULT_FILE_MISSING", result_path=str(path) if path else None,
                           warnings=list(warnings))
                continue
            expected = list(getattr(exp, "labels", None) or []) or list(task.get("expected_labels") or [])
            try:
                result = validate_skill_result(payload, task=task, expected_labels=expected)
            except Exception as exc:
                reject(task_id, exp, "VALIDATION_ERROR", detail=f"{type(exc).__name__}: {exc}"); continue
            val = result.get("validation") or {}
            tw = [str(w) for w in (val.get("warnings") or [])]
            tr = [str(p) for p in (val.get("disallowed_fields_removed") or [])]
            warnings.extend(tw); removed_all.extend(tr)
            if not result.get("ok"):
                reject(task_id, exp, str(result.get("reason") or "INVALID_RESULT"),
                       status=result.get("status") or "UNAVAILABLE", warnings=tw, disallowed_fields_removed=tr)
                continue
            try:
                attach = ledger_mod.attach_skill_table_rows(ledger, asset, exp, result, task_id=task_id)
            except Exception as exc:
                reject(task_id, exp, "ATTACH_ERROR", detail=f"{type(exc).__name__}: {exc}",
                       warnings=tw, disallowed_fields_removed=tr); continue
            if isinstance(attach, Mapping):
                warnings.extend(str(w) for w in (attach.get("warnings") or []))
                if attach.get("duplicate_skill_result"):
                    warnings.append(f"duplicate_skill_result:{task_id}"); continue
            consumed += 1; self.consumed_tasks.append(task)
            per_table.append({"task_id": task_id, "expectation_id": str(getattr(exp, "expectation_id", "") or ""),
                              "paper_id": paper_id, "doc_id": doc_id,
                              "table_id": str(getattr(exp, "table_id", "") or ""), "status": "OK", "reason": None,
                              "rows": len(result.get("rows") or []), "warnings": tw,
                              "disallowed_fields_removed": tr,
                              "footnote_scopes": val.get("footnote_scopes") or {"header": [], "row": {}},
                              "units": (attach.get("units") if isinstance(attach, Mapping) else None), "attach": attach})
        pending = [dict(t) for t in self.tasks
                   if (e := find_exp(t)) is not None and str(getattr(e, "read_status", "") or "") != "VLM_PARSED"]
        self.pending_tasks = pending
        return {"schema": INTAKE_SCHEMA, "consumed": consumed, "pending": [str(t.get("task_id") or "") for t in pending],
                "rejected": self.rejected, "skill_fn_calls": calls, "external_vlm_calls": 0,
                "disallowed_fields_removed": removed_all, "warnings": warnings, "per_table": per_table,
                "pending_tasks": pending, "consumed_task_ids": [str(t.get("task_id") or "") for t in self.consumed_tasks]}


__all__ = ["Navigator", "FakeNavigator", "L1Validation", "L2Validation",
           "validate_l1_text_proposal", "validate_l2_crop_proposal",
           "BANNED_RESULT_FIELDS", "strip_banned_fields", "compute_task_id",
           "build_pending_vlm_tasks", "validate_skill_result", "DshSkillNavigator"]
