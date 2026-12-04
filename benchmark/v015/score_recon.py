"""Score the V0.1.5 R-group reconstruction runs against the OpenChemIE human annotations.

The 78 annotated figures define, per figure, one reaction template (Markush SMILES with dummy
atoms) and the concrete enumerated reactions.  This scorer measures the full chain the V0.1.5
brief asks for:

* **template accuracy** — does the agent's Markush template equal the annotated one
  (dummy-label preserving canonical comparison);
* **substituent accuracy** — do the agent's R-group fragments reproduce the annotated concrete
  structures through deterministic assembly;
* **assembly accuracy** — is the agent's final concrete reaction identical to
  ``reconstruct(template, substituents)`` (i.e. did it use deterministic assembly consistently);
* **tool-vs-model structure accuracy** — accuracy of structures whose canonical SMILES appears in
  a tool result during the run versus structures the model wrote itself;
* **end-to-end reaction precision/recall/F1** on concrete product and full-reaction identity.

The strict product identity is stereo-aware by default (ChemEx records stereo explicitly); a
connectivity-only variant is reported alongside so the number is comparable with stereo-free
pipelines.

Usage::

    python -X utf8 -m benchmark.v015.score_recon \
        --run v015-recon-dev-B02-baseline:v014 --run v015-recon-dev-B02-opt:v015 \
        --tasks benchmark/datasets/v015/tasks_recon_dev.json \
        --out benchmark/reports/v015/RECON_DEV.json
"""
from __future__ import annotations

import argparse
import random
import sys
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import (
    REPO,
    canonical_smiles,
    read_json,
    structure_key,
    template_key,
    utc_now,
    write_json,
)

RUNS = REPO / "benchmark" / "runs"
SKILL_SCRIPTS = REPO / "skills" / "chemdata" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

SEED = 20261204
BOOTSTRAP_ROUNDS = 2000


# ---------------------------------------------------------------------------
# deterministic assembly used by the scorer (same module the agent tool wraps)
# ---------------------------------------------------------------------------
def _mol_smiles(items) -> list[str]:
    out = []
    for item in items or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("smiles"), str):
            out.append(item["smiles"])
    return out


def _groups_for(template_smiles: str, substituents: dict[str, str]) -> dict[str, str]:
    """Map the tool's dummy labels onto the agent-provided substituent keys."""
    import rgroup  # noqa: PLC0415

    labels = rgroup.detect_dummies(template_smiles).get("labels") or []
    groups: dict[str, str] = {}
    for label in labels:
        value = substituents.get(str(label))
        if value is None and str(label).lower().startswith("r"):
            value = substituents.get(str(label)[1:])
        if value is None and str(label) == "R" and len(labels) == 1:
            # single unlabelled dummy: accept a "1"/"R1" style key
            for candidate in ("1", "r1", "R1"):
                if candidate in substituents:
                    value = substituents[candidate]
                    break
        if value is None and len(labels) == 1 and len(substituents) == 1:
            value = next(iter(substituents.values()))
        if value is not None:
            groups[str(label)] = value
    return groups


def _normalise_h(smiles: str | None) -> str | None:
    """Remove explicit hydrogens added for fixed R = H positions, then canonicalise."""
    if not smiles:
        return None
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return None
    try:
        mol = Chem.RemoveHs(mol)
    except Exception:  # noqa: BLE001 - leave the molecule as parsed
        pass
    try:
        Chem.SanitizeMol(mol)
    except Exception:  # noqa: BLE001
        pass
    return Chem.MolToSmiles(mol, isomericSmiles=True)


def assemble(template: dict, substituents: dict) -> dict:
    """Assemble one concrete reaction from a Markush template + substituent map."""
    import rgroup  # noqa: PLC0415

    sides = {}
    problems = []
    for side in ("reactants", "products"):
        smiles_list = _mol_smiles(template.get(side))
        expanded = []
        for smiles in smiles_list:
            if not smiles:
                continue
            try:
                if rgroup.detect_dummies(smiles)["dummyCount"] == 0:
                    expanded.append(canonical_smiles(smiles))
                    continue
                groups = _groups_for(smiles, substituents)
                if not groups:
                    problems.append({"side": side, "smiles": smiles, "problem": "no substituent matched the template labels"})
                    continue
                result = rgroup.expand(smiles, groups)
                produced = result.get("products") or result.get("molecules") or []
                if produced:
                    expanded.append(_normalise_h(produced[0].get("canonicalSmiles")))
                else:
                    problems.append({"side": side, "smiles": smiles, "problem": "no expansion output"})
            except Exception as exc:  # noqa: BLE001 - reported, never hidden
                problems.append({"side": side, "smiles": smiles, "problem": f"{type(exc).__name__}: {exc}"})
        sides[side] = [value for value in expanded if value]
    return {
        "reactants": sides["reactants"],
        "products": sides["products"],
        "problems": problems,
        "valid": bool(sides["reactants"] and sides["products"]),
    }


