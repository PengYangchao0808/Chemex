#!/usr/bin/env python3
"""Score T5 complex-scope / R-group extraction.

Two references exist and neither is human Gold:

* **silver machine reference** (RxnMiner/UniParser, machine extracted) — used for *consistency*
  metrics only: template/example counts, condition text overlap, yield-value overlap, concrete
  product-SMILES overlap, Markush/stereo flags;
* **independent verification reference** (``verified-reference.json``) — a separate vision pass that
  ran outside every scored arm and never saw an arm answer.  It is reported as agent-verified, NOT
  as human Gold, and the report says so.

Field agreement against the verification reference is the only accuracy-shaped number in this file.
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

from benchmark.v014.common import REPORTS, RUNS, read_json, utc_now, write_json  # noqa: E402

TOKEN_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*|\d+(?:\.\d+)?")
YIELD_RE = re.compile(r"(\d+(?:\.\d+)?)\s*%")
STOPWORDS = {
    "the", "and", "with", "for", "was", "were", "then", "gave", "gives", "obtained", "afforded",
    "reaction", "conditions", "equiv", "equivalent", "yield", "isolated", "step", "scheme", "table",
}


def tokens(text: str) -> set[str]:
    return {token.lower() for token in TOKEN_RE.findall(text or "") if token.lower() not in STOPWORDS}


def condition_texts(node) -> list[str]:
    """Flatten the many condition shapes silver/agents emit into a list of strings."""
    out: list[str] = []
    if isinstance(node, list):
        for item in node:
            out.extend(condition_texts(item))
    elif isinstance(node, dict):
        if "text" in node and isinstance(node["text"], str):
            out.append(node["text"])
        for key in ("conditions", "role"):
            if key in node and key != "text":
                continue
        for value in node.values():
            if isinstance(value, (list, dict)):
                out.extend(condition_texts(value))
    elif isinstance(node, str):
        out.append(node)
    return out


def collect_smiles(node) -> list[str]:
    out: list[str] = []
    if isinstance(node, list):
        for item in node:
            out.extend(collect_smiles(item))
    elif isinstance(node, dict):
        for key in ("smiles", "SMILES"):
            value = node.get(key)
            if isinstance(value, str) and value.strip():
                out.append(value.strip())
        for key, value in node.items():
            if key in ("smiles", "SMILES"):
                continue
            if isinstance(value, (list, dict)):
                out.extend(collect_smiles(value))
    return out


def canonical(smiles: str) -> tuple[str | None, str | None]:
    try:
        from rdkit import Chem, RDLogger

        RDLogger.DisableLog("rdApp.*")
        molecule = Chem.MolFromSmiles(smiles)
        if molecule is None:
            return None, None
        return Chem.MolToSmiles(molecule, isomericSmiles=True), Chem.MolToSmiles(molecule, isomericSmiles=False)
    except Exception:  # noqa: BLE001
        return None, None


def silver_signals(reference: dict, sample_meta: dict) -> dict:
    extraction = reference.get("extraction") or {}
    templates = extraction.get("reaction_templates") or []
    examples = extraction.get("selected_examples") or []
    conditions: list[str] = []
    for template in templates:
        conditions.extend(condition_texts(template.get("conditions")))
    for example in examples:
        conditions.extend(condition_texts(example.get("conditions")))
    descriptions = "\n".join(str(example.get("description") or "") for example in examples)
    silver_yields = sorted({match for match in YIELD_RE.findall(descriptions)})
    product_smiles = []
    for example in examples:
        product_smiles.extend(collect_smiles(example.get("products")))
    markush = bool(
        sample_meta.get("markush")
        or any("*" in smiles for smiles in collect_smiles(templates))
        or (reference.get("selectionFeatures") or {}).get("rgroupIdentifierCount")
        or (reference.get("selectionFeatures") or {}).get("dummySmilesCount")
    )
    stereo = any(any(token in smiles for token in ("@", "/", "\\")) for smiles in product_smiles)
    return {
        "templateCount": len(templates),
        "exampleCount": len(examples),
        "conditions": conditions,
        "yieldValues": silver_yields,
        "productSmiles": product_smiles,
        "markush": markush,
        "stereo": stereo,
        "selectionReactionCount": sample_meta.get("reactionCount"),
    }


def agent_signals(answer: dict | None) -> dict | None:
    if not answer:
        return None
    templates = answer.get("templates") if isinstance(answer.get("templates"), list) else []
    examples = answer.get("examples") if isinstance(answer.get("examples"), list) else []
    conditions = condition_texts(templates) + condition_texts(examples)
    yields = answer.get("yields") if isinstance(answer.get("yields"), list) else []
    for example in examples:
        if isinstance(example, dict) and example.get("yield"):
            yields.append(str(example["yield"]))
    agent_yields = sorted({match for value in yields for match in YIELD_RE.findall(str(value))})
    product_smiles = []
    for example in examples:
        product_smiles.extend(collect_smiles(example.get("products")))
    if not product_smiles:
        product_smiles = collect_smiles(templates)
    markush = bool(answer.get("hasMarkush")) or any(
        "[*" in smiles or "*:" in smiles for smiles in collect_smiles(templates)
    )
    stereo_values = answer.get("stereoDescriptors") if isinstance(answer.get("stereoDescriptors"), list) else []
    stereo_text = " ".join(str(value) for value in stereo_values) + " " + " ".join(
        str(example.get("stereo") or "") for example in examples if isinstance(example, dict)
    )
    stereo = bool(re.search(r"\b[REZS]\b|\(R\)|\(S\)|\bcis\b|\btrans\b", stereo_text))
    rgroups = answer.get("rGroups") if isinstance(answer.get("rGroups"), list) else []
    return {
        "templateCount": len(templates),
        "exampleCount": len(examples),
        "conditions": conditions,
        "yieldValues": agent_yields,
        "productSmiles": product_smiles,
        "markush": markush,
        "stereo": stereo,
        "rgroupLabels": [str(item.get("label")) for item in rgroups if isinstance(item, dict)],
        "reactionCount": answer.get("reactionCount"),
    }


def _f1(pred: set[str], gold: set[str]) -> dict:
    if not pred and not gold:
        return {"precision": None, "recall": None, "f1": None, "pred": 0, "gold": 0}
    overlap = len(pred & gold)
    precision = overlap / len(pred) if pred else 0.0
    recall = overlap / len(gold) if gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {"precision": precision, "recall": recall, "f1": f1, "pred": len(pred), "gold": len(gold)}


def score_task(answer: dict | None, reference: dict, sample_meta: dict, verified: dict | None) -> dict:
    result = {"answerParsed": answer is not None, "silver": None, "verified": None}
    if not answer:
        return result
    silver = silver_signals(reference, sample_meta)
    agent = agent_signals(answer)
    cond_score = _f1(tokens(" ".join(agent["conditions"])), tokens(" ".join(silver["conditions"])))
    yield_score = _f1(set(agent["yieldValues"]), set(silver["yieldValues"]))
    product_score = _f1(set(agent["productSmiles"]), set(silver["productSmiles"]))
    template_exact = agent["templateCount"] == silver["templateCount"]
    result["silver"] = {
        "conditionTokenF1": cond_score,
        "yieldValueF1": yield_score,
        "productSmilesSetF1": product_score,
        "templateCount": {"agent": agent["templateCount"], "silver": silver["templateCount"], "exact": template_exact,
                          "absError": abs(agent["templateCount"] - silver["templateCount"])},
        "exampleCount": {"agent": agent["exampleCount"], "silver": silver["exampleCount"],
                         "recall": (min(agent["exampleCount"], silver["exampleCount"]) / silver["exampleCount"])
                         if silver["exampleCount"] else None},
        "markushAgreement": agent["markush"] == silver["markush"],
        "stereoAgreement": agent["stereo"] == silver["stereo"],
    }
    if verified:
        fields = {}
        if verified.get("reactionCount") is not None and agent.get("reactionCount") is not None:
            fields["reactionCount"] = {
                "agent": agent["reactionCount"],
                "verified": verified["reactionCount"],
                "exact": _as_int(agent["reactionCount"]) == _as_int(verified["reactionCount"]),
                "absError": abs((_as_int(agent["reactionCount"]) or 0) - (_as_int(verified["reactionCount"]) or 0)),
            }
        if verified.get("exampleCount") is not None:
            fields["exampleCount"] = {
                "agent": agent["exampleCount"],
                "verified": verified["exampleCount"],
                "recall": (min(agent["exampleCount"], verified["exampleCount"]) / verified["exampleCount"])
                if verified["exampleCount"] else None,
            }
        if verified.get("hasMarkush") is not None:
            fields["hasMarkush"] = {"agent": agent["markush"], "verified": bool(verified["hasMarkush"]),
                                    "exact": agent["markush"] == bool(verified["hasMarkush"])}
        if verified.get("rGroupLabels"):
            expected = {str(label).lower() for label in verified["rGroupLabels"]}
            got = {str(label).lower() for label in agent.get("rgroupLabels") or []}
            fields["rGroupLabels"] = {"agent": sorted(got), "verified": sorted(expected),
                                      "recall": len(got & expected) / len(expected) if expected else None}
        if verified.get("conditionKeywords"):
            expected = {str(token).lower() for token in verified["conditionKeywords"]}
            got = tokens(" ".join(agent["conditions"]))
            fields["conditionKeywords"] = {
                "verified": sorted(expected),
                "recall": len(got & expected) / len(expected) if expected else None,
            }
        if verified.get("yieldValues"):
            expected = {str(value) for value in verified["yieldValues"]}
            got = set(agent["yieldValues"])
            fields["yieldValues"] = {"agent": sorted(got), "verified": sorted(expected),
                                     "recall": len(got & expected) / len(expected) if expected else None}
        if verified.get("stereoSignal") is not None:
            fields["stereo"] = {"agent": bool(agent["stereo"]), "verified": bool(verified["stereoSigned"] if "stereoSigned" in verified else verified["stereoSigned"]),
                                "exact": bool(agent["stereo"]) == bool(verified.get("stereoSigned"))}
        result["verified"] = {"fields": fields, "referenceFile": verified.get("referenceFile")}
    return result


def _as_int(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _mean(values: list[float]) -> float | None:
    return sum(values) / len(values) if values else None


def aggregate(records: list[dict]) -> dict:
    parsed = [record for record in records if record.get("silver")]
    def metric(path):
        values = []
        for record in parsed:
            node = record
            for key in path:
                node = (node or {}).get(key) if isinstance(node, dict) else None
            if isinstance(node, (int, float)):
                values.append(float(node))
        return _mean(values)

    verified_records = [record for record in parsed if record.get("verified")]
    verified_fields: dict[str, dict] = {}
    for record in verified_records:
        for field, payload in (record.get("verified") or {}).get("fields", {}).items():
            bucket = verified_fields.setdefault(field, {"values": [], "exact": [], "recall": []})
            if payload.get("exact") is not None:
                bucket["exact"].append(1.0 if payload["exact"] else 0.0)
            if payload.get("recall") is not None:
                bucket["recall"].append(float(payload["recall"]))
            if payload.get("absError") is not None:
                bucket["values"].append(float(payload["absError"]))
    result = {
        "tasks": len(records),
        "scoreable": len(parsed),
        "completionRate": len(parsed) / len(records) if records else None,
        "templateCountExactRate": _mean(
            [1.0 if record["silver"]["templateCount"]["exact"] else 0.0 for record in parsed]
        ),
        "templateCountAbsError": metric(["silver", "templateCount", "absError"]),
        "exampleCountRecall": _mean(
            [
                record["silver"]["exampleCount"]["recall"]
                for record in parsed
                if record["silver"]["exampleCount"]["recall"] is not None
            ]
        ),
        "markushAgreement": metric(["silver", "markushAgreement"]),
        "stereoAgreement": metric(["silver", "stereoAgreement"]),
        "conditionTokenF1": metric(["silver", "conditionTokenF1", "f1"]),
        "yieldValueF1": metric(["silver", "yieldValueF1", "f1"]),
        "productSmilesSetF1": metric(["silver", "productSmilesSetF1", "f1"]),
        "verifiedReference": {
            "figures": len(verified_records),
            "fieldAgreement": {
                field: {
                    "exactAgreement": _mean(bucket["exact"]),
                    "meanRecall": _mean(bucket["recall"]),
                    "meanAbsError": _mean(bucket["values"]),
                    "evaluated": max(len(bucket["exact"]), len(bucket["recall"]), len(bucket["values"])),
                }
                for field, bucket in verified_fields.items()
            },
        },
    }
    return result


def score_run(run_id: str, task_payload: dict, verified_reference: dict | None) -> dict:
    run_dir = RUNS / run_id
    run_summary = read_json(run_dir / "run.json") if (run_dir / "run.json").is_file() else {}
    records = []
    for task in task_payload["tasks"]:
        raw_path = run_dir / "raw" / f"{task['taskId']}.json"
        raw = read_json(raw_path) if raw_path.is_file() else {}
        reference = read_json(REPO / task["meta"]["machineReference"])
        verified = (verified_reference or {}).get("figures", {}).get(task["meta"]["figureId"])
        scored = score_task(raw.get("answer"), reference, task["meta"], verified)
        records.append(
            {
                "taskId": task["taskId"],
                "figureId": task["meta"]["figureId"],
                "status": raw.get("status"),
                "errorKind": raw.get("errorKind"),
                "wallTimeSeconds": raw.get("wallTimeSeconds"),
                "toolCallCount": raw.get("toolCallCount"),
                "toolNames": raw.get("toolNames"),
                **scored,
            }
        )
    return {"runId": run_id, "arm": run_summary.get("arm"), "aggregate": aggregate(records), "perTask": records}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", required=True)
    parser.add_argument("--tasks", default="benchmark/v014/tasks/t5.json")
    parser.add_argument("--verified", default="benchmark/reports/v014/t5/verified-reference.json")
    parser.add_argument("--out", default="benchmark/reports/v014/t5")
    args = parser.parse_args()
    task_payload = read_json(REPO / args.tasks)
    verified_path = REPO / args.verified
    verified = read_json(verified_path) if verified_path.is_file() else None
    arms = {}
    for run_id in [item.strip() for item in args.runs.split(",") if item.strip()]:
        arms[run_id] = score_run(run_id, task_payload, verified)
        print(f"{run_id}: {json.dumps(arms[run_id]['aggregate'], ensure_ascii=False)[:500]}")
    report = {
        "schemaVersion": "chemex-v014-t5-rgroup-benchmark/1.0.0",
        "generatedAt": utc_now(),
        "track": "T5",
        "dataset": task_payload.get("dataset"),
        "referenceProvenance": {
            "silver": {
                "confidence": "machine_extracted",
                "humanVerified": False,
                "usage": "consistency only; never reported as accuracy or Gold",
                "file": (REPO / task_payload["tasks"][0]["meta"]["machineReference"]).relative_to(REPO).as_posix(),
            },
            "verificationReference": {
                "confidence": "agent_verified_independent_vision_pass",
                "humanVerified": False,
                "usage": "field agreement reported with an explicit non-human caveat",
                "file": verified.get("provenance", {}).get("file") if verified else None,
                "figures": len((verified or {}).get("figures", {})),
            },
        },
        "scoringRule": {
            "silverConsistency": "template/example counts, condition token F1, yield-value F1, product-SMILES set F1, Markush/stereo flag agreement — against machine-extracted silver",
            "verifiedAgreement": "reactionCount / exampleCount / hasMarkush / R-group labels / condition keywords / yield values / stereo flag agreement against the independent verification pass",
        },
        "arms": arms,
    }
    out_path = REPO / args.out / "T5_RGROUP_BENCHMARK.json"
    write_json(out_path, report)
    print(f"wrote {out_path.relative_to(REPO).as_posix()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
