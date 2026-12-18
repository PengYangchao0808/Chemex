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
import re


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


__all__ = ["Navigator", "FakeNavigator", "L1Validation", "L2Validation",
           "validate_l1_text_proposal", "validate_l2_crop_proposal"]