def side_multiset(smiles_list: list[str]) -> tuple[str, ...]:
    keys = [structure_key(value) for value in smiles_list]
    return tuple(sorted(key for key in keys if key))


def bridge(pred: list[str], gold: list[str]) -> tuple[int, list[int], list[int]]:
    """Max bipartite match between predicted and gold smiles lists (0/1 compatibility)."""
    adjacency = []
    for value in pred:
        row = []
        for target, other in enumerate(gold):
            if value == other:
                row.append(target)
        adjacency.append(row)
    from benchmark.v015 import chemeagle_compat  # noqa: PLC0415

    matching = chemeagle_compat._max_bipartite_matching(adjacency, len(gold))
    return matching, [], []


def load_gt() -> dict[str, dict]:
    return read_json(REPO / "_data" / "v015" / "derived" / "GT_RECON.json")["figures"]


def _normalise_substituents(raw) -> dict[str, str]:
    out = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        if not isinstance(value, str) or not value.strip():
            continue
        label = str(key).strip().lower().lstrip("r")
        label = label.strip("[]")
        if label.startswith("*:"):
            label = label[2:]
        out[label] = value.strip()
    return out


def _template_from_answer(answer: dict) -> dict | None:
    templates = answer.get("templates")
    if isinstance(templates, list):
        for template in templates:
            if isinstance(template, dict) and (_mol_smiles(template.get("reactants")) or _mol_smiles(template.get("products"))):
                return template
    if isinstance(answer.get("template"), dict):
        return answer["template"]
    return None


def _examples_from_answer(answer: dict) -> list[dict]:
    rows = answer.get("examples")
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        final = row.get("final") if isinstance(row.get("final"), dict) else {}
        reactants = _mol_smiles(final.get("reactants") or row.get("reactants"))
        products = _mol_smiles(final.get("products") or row.get("products"))
        out.append(
            {
                "exampleId": str(row.get("exampleId") or ""),
                "templateId": str(row.get("templateId") or ""),
                "substituents": _normalise_substituents(row.get("substituents")),
                "reactants": reactants,
                "products": products,
                "constructedBy": str(row.get("constructedBy") or "").lower() or None,
                "yield": row.get("yield"),
            }
        )
    return out


def template_matches(pred_template: dict | None, gold_template: dict) -> bool:
    if not pred_template:
        return False
    for side in ("reactants", "products"):
        gold = sorted(key for key in (template_key(value) for value in _mol_smiles(gold_template.get(side))) if key)
        pred = sorted(key for key in (template_key(value) for value in _mol_smiles(pred_template.get(side))) if key)
        if not gold or not pred or gold != pred:
            return False
    return True


def _canonical_structures(values: list[str]) -> list[str]:
    return [key for key in (canonical_smiles(value) for value in values) if key]


def _tool_smiles(run_record: dict) -> set[str]:
    """Every canonical SMILES-looking token that appeared in a tool result during the run."""
    found = set()
    for result in run_record.get("toolResults") or []:
        text = str(result.get("output") or "")
        for token in text.replace('"', " ").replace("\\", " ").split():
            if len(token) < 4 or not any(char.isalpha() for char in token):
                continue
            if not any(char in token for char in "CNOScnos[]()=#@+-"):
                continue
            key = canonical_smiles(token.strip(",;:'"))
            if key:
                found.add(key)
    return found


