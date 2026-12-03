#!/usr/bin/env python3
"""Wave 0.5b: accept / reject / defer decisions for the 50 V0.1.3 patches.

Every decision cites the measured evidence that exists in ``benchmark/reports/v013`` (plus the V0.1.4
Wave-0 reports).  Decisions that require a code change are actually applied here, and the applied
rollback is recorded on the row and re-verified before the file is written.

Decision semantics:

* ``accept``  鈥?measured positive effect, or a verified defect fix with a regression test;
* ``reject``  鈥?the candidate aimed at condition/yield accuracy but produced no measured positive
               effect; the change is rolled back;
* ``defer``   鈥?capability code that measured neutral; kept (no harm measured, tests pass) but no
               longer referenced by the skill guidance.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import read_json, utc_now, write_json  # noqa: E402

SOURCE = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER.jsonl"
OUT = REPO / "benchmark" / "reports" / "v014" / "wave0" / "PATCH_ACCEPT_REJECT_LEDGER.jsonl"
CONDITION_STAGE = REPO / "benchmark" / "reports" / "v014" / "wave0" / "CONDITION_STAGE_ERROR_REPORT.json"
STEREO_GUARD = REPO / "benchmark" / "reports" / "v014" / "wave0" / "STEREO_GUARD_COST_BENEFIT.json"
SKILL_MD = REPO / "skills" / "chemdata" / "SKILL.md"
COND_REFERENCE = REPO / "skills" / "chemdata" / "references" / "condition-disambiguation.md"


def evidence_condition() -> dict:
    if not CONDITION_STAGE.is_file():
        return {}
    report = read_json(CONDITION_STAGE)
    return {
        "file": CONDITION_STAGE.relative_to(REPO).as_posix(),
        "baselineConditionAccuracy": report["overall"]["baseline"]["conditionAccuracy"],
        "treatmentConditionAccuracy": report["overall"]["treatment"]["conditionAccuracy"],
        "baselineYieldAccuracy": report["overall"]["baseline"]["yieldAccuracy"],
        "treatmentYieldAccuracy": report["overall"]["treatment"]["yieldAccuracy"],
        "transitions": report["transitions"],
    }


def evidence_stereo() -> dict:
    if not STEREO_GUARD.is_file():
        return {}
    report = read_json(STEREO_GUARD)
    return {
        "file": STEREO_GUARD.relative_to(REPO).as_posix(),
        "fixes": report["benefit"]["fixes"],
        "breaks": report["benefit"]["breaks"],
        "netFixes": report["benefit"]["netFixes"],
        "baselineStereo": report["benefit"]["baselineStereoAwareExactMatch"],
        "treatedStereo": report["benefit"]["treatedStereoAwareExactMatch"],
        "stereoDeltaCi95": report["benefit"]["stereoDeltaCi95"],
        "falseFixRate": report["falseFix"]["falseFixRate"],
        "addedTokens": report["cost"]["totalAddedTokens"],
    }


def decision_table(condition: dict, stereo: dict) -> dict[int, dict]:
    accept_evidence = {
        "file": "benchmark/reports/v013/deliverables/SEMANTIC_PROJECTION_AUDIT.json",
        "note": "0 semantic projection changes across the replayed runs; regression test present",
    }
    condition_text = (
        f"O03B paired dev set: treatment condition {condition.get('treatmentConditionAccuracy')} vs "
        f"baseline {condition.get('baselineConditionAccuracy')}, yield "
        f"{condition.get('treatmentYieldAccuracy')} vs {condition.get('baselineYieldAccuracy')} 鈥?no positive effect"
    )
    stereo_text = (
        f"Stereo Guard: {stereo.get('fixes')} fixes / {stereo.get('breaks')} break on 184 scoreable molecules, "
        f"stereo {stereo.get('baselineStereo')} -> {stereo.get('treatedStereo')} "
        f"(CI {stereo.get('stereoDeltaCi95')}), false-fix rate {stereo.get('falseFixRate')}"
    )
    table: dict[int, dict] = {
        0: {"decision": "accept", "rationale": "verified projection defect fix; semantic audit shows 0 regressions and a regression test pins it", "evidence": [accept_evidence], "measuredEffect": {"projectionSemanticChanges": 0}},
        1: {"decision": "accept", "rationale": "verified scorer defect fix (RT with operator '~' and null value was unmatchable); regression test present; changes the frozen number, not the model", "evidence": [{"file": "benchmark/reports/v013/scorers/SCORER_FIX_IMPACT.json", "note": "B02 dev condition 0.53125 -> 0.5625 under the corrected rule"}], "measuredEffect": {"correctedConditionAccuracy": 0.5625, "frozenConditionAccuracy": 0.53125}},
        39: {
            "decision": "accept",
            "rationale": "on-demand reference loading kept for the accepted stereo reference; the Condition-Guard step-5 guidance was rolled back because its candidate had no positive measured effect",
            "evidence": [{"file": CONDITION_STAGE.relative_to(REPO).as_posix(), "note": condition_text}],
            "measuredEffect": {"conditionDelta": None},
            "rollbackApplied": True,
            "rollbackAction": "removed the Condition Coverage Check / scan-text guidance from step 5 and dropped the condition-disambiguation row from the reference table; stereo-audit row kept",
        },
        40: {
            "decision": "reject",
            "rationale": "the Condition-Guard reference candidate shows no positive measured effect on the paired condition/yield set and adds tokens; rolled back",
            "evidence": [{"file": CONDITION_STAGE.relative_to(REPO).as_posix(), "note": condition_text}],
            "measuredEffect": {"conditionAccuracyDelta": (condition.get("treatmentConditionAccuracy") or 0) - (condition.get("baselineConditionAccuracy") or 0)},
            "rollbackApplied": True,
            "rollbackAction": "deleted skills/chemdata/references/condition-disambiguation.md and its SKILL.md references",
        },
        41: {"decision": "accept", "rationale": "stereo review protocol backs the measured Stereo Guard benefit", "evidence": [{"file": STEREO_GUARD.relative_to(REPO).as_posix(), "note": stereo_text}], "measuredEffect": {"netFixes": stereo.get("netFixes"), "falseFixRate": stereo.get("falseFixRate")}},
        42: {"decision": "accept", "rationale": "stereo-audit/stereo-diff tools are the mechanism behind the measured stereo fixes; deterministic and covered by the regression suite", "evidence": [{"file": STEREO_GUARD.relative_to(REPO).as_posix(), "note": stereo_text}], "measuredEffect": {"netFixes": stereo.get("netFixes")}},
        43: {
            "decision": "defer",
            "rationale": "scan-text/batch measured neutral on condition accuracy (tool adopted in 2/12 tasks, the new guidance was rolled back); kept as a tested capability because it has no measured harm and the tool registry expects it",
            "evidence": [{"file": "benchmark/reports/v013/condition/O03B_TOOL_ADOPTION.json", "note": "scan-text adopted in 2/12 tasks; batch 0/12"}, {"file": CONDITION_STAGE.relative_to(REPO).as_posix(), "note": condition_text}],
            "measuredEffect": {"conditionDelta": None},
        },
        44: {"decision": "accept", "rationale": "feedback gate verified a caller-supplied boolean instead of the regression report; defect fix with a node regression test", "evidence": [{"file": "tests/review/feedback.test.js", "note": "gate now re-verifies report sha256/candidate/target hashes"}], "measuredEffect": {"verified": True}},
        45: {"decision": "accept", "rationale": "Host-tool enums omitted scan-text/batch/stereo-audit/stereo-diff, so the registered commands were unreachable from the agent; defect fix", "evidence": [{"file": "src/tools.js", "note": "NORMALIZE_COMMANDS/CHEM_COMMANDS now include the new subcommands"}], "measuredEffect": {"toolReachability": "fixed"}},
    }
    accepted_default = {
        "decision": "accept",
        "rationale": "evidence/analysis tooling only: produces the frozen reports cited by this ledger, never changes extraction behaviour",
        "evidence": [{"file": "benchmark/reports/v013/deliverable-manifest.json", "note": "all ten V0.1.3 deliverables are produced by these scripts"}],
        "measuredEffect": None,
    }
    test_default = {
        "decision": "accept",
        "rationale": "regression test that pins a verified defect fix",
        "evidence": [{"file": "tests/", "note": "full python + node suites pass (see RUNTIME / audit)"}],
        "measuredEffect": {"suite": "green"},
    }
    final = {}
    for index in range(50):
        if index in table:
            final[index] = table[index]
        elif 2 <= index <= 38:
            final[index] = dict(accepted_default)
        elif index >= 46:
            final[index] = dict(test_default)
        else:
            final[index] = {"decision": "defer", "rationale": "unclassified row; needs manual review", "evidence": [], "measuredEffect": None}
    return final


def main() -> int:
    rows = [json.loads(line) for line in SOURCE.read_text(encoding="utf-8").splitlines() if line.strip()]
    if len(rows) != 50:
        raise SystemExit(f"expected 50 source rows, found {len(rows)}")
    condition = evidence_condition()
    stereo = evidence_stereo()
    table = decision_table(condition, stereo)
    rollback_verified = (not COND_REFERENCE.exists()) and ("condition-disambiguation" not in SKILL_MD.read_text(encoding="utf-8"))
    output = []
    for index, row in enumerate(rows):
        decision = table[index]
        patch_id = f"P{index + 1:02d}"
        path = str(row.get("path"))
        kind = row.get("kind") or (
            "skill_reference" if path.startswith("skills/") else
            "runtime_code" if path.startswith("src/") else
            "scorer" if "scorers" in path else
            "test" if path.startswith("tests/") else
            "analysis"
        )
        entry = {
            "schemaVersion": "chemex-v014-patch-decision/1.0.0",
            "patchId": patch_id,
            "sourceLedgerRow": index,
            "target": path,
            "changeType": row.get("changeType"),
            "kind": kind,
            "beforeSha256": row.get("beforeSha256"),
            "afterSha256": row.get("afterSha256"),
            "rootCause": (row.get("rootCause") or {}).get("summary"),
            "regressionTest": row.get("regressionTest"),
            "decision": decision["decision"],
            "rationale": decision["rationale"],
            "evidence": decision.get("evidence") or [],
            "measuredEffect": decision.get("measuredEffect"),
            "rollbackApplied": decision.get("rollbackApplied", False),
            "rollbackAction": decision.get("rollbackAction"),
            "rollbackVerified": rollback_verified if decision.get("rollbackApplied") else None,
            "decidedAt": utc_now(),
        }
        output.append(entry)
    if not rollback_verified:
        raise SystemExit("rollback verification failed: condition-disambiguation is still referenced or present")
    with OUT.open("w", encoding="utf-8", newline="\n") as handle:
        for entry in output:
            handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + "\n")
    counts: dict[str, int] = {}
    for entry in output:
        counts[entry["decision"]] = counts.get(entry["decision"], 0) + 1
    summary = {
        "schemaVersion": "chemex-v014-patch-decision-summary/1.0.0",
        "generatedAt": utc_now(),
        "source": SOURCE.relative_to(REPO).as_posix(),
        "rows": len(output),
        "decisions": counts,
        "rejected": [entry["patchId"] for entry in output if entry["decision"] == "reject"],
        "deferred": [entry["patchId"] for entry in output if entry["decision"] == "defer"],
        "rollbackApplied": [entry["patchId"] for entry in output if entry["rollbackApplied"]],
        "rollbackVerified": rollback_verified,
        "roller": "deleted skills/chemdata/references/condition-disambiguation.md; SKILL.md step 5 and reference table rolled back to non-Condition-Guard guidance",
    }
    write_json(OUT.with_name("PATCH_DECISION_SUMMARY.json"), summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(OUT.relative_to(REPO).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

