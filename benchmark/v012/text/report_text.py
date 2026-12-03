"""T1/T2 track report: real ChEMU V0.1.2 measurements, computed only from run artefacts.

Writes benchmark/reports/v012/text/TRACK_REPORT.json (shared schema) and TRACK_REPORT.md.
Per-document bootstrap CIs resample documents (the clustering unit), not task rows.
"""
from __future__ import annotations

import argparse
import json
import math
import random
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    __package__ = "benchmark"

from benchmark import score as score_mod
from benchmark.common import REPO_ROOT, RUN_ROOT, load_json, rel, resolve, save_json, sha256_file, utc_now

REPORT_DIR = REPO_ROOT / "benchmark" / "reports" / "v012" / "text"
GOLD_REF = "benchmark/fixtures/chemu-v012/gold-seed.json"
FIXTURE = "benchmark/fixtures/chemu-v012"
BOOTSTRAP_N = 4000
SEED = 20261203
# Runs kept as failure/infrastructure evidence but superseded by a later arm run with the same
# arm/tier identity. They stay on disk and are listed in the track report's supersededRuns.
SUPERSEDED = {
    "v012-B01-dev20": "aborted by the Windows ACL sandbox failure before the danger-full-access fix; superseded by v012-B01-dfa-dev20",
    "v012-B02-dev20": "all 20 tasks exited 1 with no events (ACL sandbox grant failure); superseded by v012-B02-dfa-dev20",
    "v012-B02-dev20r2": "same ACL failure; superseded by v012-B02-dfa-dev20",
    "v012-B02-probe3": "exploratory probe, superseded by v012-B02-dfa-dev20",
    "v012-B02-dfa-probe3": "3-task smoke of the fixed configuration, folded into the dev20 arm run",
}


def arm_of(run_doc: dict) -> str:
    return str(run_doc.get("configId") or "")