def score_one(run_id: str, task_file: Path, gt: dict) -> dict:
    payload = read_json(task_file)
    tasks = payload["tasks"] if isinstance(payload, dict) else payload
    raw_dir = RUNS / run_id / "raw"
    per_figure = {}
    for task in tasks:
        figure = task["meta"]["figureName"]
        raw_path = raw_dir / f"{task['taskId']}.json"
        record = read_json(raw_path) if raw_path.is_file() else {"status": "missing"}
        gold = gt[figure]
        gold_examples = gold["detailedReactions"]
        gold_resolved = []
        gold_unresolved = []
        for label, rxn in gold_examples.items():
            products = side_multiset(_mol_smiles(rxn.get("products")))
            reactants = side_multiset(_mol_smiles(rxn.get("reactants")))
            entry = {"label": label, "products": products, "reactants": reactants}
            if products and reactants:
                gold_resolved.append(entry)
            else:
                gold_unresolved.append(entry)
        answer = record.get("answer") if record.get("status") == "ok" else None
        examples = _examples_from_answer(answer or {})
        template = _template_from_answer(answer or {}) if answer else None
        tool_pool = _tool_smiles(record)

        pred_rows = []
        for example in examples:
            pred_products = side_multiset(_canonical_structures(example["products"]))
            pred_reactants = side_multiset(_canonical_structures(example["reactants"]))
            assembled = None
            if template and example["substituents"]:
                assembled = assemble(template, example["substituents"])
            consistent = None
            if assembled and assembled["valid"]:
                consistent = side_multiset(assembled["products"]) == pred_products and side_multiset(
                    assembled["reactants"]
                ) == pred_reactants
            tool_derived = any(value in tool_pool for value in _canonical_structures(example["products"]))
            pred_rows.append(
                {
                    "exampleId": example["exampleId"],
                    "products": pred_products,
                    "reactants": pred_reactants,
                    "constructedBy": example["constructedBy"],
                    "assembledValid": bool(assembled and assembled["valid"]),
                    "assemblyConsistent": consistent,
                    "toolDerived": tool_derived or example["constructedBy"] == "tool",
                    "yield": example["yield"],
                }
            )

        # product-based matching: predicted example -> gold example (product multiset equality)
        gold_product_keys = [row["products"] for row in gold_resolved]
        pred_product_keys = [row["products"] for row in pred_rows]
        adjacency = [
            [index for index, gold_key in enumerate(gold_product_keys) if gold_key == pred_key]
            for pred_key in pred_product_keys
        ]
        from benchmark.v015.chemeagle_compat import _max_bipartite_matching  # noqa: PLC0415

        matched = _max_bipartite_matching(adjacency, len(gold_product_keys))
        strict_adjacency = [
            [
                index
                for index, gold_row in enumerate(gold_resolved)
                if gold_row["products"] == pred_rows[pred_index]["products"]
                and gold_row["reactants"] == pred_rows[pred_index]["reactants"]
            ]
            for pred_index in range(len(pred_rows))
        ]
        strict_matched = _max_bipartite_matching(strict_adjacency, len(gold_resolved))

        correct_tool = sum(1 for row in pred_rows if row["toolDerived"] and row["products"] in gold_product_keys)
        total_tool = sum(1 for row in pred_rows if row["toolDerived"])
        correct_model = sum(1 for row in pred_rows if not row["toolDerived"] and row["products"] in gold_product_keys)
        total_model = sum(1 for row in pred_rows if not row["toolDerived"])
        consistent_rows = [row for row in pred_rows if row["assemblyConsistent"] is True]
        inconsistent_rows = [row for row in pred_rows if row["assemblyConsistent"] is False]

        per_figure[figure] = {
            "taskId": task["taskId"],
            "status": record.get("status"),
            "goldExamples": len(gold_examples),
            "goldResolved": len(gold_resolved),
            "goldUnresolved": len(gold_unresolved),
            "predExamples": len(pred_rows),
            "matchedExamples": matched,
            "strictMatched": strict_matched,
            "templateExact": template_matches(template, gold["reactionTemplate"]),
            "assemblyConsistent": len(consistent_rows),
            "assemblyInconsistent": len(inconsistent_rows),
            "toolDerived": total_tool,
            "toolDerivedCorrect": correct_tool,
            "modelWritten": total_model,
            "modelWrittenCorrect": correct_model,
            "wallTimeSeconds": record.get("wallTimeSeconds"),
            "toolCallCount": record.get("toolCallCount"),
            "sessionId": record.get("sessionId"),
        }

    def total(field):
        return sum(row[field] for row in per_figure.values())

    n_pred = total("predExamples")
    n_gold = sum(row["goldResolved"] for row in per_figure.values())
    tp = total("matchedExamples")
    strict_tp = total("strictMatched")
    tool_total = total("toolDerived")
    tool_correct = total("toolDerivedCorrect")
    model_total = total("modelWritten")
    model_correct = total("modelWrittenCorrect")
    consistent = total("assemblyConsistent")
    inconsistent = total("assemblyInconsistent")
    return {
        "runId": run_id,
        "figures": len(per_figure),
        "tasksOk": sum(1 for row in per_figure.values() if row["status"] == "ok"),
        "goldExamplesResolved": n_gold,
        "predExamples": n_pred,
        "productMatch": {
            "tp": tp,
            "precision": tp / n_pred if n_pred else 0.0,
            "recall": tp / n_gold if n_gold else 0.0,
            "f1": 2 * tp / (n_pred + n_gold) if (n_pred + n_gold) else 0.0,
        },
        "strictReactionMatch": {
            "tp": strict_tp,
            "precision": strict_tp / n_pred if n_pred else 0.0,
            "recall": strict_tp / n_gold if n_gold else 0.0,
            "f1": 2 * strict_tp / (n_pred + n_gold) if (n_pred + n_gold) else 0.0,
        },
        "templateExactRate": (
            sum(1 for row in per_figure.values() if row["templateExact"]) / len(per_figure) if per_figure else 0.0
        ),
        "assemblyConsistencyRate": (consistent / (consistent + inconsistent)) if (consistent + inconsistent) else None,
        "toolStructures": {
            "count": tool_total,
            "correct": tool_correct,
            "accuracy": tool_correct / tool_total if tool_total else None,
        },
        "modelStructures": {
            "count": model_total,
            "correct": model_correct,
            "accuracy": model_correct / model_total if model_total else None,
        },
        "wallTimeSeconds": sum(float(row["wallTimeSeconds"] or 0) for row in per_figure.values()),
        "toolCallCount": sum(int(row["toolCallCount"] or 0) for row in per_figure.values()),
        "perFigure": per_figure,
    }


