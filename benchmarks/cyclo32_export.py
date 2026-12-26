"""Read isolated ledgers, preserving evidence locations while omitting publisher text."""

from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path
import argparse
import json
import sqlite3
from chemex.engine.reaction_center import map_reaction
from chemex.state.db import _norm_quote
from chemex.tools.corpus_index import _digest, lookup
from chemex.tools.util import write_json_atomic


def _load(path):
    return json.loads(path.read_text("utf8"))


def _save(path, rows):
    with path.open("w", encoding="utf8") as f:
        for v in rows:
            f.write(json.dumps(v, ensure_ascii=False) + "\n")


def _refs(evidence, pages):
    rows = []
    for ev in evidence:
        key = ev["doc_id"], ev["page"]
        page = pages[key]
        if page["digest"] != ev["document_sha256"]:
            raise ValueError("evidence hash mismatch")
        row = dict(
            doc=key[0], page=key[1], sha256=page["digest"], mode=page["mode"], bbox=ev.get("bbox")
        )
        if q := ev.get("quote"):
            start = page["body"].find(q)
            if start >= 0:
                row.update(quote_hash=_digest(q), offset=start, length=len(q), offset_basis="page_text")
            else:
                compact = _norm_quote(q)
                pos = _norm_quote(page["body"]).find(compact)
                row.update(
                    quote_hash=_digest(q),
                    offset=pos if pos >= 0 else None,
                    length=len(compact),
                    offset_basis="normalized_page" if pos >= 0 else "reopen_pdf",
                )
        rows.append(row)
    return rows


def _enrich(links, item, report):
    conflicts = set()
    for h in links:
        if h.get("same_constitution") is False:
            conflicts.add("NAME_CONNECTIVITY_CONFLICT")
            if (
                report
                and h.get("opsin")
                and all(isinstance(x, dict) and x.get("smiles") for x in item["reactants"])
            ):
                check = map_reaction(".".join(i["smiles"] for i in item["reactants"]), h["opsin"])
                h["alternative_center_status"] = check["status"]
                h["alternative_scope"] = (
                    "one product only" if len(item["products"]) > 1 else "single product"
                )
        if h.get("mass_check") in ("MISMATCH", "AUTHOR_SI_FORMULA_TYPO", "MARGINAL_MASS"):
            conflicts.add("CHECK_MASS_" + h["mass_check"])
        if h["headings"] > 1:
            conflicts.add("MULTIPLE_NAME_HEADINGS")
    return sorted(conflicts)


