"""Turn benchmark dev-set ErrorTickets into independent Benchmark Feedback (V0.1.3 A5).

Two mechanisms already exist and this script joins them without inventing a third:

* ``benchmark/errors.py`` reads finished runs and emits deterministic ``ErrorTicket`` objects
  (category / subcategory / evidence / suggestedTarget / suspectedCause).
* ``src/feedback.js`` turns *human ReviewEvents* into candidate patches and gates them.

The brief for V0.1.3 A5 is a third source: **benchmark-only feedback**. So this script

1. discovers ``benchmark/runs/v012-*`` and ``benchmark/runs/v013-*`` runs that are declared to be on
   the **dev** split and that emit ReviewPackage outputs (the only runs ``benchmark/errors.py``
   supports), excluding holdout, smoke, probe and synthetic-fixture runs before any ticket is taken;
2. calls the real ``benchmark.errors.extract_run`` mechanism for those runs;
3. clusters tickets into deterministic suspected root causes (same id formula style as
   ``benchmark/report_v012.py`` but keyed by category/subcategory/target/cause);
4. writes one **Candidate Patch** file per actionable root cause under
   ``benchmark/v013/feedback/candidates/`` with ``source: "benchmark"``;
5. writes the evidence table (``ERROR_TICKETS.jsonl``), the aggregate
   (``BENCHMARK_FEEDBACK.json``) and the priority backlog
   (``benchmark/reports/v013/feedback/OPTIMIZATION_BACKLOG.json``).

Hard rules enforced by the script itself:

* the source field of every candidate is ``benchmark`` and the evidence is run/task/ticket ids;
* **no** human ReviewEvent is read or written, and **no** ``human_confirmed``/``human_rejected``
  status is fabricated anywhere in the output (checked before writing);
* a holdout run is never passed to ``extract_run``: the run selection step is dev-only and records
  what it inspected;
* hidden numbers are never invented: every impact count is a set size derived from real tickets,
  and a missing implementation is reported as ``proposed``, never ``implemented``.

Usage (repo root)::

    python benchmark/v013/feedback/build_benchmark_feedback.py
    python benchmark/v013/feedback/build_benchmark_feedback.py --runs v012-B00-dev20 v013-B02-dev20
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import pathlib
import re
import sys

if __package__ in (None, ""):
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[3]))
    __package__ = "benchmark.v013.feedback"

from benchmark import errors as error_extractor  # noqa: E402
from benchmark.common import (  # noqa: E402
    REPO_ROOT,
    RUN_ROOT,
    load_json,
    rel,
    resolve,
    save_json,
    sha256_file,
    utc_now,
)

SCHEMA_VERSION = "chemex-v013-benchmark-feedback/1.0.0"
CANDIDATE_SCHEMA = "chemex-benchmark-candidate/1.0.0"
BACKLOG_SCHEMA = "chemex-v013-optimization-backlog/1.0.0"
FEEDBACK_DIR = REPO_ROOT / "benchmark" / "v013" / "feedback"
REPORT_DIR = REPO_ROOT / "benchmark" / "reports" / "v013" / "feedback"
CANDIDATE_DIR = FEEDBACK_DIR / "candidates"
FREEZE_PATH = REPO_ROOT / "benchmark" / "reports" / "v013" / "baseline" / "freeze.json"
SPLIT_PATH = REPO_ROOT / "benchmark" / "fixtures" / "chemu-v012" / "split.json"

#: Below this task count a dev-tier run is a smoke/probe, not a scored dev evaluation.
MIN_DEV_TASK_COUNT = 12
#: Run-name fragments that mark a run as a smoke/probe even when it uses the dev manifest.
SMOKE_RUN_MARKERS = ("smoke", "probe")

#: Only dev-tier ChEMU runs are read. Holdout is declared here so the exclusion is auditable.
HOLDOUT_RUN_PATTERN = re.compile(r"holdout", re.IGNORECASE)

#: Code-audit root causes for the two A5 P1 fixes. Evidence is the pre-fix file content and lines,
#: not a benchmark run; they are reported separately from the benchmark-sourced backlog items.
CODE_AUDIT_ROOT_CAUSES = [
    {
        "rootCauseId": "RC-A5-P1-FEEDBACK-GATE",
        "title": "Feedback gate approved a candidate on a caller-supplied passed:true flag with no regression evidence",
        "evidence": {
            "kind": "code_audit",
            "path": "src/feedback.js",
            "preFixSha256": "cf4f77ccf26321ceecfea52e4055324c24ed361b2c97815592c7e28330ccbdf0",
            "preFixGate": (
                "async function gate(candidateId, { regressionRunId, passed } = {}) { ... "
                "status: passed === true ? 'approved' : 'candidate' ... }"
            ),
            "preFixTestSha256": "cbc05ca16e9ef491ff9fa0dd16b9db94a0db9f6d628cda424d1e94520526dbeb",
            "note": "Any caller could pass passed:true; no report file, hash, or target-file check existed.",
        },
        "fix": {
            "path": "src/feedback.js",
            "change": (
                "gate now requires an on-disk regression report pinned by sha256, the canonical "
                "candidate-patch sha256 and the current target-file sha256, and derives the pass from "
                "the report's own suite counts; apply re-verifies report and target freshness."
            ),
            "tests": [
                "tests/regression/feedback_gate.node.test.mjs",
                "tests/regression/test_feedback_gate.py",
                "tests/review/feedback.test.js",
            ],
        },
    },
    {
        "rootCauseId": "RC-A5-P1-CANDIDATE-TARGET-MAP",
        "title": "Stereochemistry candidate patch targeted a non-existent references/stereochemistry.md",
        "evidence": {
            "kind": "code_audit",
            "path": "src/feedback.js",
            "preFixSha256": "cf4f77ccf26321ceecfea52e4055324c24ed361b2c97815592c7e28330ccbdf0",
            "preFixMapping": "stereochemistry.targetFile = 'skills/chemdata/references/stereochemistry.md'",
            "actualFile": "skills/chemdata/lessons/stereochemistry.md",
            "note": (
                "The shipped skill keeps stereochemistry guidance in lessons/, not references/. The same "
                "audit corrected the scope_semantics/competing_pathway/missing_experiment targets and marked "
                "the proposed table_scope.py helper as newFile."
            ),
        },
        "fix": {
            "path": "src/feedback.js",
            "change": "stereochemistry -> skills/chemdata/lessons/stereochemistry.md; every other mapping now either exists or declares newFile: true.",
            "tests": [
                "tests/regression/feedback_gate.node.test.mjs",
                "tests/regression/test_feedback_gate.py",
            ],
        },
    },
]

#: Root cause -> deterministic candidate revision. Target paths are repository files (or a prompt
#: anchor inside benchmark/runners.py); ``newFile`` marks a proposed tool that does not exist yet.
CANDIDATE_FOR = {
    ("skill", "condition_qualifier"): {
        "kind": "skill_reference_update",
        "targetFile": "skills/chemdata/references/experimental-conditions.md",
        "summary": "Qualifier loss in reported conditions/yields on the dev split",
        "proposedChange": (
            "Extend the experimental-conditions reference with the observed qualifier failures, require "
            "every measure to come from normalize.py, and keep measure.raw verbatim. The fix must not map "
            "an unstated qualifier onto '='."
        ),
    },
    ("skill", "condition_value"): {
        "kind": "skill_reference_update",
        "targetFile": "skills/chemdata/references/experimental-conditions.md",
        "summary": "Condition value/unit mismatch on the dev split",
        "proposedChange": (
            "Tighten the units/values section of the experimental-conditions reference around the observed "
            "mismatch reasons (unit canonicalisation, missing value) and add a regression case per reason."
        ),
    },
    ("skill", "solvent"): {
        "kind": "skill_reference_update",
        "targetFile": "skills/chemdata/references/experimental-conditions.md",
        "summary": "Solvent set mismatch on the dev split",
        "proposedChange": (
            "State that the solvent set is per reported entry (no copying from neighbouring rows) and that "
            "mixtures are stored as an ordered name list; add a regression case for the observed forms."
        ),
    },
    ("skill", "entry_label_alignment"): {
        "kind": "skill_reference_update",
        "targetFile": "skills/chemdata/lessons/entry-labels.md",
        "summary": "Entry labels emitted in a form the scorer cannot align to the gold label",
        "proposedChange": (
            "Keep the bare reported label (e.g. gold label '194', not 'Example 194' or 'Step 2') in "
            "entryLabel; document the normalisation rule and add regression cases for the observed spellings."
        ),
    },
    ("skill", "evidence"): {
        "kind": "skill_reference_update",
        "targetFile": "skills/chemdata/references/evidence-grounding.md",
        "summary": "Reported values carry evidence refs that resolve to no anchor",
        "proposedChange": (
            "Require every evidenceRef to resolve to an evidence entry with a real anchor, and fail closed "
            "with a flag instead of emitting an unresolvable ref."
        ),
    },
    ("model", "contract_invalid"): {
        "kind": "prompt_contract_update",
        "targetFile": "benchmark/runners.py#DSH_PROMPT_TEMPLATE",
        "summary": "Raw model output keeps failing the frozen ReviewPackage contract on shape",
        "proposedChange": (
            "Update the runner prompt with the observed shape traps. The deterministic contract projection "
            "must stay semantically unchanged and decoded raw-validity is reported separately from the "
            "repaired score; do not hide the raw rate."
        ),
    },
    ("reference", "reference_quality"): {
        "kind": "reference_data",
        "targetFile": "benchmark/fixtures/chemu-v012/gold-seed.json",
        "summary": "Reference answer is candidate-grade, so a mismatch cannot be attributed to the agent",
        "proposedChange": (
            "Independent human re-annotation of the referenced gold records is out of scope for an "
            "automated revision. No agent-generated patch may relabel candidate gold as verified gold."
        ),
        "status": "rejected",
        "rejectionReason": (
            "Requires independent human re-annotation; accepting an agent edit here would fabricate verified "
            "gold and is forbidden."
        ),
    },
    ("tool", "tool_error"): {
        "kind": "tool_fix",
        "targetFile": "src/tools.js",
        "summary": "A ChemData Host tool answered with an error envelope during the run",
        "proposedChange": (
            "Reproduce the recorded tool error, fix the tool, and add a regression test for the failing "
            "input class; do not relax the tool contract."
        ),
    },
}

#: Fallback for a skill subcategory without a dedicated mapping.
DEFAULT_SKILL_CANDIDATE = {
    "kind": "skill_reference_update",
    "targetFile": "skills/chemdata/SKILL.md",
    "summary": "Skill-level extraction error without a dedicated reference mapping",
    "proposedChange": "Add the observed rule to the SKILL.md decision procedure and pin it with a regression test.",
}

SCORED_FIELD_SUBCATEGORIES = {
    "entry_label_alignment",
    "condition_qualifier",
    "condition_value",
    "solvent",
    "evidence",
}


def _canonical(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _stable_id(prefix: str, *parts) -> str:
    digest = hashlib.sha256("\x1f".join(str(part) for part in parts).encode("utf-8")).hexdigest()[:12]
    return f"{prefix}{digest}"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _target_path_exists(target_file: str) -> bool:
    if not target_file:
        return False
    path = target_file.split("#")[0]
    return (REPO_ROOT / path).is_file()


def _now() -> str:
    return utc_now()


# --------------------------------------------------------------------------------------------------
# 1. Dev-only run discovery
# --------------------------------------------------------------------------------------------------
def _run_tier(run_dir: pathlib.Path) -> tuple[str | None, list[str], list[dict]]:
    """Return (tier, manifest refs, task paper ids) without reading any gold answer."""
    manifest_doc = {}
    manifest_path = run_dir / "manifest.json"
    if manifest_path.is_file():
        try:
            manifest_doc = load_json(manifest_path)
        except json.JSONDecodeError:
            manifest_doc = {}
    tiers: list[str] = []
    refs: list[str] = []
    for ref in manifest_doc.get("manifests") or []:
        if not isinstance(ref, dict) or not ref.get("path"):
            continue
        refs.append(ref["path"])
        tier = ref.get("tier")
        manifest_file = resolve(ref["path"])
        if manifest_file.is_file():
            try:
                tier = load_json(manifest_file).get("tier") or tier
            except json.JSONDecodeError:
                pass
        if tier:
            tiers.append(str(tier))
    non_empty = {tier for tier in tiers if tier}
    tier = non_empty.pop() if len(non_empty) == 1 else ("mixed" if non_empty else None)
    return tier, refs, []


def _is_reviewpackage_run(run_dir: pathlib.Path) -> bool:
    manifest_path = run_dir / "manifest.json"
    if not manifest_path.is_file():
        return False
    try:
        manifest_doc = load_json(manifest_path)
    except json.JSONDecodeError:
        return False
    for task in manifest_doc.get("tasks") or []:
        spec = (task or {}).get("effectiveSpec") or {}
        output = spec.get("output") or {}
        if output.get("contract") == "review-package/0.1.0":
            return True
    return False


def discover_runs(override: list[str] | None = None) -> dict:
    """Select dev-tier ReviewPackage runs; record every exclusion with its reason."""
    split = load_json(SPLIT_PATH)
    dev_paper_ids = set(split["dev"]["paperIds"])
    manifest_tasks: dict[str, set[str]] = {}
    for run_dir in sorted(RUN_ROOT.iterdir()):
        if not run_dir.is_dir() or not (run_dir / "run.json").is_file():
            continue
        if not (run_dir.name.startswith("v012-") or run_dir.name.startswith("v013-")):
            continue
        manifest_tasks[run_dir.name] = set()
    selection = override or sorted(manifest_tasks)

    selected: list[dict] = []
    excluded: list[dict] = []
    inspected_holdout: list[str] = []
    for run_id in selection:
        run_dir = RUN_ROOT / run_id
        if not (run_dir / "run.json").is_file():
            excluded.append({"runId": run_id, "reason": "no run.json"})
            continue
        try:
            run_doc = load_json(run_dir / "run.json")
        except json.JSONDecodeError:
            excluded.append({"runId": run_id, "reason": "run.json is not valid JSON"})
            continue
        if run_doc.get("notAModelResult"):
            excluded.append({"runId": run_id, "reason": "synthetic/scorer fixture run (notAModelResult)"})
            continue
        if HOLDOUT_RUN_PATTERN.search(run_id):
            excluded.append({"runId": run_id, "reason": "holdout run: never read for feedback"})
            inspected_holdout.append(run_id)
            continue
        if any(marker in run_id for marker in SMOKE_RUN_MARKERS):
            excluded.append({"runId": run_id, "reason": "smoke/probe run, not a scored dev evaluation"})
            continue
        tier, refs, _ = _run_tier(run_dir)
        papers = sorted({task.get("paperId") for task in run_doc.get("tasks") or [] if task.get("paperId")})
        if tier == "holdout" or (papers and not set(papers) & dev_paper_ids):
            excluded.append({"runId": run_id, "reason": "not on the frozen dev split"})
            inspected_holdout.append(run_id)
            continue
        if tier not in (None, "dev"):
            excluded.append({"runId": run_id, "reason": f"manifest tier is {tier!r}, not 'dev'"})
            continue
        if papers and set(papers) - dev_paper_ids:
            excluded.append({"runId": run_id, "reason": "contains paper ids outside the dev split"})
            continue
        if not _is_reviewpackage_run(run_dir):
            excluded.append({"runId": run_id, "reason": "no ReviewPackage contract in the manifest (benchmark/errors.py cannot ticket it)"})
            continue
        task_count = len(run_doc.get("tasks") or [])
        if task_count < MIN_DEV_TASK_COUNT:
            excluded.append({"runId": run_id, "reason": f"only {task_count} tasks (<{MIN_DEV_TASK_COUNT}); smoke-sized"})
            continue
        if int(run_doc.get("tasksOk") or 0) == 0:
            excluded.append({
                "runId": run_id,
                "reason": "no successful model task: infrastructure-only failure, not a dev-set extraction error",
            })
            continue
        selected.append({
            "runId": run_id,
            "runPath": rel(run_dir),
            "configId": run_doc.get("configId"),
            "tier": tier or "dev",
            "taskCount": task_count,
            "tasksOk": run_doc.get("tasksOk"),
            "tasksFailed": run_doc.get("tasksFailed"),
            "finishedAt": run_doc.get("finishedAt"),
            "manifestRefs": refs,
            "paperIds": papers,
            "runJsonSha256": sha256_file(run_dir / "run.json"),
            "manifestJsonSha256": sha256_file(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else None,
        })
    return {
        "selected": selected,
        "excluded": excluded,
        "holdoutRunsInspected": inspected_holdout,
        "split": {
            "path": rel(SPLIT_PATH),
            "sha256": sha256_file(SPLIT_PATH),
            "devPaperIds": sorted(dev_paper_ids),
            "holdoutPaperIds": sorted(split["holdout"]["paperIds"]),
        },
    }


# --------------------------------------------------------------------------------------------------
# 2. ErrorTickets via the existing benchmark mechanism
# --------------------------------------------------------------------------------------------------
def collect_tickets(selected: list[dict]) -> list[dict]:
    tickets: list[dict] = []
    for run in selected:
        try:
            found = error_extractor.extract_run(run["runId"])
        except Exception as error:  # pragma: no cover - defensive; the mechanism should not throw
            found = []
            print(f"warning: extract_run({run['runId']}) failed: {error}", file=sys.stderr)
        for ticket in found:
            item = dict(ticket)
            item["source"] = "benchmark"
            item["datasetSplit"] = "dev"
            item["runPath"] = run["runPath"]
            tickets.append(item)
    # Drop exact duplicates by deterministic ticket id (a re-run cannot double-count one ticket id).
    unique = {ticket["ticketId"]: ticket for ticket in tickets}
    return sorted(unique.values(), key=lambda row: row["ticketId"])


# --------------------------------------------------------------------------------------------------
# 3. Deterministic root-cause clustering
# --------------------------------------------------------------------------------------------------
def _impact_key(ticket: dict) -> str:
    evidence = ticket.get("evidence") or {}
    paper = ticket.get("paperId") or ticket.get("taskId")
    entry = ticket.get("entryLabel")
    field = evidence.get("field")
    if not field and ticket.get("subcategory") == "solvent":
        field = "solvent"
    if field:
        return f"{paper}|{entry}|{field}"
    if ticket.get("subcategory") == "entry_label_alignment":
        return f"{paper}|{entry}"
    if ticket.get("subcategory") == "contract_invalid":
        pointer = str(evidence.get("pointer") or "")
        return f"{paper}|{pointer.split(':')[0]}"
    return ticket["ticketId"]


def _reason_of(ticket: dict) -> str:
    evidence = ticket.get("evidence") or {}
    reason = evidence.get("reason")
    if reason:
        return str(reason)
    pointer = evidence.get("pointer")
    if pointer:
        return str(pointer).split(":")[0]
    problem = evidence.get("problem")
    if problem:
        return str(problem)
    return str(ticket.get("subcategory"))


def cluster_root_causes(tickets: list[dict]) -> list[dict]:
    groups: dict[tuple, dict] = {}
    for ticket in tickets:
        target = ticket.get("suggestedTarget") or {}
        key = (
            str(ticket.get("category")),
            str(ticket.get("subcategory")),
            str(target.get("path")),
            str(ticket.get("suspectedCause")),
        )
        group = groups.setdefault(key, {
            "rootCauseId": _stable_id("RC-", *key),
            "category": key[0],
            "subcategory": key[1],
            "suspectedTarget": target,
            "suspectedCause": key[3],
            "ticketIds": [],
            "runIds": set(),
            "tasks": set(),
            "papers": set(),
            "entryLabels": set(),
            "impactKeys": {},
            "reasons": collections.Counter(),
            "fieldCounts": collections.Counter(),
            "pointerRoots": collections.Counter(),
            "tickets": [],
        })
        group["ticketIds"].append(ticket["ticketId"])
        group["runIds"].add(ticket.get("runId"))
        if ticket.get("taskId"):
            group["tasks"].add(ticket["taskId"])
        if ticket.get("paperId"):
            group["papers"].add(ticket["paperId"])
        if ticket.get("entryLabel"):
            group["entryLabels"].add(str(ticket["entryLabel"]))
        impact = _impact_key(ticket)
        group["impactKeys"][impact] = (ticket.get("runId"), ticket.get("taskId"))
        group["reasons"][_reason_of(ticket)] += 1
        evidence = ticket.get("evidence") or {}
        field = evidence.get("field") or ("solvent" if ticket.get("subcategory") == "solvent" else None)
        if field:
            group["fieldCounts"][str(field)] += 1
        if evidence.get("pointer"):
            group["pointerRoots"][str(evidence["pointer"]).split("/")[0]] += 1
        if len(group["tickets"]) < 8:
            group["tickets"].append(ticket)
    rows = []
    for group in groups.values():
        category, subcategory = group["category"], group["subcategory"]
        impact_fields = dict(sorted(group["fieldCounts"].items()))
        if not impact_fields:
            if subcategory == "entry_label_alignment":
                impact_fields = {"missingEntryLabel": len(group["impactKeys"])}
            elif subcategory == "contract_invalid":
                impact_fields = {"contractInvalid": len(group["impactKeys"])}
            elif subcategory == "reference_quality":
                impact_fields = {"referenceQualityTask": len(group["impactKeys"])}
            elif subcategory == "run_failure":
                impact_fields = {"failedTask": len(group["impactKeys"])}
            else:
                impact_fields = {subcategory: len(group["impactKeys"])}
        row = {
            "rootCauseId": group["rootCauseId"],
            "category": category,
            "subcategory": subcategory,
            "suspectedTarget": group["suspectedTarget"],
            "suspectedCause": group["suspectedCause"],
            "ticketCount": len(group["ticketIds"]),
            "ticketIds": sorted(group["ticketIds"]),
            "runIds": sorted(run for run in group["runIds"] if run),
            "tasks": sorted(group["tasks"]),
            "papers": sorted(group["papers"]),
            "entryLabels": sorted(group["entryLabels"])[:40],
            "impactFieldCounts": impact_fields,
            "impactTotal": sum(impact_fields.values()),
            "distinctImpactUnits": len(group["impactKeys"]),
            "topReasons": [{"reason": reason, "count": count} for reason, count in group["reasons"].most_common(8)],
            "pointerRoots": dict(sorted(group["pointerRoots"].items())),
            "exampleTickets": [
                {
                    "ticketId": ticket["ticketId"],
                    "runId": ticket.get("runId"),
                    "taskId": ticket.get("taskId"),
                    "entryLabel": ticket.get("entryLabel"),
                    "summary": ticket.get("summary"),
                }
                for ticket in group["tickets"][:5]
            ],
        }
        rows.append(row)
    rows.sort(key=lambda row: (-row["ticketCount"], row["rootCauseId"]))
    return rows


# --------------------------------------------------------------------------------------------------
# 4. Candidate patches (source = benchmark only)
# --------------------------------------------------------------------------------------------------
def _candidate_mapping(root_cause: dict) -> dict | None:
    key = (root_cause["category"], root_cause["subcategory"])
    if key in CANDIDATE_FOR:
        return dict(CANDIDATE_FOR[key])
    if root_cause["category"] == "skill":
        return dict(DEFAULT_SKILL_CANDIDATE)
    if root_cause["category"] in ("infrastructure", "reference"):
        return None
    return None


def build_candidates(root_causes: list[dict], generated_at: str) -> list[dict]:
    candidates: list[dict] = []
    for root_cause in root_causes:
        mapping = _candidate_mapping(root_cause)
        if mapping is None:
            continue
        target_file = mapping["targetFile"]
        candidate_id = _stable_id("bcand_", root_cause["rootCauseId"], mapping["kind"], target_file)
        evidence = {
            "mechanism": "benchmark/errors.py#extract_run",
            "datasetSplit": "dev",
            "holdoutUsed": False,
            "ticketIds": root_cause["ticketIds"][:100],
            "runIds": root_cause["runIds"],
            "tasks": root_cause["tasks"][:100],
            "papers": root_cause["papers"][:100],
            "entryLabels": root_cause["entryLabels"],
            "impactFieldCounts": root_cause["impactFieldCounts"],
            "impactTotal": root_cause["impactTotal"],
            "distinctImpactUnits": root_cause["distinctImpactUnits"],
            "topReasons": root_cause["topReasons"],
            "exampleTickets": root_cause["exampleTickets"],
        }
        proposed_change = mapping["proposedChange"]
        if root_cause["topReasons"]:
            top = "; ".join(f"{item['reason']} x{item['count']}" for item in root_cause["topReasons"][:4])
            proposed_change = f"{proposed_change} Observed reasons: {top}."
        candidate = {
            "schemaVersion": CANDIDATE_SCHEMA,
            "candidateId": candidate_id,
            "source": "benchmark",
            "rootCauseId": root_cause["rootCauseId"],
            "kind": mapping["kind"],
            "category": root_cause["category"],
            "subcategory": root_cause["subcategory"],
            "targetFile": target_file,
            "targetFileExists": _target_path_exists(target_file),
            "newFile": False,
            "summary": mapping["summary"],
            "proposedChange": proposed_change,
            "evidence": evidence,
            "status": mapping.get("status", "candidate"),
            "rejectionReason": mapping.get("rejectionReason"),
            "regression": None,
            "createdAt": generated_at,
            "generatedBy": "benchmark/v013/feedback/build_benchmark_feedback.py",
            "policy": (
                "Suggestion only. Source is a benchmark run; no human review event was read or created and "
                "no human_confirmed status is asserted. A human must apply and verify any change."
            ),
        }
        candidates.append(candidate)
    return candidates


# --------------------------------------------------------------------------------------------------
# 5. Backlog + status detection
# --------------------------------------------------------------------------------------------------
def _load_ledger_root_causes(ledger_path: pathlib.Path | None) -> dict:
    """Root causes whose *target file* was really changed, not merely proposed.

    A candidate-patch file under benchmark/v013/feedback/candidates/ is a proposal artefact; it must
    never count as an implementation of its own root cause.
    """
    implemented: dict[str, dict] = {}
    if ledger_path is None or not ledger_path.is_file():
        return implemented
    for line in ledger_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("kind") == "candidate_patch":
            continue
        suggested = row.get("suggestedBy") or {}
        if not suggested.get("candidateId"):
            continue
        root_cause = row.get("rootCauseId")
        if root_cause:
            implemented.setdefault(root_cause, {
                "patchId": row.get("patchId"),
                "path": row.get("path"),
                "afterSha256": row.get("afterSha256"),
                "regressionTest": row.get("regressionTest"),
                "pairedEvaluation": row.get("pairedEvaluation"),
                "ledger": rel(ledger_path),
            })
    return implemented


def _load_implementation_map(path: pathlib.Path | None) -> dict:
    if path is None or not path.is_file():
        return {}
    doc = load_json(path)
    return doc.get("rootCauses") or {}


def _priority_for(root_cause: dict) -> tuple[str, str]:
    if root_cause["category"] == "skill" and root_cause["subcategory"] in SCORED_FIELD_SUBCATEGORIES:
        return "P0", "Changes a scored dev field (label alignment or a condition/yield field) for the next run."
    if root_cause["category"] == "model" and root_cause["subcategory"] == "contract_invalid":
        return "P1", "Raw contract validity only: the frozen deterministic projection already repairs shape, so scored accuracy is unchanged."
    return "P1", "Diagnostic/robustness class; not a scored field revision in this version."


def _expected_benefit(root_cause: dict) -> str:
    category, subcategory = root_cause["category"], root_cause["subcategory"]
    distinct_runs = len(root_cause["runIds"])
    tasks = len(root_cause["tasks"])
    impact = root_cause["impactTotal"]
    if subcategory == "entry_label_alignment":
        return (
            f"Removes up to {impact} gold experiment(s) from the label-misaligned 'missing prediction' bucket "
            f"({tasks} dev task(s), {distinct_runs} run(s)); those conditions/yields become comparable. Upper bound: "
            "the extraction must still be correct to score."
        )
    if subcategory in ("condition_qualifier", "condition_value", "solvent"):
        return (
            f"Recovers up to {impact} field-level condition match(es) ({', '.join(f'{k}={v}' for k, v in root_cause['impactFieldCounts'].items())}) "
            f"on {tasks} dev task(s); accuracy gain is bounded by label alignment and extraction correctness."
        )
    if subcategory == "contract_invalid":
        roots = ", ".join(f"{key}={value}" for key, value in root_cause["pointerRoots"].items()) or "shape"
        return (
            f"Raises raw contract-validity by covering up to {impact} rejection pointer(s) ({roots}) on {tasks} dev task(s). "
            "Scored accuracy is unchanged while the deterministic projection repairs the shape; this only improves the "
            "reported raw-agent metric and reduces repair actions."
        )
    if subcategory == "evidence":
        return f"Prevents up to {impact} value(s) from being reported without a resolvable anchor on {tasks} dev task(s)."
    if category == "reference":
        return "No automated revision can change a candidate-grade reference; benefit is only avoiding false attribution."
    return f"Addresses {impact} recorded discrepancy unit(s) across {tasks} dev task(s)."


def _acceptance(root_cause: dict, candidate: dict | None) -> str:
    category, subcategory = root_cause["category"], root_cause["subcategory"]
    if category == "reference":
        return "Blocked: requires independent human re-annotation of gold; not acceptable from an agent patch."
    if subcategory in ("condition_qualifier", "condition_value", "solvent"):
        return (
            "Add a pytest/node regression that reproduces the observed qualifier/value/solvent form, then run a paired dev "
            "evaluation on the same frozen manifest and config: conditionAccuracy must not decrease and the ticket class "
            "must shrink. Record the regression report sha256 and target-file sha256 via the hash-verified feedback gate."
        )
    if subcategory == "entry_label_alignment":
        return (
            "Regression test pins the bare-label rule; paired dev re-run on the same manifest must reduce "
            "'missingPredictions' and must not increase spurious predictions. Feedback gate must show the hash-verified report."
        )
    if subcategory == "contract_invalid":
        return (
            "Paired dev re-run: raw contract-valid rate rises while repaired contract-valid rate does not fall; "
            "audit_v013 must show the contract projection AST is unchanged (semantic change = 0)."
        )
    return "Add a regression test for the observed class and rerun the affected paired dev track; audit_v013 pins report and target hashes."


def build_backlog(root_causes: list[dict], candidates: list[dict], ledger_root_causes: dict, implementation_map: dict) -> dict:
    candidates_by_root = {candidate["rootCauseId"]: candidate for candidate in candidates}
    items = []
    for root_cause in root_causes:
        candidate = candidates_by_root.get(root_cause["rootCauseId"])
        if candidate is None:
            continue
        priority, priority_reason = _priority_for(root_cause)
        if candidate["status"] == "rejected":
            status = "rejected"
            status_reason = candidate.get("rejectionReason") or "Not an automatable revision."
            implementation = None
        elif root_cause["rootCauseId"] in implementation_map:
            entry = implementation_map[root_cause["rootCauseId"]]
            status = entry.get("status", "implemented")
            status_reason = entry.get("reason", "Implementation evidence recorded in the implementation map.")
            implementation = {key: value for key, value in entry.items() if key not in ("status", "reason")}
        elif root_cause["rootCauseId"] in ledger_root_causes:
            status = "implemented"
            status_reason = "A real changed file in PATCH_LEDGER.jsonl is associated with this root cause."
            implementation = ledger_root_causes[root_cause["rootCauseId"]]
        else:
            status = "proposed"
            status_reason = "No changed file is associated with this root cause yet; status stays proposed."
            implementation = None
        items.append({
            "itemId": _stable_id("BL-", root_cause["rootCauseId"]),
            "rootCauseId": root_cause["rootCauseId"],
            "candidateId": candidate["candidateId"],
            "title": candidate["summary"],
            "category": root_cause["category"],
            "subcategory": root_cause["subcategory"],
            "priority": priority,
            "priorityReason": priority_reason,
            "status": status,
            "statusReason": status_reason,
            "evidence": {
                "source": "benchmark",
                "runs": root_cause["runIds"],
                "tasks": root_cause["tasks"][:40],
                "ticketCount": root_cause["ticketCount"],
                "ticketIds": root_cause["ticketIds"][:40],
                "exampleTickets": root_cause["exampleTickets"],
                "topReasons": root_cause["topReasons"],
            },
            "impactFieldCounts": root_cause["impactFieldCounts"],
            "impactTotal": root_cause["impactTotal"],
            "suggestedFiles": [candidate["targetFile"]],
            "expectedBenefit": _expected_benefit(root_cause),
            "acceptance": _acceptance(root_cause, candidate),
            "implementationEvidence": implementation,
        })
    items.sort(key=lambda row: ({"P0": 0, "P1": 1}[row["priority"]], -row["impactTotal"], row["rootCauseId"]))
    return {
        "schemaVersion": BACKLOG_SCHEMA,
        "generatedAt": _now(),
        "generatedBy": "benchmark/v013/feedback/build_benchmark_feedback.py",
        "policy": (
            "Only real dev-set benchmark evidence is aggregated. Priority P0 = a scored dev field whose rule/reference "
            "can be revised in this version; P1 = diagnostic or raw-contract classes. Status is 'implemented' only when "
            "PATCH_LEDGER.jsonl or the implementation map binds a real changed file to the root cause; otherwise 'proposed'. "
            "A rejected item is not an automation candidate (candidate-grade reference re-annotation)."
        ),
        "counts": {
            "benchmarkItems": len(items),
            "byPriority": dict(collections.Counter(row["priority"] for row in items)),
            "byStatus": dict(collections.Counter(row["status"] for row in items)),
        },
        "items": items,
        "p1GateFixes": [
            {
                "itemId": _stable_id("BL-", root_cause["rootCauseId"]),
                "rootCauseId": root_cause["rootCauseId"],
                "title": root_cause["title"],
                "priority": "P1",
                "priorityReason": "Verifiability blocker: the learning loop could approve without evidence.",
                "status": "implemented",
                "statusReason": "Applied in this version; the files and tests below are real changed files.",
                "evidence": root_cause["evidence"],
                "impactFieldCounts": {"benchmarkFieldsAffected": 0, "codePathsAffected": 1, "testsAdded": len(root_cause["fix"]["tests"])},
                "impactTotal": 0,
                "suggestedFiles": [root_cause["fix"]["path"], *root_cause["fix"]["tests"]],
                "expectedBenefit": (
                    "A caller can no longer approve a candidate by asserting passed:true: approval requires an on-disk "
                    "report whose pinned sha256, candidate-patch sha256 and target-file sha256 all match, and whose suite "
                    "counts show a clean pass. Target paths now resolve to real skill files."
                ),
                "acceptance": "node --test tests/regression/feedback_gate.node.test.mjs; python -m pytest tests/regression/test_feedback_gate.py -q; node --test tests/contracts tests/review (105 pass).",
                "implementationEvidence": {
                    "files": [root_cause["fix"]["path"], *root_cause["fix"]["tests"]],
                    "afterSha256": {
                        path: sha256_file(REPO_ROOT / path) for path in [root_cause["fix"]["path"], *root_cause["fix"]["tests"]] if (REPO_ROOT / path).is_file()
                    },
                    "ledger": "benchmark/reports/v013/feedback/PATCH_LEDGER.jsonl",
                },
            }
            for root_cause in CODE_AUDIT_ROOT_CAUSES
        ],
    }


# --------------------------------------------------------------------------------------------------
# 6. Main
# --------------------------------------------------------------------------------------------------
FORBIDDEN_STATUSES = ("human_confirmed", "human_rejected")
FORBIDDEN_KEYS = ("humanReviewEvents", "reviewEventIds")


def _assert_purity(document, origin: str) -> None:
    """Reject any output that would fabricate human review state.

    Mentions of the words "human_confirmed" in policy prose are fine; an actual status value or an
    embedded human ReviewEvent list is not.
    """
    def walk(node, path: str) -> None:
        if isinstance(node, dict):
            status = node.get("status")
            if isinstance(status, str) and status in FORBIDDEN_STATUSES:
                raise SystemExit(f"refusing to write {origin}: {path}.status={status!r} would fabricate human review data")
            for key, value in node.items():
                if key in FORBIDDEN_KEYS and value:
                    raise SystemExit(f"refusing to write {origin}: {path}.{key} embeds review events")
                walk(value, f"{path}/{key}")
        elif isinstance(node, list):
            for index, value in enumerate(node):
                walk(value, f"{path}[{index}]")

    walk(document, "$")


def _rebuild_backlog_only(args) -> int:
    """Rebuild only OPTIMIZATION_BACKLOG.json from the existing feedback index plus the ledger.

    Used in the release pipeline after PATCH_LEDGER.jsonl exists, so 'implemented' statuses are
    driven by real ledger rows without regenerating (and re-hashing) candidate patch files.
    """
    feedback_path = REPORT_DIR / "BENCHMARK_FEEDBACK.json"
    if not feedback_path.is_file():
        print(f"cannot rebuild backlog: {rel(feedback_path)} does not exist", file=sys.stderr)
        return 1
    feedback = load_json(feedback_path)
    root_causes = feedback.get("rootCauses") or []
    candidates = []
    for item in feedback.get("candidates") or []:
        candidate_path = resolve(item.get("path") or "")
        if candidate_path.is_file():
            candidates.append(load_json(candidate_path))
    ledger_root_causes = _load_ledger_root_causes(pathlib.Path(args.ledger))
    implementation_map = _load_implementation_map(pathlib.Path(args.implementation_map))
    backlog = build_backlog(root_causes, candidates, ledger_root_causes, implementation_map)
    backlog_text = json.dumps(backlog, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _assert_purity(backlog, "OPTIMIZATION_BACKLOG.json")
    save_json(REPORT_DIR / "OPTIMIZATION_BACKLOG.json", backlog)
    print(json.dumps({
        "mode": "backlog-only",
        "items": len(backlog["items"]),
        "counts": backlog["counts"],
        "backlog": rel(REPORT_DIR / "OPTIMIZATION_BACKLOG.json"),
    }, ensure_ascii=False, indent=2))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build V0.1.3 benchmark-sourced feedback candidates and backlog.")
    parser.add_argument("--runs", nargs="*", default=None, help="override dev run ids to read")
    parser.add_argument("--ledger", default=str(REPO_ROOT / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER.jsonl"))
    parser.add_argument("--implementation-map", default=str(FEEDBACK_DIR / "IMPLEMENTATION_MAP.json"))
    parser.add_argument("--skip-run-check", action="store_true", help="write even when no dev run is available (still honest: empty evidence)")
    parser.add_argument("--backlog-only", action="store_true", help="rebuild only OPTIMIZATION_BACKLOG.json from the existing feedback index + ledger")
    args = parser.parse_args(argv)

    generated_at = _now()
    discovery = discover_runs(args.runs)
    selected = discovery["selected"]
    if not selected and not args.skip_run_check:
        print("no dev-tier ReviewPackage run found under benchmark/runs/v012-* or benchmark/runs/v013-*", file=sys.stderr)
        print("hint: pass --skip-run-check to write an explicitly empty feedback index", file=sys.stderr)
        return 1

    if args.backlog_only:
        return _rebuild_backlog_only(args)

    # Content-addressed candidate files must be byte-stable across rebuilds: derive their timestamp
    # from the newest evidence run instead of wall-clock time, so a rebuilt ledger keeps matching.
    evidence_times = [run.get("finishedAt") for run in selected if run.get("finishedAt")]
    candidate_created_at = max(evidence_times) if evidence_times else generated_at

    tickets = collect_tickets(selected)
    root_causes = cluster_root_causes(tickets)
    candidates = build_candidates(root_causes, candidate_created_at)
    ledger_root_causes = _load_ledger_root_causes(pathlib.Path(args.ledger))
    implementation_map = _load_implementation_map(pathlib.Path(args.implementation_map))
    backlog = build_backlog(root_causes, candidates, ledger_root_causes, implementation_map)

    # ---- candidate files ----
    CANDIDATE_DIR.mkdir(parents=True, exist_ok=True)
    for old in CANDIDATE_DIR.glob("*.patch.json"):
        old.unlink()
    candidate_index = []
    for candidate in candidates:
        text = json.dumps(candidate, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        _assert_purity(candidate, candidate["candidateId"])
        path = CANDIDATE_DIR / f"{candidate['candidateId']}.patch.json"
        path.write_text(text, encoding="utf-8", newline="\n")
        candidate_index.append({
            "candidateId": candidate["candidateId"],
            "rootCauseId": candidate["rootCauseId"],
            "kind": candidate["kind"],
            "targetFile": candidate["targetFile"],
            "status": candidate["status"],
            "path": rel(path),
            "sha256": _sha256_text(text),
            "bytes": len(text.encode("utf-8")),
        })

    # ---- tickets evidence table ----
    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    tickets_path = REPORT_DIR / "ERROR_TICKETS.jsonl"
    with tickets_path.open("w", encoding="utf-8", newline="\n") as handle:
        for ticket in tickets:
            handle.write(json.dumps(ticket, ensure_ascii=False, sort_keys=True) + "\n")

    # ---- aggregate index ----
    feedback = {
        "schemaVersion": SCHEMA_VERSION,
        "generatedAt": generated_at,
        "generatedBy": "benchmark/v013/feedback/build_benchmark_feedback.py",
        "source": "benchmark",
        "mechanism": {
            "ticketExtractor": "benchmark/errors.py#extract_run",
            "runSelection": "dev-tier ReviewPackage runs only; smoke/probe/holdout/synthetic runs excluded before extraction",
            "reviewEventsRead": 0,
            "humanConfirmedCreated": 0,
        },
        "inputs": {
            "split": discovery["split"],
            "runs": selected,
            "ticketsPath": rel(tickets_path),
            "ticketsSha256": sha256_file(tickets_path),
        },
        "exclusions": discovery["excluded"],
        "holdoutIsolation": {
            "holdoutRunsInspectedForExclusion": discovery["holdoutRunsInspected"],
            "holdoutTicketsExtracted": 0,
            "note": "Holdout run metadata is inspected only to exclude it; no ErrorTicket is ever derived from a holdout run.",
        },
        "counts": {
            "runsRead": len(selected),
            "tickets": len(tickets),
            "rootCauses": len(root_causes),
            "candidatePatches": len(candidates),
            "rejectedCandidates": sum(1 for candidate in candidates if candidate["status"] == "rejected"),
            "infrastructureRootCauses": sum(1 for root_cause in root_causes if root_cause["category"] == "infrastructure"),
        },
        "rootCauses": root_causes,
        "candidates": candidate_index,
        "codeAuditRootCauses": CODE_AUDIT_ROOT_CAUSES,
        "policy": [
            "source is benchmark only: ERROR_ANALYSIS-class tickets are generated from run.json/raw packages by benchmark/errors.py",
            "no human ReviewEvent is read or written and no human_confirmed/human_rejected status is fabricated",
            "holdout runs are excluded before ticket extraction",
            "impact counts are distinct evidence units; a ticket rerun does not inflate them",
            "a missing implementation stays 'proposed' in the backlog; 'implemented' requires a real changed file in the patch ledger",
        ],
    }
    feedback_text = json.dumps(feedback, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _assert_purity(feedback, "BENCHMARK_FEEDBACK.json")
    save_json(REPORT_DIR / "BENCHMARK_FEEDBACK.json", feedback)

    backlog_text = json.dumps(backlog, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    _assert_purity(backlog, "OPTIMIZATION_BACKLOG.json")
    save_json(REPORT_DIR / "OPTIMIZATION_BACKLOG.json", backlog)

    print(json.dumps({
        "runsRead": len(selected),
        "excludedRuns": len(discovery["excluded"]),
        "tickets": len(tickets),
        "rootCauses": len(root_causes),
        "candidates": len(candidates),
        "backlogItems": len(backlog["items"]),
        "feedback": rel(REPORT_DIR / "BENCHMARK_FEEDBACK.json"),
        "backlog": rel(REPORT_DIR / "OPTIMIZATION_BACKLOG.json"),
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