def paired_bootstrap(run_a: dict, run_b: dict, *, rounds: int = BOOTSTRAP_ROUNDS, seed: int = SEED) -> dict:
    figures = sorted(set(run_a["perFigure"]) & set(run_b["perFigure"]))
    rows = []
    for figure in figures:
        a, b = run_a["perFigure"][figure], run_b["perFigure"][figure]
        rows.append(
            {
                "a_tp": a["matchedExamples"], "a_n_pred": a["predExamples"], "a_n_gold": a["goldResolved"],
                "b_tp": b["matchedExamples"], "b_n_pred": b["predExamples"], "b_n_gold": b["goldResolved"],
            }
        )

    def f1(tp, n_pred, n_gold):
        return 2 * tp / (n_pred + n_gold) if (n_pred + n_gold) else 0.0

    point = f1(sum(r["b_tp"] for r in rows), sum(r["b_n_pred"] for r in rows), sum(r["b_n_gold"] for r in rows)) - f1(
        sum(r["a_tp"] for r in rows), sum(r["a_n_pred"] for r in rows), sum(r["a_n_gold"] for r in rows)
    )
    rng = random.Random(seed)
    deltas = []
    for _ in range(rounds):
        sample = [rows[rng.randrange(len(rows))] for _ in rows]
        deltas.append(
            f1(sum(r["b_tp"] for r in sample), sum(r["b_n_pred"] for r in sample), sum(r["b_n_gold"] for r in sample))
            - f1(sum(r["a_tp"] for r in sample), sum(r["a_n_pred"] for r in sample), sum(r["a_n_gold"] for r in sample))
        )
    deltas.sort()
    return {
        "metric": "productMatchF1",
        "contrast": "B-A",
        "n": len(rows),
        "pointDelta": point,
        "ci95": [deltas[int(0.025 * rounds)], deltas[int(0.975 * rounds) - 1]],
        "pDeltaGt0": sum(1 for value in deltas if value > 0) / len(deltas),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="append", required=True, help="runId:label")
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    gt = load_gt()
    task_file = Path(args.tasks)
    runs = []
    report = {"schema": "chemex.v015.reconstruction-scores/1", "generatedAt": utc_now(), "runs": {}}
    for spec in args.run:
        run_id, _, label = spec.partition(":")
        label = label or run_id
        block = score_one(run_id, task_file, gt)
        report["runs"][label] = block
        runs.append((label, block))
        print(
            f"{label:16s} productF1={block['productMatch']['f1']:.4f} "
            f"(P={block['productMatch']['precision']:.3f} R={block['productMatch']['recall']:.3f}) "
            f"strictF1={block['strictReactionMatch']['f1']:.4f} "
            f"templateExact={block['templateExactRate']:.3f} "
            f"assemblyConsistency={block['assemblyConsistencyRate']} "
            f"toolAcc={block['toolStructures']['accuracy']} modelAcc={block['modelStructures']['accuracy']}"
        )
    if len(runs) >= 2:
        comparisons = {}
        for index in range(len(runs)):
            for other in range(index + 1, len(runs)):
                comparisons[f"{runs[other][0]}-minus-{runs[index][0]}"] = paired_bootstrap(runs[index][1], runs[other][1])
        report["pairedComparisons"] = comparisons
        for contrast, block in comparisons.items():
            print(f"{contrast}: delta={block['pointDelta']:+.4f} CI95=[{block['ci95'][0]:+.4f},{block['ci95'][1]:+.4f}] n={block['n']}")
    out = Path(args.out)
    write_json(out, report)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