def export(root):
    dest = root / "export"
    dest.mkdir(exist_ok=True)
    papers = {p["paper_id"]: p for p in _load(root / "scope.json")}
    plans = _load(root / "plans.json")
    if plans.keys() != papers.keys():
        raise ValueError("plan scope mismatch")
    held = _load(root / "held.json")
    records = _load(root / "identity.json")["records"] if (root / "identity.json").exists() else []
    refs = defaultdict(list)
    for record in records:
        refs[record["paper"], record["id"]].append(record)
    rows = []
    coverage = []
    maps = []
    queue = []
    evidence = []
    quarantine = []
    for pid, plan in plans.items():
        p = papers[pid]
        pages = {(x["doc"], int(x["page"])): x for x in lookup(root, pid)}
        if sorted(set(r["digest"] for r in pages.values())) != sorted(plan["sha256"]):
            raise ValueError("index changed")
        state = root / "skills" / pid / "state.sqlite3"
        with closing(sqlite3.connect(state.resolve().as_uri() + "?mode=ro", uri=True)) as c:
            if c.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("invalid DB")
            data = {
                key: json.loads(value)
                for key, value in c.execute("select unit_uid,data_json from units")
            }
        if len(data) != len(plan["items"]):
            raise ValueError("stale row count")
        counts = Counter(exact=0, complete=0)
        for item in plan["items"]:
            uid = item["id"]
            u = data[uid]
            if u["record"] != item:
                raise ValueError("revised item " + pid + " " + uid)
            links = refs[pid, uid]
            verification = u["step_verify"]
            report = verification.get("reaction_center", {})
            stereo = verification.get("layers", {}).get("stereo_lock", {})
            if report.get("status") == "exact":
                mapped = map_reaction(".".join(u["reactant_smiles"]), u["product_smiles_list"][0])
                if any(mapped[k] != v for k, v in report.items()):
                    raise ValueError("mapping drift")
                if mapped["family"] != p["family"]:
                    raise ValueError("family mismatch " + pid)
                maps.append(
                    dict(
                        paper=pid,
                        id=uid,
                        reactants=u["reactant_smiles"],
                        products=u["product_smiles_list"],
                        **mapped,
                    )
                )
                counts["exact"] += 1
                counts["complete"] += mapped["complete_atom_map"]
            flags = _enrich(links, item, report)
            ev = _refs(u["evidence"], pages)
            if not ev:
                raise ValueError("missing evidence")
            for ref in ev:
                evidence.append(dict(paper=pid, id=uid, **ref))
            counts.update(
                dict(
                    items=1,
                    refs=len(ev),
                    with_yield=bool(u["yield_raw"]),
                    checked=bool(report),
                    pass2=u["requires_stereo_pass2"],
                    conflicts=bool(flags),
                    negative=u["reaction_outcome"] == "not_formed",
                )
            )
            issues = list(dict.fromkeys(flags + u["gap_codes"]))
            row = dict(
                paper=pid,
                id=uid,
                family=p["family"],
                source=plan["source"],
                doi=p["doi"],
                status=u["status"],
                label=u["label"],
                outcome=u["reaction_outcome"],
                reactants=item["reactants"],
                products=item["products"],
                yield_raw=u["yield_raw"],
                yield_scope=item.get("yield_scope"),
                conditions=u["conditions"],
                selectivity=item.get("selectivity"),
                stereo_scope=u["stereo_scope"],
                substeps=item.get("substeps"),
                notes=item.get("notes"),
                inference=item.get("inference"),
                center=report.get("status"),
                lock=stereo.get("status"),
                issues=issues,
                pass2=u["requires_stereo_pass2"],
                triggers=u["pass2_triggers"],
                evidence=ev,
                hrms_status=u.get("hrms_status"),
                hrms_target=item.get("hrms"),
                heading_checks=len(links),
                conflicts=flags,
            )
            rows.append(row)
            urgent = any(
                ("CONFLICT" in i or "MISMATCH" in i or "TYPO" in i or "COLLAPSED" in i) for i in issues
            )
            priority = 1 if urgent else 2 if plan["source"] == "text" or row["pass2"] else 3
            queue.append(
                dict(
                    priority=priority,
                    paper=pid,
                    id=uid,
                    center=row["center"],
                    issues=issues,
                    triggers=row["triggers"],
                )
            )
        coverage.append(
            dict(
                paper=pid,
                title=p["title"],
                year=p["year"],
                doi=p["doi"],
                family=p["family"],
                source=plan["source"],
                cohort=p["source"],
                si=p["si"],
                pdfs=len(p["docs"]),
                pages=len(pages),
                held=len(held.get(pid, [])),
                **counts,
            )
        )
        for uid, reason in held.get(pid, []):
            quarantine.append(dict(paper=pid, id=uid, reason=reason))
    queue.sort(key=lambda x: x["priority"])
    for name, values in [
        ("candidates", rows),
        ("papers", coverage),
        ("review", queue),
        ("evidence", evidence),
        ("atom_maps", maps),
        ("heading_checks", records),
        ("held", quarantine),
    ]:
        _save(dest / (name + ".jsonl"), values)
    stats = dict(
        papers=len(coverage),
        candidates=len(rows),
        evidence=len(evidence),
        maps=len(maps),
        complete=sum(i["complete_atom_map"] for i in maps),
        priorities=dict(Counter(i["priority"] for i in queue)),
        centers=dict(Counter(i["center"] or "absent" for i in rows)),
        exact_family=dict(Counter(i["family"] for i in maps)),
        conflict_rows=sum(bool(i["conflicts"]) for i in rows),
        sources=dict(Counter(i["source"] for i in rows)),
        yield_raw=sum(bool(i["yield_raw"]) for i in rows),
        pass2=sum(i["pass2"] for i in rows),
        status=dict(Counter(i["status"] for i in rows)),
        alt_exact=sum(i.get("alternative_center_status") == "exact" for i in records),
        mapped_papers=sum(p["exact"] > 0 for p in coverage),
        held=len(quarantine),
    )
    write_json_atomic(dest / "stats.json", stats)
    return stats


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    print(export(parser.parse_args().root))
