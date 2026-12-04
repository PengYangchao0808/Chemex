"""Score the V0.1.5 full-paper (document-level) extraction runs.

Reference semantics (stated in the report, never silently relaxed):

* **Reaxys reference** — the 19-paper archive ships 2,149 Reaxys reaction records
  (``reactants>>products``).  That reference is incomplete (a paper may report reactions that
  Reaxys does not index), so *precision against Reaxys is a lower bound* and the report says so
  explicitly; recall against Reaxys is the scientifically meaningful "did the agent recover the
  paper's reactions" number.
* **Union reference** — for the papers that also have figure-level ChemEAGLE annotations, the
  reference is ``Reaxys ∪ figure-GT`` reactions; this reduces the false-negative credit problem.
* **Evidence support** — every predicted reaction carries ``sourcePage`` + ``evidenceQuote``;
  the quote is checked as a verbatim (whitespace-normalised) substring of that page's text layer.
  This is a mechanical verification against the real PDF, not a self-report.

Usage::

    python -X utf8 -m benchmark.v015.score_document \
        --run v015-doc-dev-B02-baseline:v014 --run v015-doc-dev-B02-opt:v015 \
        --tasks benchmark/datasets/v015/tasks_doc_dev.json \
        --out benchmark/reports/v015/DOCUMENT_DEV.json
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from pypdf import PdfReader

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import REPO, canonical_smiles, read_json, utc_now, write_json

RUNS = REPO / "benchmark" / "runs"
PDF_DIR = REPO / "_data" / "v015" / "chemeagle" / "extracted" / "PDF_groundtruth"
SKILL_SCRIPTS = REPO / "skills" / "chemdata" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

_WS = re.compile(r"\s+")


def _text(value: str) -> str:
    return _WS.sub(" ", value or "").strip()


def page_texts(pdf_path: Path) -> list[str]:
    reader = PdfReader(str(pdf_path))
    out = []
    for page in reader.pages:
        try:
            out.append(_text(page.extract_text() or ""))
        except Exception:  # noqa: BLE001
            out.append("")
    return out


def load_gt() -> dict:
    document = read_json(REPO / "_data" / "v015" / "derived" / "GT_DOCUMENT.json")["papers"]
    figure = read_json(REPO / "_data" / "v015" / "derived" / "GT_FIGURE.json")["figures"]
    linked = read_json(REPO / "benchmark" / "datasets" / "v015" / "LINKED_FIGURES.json")["figures"]
    reaxys = {}
    for paper, rows in document.items():
        signatures = {tuple(row["signature"]) for row in rows if row.get("signature")}
        reaxys[paper] = signatures
    figure_by_paper: dict[str, list] = {}
    for name, info in linked.items():
        figure_by_paper.setdefault(info["paper"], []).append(name)
    union = {}
    for paper, signatures in reaxys.items():
        extra = set()
        for name in figure_by_paper.get(paper, []):
            for rxn in figure[name]["reactions"]:
                signature = ce.reaxys_signature(rxn)
                if signature:
                    extra.add(signature)
        union[paper] = signatures | extra
    return {
        "reaxys": reaxys,
        "union": union,
        "figureByPaper": figure_by_paper,
        "figureGt": figure,
        "linked": linked,
    }


def predicted_signature(reaction: dict) -> tuple[str, str] | None:
    reactants = [key for key in (canonical_smiles(item.get("smiles")) for item in reaction.get("reactants") or [] if isinstance(item, dict)) if key]
    products = [key for key in (canonical_smiles(item.get("smiles")) for item in reaction.get("products") or [] if isinstance(item, dict)) if key]
    if not reactants or not products:
        return None
    return ".".join(sorted(reactants)), ".".join(sorted(products))


def _reaction_rows(reference: set) -> list[dict]:
    """Reaxys signature set -> ChemEAGLE reaction dicts (structure-only matching)."""
    rows = []
    for reactants, products in sorted(reference):
        rows.append(
            {
                "reactants": [{"smiles": part} for part in reactants.split(".") if part],
                "products": [{"smiles": part} for part in products.split(".") if part],
                "conditions": [],
            }
        )
    return rows


def _match(prediction_reactions: list[dict], reference: set) -> tuple[int, list[int], list[int]]:
    """ChemEAGLE soft match: exact structure multisets with reactant/condition role reconciliation."""
    rows = _reaction_rows(reference)
    if not rows:
        return 0, [], []
    return ce.count_matches(prediction_reactions, rows, use_conditions=False), [], []


def score_one(run_id: str, task_file: Path, gt: dict) -> dict:
    payload = read_json(task_file)
    tasks = payload["tasks"] if isinstance(payload, dict) else payload
    raw_dir = RUNS / run_id / "raw"
    per_paper = {}
    for task in tasks:
        paper = task["meta"]["paper"]
        raw_path = raw_dir / f"{task['taskId']}.json"
        record = read_json(raw_path) if raw_path.is_file() else {"status": "missing"}
        answer = record.get("answer") if record.get("status") == "ok" else None
        reactions = (answer or {}).get("reactions") if isinstance(answer, dict) else None
        reactions = [reaction for reaction in reactions or [] if isinstance(reaction, dict)]
        predictions = []
        valid_reaction_rows: list[dict] = []
        evidence_ok = evidence_partial = evidence_missing = evidence_out_of_range = 0
        texts = page_texts(PDF_DIR / paper)
        for reaction in reactions:
            signature = predicted_signature(reaction)
            if signature:
                valid_reaction_rows.append(reaction)
            page = reaction.get("sourcePage")
            quote = reaction.get("evidenceQuote")
            supported = partial = None
            if isinstance(page, int) and 1 <= page <= len(texts) and isinstance(quote, str) and len(_text(quote)) >= 20:
                page_text = texts[page - 1]
                normalised = _text(quote)
                supported = normalised in page_text
                if supported:
                    evidence_ok += 1
                else:
                    import difflib

                    best = 0.0
                    window = page_text
                    if window:
                        matcher = difflib.SequenceMatcher(None, normalised, window)
                        best = matcher.find_longest_match(0, len(normalised), 0, len(window)).size / max(1, len(normalised))
                    partial = best >= 0.6
                    evidence_partial += int(partial)
            else:
                if isinstance(page, int) and not (1 <= page <= len(texts)):
                    evidence_out_of_range += 1
                evidence_missing += 1
            predictions.append(
                {
                    "signature": signature,
                    "page": page,
                    "quoteSupported": supported,
                    "quotePartial": partial,
                    "conditionCount": len(reaction.get("conditions") or []),
                }
            )

        valid_predictions = [row["signature"] for row in predictions if row["signature"]]
        reaxys = gt["reaxys"].get(paper, set())
        union = gt["union"].get(paper, set())
        tp_reaxys = _match(valid_reaction_rows, reaxys)[0] if reaxys else 0
        tp_union = _match(valid_reaction_rows, union)[0] if union else 0

        # condition agreement on the figure-annotated subset of the same paper
        condition_f1 = None
        figure_pairs = 0
        figure_gt_reactions = []
        for name in gt["figureByPaper"].get(paper, []):
            figure_gt_reactions.extend(gt["figureGt"][name]["reactions"])
        if figure_gt_reactions and valid_predictions:
            agreements = []
            for reaction in reactions:
                signature = predicted_signature(reaction)
                if signature is None:
                    continue
                for gold in figure_gt_reactions:
                    gold_signature = ce.reaxys_signature(gold)
                    if gold_signature and tuple(gold_signature) == signature:
                        from benchmark.v015.score_figure import condition_agreement

                        agreements.append(condition_agreement(reaction, gold))
                        break
            if agreements:
                figure_pairs = len(agreements)
                condition_f1 = sum(item["conditionTokenF1"] for item in agreements) / len(agreements)

        per_paper[paper] = {
            "taskId": task["taskId"],
            "status": record.get("status"),
            "reaxysReactions": len(reaxys),
            "unionReactions": len(union),
            "predReactions": len(reactions),
            "invalidReactions": len(reactions) - len(valid_predictions),
            "tpReaxys": tp_reaxys,
            "precisionReaxys": tp_reaxys / len(valid_predictions) if valid_predictions else 0.0,
            "recallReaxys": tp_reaxys / len(reaxys) if reaxys else 0.0,
            "tpUnion": tp_union,
            "precisionUnion": tp_union / len(valid_predictions) if valid_predictions else 0.0,
            "recallUnion": tp_union / len(union) if union else 0.0,
            "evidenceSupported": evidence_ok,
            "evidencePartial": evidence_partial,
            "evidenceMissing": evidence_missing,
            "evidenceOutOfRange": evidence_out_of_range,
            "conditionPairsWithFigureGt": figure_pairs,
            "conditionTokenF1": condition_f1,
            "wallTimeSeconds": record.get("wallTimeSeconds"),
            "toolCallCount": record.get("toolCallCount"),
            "sessionId": record.get("sessionId"),
        }

    def corpus(prefix_tp: str, precision_prefix: str, recall_prefix: str):
        tp = sum(row[prefix_tp] for row in per_paper.values())
        n_pred = sum(row["predReactions"] for row in per_paper.values())
        n_gt = sum(row["reaxysReactions"] if prefix_tp == "tpReaxys" else row["unionReactions"] for row in per_paper.values())
        precision = tp / n_pred if n_pred else 0.0
        recall = tp / n_gt if n_gt else 0.0
        f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
        return {"tp": tp, "precision": precision, "recall": recall, "f1": f1, "nPred": n_pred, "nGt": n_gt}

    evidence_total = sum(row["evidenceSupported"] + row["evidencePartial"] + row["evidenceMissing"] for row in per_paper.values())
    supported = sum(row["evidenceSupported"] for row in per_paper.values())
    partial = sum(row["evidencePartial"] for row in per_paper.values())
    condition_pairs = sum(row["conditionPairsWithFigureGt"] for row in per_paper.values())
    condition_f1 = (
        sum(row["conditionTokenF1"] * row["conditionPairsWithFigureGt"] for row in per_paper.values()) / condition_pairs
        if condition_pairs
        else None
    )
    return {
        "runId": run_id,
        "papers": len(per_paper),
        "tasksOk": sum(1 for row in per_paper.values() if row["status"] == "ok"),
        "predReactions": sum(row["predReactions"] for row in per_paper.values()),
        "invalidReactions": sum(row["invalidReactions"] for row in per_paper.values()),
        "reaxysReference": corpus("tpReaxys", "precisionReaxys", "recallReaxys"),
        "unionReference": corpus("tpUnion", "precisionUnion", "recallUnion"),
        "evidence": {
            "cited": evidence_total,
            "supported": supported,
            "partial": partial,
            "missing": sum(row["evidenceMissing"] for row in per_paper.values()),
            "outOfRangePage": sum(row["evidenceOutOfRange"] for row in per_paper.values()),
            "supportRate": supported / evidence_total if evidence_total else None,
            "supportOrPartialRate": (supported + partial) / evidence_total if evidence_total else None,
        },
        "conditionTokenF1OnFigureOverlap": condition_f1,
        "conditionPairs": condition_pairs,
        "wallTimeSeconds": sum(float(row["wallTimeSeconds"] or 0) for row in per_paper.values()),
        "toolCallCount": sum(int(row["toolCallCount"] or 0) for row in per_paper.values()),
        "perPaper": per_paper,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--run", action="append", required=True, help="runId:label")
    parser.add_argument("--tasks", required=True)
    parser.add_argument("--out", required=True)
    args = parser.parse_args(argv)

    gt = load_gt()
    task_file = Path(args.tasks)
    report = {"schema": "chemex.v015.document-scores/1", "generatedAt": utc_now(), "runs": {}, "referenceNotes": {
        "reaxys": "Reaxys reference is incomplete: precision against it is a lower bound, recall is the primary metric.",
        "union": "Reaxys union figure-level ChemEAGLE annotations for papers that have linked figures.",
        "evidence": "sourcePage + evidenceQuote are checked as a verbatim whitespace-normalised substring of that page's text layer.",
    }}
    for spec in args.run:
        run_id, _, label = spec.partition(":")
        label = label or run_id
        block = score_one(run_id, task_file, gt)
        report["runs"][label] = block
        print(
            f"{label:16s} pred={block['predReactions']} "
            f"reaxysRecall={block['reaxysReference']['recall']:.3f} "
            f"reaxysPrecision={block['reaxysReference']['precision']:.3f} "
            f"unionRecall={block['unionReference']['recall']:.3f} "
            f"evidenceSupport={block['evidence']['supportRate']} "
            f"condF1={block['conditionTokenF1OnFigureOverlap']}"
        )
    out = Path(args.out)
    write_json(out, report)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
