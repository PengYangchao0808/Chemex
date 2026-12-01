"""ReviewPackage / gold-seed -> the flat *field record* used by the field-level scorers.

One normalised record per experiment (never per product row): multiple product yields stay a list so
multi-product entries (workbook rows 4/5 and row 31) are scored without dropping data.

Record shape::

    {
      "key": "p05:10", "paperId": "p05", "entry": "10", "entrySort": [...],
      "experimentId": "exp_10", "status": "machine"|"human_confirmed"|"candidate_gold"|...,
      "conditions": {"temperature": M|None, "time": M|None,
                     "solvent": ["..."], "concentration": M|None},
      "yields": [{"raw","value","operator","unit","scope","basis","qualifier"}],
      "failedOrExcluded": bool,
      "evidence": {"refs": [...], "resolvableRefs": int, "unresolvableRefs": int,
                   "anchoredFields": {"temperature": bool, ...}},
      "source": "review-package" | "gold-seed"
    }

``M`` = ``{"raw","value","operator","unit"}``.  Missing is ``None``; nothing is inferred.
"""

from __future__ import annotations

import re

from ..adapters.chemdata_to_official import _natural_key

CONDITION_FIELDS = ("temperature", "time", "solvent", "concentration")
KEY_FIELDS = CONDITION_FIELDS + ("yield",)

_FAILED_RAW = re.compile(r"^\s*(n\.r\.?|n\.d\.?|n\.p\.?|no reaction|failed|none)\s*$", re.IGNORECASE)
_FAILED_QUALIFIERS = {"not_reported", "not_determined", "missing"}


def _measure(measure) -> dict | None:
    if not isinstance(measure, dict):
        return None
    return {
        "raw": measure.get("raw"),
        "value": measure.get("value"),
        "operator": measure.get("operator"),
        "unit": measure.get("unit"),
        "range": measure.get("range"),
    }


def _solvent_names(conditions: dict) -> list[str]:
    names = []
    for entry in (conditions or {}).get("solvent") or []:
        name = (entry or {}).get("name")
        if isinstance(name, str) and name.strip():
            names.append(name.strip())
    return names


def _anchor_resolvable(anchor) -> bool:
    """A locator resolves when it carries a page or a structured source locator (seed-row anchor)."""
    if not isinstance(anchor, dict):
        return False
    page = anchor.get("page")
    if isinstance(page, int) and page >= 1:
        return True
    for field in ("sourcePath", "entry", "sheet", "cell"):
        value = anchor.get(field)
        if isinstance(value, str) and value.strip():
            return True
    if isinstance(anchor.get("row"), int) and anchor["row"] >= 1:
        return True
    return False


def _evidence(evidence_entries: list[dict], refs: list[str], fields: list[str]) -> dict:
    by_id = {e.get("evidenceId"): e for e in evidence_entries if isinstance(e, dict)}
    resolved = 0
    unresolvable = 0
    for ref in refs or []:
        entry = by_id.get(ref)
        if entry is not None and _anchor_resolvable(entry.get("anchor")):
            resolved += 1
        else:
            unresolvable += 1
    anchored = {field: resolved > 0 for field in fields}
    return {
        "refs": list(refs or []),
        "resolvableRefs": resolved,
        "unresolvableRefs": unresolvable,
        "anchoredFields": anchored,
    }


def _yield_from_package(outcome: dict) -> dict:
    block = (outcome or {}).get("yield") or {}
    measure = _measure(block.get("measure")) or {"raw": block.get("raw"), "value": None, "operator": None, "unit": None}
    scope = block.get("scope")
    operator = measure.get("operator")
    if operator == "not_reported":
        qualifier = "not_reported"
    elif scope in ("sequence", "global"):
        qualifier = f"{scope}_total"
    elif operator in ("<", ">"):
        qualifier = "upper_bound" if operator == "<" else "lower_bound"
    elif measure.get("value") is None:
        qualifier = "missing"
    else:
        qualifier = "numeric"
    return {
        "raw": block.get("raw") or measure.get("raw"),
        "value": measure.get("value"),
        "operator": operator,
        "unit": measure.get("unit"),
        "scope": scope,
        "basis": block.get("basis"),
        "qualifier": qualifier,
    }


def _yield_from_gold(product_row: dict) -> dict:
    block = (product_row or {}).get("yield") or {}
    qualifier = block.get("qualifier")
    if qualifier is None:
        if block.get("operator") == "not_reported" or block.get("value") is None:
            qualifier = "not_reported" if block.get("raw") else "missing"
        else:
            qualifier = "numeric"
    return {
        "raw": block.get("raw"),
        "value": block.get("value"),
        "operator": block.get("operator"),
        "unit": block.get("unit"),
        "scope": block.get("scope"),
        "basis": block.get("basis"),
        "qualifier": qualifier,
    }