def tier_of(run_dir: Path) -> str:
    manifest = load_json(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else {}
    run_doc = load_json(run_dir / "run.json") if (run_dir / "run.json").is_file() else {}
    ids = list(manifest.get("manifestIds") or run_doc.get("manifestIds") or [])
    ids.extend(ref.get("manifestId") or "" for ref in manifest.get("manifests") or [])
    ids.extend(run_doc.get("manifestIds") or [])
    joined = " ".join(item for item in ids if isinstance(item, str))
    if "holdout" in joined:
        return "holdout"
    if "dev" in joined:
        return "dev"
    return "unknown"


def score_run(run_dir: Path) -> dict:
    run_doc = load_json(run_dir / "run.json")
    if run_doc.get("notAModelResult"):
        return {"runId": run_dir.name, "skipped": "notAModelResult"}
    result = score_mod.score_run(str(run_dir))
    return result


def doc_key(record_key: str) -> str:
    return str(record_key).split(":", 1)[0]


def per_doc_counts(scores: dict) -> dict[str, tuple[int, int]]:
    fields = (scores.get("details") or {}).get("fields") or {}
    rows = fields.get("perRecord") or []
    out: dict[str, list[int]] = {}
    for row in rows:
        values = row.get("fields") or {}
        if not values:
            continue
        bucket = out.setdefault(doc_key(row.get("key")), [0, 0])
        bucket[0] += sum(1 for value in values.values() if value)
        bucket[1] += len(values)
    return {key: (value[0], value[1]) for key, value in out.items()}


def micro(counts: dict[str, tuple[int, int]], docs: list[str] | None = None) -> tuple[float | None, int, int]:
    keys = docs if docs is not None else list(counts)
    matched = sum(counts[key][0] for key in keys if key in counts)
    total = sum(counts[key][1] for key in keys if key in counts)
    return ((matched / total) if total else None), matched, total


def bootstrap_ci(counts: dict[str, tuple[int, int]], n: int = BOOTSTRAP_N, seed: int = SEED) -> dict:
    keys = sorted(counts)
    if len(keys) < 5:
        return {"method": "document bootstrap", "samples": len(keys), "ci95": None,
                "note": "fewer than 5 scored documents; interval not estimated"}
    rng = random.Random(seed)
    values = []
    for _ in range(n):
        sample = [keys[rng.randrange(len(keys))] for _ in range(len(keys))]
        value, _, total = micro(counts, sample)
        if value is not None:
            values.append(value)
    values.sort()
    return {
        "method": "document-level nonparametric bootstrap, percentile interval",
        "samples": len(keys),
        "iterations": n,
        "ci95": [values[int(0.025 * len(values))], values[int(0.975 * len(values)) - 1]] if values else None,
        "point": micro(counts)[0],
    }


def paired_bootstrap(a: dict[str, tuple[int, int]], b: dict[str, tuple[int, int]], n: int = BOOTSTRAP_N, seed: int = SEED) -> dict:
    common = sorted(set(a) & set(b))
    if len(common) < 5:
        return {"samples": len(common), "ci95": None, "note": "fewer than 5 paired documents"}
    rng = random.Random(seed + 1)
    deltas = []
    for _ in range(n):
        sample = [common[rng.randrange(len(common))] for _ in range(len(common))]
        av = micro(a, sample)[0]
        bv = micro(b, sample)[0]
        if av is not None and bv is not None:
            deltas.append(bv - av)
    deltas.sort()
    return {
        "method": "paired document bootstrap on micro condition accuracy (B minus A)",
        "samples": len(common),
        "pointDelta": (micro(b)[0] - micro(a)[0]) if micro(a)[0] is not None and micro(b)[0] is not None else None,
        "ci95": [deltas[int(0.025 * len(deltas))], deltas[int(0.975 * len(deltas)) - 1]] if deltas else None,
    }


def summarize(run_dir: Path) -> dict:
    run_doc = load_json(run_dir / "run.json")
    scores = score_run(run_dir)
    if scores.get("skipped"):
        return {"runId": run_dir.name, "skipped": scores["skipped"]}
    fields = (scores.get("details") or {}).get("fields") or {}
    cond = fields.get("conditionAccuracy") or {}
    yield_ = fields.get("yieldAccuracy") or {}
    qual = fields.get("qualifierPreservedRate") or {}
    ev = fields.get("evidenceAccuracy") or {}
    tasks = scores.get("tasks") or []
    raw_valid = sum(1 for row in tasks if row.get("contractValidRaw") is True)
    repaired_valid = sum(1 for row in tasks if row.get("contractValidRepaired") is True)
    scored = sum(1 for row in tasks if row.get("scored"))
    # A task can be scored while its projection never reached full contract validity. That is a
    # provenance caveat, not a chemistry result, so it is reported separately instead of hidden.
    invalid_repaired_scored = sum(
        1 for row in tasks if row.get("scored") and row.get("contractValidRepaired") is False
    )
    usages = [row for row in run_doc.get("tasks") or [] if (row.get("usage") or {}).get("totalTokens")]
    tokens = [row["usage"]["totalTokens"] for row in usages]
    times = [row.get("wallTimeSeconds") for row in (run_doc.get("tasks") or []) if isinstance(row.get("wallTimeSeconds"), (int, float))]
    failures = [{"taskId": row.get("taskId"), "errorKind": row.get("errorKind"), "error": (row.get("error") or "")[:300]}
                for row in run_doc.get("tasks") or [] if row.get("status") != "ok"]
    counts = per_doc_counts(scores)
    return {
        "runId": run_dir.name,
        "path": rel(run_dir),
        "arm": arm_of(run_doc),
        "tier": tier_of(run_dir),
        "status": run_doc.get("status"),
        "manifestRefs": run_doc.get("manifestRefs"),
        "model": run_doc.get("model"),
        "capabilities": run_doc.get("capabilities"),
        "execution": run_doc.get("execution"),
        "taskCount": run_doc.get("taskCount"),
        "tasksOk": run_doc.get("tasksOk"),
        "tasksFailed": run_doc.get("tasksFailed"),
        "scoredTasks": scored,
        "scoredWithInvalidRepairedPackage": invalid_repaired_scored,
        "contractValidRaw": raw_valid,
        "contractValidRepaired": repaired_valid,
        "condition": {"value": cond.get("value"), "matched": cond.get("matched"), "total": cond.get("total")},
        "yield": {"value": yield_.get("value"), "matched": yield_.get("matched"), "total": yield_.get("total")},
        "qualifierPreserved": {"value": qual.get("value"), "matched": qual.get("matched"), "total": qual.get("total")},
        "evidence": {"value": ev.get("value"), "anchored": ev.get("anchored"), "reported": ev.get("reported")},
        "coverage": fields.get("coverage"),
        "averageTokens": (sum(tokens) / len(tokens)) if tokens else None,
        "tokenReportingTasks": len(tokens),
        "documentSeconds": (sum(times) / len(times)) if times else None,
        "failures": failures[:20],
        "docCounts": counts,
        "scoresRef": rel(run_dir / "scores.json"),
        "scoresSha256": sha256_file(run_dir / "scores.json") if (run_dir / "scores.json").is_file() else None,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default=str(REPORT_DIR))
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    runs = []
    for run_dir in sorted(RUN_ROOT.glob("v012-B*")):
        if not (run_dir / "run.json").is_file():
            continue
        doc = load_json(run_dir / "run.json")
        if doc.get("notAModelResult"):
            continue
        if run_dir.name in SUPERSEDED:
            continue
        runs.append(run_dir)
    summaries = [summarize(run_dir) for run_dir in runs]
    summaries = [row for row in summaries if not row.get("skipped")]
    # Only runs measured against the V0.1.2 ChEMU fixture belong to this track.
    summaries = [row for row in summaries if row.get("tier") in ("dev", "holdout")]
    for row in summaries:
        row["conditionBootstrap"] = bootstrap_ci(row.pop("docCounts"))
    by_arm_tier = {(row["arm"], row["tier"]): row for row in summaries}
    pairs = []
    for (arm_a, tier), row_a in sorted(by_arm_tier.items()):
        for (arm_b, tier_b), row_b in sorted(by_arm_tier.items()):
            if tier_b != tier or arm_a >= arm_b:
                continue
            if row_a["tier"] != tier:
                continue
            a_counts = per_doc_counts(load_json(resolve(row_a["scoresRef"])))
            b_counts = per_doc_counts(load_json(resolve(row_b["scoresRef"])))
            pairs.append({"tier": tier, "from": arm_a, "to": arm_b, "runA": row_a["runId"], "runB": row_b["runId"],
                          "pairedConditionDelta": paired_bootstrap(a_counts, b_counts)})
    holdout = [row for row in summaries if row["tier"] == "holdout"]
    scored_holdout = max((row["scoredTasks"] or 0) for row in holdout) if holdout else 0
    status = "completed" if scored_holdout >= 100 and len(holdout) >= 2 else ("partial" if summaries else "open")
    datasets = [{
        "datasetId": "reactionseek-chemu-chemU",
        "access": "available",
        "referenceConfidence": "human_annotated",
        "tier": "chemex-v012-chemu dev/holdout",
        "pairsAvailable": 900,
        "devDocuments": 20,
        "holdoutDocuments": 100,
        "revision": {"zenodoDoi": "10.5281/zenodo.18523416", "archiveMd5": "020544ecb175ddd9302b3fc6b4d13357"},
        "goldRef": GOLD_REF,
        "goldSha256": sha256_file(resolve(GOLD_REF)),
        "isolation": "no source id or byte-identical text in both tiers; original release ids 0008-0023 excluded from both new tiers",
    }, {
        "datasetId": "reactionseek-organic-syntheses-subset",
        "access": "blocked",
        "referenceConfidence": "unavailable",
        "tier": "T2",
        "sampleCount": 0,
        "accessEvidence": "benchmark/reports/v012/access/reactionseek-zenodo.json",
        "note": "The cited Zenodo record publishes exactly one file (ReactionSeek-v1.0.1-nc.zip, 117,928,373 bytes, md5 020544ecb175ddd9302b3fc6b4d13357). The extracted archive contains only examples/ChEMU plus code: no Organic Syntheses 50-paper/50-SI tier exists in it, so no reference answers could be verified.",
    }]
    capabilities = []
    for row in sorted(summaries, key=lambda r: (r["tier"], r["arm"])):
        row_id = f'{row["arm"]}_{row["tier"]}'
        capabilities.append({
            "capabilityId": f"text_conditions_{row_id}",
            "status": "measured" if row["scoredTasks"] else "open",
            "metrics": {
                "conditionAccuracy": row["condition"]["value"],
                "conditionMatched": row["condition"]["matched"],
                "conditionTotal": row["condition"]["total"],
                "yieldAccuracy": row["yield"]["value"],
                "yieldMatched": row["yield"]["matched"],
                "yieldTotal": row["yield"]["total"],
                "qualifierPreservedRate": row["qualifierPreserved"]["value"],
                "evidenceQuoteGrounding": row["evidence"]["value"],
                "rawContractValid": row["contractValidRaw"],
                "repairedContractValid": row["contractValidRepaired"],
                "scoredTasks": row["scoredTasks"],
                "scoredWithInvalidRepairedPackage": row["scoredWithInvalidRepairedPackage"],
                "documentBootstrap95CI": row["conditionBootstrap"].get("ci95"),
                "averageTokens": row["averageTokens"],
                "documentSeconds": row["documentSeconds"],
            },
            "evidenceRefs": [row["scoresRef"], row["path"] + "/run.json"],
            "note": f"arm {row['arm']} on {row['tier']} tier; denominators are gold records, not attempts",
        })
    blockers = [{
        "code": "T2_SOURCE_NOT_PUBLISHED",
        "reason": "The cited ReactionSeek Zenodo archive contains only examples/ChEMU; no Organic Syntheses 50+50 tier exists to verify.",
        "evidence": "benchmark/reports/v012/access/reactionseek-zenodo.json",
        "affectedTasks": ["T2"],
    }]
    report = {
        "schemaVersion": "chemex-v012-track-report/1.0.0",
        "trackId": "T1",
        "status": status,
        "generatedAt": utc_now(),
        "generatedBy": "benchmark/v012/text/report_text.py",
        "target": {
            "requestedSamples": 100,
            "completedSamples": max((row["scoredTasks"] or 0) for row in summaries) if summaries else 0,
            "scoredSamples": scored_holdout,
            "unit": "independent ChEMU text snippets",
        },
        "datasets": datasets,
        "runs": summaries,
        "pairedComparisons": pairs,
        "capabilities": capabilities,
        "blockers": blockers,
        "resourceUsage": {
            "totalTasks": sum(row["taskCount"] or 0 for row in summaries),
            "totalTokens": sum((row["averageTokens"] or 0) * (row["tokenReportingTasks"] or 0) for row in summaries),
        },
        "limits": [
            "ChEMU annotates compound names, not structures: no structure-level metric exists on this corpus.",
            "The holdout tier was scored once; it was never used for iteration in V0.1.2.",
            "Document-level bootstrap treats each ChEMU snippet as one cluster; it does not model parent-patent clustering (no parent map in the archive).",
            "A scored task whose deterministic projection still failed contract validation is flagged in scoredWithInvalidRepairedPackage; its fields are scored but its package shape is not certified.",
            "Agent arms ran with DSH_PERMISSION_MODE=danger-full-access because the default workspace-write sandbox aborts every agent start on this machine (NTFS ACL grant, Win32 5). The same mode applies to every agent arm, so it is not an arm-specific advantage.",
        ],
        "supersededRuns": [{"runId": run_id, "reason": reason} for run_id, reason in sorted(SUPERSEDED.items())],
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    save_json(out_dir / "TRACK_REPORT.json", report)
    lines = ["# T1 / T2 — ChEMU Extended and ReactionSeek", "",
             f"Generated {report['generatedAt']} by `benchmark/v012/text/report_text.py`.", "",
             f"Status: **{status}**; scored holdout documents: **{scored_holdout}**/100.", "",
             "| Tier | Arm | Tasks | Scored | Condition acc. (matched/total) | 95% CI | Yield (m/t) | Qualifier (m/t) | Raw contract | Tokens/doc | s/doc |",
             "|---|---|---:|---:|---|---|---|---|---:|---:|---:|"]
    for row in sorted(summaries, key=lambda r: (r["tier"], r["arm"])):
        ci = row["conditionBootstrap"].get("ci95")
        ci_text = f"[{ci[0]:.3f}, {ci[1]:.3f}]" if ci else "—"
        lines.append("| {tier} | {arm} | {tasks} | {scored} | {val} ({m}/{t}) | {ci} | {y} ({ym}/{yt}) | {q} ({qm}/{qt}) | {raw} | {tok} | {sec} |".format(
            tier=row["tier"], arm=row["arm"], tasks=row["taskCount"], scored=row["scoredTasks"],
            val=fmt(row["condition"]["value"]), m=row["condition"]["matched"], t=row["condition"]["total"], ci=ci_text,
            y=fmt(row["yield"]["value"]), ym=row["yield"]["matched"], yt=row["yield"]["total"],
            q=fmt(row["qualifierPreserved"]["value"]), qm=row["qualifierPreserved"]["matched"], qt=row["qualifierPreserved"]["total"],
            raw=f'{row["contractValidRaw"]}/{row["taskCount"]}',
            tok=fmt(row["averageTokens"], 1), sec=fmt(row["documentSeconds"], 1)))
    lines += ["", "## Paired comparisons (document bootstrap)", ""]
    for pair in pairs:
        delta = pair["pairedConditionDelta"]
        ci = delta.get("ci95")
        lines.append(f"- {pair['tier']}: {pair['from']} → {pair['to']} on {delta.get('samples')} paired documents: "
                     f"delta {fmt(delta.get('pointDelta'))}, 95% CI {ci if ci else 'not estimated'}")
    lines += ["", "## T2 blocker", "", blockers[0]["reason"], "", f"Evidence: `{blockers[0]['evidence']}`", "",
              "## Limits", ""] + [f"- {item}" for item in report["limits"]]
    (out_dir / "TRACK_REPORT.md").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"status": status, "runs": len(summaries), "holdoutScored": scored_holdout, "pairs": len(pairs)}, indent=2))
    return 0


def fmt(value, digits: int = 4) -> str:
    if value is None:
        return "—"
    if isinstance(value, float) and math.isfinite(value):
        return f"{value:.{digits}f}"
    return str(value)


if __name__ == "__main__":
    raise SystemExit(main())
