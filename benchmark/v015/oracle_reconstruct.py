"""Deterministic reconstruction Oracle for the V0.1.5 tool chain.

This script does NOT call a model.  It measures what the deterministic expansion tool can do when
it is given a gold Markush template, factorised exactly as the V0.1.5 brief requests:

* **A0 (tool mechanics, per side)** — for each annotated reaction, reverse-assign the substituents
  of each side from the annotated concrete structures of *the same side*, expand the template side,
  and require the assembled multiset to equal the concrete multiset.  On success the only thing
  that can be wrong is the expansion tool, so this is the deterministic tool ceiling.
* **A1 (label transfer)** — derive the substituents from the reactant side only and use them to
  assemble the product side.  This tests whether the annotation's labels transfer across the
  arrow; failures here are *labelling* failures, which the agent must resolve from the figure.
* **A2 (end-to-end reference)** — derive from both sides (reactant preferred) and compare the whole
  assembled reaction; this is the number comparable with the reconstruction benchmark tasks.

Stratification by template ambiguity (``single`` / ``labeled_multi`` / ``ambiguous_multi`` /
``fixed``) makes it explicit where a deterministic tool cannot be expected to succeed: two dummies
sharing one label cannot be told apart without looking at the figure.

Usage::

    python -X utf8 -m benchmark.v015.oracle_reconstruct
"""
from __future__ import annotations

import sys
from collections import Counter, defaultdict
from pathlib import Path

from benchmark.v015.common import REPO, read_json, structure_key, utc_now, write_json

SKILL_SCRIPTS = REPO / "skills" / "chemdata" / "scripts"
if str(SKILL_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SKILL_SCRIPTS))

import rgroup  # noqa: E402

from benchmark.v015.score_recon import _normalise_h, assemble  # noqa: E402


def _mol_smiles(items) -> list[str]:
    out = []
    for item in items or []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict) and isinstance(item.get("smiles"), str):
            out.append(item["smiles"])
    return out


def _dummy_count(smiles: str) -> int:
    try:
        return rgroup.detect_dummies(smiles).get("dummyCount") or 0
    except Exception:  # noqa: BLE001
        return 0


def _side_key(smiles_list: list[str]) -> tuple[str, ...]:
    return tuple(sorted(key for key in (structure_key(smiles) for smiles in smiles_list) if key))


def _expand_side(template_side: list[str], groups: dict[str, str]) -> list[str]:
    """Expand one side of a template with the deterministic tool (no model, no heuristics)."""
    out = []
    for smiles in template_side:
        if not smiles:
            continue
        if _dummy_count(smiles) == 0:
            out.append(_normalise_h(smiles) or smiles)
            continue
        labels = rgroup.detect_dummies(smiles).get("labels") or []
        mapping = {}
        for label in labels:
            key = str(label)
            value = groups.get(key)
            if value is None and key.lower().startswith("r"):
                value = groups.get(key[1:])
            if value is not None:
                mapping[key] = value
        missing = [str(label) for label in labels if str(label) not in mapping]
        if missing:
            raise ValueError(f"missing substituent for labels {missing} in {smiles}")
        result = rgroup.expand(smiles, mapping)
        produced = result.get("products") or result.get("molecules") or []
        if not produced:
            raise ValueError(f"expansion produced nothing for {smiles}")
        out.append(_normalise_h(produced[0].get("canonicalSmiles")) or "")
    return [value for value in out if value]


def derive_from(template_side: list[str], concrete_side: list[str]) -> tuple[dict[str, str], list[str]]:
    """Reverse-assign substituents by matching each Markush template molecule to a concrete one."""
    groups: dict[str, str] = {}
    notices: list[str] = []
    used: set[int] = set()
    for template_smiles in template_side:
        if _dummy_count(template_smiles) == 0:
            continue
        matched = False
        for index, concrete in enumerate(concrete_side):
            if index in used or not concrete:
                continue
            try:
                result = rgroup.reverse_rgroup(concrete, template_smiles)
            except Exception:  # noqa: BLE001 - candidate mismatch is expected
                continue
            for entry in result.get("rgroups") or []:
                label = str(entry.get("label"))
                value = entry.get("substituentSmiles") or entry.get("groupSmiles")
                if value:
                    groups[label] = value
                elif entry.get("isHydrogen"):
                    groups[label] = "[H]"
            used.add(index)
            matched = True
            break
        if not matched:
            notices.append(f"no concrete molecule matched template {template_smiles!r}")
    return groups, notices


