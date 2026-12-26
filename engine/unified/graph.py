"""One paper, one chemical registry, version-pinned experimental edges."""

from __future__ import annotations
import re, json
from collections import Counter, defaultdict
from functools import lru_cache
from rdkit import Chem
from rdkit.Chem import rdMolDescriptors
from chemex.engine.step_tools import detect_collapsed_multistep
from chemex.tools.util import sha256_json, read_json
from chemex.tools.corpus_index import lookup
from .sources import SIDES, structure, plain, ik, label, smiles, require, as_part, load, evidence
from .identity import identifier, LABEL, norm, mass_check
from .visual import load_visual, verified, nearby


def tagged(raw):
    return norm(raw).strip("(),:").strip()


def choose_number(candidates):
    if not candidates:
        return None
    distance, t, box = candidates[0]
    if distance > 13 or (len(candidates) > 1 and candidates[1][0] < distance + 5):
        return None
    return tagged(t)


def visuals(paper, dest, opt, ocr):
    results = []
    anchors = {}
    for d in paper["docs"]:
        if d["doc_type"] == "main":
            key = sha256_json([ocr["config"], d["sha256"]])
            values = verified(dest / "numbers" / (key + ".json"), key)
            require(values is not None, "invalid label OCR")
            anchors[d["doc_id"]] = values
    for x in load_visual(paper, dest, opt):
        nums = anchors.get(x["doc_id"], {}).get(str(x["page"]), [])
        x["ocr_nearby"] = nearby(x["bbox"], nums)
        native = choose_number(x["nearby"])
        read = choose_number(x["ocr_nearby"])
        assignment = (
            "conflict"
            if native and read and native != read
            else (
                "two_layers"
                if native and read
                else "pdf" if native else "ocr" if read else "unread"
            )
        )
        x.update(
            label=(native or read) if assignment != "conflict" else None,
            assignment=assignment,
            smiles=structure(x.get("candidate")),
        )
        results.append(x)
    return results


def key_for(pid, p, rid, side, i):
    if p.get("cid"):
        require(p["cid"].startswith(pid + ":"), "foreign paper")
        return p["cid"], None
    tag = identifier(p["label"])
    # Preserve stereoprefixes, primes, and case. Keep the full disconnected salt in its version.
    pieces = re.split(r"(?:\s*[·•.]\s*)(?=(?:TFA|HCl|HBr|H2O|2H2O)$)", tag, maxsplit=1, flags=re.I)
    base = pieces[0]
    if (
        not base
        or re.fullmatch(
            r"(?i)(?:unlabelled|nitrone|respective nitrone|expected adduct|product|aldehyde|alkene|alkyne|substrate|unknown|adduct|R|RCHO|nitrile oxide|\?|\*)",
            base,
        )
        or len(base) > 80
    ):
        base = "occ-" + sha256_json([rid, side, i, tag])[:16]
    return pid + ":" + base, pieces[1] if len(pieces) > 1 else None


@lru_cache(maxsize=16000)
def describe(sm):
    mol = Chem.MolFromSmiles(sm)
    sites = Chem.FindPotentialStereo(mol, cleanIt=True, flagPossible=True)
    flags = [dict(type=str(x.type), index=x.centeredOn, state=str(x.specified)) for x in sites]
    return dict(
        smiles=sm,
        constitution=plain(sm),
        inchikey=Chem.MolToInchiKey(mol),
        formula=rdMolDescriptors.CalcMolFormula(mol),
        sites=flags,
        unspecified=sum(v["state"] != "Specified" for v in flags),
    )


def put(node, sm, kind, source):
    if not sm:
        return None
    v = sha256_json([node["cid"], sm])[:24]
    desc = node["versions"].setdefault(v, dict(describe(sm), version=v, sources=[]))
    require(desc["smiles"] == sm, "version collision")
    val = [kind, source]
    if val not in desc["sources"]:
        desc["sources"].append(val)
    return v


def node_for(nodes, cid, lbl):
    n = nodes.setdefault(
        cid, dict(cid=cid, aliases=[], versions={}, names=[], images=[], issues=[])
    )
    if lbl and lbl not in n["aliases"]:
        n["aliases"].append(lbl)
    return n