def _is_failed(yields: list[dict], status: str, flags: list) -> bool:
    if isinstance(status, str) and status == "human_rejected":
        return True
    for flag in flags or []:
        text = flag if isinstance(flag, str) else str((flag or {}).get("code", ""))
        if any(token in text.upper() for token in ("NO_REACTION", "FAILED", "EXCLUDED")):
            return True
    if not yields:
        return True
    for y in yields:
        qualifier = (y.get("qualifier") or "").lower()
        if qualifier in _FAILED_QUALIFIERS:
            return True
        if y.get("value") is None and _FAILED_RAW.match(str(y.get("raw") or "")):
            return True
    return False


def reviewpackage_to_gold_records(package: dict) -> list[dict]:
    """Normalise a ReviewPackage into field records (prediction side, or a package used as gold)."""
    evidence_entries = package.get("evidence") or []
    outcomes: dict[str, list[dict]] = {}
    for outcome in package.get("outcomes") or []:
        outcomes.setdefault(outcome.get("experimentId"), []).append(outcome)
    records = []
    for experiment in package.get("experiments") or []:
        exp_id = experiment.get("experimentId")
        conditions = experiment.get("conditions") or {}
        exp_refs = experiment.get("evidenceRefs") or []
        desired = [o for o in outcomes.get(exp_id, []) if (o.get("role") or "desired") == "desired"]
        chosen = desired or outcomes.get(exp_id, [])
        yields = [_yield_from_package(o) for o in chosen]
        out_refs: list[str] = []
        for outcome in chosen:
            out_refs.extend(outcome.get("evidenceRefs") or [])
        records.append(
            {
                "key": f"{package.get('paperId')}:{experiment.get('entryLabel')}",
                "paperId": package.get("paperId"),
                "entry": experiment.get("entryLabel"),
                "entrySort": _natural_key(experiment.get("entryLabel")),
                "experimentId": exp_id,
                "status": experiment.get("status"),
                "conditions": {
                    "temperature": _measure(conditions.get("temperature")),
                    "time": _measure(conditions.get("time")),
                    "solvent": _solvent_names(conditions),
                    "concentration": _measure(conditions.get("concentration")),
                },
                "yields": yields,
                "failedOrExcluded": _is_failed(yields, experiment.get("status"), experiment.get("flags")),
                "evidence": {
                    "conditionEvidence": _evidence(evidence_entries, exp_refs, list(CONDITION_FIELDS)),
                    "yieldEvidence": _evidence(evidence_entries, out_refs, ["yield"]),
                },
                "source": "review-package",
            }
        )
    return sorted(records, key=lambda r: (r["paperId"] or "", r["entrySort"]))


def gold_seed_to_records(gold: dict, paper_id: str | None = None) -> list[dict]:
    """Normalise ``gold-seed.json`` experiments (candidate gold) into the same field-record shape."""
    records = []
    for experiment in gold.get("experiments") or []:
        if paper_id and experiment.get("paperId") != paper_id:
            continue
        conditions = experiment.get("conditions") or {}
        product_rows = experiment.get("productRows") or []
        yields = [_yield_from_gold(row) for row in product_rows]
        records.append(
            {
                "key": f"{experiment.get('paperId')}:{experiment.get('entryLabel')}",
                "paperId": experiment.get("paperId"),
                "entry": experiment.get("entryLabel"),
                "entrySort": _natural_key(experiment.get("entryLabel")),
                "experimentId": experiment.get("entryLabel"),
                "status": experiment.get("status") or gold.get("status"),
                "conditions": {
                    "temperature": _measure(conditions.get("temperature")),
                    "time": _measure(conditions.get("time")),
                    "solvent": _solvent_names(conditions),
                    "concentration": _measure(conditions.get("concentration")),
                },
                "yields": yields,
                "failedOrExcluded": _is_failed(yields, experiment.get("status"), experiment.get("flags")),
                "evidence": {
                    "conditionEvidence": _evidence([], [], list(CONDITION_FIELDS)),
                    "yieldEvidence": _evidence([], [], ["yield"]),
                },
                "source": "gold-seed",
            }
        )
    return sorted(records, key=lambda r: (r["paperId"] or "", r["entrySort"]))


def gold_seed_reaction_smiles(gold: dict, paper_id: str | None = None) -> list[str]:
    """Per-paper reference reaction SMILES derived from the gold substrate/product SMILES.

    This is the local stand-in for ChemRxn-Bench reference reactions (the gated set is unavailable).
    It is built with the same ``substrate>>product`` convention the adapter uses, so the pair is
    comparable; the limitation is that gold substrate is per experiment (no shared template object).
    """
    out = []
    for experiment in gold.get("experiments") or []:
        if paper_id and experiment.get("paperId") != paper_id:
            continue
        substrate = experiment.get("substrateSmiles")
        for row in experiment.get("productRows") or []:
            product = row.get("productSmiles")
            if substrate and product:
                out.append(f"{substrate}>>{product}")
    return out
