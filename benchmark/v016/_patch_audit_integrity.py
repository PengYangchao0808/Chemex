"""Audit-integrity fixes found by running the independent audit on the real runs.

1. ``_audit_matching`` was not a correct maximum-cardinality matching: it appended every explored
   edge to the augmenting path, so stale branch edges were written back and the function
   over-counted (28 product matches where the truthful maximum is 26).  Replaced with Kuhn's
   algorithm (classic alternating DFS with a per-augmentation visited set).
2. The gold-token scan flagged the *document index cache* path ``_data/v016/cache/doc/...`` because
   the broad ``_data/`` token matches it; that path is a deterministic derived artefact, not a
   reference answer.  Gold paths are still scanned individually; only the cache prefix is excluded,
   and the exclusion is recorded in the audit's disclosures.
"""
from __future__ import annotations

from pathlib import Path

PATH = Path("benchmark/v016/audit_v016.py")
text = PATH.read_text(encoding="utf-8")

START = text.index("def _audit_matching(pred_keys, gold_keys, *, mode=\"reaction\"):")
END = text.index("def _reference_rows(signatures) -> list[dict]:")
OLD_BLOCK = text[START:END]

NEW_BLOCK = '''def _audit_matching(pred_keys, gold_keys, *, mode="reaction"):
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


'''

text = text.replace(OLD_BLOCK, NEW_BLOCK, 1)

# --- gold-token scan: exclude the deterministic index cache prefix ---------------------------
OLD_SCAN = '''            for call in record.get("toolCalls") or []:
                text = json.dumps(call.get("input"), ensure_ascii=False).lower().replace("\\\\\\\\", "/")
                for token in GOLD_PATH_TOKENS:'''
NEW_SCAN = '''            for call in record.get("toolCalls") or []:
                text = json.dumps(call.get("input"), ensure_ascii=False).lower().replace("\\\\\\\\", "/")
                # The document index cache is a deterministic derived artefact under _data/v016/cache,
                # not a reference answer; passing its path back to the tool is the intended workflow.
                text = text.replace("_data/v016/cache/", "")
                for token in GOLD_PATH_TOKENS:'''
if OLD_SCAN not in text:
    # tolerate a different escaping level in the source
    OLD_SCAN = OLD_SCAN.replace("\\\\\\\\", "\\\\")
    NEW_SCAN = NEW_SCAN.replace("\\\\\\\\", "\\\\")
if OLD_SCAN not in text:
    raise SystemExit("gold scan pattern not found")
text = text.replace(OLD_SCAN, NEW_SCAN, 1)

PATH.write_text(text, encoding="utf-8")
print("audit fixes applied")