def integrate_readings(paper, rows, book):
    if not book:
        return [], rows
    main = next(d for d in paper["docs"] if d["doc_type"] == "main")
    require(main["sha256"] == book["sha256"], "mismatched source reading")

    def part(l):
        return dict(label=l, smiles=structure(book["compounds"][l]["smiles"]), source="table")

    result = []
    for i in book["rows"]:
        item = dict(i, id="table-" + i["id"], origin="table", target=True, issues=list(i["issues"]))
        for s in SIDES:
            item[s] = list(map(part, i[s]))
        if i.get("charged_labels"):
            item["mapping"] = item["reactants"]
            item["reactants"] = list(map(part, i["charged_labels"]))
        result.append(item)
    # Link literal mentions to one printed table entry only when unambiguous. Keep all other mentions.
    aliases = []
    rest = []
    for row in rows:
        if row["origin"] != "text":
            rest.append(row)
            continue
        tags = [identifier(p["label"]) for p in row["products"]]
        cand = [
            i
            for i in result
            if tags
            and [p["label"] for p in i["products"]] == tags
            and i["outcome"] == row["outcome"]
            and (not row.get("yield_raw") or i["yield_raw"] == row["yield_raw"])
        ]
        # A missing yield can disambiguate only where there is a unique printed product row.
        if len(cand) == 1:
            item = cand[0]
            item.setdefault("mentions", []).append(row["id"])
            if row["evidence"][0] not in item["evidence"]:
                item["evidence"].append(row["evidence"][0])
            aliases.append(
                dict(
                    id=row["id"],
                    row=item["id"],
                    reason="table_mention" if row.get("yield_raw") else "label_only_provisional",
                )
            )
            if not row.get("yield_raw"):
                item["issues"].append("CHECK_MENTION")
        else:
            row["issues"].append("TABLE_ALIGNMENT_UNRESOLVED")
            if cand or any([p["label"] for p in i["products"]] == tags for i in result if tags):
                row["issues"].append("POSSIBLE_REPEAT")
            row["parallel_candidates"] = [x["id"] for x in cand]
            rest.append(row)
    return aliases, rest + result


def parallel_links(src, pid, rows, held, extra, pages):
    proposals = {}
    for k in (1, 2):
        for a in read_json(src / "proposals" / f"{pid}.{k}.json")["rows"]:
            proposals.setdefault(a["id"], a)
    by_pair = defaultdict(list)

    def pair(row):
        return tuple(tuple(sorted(identifier(label(x)) for x in row[s])) for s in SIDES)

    for i in rows:
        by_pair[pair(i)].append(i)
    leads = []
    for uid, reason in held:
        v = proposals[uid]
        match = by_pair[pair(v)]
        status = "parallel_pending"
        if reason in {"reject", "parallel_source_reject", "reactant_equals_product"}:
            status = "excluded_candidate"
        elif reason == "repeated_text":
            status = "duplicate_candidate"
        elif match:
            status = "check_overlap"
        leads.append(
            dict(
                id=uid,
                status=status,
                reason=reason,
                source="held",
                matches=[i["id"] for i in match],
                reactants=v["reactants"],
                products=v["products"],
                yield_raw=v.get("yield_raw"),
                evidence=evidence(v["evidence"][0], pages),
            )
        )
    seen = set()
    for v in extra:
        if v["type"] != "step":
            continue
        key = sha256_json(v)
        if key in seen:
            continue
        seen.add(key)
        match = by_pair[pair(v)]
        text = pages[v["doc_id"], v["page"]]["body"][v["offset"] : v["offset"] + 690]
        leads.append(
            dict(
                v,
                id="context-" + key[:18],
                matches=[i["id"] for i in match],
                source="context",
                request=v["source"],
                status="check_overlap" if match else "additional_step_pending",
                evidence=evidence(dict(doc_id=v["doc_id"], page=v["page"], quote=text), pages),
            )
        )
    return leads


