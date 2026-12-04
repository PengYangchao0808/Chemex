"""V0.1.6 strict metrics over the same prediction/gold schemas the V0.1.5 scorers read.

This module adds metrics; it does not change any V0.1.5 scoring rule.  The ChemEAGLE-compatible
``soft`` F1 is computed by calling the existing ``benchmark.v015.chemeagle_compat`` path, and the
condition/yield association and document evidence checks reuse the V0.1.5 implementation by
importing it (never by re-implementing it here).

Tracks (auto-detected from the task file's ``track`` field):

* ``figure``       — ChemEAGLE figure annotations (``_data/v015/derived/GT_FIGURE.json``)
* ``document``     — Reaxys per-paper references (``GT_DOCUMENT.json``) and the Reaxys ∪ linked
                     figure-annotation union reference
* ``reconstruction`` — OpenChemIE R-group annotations (``GT_RECON.json``)

Metrics (every block carries its own numerator/denominator strings):

* ``softF1``                   — ChemEAGLE-compatible structures-only F1 (existing rule)
* ``strictReaction``           — complete reactant multiset AND complete product multiset equal,
                                 stereo-aware.  Strict keys keep every disconnected fragment
                                 (salts are not dropped), keep explicit dummies but normalise
                                 their isotope/map labels, and do not reconcile reactant vs
                                 condition roles.
* ``strictReactionConnectivity`` — same without stereochemistry.
* ``productExactMatch`` / ``reactantExactMatch`` — one side exactly, stereo-aware.
* ``stereoAwareness``          — of the connectivity-matching pairs, how many are identical
                                 connectivity but different stereo (reported separately).
* ``reactionRecall`` / ``reactionPrecision`` — against the available reference: Reaxys for
                                 document tasks, OpenChemIE for reconstruction, the ChemEAGLE
                                 annotation itself for figures.  Document reference matching is
                                 connectivity-only because Reaxys entries carry no stereo.
* ``conditionTokenF1`` / ``yieldExactOnMatched`` — on strict-matched pairs (documents: on the
                                 figure-annotation overlap, as V0.1.5 did).
* ``evidenceSupport``          — document tasks only: verbatim quote rate + page-location rate.
* ``tokensPerCorrectReaction`` / ``reactionsPerAgentHour`` — measured tokens from the DSH
                                 session store (or a costs JSON); null, never estimated.
* paired cluster bootstrap (figures / papers) for the two-run contrasts.

Ambiguous references — recorded choice (same one-to-one discipline as V0.1.5): references are a
*multiset*; duplicate reference signatures are distinct reference instances; every prediction is
matched to at most one reference and vice versa, maximising the number of matched pairs
(maximum-cardinality bipartite matching).  A Reaxys reaction that maps to several extracted
instances therefore yields one true positive and leaves the other extracted instance as a false
positive; a reference that maps to no extracted instance stays a false negative.  No preference
is given among equal-cardinality matchings because the TP count is invariant.

Usage::

    python -X utf8 -m benchmark.v016.score_strict \
        --tasks benchmark/datasets/v016/tasks_fig_blind.json \
        --run v016-fig-blind-E00 --run v016-fig-blind-E04 \
        --out benchmark/reports/v016/STRICT_FIG_BLIND.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
from collections import Counter
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import REPO, read_json, sha256_file, utc_now, write_json
from benchmark.v015.score_figure import condition_agreement
from benchmark.v015.score_figure import load_run as v015_load_run
from benchmark.v015.score_document import _text, page_texts, predicted_signature

RUNS = REPO / "benchmark" / "runs"
DATASETS = REPO / "benchmark" / "datasets" / "v016"
DATA = REPO / "_data" / "v015"
DERIVED = DATA / "derived"
PDF_DIR = DATA / "chemeagle" / "extracted" / "PDF_groundtruth"
SEED = 20261204
BOOTSTRAP_ROUNDS = 2000

SCHEMA = "chemex.v016.strict-scores/1"


# ---------------------------------------------------------------------------
# strict structure keys (distinct from the ChemEAGLE-compatible canon path on purpose)
# ---------------------------------------------------------------------------
def strict_key(smiles: str | None, *, stereo: bool = True) -> str | None:
    """Canonical complete-structure key for the strict metrics.

    Differences from ``chemeagle_compat.canon_smiles`` (the soft rule):
      * every disconnected fragment is kept (a salt is part of the structure, not dropped);
      * no InChI unification of ionic/metal spellings;
      * explicit hydrogens are stripped so ``N([H])`` and ``N`` compare equal;
      * dummies are kept but their isotope/map labels are cleared (the prompt allows ``[*:1]``
        while third-party gold uses ``[1*]`` or bare ``*``).
    """
    if not smiles or not isinstance(smiles, str):
        return None
    from rdkit import Chem, RDLogger  # noqa: PLC0415

    RDLogger.DisableLog("rdApp.*")
    try:
        mol = Chem.MolFromSmiles(smiles.strip())
        if mol is None:
            return None
        try:
            mol = Chem.RemoveHs(mol)
        except Exception:  # noqa: BLE001 - no explicit H is fine
            pass
        try:
            Chem.SanitizeMol(mol)
        except Exception:  # noqa: BLE001 - keep the parsed mol, matching will simply fail
            pass
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0:
                atom.SetIsotope(0)
                atom.SetAtomMapNum(0)
        if not stereo:
            Chem.RemoveStereochemistry(mol)
        return Chem.MolToSmiles(mol, canonical=True, isomericSmiles=stereo)
    except Exception:  # noqa: BLE001
        return None


def _structures(items) -> list[str]:
    out = []
    if not isinstance(items, (list, tuple)):
        return out
    for item in items:
        if isinstance(item, dict):
            out.append(item.get("smiles"))
        elif isinstance(item, str):
            out.append(item)
    return out


def _side_key(items, *, stereo: bool) -> str | None:
    """Sorted multiset key of one reaction side; None if empty or any structure is unparsable."""
    keys = [strict_key(smiles, stereo=stereo) for smiles in _structures(items)]
    if not keys or any(key is None for key in keys):
        return None
    return ".".join(sorted(keys))


def _reaction_keys(rxn: dict, *, stereo: bool) -> tuple[str, str] | None:
    reactants = _side_key(rxn.get("reactants"), stereo=stereo)
    products = _side_key(rxn.get("products"), stereo=stereo)
    if reactants is None or products is None:
        return None
    return reactants, products


def _reaction_rows(signatures: set[tuple[str, str]]) -> list[dict]:
    """Reference signature set -> reaction dicts with one structure per side component."""
    rows = []
    for reactants, products in sorted(signatures):
        rows.append(
            {
                "reactants": [{"smiles": part} for part in reactants.split(".") if part],
                "products": [{"smiles": part} for part in products.split(".") if part],
                "conditions": [],
            }
        )
    return rows


# ---------------------------------------------------------------------------
# maximum-cardinality one-to-one matching (recorded discipline)
# ---------------------------------------------------------------------------
def matching_pairs(adjacency: list[list[int]], n_right: int) -> list[tuple[int, int]]:
    """Maximum bipartite matching; returns (left, right) index pairs."""
    pair_left = [-1] * len(adjacency)
    pair_right = [-1] * n_right

    def augment(left: int, seen: list[bool]) -> bool:
        for right in adjacency[left]:
            if seen[right]:
                continue
            seen[right] = True
            if pair_right[right] == -1 or augment(pair_right[right], seen):
                pair_left[left] = right
                pair_right[right] = left
                return True
        return False

    for left in range(len(adjacency)):
        augment(left, [False] * n_right)
    return [(left, right) for right, left in enumerate(pair_right) if left != -1]


def _match(pred_keys: list[tuple[str, str] | None], gold_keys: list[tuple[str, str] | None],
           mode: str) -> tuple[int, list[tuple[int, int]]]:
    """Match predictions to references under one strict predicate ``mode``."""
    adjacency = []
    for pred in pred_keys:
        neighbours: list[int] = []
        if pred is not None:
            for index, gold in enumerate(gold_keys):
                if gold is None:
                    continue
                if mode == "reaction":
                    if pred[0] == gold[0] and pred[1] == gold[1]:
                        neighbours.append(index)
                elif mode == "product":
                    if pred[1] == gold[1]:
                        neighbours.append(index)
                elif mode == "reactant":
                    if pred[0] == gold[0]:
                        neighbours.append(index)
                else:  # pragma: no cover - programming error
                    raise ValueError(mode)
        adjacency.append(neighbours)
    pairs = matching_pairs(adjacency, len(gold_keys))
    return len(pairs), pairs


# ---------------------------------------------------------------------------
# metric helpers (each block states its denominator)
# ---------------------------------------------------------------------------
def _prf(tp: int, n_pred: int, n_gold: int, *, numerator: str, pred_unit: str, gold_unit: str) -> dict:
    precision = tp / n_pred if n_pred else 0.0
    recall = tp / n_gold if n_gold else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    return {
        "tp": tp,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "predicted": n_pred,
        "reference": n_gold,
        "numerator": f"{numerator} (one-to-one maximum matching)",
        "precisionDenominator": pred_unit,
        "recallDenominator": gold_unit,
    }


def _ratio(numerator: float | int | None, denominator: float | int | None,
           *, numerator_text: str, denominator_text: str) -> dict:
    value = (numerator / denominator) if (denominator and numerator is not None) else None
    return {
        "value": value,
        "numerator": numerator_text,
        "denominator": denominator_text,
        "numeratorValue": numerator,
        "denominatorValue": denominator,
    }


# ---------------------------------------------------------------------------
# gold loading
# ---------------------------------------------------------------------------
def load_reference(track: str) -> dict:
    figure = read_json(DERIVED / "GT_FIGURE.json")["figures"]
    if track == "figure":
        return {"figures": figure, "linked": read_json(DATASETS.parent / "v015" / "LINKED_FIGURES.json")["figures"]}
    if track == "document":
        document = read_json(DERIVED / "GT_DOCUMENT.json")["papers"]
        linked = read_json(DATASETS.parent / "v015" / "LINKED_FIGURES.json")["figures"]
        reaxys: dict[str, set] = {}
        for paper, rows in document.items():
            reaxys[paper] = {(row["signature"][0], row["signature"][1]) for row in rows if row.get("signature")}
        figure_by_paper: dict[str, list[str]] = {}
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
            "figureGt": figure,
            "figureByPaper": figure_by_paper,
        }
    if track == "reconstruction":
        return {"recon": read_json(DERIVED / "GT_RECON.json")["figures"]}
    raise SystemExit(f"unknown track: {track}")


# ---------------------------------------------------------------------------
# prediction loading per track
# ---------------------------------------------------------------------------
def _load_records(run_id: str, runs_dir: Path, tasks: list[dict]) -> tuple[dict[str, dict], dict]:
    raw_dir = runs_dir / run_id / "raw"
    if not raw_dir.is_dir():
        raise SystemExit(f"run raw dir missing: {raw_dir}")
    records = {}
    for task in tasks:
        path = raw_dir / f"{task['taskId']}.json"
        record = read_json(path) if path.is_file() else {"status": "missing"}
        records[task["taskId"]] = record
    summary = read_json(runs_dir / run_id / "run.json") if (runs_dir / run_id / "run.json").is_file() else {}
    manifest = read_json(runs_dir / run_id / "manifest.json") if (runs_dir / run_id / "manifest.json").is_file() else {}
    return records, {"summary": summary, "manifest": manifest}


def _normalise_side(items, *, keep_evidence: bool = False) -> list[dict]:
    out = []
    if not isinstance(items, list):
        return out
    for item in items:
        if isinstance(item, dict):
            smiles = item.get("smiles")
            entry = {"smiles": smiles} if isinstance(smiles, str) else None
            if entry is None:
                continue
            if "label" in item:
                entry["label"] = item.get("label")
        elif isinstance(item, str):
            entry = {"smiles": item}
        else:
            continue
        out.append(entry)
    return out


def _answer_reactions(record: dict, *, keep_evidence: bool = False) -> list[dict]:
    """Coerce one parsed answer into normalised reaction rows (never repairs chemistry)."""
    answer = record.get("answer") if record.get("status") == "ok" else None
    if not isinstance(answer, dict):
        return []
    rows = answer.get("reactions")
    if not isinstance(rows, list):
        alternative = answer.get("reaction")
        rows = alternative if isinstance(alternative, list) else []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entry = {
            "reactants": _normalise_side(row.get("reactants")),
            "products": _normalise_side(row.get("products")),
            "conditions": [item for item in row.get("conditions") or [] if isinstance(item, dict)],
        }
        if not entry["reactants"] or not entry["products"]:
            continue
        if keep_evidence:
            if "sourcePage" in row:
                entry["sourcePage"] = row.get("sourcePage")
            if "evidenceQuote" in row:
                entry["evidenceQuote"] = row.get("evidenceQuote")
        out.append(entry)
    return out


def _figure_predictions(record: dict) -> list[dict]:
    return _answer_reactions(record)


def _document_predictions(record: dict) -> list[dict]:
    return _answer_reactions(record, keep_evidence=True)


def _recon_predictions(record: dict) -> list[dict]:
    """Reconstruction examples -> reaction rows (``final`` side lists)."""
    answer = record.get("answer") if record.get("status") == "ok" else None
    if not isinstance(answer, dict):
        return []
    rows = answer.get("examples")
    out = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        final = row.get("final") if isinstance(row.get("final"), dict) else row
        reactants = _normalise_side(final.get("reactants"))
        products = _normalise_side(final.get("products"))
        if not reactants or not products:
            continue
        out.append(
            {
                "reactants": reactants,
                "products": products,
                "conditions": [],
                "yield": row.get("yield"),
            }
        )
    return out


PREDICTIONS = {
    "figure": _figure_predictions,
    "document": _document_predictions,
    "reconstruction": _recon_predictions,
}


def _gold_rows(track: str, key: str, reference: dict) -> list[dict]:
    if track == "figure":
        return reference["figures"][key]["reactions"]
    if track == "document":
        return _reaction_rows(reference["reaxys"].get(key, set()))
    rows = []
    for rxn in (reference["recon"][key]["detailedReactions"] or {}).values():
        rows.append(
            {
                "reactants": [{"smiles": part} for part in rxn.get("reactants") or []],
                "products": [{"smiles": part} for part in rxn.get("products") or []],
                "conditions": [],
            }
        )
    return rows


# ---------------------------------------------------------------------------
# scoring one run
# ---------------------------------------------------------------------------
def score_run(run_id: str, tasks: list[dict], track: str, reference: dict, runs_dir: Path) -> dict:
    pred_fn = PREDICTIONS[track]
    records, meta = _load_records(run_id, runs_dir, tasks)
    per_task: dict[str, dict] = {}
    totals = Counter()
    for task in tasks:
        task_id = task["taskId"]
        record = records[task_id]
        key = task["meta"].get("figureName") or task["meta"].get("paper")
        gold_rows = _gold_rows(track, key, reference)
        pred_rows = pred_fn(record)
        gold_stereo = [_reaction_keys(row, stereo=True) for row in gold_rows]
        gold_conn = [_reaction_keys(row, stereo=False) for row in gold_rows]
        pred_stereo = [_reaction_keys(row, stereo=True) for row in pred_rows]
        pred_conn = [_reaction_keys(row, stereo=False) for row in pred_rows]

        soft_tp = ce.count_matches(pred_rows, gold_rows, use_conditions=False)
        strict_tp, strict_pairs = _match(pred_stereo, gold_stereo, "reaction")
        strict_conn_tp, conn_pairs = _match(pred_conn, gold_conn, "reaction")
        product_tp, _ = _match(pred_stereo, gold_stereo, "product")
        reactant_tp, _ = _match(pred_stereo, gold_stereo, "reactant")

        stereo_mismatch = 0
        for pred_index, gold_index in conn_pairs:
            if pred_stereo[pred_index] is None or gold_stereo[gold_index] is None:
                continue
            if pred_stereo[pred_index] != gold_stereo[gold_index]:
                stereo_mismatch += 1

        # condition / yield association
        condition_f1_values = []
        yield_values = []
        if track in ("figure", "reconstruction"):
            for pred_index, gold_index in strict_pairs:
                if track == "figure":
                    agreement = condition_agreement(pred_rows[pred_index], gold_rows[gold_index])
                    condition_f1_values.append(agreement["conditionTokenF1"])
                    if agreement["yieldMatch"] is not None:
                        yield_values.append(bool(agreement["yieldMatch"]))
                else:
                    # OpenChemIE annotations carry no conditions/yields for reconstruction figures
                    pass
        else:
            # document track: the figure-annotation overlap supplies conditions, exactly as V0.1.5
            figure_pairs = 0
            paper = key
            figure_reactions = []
            for name in reference["figureByPaper"].get(paper, []):
                figure_reactions.extend(reference["figureGt"][name]["reactions"])
            if figure_reactions:
                for row in pred_rows:
                    signature = predicted_signature(row)
                    if signature is None:
                        continue
                    for gold in figure_reactions:
                        gold_signature = ce.reaxys_signature(gold)
                        if gold_signature and tuple(gold_signature) == signature:
                            agreement = condition_agreement(row, gold)
                            condition_f1_values.append(agreement["conditionTokenF1"])
                            if agreement["yieldMatch"] is not None:
                                yield_values.append(bool(agreement["yieldMatch"]))
                            figure_pairs += 1
                            break

        # evidence support (document track only)
        evidence = None
        if track == "document":
            paper_path = PDF_DIR / key
            try:
                texts = page_texts(paper_path)
            except Exception as exc:  # noqa: BLE001
                texts = []
                texts_error = f"{type(exc).__name__}: {exc}"
            else:
                texts_error = None
            supported = partial = missing = out_of_range = page_valid = 0
            cited = 0
            for row in pred_rows:
                page = row.get("sourcePage")
                quote = row.get("evidenceQuote")
                has_page = isinstance(page, int) and 1 <= page <= len(texts)
                if has_page:
                    page_valid += 1
                if has_page and isinstance(quote, str) and len(_text(quote)) >= 20:
                    cited += 1
                    normalised = _text(quote)
                    if normalised in texts[page - 1]:
                        supported += 1
                        continue
                    import difflib  # noqa: PLC0415

                    best = 0.0
                    window = texts[page - 1]
                    if window:
                        best = difflib.SequenceMatcher(None, normalised, window).find_longest_match(
                            0, len(normalised), 0, len(window)
                        ).size / max(1, len(normalised))
                    if best >= 0.6:
                        partial += 1
                    else:
                        missing += 1
                else:
                    if isinstance(page, int) and texts and not (1 <= page <= len(texts)):
                        out_of_range += 1
                    missing += 1
            evidence = {
                "predictedReactions": len(pred_rows),
                "cited": cited,
                "pageValid": page_valid,
                "supported": supported,
                "partial": partial,
                "missing": missing,
                "outOfRangePage": out_of_range,
                "quoteVerbatimRate": _ratio(
                    supported, cited,
                    numerator_text="predictions whose whitespace-normalised quote is a verbatim substring of the cited page",
                    denominator_text="predictions citing a valid page with a quote of >=20 characters",
                ),
                "supportOrPartialRate": _ratio(
                    supported + partial, cited,
                    numerator_text="verbatim or >=60% longest-common-match quote",
                    denominator_text="predictions citing a valid page with a quote of >=20 characters",
                ),
                "pageLocationRate": _ratio(
                    page_valid, len(pred_rows),
                    numerator_text="predictions whose sourcePage is a 1-based page that exists in the PDF",
                    denominator_text="all predicted reaction entries",
                ),
                "pageTextsError": texts_error,
            }

        per_task[task_id] = {
            "key": key,
            "status": record.get("status"),
            "goldRows": len(gold_rows),
            "predRows": len(pred_rows),
            "invalidPredRows": sum(1 for keys in pred_stereo if keys is None),
            "softTp": soft_tp,
            "strictTp": strict_tp,
            "strictConnectivityTp": strict_conn_tp,
            "productTp": product_tp,
            "reactantTp": reactant_tp,
            "stereoMismatchOnConnectivityMatch": stereo_mismatch,
            "conditionPairs": len(condition_f1_values),
            "conditionTokenF1": (sum(condition_f1_values) / len(condition_f1_values)) if condition_f1_values else None,
            "yieldPairs": len(yield_values),
            "yieldExact": (sum(1 for value in yield_values if value) / len(yield_values)) if yield_values else None,
            "evidence": evidence,
            "wallTimeSeconds": record.get("wallTimeSeconds"),
            "toolCallCount": record.get("toolCallCount"),
            "sessionId": record.get("sessionId"),
        }
        totals["goldRows"] += len(gold_rows)
        totals["predRows"] += len(pred_rows)
        totals["softTp"] += soft_tp
        totals["strictTp"] += strict_tp
        totals["strictConnectivityTp"] += strict_conn_tp
        totals["productTp"] += product_tp
        totals["reactantTp"] += reactant_tp
        totals["stereoMismatch"] += stereo_mismatch
        totals["conditionPairs"] += len(condition_f1_values)
        totals["conditionF1Sum"] += sum(condition_f1_values)
        totals["yieldPairs"] += len(yield_values)
        totals["yieldExact"] += sum(1 for value in yield_values if value)
        totals["tasksOk"] += 1 if record.get("status") == "ok" else 0
        if evidence is not None:
            for field in ("cited", "pageValid", "supported", "partial", "missing", "predictedReactions"):
                totals[f"evidence_{field}"] += evidence[field]

    # -- track-specific reference metrics ------------------------------------------------
    reference_metrics: dict[str, dict] = {}
    if track == "document":
        for name, path in (("reaxys", "reaxys"), ("union", "union")):
            tp = pred_total = gold_total = 0
            for task in tasks:
                task_id = task["taskId"]
                paper = task["meta"]["paper"]
                preds = pred_fn(records[task_id])
                reference_rows = _reaction_rows(reference[path].get(paper, set()))
                gold_keys = [_reaction_keys(row, stereo=False) for row in reference_rows]
                pred_keys = [_reaction_keys(row, stereo=False) for row in preds]
                matched, _ = _match(pred_keys, gold_keys, "reaction")
                tp += matched
                pred_total += len(preds)
                gold_total += len(reference_rows)
            reference_metrics[name] = _prf(
                tp, pred_total, gold_total,
                numerator=f"predictions whose complete connectivity reactant+product sets equal a {name} reference",
                pred_unit="all predicted reaction entries",
                gold_unit=f"{name} reference reactions (multiset)",
            )
        reference_metrics["primary"] = "reaxys"
    elif track == "reconstruction":
        reference_metrics["openchemie"] = _prf(
            totals["strictTp"], totals["predRows"], totals["goldRows"],
            numerator="strict stereo-aware complete reaction matches against OpenChemIE annotations",
            pred_unit="all predicted reconstruction examples",
            gold_unit="OpenChemIE annotated examples with both sides resolvable",
        )
        reference_metrics["openchemieConnectivity"] = _prf(
            totals["strictConnectivityTp"], totals["predRows"], totals["goldRows"],
            numerator="strict connectivity-only complete reaction matches against OpenChemIE annotations",
            pred_unit="all predicted reconstruction examples",
            gold_unit="OpenChemIE annotated examples with both sides resolvable",
        )
        reference_metrics["primary"] = "openchemie"
    else:
        reference_metrics["chemEagleAnnotation"] = _prf(
            totals["strictTp"], totals["predRows"], totals["goldRows"],
            numerator="strict stereo-aware complete reaction matches against the ChemEAGLE annotation",
            pred_unit="all predicted reaction entries",
            gold_unit="ChemEAGLE annotated reactions",
        )
        reference_metrics["primary"] = "chemEagleAnnotation"

    strict_stereo_tp = totals["strictTp"]
    overall = {
        "taskCount": len(tasks),
        "tasksOk": totals["tasksOk"],
        "completionRate": totals["tasksOk"] / len(tasks) if tasks else None,
        "softF1": _prf(
            totals["softTp"], totals["predRows"], totals["goldRows"],
            numerator="ChemEAGLE-compatible soft one-to-one matches",
            pred_unit="all predicted reaction entries",
            gold_unit="reference reactions",
        ),
        "softF1OnChemicallyValidPredictions": None,  # filled per-track below when applicable
        "strictReaction": _prf(
            strict_stereo_tp, totals["predRows"], totals["goldRows"],
            numerator="complete stereo-aware reactant multiset AND product multiset matches",
            pred_unit="all predicted reaction entries",
            gold_unit="reference reactions",
        ),
        "strictReactionConnectivity": _prf(
            totals["strictConnectivityTp"], totals["predRows"], totals["goldRows"],
            numerator="complete connectivity-only reactant multiset AND product multiset matches",
            pred_unit="all predicted reaction entries",
            gold_unit="reference reactions",
        ),
        "productExactMatch": _prf(
            totals["productTp"], totals["predRows"], totals["goldRows"],
            numerator="complete stereo-aware product multiset matches (reactants ignored)",
            pred_unit="all predicted reaction entries",
            gold_unit="reference reactions",
        ),
        "reactantExactMatch": _prf(
            totals["reactantTp"], totals["predRows"], totals["goldRows"],
            numerator="complete stereo-aware reactant multiset matches (products ignored)",
            pred_unit="all predicted reaction entries",
            gold_unit="reference reactions",
        ),
        "stereoAwareness": {
            "connectivityMatches": totals["strictConnectivityTp"],
            "stereoAwareMatches": strict_stereo_tp,
            "stereoMismatchOnConnectivityMatch": totals["stereoMismatch"],
            "stereoMismatchRate": _ratio(
                totals["stereoMismatch"], totals["strictConnectivityTp"],
                numerator_text="connectivity-identical pairs whose stereo differs",
                denominator_text="connectivity-only strict matched pairs",
            ),
            "note": (
                "stereo-aware strict matching is the primary strictF1 when the reference carries "
                "stereo; the document Reaxys reference carries no stereo, so its stereo-aware "
                "number is reference-limited and the connectivity variant is the document primary"
            ),
        },
        "reactionPrecisionRecallAgainstReference": reference_metrics,
        "conditionTokenF1": _ratio(
            totals["conditionF1Sum"] if totals["conditionPairs"] else None, totals["conditionPairs"],
            numerator_text="sum of per-matched-pair condition-token F1",
            denominator_text=(
                "strict-matched pairs with a condition-bearing reference"
                if track != "document"
                else "predicted reactions that match a figure annotation of the same paper (figure-overlap subset)"
            ),
        ),
        "yieldExactOnMatched": _ratio(
            totals["yieldExact"] if totals["yieldPairs"] else None, totals["yieldPairs"],
            numerator_text="matched pairs whose predicted yield number intersects the reference yield number",
            denominator_text="matched pairs whose reference carries a yield",
        ),
        "evidenceSupport": None,
        "validity": {
            "predictedRows": totals["predRows"],
            "invalidStrictRows": sum(row["invalidPredRows"] for row in per_task.values()),
            "invalidRate": _ratio(
                sum(row["invalidPredRows"] for row in per_task.values()), totals["predRows"],
                numerator_text="predicted reaction entries with an unparsable/empty side",
                denominator_text="all predicted reaction entries",
            ),
        },
        "wallTimeSeconds": sum(float(row.get("wallTimeSeconds") or 0) for row in per_task.values()),
        "toolCallCount": sum(int(row.get("toolCallCount") or 0) for row in per_task.values()),
    }
    if track == "document":
        cited = totals["evidence_cited"]
        page_valid = totals["evidence_pageValid"]
        # Keep the soft metric on the V0.1.5 denominator (chemically valid predicted rows) so the
        # document soft F1 stays comparable with the historical V0.1.5 number.
        soft_valid_tp = 0
        soft_valid_pred = 0
        for task in tasks:
            preds = pred_fn(records[task["taskId"]])
            valid = [row for row in preds if predicted_signature(row) is not None]
            soft_valid_tp += ce.count_matches(valid, _gold_rows("document", task["meta"]["paper"], reference))
            soft_valid_pred += len(valid)
        overall["softF1"] = _prf(
            soft_valid_tp, soft_valid_pred, totals["goldRows"],
            numerator="ChemEAGLE-compatible soft one-to-one matches",
            pred_unit="predicted reactions with at least one parsable structure per side (V0.1.5 denominator)",
            gold_unit="Reaxys reference reactions",
        )
        overall["softF1OnChemicallyValidPredictions"] = overall["softF1"]
        overall["evidenceSupport"] = {
            "cited": cited,
            "pageValid": page_valid,
            "supported": totals["evidence_supported"],
            "partial": totals["evidence_partial"],
            "missing": totals["evidence_missing"],
            "predictedReactions": totals["evidence_predictedReactions"],
            "quoteVerbatimRate": _ratio(
                totals["evidence_supported"], cited,
                numerator_text="whitespace-normalised quote is a verbatim substring of the cited page",
                denominator_text="predictions citing a valid page with a >=20-character quote",
            ),
            "supportOrPartialRate": _ratio(
                totals["evidence_supported"] + totals["evidence_partial"], cited,
                numerator_text="verbatim or >=60% longest-common-match quote",
                denominator_text="predictions citing a valid page with a >=20-character quote",
            ),
            "pageLocationRate": _ratio(
                page_valid, totals["evidence_predictedReactions"],
                numerator_text="predictions whose sourcePage is a 1-based page that exists in that paper's PDF",
                denominator_text="all predicted reaction entries",
            ),
        }
    if track == "reconstruction":
        # the soft path's precision denominator is the chemically-valid prediction set (V0.1.5 rule)
        valid_rows = sum(
            1 for task in tasks for row in pred_fn(records[task["taskId"]])
            if predicted_signature(row) is not None
        )
        overall["softF1OnChemicallyValidPredictions"] = _prf(
            sum(ce.count_matches(
                [row for row in pred_fn(records[task["taskId"]]) if predicted_signature(row) is not None],
                _gold_rows(track, task["meta"]["figureName"], reference),
                use_conditions=False,
            ) for task in tasks),
            valid_rows,
            totals["goldRows"],
            numerator="ChemEAGLE-compatible soft matches on chemically valid predicted examples",
            pred_unit="predicted examples with at least one parsable structure per side (V0.1.5 rule)",
            gold_unit="OpenChemIE annotated examples",
        )
    return {
        "runId": run_id,
        "track": track,
        "runManifest": {
            "runId": meta["summary"].get("runId") or run_id,
            "arm": meta["summary"].get("arm"),
            "phase": meta["summary"].get("phase"),
            "toolsetFingerprint": meta["summary"].get("toolsetFingerprint")
            or (meta["manifest"].get("toolsetFingerprint") or {}).get("aggregateSha256"),
            "repoHead": meta["summary"].get("repoHead") or meta["manifest"].get("repoHead"),
            "taskFile": meta["manifest"].get("taskFile"),
            "taskFileSha256": meta["manifest"].get("taskFileSha256"),
            "permissionMode": meta["summary"].get("permissionMode") or meta["manifest"].get("permissionMode"),
            "relaxedPermissionsUsed": meta["summary"].get("relaxedPermissionsUsed"),
            "completionRate": meta["summary"].get("completionRate"),
        },
        "overall": overall,
        "perTask": per_task,
    }


# ---------------------------------------------------------------------------
# cost metrics (measured, never estimated)
# ---------------------------------------------------------------------------
def load_cost_blocks(run_ids: list[str], costs_path: str | None, runs_dir: Path) -> dict[str, dict]:
    if costs_path:
        payload = read_json(Path(costs_path))
        runs = payload.get("runs") if isinstance(payload, dict) and "runs" in payload else payload
        out = {}
        for run_id in run_ids:
            block = (runs or {}).get(run_id) or {}
            out[run_id] = {
                "available": bool(block.get("available", block.get("totalTokens") is not None)),
                "totalTokens": block.get("totalTokens"),
                "totalWallTimeSeconds": block.get("totalWallTimeSeconds"),
                "source": f"costs JSON {costs_path}",
            }
        return out
    out = {}
    try:
        from benchmark.v015 import cost as v015cost  # noqa: PLC0415

        index = v015cost._session_index()
        for run_id in run_ids:
            block = v015cost.run_costs(run_id, index)
            out[run_id] = {
                "available": bool(block.get("available")),
                "totalTokens": block.get("totalTokens") if block.get("available") else None,
                "totalWallTimeSeconds": block.get("totalWallTimeSeconds"),
                "tasksWithUsage": block.get("tasksWithUsage"),
                "source": "DSH session store assistant/message usage objects",
            }
    except Exception as exc:  # noqa: BLE001 - never estimate
        out = {
            run_id: {
                "available": False,
                "totalTokens": None,
                "reason": f"{type(exc).__name__}: {exc}",
            }
            for run_id in run_ids
        }
    return out


def add_cost_metrics(result: dict, run_cost: dict) -> dict:
    overall = result["overall"]
    strict_tp = overall["strictReaction"]["tp"]
    connectivity_tp = overall["strictReactionConnectivity"]["tp"]
    pred_rows = overall["strictReaction"]["predicted"]
    wall_seconds = overall["wallTimeSeconds"]
    wall_hours = wall_seconds / 3600 if wall_seconds else None
    tokens = run_cost.get("totalTokens")
    measured = bool(run_cost.get("available") and tokens is not None)
    overall["cost"] = {
        "source": run_cost.get("source"),
        "tokensAvailable": measured,
        "totalTokens": tokens if measured else None,
        "tokensPerCorrectReaction": {
            "value": (tokens / strict_tp) if (measured and strict_tp) else None,
            "numerator": "measured provider tokens (input+output+cache read, DSH session store)",
            "denominator": "strict stereo-aware complete reaction matches",
            "numeratorValue": tokens if measured else None,
            "denominatorValue": strict_tp,
        },
        "tokensPerConnectivityCorrectReaction": {
            "value": (tokens / connectivity_tp) if (measured and connectivity_tp) else None,
            "numerator": "measured provider tokens",
            "denominator": "strict connectivity-only complete reaction matches",
            "numeratorValue": tokens if measured else None,
            "denominatorValue": connectivity_tp,
        },
        "reactionsPerAgentHour": {
            "value": (pred_rows / wall_hours) if (wall_hours and pred_rows) else None,
            "numerator": "all predicted reaction entries",
            "denominator": "summed agent wall-clock seconds of the scored tasks / 3600",
            "numeratorValue": pred_rows,
            "denominatorValue": wall_hours,
        },
        "strictCorrectReactionsPerAgentHour": {
            "value": (strict_tp / wall_hours) if (wall_hours and strict_tp) else None,
            "numerator": "strict stereo-aware complete reaction matches",
            "denominator": "summed agent wall-clock seconds / 3600",
            "numeratorValue": strict_tp,
            "denominatorValue": wall_hours,
        },
        "wallTimeSeconds": wall_seconds,
    }
    return result


# ---------------------------------------------------------------------------
# paired cluster bootstrap
# ---------------------------------------------------------------------------
METRIC_ACCESSORS = {
    "strictF1": ("strictTp", "predRows", "goldRows"),
    "strictConnectivityF1": ("strictConnectivityTp", "predRows", "goldRows"),
    "productF1": ("productTp", "predRows", "goldRows"),
    "softF1": ("softTp", "predRows", "goldRows"),
}


def _corpus_f1(tp: float, n_pred: float, n_gold: float) -> float:
    return 2 * tp / (n_pred + n_gold) if (n_pred + n_gold) else 0.0


def paired_bootstrap(run_a: dict, run_b: dict, *, metric: str, rounds: int, seed: int) -> dict:
    tp_key, pred_key, gold_key = METRIC_ACCESSORS[metric]
    task_ids = sorted(set(run_a["perTask"]) & set(run_b["perTask"]))
    rows = []
    for task_id in task_ids:
        a = run_a["perTask"][task_id]
        b = run_b["perTask"][task_id]
        rows.append(
            {
                "a_tp": a[tp_key], "a_pred": a[pred_key], "a_gold": a[gold_key],
                "b_tp": b[tp_key], "b_pred": b[pred_key], "b_gold": b[gold_key],
            }
        )
    if not rows:
        return {"metric": metric, "n": 0, "pointDelta": None}
    point = _corpus_f1(
        sum(row["b_tp"] for row in rows), sum(row["b_pred"] for row in rows), sum(row["b_gold"] for row in rows)
    ) - _corpus_f1(
        sum(row["a_tp"] for row in rows), sum(row["a_pred"] for row in rows), sum(row["a_gold"] for row in rows)
    )
    rng = random.Random(seed)
    deltas = []
    for _ in range(rounds):
        sample = [rows[rng.randrange(len(rows))] for _ in rows]
        deltas.append(
            _corpus_f1(
                sum(row["b_tp"] for row in sample), sum(row["b_pred"] for row in sample), sum(row["b_gold"] for row in sample)
            )
            - _corpus_f1(
                sum(row["a_tp"] for row in sample), sum(row["a_pred"] for row in sample), sum(row["a_gold"] for row in sample)
            )
        )
    deltas.sort()
    return {
        "metric": metric,
        "contrast": "B-A",
        "n_clusters": len(rows),
        "cluster": "task",
        "pointDelta": point,
        "ci95": [deltas[int(0.025 * rounds)], deltas[int(0.975 * rounds) - 1]],
        "pDeltaGt0": sum(1 for value in deltas if value > 0) / len(deltas),
        "rounds": rounds,
        "seed": seed,
    }


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
METRIC_CONTRACT = {
    "softF1": "ChemEAGLE-compatible structures-only F1 (existing benchmark.v015.chemeagle_compat path, unchanged)",
    "strictReaction": "complete stereo-aware reactant multiset AND product multiset equality, one-to-one maximum matching",
    "strictReactionConnectivity": "same as strictReaction without stereochemistry",
    "productExactMatch": "complete stereo-aware product multiset equality (reactants ignored), one-to-one",
    "reactantExactMatch": "complete stereo-aware reactant multiset equality (products ignored), one-to-one",
    "stereoAwareness": "connectivity-matched pairs whose stereo differs, reported separately",
    "reactionPrecisionRecallAgainstReference": "Reaxys (document), OpenChemIE (reconstruction), ChemEAGLE annotation (figure); document reference matched connectivity-only because Reaxys carries no stereo",
    "conditionTokenF1": "V0.1.5 condition-token F1 on matched pairs (documents: figure-annotation overlap subset)",
    "yieldExactOnMatched": "predicted yield number intersects the matched reference yield number",
    "evidenceSupport": "document only: verbatim page-quote rate and page-location rate, V0.1.5 rule",
    "tokensPerCorrectReaction": "measured tokens (session store / costs JSON) divided by strict matches; null when unmeasured",
    "reactionsPerAgentHour": "predicted reaction entries divided by summed agent wall-clock hours",
}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--run", action="append", required=True, help="runId or runId:label")
    parser.add_argument("--tasks", required=True, help="frozen task file")
    parser.add_argument("--out", required=True)
    parser.add_argument("--bootstrap-rounds", type=int, default=BOOTSTRAP_ROUNDS)
    parser.add_argument("--no-bootstrap", action="store_true")
    parser.add_argument("--costs", default=None, help="costs JSON ({runs: {runId: {...}}})")
    parser.add_argument("--runs-dir", default=None, help="alternate runs root (tests)")
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args(argv)

    task_path = Path(args.tasks)
    payload = read_json(task_path)
    tasks = payload["tasks"] if isinstance(payload, dict) else payload
    tracks = {task.get("track") for task in tasks}
    if len(tracks) != 1:
        raise SystemExit(f"task file mixes tracks: {sorted(tracks)}")
    track = tracks.pop()
    reference = load_reference(track)
    runs_dir = Path(args.runs_dir) if args.runs_dir else RUNS

    runs: list[tuple[str, dict]] = []
    for spec in args.run:
        run_id, _, label = spec.partition(":")
        result = score_run(run_id, tasks, track, reference, runs_dir)
        runs.append((label or run_id, result))
    run_ids = [result["runId"] for _, result in runs]
    cost_blocks = load_cost_blocks(run_ids, args.costs, runs_dir)
    for _, result in runs:
        add_cost_metrics(result, cost_blocks.get(result["runId"], {"available": False, "totalTokens": None}))

    report = {
        "schema": SCHEMA,
        "generatedAt": utc_now(),
        "track": track,
        "taskFile": task_path.as_posix(),
        "taskFileSha256": sha256_file(task_path),
        "taskCount": len(tasks),
        "metricContract": METRIC_CONTRACT,
        "matchingDiscipline": (
            "One-to-one maximum-cardinality bipartite matching per task between predicted reaction "
            "entries and reference reactions. Reference reactions are a multiset (duplicate "
            "signatures are distinct instances). A Reaxys reference that maps to several extracted "
            "instances yields at most one TP; the other extracted instances are FPs and unmatched "
            "references are FNs. TP counts are invariant to which equal-cardinality matching is "
            "chosen, so no tie-break preference is recorded."
        ),
        "runs": {},
    }
    for label, result in runs:
        report["runs"][label] = result

    if not args.no_bootstrap and len(runs) >= 2:
        comparisons = {}
        for first in range(len(runs)):
            for second in range(first + 1, len(runs)):
                label_a, run_a = runs[first]
                label_b, run_b = runs[second]
                block = {}
                for metric in METRIC_ACCESSORS:
                    block[metric] = paired_bootstrap(
                        run_a, run_b, metric=metric, rounds=args.bootstrap_rounds, seed=args.seed
                    )
                comparisons[f"{label_b}-minus-{label_a}"] = block
        report["pairedComparisons"] = comparisons

    out = Path(args.out)
    write_json(out, report)
    for label, result in runs:
        overall = result["overall"]
        strict = overall["strictReaction"]
        conn = overall["strictReactionConnectivity"]
        print(
            f"{label:24s} tasks={result['runManifest']['completionRate']} "
            f"strictF1={strict['f1']:.4f} (P={strict['precision']:.3f} R={strict['recall']:.3f} tp={strict['tp']}) "
            f"connF1={conn['f1']:.4f} softF1={overall['softF1']['f1']:.4f} "
            f"tokensPerCorrect={overall['cost']['tokensPerCorrectReaction']['value']}"
        )
    for contrast, block in report.get("pairedComparisons", {}).items():
        strict = block["strictF1"]
        print(
            f"{contrast}: strictF1 delta={strict['pointDelta']:+.4f} "
            f"CI95=[{strict['ci95'][0]:+.4f},{strict['ci95'][1]:+.4f}] n={strict['n_clusters']} "
            f"p(>0)={strict['pDeltaGt0']:.3f}"
        )
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
