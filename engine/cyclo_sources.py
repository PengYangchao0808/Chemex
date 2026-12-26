"""Shared input validation and source planning for batch previews and unified refinement."""

import json
import re
from chemex.tools import corpus_index as index


def _source(paper):
    return index._digest(
        [
            paper["paper_id"],
            paper["family"],
            paper["title"],
            [(d["doc_id"], d["sha256"]) for d in paper["docs"]],
        ]
    )


def _pack(root, paper, pass_no):
    pid = paper["paper_id"]
    pack = _read(root / "proposals" / f"{pid}.{pass_no}.json")
    if pack["paper"] != pid or pack["pass_no"] != pass_no or pack["source_hash"] != _source(paper):
        raise ValueError("packet mismatch")
    return pack


def _read(path):
    return json.loads(path.read_text("utf-8"))


def _scope(root):
    papers = _read(root / "scope.json")
    seen = set()
    for p in papers:
        pid = p["paper_id"]
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,79}", pid) or pid in seen:
            raise ValueError("Invalid or duplicate paper id")
        seen.add(pid)
        if p["family"] not in {"nitrone", "nitrile_oxide"} or p["source"] not in {
            "cohort73",
            "supplement",
        }:
            raise ValueError("Unknown scope")
    return papers


def plan_paper(root, paper):
    """Prefer a source-bound agent reading, keeping parallel proposals for reconciliation."""
    pid = paper["paper_id"]
    docs = [d["sha256"] for d in paper["docs"]]
    local = root / "overrides" / f"{pid}.json"
    if local.exists():
        plan = _read(local)
        if plan["sha256"] != docs or not plan["items"]:
            raise ValueError("stale paper reading")
    else:
        plan = dict(source="text", items=[], sha256=docs)
    audit = _read(root / "decisions" / f"{pid}.json")
    if audit["paper"] != pid:
        raise ValueError("paper mismatch")
    decisions = {a["id"]: a for a in audit["decisions"]}
    held = []
    seen = set()
    ids = set()
    for pass_no in (1, 2):
        pack = _pack(root, paper, pass_no)
        if index._digest(pack["rows"]) != audit["checksums"][pass_no - 1]:
            raise ValueError("stale audit")
        for item in pack["rows"]:
            uid = item["id"]
            if uid in ids:
                continue
            ids.add(uid)
            d = decisions[uid]
            if set(item["reactants"]).intersection(item["products"]):
                held.append([uid, "reactant_equals_product"])
                continue
            if plan["source"] != "text":
                held.append([uid, "parallel_source_" + d["status"]])
                continue
            if d["status"] != "keep":
                held.append([uid, d["status"]])
                continue
            if not d["yield_supported"]:
                item["yield_raw"] = None
            if not d["conditions_supported"]:
                item["conditions"] = {}
            if not d["selectivity_supported"]:
                item["selectivity"] = None
            key = json.dumps(
                [
                    item[t]
                    for t in (
                        "reactants",
                        "products",
                        "outcome",
                        "yield_raw",
                        "conditions",
                        "selectivity",
                    )
                ],
                sort_keys=True,
            )
            if key in seen:
                held.append([uid, "repeated_text"])
                continue
            seen.add(key)
            plan["items"].append(item)
    if set(decisions) != ids:
        raise ValueError("audit no longer matches proposals")
    corrections = root / "corrections" / f"{pid}.json"
    if corrections.exists():
        _apply_corrections(plan, _read(corrections))
    return plan, held


def _apply_corrections(plan, corrections):
    """Guard a reviewed source amendment against changed inputs and reordered rows."""
    if corrections["before"] != index._digest(plan):
        raise ValueError("stale correction")
    changes = corrections["items"]
    if set(changes) - {item["id"] for item in plan["items"]}:
        raise ValueError("unknown correction target")
    for item in plan["items"]:
        patch = changes.get(item["id"], {})
        if "id" in patch or "group" in patch:
            raise ValueError("correction cannot change identity")
        item.update(patch)
