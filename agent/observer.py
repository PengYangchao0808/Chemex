"""Read-only ActionObserver for ChemEx agent P0/P1.

The observer never writes a SMILES into a slot and never clears a structure in
response to an HRMS mismatch.  It only returns a finding: what was checked,
what conflicts, which hypotheses are retained and (for HRMS conflicts) a
review packet for the human workbench.  The diffusion loop applies the finding
explicitly and records the decision in its trace.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Mapping
import hashlib
import re

from .state import EvidenceRef, Hypothesis, ReactionUnit, SlotState, canonical_json, digest_of, to_jsonable
from .. import cross_doc, hrms


def _canon_smiles(smiles: str | None) -> tuple[bool, str | None, str | None, str | None]:
    if not smiles:
        return False, None, None, "empty_smiles"
    try:
        from rdkit import Chem
        from rdkit.Chem import rdMolDescriptors
        m = Chem.MolFromSmiles(str(smiles))
        if m is None:
            return False, None, None, "rdkit_invalid"
        return True, Chem.MolToSmiles(m, isomericSmiles=True, canonical=True), rdMolDescriptors.CalcMolFormula(m), None
    except Exception as exc:
        return False, None, None, f"rdkit_error:{type(exc).__name__}"


@dataclass
class Observation:
    kind: str
    ok: bool
    flags: list[str] = field(default_factory=list)
    detail: dict[str, Any] = field(default_factory=dict)
    hypotheses: list[Hypothesis] = field(default_factory=list)
    review_packet: dict[str, Any] | None = None

    def to_dict(self) -> dict[str, Any]:
        return to_jsonable(self)


class ActionObserver:
    """Deterministic, side-effect-free checks around an action outcome."""

    def __init__(self) -> None:
        self.calls: int = 0

    # ------------------------------------------------------------------
    def check_slot_evidence(self, unit: ReactionUnit) -> Observation:
        self.calls += 1
        known = {str(e.evidence_id): e for e in unit.evidence if e.evidence_id}
        missing: list[str] = []
        untraceable: list[str] = []
        for key, slot in unit.slots.items():
            for eid in slot.evidence_ids:
                if eid not in known:
                    missing.append(f"{key}:{eid}")
                else:
                    ev = known[eid]
                    if not (ev.doc_id and ev.page is not None) and ev.source not in {"calculated", "ledger"}:
                        untraceable.append(f"{key}:{eid}")
        flags = []
        if missing:
            flags.append("DANGLING_EVIDENCE_ID")
        if untraceable:
            flags.append("EVIDENCE_WITHOUT_DOC_PAGE")
        return Observation("evidence", not flags, flags,
                           {"missing": missing[:40], "untraceable": untraceable[:40],
                            "evidence_count": len(known)})

    # ------------------------------------------------------------------
    def check_structure(self, smiles: str | None) -> Observation:
        self.calls += 1
        ok, canonical, formula, error = _canon_smiles(smiles)
        return Observation("structure", ok, [] if ok else ["STRUCTURE_INVALID"],
                           {"input": smiles, "canonical_smiles": canonical, "formula": formula, "error": error})

    def check_reaction(self, reactants: list[str], products: list[str]) -> Observation:
        self.calls += 1
        try:
            from .. import chem as chemmod
            res = chemmod.analyze_reaction_general(reactants, products)
        except Exception as exc:
            return Observation("reaction", False, ["MCS_ERROR"], {"error": f"{type(exc).__name__}: {exc}"})
        flags: list[str] = []
        if not res.get("ok"):
            flags.append("MCS_NOT_OK")
        if res.get("atom_balance_ok") is False:
            flags.append("ATOM_BALANCE_DIFFERS")
        if res.get("atom_balance_ok") is None and not res.get("ok"):
            flags.append("CHEMISTRY_NOT_EVALUATED")
        return Observation("reaction", bool(res.get("ok")), flags,
                           {"ok": res.get("ok"), "status": res.get("status"),
                            "mapping_source": res.get("mapping_source"),
                            "atom_balance_ok": res.get("atom_balance_ok"),
                            "atom_balance": res.get("atom_balance"),
                            "reaction_smiles": res.get("reaction_smiles"),
                            "warnings": list(res.get("warnings") or [])[:20],
                            "unmatched_reactant_atoms": len(res.get("unmatched_reactant_atoms") or []),
                            "unmatched_product_atoms": len(res.get("unmatched_product_atoms") or []),
                            "result": to_jsonable(res)})

    # ------------------------------------------------------------------
    def assess_hrms(self, unit: ReactionUnit, *, si_assets: Any, label: str,
                    smiles: str | None, formula: str | None = None,
                    cross_doc_map: Mapping[str, Any] | None = None) -> Observation:
        """Label-scoped HRMS observation; never mutates the unit or clears SMILES."""
        self.calls += 1
        alignment = cross_doc.align_label_hrms(si_assets, label, formula=formula, smiles=smiles,
                                               cross_doc_map=cross_doc_map)
        status = alignment.get("status")
        evidence_id = ""
        new_evidence: EvidenceRef | None = None
        ev_ref = alignment.get("evidence_ref") or {}
        if ev_ref:
            new_evidence = EvidenceRef.from_dict({
                "doc_id": ev_ref.get("doc_id"), "page": ev_ref.get("page"),
                "bbox_pdf_points": ev_ref.get("bbox"), "quote": ev_ref.get("quote"),
                "record_id": ev_ref.get("record_id"), "field_path": "hrms_record", "source": "hrms_align",
            })
            evidence_id = str(new_evidence.evidence_id)
        candidate_smiles = smiles
        ok, canonical, formula_neutral, _ = _canon_smiles(candidate_smiles)
        hstatus = "hrms_match" if status == "MATCH" else ("hrms_mismatch" if status == "MISMATCH" else str(status).lower())
        hyp = Hypothesis(
            hypothesis_id="hyp-" + digest_of([unit.unit_uid, "product", canonical or candidate_smiles, alignment.get("observed_formula")]),
            smiles=canonical or candidate_smiles, role="product", origin="production_snapshot" if unit.context.get("production_snapshot") else "candidate",
            status=hstatus, formula=formula_neutral or alignment.get("candidate_neutral_formula"),
            ion_formula=alignment.get("candidate_ion_formula") or alignment.get("candidate_formula"),
            observed_formula=alignment.get("observed_formula"),
            expected_formula=alignment.get("expected_formula"),
            delta_da=alignment.get("delta_da"), delta_ppm=alignment.get("delta_ppm"),
            evidence_ids=[evidence_id] if evidence_id else [],
            warnings=(["HRMS_MISMATCH"] if status == "MISMATCH" else []) +
                     (["LABEL_HRMS_AMBIGUOUS"] if status == "LABEL_AMBIGUOUS" else []),
            detail={"label": label, "alignment": alignment, "label_assignment": alignment.get("label_assignment")},
        )
        flags: list[str] = []
        review_packet = None
        if status == "MISMATCH":
            flags.append("HRMS_MISMATCH")
            review_packet = self.build_review_packet(unit, alignment, candidate_smiles=candidate_smiles,
                                                     hypotheses=[hyp], label=label)
        elif status == "LABEL_AMBIGUOUS":
            flags.append("HRMS_LABEL_AMBIGUOUS")
            review_packet = self.build_review_packet(unit, alignment, candidate_smiles=candidate_smiles,
                                                     hypotheses=[hyp], label=label, reason="LABEL_AMBIGUOUS")
        elif status == "MATCH":
            flags.append("HRMS_MATCH")
        return Observation("hrms", status in {"MATCH"}, flags,
                           {"alignment": alignment, "label": label, "evidence_id": evidence_id,
                            "new_evidence_ref": new_evidence.to_dict() if new_evidence else None},
                           hypotheses=[hyp], review_packet=review_packet)

    # ------------------------------------------------------------------
    def build_review_packet(self, unit: ReactionUnit, alignment: Mapping[str, Any], *,
                            candidate_smiles: str | None, hypotheses: list[Hypothesis] | None = None,
                            label: str | None = None, reason: str | None = None) -> dict[str, Any]:
        """Build a high-information human review packet for an HRMS conflict."""
        lab = label or str(alignment.get("canonical_label") or (unit.labels[0] if unit.labels else ""))
        hs = hypotheses if hypotheses is not None else list(unit.hypotheses)
        observed = alignment.get("observed_formula")
        cand_ion = alignment.get("candidate_ion_formula") or alignment.get("candidate_formula")
        cand_neutral = alignment.get("candidate_neutral_formula")
        assignment = dict(alignment.get("label_assignment") or {})
        if not assignment.get("confidence"):
            assignment["confidence"] = 1.0 if alignment.get("records") is not None and len(alignment.get("records") or []) == 1 else 0.0
        packet = {
            "schema": "chemex.agent.review-packet.v1",
            "unit_uid": unit.unit_uid, "paper_id": unit.paper_id, "label": lab,
            "review_status": "needs_review",
            "reason": reason or "HRMS_MISMATCH",
            "question": "原文笔误，还是结构识别/R 基归属偏差？请对照原 PDF 的 SI 表征段与 HRMS 原始行。",
            "candidate_smiles": candidate_smiles,
            "candidate_neutral_formula": cand_neutral,
            "candidate_ion_formula": cand_ion,
            "observed_hrms_formula": observed,
            "expected_formula_from_candidate": alignment.get("expected_formula") or cand_ion,
            "formula_pair": [observed, cand_ion],
            "ion_type": alignment.get("ion_type"),
            "calcd": alignment.get("calcd"), "found": alignment.get("found"), "expected_mz": alignment.get("expected_mz"),
            "delta_da": alignment.get("delta_da"), "delta_ppm": alignment.get("delta_ppm"),
            "label_assignment": assignment,
            "label_assignment_confidence": assignment.get("confidence"),
            "label_assignment_basis": assignment.get("basis"),
            "hypotheses": [h.to_dict() for h in hs],
            "hypothesis_count": len(hs),
            "evidence_ref": alignment.get("evidence_ref"),
            "evidence_refs": [alignment.get("evidence_ref")] if alignment.get("evidence_ref") else [],
            "suggested_actions": [
                "verify_hrms_record_label_assignment",
                "inspect_original_structure_crop",
                "try_r_group_or_markush_alternative",
                "check_main_text_and_supporting_information_for_typo",
                "human_review_before_any_reaction_update",
            ],
            "guard": "original structure retained; no automatic clearing or VERIFIED status",
            "can_be_auto_accepted": False,
        }
        return packet


__all__ = ["ActionObserver", "Observation"]
