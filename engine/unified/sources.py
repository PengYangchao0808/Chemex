"""Read-only adapters for the prior batches. Fail closed on version or provenance drift."""

from __future__ import annotations
from collections import defaultdict, Counter
from contextlib import closing
from functools import lru_cache
from pathlib import Path, PureWindowsPath
import re, sqlite3, json
from rdkit import Chem
from chemex import paths
from chemex.tools.util import read_json, sha256_file, sha256_json
from chemex.engine.cyclo_sources import plan_paper
from chemex.state.db import _norm_quote

SIDES = ("reactants", "products")


def require(test, detail):
    if not test:
        raise ValueError(detail)


@lru_cache(maxsize=30000)
def structure(sm):
    if not sm:
        return None
    mol = Chem.MolFromSmiles(sm)
    if mol is None or any(not a.GetAtomicNum() for a in mol.GetAtoms()):
        return None
    for a in mol.GetAtoms():
        a.SetAtomMapNum(0)
    return Chem.MolToSmiles(mol)


@lru_cache(maxsize=30000)
def plain(sm):
    if not sm:
        return None
    mol = Chem.MolFromSmiles(sm)
    Chem.RemoveStereochemistry(mol)
    return Chem.MolToSmiles(mol)


@lru_cache(maxsize=20000)
def ik(sm):
    mol = Chem.MolFromSmiles(sm)
    parent = max(Chem.GetMolFrags(mol, asMols=True), key=lambda x: x.GetNumHeavyAtoms())
    return Chem.MolToInchiKey(parent)


def local_path(raw):
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        parts = PureWindowsPath(raw).parts
        if "Phobol" in parts:
            parts = parts[parts.index("Phobol") + 1 :]
        p = paths.ROOT.joinpath(*parts)
    p = p.resolve()
    return p if p.is_relative_to(paths.ROOT) and p.is_file() else None


def asset(path, expected=None):
    f = local_path(path)
    if not f:
        return None
    digest = sha256_file(f)
    require(not expected or digest == expected, "asset hash changed " + f.name)
    return dict(path=f.relative_to(paths.ROOT).as_posix(), sha256=digest)


