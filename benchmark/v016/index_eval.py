"""Measured evaluation of the V0.1.6 deterministic Chemical Document Index.

Everything here is deterministic and offline: no model calls, no network, no OCR.  The script
builds the index for every paper in ``_data/v015/chemeagle/extracted/PDF_groundtruth`` (19 PDFs),
measures build time/size/byte-identical rebuilds, counts what the index exposes, and estimates
retrieval usefulness against the V0.1.5 Reaxys-linked reaction reference with *mechanical token
matching only*.

The retrieval metric is a proxy, not a gold score.  It asks: "does the index expose a plausible
evidence source on a page whose text mechanically mentions a token derived from this reaction?"
The tokens are molecular formulas, monoisotopic masses (with common adducts) and -- when the
ChemEAGLE figure annotation can be signature-matched to the Reaxys row -- printed compound labels.
A reaction that produces no such token is *not* evidence that the reaction is absent from the
paper; it only means a mechanical locator cannot find it from structure data alone.

Usage::

    python -X utf8 -m benchmark.v016.index_eval                       # all 19 papers
    python -X utf8 -m benchmark.v016.index_eval --papers acs.joc.2c00176
    python -X utf8 -m benchmark.v016.index_eval --no-registry         # skip OPSIN resolution

Writes ``benchmark/reports/v016/DOCUMENT_INDEX_EVAL.json``.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import statistics
import sys
import tempfile
import time
from typing import Any

from rdkit import Chem, RDLogger
from rdkit.Chem import Descriptors, rdMolDescriptors

from benchmark.v016.common import (  # noqa: E402
    PDF_DIR,
    REPORTS,
    REPO,
    SKILL_SCRIPTS,
    ensure_dirs,
)
from benchmark.v015.common import (  # noqa: E402
    read_json,
    sha256_file,
    utc_now,
    write_json,
)

RDLogger.DisableLog("rdApp.*")

if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

import docindex  # noqa: E402
import registry  # noqa: E402

REPORT_PATH = REPORTS / "DOCUMENT_INDEX_EVAL.json"
REPORT_SCHEMA = "chemex.v016.document-index-eval/1"
GT_DIR = REPO / "_data" / "v015" / "chemeagle" / "extracted" / "GT"
GT_DOCUMENT = REPO / "_data" / "v015" / "derived" / "GT_DOCUMENT.json"
LINKED_FIGURES = REPO / "benchmark" / "datasets" / "v015" / "LINKED_FIGURES.json"

# The task named six papers; one of them (acs.orglett.3c01427) is not in the 19-PDF archive.
# It is recorded explicitly and acs.orglett.3c01437 is measured as the documented substitute.
REQUIRED_PAPERS = (
    "acs.joc.2c00176",
    "acs.joc.3c01355",
    "acs.orglett.2c03765",
    "acs.joc.3c00999",
    "acs.joc.3c00062",
)
REQUESTED_MISSING = ("acs.orglett.3c01427",)
SUBSTITUTE_PAPER = "acs.orglett.3c01437"

ADDUCT_OFFSETS = {
    "M": 0.0,
    "M+H": 1.007276,
    "M+Na": 22.989218,
    "M+K": 38.963158,
    "M+NH4": 18.033823,
}
_FORMULA_CACHE: dict[str, tuple[set[str], set[str]]] = {}
_WORD = re.compile(r"[A-Za-z0-9]")


# ---------------------------------------------------------------------------
# Reference loading
# ---------------------------------------------------------------------------
def load_gt() -> tuple[dict[str, list], dict[str, Any], dict[str, dict]]:
    document_gt = read_json(GT_DOCUMENT)["papers"]
    figure_gt: dict[str, Any] = {}
    for subset in ("openchemie", "research", "review"):
        entries = read_json(GT_DIR / "GT_{}.json".format(subset))
        for entry in entries:
            figure_gt[entry["file_name"]] = entry
    linked = read_json(LINKED_FIGURES)["figures"]
    return document_gt, figure_gt, linked


def figure_label_map(
    paper: str, figure_gt: dict[str, Any], linked: dict[str, dict]
) -> dict[tuple[str, str], dict[str, Any]]:
    """Map a normalized reaction signature to the printed labels from a linked figure."""
    from benchmark.v015 import chemeagle_compat as ce  # noqa: PLC0415 - local import keeps startup light

    mapping: dict[tuple[str, str], dict[str, Any]] = {}
    for name, info in sorted(linked.items()):
        if info.get("paper") != paper:
            continue
        for reaction in (figure_gt.get(name) or {}).get("reactions") or []:
            reactants = [
                item.get("smiles") for item in reaction.get("reactants") or [] if item.get("smiles")
            ]
            products = [
                item.get("smiles") for item in reaction.get("products") or [] if item.get("smiles")
            ]
            if not reactants or not products:
                continue
            signature = ce.normalize_reaction_smiles(
                ".".join(reactants) + ">>" + ".".join(products)
            )
            if not signature:
                continue
            entry = mapping.setdefault(
                tuple(signature), {"productLabels": set(), "reactantLabels": set(), "figures": set()}
            )
            for item in reaction.get("products") or []:
                if item.get("label"):
                    entry["productLabels"].add(str(item["label"]))
            for item in reaction.get("reactants") or []:
                if item.get("label"):
                    entry["reactantLabels"].add(str(item["label"]))
            entry["figures"].add(name)
    return mapping


# ---------------------------------------------------------------------------
# Mechanical anchors derived from reaction SMILES
# ---------------------------------------------------------------------------
def smiles_tokens(smiles_side: str) -> tuple[set[str], set[str]]:
    """Molecular formulas and 4-decimal adduct masses for one reaction side."""
    cached = _FORMULA_CACHE.get(smiles_side)
    if cached is not None:
        return cached
    formulas: set[str] = set()
    masses: set[str] = set()
    for part in smiles_side.split("."):
        part = part.strip()
        if not part:
            continue
        try:
            mol = Chem.MolFromSmiles(part)
        except Exception:  # noqa: BLE001
            mol = None
        if mol is None:
            continue
        try:
            formula = rdMolDescriptors.CalcMolFormula(mol)
            if len(formula) >= 4:
                formulas.add(formula)
        except Exception:  # noqa: BLE001 - RDKit can refuse exotic valence
            pass
        try:
            exact = Descriptors.ExactMolWt(mol)
            for offset in ADDUCT_OFFSETS.values():
                masses.add("{:.4f}".format(exact + offset))
        except Exception:  # noqa: BLE001
            pass
    result = (formulas, masses)
    _FORMULA_CACHE[smiles_side] = result
    return result


def _boundary_pattern(token: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9])" + re.escape(token) + r"(?![A-Za-z0-9])")


def find_token_hits(page_texts: dict[int, str], token: str, token_kind: str) -> list[tuple[int, int]]:
    """(page, character offset) for a token; formulas/labels are boundary matched, masses substring."""
    hits: list[tuple[int, int]] = []
    if token_kind in ("formula", "label"):
        pattern = _boundary_pattern(token)
        for page, text in page_texts.items():
            match = pattern.search(text)
            if match:
                hits.append((page, match.start()))
    else:
        for page, text in page_texts.items():
            position = text.find(token)
            if position >= 0:
                hits.append((page, position))
    return hits


# ---------------------------------------------------------------------------
# Per-paper evaluation
# ---------------------------------------------------------------------------
def _page_texts(index: dict[str, Any]) -> dict[int, str]:
    return {int(page["page"]): page["text"] for page in index.get("pages") or []}


def _pages_with_sources(index: dict[str, Any]) -> set[int]:
    pages: set[int] = set()
    for collection in ("figures", "tables"):
        for entry in index.get(collection) or []:
            pages.add(int(entry.get("page") or 0))
    for entry in index.get("procedures") or []:
        pages.add(int(entry.get("page") or 0))
    return pages


def _label_occurrences(index: dict[str, Any]) -> dict[int, list[tuple[int, str]]]:
    occurrences: dict[int, list[tuple[int, str]]] = {}
    for compound in index.get("compounds") or []:
        label = str(compound.get("label"))
        for occurrence in compound.get("occurrences") or []:
            occurrences.setdefault(int(occurrence.get("page")), []).append(
                (int(occurrence.get("charStart")), label)
            )
    for page in occurrences:
        occurrences[page].sort()
    return occurrences


def _procedure_slices(index: dict[str, Any]) -> dict[int, list[dict[str, Any]]]:
    """Per page: the character ranges and product labels of indexed procedure paragraphs."""
    slices: dict[int, list[dict[str, Any]]] = {}
    for procedure in index.get("procedures") or []:
        page = int(procedure.get("page") or 0)
        start = int(procedure.get("charStart") or 0)
        end = int(procedure.get("charEnd") or start)
        slices.setdefault(page, []).append(
            {
                "start": start,
                "end": end,
                "productLabel": procedure.get("productLabel"),
            }
        )
    for page in slices:
        slices[page].sort(key=lambda entry: entry["start"])
    return slices


def _nearest_label(
    occurrences: dict[int, list[tuple[int, str]]], page: int, position: int, window: int = 400
) -> str | None:
    best: tuple[int, str] | None = None
    for start, label in occurrences.get(page, []):
        distance = abs(start - position)
        if distance <= window and (best is None or distance < best[0]):
            best = (distance, label)
    return best[1] if best else None


def _procedure_label(
    occurrence_map: dict[int, list[tuple[int, str]]],
    slices: dict[int, list[dict[str, Any]]],
    page: int,
    position: int,
) -> str | None:
    """Label of the procedure paragraph that contains an anchor position (if any)."""
    for entry in slices.get(page, []):
        if entry["start"] - 80 <= position <= entry["end"] + 80:
            if entry.get("productLabel"):
                return str(entry["productLabel"])
            inside = [
                (abs(start - position), label)
                for start, label in occurrence_map.get(page, [])
                if entry["start"] - 40 <= start <= entry["end"] + 40
            ]
            if inside:
                return min(inside)[1]
    return None


def evaluate_reactions(
    paper: str,
    index: dict[str, Any],
    document_gt: dict[str, list],
    label_map: dict[tuple[str, str], dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    rows = list(document_gt.get(paper) or [])
    page_texts = _page_texts(index)
    source_pages = _pages_with_sources(index)
    occurrences = _label_occurrences(index)
    procedure_slices = _procedure_slices(index)
    index_labels = {str(compound.get("label")) for compound in index.get("compounds") or []}

    anchor_kinds = {"formula": 0, "mass": 0, "label": 0}
    page_mentions = 0
    findable = 0
    figure_label_resolved = 0
    proximity_resolved = 0
    unresolved = 0
    per_reaction: list[dict[str, Any]] = []
    for row in rows:
        reaction_smiles = str(row.get("reactionSmiles") or "")
        if ">>" not in reaction_smiles:
            continue
        left, _, right = reaction_smiles.partition(">>")
        product_formulas, product_masses = smiles_tokens(right)
        reactant_formulas, reactant_masses = smiles_tokens(left)
        signature = tuple(row.get("signature") or [])
        labels = label_map.get(signature, {}) if signature else {}
        product_labels = sorted(labels.get("productLabels") or [])
        reactant_labels = sorted(labels.get("reactantLabels") or [])

        hit_pages: set[int] = set()
        matched_kinds: set[str] = set()
        proximity_sources: list[tuple[int, int]] = []
        for kind, tokens in (
            ("formula", product_formulas | reactant_formulas),
            ("mass", product_masses | reactant_masses),
            ("label", set(product_labels) | set(reactant_labels)),
        ):
            for token in sorted(tokens):
                for page, position in find_token_hits(page_texts, token, kind):
                    hit_pages.add(page)
                    matched_kinds.add(kind)
                    if kind in ("formula", "mass"):
                        proximity_sources.append((page, position))
        mentioned = bool(hit_pages)
        found = mentioned and bool(hit_pages & source_pages)
        if mentioned:
            page_mentions += 1
        if found:
            findable += 1
        for kind in matched_kinds:
            anchor_kinds[kind] += 1

        # ---- compound-label coverage for the product structure -------------------------
        resolved_label: str | None = next(
            (label for label in product_labels if label in index_labels), None
        )
        resolved_via = "figure_gt_label" if resolved_label else None
        if resolved_label is None:
            for page, position in proximity_sources:
                label = _procedure_label(occurrences, procedure_slices, page, position)
                if label is None:
                    label = _nearest_label(occurrences, page, position)
                if label:
                    resolved_label, resolved_via = label, "text_proximity"
                    break
        if resolved_label is not None and resolved_via == "figure_gt_label":
            figure_label_resolved += 1
        elif resolved_label is not None:
            proximity_resolved += 1
        else:
            unresolved += 1
        per_reaction.append(
            {
                "reactionSmiles": reaction_smiles,
                "anchorKinds": sorted(matched_kinds),
                "mentionedPages": sorted(hit_pages),
                "findable": found,
                "resolvedLabel": resolved_label,
                "resolvedVia": resolved_via,
            }
        )

    reactions = len(per_reaction)
    retrieval = {
        "reactions": reactions,
        "pageMentionsAnchor": page_mentions,
        "pageMentionsAnchorRate": round(page_mentions / reactions, 4) if reactions else 0.0,
        "findable": findable,
        "findableSourceRate": round(findable / reactions, 4) if reactions else 0.0,
        "byAnchorKind": {
            kind: {
                "reactionsWithAnchor": count,
                "rate": round(count / reactions, 4) if reactions else 0.0,
            }
            for kind, count in anchor_kinds.items()
        },
        "pagesWithSources": sorted(source_pages),
        "figureGtSignatureMatches": sum(
            1 for row in rows if tuple(row.get("signature") or []) in label_map
        ),
        "figureGtLabelRows": sum(
            1 for row in rows if label_map.get(tuple(row.get("signature") or []))
        ),
    }
    coverage = {
        "reactions": reactions,
        "resolved": figure_label_resolved + proximity_resolved,
        "resolvedViaFigureGtLabel": figure_label_resolved,
        "resolvedViaTextProximity": proximity_resolved,
        "unresolved": unresolved,
        "resolvableCompoundLabelRate": round(
            (figure_label_resolved + proximity_resolved) / reactions, 4
        )
        if reactions
        else 0.0,
    }
    return retrieval, coverage


def evaluate_token_cost(index_path: str, index: dict[str, Any]) -> dict[str, Any]:
    """How many characters an agent must read through `lookup` vs the whole paper."""
    queries: list[dict[str, Any]] = []
    compounds = sorted(
        index.get("compounds") or [],
        key=lambda entry: (int(entry.get("firstPage") or 0), str(entry.get("label"))),
    )[:40]
    for compound in compounds:
        label = str(compound.get("label"))
        response = docindex.lookup(index_path, label=label)
        queries.append(
            {
                "query": "label:{}".format(label),
                "responseChars": len(json.dumps(response, ensure_ascii=False)),
                "snippetChars": int(response.get("snippetCharsReturned") or 0),
                "hits": int(response.get("hitCount") or 0),
            }
        )
    figures = sorted(
        index.get("figures") or [], key=lambda entry: (int(entry.get("page") or 0), str(entry.get("id")))
    )[:20]
    for figure in figures:
        response = docindex.lookup(index_path, scheme=str(figure.get("label")))
        queries.append(
            {
                "query": "scheme:{}".format(figure.get("label")),
                "responseChars": len(json.dumps(response, ensure_ascii=False)),
                "snippetChars": int(response.get("snippetCharsReturned") or 0),
                "hits": int(response.get("hitCount") or 0),
            }
        )
    tables = sorted(
        index.get("tables") or [], key=lambda entry: (int(entry.get("page") or 0), str(entry.get("id")))
    )[:20]
    for table in tables:
        response = docindex.lookup(index_path, scheme=str(table.get("label")))
        queries.append(
            {
                "query": "table:{}".format(table.get("label")),
                "responseChars": len(json.dumps(response, ensure_ascii=False)),
                "snippetChars": int(response.get("snippetCharsReturned") or 0),
                "hits": int(response.get("hitCount") or 0),
            }
        )
    yields: list[str] = []
    for procedure in index.get("procedures") or []:
        for value in procedure.get("yields") or []:
            if value not in yields:
                yields.append(value)
        if len(yields) >= 5:
            break
    for value in yields[:5]:
        response = docindex.lookup(index_path, text=value)
        queries.append(
            {
                "query": "text:{}".format(value),
                "responseChars": len(json.dumps(response, ensure_ascii=False)),
                "snippetChars": int(response.get("snippetCharsReturned") or 0),
                "hits": int(response.get("hitCount") or 0),
            }
        )
    full_text_chars = int((index.get("stats") or {}).get("textChars") or 0)
    index_bytes = int(index.get("stats", {}).get("indexBytes") or 0)
    response_values = [query["responseChars"] for query in queries]
    snippet_values = [query["snippetChars"] for query in queries]
    median_response = statistics.median(response_values) if response_values else 0
    return {
        "queries": len(queries),
        "medianResponseChars": median_response,
        "meanResponseChars": round(statistics.mean(response_values), 1) if response_values else 0,
        "medianSnippetChars": statistics.median(snippet_values) if snippet_values else 0,
        "fullTextChars": full_text_chars,
        "medianRatioToFullText": round(median_response / full_text_chars, 5)
        if full_text_chars
        else 0.0,
        "meanRatioToFullText": round(statistics.mean(response_values) / full_text_chars, 5)
        if response_values and full_text_chars
        else 0.0,
        "indexBytes": index_bytes,
        "indexToOneTextRatio": round(index_bytes / full_text_chars, 4) if full_text_chars else 0.0,
        "byKind": {
            kind: sorted(
                {
                    (query["snippetChars"], query["hits"])
                    for query in queries
                    if query["query"].startswith(kind + ":")
                }
            )
            for kind in ("label", "scheme", "table", "text")
        },
    }


def evaluate_paper(
    paper: str,
    pdf_path: pathlib.Path,
    document_gt: dict[str, list],
    figure_gt: dict[str, Any],
    linked: dict[str, dict],
    *,
    run_registry: bool,
    use_opsin: bool,
    cache_dir: str,
) -> dict[str, Any]:
    started = time.perf_counter()
    first = docindex.build(str(pdf_path), cache_dir=cache_dir, use_cache=True)
    first_seconds = time.perf_counter() - started
    second_started = time.perf_counter()
    second = docindex.build(str(pdf_path), cache_dir=cache_dir, use_cache=True)
    second_seconds = time.perf_counter() - second_started
    third_started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="chemex-index-eval-") as temp_dir:
        third_path = pathlib.Path(temp_dir) / "document_index.json"
        third = docindex.build(
            str(pdf_path),
            out=str(third_path),
            cache_dir=cache_dir,
            use_cache=False,
        )
        third_seconds = time.perf_counter() - third_started
        index_bytes = third_path.stat().st_size
        third_bytes = third_path.read_bytes()
    deterministic = first["indexSha256"] == second["indexSha256"] == third["indexSha256"]
    index_path = first["index"]
    index = docindex.load_index(index_path)
    index["stats"]["indexBytes"] = index_bytes

    paper_filename = pdf_path.name
    label_map = figure_label_map(paper_filename, figure_gt, linked)
    retrieval, coverage = evaluate_reactions(paper_filename, index, document_gt, label_map)
    token_cost = evaluate_token_cost(index_path, index)

    registry_summary: dict[str, Any] | None = None
    if run_registry:
        try:
            with tempfile.TemporaryDirectory(prefix="chemex-registry-eval-") as temp_dir:
                registry_build = registry._build_from_index(
                    {
                        "--index": index_path,
                        "--out": str(pathlib.Path(temp_dir) / "compound_registry.json"),
                        "--no-opsin": not use_opsin,
                    }
                )
            registry_summary = {
                "opsinAvailable": bool(registry_build["opsin"]["available"]),
                "opsinError": registry_build["opsin"].get("error"),
                "labels": registry_build["totals"]["labels"],
                "labelsWithNameCandidates": registry_build["totals"]["labelsWithNameCandidates"],
                "labelsWithResolvedStructure": registry_build["totals"][
                    "labelsWithResolvedStructure"
                ],
                "structureResolvedRate": round(
                    registry_build["totals"]["labelsWithResolvedStructure"]
                    / registry_build["totals"]["labelsWithNameCandidates"],
                    4,
                )
                if registry_build["totals"]["labelsWithNameCandidates"]
                else 0.0,
                "conflicts": registry_build["totals"]["conflicts"],
                "structureConflicts": registry_build["totals"]["structureConflicts"],
            }
        except Exception as exc:  # noqa: BLE001 - registry resolution must never kill the eval
            registry_summary = {"error": "{}: {}".format(type(exc).__name__, exc)}

    return {
        "paper": paper,
        "pdf": str(pdf_path),
        "pdfSha256": sha256_file(str(pdf_path)),
        "build": {
            "secondsFirstBuild": round(first_seconds, 3),
            "secondsCachedBuild": round(second_seconds, 3),
            "secondsRebuild": round(third_seconds, 3),
            "cacheHitOnSecondBuild": bool(second.get("fromCache")),
            "deterministic": deterministic,
            "indexSha256": first["indexSha256"],
            "indexBytes": index_bytes,
            "indexChars": len(third_bytes.decode("utf-8")),
            "engine": index.get("generator"),
            "warnings": index.get("warnings") or [],
        },
        "stats": dict(index.get("stats") or {}),
        "retrieval": retrieval,
        "compoundLabelCoverage": coverage,
        "tokenCost": token_cost,
        "registry": registry_summary,
        "notes": _row_notes(paper, index, retrieval, coverage),
    }


def _row_notes(
    paper: str,
    index: dict[str, Any],
    retrieval: dict[str, Any],
    coverage: dict[str, Any],
) -> list[str]:
    """Explain a low proxy score; an honest zero must state why it is zero."""
    notes: list[str] = []
    if paper in REQUESTED_MISSING:
        notes.append(
            "requested paper is absent from the 19-PDF archive; this row is not the requested paper"
        )
    if paper == SUBSTITUTE_PAPER:
        notes.append(
            "measured as the documented substitute for {} (which is not in the archive)".format(
                REQUESTED_MISSING[0]
            )
        )
    if retrieval["reactions"] and not retrieval["figureGtSignatureMatches"]:
        notes.append(
            "no ChemEAGLE figure annotation for this paper signature-matches its Reaxys rows "
            "(the linked figures may be generic/Markush schemes), so only formula and exact-mass "
            "anchors could be used"
        )
    if not (index.get("procedures") or []):
        notes.append(
            "no experimental procedure paragraphs were detected in the main PDF; experimental "
            "characterisation (formulas and HRMS masses) is probably in Supporting Information, "
            "which is not part of the 19-PDF archive, so the mechanical anchors are scarce"
        )
    if coverage["reactions"] and coverage["resolvableCompoundLabelRate"] == 0.0:
        notes.append(
            "no product structure could be tied to a printed compound label by the mechanical "
            "routes; this is a locator limitation, not evidence that the paper has no labels"
        )
    return notes


# ---------------------------------------------------------------------------
# Report
# ---------------------------------------------------------------------------
METHOD_NOTES = {
    "reaxysReference": (
        "The reaction reference is the V0.1.5 derived Reaxys-linked document reference "
        "(_data/v015/derived/GT_DOCUMENT.json, 2149 reactions over 19 papers). It is a "
        "third-party machine annotation, never called human gold."
    ),
    "retrievalProxy": (
        "findableSourceRate = share of reference reactions for which the index exposes at least "
        "one evidence source (scheme/figure/table/procedure) on a page whose text mechanically "
        "mentions a token derived from the reaction: a molecular formula, a 4-decimal exact-mass "
        "value with a common adduct, or a printed compound label carried over from the ChemEAGLE "
        "figure annotation via normalized reaction-signature matching. This is a locator proxy, "
        "not a correctness score: a missing token never proves the reaction is absent from the "
        "paper (main-text PDFs often print neither formula nor exact mass)."
    ),
    "compoundLabelCoverage": (
        "resolvableCompoundLabelRate = share of reference product structures whose printed "
        "compound label the index can resolve, either from a signature-matched figure annotation "
        "(then the label must occur in the index) or from text proximity: a formula/mass token "
        "found on a page with the nearest indexed compound label within 400 characters."
    ),
    "tokenCost": (
        "medianResponseChars = median serialized `lookup` response length over deterministic "
        "queries (up to 40 compound labels, 20 scheme/figure labels, 20 table labels, 5 yield "
        "text queries). Compare with fullTextChars = characters an agent reads when it loads the "
        "whole paper text. The ratio is the token-cost proxy."
    ),
    "determinism": (
        "Every paper is built three times inside a fresh per-run cache directory: a cold build, "
        "a cache-read build, and an independent --no-cache build into a temporary file. All three "
        "SHA-256 values must match; producedAt is a reproducible-build stamp, not wall-clock time, "
        "and the cache is keyed on the PDF sha256 plus the parser source digest."
    ),
    "registry": (
        "registry.py build resolves candidate printed names with the existing local OPSIN helper "
        "and reports how many labels obtain a structure. It is zero model calls; OPSIN runs "
        "locally from _data/v015/opsin/opsin-cli.jar."
    ),
}

LIMITATIONS = [
    "The Reaxys reference is incomplete and machine-derived; recall against it is a lower "
    "bound, not a quality judgement of any extraction.",
    "The retrieval metric only sees tokens that structure data can generate mechanically. "
    "Product names in free text, Markush scope tables and scheme drawings whose labels are "
    "rasterized are not captured by the proxy.",
    "Scheme/figure bounding boxes for vector graphics are an approximation: they are the union "
    "of vector shapes on the caption's preferred side and can cover adjacent graphics on a "
    "dense page. bboxSource records exactly which case applies; the caption block is always "
    "authoritative.",
    "Sections, compounds, procedures and R-group-table flags are deterministic text heuristics. "
    "They are pointers to re-read, not extraction results; a procedure paragraph is not a "
    "verified reaction instance.",
    "Compound numbers are not globally unique: one printed label can legitimately appear in "
    "several schemes or tables. registry conflict reports are candidates for re-reading.",
    "The index stores the extracted page text (plain text layer). Scanned/image-only pages and "
    "labels drawn as raster images are not recoverable without OCR, which this component "
    "deliberately does not perform.",
    "One requested paper (acs.orglett.3c01427) does not exist in the 19-PDF archive; "
    "acs.orglett.3c01437 is measured as the explicit substitute and the substitution is "
    "recorded per row.",
]


def _required_flag(paper: str) -> dict[str, Any]:
    if paper in REQUIRED_PAPERS:
        return {"required": True, "requestedAs": None}
    if paper == SUBSTITUTE_PAPER:
        return {"required": True, "requestedAs": REQUESTED_MISSING[0], "substitute": True}
    return {"required": False, "requestedAs": None}


def _totals(rows: list[dict[str, Any]], subset: list[dict[str, Any]]) -> dict[str, Any]:
    def mean(values: list[float]) -> float:
        return round(statistics.mean(values), 4) if values else 0.0

    def median(values: list[float]) -> float:
        return round(statistics.median(values), 4) if values else 0.0

    return {
        "papers": len(subset),
        "buildSecondsTotal": round(sum(row["build"]["secondsFirstBuild"] for row in subset), 2),
        "medianBuildSeconds": median([row["build"]["secondsFirstBuild"] for row in subset]),
        "medianCachedBuildSeconds": median(
            [row["build"]["secondsCachedBuild"] for row in subset]
        ),
        "cacheHitsOnSecondBuild": sum(
            1 for row in subset if row["build"]["cacheHitOnSecondBuild"]
        ),
        "deterministicPapers": sum(1 for row in subset if row["build"]["deterministic"]),
        "indexBytesTotal": sum(row["build"]["indexBytes"] for row in subset),
        "medianIndexBytes": int(statistics.median([row["build"]["indexBytes"] for row in subset]))
        if subset
        else 0,
        "reactions": sum(row["retrieval"]["reactions"] for row in subset),
        "findableSourceRate": round(
            sum(row["retrieval"]["findable"] for row in subset)
            / max(1, sum(row["retrieval"]["reactions"] for row in subset)),
            4,
        ),
        "pageMentionsAnchorRate": round(
            sum(row["retrieval"]["pageMentionsAnchor"] for row in subset)
            / max(1, sum(row["retrieval"]["reactions"] for row in subset)),
            4,
        ),
        "compoundLabelCoverageRate": round(
            sum(row["compoundLabelCoverage"]["resolved"] for row in subset)
            / max(1, sum(row["compoundLabelCoverage"]["reactions"] for row in subset)),
            4,
        ),
        "medianLookupResponseChars": median(
            [row["tokenCost"]["medianResponseChars"] for row in subset]
        ),
        "medianLookupToFullTextRatio": median(
            [row["tokenCost"]["medianRatioToFullText"] for row in subset]
        ),
        "medianFullTextChars": median([row["tokenCost"]["fullTextChars"] for row in subset]),
        "structureResolvedRate": mean(
            [
                row["registry"]["structureResolvedRate"]
                for row in subset
                if row.get("registry") and "structureResolvedRate" in row["registry"]
            ]
        ),
        "allPapersFindableSourceRate": round(
            sum(row["retrieval"]["findable"] for row in rows)
            / max(1, sum(row["retrieval"]["reactions"] for row in rows)),
            4,
        ),
        "allPapersCompoundLabelCoverageRate": round(
            sum(row["compoundLabelCoverage"]["resolved"] for row in rows)
            / max(1, sum(row["compoundLabelCoverage"]["reactions"] for row in rows)),
            4,
        ),
        "allPapersMedianLookupToFullTextRatio": median(
            [row["tokenCost"]["medianRatioToFullText"] for row in rows]
        ),
    }


def build_report(paper_filter: list[str] | None, run_registry: bool, use_opsin: bool) -> dict[str, Any]:
    ensure_dirs()
    document_gt, figure_gt, linked = load_gt()
    available = sorted(path.stem for path in PDF_DIR.glob("*.pdf"))
    if paper_filter:
        requested = [name for name in paper_filter if name in available]
        missing = [name for name in paper_filter if name not in available]
        if missing:
            print("skipping papers without a PDF: {}".format(", ".join(missing)))
    else:
        requested = available
    rows: list[dict[str, Any]] = []
    # A per-run cache directory: the evaluation measures cold-build time and a real cache hit,
    # without ever reusing an index produced by an older version of the parser.  The environment
    # variable also redirects the shared Agent C cache module, otherwise a previous run's entries
    # would turn the "cold" build into a hit.
    cache_dir = tempfile.mkdtemp(prefix="chemex-docindex-eval-cache-")
    previous_cache_root = os.environ.get("CHEMDATA_CACHE")
    os.environ["CHEMDATA_CACHE"] = cache_dir
    try:
        for paper in requested:
            pdf_path = PDF_DIR / "{}.pdf".format(paper)
            print("evaluating {} ...".format(paper), flush=True)
            row = evaluate_paper(
                paper,
                pdf_path,
                document_gt,
                figure_gt,
                linked,
                run_registry=run_registry,
                use_opsin=use_opsin,
                cache_dir=cache_dir,
            )
            row.update(_required_flag(paper))
            rows.append(row)
    finally:
        if previous_cache_root is None:
            os.environ.pop("CHEMDATA_CACHE", None)
        else:
            os.environ["CHEMDATA_CACHE"] = previous_cache_root
        import shutil

        shutil.rmtree(cache_dir, ignore_errors=True)
    required_rows = [row for row in rows if row["required"]]
    report = {
        "schema": REPORT_SCHEMA,
        "generatedAt": utc_now(),
        "environment": {
            "python": sys.version.split()[0],
            "engines": docindex.engine_status(),
            "indexParser": {
                "name": docindex.PARSER_NAME,
                "version": docindex.PARSER_VERSION,
                "schema": docindex.INDEX_SCHEMA,
            },
            "registrySchema": registry.COMPOUND_REGISTRY_SCHEMA,
            "opsinEnabled": use_opsin,
        },
        "requestedPapers": {
            "namedInTask": list(REQUIRED_PAPERS) + list(REQUESTED_MISSING),
            "existingInArchive": available,
            "missingFromArchive": [
                name for name in REQUESTED_MISSING if name not in available
            ],
            "substitute": {
                "requested": REQUESTED_MISSING[0],
                "measuredInstead": SUBSTITUTE_PAPER,
                "reason": "the requested PDF is not one of the 19 archived PDF_groundtruth files",
            },
        },
        "method": METHOD_NOTES,
        "papers": rows,
        "totals": {
            "requiredNamedSubset": _totals(
                rows, [row for row in required_rows if not row.get("substitute")]
            ),
            "requiredSubset": _totals(rows, required_rows),
            "allEvaluated": _totals(rows, rows),
        },
        "limitations": LIMITATIONS,
        "reproduce": "python -X utf8 -m benchmark.v016.index_eval",
    }
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Evaluate the V0.1.6 deterministic document index")
    parser.add_argument(
        "--papers",
        nargs="*",
        default=None,
        help="paper slugs to evaluate (default: every PDF in the archive)",
    )
    parser.add_argument("--no-registry", action="store_true", help="skip OPSIN structure resolution")
    parser.add_argument("--no-opsin", action="store_true", help="run registry build without OPSIN")
    parser.add_argument("--out", default=str(REPORT_PATH), help="report path")
    args = parser.parse_args(argv)
    started = time.perf_counter()
    report = build_report(args.papers, not args.no_registry, not args.no_opsin)
    report["runtimeSeconds"] = round(time.perf_counter() - started, 2)
    path = pathlib.Path(args.out)
    write_json(path, report)
    print("")
    print(
        "{:<28} {:>6} {:>7} {:>6} {:>7} {:>6} {:>7} {:>8}".format(
            "paper", "pages", "build_s", "KB", "schemes", "tables", "find%", "label%"
        )
    )
    for row in report["papers"]:
        stats = row["stats"]
        print(
            "{:<28} {:>6} {:>7} {:>6} {:>7} {:>6} {:>7} {:>8}".format(
                row["paper"],
                stats.get("pages", 0),
                row["build"]["secondsFirstBuild"],
                row["build"]["indexBytes"] // 1024,
                int(stats.get("schemes", 0)) + int(stats.get("figures", 0)),
                stats.get("tables", 0),
                round(100 * row["retrieval"]["findableSourceRate"], 1),
                round(100 * row["compoundLabelCoverage"]["resolvableCompoundLabelRate"], 1),
            )
        )
    totals = report["totals"]
    print("")
    print("required subset:", json.dumps(totals["requiredSubset"], indent=1))
    print("wrote", path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