def annotate(nodes, names, images, globals_, pages):
    # Label associations and structure matches are distinct. Never infer an ID from mass alone.
    by_name = defaultdict(list)
    by_tag = defaultdict(list)
    by_sm = defaultdict(list)
    for j, n in enumerate(names):
        p = pages[n["doc"], n["page"]]
        require(p["digest"] == n["sha256"] and 0 <= n["offset"] <= len(p["body"]), "stale name")
        by_name[identifier(n["label"])].append(j)
    for im in images:
        if im["label"]:
            by_tag[im["label"]].append(im)
        if im["smiles"]:
            by_sm[im["smiles"]].append(im)
    for cid, node in nodes.items():
        aliases = set(identifier(a) for a in node["aliases"])
        js = sorted({j for tag in aliases for j in by_name[tag]})
        node["names"] = js
        from_names = set()
        from_images = set()
        for j in js:
            n = names[j]
            if not n["opsin"]:
                continue
            version = put(node, n["opsin"], "name", j)
            if (
                n["kind"] == "literal_reagent"
                or len(n["name"]) >= 14
                and not re.match(r"^\(phenyl\)methanone$", n["name"], re.I)
            ):
                from_names.add(version)
        for tag in sorted(aliases):
            for im in by_tag[tag]:
                sm = im["smiles"]
                node["images"].append([im["visual_id"], "number_" + im["assignment"]])
                if not sm:
                    continue
                version = put(node, sm, "image", im["visual_id"])
                if im["assignment"] == "two_layers" and im["confidence"] >= 0.75:
                    from_images.add(version)
        reliable = {
            v
            for v, a in node["versions"].items()
            if any(k not in ("image", "name", "alternate") for k, i in a["sources"])
        }
        consensus = from_names & from_images
        if len(reliable) == 1:
            node["default"] = next(iter(reliable))
        elif reliable:
            node["issues"].append("RECONCILE_COMPOUND")
        elif len(consensus) == 1:
            node["default"] = next(iter(consensus))
        elif len(from_names) == 1 and (
            not from_images
            or len({node["versions"][v]["constitution"] for v in from_images | from_names}) == 1
        ):
            node["default"] = next(iter(from_names))
            node["issues"].append("VERIFY_NAME_ASSIGNMENT")
        elif len(from_images) == 1 and not from_names:
            node["default"] = next(iter(from_images))
            node["issues"].append("VERIFY_OPTICAL_ASSIGNMENT")
        if (
            len({node["versions"][v]["constitution"] for v in reliable | from_names | from_images})
            > 1
        ):
            node["issues"].append("RECONCILE_COMPOUND")
        if not reliable and not node.get("default"):
            node["issues"].append("STRUCTURE_UNRESOLVED")
        for v, a in node["versions"].items():
            g = globals_.get(a["inchikey"][:14])
            if (
                g
                and not g.get("conflict")
                and g.get("full_inchikey") == a["inchikey"]
                and structure(g["canonical_smiles"]) == a["smiles"]
            ):
                a["global_exact"] = g["ik14"]
            if v in reliable or node.get("default") == v:
                a["matching_images"] = [im["visual_id"] for im in by_sm[a["smiles"]]]
        node["issues"] = sorted(set(node["issues"]))


def resolve(row, nodes):
    def side(key):
        return [
            nodes[p["cid"]]["versions"][p["version"]]["smiles"] if p.get("version") else None
            for p in row.get(key, [])
        ]

    return {k: side(k) for k in ("reactants", "products", "mapping")}


def assay(row, nodes, names, pages):
    candidates = []
    if len(row["products"]) == 1:
        if row.get("hrms"):
            h = row["hrms"]
            ref = row["evidence"][h["ref"]]
            candidates.append(
                (
                    "reaction",
                    dict(h, doc_id=ref["doc_id"], page=ref["page"], quote=ref.get("quote")),
                )
            )
        if row.get("legacy_mass"):
            candidates.append(("legacy", row["legacy_mass"]))
    for j, p in enumerate(row["products"]):
        n = nodes[p["cid"]]
        sm = n["versions"][p["version"]]["smiles"] if p.get("version") else None
        additions = []
        for index in n["names"]:
            v = names[index]
            if (
                not v.get("mass_evidence")
                or not v.get("opsin")
                or not sm
                or plain(v["opsin"]) != plain(sm)
            ):
                continue
            additions.append(
                (
                    "heading",
                    dict(
                        doc_id=v["doc"],
                        page=v["page"],
                        quote=v["mass_evidence"],
                        observed_mz=v["found"],
                        observed_formula=v["formula"],
                        adduct=v["adduct"],
                        calcd_mz=v["calcd"],
                    ),
                )
            )
        if len({(h["doc_id"], h["page"], h["observed_mz"]) for _, h in additions}) != 1:
            additions = []
        checks = []
        for basis, q in candidates + additions:
            d = q.get("doc_id")
            pg = q.get("page")
            if (
                (d, pg) not in pages
                or not q.get("quote")
                or not q.get("observed_mz")
                or q.get("label_conflict")
            ):
                continue
            ref = evidence(q, pages)
            mz = float(q["observed_mz"])
            if ref["anchor"] not in {"literal", "normalized"} or not any(
                abs(float(x) - mz) < 0.000001 for x in re.findall(r"\d{2,4}\.\d{2,8}", q["quote"])
            ):
                continue
            check = mass_check(sm, q)
            record = dict(
                basis=basis,
                cid=p["cid"],
                version=p.get("version"),
                evidence=ref,
                **{k: q.get(k) for k in ["adduct", "observed_formula", "observed_mz", "calcd_mz"]},
                **check,
            )
            if not any(
                r["evidence"]["doc_id"] == d
                and r["evidence"]["page"] == pg
                and r["observed_mz"] == mz
                for r in checks
            ):
                checks.append(record)
        p["assays"] = checks
        states = {i["status"] for i in checks}
        if len(states) > 1:
            row["issues"].append("CHECK_ASSAY_CONFLICT")
        p["mass"] = (
            "MISMATCH"
            if "MISMATCH" in states
            else next(iter(states)) if len(states) == 1 else "UNBOUND"
        )
    results = [p["mass"] for p in row["products"]]
    return (
        "MISMATCH"
        if "MISMATCH" in results
        else (
            "MATCH"
            if results and all(m == "MATCH" for m in results)
            else results[0] if len(results) == 1 else "UNBOUND" if results else "NO_PRODUCT_SLOT"
        )
    )