def ledger(file, pid, units=False):
    wal = Path(str(file) + "-wal")
    require(not wal.exists() or wal.stat().st_size == 0, "uncheckpointed history " + pid)
    with closing(sqlite3.connect(file.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        meta = db.execute("SELECT paper_id,meta_json FROM papers").fetchall()
        require(len(meta) == 1 and meta[0][0] == pid, "ledger mismatch " + pid)
        rows = (
            {k: json.loads(v) for k, v in db.execute("SELECT unit_uid,data_json FROM units")}
            if units
            else {}
        )
        return json.loads(meta[0][1])["documents"], rows


def label(v):
    return v if isinstance(v, str) else v["label"]


def smiles(v):
    return None if isinstance(v, str) else structure(v.get("smiles"))


def as_part(v):
    return dict(label=label(v), smiles=smiles(v), raw=v if isinstance(v, dict) else {})


def match_slots(slots, cids, nodes):
    """Old refs omit unique labels. Check the complete bipartite edge stream against parent identities."""
    require(
        len(slots) == len(cids) and set(slots) == set(map(str, range(len(cids)))), "missing slot"
    )
    result = []
    for i, cid in enumerate(cids):
        sm = structure(slots[str(i)])
        require(sm, "invalid historical structure")
        node = nodes.get(cid, {})
        key = ik(sm)
        require(
            key[:14] == (node.get("parent_ik14") or cid.rsplit(":ik:", 1)[-1]),
            "historical edge mismatch " + cid,
        )
        # Full key or explicit identity conflict if constitutional isomers share a skeleton.
        same = {q for q in cids if nodes.get(q, {}).get("parent_ik14") == key[:14]}
        ambigu = len(same) > 1 and (
            node.get("full_inchikey") != key
            or sum(nodes[q].get("full_inchikey") == key for q in same) != 1
        )
        result.append(
            dict(
                cid=cid,
                label=node.get("display_label") or cid.split(":", 1)[1],
                smiles=sm,
                ambiguous=ambigu,
                source="registry",
                scope=node.get("stereo_scope"),
            )
        )
    return result


def pilot(paper, plan, review, records, workspace):
    pid = paper["paper_id"]
    old, _ = ledger(
        workspace / ".cache/chemex/pilot22/replay-6z06ribc/skills" / pid / "state.sqlite3", pid
    )
    require(
        sorted((d["doc_id"], d["sha256"]) for d in old)
        == sorted((d["doc_id"], d["sha256"]) for d in paper["docs"]),
        "pilot document mismatch",
    )
    raw = read_json(workspace / "docs/reports/chemex_pilot22" / f"{pid}.json")
    reg = read_json(review / "compound_registry" / f"{pid}.json")
    existing = {i["id"]: i for i in plan["items"]}
    require(pid == reg["paper_id"] == raw["paper_id"], "pilot identity")
    edges = defaultdict(list)
    for e in reg["edges"]:
        if e["type"] == "PRODUCES":
            edges[e["from"], "products"].append(e["to"])
        if e["type"] == "CONSUMES":
            edges[e["to"], "reactants"].append(e["from"])
    views = reg["resolved_by_reaction"]
    require(
        {pid + ":" + i["id"] for i in raw["items"]} == set(views) == set(records),
        "incomplete pilot history",
    )
    result = []
    for i in raw["items"]:
        uid = i["id"]
        key = pid + ":" + uid
        v = records[key]
        current = existing.get(uid)
        row = dict(i, **(current or {}))
        row.update(
            origin="pilot",
            tier=v["record_tier"],
            target=bool(current),
            source_key=key,
            prior_light=v.get("light"),
            old_assets=dict(
                crop=asset(v.get("crop_path"), v.get("crop_sha256")),
                compare=asset(v.get("compare_image"), v.get("compare_sha256")),
            ),
            historical_visual=(v.get("visual_review") or {}).get("status"),
            old_slots={},
            raw_slots={s: i[s] for s in SIDES},
        )
        row["issues"] = list(row.get("issues", []))
        row["stereo_scope"] = row.get("stereo_scope") or (v.get("visual_review") or {}).get(
            "stereo_scope"
        )
        for s in SIDES:
            parts = match_slots(views[key][s], edges[key, s], reg["nodes"])
            row["old_slots"][s] = [p.copy() for p in parts]
            if (
                s == "products"
                and len(parts) > len(i[s])
                and len(set(p["cid"] for p in parts)) == len(i[s])
            ):
                # Only drop an *identical*, surplus reference. Preserve the old slot explicitly.
                seen = set()
                keep = []
                for p in parts:
                    marker = (p["cid"], p["smiles"])
                    if marker not in seen:
                        keep.append(p)
                    else:
                        row["issues"].append("DUPLICATE_SNAPSHOT_SLOT")
                    seen.add(marker)
                parts = keep
            for p in parts:
                if p["ambiguous"]:
                    row["issues"].append("CHECK_SLOT_IDENTITY")
            if current and len(parts) == len(current[s]):
                for j, p in enumerate(parts):
                    newer = smiles(current[s][j])
                    p["printed"] = label(current[s][j])
                    if newer and newer != p["smiles"]:
                        p["alternate"] = newer
                        if plain(newer) != plain(p["smiles"]):
                            row["issues"].append("RECONCILE_COMPOUND")
                        # Preserve independent, explicitly sourced proposals apart from the immutable master.
                        if (
                            s == "reactants"
                            and "NEW_STRUCTURE_PROPOSAL" in current.get("issues", [])
                            and newer != smiles(i[s][j])
                            and label(i[s][j]) == p["printed"]
                        ):
                            p.update(source="source_proposal", alternate=p["smiles"], smiles=newer)
            elif current:
                row["issues"].append("CHECK_COMPONENT_BOUNDARIES")
            row[s] = parts
        result.append(row)
    require({r["id"] for r in result if r["target"]} == set(existing), "lost pilot id")
    return result, reg["nodes"]


def legacy(paper, plan, folder):
    pid = paper["paper_id"]
    docs, units = ledger(folder / "state.sqlite3", pid, True)
    mirror = read_json(folder / "state.json")
    require(
        mirror["paper_id"] == pid and {u["unit_uid"]: u for u in mirror["units"]} == units,
        "P6C mirror mismatch " + pid,
    )
    alias = {}
    for d in docs:
        path = local_path(d["pdf_path"])
        require(path, "missing P6C PDF")
        actual = sha256_file(path)
        hits = [
            v
            for v in paper["docs"]
            if v["sha256"] == actual
            and v["doc_type"] == d["doc_type"]
            and v["page_count"] == d["page_count"]
        ]
        require(len(hits) == 1, "P6C document mismatch " + pid)
        alias[d["doc_id"]] = hits[0]["doc_id"]
    chosen = {}
    for i in plan["items"]:
        keys = [i["id"][4:]]
        if "Combined once across legacy records " in i.get("inference", ""):
            keys = re.findall(r"old-([0-9a-f]{16})", i["inference"])
        require(
            keys and keys[0] == i["id"][4:] and not set(keys) & chosen.keys(),
            "bad legacy combination",
        )
        for k in keys:
            chosen[k] = keys[0]
    require(chosen.keys() <= units.keys(), "legacy id missing")
    target = {v["id"][4:]: v for v in plan["items"]}
    result = []
    for k, u in sorted(units.items()):
        if k in chosen and chosen[k] != k:
            continue
        group = [units[j] for j, h in chosen.items() if h == k] or [u]
        entry = target.get(k)
        if entry:
            row = dict(entry)
        else:
            row = dict(
                id="old-" + k,
                label=u["label"],
                outcome=u["reaction_outcome"],
                conditions=u["conditions"],
                step=u.get("step_index"),
                yield_raw=u["yield_raw"],
                reaction_type="historical_step",
                issues=list(u.get("gap_codes") or []),
                reactants=[
                    dict(
                        label=(
                            u["reactant_labels"][j]
                            if j < len(u["reactant_labels"]) and u["reactant_labels"][j]
                            else "unlabelled"
                        ),
                        smiles=sm,
                    )
                    for j, sm in enumerate(u["reactant_smiles"])
                ],
                products=[
                    dict(label=u["product_label"] or "unlabelled", smiles=u["product_smiles"])
                ],
                evidence=[
                    dict(
                        doc_id=alias[e["doc_id"]],
                        page=e["page"],
                        quote=e.get("quote"),
                        bbox=e.get("bbox"),
                    )
                    for e in u.get("evidence", [])
                    if e.get("doc_id") in alias
                ],
            )
            if not row["evidence"]:
                row["evidence"] = [dict(doc_id=alias[u["doc_id"]], page=u["page"])]
        row.update(
            origin="p6c",
            target=bool(entry),
            tier=u["provenance_tier"],
            group=u["graph_id"],
            arrow=u["arrow_id"],
            source_key=pid + ":" + k,
            legacy_ids=[a["unit_uid"] for a in group],
            legacy_originals={
                a["unit_uid"]: dict(
                    reactants=a["reactant_smiles"],
                    products=[a["product_smiles"]],
                    original_labels=dict(
                        reactants=a["reactant_labels"], products=[a["product_label"]]
                    ),
                    yield_raw=a.get("yield_raw"),
                    old_mass=a.get("hrms_status"),
                )
                for a in group
            },
            old_assets=dict(crop=asset(u.get("crop_path")), compare=asset(u.get("compare_image"))),
            legacy_names=u.get("iupac_names", []),
            legacy_mass_status=u.get("hrms_status"),
            raw_slots={s: row[s] for s in SIDES},
        )
        for s in SIDES:
            row[s] = [as_part(v) for v in row[s]]
        if len(u["reactant_labels"]) != len(u["reactant_smiles"]):
            row["issues"].append("CHECK_COMPONENT_BOUNDARIES")
        if u.get("hrms_target") and len(group) == 1:
            q = u["hrms_target"]
            if q.get("doc_id") in alias:
                row["legacy_mass"] = dict(q, doc_id=alias[q["doc_id"]])
        result.append(row)
    require(len(units) == sum(len(r["legacy_ids"]) for r in result), "P6C coverage")
    return result, {}


def fresh(plan):
    rows = []
    for i in plan["items"]:
        row = dict(i, origin=plan["source"], target=True)
        for s in SIDES:
            row[s] = []
            for v in i[s]:
                if (
                    s == "products"
                    and isinstance(v, str)
                    and re.fullmatch(
                        r"\d{1,3}[a-zA-Z]*['′]?(?:(?:/| and |, )\d{1,3}[a-zA-Z]*['′]?)+", v
                    )
                ):
                    row[s].extend(as_part(x) for x in re.split(r"/| and |, ", v))
                    row["issues"] = row.get("issues", []) + ["CHECK_PRINTED_MIXTURE"]
                    row["printed_mixture"] = v
                else:
                    row[s].append(as_part(v))
        rows.append(row)
    return rows, {}


def load(paper, src, plan, review, records, held, workspace=paths.ROOT):
    pid = paper["paper_id"]
    doclist = paper["docs"]
    require([d["sha256"] for d in doclist] == plan["sha256"], "stale manifest")
    checked, unresolved = plan_paper(src, paper)
    require(checked == plan and unresolved == held, "out-of-sync source plan " + pid)
    for d in doclist:
        require(sha256_file(d["pdf_path"]) == d["sha256"], "PDF changed " + pid)
    dbdocs, _ = ledger(src / "skills" / pid / "state.sqlite3", pid)
    require(
        sorted((d["doc_id"], d["sha256"]) for d in dbdocs)
        == sorted((d["doc_id"], d["sha256"]) for d in doclist),
        "batch document mismatch",
    )
    if plan["source"] not in {"legacy", "pilot22"}:
        # A fresh plan can revisit known papers. Retain their full historical graphs even if
        # the text planner has only new fragment IDs. Do not silently equate two experiments.
        extra, nodes = [], {}
        empty = dict(plan, items=[])
        if records:
            extra, nodes = pilot(paper, empty, review, records, workspace)
        elif (paths.state_root(workspace) / pid / "state.sqlite3").exists():
            extra, nodes = legacy(paper, empty, paths.state_root(workspace) / pid)
        if extra:
            current, _ = fresh(plan)
            prior_ids = {x["id"] for x in extra}
            for item in current:
                require(item["id"] not in prior_ids, "ambiguous historical id; reconcile " + pid)
                item["issues"] = list(item.get("issues", [])) + ["CHECK_HISTORICAL_OVERLAP"]
            return extra + current, nodes
    if plan["source"] == "pilot22" or records:
        return pilot(paper, plan, review, records, workspace)
    if plan["source"] == "legacy":
        return legacy(paper, plan, paths.state_root(workspace) / pid)
    require(not (review / "compound_registry" / f"{pid}.json").exists(), "orphaned master")
    return fresh(plan)


def evidence(ref, pages):
    row = pages.get((ref.get("doc_id"), ref.get("page")))
    require(row, "unindexed document or physical page")
    q = ref.get("quote")
    box = ref.get("bbox")
    anchor = "page_only"
    if box:
        bounds = json.loads(row["box"])
        if (
            len(box) == 4
            and 0 <= box[0] < box[2] <= bounds[2] + 0.01
            and 0 <= box[1] < box[3] <= bounds[3] + 0.01
        ):
            anchor = "page_only" if box == bounds else "bbox"
    offset = row["body"].find(q) if q else -1
    if offset >= 0:
        anchor = "literal"
    elif q and _norm_quote(q) and _norm_quote(q) in _norm_quote(row["body"]):
        anchor = "normalized"
    return dict(
        doc_id=row["doc"],
        page=int(row["page"]),
        sha256=row["digest"],
        mode=row["mode"],
        anchor=anchor,
        bbox=box,
        quote=q,
        offset=offset if offset >= 0 else None,
    )
