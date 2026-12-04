"""Prepare the first human-audit pilot sample from the V0.1.6 integrated outputs.

The brief asks for a real human audit of representative samples in the existing Workbench.  A human
auditor is not available to this session, so this module does the part that can be done
mechanically and leaves the human part honestly pending:

* selects a declared, reproducible sample: up to 3 reconstruction figures spanning single /
  labeled / ambiguous strata and up to 2 document papers, capped at N reactions each;
* emits one ``HUMAN_AUDIT_SAMPLE.jsonl`` row per predicted reaction with the prediction, the
  reference (when available), the evidence quote/page and empty verdict/time fields;
* emits ``HUMAN_AUDIT_PROTOCOL.md`` with the exact confirm/edit/reject/missing workflow, the
  timing instruction, and the formula that the timing feeds;
* does **not** claim any audit was performed and does not fill VRPH with invented hours.

Usage::

    python -X utf8 -m benchmark.v016.human_audit_package
"""
from __future__ import annotations

import json
from collections import Counter

from benchmark.v015.common import REPO, read_json, utc_now, write_json
from benchmark.v016.common import DATA, DATASETS, REPORTS

OUT_DIR = REPORTS / "human_audit"
RUNS = REPO / "benchmark" / "runs"
MAX_PER_SOURCE = 8


def _prediction(run_id: str, task_id: str) -> dict | None:
    path = RUNS / run_id / "raw" / f"{task_id}.json"
    if not path.is_file():
        return None
    record = read_json(path)
    parsed = record.get("answer") or record.get("parsed") or {}
    return parsed if isinstance(parsed, dict) else None


def _recon_stratum(figure_name: str, gt: dict) -> str:
    from benchmark.v016.decompose import template_stratum

    entry = gt.get(figure_name)
    return template_stratum(entry.get("reactionTemplate") or {}) if entry else "unknown"


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    subset = read_json(DATASETS / "recon_dev_subset.json")["tasks"]
    gt = read_json(DATA / "derived" / "GT_RECON.json")["figures"]
    rows: list[dict] = []
    # pick at most one figure per stratum, in task order
    seen_strata: Counter = Counter()
    chosen = []
    for task in subset:
        figure = (task.get("meta") or {}).get("figureName") or ""
        stratum = _recon_stratum(figure, gt)
        if seen_strata[stratum] >= 1:
            continue
        seen_strata[stratum] += 1
        chosen.append((task, stratum))
        if len(chosen) >= 3:
            break
    for task, stratum in chosen:
        parsed = _prediction("v016-recon-dev-E04", task["taskId"]) or {}
        figure = (task.get("meta") or {}).get("figureName") or ""
        gold = gt.get(figure) or {}
        predictions = parsed.get("examples") or parsed.get("reactions") or []
        if not isinstance(predictions, list):
            predictions = []
        for index, prediction in enumerate(predictions[:MAX_PER_SOURCE]):
            rows.append(
                {
                    "sampleId": f"recon:{task['taskId']}:{index}",
                    "track": "recon",
                    "pairKey": figure,
                    "stratum": stratum,
                    "prediction": prediction,
                    "evidenceQuote": (prediction or {}).get("evidenceQuote") if isinstance(prediction, dict) else None,
                    "sourcePage": (prediction or {}).get("sourcePage") if isinstance(prediction, dict) else None,
                    "referenceAvailable": bool(gold.get("detailedReactions")),
                    "verdict": None,
                    "editedSmiles": None,
                    "missingReaction": None,
                    "timeSpentSeconds": None,
                    "notes": None,
                }
            )
    subset_doc = read_json(DATASETS / "doc_dev_subset.json")["tasks"]
    for task in subset_doc[:2]:
        parsed = _prediction("v016-doc-dev-E04", task["taskId"]) or {}
        reactions = parsed.get("reactions") or []
        if not isinstance(reactions, list):
            reactions = []
        for index, reaction in enumerate(reactions[:MAX_PER_SOURCE]):
            rows.append(
                {
                    "sampleId": f"doc:{task['taskId']}:{index}",
                    "track": "doc",
                    "pairKey": (task.get("meta") or {}).get("paper"),
                    "stratum": None,
                    "prediction": reaction,
                    "evidenceQuote": (reaction or {}).get("evidenceQuote") if isinstance(reaction, dict) else None,
                    "sourcePage": (reaction or {}).get("sourcePage") if isinstance(reaction, dict) else None,
                    "referenceAvailable": False,
                    "verdict": None,
                    "editedSmiles": None,
                    "missingReaction": None,
                    "timeSpentSeconds": None,
                    "notes": None,
                }
            )
    jsonl = OUT_DIR / "HUMAN_AUDIT_SAMPLE.jsonl"
    with jsonl.open("w", encoding="utf-8", newline="\n") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    protocol = OUT_DIR / "HUMAN_AUDIT_PROTOCOL.md"
    protocol.write_text(
        "# First human-audit pilot (V0.1.6)\n"
        "\n"
        "Status: **prepared, not performed**. No human auditor was available in this session, so\n"
        "`VRPH` stays a modelled estimate and nothing below is reported as a measured human rate.\n"
        "\n"
        "## Sample\n"
        f"- file: `{jsonl.relative_to(REPO).as_posix()}` ({len(rows)} predicted reactions)\n"
        "- reconstruction: up to one dev figure per template stratum (single / labeled_multi /\n"
        "  ambiguous_multi / fixed), first 8 printed examples each;\n"
        "- documents: the two V0.1.6 document-dev papers, first 8 predicted reactions each;\n"
        "- selection is deterministic (task order + declared cap); the sample is development data,\n"
        "  not the blind set.\n"
        "\n"
        "## Procedure (per row, one row at a time)\n"
        "1. Open the cited page/quote in the source PDF (or the R-group figure) and compare it with\n"
        "   `prediction`.\n"
        "2. Set `verdict` to exactly one of `confirm`, `edit`, `reject`, `missing`.\n"
        "3. For `edit`, write the corrected reaction JSON into `editedSmiles`; for `missing`, write\n"
        "   the reaction the extraction missed into `missingReaction`; for `reject`, give a one-line\n"
        "   `notes` reason.\n"
        "4. Record `timeSpentSeconds` for the row (wall clock, including reading the evidence).\n"
        "5. Do not consult the reference annotations while timing; only the printed figure/paper.\n"
        "\n"
        "## What the timing feeds\n"
        "- `VRPH = verified reactions / human hours` from the sum of `timeSpentSeconds` over rows\n"
        "  whose verdict is `confirm` or `edit` (a `reject` costs time but produces no verified row);\n"
        "- `C_verified = (machine tokens priced + human hours priced) / verified reactions`.\n"
        "\n"
        "## Honest limits\n"
        "- n is a pilot, not a productivity measurement; a single auditor's timing has no confidence\n"
        "  interval and the rows are not a random sample of the corpus;\n"
        "- the Web Workbench import of this sample (ReviewPackage projection) is a V0.1.7 item; this\n"
        "  pilot is a JSONL so it can be run without any UI work.\n",
        encoding="utf-8",
    )
    payload = {
        "schema": "chemex.v016.human-audit-package/1",
        "generatedAt": utc_now(),
        "status": "prepared_not_performed",
        "rows": len(rows),
        "byTrack": dict(Counter(row["track"] for row in rows)),
        "sampleFile": jsonl.relative_to(REPO).as_posix(),
        "protocolFile": protocol.relative_to(REPO).as_posix(),
        "vrph": {"mode": "modelled", "measured": False},
    }
    write_json(OUT_DIR / "HUMAN_AUDIT_STATUS.json", payload)
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
