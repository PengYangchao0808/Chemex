"""Turn benchmark failures into ErrorTickets — the deterministic half of the feedback loop.

The V0.1.1 acceptance goal is not a feature: it is a repeatable path from *observed error* to
*Skill/Tool revision* that is provable afterwards. This module is the first half of that path. It
reads finished runs and emits one `ErrorTicket` per distinct, evidence-backed discrepancy, with a
deterministic category and a concrete revision target.

    python benchmark/errors.py --runs B02 B01 B00 --out ERROR_ANALYSIS.jsonl
    python benchmark/errors.py --out ERROR_ANALYSIS.jsonl            # every run with scores

Categories (the brief's attribution axis) and how one is chosen — never guessed:

    infrastructure  the environment failed: timeout, missing credential, unroutable model,
                    blocked config, crash. Not a model result at all.
    tool            a ChemData Host tool answered with its own error envelope, or a declared
                    tool was unavailable during the run.
    reference       the *reference answer* is the problem: gold value unparseable / ambiguous /
                    candidate-only, so a mismatch cannot be attributed to the agent.
    skill           the mismatch is covered by an existing `skills/chemdata/references/*.md` or
                    `lessons/*.md` document, so the fix target is that document (or a new
                    regression test around it).
    model           a mismatch no existing reference covers: a capability limit of the model /
                    prompt, recorded for the report, not silently promoted to a Skill edit.

Every ticket carries `evidence` (the exact values on both sides), `suspectedCause`, a
`suggestedTarget`, and `status: "open"`. Closing one requires a revision plus a regression test;
that state lives in REGRESSION_REPORT.json, not here.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow `python benchmark/errors.py`
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    __package__ = "benchmark"

from benchmark import validate  # noqa: E402
from benchmark.adapters import reviewpackage_to_gold as r2g  # noqa: E402
from benchmark.common import REPO_ROOT, RUN_ROOT, load_json, rel, resolve, save_json, utc_now  # noqa: E402
from benchmark.scorers import fields as field_scorer  # noqa: E402

TICKET_VERSION = "error-ticket/0.1.0"

# Which existing Skill document owns which discrepancy class. This table is the *only* place the
# error-to-skill mapping is encoded; updating a Skill therefore means updating this table and the
# Skill file together, and the regression suite checks both sides exist.
SKILL_OWNERS = {
    "condition_qualifier": "skills/chemdata/references/experimental-conditions.md",
    "condition_value": "skills/chemdata/references/experimental-conditions.md",
    "condition_inheritance": "skills/chemdata/lessons/condition-inheritance.md",
    "solvent": "skills/chemdata/references/experimental-conditions.md",
    "yield_qualifier": "skills/chemdata/lessons/extraction-errors.md",
    "yield_value": "skills/chemdata/references/textual-extraction.md",
    "stereo": "skills/chemdata/lessons/stereochemistry.md",
    "evidence": "skills/chemdata/references/evidence-grounding.md",
    "reaction_association": "skills/chemdata/references/reaction-association.md",
    "rgroup": "skills/chemdata/references/rgroup-reconstruction.md",
    "entity": "skills/chemdata/references/textual-extraction.md",
}

# Contract-shape failures are a prompt/skill-contract problem, not a chemistry one: the contract is
# stated in both the skill and the runner prompt, so the target is the prompt that was actually used.
PROMPT_OWNER = "benchmark/runners.py#DSH_PROMPT_TEMPLATE"

MAX_TICKETS_PER_TASK = 12


def _stable_id(*parts: str) -> str:
    digest = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()[:12]
    return f"ET-{digest}"


def _ticket(run_id: str, task_id: str, paper_id, category: str, subcategory: str, severity: str, summary: str,
            evidence: dict, suspected_cause: str, target_kind: str, target_path: str | None, entry_label=None) -> dict:
    return {
        "schemaVersion": TICKET_VERSION,
        "ticketId": _stable_id(run_id, task_id, subcategory, str(entry_label), summary[:120]),
        "createdAt": utc_now(),
        "runId": run_id,
        "taskId": task_id,
        "paperId": paper_id,
        "entryLabel": entry_label,
        "category": category,
        "subcategory": subcategory,
        "severity": severity,
        "summary": summary,
        "evidence": evidence,
        "suspectedCause": suspected_cause,
        "suggestedTarget": {"kind": target_kind, "path": target_path},
        "status": "open",
        "regressionTest": None,
    }


INFRA_ERROR_KINDS = {"timeout", "runner_unavailable", "config_blocked", "exception", "command_failed"}
TOOL_ERROR_CODES = {"python_unavailable", "spawn_failed", "provider_not_configured", "tool_error", "unavailable"}


def _classify_infra(task: dict) -> tuple[str, str]:
    """Return (subcategory, severity) for a task that did not produce a package."""
    error_kind = task.get("errorKind") or ""
    error = str(task.get("error") or "")
    if "MISSING_CREDENTIAL" in error or "no credential" in error.lower():
        return "credential", "blocker"
    if error_kind == "timeout":
        return "timeout", "major"
    if error_kind == "runner_unavailable":
        return "runner_unavailable", "blocker"
    if error_kind == "invalid_json":
        return "invalid_json", "major"
    if error_kind == "invalid_contract":
        return "contract_invalid", "major"
    if error_kind in TOOL_ERROR_CODES:
        return "tool_error", "major"
    return "run_failure", "major"


def _tool_errors_in_events(events: list[dict]) -> list[dict]:
    """Extract tool-level error envelopes from recorded run events (best effort, never invented)."""
    found = []
    for event in events or []:
        text = json.dumps(event, ensure_ascii=False) if isinstance(event, (dict, list)) else str(event)
        if '"ok":false' in text.replace(" ", "") or '"ok": false' in text:
            try:
                payload = event if isinstance(event, dict) else json.loads(text)
            except json.JSONDecodeError:
                continue
            found.append({"eventType": (payload or {}).get("type"), "snippet": text[:600]})
    return found[:3]


def _gold_reference_problems(gold: dict) -> list[str]:
    """Reference-side problems that make an agent mismatch unattributable."""
    problems = []
    if gold.get("status") not in ("verified_gold",):
        problems.append(f"gold status is {gold.get('status')!r}, not verified gold")
    if gold.get("sourceVerified") is False:
        problems.append("gold.sourceVerified is false: values were imported, not re-checked against the source")
    unlabeled = gold.get("unlabeledRows") or []
    if unlabeled:
        problems.append(f"{len(unlabeled)} unlabeled row(s) exist in the workbook")
    return problems


def _yield_subcategory(gold_y: dict, pred_y: dict, reason: str) -> str:
    gold_qual = (gold_y.get("qualifier") or "").lower()
    pred_qual = (pred_y.get("qualifier") or "").lower()
    if gold_qual != pred_qual:
        return "yield_qualifier"
    if gold_y.get("value") is None and (pred_y.get("value") is not None):
        return "yield_value"
    if "operator" in reason or "value" in reason:
        return "yield_value"
    return "yield_qualifier"


def extract_task_tickets(run_id: str, record: dict, package: dict | None, gold: dict | None, gold_ref: str | None, paper_id: str | None) -> list[dict]:
    tickets: list[dict] = []
    task_id = record.get("taskId")
    status = record.get("status")

    # 1. The run produced nothing / failed for environmental reasons.
    if package is None:
        subcategory, severity = _classify_infra(record)
        category = "infrastructure"
        target_kind, target_path = "infrastructure", None
        if subcategory in ("invalid_json", "contract_invalid"):
            category, target_kind, target_path = "model", "prompt", PROMPT_OWNER
        elif subcategory == "tool_error":
            category, target_kind, target_path = "tool", "tool", "src/tools.js"
        tickets.append(
            _ticket(
                run_id, task_id, paper_id, category, subcategory, severity,
                f"task produced no ReviewPackage ({record.get('errorKind') or status})",
                {"errorKind": record.get("errorKind"), "error": record.get("error"), "attempts": record.get("attempts")},
                "the runner or the model did not deliver a package for this task",
                target_kind, target_path,
            )
        )
        return tickets

    # 2. Contract violations are listed individually: each has its own json pointer.
    contract_errors = validate.validate_review_package(package)
    for pointer in contract_errors[:4]:
        tickets.append(
            _ticket(
                run_id, task_id, paper_id, "model", "contract_invalid", "major",
                f"ReviewPackage fails the frozen contract at {pointer}",
                {"pointer": pointer, "contract": "review-package/0.1.0"},
                "the package shape diverged from the contract the prompt states",
                "prompt", PROMPT_OWNER,
            )
        )

    # 3. Tool error envelopes that were surfaced to the model during the run.
    for tool_error in _tool_errors_in_events(record.get("events") or []):
        tickets.append(
            _ticket(
                run_id, task_id, paper_id, "tool", "tool_error", "minor",
                "a ChemData Host tool answered with an error envelope during the run",
                tool_error,
                "a tool call failed, so the model had to proceed without that capability",
                "tool", "src/tools.js",
            )
        )

    if gold is None:
        tickets.append(
            _ticket(
                run_id, task_id, paper_id, "reference", "reference_missing", "blocker",
                "no usable reference answer for this task",
                {"goldRef": gold_ref},
                "the task cannot be scored without a reference",
                "reference_data", gold_ref,
            )
        )
        return tickets

    if gold_ref:
        for problem in _gold_reference_problems(gold)[:2]:
            tickets.append(
                _ticket(
                    run_id, task_id, paper_id, "reference", "reference_quality", "minor",
                    f"reference quality note: {problem}",
                    {"goldRef": gold_ref, "problem": problem},
                    "the reference itself is candidate-grade, so mismatches may be the reference's fault",
                    "reference_data", gold_ref,
                )
            )

    # 4. Field-level comparison against the reference answer.
    pred_records = r2g.reviewpackage_to_gold_records(package)
    gold_records = r2g.gold_seed_to_records(gold, paper_id) if paper_id else []
    gold_by_key = {record_["key"]: record_ for record_ in gold_records}
    pred_by_key = {record_["key"]: record_ for record_ in pred_records}

    for key, gold_record in sorted(gold_by_key.items()):
        entry_label = gold_record.get("entry")
        pred_record = pred_by_key.get(key)
        if pred_record is None:
            tickets.append(
                _ticket(
                    run_id, task_id, paper_id, "skill", "entry_label_alignment", "major",
                    f"gold experiment {entry_label} has no prediction under the same entry label",
                    {"key": key, "goldConditions": gold_record.get("conditions"), "goldYields": gold_record.get("yields"),
                     "predictionKeys": sorted(pred_by_key)},
                    "the extracted label did not match the reference label, so an extraction that exists is scored as missing",
                    "skill_reference", SKILL_OWNERS["reaction_association"],
                    entry_label,
                )
            )
            continue
        coverage = pred_record.get("evidence", {}).get("conditionEvidence", {})
        if coverage.get("unresolvableRefs"):
            tickets.append(
                _ticket(
                    run_id, task_id, paper_id, "skill", "evidence", "minor",
                    f"experiment {entry_label} reports {coverage['unresolvableRefs']} evidence ref(s) that resolve to no anchor",
                    {"key": key, "evidence": coverage},
                    "values were reported without a resolvable source anchor",
                    "skill_reference", SKILL_OWNERS["evidence"],
                    entry_label,
                )
            )
        for field in ("temperature", "time", "concentration"):
            equal, reason = field_scorer.condition_equal(field, gold_record["conditions"], pred_record["conditions"])
            if not equal:
                subcategory = "condition_qualifier" if ("operator" in reason or "unit" in reason) else "condition_value"
                tickets.append(
                    _ticket(
                        run_id, task_id, paper_id, "skill", subcategory, "major",
                        f"{field} mismatch on experiment {entry_label}: {reason}",
                        {"key": key, "field": field, "gold": gold_record["conditions"].get(field),
                         "prediction": pred_record["conditions"].get(field), "reason": reason},
                        "the reported condition was normalised or qualified differently from the reference",
                        "skill_reference", SKILL_OWNERS[subcategory] if subcategory in SKILL_OWNERS else SKILL_OWNERS["condition_value"],
                        entry_label,
                    )
                )
        equal, reason = field_scorer.solvent_equal(gold_record["conditions"].get("solvent") or [], pred_record["conditions"].get("solvent") or [])
        if not equal:
            tickets.append(
                _ticket(
                    run_id, task_id, paper_id, "skill", "solvent", "minor",
                    f"solvent mismatch on experiment {entry_label}: {reason}",
                    {"key": key, "gold": gold_record["conditions"].get("solvent"), "prediction": pred_record["conditions"].get("solvent")},
                    "the solvent set was reported differently from the reference",
                    "skill_reference", SKILL_OWNERS["solvent"],
                    entry_label,
                )
            )
        gold_yields = [y for y in gold_record.get("yields") or []]
        pred_yields = [y for y in pred_record.get("yields") or []]
        matched_gold: set[int] = set()
        for index, pred_y in enumerate(pred_yields):
            hit = None
            for g_index, gold_y in enumerate(gold_yields):
                if g_index in matched_gold:
                    continue
                equal, reason = field_scorer.yield_matches(gold_y, pred_y)
                if equal:
                    hit = g_index
                    break
            if hit is None:
                reason = "no matching gold yield left (value/operator/scope differ)"
                tickets.append(
                    _ticket(
                        run_id, task_id, paper_id, "skill", "yield_value", "major",
                        f"yield mismatch on experiment {entry_label}: {reason}",
                        {"key": key, "prediction": pred_y, "goldYields": gold_yields},
                        "a reported yield did not match the reference in value, operator, unit or scope",
                        "skill_reference", SKILL_OWNERS["yield_value"],
                        entry_label,
                    )
                )
            else:
                matched_gold.add(hit)
        for g_index, gold_y in enumerate(gold_yields):
            if g_index in matched_gold:
                continue
            if not pred_yields:
                subcategory = "yield_qualifier"
            else:
                subcategory = _yield_subcategory(gold_y, pred_yields[0], "value")
            tickets.append(
                _ticket(
                    run_id, task_id, paper_id, "skill", subcategory, "major",
                    f"reference yield {gold_y.get('raw')!r} was not reproduced on experiment {entry_label}",
                    {"key": key, "gold": gold_y, "predictions": pred_yields},
                    "the yield observation was dropped or the qualifier was lost",
                    "skill_reference", SKILL_OWNERS.get(subcategory, SKILL_OWNERS["yield_qualifier"]),
                    entry_label,
                )
            )
    return tickets[:MAX_TICKETS_PER_TASK]


def load_run_bundle(run_id: str, out_root: Path = RUN_ROOT) -> dict | None:
    run_dir = Path(run_id)
    if not (run_dir.is_dir() and (run_dir / "run.json").is_file()):
        run_dir = out_root / run_id
    if not (run_dir / "run.json").is_file():
        return None
    run_doc = load_json(run_dir / "run.json")
    manifest_doc = load_json(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else {}
    gold_by_task: dict[str, dict] = {}
    for ref in manifest_doc.get("manifests") or []:
        manifest_path = resolve(ref["path"])
        if not manifest_path.is_file():
            continue
        manifest = load_json(manifest_path)
        gold_ref = manifest.get("goldRef")
        gold = load_json(resolve(gold_ref)) if gold_ref else None
        for task_id, meta in (manifest.get("taskMeta") or {}).items():
            gold_ref = (meta or {}).get("goldRef") or gold_ref
            gold_by_task[task_id] = {"gold": load_json(resolve(gold_ref)) if gold_ref else None, "goldRef": gold_ref}
    return {"runId": run_id, "runDir": run_dir, "run": run_doc, "manifest": manifest_doc, "goldByTask": gold_by_task}


def extract_run(run_id: str, out_root: Path = RUN_ROOT) -> list[dict]:
    bundle = load_run_bundle(run_id, out_root)
    if bundle is None:
        return []
    run_doc = bundle["run"]
    if run_doc.get("notAModelResult"):
        # A synthetic fixture run exercises the scorers; its injected errors are documented by the
        # generator script, not tickets about agent behaviour.
        return []
    tickets: list[dict] = []
    for record in run_doc.get("tasks") or []:
        task_id = record.get("taskId")
        raw_path = bundle["runDir"] / "raw" / f"{task_id}.json"
        package = None
        events = None
        if raw_path.is_file():
            try:
                raw = load_json(raw_path)
            except json.JSONDecodeError:
                raw = {}
            package = raw.get("reviewPackage")
            events = raw.get("events")
            record = {**record, "events": events}
        gold_entry = bundle["goldByTask"].get(task_id) or {}
        tickets.extend(
            extract_task_tickets(
                run_id,
                record,
                package,
                gold_entry.get("gold"),
                gold_entry.get("goldRef"),
                record.get("paperId") or (bundle["manifest"].get("tasks") and next(
                    (task.get("paperId") for task in bundle["manifest"]["tasks"] if task.get("taskId") == task_id), None)),
            )
        )
    return tickets


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract ErrorTickets from finished benchmark runs.")
    parser.add_argument("--runs", nargs="*", default=None, help="run ids (default: every run under benchmark/runs)")
    parser.add_argument("--out", default="ERROR_ANALYSIS.jsonl")
    parser.add_argument("--summary", default="benchmark/reports/error-summary.json")
    args = parser.parse_args(argv)

    if args.runs:
        run_ids = list(args.runs)
    else:
        run_ids = sorted(path.name for path in RUN_ROOT.iterdir() if (path / "run.json").is_file()) if RUN_ROOT.is_dir() else []
    tickets: list[dict] = []
    per_run = {}
    for run_id in run_ids:
        found = extract_run(run_id)
        per_run[run_id] = len(found)
        tickets.extend(found)

    out_path = Path(args.out)
    if not out_path.is_absolute():
        out_path = REPO_ROOT / out_path
    with out_path.open("w", encoding="utf-8", newline="\n") as handle:
        for ticket in tickets:
            handle.write(json.dumps(ticket, ensure_ascii=False, sort_keys=True) + "\n")

    counts: dict[str, int] = {}
    subcats: dict[str, int] = {}
    for ticket in tickets:
        counts[ticket["category"]] = counts.get(ticket["category"], 0) + 1
        subcats[ticket["subcategory"]] = subcats.get(ticket["subcategory"], 0) + 1
    targets: dict[str, int] = {}
    for ticket in tickets:
        path = (ticket.get("suggestedTarget") or {}).get("path") or "(none)"
        targets[path] = targets.get(path, 0) + 1
    summary = {
        "schemaVersion": TICKET_VERSION,
        "generatedAt": utc_now(),
        "generatedBy": "benchmark/errors.py",
        "runs": per_run,
        "ticketCount": len(tickets),
        "byCategory": dict(sorted(counts.items())),
        "bySubcategory": dict(sorted(subcats.items())),
        "bySuggestedTarget": dict(sorted(targets.items(), key=lambda item: (-item[1], item[0]))),
        "output": rel(out_path),
        "note": "Synthetic fixture runs are excluded: their injected errors are scorer self-tests, not agent behaviour.",
    }
    summary_path = Path(args.summary)
    if not summary_path.is_absolute():
        summary_path = REPO_ROOT / summary_path
    save_json(summary_path, summary)
    print(f"error tickets: {len(tickets)} from {len(per_run)} run(s) -> {rel(out_path)}")
    for category, count in sorted(counts.items()):
        print(f"  {category:16s} {count}")
    print(f"summary: {rel(summary_path)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
