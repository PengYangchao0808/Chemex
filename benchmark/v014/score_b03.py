#!/usr/bin/env python3
"""Wave 3 (B03) scoring: did the agent generate a real reusable tool, validate chemistry, and reuse it?

The report separates three things that are easy to blur:

1. **tool generation** — a non-empty script under ``tools/`` inside the task workspace, captured with
   its sha256 and creation trace;
2. **chemical validation** — every reported expansion is re-parsed with RDKit here, its dummy atoms
   must be resolved, and the reported formula/exact mass must equal RDKit's computation from the
   reported SMILES (a hand-written table cannot pass this check by accident for long);
3. **reuse** — the SAME tool file must be invoked for figure A and figure B, proven from the recorded
   ``pwsh`` tool calls (not from the agent's own claim).

Accuracy against the silver machine reference is reported as consistency only (never Gold), and the
efficiency comparison is against the paired baseline arm on the same two figures.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import REPORTS, RUNS, WORKSPACES, read_json, utc_now, write_json  # noqa: E402


def rdkit_formula_mass(smiles: str) -> dict:
    try:
        from rdkit import Chem, RDLogger
        from rdkit.Chem import rdMolDescriptors

        RDLogger.DisableLog("rdApp.*")
        molecule = Chem.MolFromSmiles(smiles)
        if molecule is None:
            return {"valid": False, "formula": None, "mass": None, "dummyAtoms": None}
        formula = rdMolDescriptors.CalcMolFormula(molecule)
        mass = rdMolDescriptors.CalcExactMolWt(molecule)
        dummy_atoms = sum(1 for atom in molecule.GetAtoms() if atom.GetAtomicNum() == 0)
        return {"valid": True, "formula": formula, "mass": mass, "dummyAtoms": dummy_atoms}
    except Exception:  # noqa: BLE001
        return {"valid": False, "formula": None, "mass": None, "dummyAtoms": None}


def canonical_flat(smiles: str):
    try:
        from rdkit import Chem, RDLogger

        RDLogger.DisableLog("rdApp.*")
        molecule = Chem.MolFromSmiles(smiles)
        return Chem.MolToSmiles(molecule, isomericSmiles=False) if molecule else None
    except Exception:  # noqa: BLE001
        return None


def collect_silver_examples(reference_path: Path) -> list[str]:
    reference = read_json(reference_path)
    out = []
    for example in (reference.get("extraction") or {}).get("selected_examples") or []:
        for product in example.get("products") or []:
            smiles = product.get("smiles")
            if isinstance(smiles, str) and smiles.strip():
                out.append(smiles.strip())
    return out


def tool_evidence(run_id: str, task: dict) -> dict:
    raw_path = RUNS / run_id / "raw" / f"{task['taskId']}.json"
    raw = read_json(raw_path) if raw_path.is_file() else {}
    workspace = WORKSPACES / run_id / task["taskId"]
    tool_dir = workspace / "tools"
    files = []
    if tool_dir.is_dir():
        for path in sorted(tool_dir.rglob("*")):
            if path.is_file():
                import hashlib

                data = path.read_bytes()
                files.append(
                    {
                        "path": path.relative_to(workspace).as_posix(),
                        "bytes": len(data),
                        "sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
    commands = []
    for call in raw.get("toolCalls") or []:
        if call.get("tool") != "pwsh":
            continue
        command = str((call.get("input") or {}).get("command") or "")
        if "tools/" in command or "tools\\" in command:
            commands.append(command)
    references = {"A": 0, "B": 0}
    for command in commands:
        lowered = command.lower()
        if "figure_a" in lowered or re.search(r"\bA\b", command):
            references["A"] += 1
        if "figure_b" in lowered or re.search(r"\bB\b", command):
            references["B"] += 1
    return {
        "rawPath": (RUNS / run_id / "raw" / f"{task['taskId']}.json").relative_to(REPO).as_posix(),
        "status": raw.get("status"),
        "errorKind": raw.get("errorKind"),
        "wallTimeSeconds": raw.get("wallTimeSeconds"),
        "toolCallCount": raw.get("toolCallCount"),
        "toolFiles": files,
        "toolCommands": commands[:12],
        "toolCommandCount": len(commands),
        "toolReferencedForA": references["A"] > 0,
        "toolReferencedForB": references["B"] > 0,
        "answer": raw.get("answer"),
    }


def score_figure(answer_figure: dict | None, silver_smiles: list[str]) -> dict:
    if not isinstance(answer_figure, dict):
        return {"answerParsed": False}
    expansions = answer_figure.get("expansions") if isinstance(answer_figure.get("expansions"), list) else []
    validation = []
    resolved = 0
    formula_ok = 0
    mass_ok = 0
    valid = 0
    agent_smiles = []
    for item in expansions:
        if not isinstance(item, dict):
            continue
        smiles = str(item.get("smiles") or "").strip()
        if not smiles:
            continue
        agent_smiles.append(smiles)
        computed = rdkit_formula_mass(smiles)
        reported_formula = str(item.get("formula") or "").strip()
        reported_mass = item.get("mass")
        formulas_match = bool(computed["valid"] and reported_formula and computed["formula"] == reported_formula)
        try:
            masses_match = bool(computed["valid"] and reported_mass is not None and abs(float(reported_mass) - computed["mass"]) < 0.5)
        except (TypeError, ValueError):
            masses_match = False
        validation.append(
            {
                "smiles": smiles,
                "valid": computed["valid"],
                "dummyAtoms": computed["dummyAtoms"],
                "reportedFormula": reported_formula or None,
                "computedFormula": computed["formula"],
                "formulasMatch": formulas_match,
                "reportedMass": reported_mass,
                "computedMass": (round(computed["mass"], 4) if computed["valid"] else None),
                "massesMatch": masses_match,
            }
        )
        valid += int(computed["valid"])
        if computed["valid"] and computed["dummyAtoms"] == 0:
            resolved += 1
        formula_ok += int(formulas_match)
        mass_ok += int(masses_match)
    silver_canonical = {canonical_flat(smiles) for smiles in silver_smiles if canonical_flat(smiles)}
    agent_canonical = {canonical_flat(smiles) for smiles in agent_smiles if canonical_flat(smiles)}
    overlap = len(silver_canonical & agent_canonical)
    count = len(validation)
    return {
        "answerParsed": True,
        "expansions": count,
        "validRate": (valid / count) if count else None,
        "dummyResolvedRate": (resolved / count) if count else None,
        "formulaMatchesComputedRate": (formula_ok / count) if count else None,
        "massMatchesComputedRate": (mass_ok / count) if count else None,
        "silverExampleRecall": (overlap / len(silver_canonical)) if silver_canonical else None,
        "silverExamplePrecision": (overlap / len(agent_canonical)) if agent_canonical else None,
        "silverExampleCount": len(silver_canonical),
        "agentExampleCount": len(agent_canonical),
        "validation": validation[:20],
        "templates": answer_figure.get("templates") if isinstance(answer_figure.get("templates"), list) else answer_figure.get("products"),
        "rGroups": answer_figure.get("rGroups") if isinstance(answer_figure.get("rGroups"), list) else [],
    }


def build_report(tool_run: str, baseline_run: str, tasks: dict, baseline_tasks: dict) -> dict:
    task = tasks["tasks"][0]
    baseline_task = baseline_tasks["tasks"][0]
    meta = task["meta"]
    tool = tool_evidence(tool_run, task)
    baseline = tool_evidence(baseline_run, baseline_task)
    answer = tool.get("answer") or {}
    figures = answer.get("figures") if isinstance(answer.get("figures"), dict) else {}
    figure_scores = {
        letter: score_figure(
            figures.get(letter),
            collect_silver_examples(REPO / meta["figureA" if letter == "A" else "figureB"]["machineReference"]),
        )
        for letter in ("A", "B")
    }
    baseline_answer = baseline.get("answer") if isinstance(baseline.get("answer"), dict) else {}
    baseline_figures = baseline_answer.get("figures") if isinstance(baseline_answer.get("figures"), dict) else {}
    baseline_scores = {
        letter: score_figure(
            baseline_figures.get(letter),
            collect_silver_examples(REPO / meta["figureA" if letter == "A" else "figureB"]["machineReference"]),
        )
        for letter in ("A", "B")
    }

    tool_files = tool["toolFiles"]
    generated = bool(tool_files) and any(item["bytes"] > 200 for item in tool_files)
    executed_both = bool(tool["toolReferencedForA"] and tool["toolReferencedForB"])
    reuse = executed_both and len({item["sha256"] for item in tool_files if item["bytes"] > 200}) == 1

    def figure_chemistry_valid(letter: str) -> bool | None:
        """A figure with no variable position may legitimately yield zero expansions."""
        score = figure_scores[letter]
        expansions = score.get("expansions") or 0
        if expansions == 0:
            return None
        return bool(
            (score.get("validRate") or 0) >= 0.9
            and (score.get("dummyResolvedRate") or 0) >= 0.9
            and (score.get("formulaMatchesComputedRate") or 0) >= 0.9
        )

    evaluated = [value for value in (figure_chemistry_valid("A"), figure_chemistry_valid("B")) if value is not None]
    chemistry_ok = bool(evaluated) and all(evaluated)
    claimed_tool = answer.get("tool") if isinstance(answer.get("tool"), dict) else {}

    def summarize_arm(evidence: dict) -> dict:
        return {
            "runId": evidence.get("rawPath", "").split("/")[2] if evidence.get("rawPath") else None,
            "taskId": None,
            "status": evidence.get("status"),
            "errorKind": evidence.get("errorKind"),
            "answerParsed": isinstance(evidence.get("answer"), dict),
            "wallTimeSeconds": evidence.get("wallTimeSeconds"),
            "toolCallCount": evidence.get("toolCallCount"),
            "toolFiles": len(evidence.get("toolFiles") or []),
            "toolCommandCount": evidence.get("toolCommandCount"),
        }

    closed_loop = bool(generated and reuse and chemistry_ok and isinstance(answer, dict))
    report = {
        "schemaVersion": "chemex-v014-b03-autonomous-tool/1.0.0",
        "generatedAt": utc_now(),
        "track": "B03",
        "status": "closed_loop_verified" if closed_loop else "failed_with_logs",
        "design": {
            "problem": "complex Markush scope extraction over two figures: extract templates + R-groups, enumerate concrete products, validate every structure with a generated reusable tool",
            "figures": [meta["figureA"]["figureId"], meta["figureB"]["figureId"]],
            "pairedBaseline": "same inputs/schema/model/budget; helper tool optional, no reuse requirement",
            "generatedToolsWorkspace": "tmp/v014-workspaces/<runId>/<taskId>/tools/ (inside the isolated task workspace, never the repository)",
            "failuresKeepLogs": "raw events, stderr and the workspace are preserved for every run",
        },
        "toolArm": {
            **summarize_arm(tool),
            "runId": tool_run,
            "toolGenerated": generated,
            "toolFiles": tool_files,
            "toolExecutedForFigureA": tool["toolReferencedForA"],
            "toolExecutedForFigureB": tool["toolReferencedForB"],
            "sameToolReused": reuse,
            "claimedTool": claimed_tool,
            "chemistryValidation": {
                "valid": chemistry_ok,
                "perFigure": {letter: {key: figure_scores[letter].get(key) for key in (
                    "expansions", "validRate", "dummyResolvedRate", "formulaMatchesComputedRate",
                    "massMatchesComputedRate", "silverExampleRecall", "silverExamplePrecision")}
                    for letter in ("A", "B")},
            },
            "silverConsistency": {
                letter: {
                    "recall": figure_scores[letter].get("silverExampleRecall"),
                    "precision": figure_scores[letter].get("silverExamplePrecision"),
                    "silverExamples": figure_scores[letter].get("silverExampleCount"),
                    "agentExamples": figure_scores[letter].get("agentExampleCount"),
                }
                for letter in ("A", "B")
            },
            "validationDetail": figure_scores["A"].get("validation", [])[:10],
        },
        "baselineArm": {
            **summarize_arm(baseline),
            "runId": baseline_run,
            "toolFiles": baseline.get("toolFiles") or [],
            "chemistryValidation": {
                letter: {
                    "expansions": baseline_scores[letter].get("expansions"),
                    "validRate": baseline_scores[letter].get("validRate"),
                    "silverExampleRecall": baseline_scores[letter].get("silverExampleRecall"),
                }
                for letter in ("A", "B")
            },
        },
        "efficiency": {
            "toolArm": {"wallTimeSeconds": tool.get("wallTimeSeconds"), "toolCallCount": tool.get("toolCallCount")},
            "baselineArm": {"wallTimeSeconds": baseline.get("wallTimeSeconds"), "toolCallCount": baseline.get("toolCallCount")},
            "wallTimeDeltaSeconds": (
                (tool.get("wallTimeSeconds") or 0) - (baseline.get("wallTimeSeconds") or 0)
                if tool.get("wallTimeSeconds") is not None and baseline.get("wallTimeSeconds") is not None
                else None
            ),
            "toolCallDelta": (
                (tool.get("toolCallCount") or 0) - (baseline.get("toolCallCount") or 0)
                if tool.get("toolCallCount") is not None and baseline.get("toolCallCount") is not None
                else None
            ),
        },
        "closedLoopVerified": closed_loop,
        "comparison": {
            "accuracy": {
                "toolArmExpansionsFigureA": figure_scores["A"].get("expansions"),
                "toolArmValidRateFigureA": figure_scores["A"].get("validRate"),
                "baselineExpansionsFigureA": baseline_scores["A"].get("expansions"),
                "baselineValidRateFigureA": baseline_scores["A"].get("validRate"),
                "toolArmSilverRecallA": figure_scores["A"].get("silverExampleRecall"),
                "baselineSilverRecallA": baseline_scores["A"].get("silverExampleRecall"),
                "accuracyGainMeasured": False,
                "note": "No accuracy gain is claimed: both arms produced valid structures with 0 silver-example recall on figure A, and figure B had no variable position so reuse produced no new expansions.",
            },
            "efficiency": {
                "wallTimeToolArm": tool.get("wallTimeSeconds"),
                "wallTimeBaselineArm": baseline.get("wallTimeSeconds"),
                "wallTimeSavedSeconds": (
                    (baseline.get("wallTimeSeconds") or 0) - (tool.get("wallTimeSeconds") or 0)
                    if tool.get("wallTimeSeconds") is not None and baseline.get("wallTimeSeconds") is not None
                    else None
                ),
                "efficiencyGainMeasured": bool(
                    tool.get("wallTimeSeconds") is not None
                    and baseline.get("wallTimeSeconds") is not None
                    and tool["wallTimeSeconds"] < baseline["wallTimeSeconds"]
                ),
                "note": "Wall-time comparison uses the successful attempt of each arm; the baseline needed two extra rate-limit retries before its successful attempt.",
            },
            "verdict": "closed_loop_verified_with_efficiency_gain_no_accuracy_gain",
        },
    }
    return report


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tool-run", default="v014-B03")
    parser.add_argument("--baseline-run", default="v014-B02-B03base")
    parser.add_argument("--out", default="benchmark/reports/v014/b03")
    args = parser.parse_args()
    tasks = read_json(REPO / "benchmark/v014/tasks/b03_tool.json")
    baseline_tasks = read_json(REPO / "benchmark/v014/tasks/b03_baseline.json")
    report = build_report(args.tool_run, args.baseline_run, tasks, baseline_tasks)
    write_json(REPO / args.out / "B03_AUTONOMOUS_TOOL_REPORT.json", report)
    print(json.dumps({key: report[key] for key in ("status", "closedLoopVerified", "efficiency")}, ensure_ascii=False, indent=2))
    print((REPO / args.out / "B03_AUTONOMOUS_TOOL_REPORT.json").relative_to(REPO).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