def template_stratum(template: dict) -> str:
    molecules = _mol_smiles(template.get("reactants")) + _mol_smiles(template.get("products"))
    counts = []
    labels: list[str] = []
    duplicate_labels = False
    for smiles in molecules:
        try:
            info = rgroup.detect_dummies(smiles)
        except Exception:  # noqa: BLE001
            continue
        counts.append(int(info.get("dummyCount") or 0))
        current = [str(label) for label in (info.get("labels") or [])]
        if len(current) != len(set(current)):
            duplicate_labels = True
        labels.extend(current)
    if not any(counts):
        return "fixed"
    if max(counts) <= 1:
        return "single"
    if len(set(labels)) == len(labels) and not duplicate_labels:
        return "labeled_multi"
    return "ambiguous_multi"


def _rate(counter: Counter, numerator: str, denominator: str = "attempted"):
    total = counter[denominator]
    return counter[numerator] / total if total else None


def main() -> int:
    gt = read_json(REPO / "_data" / "v015" / "derived" / "GT_RECON.json")["figures"]
    per_figure = {}
    failures = []
    totals = Counter()
    strata: dict[str, Counter] = defaultdict(Counter)
    for figure, entry in sorted(gt.items()):
        template = entry["reactionTemplate"]
        template_reactants = _mol_smiles(template.get("reactants"))
        template_products = _mol_smiles(template.get("products"))
        stratum = template_stratum(template)
        counts = Counter()
        for label, reaction in entry["detailedReactions"].items():
            gold_reactants = _mol_smiles(reaction.get("reactants"))
            gold_products = _mol_smiles(reaction.get("products"))
            totals["examples"] += 1
            counts["examples"] += 1
            strata[stratum]["examples"] += 1
            if any(_dummy_count(smiles) for smiles in gold_reactants + gold_products):
                totals["goldUnresolved"] += 1
                strata[stratum]["goldUnresolved"] += 1
                continue

            # ---- A0: per-side mechanics -------------------------------------------------
            side_ok = {}
            for side, template_side, gold_side in (
                ("reactants", template_reactants, gold_reactants),
                ("products", template_products, gold_products),
            ):
                groups, notices = derive_from(template_side, gold_side)
                try:
                    expanded = _expand_side(template_side, groups)
                except Exception:  # noqa: BLE001
                    expanded = []
                ok = bool(expanded) and _side_key(expanded) == _side_key(gold_side)
                side_ok[side] = ok
                totals[f"a0_{side}_ok"] += int(ok)
                strata[stratum][f"a0_{side}_ok"] += int(ok)
                if not ok and len(failures) < 200:
                    failures.append(
                        {
                            "figure": figure,
                            "example": label,
                            "reason": f"a0 {side} mismatch",
                            "groups": groups,
                            "assembled": expanded,
                            "gold": gold_side,
                        }
                    )
            totals["a0_attempted"] += 1
            strata[stratum]["a0_attempted"] += 1
            if side_ok["reactants"] and side_ok["products"]:
                totals["a0_full_ok"] += 1
                strata[stratum]["a0_full_ok"] += 1

            # ---- A1: reactant-derived label transfer to the product side ----------------
            reactant_groups, _ = derive_from(template_reactants, gold_reactants)
            try:
                transferred = _expand_side(template_products, reactant_groups)
            except Exception:  # noqa: BLE001
                transferred = []
            transfer_ok = bool(transferred) and _side_key(transferred) == _side_key(gold_products)
            totals["a1_attempted"] += 1
            totals["a1_product_ok"] += int(transfer_ok)
            strata[stratum]["a1_attempted"] += 1
            strata[stratum]["a1_product_ok"] += int(transfer_ok)

            # ---- A2: end-to-end reference (both sides, reactant preferred) --------------
            product_groups, _ = derive_from(template_products, gold_products)
            merged = dict(product_groups)
            merged.update(reactant_groups)
            assembled = assemble(template, merged)
            totals["a2_attempted"] += 1
            strata[stratum]["a2_attempted"] += 1
            if assembled["valid"]:
                product_ok = _side_key(assembled["products"]) == _side_key(gold_products)
                reactant_ok = _side_key(assembled["reactants"]) == _side_key(gold_reactants)
                totals["a2_product_ok"] += int(product_ok)
                totals["a2_full_ok"] += int(product_ok and reactant_ok)
                strata[stratum]["a2_product_ok"] += int(product_ok)
                strata[stratum]["a2_full_ok"] += int(product_ok and reactant_ok)
            else:
                totals["a2_assembly_invalid"] += 1
                strata[stratum]["a2_assembly_invalid"] += 1
        per_figure[figure] = {"stratum": stratum, **dict(counts)}

    strata_report = {}
    for name, block in sorted(strata.items()):
        strata_report[name] = {
            **dict(block),
            "a0FullExact": _rate(block, "a0_full_ok", "a0_attempted"),
            "a0ReactantExact": _rate(block, "a0_reactants_ok", "a0_attempted"),
            "a0ProductExact": _rate(block, "a0_products_ok", "a0_attempted"),
            "a1ProductExact": _rate(block, "a1_product_ok", "a1_attempted"),
            "a2ProductExact": _rate(block, "a2_product_ok", "a2_attempted"),
        }
    report = {
        "schema": "chemex.v015.reconstruction-oracle/1",
        "generatedAt": utc_now(),
        "method": (
            "gold template + substituents reverse-assigned from the annotated structures, expanded "
            "by skills/chemdata/scripts/rgroup.py; no model involved"
        ),
        "metricDefinitions": {
            "A0": "per-side tool mechanics: derive substituents from the same side, expand, compare; the pure tool ceiling",
            "A1": "label transfer: reactant-derived substituents assembled onto the product template",
            "A2": "end-to-end reference: both sides derived (reactant preferred), whole reaction compared",
        },
        "stratumNotes": {
            "single": "every template molecule has at most one dummy",
            "labeled_multi": "several dummies with distinct labels",
            "ambiguous_multi": "two or more dummies share a label; the deterministic tool cannot disambiguate them and the gold annotation is itself partly unresolved",
            "fixed": "no dummy; only a structure copy is required",
        },
        "totals": dict(totals),
        "rates": {
            "a0FullExact": _rate(totals, "a0_full_ok", "a0_attempted"),
            "a0ReactantExact": _rate(totals, "a0_reactants_ok", "a0_attempted"),
            "a0ProductExact": _rate(totals, "a0_products_ok", "a0_attempted"),
            "a1ProductExact": _rate(totals, "a1_product_ok", "a1_attempted"),
            "a2ProductExact": _rate(totals, "a2_product_ok", "a2_attempted"),
            "a2FullReactionExact": _rate(totals, "a2_full_ok", "a2_attempted"),
            "a2AssemblyInvalidRate": _rate(totals, "a2_assembly_invalid", "a2_attempted"),
        },
        "strata": strata_report,
        "perFigure": per_figure,
        "failures": failures,
        "failureCount": len(failures),
    }
    out = REPO / "benchmark" / "reports" / "v015" / "RECONSTRUCTION_ORACLE.json"
    write_json(out, report)
    rates = report["rates"]
    print(
        f"examples={totals['examples']} a0FullExact={rates['a0FullExact']} "
        f"a1ProductExact={rates['a1ProductExact']} a2FullExact={rates['a2FullReactionExact']} "
        f"a2Invalid={rates['a2AssemblyInvalidRate']} failures={len(failures)}"
    )
    for name, block in sorted(strata_report.items()):
        print(f"  {name:16s} n={block['examples']:4d} a0Full={block['a0FullExact']} "
              f"a1Product={block['a1ProductExact']} a2Product={block['a2ProductExact']}")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
