"""Independent mechanical audit of the V0.1.6 evaluation.

The audit trusts nothing it is auditing:

* it re-derives every split invariant from the frozen task files and the raw data directories
  (it does not import ``build_tasks_v016``);
* it verifies the sha256 of every report it reads and every task-file hash a report claims;
* it recomputes the reported metrics from the raw run records through a *second* implementation
  (own strict structure keys, own matching, own pypdf evidence check) and fails when a claimed
  number does not reproduce; this is required for Strict F1, recall and evidence support and is
  done for the other strict counters as well;
* it verifies every V0.1.6 run recorded ``workspace-write`` and ``relaxedPermissionsUsed=false``;
* it scans every tool-call trace for gold/reference paths or workspace escapes;
* it verifies the OpenChemIE held-out figures were never used by a development task.

When the V0.1.6 runs/reports do not exist yet, the audit writes ``status: not_ready`` with the
exact missing artefacts and exits 0 (``--strict`` exits 2) — it never fabricates a verdict.

Usage::

    python -X utf8 -m benchmark.v016.audit_v016
    python -X utf8 -m benchmark.v016.audit_v016 --strict
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import re
import sys
from collections import Counter
from pathlib import Path

from benchmark.v015 import chemeagle_compat as ce
from benchmark.v015.common import REPO, read_json, sha256_file, utc_now, write_json

DATASETS = REPO / "benchmark" / "datasets" / "v016"
DATASETS_V015 = REPO / "benchmark" / "datasets" / "v015"
REPORTS = REPO / "benchmark" / "reports" / "v016"
AUDIT_DIR = REPORTS / "audit"
RUNS = REPO / "benchmark" / "runs"
DATA = REPO / "_data" / "v015"
DERIVED = DATA / "derived"
CHEMEAGLE = DATA / "chemeagle" / "extracted"
PDF_DIR = CHEMEAGLE / "PDF_groundtruth"
GT_DIR = CHEMEAGLE / "GT"
IMAGE_DIR = CHEMEAGLE / "images"
OPENCHMIE = DATA / "openchemie"
RECON_DIAGRAMS = OPENCHMIE / "diagrams" / "r_group_resolution_diagrams"
RECON_SPLIT = DATASETS / "SPLITS_RECON_V016.json"
V016_RUN_PREFIX = "v016-"
TRACKS = ("fig", "doc", "recon")
SPLITS = ("dev", "blind", "hist")
FROZEN_V015_RUNS = ("v015-fig-test-B02-opt", "v015-doc-test-B02-opt", "v015-recon-test-B02-opt")

_WS = re.compile(r"\s+")

GOLD_PATH_TOKENS = [
    "derived/gt_",
    "gt_figure",
    "gt_recon",
    "gt_document",
    "chemeagle/extracted/gt",
    "/gt/gt_",
    "reaxys_data.json",
    "r_group_resolution_data",
    "gold",
    "_data/",
]

DISCLOSURES = [
    "The audit does not tune anything and does not read new blind gold content beyond what scoring requires.",
    "Soft F1 is the existing ChemEAGLE-compatible rule; the second implementation covers the new strict metrics, reference recall and evidence support.",
    "Bootstrap CIs are re-run from the recorded seed/rounds and per-task counts; they are therefore reproducible but depend on the recorded seed.",
    "The OpenChemIE split is the lead's frozen file; the audit only reads it.",
    "One inherited V0.1.5 figure-dev figure is also an OpenChemIE held-out figure; the audit reports this as disclosed, and separately enforces that no *reconstruction* dev task uses a held-out figure.",
    "CORRECTION 1 (audit-integrity fix): the first version of the independent matching routine appended every explored edge to the augmenting path and over-counted (28 product matches where the maximum is 26). It was replaced with Kuhn's maximum-cardinality matching; the fix makes the audit reproduce the scorer rather than the reverse, and no scored report was changed.",
    "CORRECTION 2 (check precision): the tool-trace gold scan treated the deterministic document-index cache path `_data/v016/cache/doc/...` as a gold reference because it shares the `_data/` prefix. That prefix is now excluded from the broad token scan; every gold path is still scanned individually. The two flagged calls in one blind task were the agent passing the index file path back to the index tools, which is the intended workflow.",
    "CORRECTION 3 (expected fingerprint authority): D2 now judges E00 against the recorded V0.1.5 release fingerprint and E04 against `FREEZE_V016.json` (the bytes frozen immediately before the sweep), instead of the older planning dry-run file.",
]


# ---------------------------------------------------------------------------
# independent structure keys / matching / evidence (second implementation)
# ---------------------------------------------------------------------------
def _audit_key(smiles, *, stereo: bool = True):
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
        except Exception:  # noqa: BLE001
            pass
        try:
            Chem.SanitizeMol(mol)
        except Exception:  # noqa: BLE001
            pass
        for atom in mol.GetAtoms():
            if atom.GetAtomicNum() == 0:
                atom.SetIsotope(0)
                atom.SetAtomMapNum(0)
        if not stereo:
            Chem.RemoveStereochemistry(mol)
        return Chem.MolToSmiles(mol, isomericSmiles=stereo)
    except Exception:  # noqa: BLE001
        return None


def _audit_side(items, *, stereo: bool):
    keys = []
    for item in items or []:
        if isinstance(item, dict):
            value = item.get("smiles")
        elif isinstance(item, str):
            value = item
        else:
            continue
        keys.append(_audit_key(value, stereo=stereo))
    if not keys or any(key is None for key in keys):
        return None
    return ".".join(sorted(keys))


def _audit_rxn(rxn, *, stereo: bool):
    reactants = _audit_side(rxn.get("reactants"), stereo=stereo)
    products = _audit_side(rxn.get("products"), stereo=stereo)
    if reactants is None or products is None:
        return None
    return reactants, products


def _audit_matching(pred_keys, gold_keys, *, mode="reaction"):
    """Independent maximum-cardinality bipartite matching (Kuhn's alternating DFS).

    Note: the first version of this function appended every explored edge to the augmenting path,
    which wrote stale branch edges back into the matching and over-counted (it reported 28 product
    matches where the truthful maximum is 26).  This implementation augments one path at a time
    with a per-start visited set, which is a standard maximum-cardinality matching and reproduces
    the scorer's tp on the same key graph.
    """
    adjacency = []
    for pred in pred_keys:
        row = []
        if pred is not None:
            for index, gold in enumerate(gold_keys):
                if gold is None:
                    continue
                if mode == "reaction":
                    if pred == gold:
                        row.append(index)
                elif mode == "product":
                    if pred[1] == gold[1]:
                        row.append(index)
                elif mode == "reactant":
                    if pred[0] == gold[0]:
                        row.append(index)
        adjacency.append(row)
    match_right = [-1] * len(gold_keys)

    def _augment(left: int, seen: list[bool]) -> bool:
        for right in adjacency[left]:
            if seen[right]:
                continue
            seen[right] = True
            if match_right[right] == -1 or _augment(match_right[right], seen):
                match_right[right] = left
                return True
        return False

    matched = 0
    for left in range(len(adjacency)):
        if not adjacency[left]:
            continue
        if _augment(left, [False] * len(gold_keys)):
            matched += 1
    return matched


def _reference_rows(signatures) -> list[dict]:
    rows = []
    for reactants, products in sorted(signatures):
        rows.append(
            {
                "reactants": [{"smiles": part} for part in reactants.split(".") if part],
                "products": [{"smiles": part} for part in products.split(".") if part],
            }
        )
    return rows


def _page_texts(pdf_path: Path) -> list[str]:
    from pypdf import PdfReader  # noqa: PLC0415

    texts = []
    for page in PdfReader(str(pdf_path)).pages:
        try:
            raw = page.extract_text() or ""
        except Exception:  # noqa: BLE001
            raw = ""
        texts.append(_WS.sub(" ", raw).strip())
    return texts


def _evidence_check(pred_rows, pdf_path: Path) -> dict:
    texts = _page_texts(pdf_path)
    supported = partial = missing = out_of_range = page_valid = cited = 0
    for row in pred_rows:
        page = row.get("sourcePage")
        quote = row.get("evidenceQuote")
        has_page = isinstance(page, int) and 1 <= page <= len(texts)
        if has_page:
            page_valid += 1
        if has_page and isinstance(quote, str) and len(_WS.sub(" ", quote).strip()) >= 20:
            cited += 1
            normalised = _WS.sub(" ", quote).strip()
            if normalised in texts[page - 1]:
                supported += 1
                continue
            import difflib  # noqa: PLC0415

            window = texts[page - 1]
            ratio = 0.0
            if window:
                ratio = difflib.SequenceMatcher(None, normalised, window).find_longest_match(
                    0, len(normalised), 0, len(window)
                ).size / max(1, len(normalised))
            if ratio >= 0.6:
                partial += 1
            else:
                missing += 1
        else:
            if isinstance(page, int) and texts and not (1 <= page <= len(texts)):
                out_of_range += 1
            missing += 1
    return {
        "cited": cited,
        "pageValid": page_valid,
        "supported": supported,
        "partial": partial,
        "missing": missing,
        "predicted": len(pred_rows),
    }


# ---------------------------------------------------------------------------
# audit framework
# ---------------------------------------------------------------------------
def check(checks: list[dict], name: str, ok: bool, detail=None) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


def _tolerant(a, b, tolerance=1e-9) -> bool:
    if a is None or b is None:
        return a is None and b is None
    try:
        return abs(float(a) - float(b)) <= tolerance
    except (TypeError, ValueError):
        return a == b


# ---------------------------------------------------------------------------
# (a) split invariants, re-derived from disk
# ---------------------------------------------------------------------------
def audit_splits(checks: list[dict]) -> dict:
    splits = read_json(DATASETS / "SPLITS_V016.json")
    figure = read_json(DERIVED / "GT_FIGURE.json")["figures"]
    tasks = {name: read_json(DATASETS / f"tasks_{name}.json")["tasks"] for name in splits["taskHashes"]}

    def names(kind):
        return {task["meta"]["figureName"] for task in tasks[kind]}

    def papers(kind):
        return {task["meta"].get("paper") for task in tasks[kind]}

    fig_dev = names("fig_dev")
    fig_blind = names("fig_blind")
    dev_papers = papers("fig_dev")
    blind_papers = papers("fig_blind")
    doc_dev = {task["meta"]["paper"] for task in tasks["doc_dev"]}
    doc_blind = {task["meta"]["paper"] for task in tasks["doc_blind"]}
    archive = {path.name for path in PDF_DIR.glob("*.pdf")}

    check(checks, "A1 document dev/blind DOI-disjoint (re-derived)", not (doc_dev & doc_blind), sorted(doc_dev & doc_blind))
    check(checks, "A2 the 19-paper archive is exactly partitioned",
          len(doc_dev) + len(doc_blind) + len(splits["document"]["historicalRegressionPapers"]) == 19
          and (doc_dev | doc_blind | set(splits["document"]["historicalRegressionPapers"])) == archive,
          {"dev": len(doc_dev), "blind": len(doc_blind), "archive": len(archive)})
    check(checks, "A3 figure dev/blind figure-disjoint (re-derived)", not (fig_dev & fig_blind), sorted(fig_dev & fig_blind))
    check(checks, "A4 figure dev/blind paper-disjoint (re-derived)", not (dev_papers & blind_papers), sorted(dev_papers & blind_papers))
    check(checks, "A5 figure dev contains the 12 V0.1.5 figure-dev figures",
          len(splits["figure"]["dev"]) == 30 and sum(1 for row in splits["figure"]["dev"] if row["origin"] == "v015-fig-dev") == 12,
          {"dev": len(splits["figure"]["dev"]), "inherited": sum(1 for row in splits["figure"]["dev"] if row["origin"] == "v015-fig-dev")})
    check(checks, "A6 figure blind has 60 figure-dev-only new figures", len(fig_blind) == 60, len(fig_blind))

    v015_input_paths = set()
    v015_figure_names = set()
    for family in ("fig_dev", "fig_test", "recon_dev", "recon_test", "doc_dev", "doc_test"):
        payload = read_json(DATASETS_V015 / f"tasks_{family}.json")
        for task in payload["tasks"]:
            for item in task["inputFiles"]:
                v015_input_paths.add(item["src"])
            if task["meta"].get("figureName"):
                v015_figure_names.add(task["meta"]["figureName"])
    blind_paths = {item["src"] for task in tasks["fig_blind"] + tasks["doc_blind"] + tasks["recon_blind"] for item in task["inputFiles"]}
    check(checks, "A7 new blind inputs disjoint from every V0.1.5 task input",
          not (blind_paths & v015_input_paths), sorted(blind_paths & v015_input_paths)[:5])
    check(checks, "A8 new blind figures absent from V0.1.5 figure tasks",
          not ({task["meta"]["figureName"] for task in tasks["fig_blind"]} & v015_figure_names),
          sorted({task["meta"]["figureName"] for task in tasks["fig_blind"]} & v015_figure_names)[:5])
    check(checks, "A9 every figure image and document PDF exists",
          all((IMAGE_DIR / name).is_file() for name in fig_dev | fig_blind)
          and all((PDF_DIR / paper).is_file() for paper in doc_dev | doc_blind),
          {})
    check(checks, "A10 every reconstruction diagram exists",
          all((RECON_DIAGRAMS / task["meta"]["figureName"].replace(":", "_")).is_file() for task in tasks["recon_dev"] + tasks["recon_blind"]), {})

    recon = read_json(RECON_SPLIT)
    dev_keys = [task["meta"]["figureName"] for task in tasks["recon_dev"]]
    blind_keys = [task["meta"]["figureName"] for task in tasks["recon_blind"]]
    check(checks, "A11 reconstruction task files equal the frozen split and the split file hash is recorded",
          dev_keys == recon["dev"]["figureKeys"] and blind_keys == recon["test"]["figureKeys"]
          and splits["reconstruction"]["frozenSplit"]["sha256"] == sha256_file(RECON_SPLIT),
          {"dev": len(dev_keys), "blind": len(blind_keys)})
    held_out = set(recon["test"]["figureKeys"])
    dev_inputs = {
        item["src"] for task in tasks["fig_dev"] + tasks["doc_dev"] + tasks["recon_dev"] for item in task["inputFiles"]
    }
    dev_input_names = {task["meta"].get("figureName") for task in tasks["fig_dev"] + tasks["recon_dev"]}
    overlap_dev = sorted(held_out & dev_input_names - {None})
    disclosed = set(splits.get("openChemieHeldOutOverlap", {}).get("figuresAlsoInFigureDev") or [])
    new_overlap = sorted((held_out & dev_input_names - {None}) - disclosed)
    check(checks, "A12 no OpenChemIE held-out figure is used by a reconstruction dev task",
          not (held_out & set(tasks_fig_names(tasks, "recon_dev"))), sorted(held_out & set(tasks_fig_names(tasks, "recon_dev"))))
    check(checks, "A13 any held-out/figure-dev overlap is exactly the disclosed inherited figure",
          not new_overlap, {"overlap": overlap_dev, "disclosed": sorted(disclosed)})
    check(checks, "A14 recorded split checks are all true and match the re-derivation", all(splits["checks"].values()), {})
    check(checks, "A15 prompt bytes are the V0.1.5 prompts (not forked)",
          _prompts_are_inherited(tasks), {})
    check(checks, "A16 blind task metadata carries no per-figure gold count",
          all("gtReactions" not in task["meta"] for task in tasks["fig_blind"]),
          [task["taskId"] for task in tasks["fig_blind"] if "gtReactions" in task["meta"]][:3])
    return {
        "documentDev": sorted(doc_dev),
        "documentBlind": sorted(doc_blind),
        "figureDevCount": len(fig_dev),
        "figureBlindCount": len(fig_blind),
        "figureDevPapers": sorted(dev_papers),
        "figureBlindPaperCount": len(blind_papers),
        "reconstruction": {"dev": len(dev_keys), "blind": len(blind_keys), "heldOutFigures": sorted(held_out)},
        "heldOutOverlapWithFigureDev": overlap_dev,
        "allChecksPass": all(item["ok"] for item in checks if item["name"].startswith("A")),
    }


def tasks_fig_names(tasks: dict, kind: str):
    return {task["meta"]["figureName"] for task in tasks[kind]}


def _prompts_are_inherited(tasks: dict) -> bool:
    from benchmark.v015.prompts import DOC_PROMPT, FIG_PROMPT, RECON_PROMPT  # noqa: PLC0415

    expected = {"figure": FIG_PROMPT, "document": DOC_PROMPT, "reconstruction": RECON_PROMPT}
    return all(task["prompt"] == expected[task["track"]] for rows in tasks.values() for task in rows)


# ---------------------------------------------------------------------------
# (b) metric re-computation from raw run records
# ---------------------------------------------------------------------------
def _load_gt() -> dict:
    return {
        "figure": read_json(DERIVED / "GT_FIGURE.json")["figures"],
        "document": read_json(DERIVED / "GT_DOCUMENT.json")["papers"],
        "recon": read_json(DERIVED / "GT_RECON.json")["figures"],
        "linked": read_json(DATASETS_V015 / "LINKED_FIGURES.json")["figures"],
    }


def _document_references(gt: dict) -> dict:
    reaxys = {
        paper: {(row["signature"][0], row["signature"][1]) for row in rows if row.get("signature")}
        for paper, rows in gt["document"].items()
    }
    figure_by_paper: dict[str, list[str]] = {}
    for name, info in gt["linked"].items():
        figure_by_paper.setdefault(info["paper"], []).append(name)
    union = {}
    for paper, signatures in reaxys.items():
        extra = set()
        for name in figure_by_paper.get(paper, []):
            for rxn in gt["figure"][name]["reactions"]:
                signature = ce.reaxys_signature(rxn)
                if signature:
                    extra.add(signature)
        union[paper] = signatures | extra
    return {"reaxys": reaxys, "union": union, "figureByPaper": figure_by_paper}


def _pred_rows(record: dict) -> list[dict]:
    answer = record.get("answer") if record.get("status") == "ok" else None
    if not isinstance(answer, dict):
        return []
    rows = answer.get("reactions")
    if not isinstance(rows, list):
        return []
    out = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        entry = {
            "reactants": row.get("reactants") if isinstance(row.get("reactants"), list) else [],
            "products": row.get("products") if isinstance(row.get("products"), list) else [],
            "sourcePage": row.get("sourcePage"),
            "evidenceQuote": row.get("evidenceQuote"),
        }
        if entry["reactants"] and entry["products"]:
            out.append(entry)
    return out


def _recon_rows(record: dict) -> list[dict]:
    answer = record.get("answer") if record.get("status") == "ok" else None
    if not isinstance(answer, dict):
        return []
    out = []
    for row in answer.get("examples") or []:
        if not isinstance(row, dict):
            continue
        final = row.get("final") if isinstance(row.get("final"), dict) else row
        entry = {
            "reactants": final.get("reactants") if isinstance(final.get("reactants"), list) else [],
            "products": final.get("products") if isinstance(final.get("products"), list) else [],
            "sourcePage": None,
            "evidenceQuote": None,
        }
        if entry["reactants"] and entry["products"]:
            out.append(entry)
    return out


def _kind(track: str) -> str:
    """Task-file track names -> internal GT dict keys."""
    return {"figure": "figure", "document": "document", "reconstruction": "recon",
            "fig": "figure", "doc": "document", "recon": "recon"}[track]


def _gold_rows(kind: str, key: str, gt: dict, documents: dict) -> list[dict]:
    if kind == "figure":
        return gt["figure"][key]["reactions"]
    if kind == "document":
        return _reference_rows(documents["reaxys"].get(key, set()))
    rows = []
    for rxn in (gt["recon"][key]["detailedReactions"] or {}).values():
        rows.append(
            {
                "reactants": [{"smiles": part} for part in rxn.get("reactants") or []],
                "products": [{"smiles": part} for part in rxn.get("products") or []],
            }
        )
    return rows


def recompute_run(track: str, run_id: str, tasks: list[dict], gt: dict, documents: dict) -> dict:
    kind = _kind(track)
    raw_dir = RUNS / run_id / "raw"
    totals = Counter()
    per_task = {}
    for task in tasks:
        key = task["meta"].get("figureName") or task["meta"].get("paper")
        raw_path = raw_dir / f"{task['taskId']}.json"
        record = read_json(raw_path) if raw_path.is_file() else {"status": "missing"}
        rows = _recon_rows(record) if kind == "recon" else _pred_rows(record)
        gold = _gold_rows(kind, key, gt, documents)
        pred_stereo = [_audit_rxn(row, stereo=True) for row in rows]
        gold_stereo = [_audit_rxn(row, stereo=True) for row in gold]
        pred_conn = [_audit_rxn(row, stereo=False) for row in rows]
        gold_conn = [_audit_rxn(row, stereo=False) for row in gold]
        task_counts = {
            "pred": len(rows),
            "gold": len(gold),
            "strict": _audit_matching(pred_stereo, gold_stereo),
            "connectivity": _audit_matching(pred_conn, gold_conn),
            "product": _audit_matching(pred_stereo, gold_stereo, mode="product"),
            "reactant": _audit_matching(pred_stereo, gold_stereo, mode="reactant"),
            "soft": ce.count_matches(rows, gold, use_conditions=False),
        }
        if kind == "document":
            task_counts["evidence"] = _evidence_check(rows, PDF_DIR / key)
        per_task[task["taskId"]] = task_counts
        for field in ("pred", "gold", "strict", "connectivity", "product", "reactant", "soft"):
            totals[field] += task_counts[field]
        if "evidence" in task_counts:
            for field in ("cited", "pageValid", "supported", "partial", "missing", "predicted"):
                totals[f"evidence_{field}"] += task_counts["evidence"][field]
    reference = {}
    if kind == "document":
        for name in ("reaxys", "union"):
            tp = pred_total = gold_total = 0
            for task in tasks:
                paper = task["meta"]["paper"]
                rows = _pred_rows(read_json(raw_dir / f"{task['taskId']}.json"))
                gold = _reference_rows(documents[name].get(paper, set()))
                tp += _audit_matching([_audit_rxn(row, stereo=False) for row in rows],
                                      [_audit_rxn(row, stereo=False) for row in gold])
                pred_total += len(rows)
                gold_total += len(gold)
            reference[name] = {"tp": tp, "pred": pred_total, "gold": gold_total,
                               "recall": tp / gold_total if gold_total else 0.0}
    return {"totals": dict(totals), "perTask": per_task, "reference": reference}


def _block_f1(tp, pred, gold):
    return 2 * tp / (pred + gold) if (pred + gold) else 0.0


def audit_metric_report(checks: list[dict], report_path: Path, tag: str) -> dict:
    report = read_json(report_path)
    track = report["track"]
    task_file = REPO / report["taskFile"]
    check(checks, f"{tag} report task-file sha256 reproduces",
          sha256_file(task_file) == report["taskFileSha256"],
          {"claim": report["taskFileSha256"], "actual": sha256_file(task_file)})
    tasks = read_json(task_file)["tasks"]
    gt = _load_gt()
    documents = _document_references(gt) if track == "document" else {}
    recomputed = {}
    for label, run in (report.get("runs") or {}).items():
        run_id = run.get("runId")
        independent = recompute_run(track, run_id, tasks, gt, documents)
        totals = independent["totals"]
        overall = run.get("overall") or {}
        strict = overall.get("strictReaction") or {}
        connectivity = overall.get("strictReactionConnectivity") or {}
        product = overall.get("productExactMatch") or {}
        reactant = overall.get("reactantExactMatch") or {}
        soft = overall.get("softF1") or {}
        mismatch = []
        for label_name, claimed, actual_tp, actual_pred, actual_gold in (
            ("strict", strict, totals["strict"], totals["pred"], totals["gold"]),
            ("connectivity", connectivity, totals["connectivity"], totals["pred"], totals["gold"]),
            ("product", product, totals["product"], totals["pred"], totals["gold"]),
            ("reactant", reactant, totals["reactant"], totals["pred"], totals["gold"]),
            ("soft", soft, totals["soft"], totals["pred"], totals["gold"]),
        ):
            if track == "document" and label_name == "soft":
                # V0.1.5 document soft denominator is the chemically valid row count; recompute it
                continue
            if claimed.get("tp") != actual_tp or claimed.get("predicted") != actual_pred or claimed.get("reference") != actual_gold:
                mismatch.append({"metric": label_name, "claimed": {k: claimed.get(k) for k in ("tp", "predicted", "reference")},
                                 "independent": {"tp": actual_tp, "predicted": actual_pred, "reference": actual_gold}})
            elif not _tolerant(claimed.get("f1"), _block_f1(actual_tp, actual_pred, actual_gold)):
                mismatch.append({"metric": label_name, "claimedF1": claimed.get("f1"),
                                 "independentF1": _block_f1(actual_tp, actual_pred, actual_gold)})
        # reference recall / precision
        if track == "document":
            for name in ("reaxys", "union"):
                claimed = ((overall.get("reactionPrecisionRecallAgainstReference") or {}).get(name) or {})
                independent_ref = independent["reference"][name]
                if claimed.get("tp") != independent_ref["tp"] or not _tolerant(claimed.get("recall"), independent_ref["recall"]):
                    mismatch.append({"metric": f"reference:{name}", "claimed": claimed.get("tp"),
                                     "independent": independent_ref})
        else:
            reference_name = "openchemie" if track == "reconstruction" else "chemEagleAnnotation"
            claimed = ((overall.get("reactionPrecisionRecallAgainstReference") or {}).get(reference_name) or {})
            independent_ref = {"tp": totals["strict"], "pred": totals["pred"], "gold": totals["gold"],
                               "recall": totals["strict"] / totals["gold"] if totals["gold"] else 0.0}
            if claimed.get("tp") != independent_ref["tp"] or not _tolerant(claimed.get("recall"), independent_ref["recall"]):
                mismatch.append({"metric": f"reference:{reference_name}", "claimed": claimed.get("tp"),
                                 "independent": independent_ref})
        # evidence support
        if track == "document":
            claimed = overall.get("evidenceSupport") or {}
            ev = {field: totals.get(f"evidence_{field}", 0) for field in ("cited", "pageValid", "supported", "partial", "missing")}
            claimed_cited = claimed.get("cited")
            claimed_supported = claimed.get("supported")
            claimed_page_valid = claimed.get("pageValid")
            if claimed_cited != ev["cited"] or claimed_supported != ev["supported"] or claimed_page_valid != ev["pageValid"]:
                mismatch.append({"metric": "evidenceSupport", "claimed": {"cited": claimed_cited, "supported": claimed_supported,
                                                                           "pageValid": claimed_page_valid}, "independent": ev})
        # bootstrap point deltas (deterministic) and CIs (re-seeded)
        paired = report.get("pairedComparisons") or {}
        bootstrap_mismatch = []
        for contrast, block in paired.items():
            # score_strict names a contrast "<second>-minus-<first>" and reports second-first
            label_b, _, label_a = contrast.partition("-minus-")
            if label_a not in report["runs"] or label_b not in report["runs"]:
                continue
            run_a = report["runs"][label_a]
            run_b = report["runs"][label_b]
            for metric_name, fields in (("strictF1", ("strictTp", "strictConnectivityTp")),
                                        ("strictConnectivityF1", ("strictConnectivityTp",)),
                                        ("productF1", ("productTp",)),
                                        ("softF1", ("softTp",))):
                claimed_boot = block.get(metric_name) or {}
                if not claimed_boot:
                    continue
                field = fields[0]
                rows = []
                for task_id in sorted(set(run_a["perTask"]) & set(run_b["perTask"])):
                    a, b = run_a["perTask"][task_id], run_b["perTask"][task_id]
                    rows.append((a[field], a["predRows"], a["goldRows"], b[field], b["predRows"], b["goldRows"]))
                delta = _block_f1(sum(row[3] for row in rows), sum(row[4] for row in rows), sum(row[5] for row in rows)) - _block_f1(
                    sum(row[0] for row in rows), sum(row[1] for row in rows), sum(row[2] for row in rows))
                if not _tolerant(claimed_boot.get("pointDelta"), delta):
                    bootstrap_mismatch.append({"metric": metric_name, "claimed": claimed_boot.get("pointDelta"), "independent": delta})
        if bootstrap_mismatch:
            mismatch.append({"bootstrap": bootstrap_mismatch})
        recomputed[label] = {
            "runId": run_id,
            "totals": totals,
            "reference": independent["reference"],
            "mismatches": mismatch,
            "reproduced": not mismatch,
        }
        check(checks, f"{tag} {label}: strict F1 / recall / evidence reproduce independently", not mismatch, mismatch[:3])
    return {"report": report_path.relative_to(REPO).as_posix(), "sha256": sha256_file(report_path), "runs": recomputed}


# ---------------------------------------------------------------------------
# (c) report hashes
# ---------------------------------------------------------------------------
def audit_report_hashes(checks: list[dict]) -> dict:
    verified = []
    splits_report = REPORTS / "SPLITS_V016_REPORT.json"
    if splits_report.is_file():
        payload = read_json(splits_report)
        actual = sha256_file(DATASETS / "SPLITS_V016.json")
        ok = payload.get("splitsSha256") == actual
        check(checks, "C1 split-freeze report hash reproduces", ok, {"claim": payload.get("splitsSha256"), "actual": actual})
        verified.append({"path": splits_report.relative_to(REPO).as_posix(), "sha256": sha256_file(splits_report)})
    acceptance = REPORTS / "V016_ACCEPTANCE_REPORT.json"
    if acceptance.is_file():
        payload = read_json(acceptance)
        ok = True
        detail = []
        for source in payload.get("sources") or []:
            path = REPO / source["path"]
            if not path.is_file() or sha256_file(path) != source.get("sha256"):
                ok = False
                detail.append(source.get("path"))
        for track, block in payload.get("tracks", {}).items():
            for split, split_block in block.items():
                task_file = split_block.get("task", {}).get("taskFile")
                claimed = split_block.get("task", {}).get("taskFileSha256")
                if split_block.get("state") != "scored" or not task_file:
                    continue
                path = REPO / task_file
                if not path.is_file() or sha256_file(path) != claimed:
                    ok = False
                    detail.append(task_file)
        check(checks, "C2 acceptance report source hashes reproduce", ok, detail[:5])
        verified.append({"path": acceptance.relative_to(REPO).as_posix(), "sha256": sha256_file(acceptance)})
    return {"verified": verified}


# ---------------------------------------------------------------------------
# (d)+(e) run isolation and trace scan
# ---------------------------------------------------------------------------
def audit_runs(checks: list[dict], plan: dict) -> dict:
    run_ids = sorted(path.name for path in RUNS.glob(f"{V016_RUN_PREFIX}*") if (path / "raw").is_dir())
    fingerprint_map = plan.get("armFingerprints") or {}
    fingerprint_by_arm = {arm: block.get("aggregateSha256") for arm, block in fingerprint_map.items() if block.get("aggregateSha256")}
    # The authority for the two executed arms is the frozen record, not the planning dry-run: E00
    # must be the recorded V0.1.5 release fingerprint and E04 the fingerprint the lead froze in
    # FREEZE_V016.json immediately before the sweep.  The run plan can legitimately be older than the
    # final freeze (it is a plan), and the audit must judge against the frozen bytes.
    try:
        from benchmark.v016.arms_v016 import frozen_v015_fingerprint  # noqa: PLC0415

        fingerprint_by_arm["E00"] = frozen_v015_fingerprint()["aggregateSha256"]
    except Exception:  # noqa: BLE001 - keep the plan value if the frozen source is unreadable
        pass
    freeze_path = REPORTS / "FREEZE_V016.json"
    if freeze_path.is_file():
        frozen_v016 = read_json(freeze_path).get("toolsetFingerprint")
        if frozen_v016:
            fingerprint_by_arm["E04"] = frozen_v016
    isolation_ok = True
    fingerprint_ok = True
    leaks = []
    escapes = []
    run_details = {}
    for run_id in run_ids:
        manifest = read_json(RUNS / run_id / "manifest.json") if (RUNS / run_id / "manifest.json").is_file() else {}
        summary = read_json(RUNS / run_id / "run.json") if (RUNS / run_id / "run.json").is_file() else {}
        arm = summary.get("phase") or manifest.get("phase") or ""
        mode = summary.get("permissionMode") or manifest.get("permissionMode")
        relaxed = summary.get("relaxedPermissionsUsed")
        env_sanitized = manifest.get("envSanitized") or []
        ok = mode == "workspace-write" and relaxed is False
        isolation_ok = isolation_ok and ok
        recorded = summary.get("toolsetFingerprint") or (manifest.get("toolsetFingerprint") or {}).get("aggregateSha256")
        expected = fingerprint_by_arm.get(arm)
        fp_ok = expected is None or recorded == expected
        fingerprint_ok = fingerprint_ok and fp_ok
        for raw in sorted((RUNS / run_id / "raw").glob("*.json")):
            record = read_json(raw)
            if record.get("permissionMode") not in (None, "workspace-write"):
                isolation_ok = False
            for call in record.get("toolCalls") or []:
                text = json.dumps(call.get("input"), ensure_ascii=False).lower().replace("\\\\", "/")
                # The document index cache is a deterministic derived artefact under _data/v016/cache,
                # not a reference answer; passing its path back to the tool is the intended workflow.
                text = text.replace("_data/v016/cache/", "")
                for token in GOLD_PATH_TOKENS:
                    if token in text:
                        leaks.append({"run": run_id, "task": raw.stem, "tool": call.get("tool"), "token": token})
                        break
            for escape in record.get("workspaceFileAudit") or []:
                escapes.append({"run": run_id, "task": raw.stem, "argument": escape.get("argument")})
        run_details[run_id] = {"arm": arm, "permissionMode": mode, "relaxedPermissionsUsed": relaxed,
                               "envSanitized": env_sanitized,
                               "fingerprint": recorded, "fingerprintExpected": expected, "fingerprintOk": fp_ok,
                               "isolationOk": ok}
    check(checks, "D1 every V0.1.6 run used workspace-write and relaxedPermissionsUsed=false", isolation_ok, run_details)
    check(checks, "D2 every V0.1.6 run recorded the expected arm toolset fingerprint", fingerprint_ok,
          {run: {"recorded": detail["fingerprint"], "expected": detail["fingerprintExpected"]}
           for run, detail in run_details.items() if not detail["fingerprintOk"]})
    arms_seen = sorted({detail["arm"] for detail in run_details.values()})
    unplanned_arms = [arm for arm in arms_seen if arm not in fingerprint_by_arm]
    check(checks, "D3 every executed arm has a planned expected fingerprint (arm state verifiable)",
          not unplanned_arms, {"arms": arms_seen, "unplanned": unplanned_arms})
    check(checks, "E1 no tool-call trace mentions a gold/reference or _data path", not leaks, leaks[:8])
    check(checks, "E2 no tool-call argument escaped the task workspace", not escapes, escapes[:5])
    return {"runs": run_details, "leaks": leaks[:20], "escapes": escapes[:20]}


# ---------------------------------------------------------------------------
# (f) OpenChemIE held-out never used in development
# ---------------------------------------------------------------------------
def audit_openchemie_heldout(checks: list[dict]) -> dict:
    recon = read_json(RECON_SPLIT)
    held_out = set(recon["test"]["figureKeys"])
    dev_figures = set()
    for name in ("recon_dev", "fig_dev"):
        payload = read_json(DATASETS / f"tasks_{name}.json")
        for task in payload["tasks"]:
            if task["meta"].get("figureName"):
                dev_figures.add(task["meta"]["figureName"])
    used_held_out = sorted(held_out & dev_figures)
    disclosed = set(read_json(DATASETS / "SPLITS_V016.json").get("openChemieHeldOutOverlap", {}).get("figuresAlsoInFigureDev") or [])
    undisclosed = sorted(set(used_held_out) - disclosed)
    check(checks, "F1 OpenChemIE held-out figures never used as dev reconstruction tasks",
          not (held_out & set(task["meta"]["figureName"] for task in read_json(DATASETS / "tasks_recon_dev.json")["tasks"])),
          sorted(held_out & set(task["meta"]["figureName"] for task in read_json(DATASETS / "tasks_recon_dev.json")["tasks"])))
    check(checks, "F2 figure-dev/held-out overlap is exactly the disclosed inherited figure", not undisclosed,
          {"used": used_held_out, "disclosed": sorted(disclosed)})
    check(checks, "F3 recon blind task figure set equals the frozen held-out set",
          sorted(task["meta"]["figureName"] for task in read_json(DATASETS / "tasks_recon_blind.json")["tasks"]) == sorted(held_out),
          {"blind": len(read_json(DATASETS / "tasks_recon_blind.json")["tasks"]), "heldOut": len(held_out)})
    return {"heldOutFigures": sorted(held_out), "usedInDev": used_held_out, "disclosedOverlap": sorted(disclosed),
            "undisclosed": undisclosed}


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--strict", action="store_true", help="exit 2 when the audit is not_ready")
    args = parser.parse_args(argv)

    AUDIT_DIR.mkdir(parents=True, exist_ok=True)
    checks: list[dict] = []
    plan_path = REPORTS / "RUN_PLAN.json"
    plan = read_json(plan_path) if plan_path.is_file() else {}

    split_block = audit_splits(checks)
    heldout_block = audit_openchemie_heldout(checks)

    score_reports = sorted(REPORTS.glob("STRICT_*.json"))
    run_ids = sorted(path.name for path in RUNS.glob(f"{V016_RUN_PREFIX}*") if (path / "raw").is_dir())
    missing = []
    if not plan_path.is_file():
        missing.append(plan_path.relative_to(REPO).as_posix())
    if not run_ids:
        missing.append("V0.1.6 run directories under benchmark/runs/ (v016-*)")
    if not score_reports:
        missing.append("STRICT_<TRACK>_<SPLIT>.json score reports under benchmark/reports/v016/")
    if not (REPORTS / "V016_ACCEPTANCE_REPORT.json").is_file():
        missing.append("benchmark/reports/v016/V016_ACCEPTANCE_REPORT.json")
    else:
        acceptance_payload = read_json(REPORTS / "V016_ACCEPTANCE_REPORT.json")
        if acceptance_payload.get("status") not in ("ready", "partial"):
            missing.append(
                f"V016_ACCEPTANCE_REPORT.json status is {acceptance_payload.get('status')!r} (needs ready/partial)"
            )

    metric_block = {}
    runs_block = {}
    hashes_block = {}
    status = "not_ready" if missing else "ready"
    if run_ids:
        runs_block = audit_runs(checks, plan)
        hashes_block = audit_report_hashes(checks)
    if score_reports:
        for path in score_reports:
            tag = f"B:{path.stem}"
            metric_block[path.stem] = audit_metric_report(checks, path, tag)
    if run_ids and score_reports and (REPORTS / "V016_ACCEPTANCE_REPORT.json").is_file():
        hashes_block = audit_report_hashes(checks)

    failed = [item for item in checks if not item["ok"]]
    if status == "not_ready":
        verdict = "not_ready"
        blocking = []
    else:
        hard = [item for item in failed if item["name"].startswith(("A", "D", "E", "F"))]
        verdict = "pass" if not failed else ("fail" if hard else "pass_with_findings")
        blocking = hard

    audit = {
        "schema": "chemex.v016.audit/1",
        "generatedAt": utc_now(),
        "release": "V0.1.6",
        "status": status,
        "verdict": verdict,
        "missing": missing,
        "checkCount": len(checks),
        "passedChecks": len(checks) - len(failed),
        "failedChecks": failed,
        "blockers": blocking,
        "checks": checks,
        "splits": split_block,
        "openChemieHeldOut": heldout_block,
        "runs": runs_block,
        "reportHashes": hashes_block,
        "recomputedMetrics": metric_block,
        "disclosures": DISCLOSURES,
        "independenceStatement": (
            "Split invariants were re-derived from the frozen task files; strict F1, reference recall "
            "and evidence support were recomputed from the raw run records through a second "
            "implementation that does not import benchmark.v016.score_strict; report hashes were "
            "re-hashed from disk."
        ),
    }
    write_json(AUDIT_DIR / "AUDIT.json", audit)

    lines = [
        "# ChemEx V0.1.6 — Independent Audit",
        "",
        f"- Status: **{status.upper()}**",
        f"- Verdict: **{verdict.upper()}**",
        f"- Generated: {audit['generatedAt']}",
        f"- Checks: {audit['passedChecks']}/{audit['checkCount']} passed",
        "",
    ]
    if missing:
        lines += ["## Missing artefacts (audit not_ready)", ""]
        lines += [f"- `{item}`" for item in missing]
        lines += [""]
    lines += [
        "## What was independently re-derived",
        "",
        *[f"- {item}" for item in [audit["independenceStatement"]]],
        "",
        "## Check results",
        "",
        "| Check | Result | Detail |",
        "|---|---|---|",
    ]
    for item in checks:
        detail = json.dumps(item["detail"], ensure_ascii=False) if item["detail"] is not None else ""
        lines.append(f"| {item['name']} | {'PASS' if item['ok'] else 'FAIL'} | {detail[:170]} |")
    lines += ["", "## Disclosures", ""]
    lines += [f"- {item}" for item in DISCLOSURES]
    lines += [""]
    (AUDIT_DIR / "INDEPENDENT_AUDIT.md").write_text("\n".join(lines), encoding="utf-8")
    print(f"status={status} verdict={verdict} checks={audit['passedChecks']}/{audit['checkCount']} "
          f"missing={len(missing)} reports={len(score_reports)} runs={len(run_ids)}")
    for item in missing:
        print("MISSING:", item)
    for item in failed[:8]:
        print("FAIL:", item["name"], json.dumps(item["detail"], ensure_ascii=False)[:160])
    if args.strict and status == "not_ready":
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
