"""Typed state for the ChemEx V2 ledger-driven diffusion pilot (P0/P1).

The state objects are deliberately plain dataclasses so they can be written as
JSON, diffed in an audit and unit-tested without a database or an LLM.  Every
chemical value lives in a :class:`SlotValue`; a `None` value is never used as
the only way to express "missing".
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
import hashlib
import json
import re
from typing import Any, Mapping

from ..table_conditions import TableIntent, TableReadStatus


SCHEMA_LEDGER = "chemex.agent.paper-ledger.v1"
SCHEMA_UNIT = "chemex.agent.reaction-unit.v1"
SCHEMA_TABLE_EXPECTATION = "chemex.agent.table-expectation.v1"


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def canonical_json(value: Any) -> str:
    return json.dumps(to_jsonable(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def to_jsonable(value: Any) -> Any:
    """Recursively convert enums, dataclasses and mappings to JSON-safe values."""
    if isinstance(value, Enum):
        return value.value
    if hasattr(value, "__dataclass_fields__"):
        return {name: to_jsonable(getattr(value, name)) for name in value.__dataclass_fields__}
    if isinstance(value, Mapping):
        return {str(k): to_jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [to_jsonable(v) for v in value]
    return value


def digest_of(value: Any, *, length: int = 16) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()[:length]


def make_unit_uid(paper_id: str, family_anchor: str, row_anchor: str, canonical_labels: list[str] | tuple[str, ...]) -> str:
    """Stable UID from paper + family anchor + row anchor + canonical labels.

    The exact concatenation is documented and deterministic so reruns on the
    same ledger produce the same UIDs (and therefore the same candidate IDs).
    """
    labels = sorted({str(x).strip().casefold() for x in canonical_labels if str(x).strip()})
    seed = "|".join([str(paper_id or ""), str(family_anchor or ""), str(row_anchor or ""), ",".join(labels)])
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()[:16]


class SlotState(str, Enum):
    MISSING = "missing"
    TENTATIVE = "tentative"
    VERIFIED = "verified"
    NOT_REPORTED = "not_reported"
    NOT_APPLICABLE = "not_applicable"
    CONFLICT = "conflict"


class SlotName(str, Enum):
    ANCHOR = "anchor"
    ROLE = "role"
    PRODUCT_STRUCTURE = "product_structure"
    REACTANT_STRUCTURE = "reactant_structure"
    R_GROUPS = "r_groups"
    CONDITIONS = "conditions"
    YIELD = "yield"
    SI_EXPERIMENT = "si_experiment"
    HRMS = "hrms"


class LayoutComplexity(str, Enum):
    SLS = "SLS"   # single-layout scheme/table, one contiguous anchor
    CLS = "CLS"   # composite layout: missing caption, multi-doc anchors, embedded table etc.


_ACTIONABLE_STATES = {SlotState.MISSING, SlotState.TENTATIVE, SlotState.CONFLICT}


@dataclass
class EvidenceRef:
    """A pointer back to a source artifact (PDF page/block, table cell, HRMS record)."""

    doc_id: str | None = None
    page: int | None = None
    bbox_pdf_points: list[float] | None = None
    bbox_norm: list[float] | None = None
    quote: str | None = None
    block_id: str | None = None
    table_id: str | None = None
    cell_refs: list[dict[str, Any]] = field(default_factory=list)
    record_id: str | None = None
    field_path: str | None = None
    source: str | None = None
    evidence_id: str | None = None

    def __post_init__(self) -> None:
        if not self.evidence_id:
            seed = {"doc_id": self.doc_id, "page": self.page, "bbox": self.bbox_pdf_points,
                    "quote": self.quote, "block_id": self.block_id, "table_id": self.table_id,
                    "record_id": self.record_id, "field_path": self.field_path,
                    "cell_refs": self.cell_refs}
            self.evidence_id = "ev-" + digest_of(seed)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "EvidenceRef":
        allowed = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in allowed})


@dataclass
class SlotValue:
    name: str
    value: Any = None
    state: SlotState = SlotState.MISSING
    required: bool = False
    evidence_ids: list[str] = field(default_factory=list)
    blockers: list[str] = field(default_factory=list)
    updated_by: str | None = None
    confidence: float | None = None

    def __post_init__(self) -> None:
        if isinstance(self.name, SlotName):
            self.name = self.name.value
        if isinstance(self.state, str) and not isinstance(self.state, SlotState):
            self.state = SlotState(self.state)

    @property
    def actionable(self) -> bool:
        return bool(self.required and self.state in _ACTIONABLE_STATES)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass
class Hypothesis:
    """A retained structure/HRMS hypothesis; never destructively overwritten."""

    hypothesis_id: str
    smiles: str | None = None
    role: str = "product"
    origin: str = "unknown"
    status: str = "tentative"  # tentative | verified | hrms_match | hrms_mismatch | needs_review | rejected
    formula: str | None = None
    ion_formula: str | None = None
    observed_formula: str | None = None
    expected_formula: str | None = None
    delta_da: float | None = None
    delta_ppm: float | None = None
    evidence_ids: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass
class TableExpectation:
    expectation_id: str
    table_id: str
    page: int | None = None
    doc_id: str | None = None
    caption: str = ""
    intent: str = TableIntent.OTHER.value
    read_status: str = TableReadStatus.NOT_ATTEMPTED.value
    expected_rows: int | None = None
    count_confidence: str = "unknown"  # exact | lower_bound | unknown
    labels: list[str] = field(default_factory=list)
    reason_codes: list[str] = field(default_factory=list)
    evidence: list[EvidenceRef] = field(default_factory=list)
    footnote_refs: list[dict[str, Any]] = field(default_factory=list)
    # P1.5/P2: table geometry for deterministic VLM task/crop construction;
    # read_via/skill_task_id distinguish DSH Skill transcription from Docling.
    bbox_pdf_points: list[float] | None = None
    read_via: str | None = None
    skill_task_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass
class TraceStep:
    step_id: str
    unit_uid: str
    seq: int
    round: int
    action: str
    action_key: str
    input_digest: str = ""
    outcome: str = ""
    delta: dict[str, Any] = field(default_factory=dict)
    evidence_refs: list[dict[str, Any]] = field(default_factory=list)
    duration_ms: float = 0.0
    cache_hit: bool | None = None
    error: str | None = None
    detail: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass
class CompoundRecord:
    label: str
    name_text: str | None = None
    aliases: list[str] = field(default_factory=list)
    anchors: list[EvidenceRef] = field(default_factory=list)
    merged_from: list[str] = field(default_factory=list)
    occurrences: int = 0
    doc_ids: list[str] = field(default_factory=list)
    ambiguous: bool = False
    hrms_record_ids: list[str] = field(default_factory=list)
    table_row_labels: list[str] = field(default_factory=list)
    scheme_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass
class CompoundIndex:
    records: dict[str, CompoundRecord] = field(default_factory=dict)
    ambiguous_labels: list[str] = field(default_factory=list)
    merged_from: list[str] = field(default_factory=list)

    def get(self, label: str) -> CompoundRecord | None:
        return self.records.get(str(label or "").strip().casefold())

    def to_dict(self) -> dict[str, Any]:
        return {"records": {k: self.records[k].to_dict() for k in sorted(self.records)},
                "ambiguous_labels": sorted(self.ambiguous_labels), "merged_from": list(self.merged_from)}


@dataclass
class ReactionFamily:
    family_uid: str
    paper_id: str
    kind: str
    anchor: str
    caption: str = ""
    doc_id: str | None = None
    page: int | None = None
    bbox_pdf_points: list[float] | None = None
    layout_complexity: str = LayoutComplexity.SLS.value
    complexity_reasons: list[str] = field(default_factory=list)
    shared_context: dict[str, Any] = field(default_factory=dict)
    footnotes: list[dict[str, Any]] = field(default_factory=list)
    table_expectations: list[TableExpectation] = field(default_factory=list)
    label_ranges: list[str] = field(default_factory=list)
    expected_units: int | None = None
    count_confidence: str = "unknown"
    evidence: list[EvidenceRef] = field(default_factory=list)
    source_scheme_ids: list[str] = field(default_factory=list)
    merged_from: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass
class ReactionUnit:
    unit_uid: str
    paper_id: str
    family_uid: str
    labels: list[str] = field(default_factory=list)
    row_anchor: str = ""
    anchors: list[EvidenceRef] = field(default_factory=list)
    footnote_refs: list[dict[str, Any]] = field(default_factory=list)
    slots: dict[str, SlotValue] = field(default_factory=dict)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    evidence: list[EvidenceRef] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)
    status: str = "open"
    stop_reason: str | None = None
    trace: list[TraceStep] = field(default_factory=list)
    review_packet: dict[str, Any] | None = None
    merged_from: list[str] = field(default_factory=list)
    tried_actions: list[str] = field(default_factory=list)
    action_count: int = 0
    rounds: int = 0
    state_version: str = SCHEMA_UNIT
    # P4 shared reaction-ledger fields.  Defaults keep every P0-P3 ledger
    # backwards compatible; the VLM loop fills these incrementally.
    anchor_map: dict[str, Any] = field(default_factory=dict)
    abbreviations: dict[str, str] = field(default_factory=dict)
    hrms_target: dict[str, Any] = field(default_factory=dict)
    repair_count: int = 0
    round_id: int = 1
    token_usage: dict[str, Any] = field(default_factory=dict)
    # P5 reactant support (optional, defaulted so P0-P4 ledgers stay compatible).
    reactant_source: str | None = None
    reactant_shared: bool = False
    reactant_shared_from: str | None = None
    reactant_gap_codes: list[str] = field(default_factory=list)

    def add_evidence(self, ref: EvidenceRef | Mapping[str, Any]) -> str:
        if isinstance(ref, Mapping):
            ref = EvidenceRef.from_dict(ref)
        self.evidence.append(ref)
        return str(ref.evidence_id)

    def ensure_slot(self, name: str | SlotName, *, required: bool = False) -> SlotValue:
        key = name.value if isinstance(name, SlotName) else str(name)
        slot = self.slots.get(key)
        if slot is None:
            slot = SlotValue(name=key, required=required)
            self.slots[key] = slot
        elif required and not slot.required:
            slot.required = True
        return slot

    def set_slot(self, name: str | SlotName, value: Any = None, *, state: SlotState | str = SlotState.VERIFIED,
                 required: bool | None = None, evidence_ids: list[str] | None = None,
                 blockers: list[str] | None = None, updated_by: str | None = None,
                 confidence: float | None = None) -> SlotValue:
        slot = self.ensure_slot(name, required=bool(required))
        if required is not None:
            slot.required = bool(required)
        slot.value = value
        slot.state = SlotState(state) if not isinstance(state, SlotState) else state
        slot.evidence_ids = list(evidence_ids or [])
        slot.blockers = list(blockers or [])
        slot.updated_by = updated_by
        slot.confidence = confidence
        return slot

    def missing_slots(self) -> list[str]:
        return sorted(k for k, s in self.slots.items() if s.required and s.state in _ACTIONABLE_STATES)

    def has_conflict(self) -> bool:
        return any(s.state == SlotState.CONFLICT for s in self.slots.values())

    def add_hypothesis(self, hyp: Hypothesis) -> None:
        for i, old in enumerate(self.hypotheses):
            if old.hypothesis_id == hyp.hypothesis_id:
                self.hypotheses[i] = hyp
                return
        self.hypotheses.append(hyp)

    def state_digest(self) -> str:
        """Canonical semantic digest used for the no-progress / cycle check."""
        slots: dict[str, Any] = {}
        for key in sorted(self.slots):
            s = self.slots[key]
            slots[key] = {"value": to_jsonable(s.value), "state": s.state.value,
                          "required": bool(s.required), "evidence_ids": sorted(s.evidence_ids),
                          "blockers": sorted(s.blockers)}
        hyp = sorted(({"id": h.hypothesis_id, "smiles": h.smiles, "status": h.status,
                       "formula": h.formula, "observed": h.observed_formula,
                       "delta_da": h.delta_da, "delta_ppm": h.delta_ppm,
                       "ev": sorted(h.evidence_ids)} for h in self.hypotheses),
                     key=lambda x: x["id"])
        payload = {"unit_uid": self.unit_uid, "labels": sorted(self.labels), "slots": slots, "hypotheses": hyp}
        return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


@dataclass
class PaperLedger:
    ledger_id: str
    paper_id: str
    documents: list[dict[str, Any]] = field(default_factory=list)
    families: list[ReactionFamily] = field(default_factory=list)
    units: list[ReactionUnit] = field(default_factory=list)
    compound_index: CompoundIndex = field(default_factory=CompoundIndex)
    table_expectations: list[TableExpectation] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    uncertainties: list[dict[str, Any]] = field(default_factory=list)
    layout_complexity: dict[str, Any] = field(default_factory=dict)
    revision: int = 1
    generated_at: str = field(default_factory=utc_now)
    schema: str = SCHEMA_LEDGER
    metadata: dict[str, Any] = field(default_factory=dict)
    token_usage: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)

    def get_unit(self, unit_uid: str) -> ReactionUnit | None:
        return next((u for u in self.units if u.unit_uid == unit_uid), None)
