"""Gap-to-action planner and depth-free idempotent action keys (P1)."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
import hashlib

from .state import ReactionUnit, SlotName, SlotState, canonical_json


# Priority is explicit and string-stable for tests/audits.
ACTION_ORDER = (
    "RESOLVE_ANCHOR_OR_ROLE",
    "VISION_SCHEME",
    "VISION_TABLE_STRUCT",
    "MCS_ANALYZE",
    "MARKUSH_EXPAND",
    "SI_SLICE",
    "OPSIN_SINGLE",
    "HRMS_VERIFY",
)


@dataclass(frozen=True)
class PlannedAction:
    kind: str
    slot: str | None = None
    args: dict[str, Any] = field(default_factory=dict, hash=False)
    reason: str = ""

    def action_key(self, unit_uid: str, input_digest: str = "") -> str:
        return make_action_key(self.kind, unit_uid, args=self.args, input_digest=input_digest)


def make_action_key(kind: str, unit_uid: str, *, args: dict[str, Any] | None = None,
                    input_digest: str = "", model_fingerprint: str = "") -> str:
    """Hash kind + unit + normalised args/input/model; never includes a depth."""
    payload = {"kind": str(kind), "unit_uid": str(unit_uid), "args": args or {},
               "input_digest": str(input_digest or ""), "model_fingerprint": str(model_fingerprint or "")}
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _needs(unit: ReactionUnit, name: str | SlotName) -> bool:
    key = name.value if isinstance(name, SlotName) else name
    s = unit.slots.get(key)
    return bool(s is not None and s.required and s.state in {SlotState.MISSING, SlotState.TENTATIVE, SlotState.CONFLICT})


def plan_actions(unit: ReactionUnit) -> list[PlannedAction]:
    """Return all currently possible actions in deterministic priority order.

    The caller (diffusion) runs the first non-exhausted action; exposing the
    whole ordered list makes the policy unit-testable.
    """
    acts: list[PlannedAction] = []
    ctx = unit.context or {}
    tried = set(unit.tried_actions)
    has_scheme = bool(ctx.get("scheme_id") or ctx.get("scheme"))
    labels = list(unit.labels or [])
    missing_struct = _needs(unit, SlotName.PRODUCT_STRUCTURE)

    if has_scheme and missing_struct and "VISION_SCHEME" not in tried:
        acts.append(PlannedAction("VISION_SCHEME", SlotName.PRODUCT_STRUCTURE.value,
                                  {"scheme_id": ctx.get("scheme_id")}, "product_structure_missing"))
    if (missing_struct and ctx.get("structure_binding_eligible") and labels
            and not has_scheme and "VISION_TABLE_STRUCT" not in tried):
        acts.append(PlannedAction("VISION_TABLE_STRUCT", SlotName.PRODUCT_STRUCTURE.value,
                                  {"table_id": ctx.get("table_id"), "row_index": ctx.get("row_index")},
                                  "table_cell_product_structure_missing"))
    if has_scheme and ctx.get("_molparser_objects") and ctx.get("_mcs_needed") and "MCS_ANALYZE" not in tried:
        acts.append(PlannedAction("MCS_ANALYZE", SlotName.ROLE.value, {"scheme_id": ctx.get("scheme_id")},
                                  "role_and_mcs_not_checked"))
    if _needs(unit, SlotName.R_GROUPS) and ctx.get("markush_definitions") and "MARKUSH_EXPAND" not in tried:
        acts.append(PlannedAction("MARKUSH_EXPAND", SlotName.R_GROUPS.value, {"n_defs": len(ctx["markush_definitions"])},
                                  "r_groups_missing"))
    # SI is evidence for structure too when a label anchor is available and no
    # scheme-level vision action can fill the gap.
    si_slot = unit.slots.get(SlotName.SI_EXPERIMENT.value)
    if _needs(unit, SlotName.SI_EXPERIMENT) and labels and "SI_SLICE" not in tried:
        acts.append(PlannedAction("SI_SLICE", SlotName.SI_EXPERIMENT.value, {"labels": labels}, "si_experiment_missing"))
    elif missing_struct and labels and not has_scheme and ctx.get("has_si") and "SI_SLICE" not in tried:
        acts.append(PlannedAction("SI_SLICE", SlotName.PRODUCT_STRUCTURE.value, {"labels": labels},
                                  "structure_missing_locate_si"))
    names = list(ctx.get("opsin_candidates") or [])
    if missing_struct and names:
        used = {str(a) for a in (unit.context.get("_opsin_used_names") or [])}
        left = [n for n in names if n not in used]
        if left:
            acts.append(PlannedAction("OPSIN_SINGLE", SlotName.PRODUCT_STRUCTURE.value,
                                      {"name": left[0]}, "structure_missing_iupac_name"))
    hrms_slot = unit.slots.get(SlotName.HRMS.value)
    if hrms_slot is not None and hrms_slot.required and hrms_slot.state in {SlotState.MISSING, SlotState.TENTATIVE} \
            and labels and not missing_struct and "HRMS_VERIFY" not in tried:
        acts.append(PlannedAction("HRMS_VERIFY", SlotName.HRMS.value, {"labels": labels}, "hrms_unchecked"))
    return acts


def next_action(unit: ReactionUnit) -> PlannedAction | None:
    acts = plan_actions(unit)
    return acts[0] if acts else None


__all__ = ["PlannedAction", "plan_actions", "next_action", "make_action_key", "ACTION_ORDER"]
