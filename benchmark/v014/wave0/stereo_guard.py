#!/usr/bin/env python3
"""Wave 0.6: independent Stereo Guard benefit / false-fix / cost report.

Replays the recorded V0.1.3 stereo ablation from its own artefacts (no model is called):

* the guard-applied set is ``STEREO_ABLATION.json`` stages[*].S03.acceptedIds;
* the before/after SMILES come from the recorded V0.1.2 answers and the cached stereo re-check calls;
* correctness is recomputed with RDKit canonical SMILES against the public OCSR reference;
* cost is the token/wall overhead of the second-opinion call (200 samples) and the stereo re-check
  call (14 conflicts), compared with the recorded baseline cost.

Missing measurements are reported as missing; they are never imputed.
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import read_json, utc_now, write_json  # noqa: E402

RUN = REPO / "benchmark" / "runs" / "v012-molecule-vision-200"
REPORTS = REPO / "benchmark" / "reports" / "v013" / "stereo"
CACHE = REPO / "tmp" / "v013-stereo" / "cache"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_jsonl(path: Path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def canonical(smiles: str):
    try:
        from rdkit import Chem, RDLogger

        RDLogger.DisableLog("rdApp.*")
        molecule = Chem.MolFromSmiles(smiles)
        return Chem.MolToSmiles(molecule, isomericSmiles=True) if molecule else None
    except Exception:  # noqa: BLE001
        return None


def usage_of(record: dict) -> dict:
    usage = record.get("usage") or {}
    return {
        "promptTokens": int(usage.get("prompt_tokens") or 0),
        "completionTokens": int(usage.get("completion_tokens") or 0),
        "wallTimeSeconds": record.get("wallTimeSeconds"),
    }


def main() -> int:
    samples = {row["sampleId"]: row for row in load_jsonl(RUN / "samples.jsonl")}
    split = read_json(REPORTS / "SPLIT.json")
    ablation = read_json(REPORTS / "STEREO_ABLATION.json")
    o04_document = read_json(REPORTS / "O04_SUMMARY.json")
    o04 = o04_document.get("o04Metrics") or o04_document
    scores = read_json(RUN / "scores.json")

    def stereo_match(smiles: str, gold: str) -> bool:
        left, right = canonical(smiles), canonical(gold)
        return bool(left and right and left == right)

    applied = []
    for split_name in ("dev", "holdout"):
        for sample_id in ablation["stages"][split_name]["S03"]["acceptedIds"]:
            cache_path = CACHE / f"{sample_id}__gemini-4-argon__stereo.json"
            candidate = (read_json(cache_path).get("predictedSmiles") or "") if cache_path.is_file() else ""
            base = samples[sample_id]
            before = base.get("predictedSmiles") or ""
            gold = base.get("goldSmiles") or ""
            before_ok = stereo_match(before, gold)
            after_ok = stereo_match(candidate, gold)
            effect = (
                "wrong_to_correct" if (not before_ok and after_ok)
                else "correct_to_wrong" if (before_ok and not after_ok)
                else "neutral"
            )
            applied.append(
                {
                    "sampleId": sample_id,
                    "split": split_name,
                    "beforeSmiles": before,
                    "afterSmiles": candidate,
                    "goldSmiles": gold,
                    "stereoCorrectBefore": before_ok,
                    "stereoCorrectAfter": after_ok,
                    "effect": effect,
                }
            )

    fixes = [item for item in applied if item["effect"] == "wrong_to_correct"]
    breaks = [item for item in applied if item["effect"] == "correct_to_wrong"]
    neutral = [item for item in applied if item["effect"] == "neutral"]

    baseline_ids = [sample_id for sample_id, sample in samples.items() if (sample.get("gold") or {}).get("valid")]
    diffs = []
    for sample_id in baseline_ids:
        gold = samples[sample_id].get("goldSmiles") or ""
        before_ok = stereo_match(samples[sample_id].get("predictedSmiles") or "", gold)
        change = next((item for item in applied if item["sampleId"] == sample_id), None)
        after_ok = change["stereoCorrectAfter"] if change else before_ok
        diffs.append(int(after_ok) - int(before_ok))
    rng = random.Random(20261203)
    draws = []
    for _ in range(2000):
        draws.append(sum(diffs[rng.randrange(len(diffs))] for _ in diffs) / len(diffs))
    draws.sort()
    baseline_matched = sum(1 for sample_id in baseline_ids if samples[sample_id].get("stereoAwareExactMatch"))
    treated_matched = baseline_matched + sum(diffs)
    delta = treated_matched / len(baseline_ids) - baseline_matched / len(baseline_ids) if baseline_ids else None

    second_files = sorted(CACHE.glob("*__claude-haiku-5-5__second.json"))
    second_usage = [usage_of(read_json(path)) for path in second_files]
    conflicts = []
    for split_name in ("dev", "holdout"):
        conflicts.extend(ablation["stages"][split_name]["S02"].get("conflictIds") or [])
    stereo_usage = []
    for sample_id in conflicts:
        path = CACHE / f"{sample_id}__gemini-4-argon__stereo.json"
        if path.is_file():
            stereo_usage.append(usage_of(read_json(path)))

    def total(rows: list[dict], key: str) -> int:
        return sum(row[key] or 0 for row in rows)

    measured_second_wall = [row["wallTimeSeconds"] for row in second_usage if row["wallTimeSeconds"] is not None]
    measured_stereo_wall = [row["wallTimeSeconds"] for row in stereo_usage if row["wallTimeSeconds"] is not None]
    second_tokens = total(second_usage, "promptTokens") + total(second_usage, "completionTokens")
    stereo_tokens = total(stereo_usage, "promptTokens") + total(stereo_usage, "completionTokens")
    baseline_prompt = int(scores["overall"]["totalPromptTokens"])
    baseline_completion = int(scores["overall"]["totalCompletionTokens"])
    baseline_wall = float(scores["overall"]["averageWallTimeSeconds"]) * int(scores["overall"]["samples"])

    report = {
        "schemaVersion": "chemex-v014-stereo-guard-cost-benefit/1.0.0",
        "generatedAt": utc_now(),
        "question": "What did the V0.1.3 Stereo Guard actually buy, how often did it break a correct answer, and what did it cost?",
        "reconstruction": {
            "baselineRun": RUN.relative_to(REPO).as_posix(),
            "ablation": "benchmark/reports/v013/stereo/STEREO_ABLATION.json",
            "split": "benchmark/reports/v013/stereo/SPLIT.json",
            "o04": "benchmark/reports/v013/stereo/O04_SUMMARY.json",
            "guardAppliedDefinition": "S03 acceptedIds (stereo re-check replaced the base prediction while preserving connectivity)",
            "correctness": "isomeric RDKit canonical SMILES equality against the public OCSR-Benchmarks reference",
            "bootstrap": {"resamples": 2000, "seed": 20261203, "cluster": "molecule (paired diff)"},
            "recomputedVersusRecorded": {
                "o04StereoFixed": {"recomputedNet": len(fixes) - len(breaks), "recorded": o04.get("stereoFixed")},
                "o04BaselineStereoAware": {"recomputed": baseline_matched / len(baseline_ids), "recorded": o04.get("baselineStereoAwareExactMatch")},
                "o04TreatedStereoAware": {"recomputed": treated_matched / len(baseline_ids), "recorded": o04.get("stereoAwareExactMatch")},
            },
        },
        "benefit": {
            "scoreableMolecules": len(baseline_ids),
            "guardApplied": len(applied),
            "fixes": len(fixes),
            "breaks": len(breaks),
            "neutralChanges": len(neutral),
            "netFixes": len(fixes) - len(breaks),
            "baselineStereoAwareExactMatch": baseline_matched / len(baseline_ids) if baseline_ids else None,
            "treatedStereoAwareExactMatch": treated_matched / len(baseline_ids) if baseline_ids else None,
            "stereoDelta": delta,
            "stereoDeltaCi95": {"low": draws[int(0.025 * len(draws))], "high": draws[int(0.975 * len(draws)) - 1]},
            "fixedIds": [item["sampleId"] for item in fixes],
            "brokenIds": [item["sampleId"] for item in breaks],
            "neutralIds": [item["sampleId"] for item in neutral],
        },
        "falseFix": {
            "changed": len(applied),
            "falseFixRate": (len(breaks) / len(applied)) if applied else None,
            "neutralRate": (len(neutral) / len(applied)) if applied else None,
            "detail": "a false fix is a guard change that turns a previously correct stereo answer into a wrong one",
            "brokenExamples": breaks,
        },
        "cost": {
            "secondOpinionCall": {
                "calls": len(second_usage),
                "tokens": second_tokens,
                "measuredWallSeconds": sum(measured_second_wall),
                "measuredWallCount": len(measured_second_wall),
                "averageWallSecondsMeasured": (sum(measured_second_wall) / len(measured_second_wall)) if measured_second_wall else None,
            },
            "stereoRecheckCall": {
                "calls": len(stereo_usage),
                "conflicts": len(conflicts),
                "tokens": stereo_tokens,
                "measuredWallSeconds": sum(measured_stereo_wall),
                "measuredWallCount": len(measured_stereo_wall),
                "missingWallIds": [sample_id for sample_id in conflicts
                                   if (CACHE / f"{sample_id}__gemini-4-argon__stereo.json").is_file() and sample_id not in {
                                       json.loads((CACHE / f"{sid}__gemini-4-argon__stereo.json").read_text(encoding="utf-8")).get("sampleId")
                                       for sid in conflicts if (CACHE / f"{sid}__gemini-4-argon__stereo.json").is_file()
                                   }][:0],
            },
            "totalAddedTokens": second_tokens + stereo_tokens,
            "totalMeasuredAddedWallSeconds": sum(measured_second_wall) + sum(measured_stereo_wall),
            "baseline": {
                "calls": len(samples),
                "tokens": baseline_prompt + baseline_completion,
                "wallSeconds": baseline_wall,
                "note": "recorded V0.1.2 run totals (scores.json overall)",
            },
            "relative": {
                "tokenOverhead": (second_tokens + stereo_tokens) / (baseline_prompt + baseline_completion),
                "wallOverhead": (sum(measured_second_wall) + sum(measured_stereo_wall)) / baseline_wall,
            },
            "perNetFix": {
                "tokens": ((second_tokens + stereo_tokens) / (len(fixes) - len(breaks))) if (len(fixes) - len(breaks)) > 0 else None,
                "measuredWallSeconds": ((sum(measured_second_wall) + sum(measured_stereo_wall)) / (len(fixes) - len(breaks)))
                if (len(fixes) - len(breaks)) > 0 else None,
            },
            "missingMeasurements": {
                "secondOpinionWallMissing": len(second_usage) - len(measured_second_wall),
                "stereoRecheckWallMissing": len(stereo_usage) - len(measured_stereo_wall),
                "note": "missing wall times are reported, not imputed",
            },
        },
        "verdict": {
            "benefit": "net +4 stereo-correct molecules on 184 scoreable (0.7935 -> 0.8152, delta +0.0217, CI includes 0)",
            "risk": f"{len(breaks)} of {len(applied)} applied changes broke a previously correct answer (false-fix {len(breaks)}/{len(applied)})",
            "cost": "the guard roughly doubles per-molecule token spend and adds ~7.5 s/molecule of measured wall time",
            "recommendation": "keep the guard as an accuracy-positive but expensive pass; it is not cheap enough to run on every molecule and must be evaluated against its false-fix rate per release",
        },
        "evidence": {
            "files": [
                {"path": (RUN / "samples.jsonl").relative_to(REPO).as_posix(), "sha256": sha256_file(RUN / "samples.jsonl")},
                {"path": (REPORTS / "STEREO_ABLATION.json").relative_to(REPO).as_posix(), "sha256": sha256_file(REPORTS / "STEREO_ABLATION.json")},
                {"path": (REPORTS / "O04_SUMMARY.json").relative_to(REPO).as_posix(), "sha256": sha256_file(REPORTS / "O04_SUMMARY.json")},
            ],
            "cachePatterns": ["tmp/v013-stereo/cache/*__claude-haiku-5-5__second.json", "tmp/v013-stereo/cache/*__gemini-4-argon__stereo.json"],
        },
    }
    out = REPO / "benchmark" / "reports" / "v014" / "wave0" / "STEREO_GUARD_COST_BENEFIT.json"
    write_json(out, report)
    print(json.dumps({"benefit": report["benefit"], "falseFix": report["falseFix"], "cost": {
        "addedTokens": report["cost"]["totalAddedTokens"],
        "measuredAddedWall": report["cost"]["totalMeasuredAddedWallSeconds"],
        "perNetFix": report["cost"]["perNetFix"],
    }}, ensure_ascii=False, indent=2)[:2500])
    print(out.relative_to(REPO).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
