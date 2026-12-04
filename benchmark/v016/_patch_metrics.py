"""Patch 3: add connectivity-representable counters to the V0.1.6 audit."""
from __future__ import annotations

from pathlib import Path

PATH = Path(__file__).resolve().parent / "decompose.py"
text = PATH.read_text(encoding="utf-8")

old_keys = '                "timesConsistent", "assignments", "tier", "unmatchedPairs",'
new_keys = (
    '                "timesConsistent", "assignments", "tier", "unmatchedPairs",\n'
    '                "connectivityRepresentable",'
)
assert old_keys in text
text = text.replace(old_keys, new_keys, 1)

old_valid = '''                if block.get("structureValid"):
                    totals[split][f"{side}_representable"] += 1
                    totals["all"][f"{side}_representable"] += 1
                    strata[(split, stratum)][f"{side}_representable"] += 1
'''
new_valid = '''                if block.get("structureValid"):
                    totals[split][f"{side}_representable"] += 1
                    totals["all"][f"{side}_representable"] += 1
                    strata[(split, stratum)][f"{side}_representable"] += 1
                    totals[split][f"{side}_connectivity_representable"] += 1
                    totals["all"][f"{side}_connectivity_representable"] += 1
                    strata[(split, stratum)][f"{side}_connectivity_representable"] += 1
'''
assert old_valid in text
text = text.replace(old_valid, new_valid, 1)

old_else = '''                else:
                    reason = block.get("reason") or "unknown"
'''
new_else = '''                else:
                    if block.get("connectivityRepresentable"):
                        totals[split][f"{side}_connectivity_representable"] += 1
                        totals["all"][f"{side}_connectivity_representable"] += 1
                        strata[(split, stratum)][f"{side}_connectivity_representable"] += 1
                    reason = block.get("reason") or "unknown"
'''
assert old_else in text
text = text.replace(old_else, new_else, 1)

old_metric = '            "productsRepresentable": rate(counter, "products_representable", "examples"),\n'
new_metric = (
    '            "productsRepresentable": rate(counter, "products_representable", "examples"),\n'
    '            "productsConnectivityRepresentable": rate(\n'
    '                counter, "products_connectivity_representable", "examples"\n'
    '            ),\n'
    '            "reactantsConnectivityRepresentable": rate(\n'
    '                counter, "reactants_connectivity_representable", "examples"\n'
    '            ),\n'
)
assert old_metric in text
text = text.replace(old_metric, new_metric, 1)

PATH.write_text(text, encoding="utf-8")
print("patched", PATH)