def page_inventory(pages, images, rows):
    counts = Counter((i["doc_id"], i["page"]) for i in images)
    refs = Counter((v["doc_id"], v["page"]) for r in rows for v in r["evidence"])
    return [
        dict(
            doc_id=doc,
            page=pg,
            mode=q["mode"],
            sha256=q["digest"],
            characters=len(q["body"]),
            boxes=counts[doc, pg],
            cited=refs[doc, pg],
            headings=sorted(
                set(
                    re.findall(r"\b(?:Scheme|Fig(?:ure)?\.?|Table)\s+\d+[a-zA-Z]?", q["body"], re.I)
                )
            ),
            thin=len(q["body"]) < 120,
        )
        for (doc, pg), q in pages.items()
    ]


def graph(
    paper,
    src,
    dest,
    plan,
    review,
    records,
    held,
    names,
    extra,
    book,
    globals_,
    opt,
    ocr,
    version=None,
):
    pid = paper["paper_id"]
    raw, native = load(paper, src, plan, review, records, held)
    pages = {(q["doc"], int(q["page"])): q for q in lookup(src, pid)}
    require(
        {
            (d["doc_id"], n): d["sha256"]
            for d in paper["docs"]
            for n in range(1, d["page_count"] + 1)
        }
        == {k: v["digest"] for k, v in pages.items()},
        "page inventory mismatch",
    )
    # Revalidate the ledger, linked assets, all PDF hashes, page index and both model caches before a hit.
    from chemex.tools.util import write_json_atomic

    if version:
        visual_parts = []
        for doc in paper["docs"]:
            k = sha256_json([opt["config"], doc["sha256"]])
            visual_parts.append(dest / "vision" / (k + ".json"))
            if doc["doc_type"] == "main":
                k = sha256_json([ocr["config"], doc["sha256"]])
                visual_parts.append(dest / "numbers" / (k + ".json"))
        from chemex.tools.util import sha256_file

        cache_key = sha256_json(
            [
                version,
                paper,
                raw,
                native,
                held,
                names,
                extra,
                book,
                globals_,
                list(pages.values()),
                [sha256_file(f) for f in visual_parts],
                [sha256_file(src / "proposals" / f"{pid}.{k}.json") for k in (1, 2)],
            ]
        )
        cache_path = dest / "registry-cache" / (cache_key + ".json")
        saved = verified(cache_path, cache_key)
        if saved is not None:
            return saved, True
    images = visuals(paper, dest, opt, ocr)
    from .optical_pairs import pairs, associate

    optical = pairs(images, names)
    aliases, rows = integrate_readings(paper, raw, book)
    associate(rows, optical)
    require(len(set(v["id"] for v in rows)) == len(rows), "duplicate reaction")
    leads = parallel_links(src, pid, rows, held, extra, pages)
    nodes = {}
    for cid, v in native.items():
        node = node_for(nodes, cid, v["display_label"])
        node.update(
            historical={
                k: v.get(k)
                for k in (
                    "evidence_tier",
                    "stereo_scope",
                    "override_source",
                    "conflict_flag",
                    "authoritative_reaction_id",
                    "authoritative_page",
                    "salt_forms",
                    "aliases",
                )
            }
        )
        if v.get("conflict_flag"):
            node["issues"].append("RECONCILE_COMPOUND")
        put(
            node,
            structure(v["canonical_smiles"]),
            "registry_node",
            v.get("authoritative_reaction_id"),
        )
    old_views = {}
    for r in rows:
        rid = r["id"]
        r["issues"] = list(r.get("issues") or [])
        r["evidence"] = [evidence(v, pages) for v in r["evidence"]]
        if not r["evidence"] or all(v["anchor"] == "page_only" for v in r["evidence"]):
            r["issues"].append("REANCHOR_PAGE")
        r["id_key"] = pid + ":" + rid
        old_views[rid] = {
            k: r.pop(k) for k in ["old_slots", "raw_slots", "legacy_originals"] if k in r
        }
        for side in (*SIDES, "mapping"):
            parts = []
            for i, p in enumerate(r.get(side, [])):
                cid, salt = key_for(pid, p, rid, side, i)
                node = node_for(nodes, cid, p["label"])
                ver = put(node, p.get("smiles"), p.get("source", r["origin"]), rid)
                if p.get("alternate"):
                    put(node, p["alternate"], "alternate", rid)
                parts.append(
                    dict(
                        cid=cid,
                        version=ver,
                        label=p["label"],
                        slot=i,
                        salt=salt,
                        scope=p.get("scope") or r.get("stereo_scope"),
                        source=p.get("source", r["origin"]),
                        **{
                            k: v
                            for k, v in p.get("raw", {}).items()
                            if k in ("node", "role", "amount", "drawn")
                        },
                    )
                )
            r[side] = parts
    annotate(nodes, names, images, globals_, pages)
    for r in rows:
        for side in (*SIDES, "mapping"):
            for p in r[side]:
                n = nodes[p["cid"]]
                if not p["version"] and not p["salt"] and n.get("default"):
                    p.update(version=n["default"], source="registry_resolution")
                r["issues"].extend(n["issues"])
            r[side[:-1] + "_cids" if side in SIDES else "mapping_cids"] = [
                p["cid"] for p in r[side]
            ]
        r["mass"] = assay(r, nodes, names, pages)
        r.pop("hrms", None)
        r.pop("legacy_mass", None)
        r["issues"].extend(
            detect_collapsed_multistep(
                conditions_raw=(r.get("conditions") or {}).get("conditions_raw"),
                reaction_type=r.get("reaction_type"),
                notes=r.get("notes"),
                substeps=r.get("substeps"),
                is_one_pot_tandem=bool(r.get("is_one_pot_tandem")),
            )
        )
        if r["origin"] == "text" and any(
            len(p["label"]) > 25
            and re.fullmatch(r"[A-Z0-9a-z ]+", p["label"])
            and p["label"].count(" ") > 5
            for p in r["products"]
        ):
            r["issues"].append("OCR_FRAGMENT_NOT_PRODUCT_LABEL")
        if r.get("substeps") and not r.get("yield_scope"):
            r["issues"].append("CHECK_YIELD_SCOPE")
        if len(r["products"]) > 1 and r.get("yield_raw") and not r.get("yield_scope"):
            r["issues"].append("CHECK_MIXTURE_YIELD")
        if r.get("outcome") == "not_formed" and r["products"]:
            r["issues"].append("NEGATIVE_PRODUCT_CONFLICT")
        r["issues"] = sorted(set(r["issues"]))
        r["mention_ids"] = r.pop("mentions", [])
        if r["target"] and r["origin"] != "table":
            r["mention_ids"].append(r["id"])
    mentions = {mid: r["id"] for r in rows for mid in r["mention_ids"]}
    require(
        set(mentions) == {i["id"] for i in plan["items"]}
        and len(mentions) == sum(len(r["mention_ids"]) for r in rows),
        "lossy crosswalk " + pid,
    )
    meta = {k: v for k, v in paper.items() if k != "docs"}
    meta["documents"] = [{k: v for k, v in d.items() if k != "pdf_path"} for d in paper["docs"]]
    meta["source_plan"] = plan["source"]
    result = dict(
        paper=meta,
        nodes=nodes,
        rows=rows,
        images=images,
        names=names,
        crosswalk=mentions,
        aliases=aliases,
        previous=old_views,
        optical_pairs=optical,
        leads=leads,
        inventory=page_inventory(pages, images, rows),
    )
    if version:
        write_json_atomic(
            cache_path, dict(key=cache_key, checksum=sha256_json([cache_key, result]), rows=result)
        )
        return result, False
    return result
