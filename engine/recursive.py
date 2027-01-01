"""Opt-in, evidence-first drafts. No task planner, model calls or review authority."""

from __future__ import annotations

import json
import math
import os
import re
import sqlite3
from contextlib import closing, ExitStack
from pathlib import Path
from time import perf_counter

from copy import deepcopy
from chemex.engine import mcs_batch
from chemex.engine.compound_core import (
    add_version, participant, STEREO_SCOPES, REQUIRED_FIELDS, COMPOUND_REQUIRED,
)

from chemex import paths
from chemex.engine.graph_model import graph_summary
from chemex.engine.step_tools import (
    detect_collapsed_multistep,
    evaluate_pass2_triggers,
    step_verify,
    step_request,
    stereo_completeness_check,
)
from chemex.state import db
from chemex.state.graph import _new_unit
from chemex.tools.util import sha256_file

MODE = "recursive"
FIELDS = {
    "compounds", "reactant_cids", "product_cids", "salt_form", "product_group",
    "ratio", "evidence_ids", "pass2_round",
    "id",
    "label",
    "outcome",
    "yield_raw",
    "conditions",
    "evidence",
    "reactants",
    "products",
    "notes",
    "inference",
    "reaction_type",
    "hrms",
    "group",
    "step",
    "issues",
    "selectivity",
    "yield_scope",
    "role",
    "substeps",
    "is_one_pot_tandem",
    "stereo_scope",
}
RESERVED = {
    "human_confirmed",
    "review_status",
    "confirmed",
    "approve",
    "reviewer",
    "human_reviews",
    "step_verify",
    "visual_review",
    "passed",
    "provenance_tier",
    "m4_state",
    "decision",
    "write_production",
    "target_db",
    "db",
    "status",
}


def require(valid, code):
    if not valid:
        raise db.SkillError(code, code)


def _safe(value):
    if isinstance(value, dict):
        require(not RESERVED.intersection(value), "PROTECTED_FIELD")
        for child in value.values():
            _safe(child)
    elif isinstance(value, list):
        for child in value:
            _safe(child)
    elif isinstance(value, float):
        require(math.isfinite(value), "INVALID_NUMBER")


def _pdf():
    try:
        import pymupdf
    except ImportError:
        import fitz as pymupdf
    return pymupdf


def _documents(ws, paper):
    override = os.getenv("CHEMEX_DOCUMENT_MANIFEST")
    source = Path(override).expanduser().resolve() if override else ws / "data/literature/export/document_manifest.jsonl"
    entries = [json.loads(s) for s in source.read_text("utf-8-sig").splitlines() if s.strip()]
    rows = [x for x in entries if x["paper_id"] == paper]
    require(len(rows) == 1, "MANIFEST_NOT_UNIQUE")
    rec = rows[0]
    require(
        rec.get("v") == 1 and not rec.get("test_data") and rec.get("scope") == "experimental",
        "NOT_EXPERIMENTAL",
    )
    cohort = ws / "data/literature/registry/cohorts/cohort73.jsonl"
    if cohort.exists():
        for line in cohort.read_text("utf-8-sig").splitlines():
            if line.strip() and (row := json.loads(line))["paper_id"] == paper:
                require(
                    row.get("extraction_eligible") is True and row["documents"] == rec["documents"],
                    "COHORT_CONFLICT",
                )
    docs = []
    seen = set()
    for item in rec["documents"]:
        path = paths.local_input(item["path"], ws).resolve()
        kind = item["role"]
        require(
            kind in ("main", "si")
            and path.is_relative_to((ws / "data/literature").resolve())
            and path.suffix.lower() == ".pdf"
            and path.is_file(),
            "INVALID_DOCUMENT",
        )
        digest = sha256_file(path)
        require(digest == item["sha256"] and digest not in seen, "DOCUMENT_HASH_CONFLICT")
        seen.add(digest)
        with _pdf().open(path) as pdf:
            docs.append(
                dict(
                    doc_id=f"{paper}-{kind}-{digest[:12]}",
                    doc_type=kind,
                    pdf_path=str(path),
                    sha256=digest,
                    page_count=len(pdf),
                )
            )
    require(sum(d["doc_type"] == "main" for d in docs) == 1, "INVALID_MAIN")
    require(
        (len(docs) > 1 and rec["si_status"] == "available")
        or (len(docs) == 1 and rec["si_status"] == "missing"),
        "SI_CONFLICT",
    )
    return docs


def _evidence(raw, docs, opened, stack):
    require(
        isinstance(raw, dict) and not raw.keys() - {"doc_id", "page", "quote", "bbox", "field_path"},
        "INVALID_REFERENCE",
    )
    doc = docs.get(raw.get("doc_id"))
    p = raw.get("page")
    require(doc and type(p) is int and 1 <= p <= doc["page_count"], "REFERENCE_PAGE")
    did = doc["doc_id"]
    if did not in opened:
        path = Path(doc["pdf_path"])
        require(sha256_file(path) == doc["sha256"], "DOCUMENT_CHANGED")
        opened[did] = stack.enter_context(_pdf().open(path))
    page = opened[did][p - 1]
    quote, box = raw.get("quote"), raw.get("bbox")
    require(quote or box, "EVIDENCE_REQUIRED")
    if quote:
        if (did, p) not in opened:
            opened[did, p] = db._norm_quote(page.get_text())
        require(
            isinstance(quote, str)
            and db._norm_quote(quote)
            and db._norm_quote(quote) in opened[did, p],
            "QUOTE_MISMATCH",
        )
    if box is not None:
        require(
            isinstance(box, list)
            and len(box) == 4
            and all(type(v) in (float, int) for v in box)
            and 0 <= box[0] < box[2] <= page.rect.width + 0.01
            and 0 <= box[1] < box[3] <= page.rect.height + 0.01,
            "INVALID_BBOX",
        )
    return dict(raw, source="recursive", document_sha256=doc["sha256"])


def _participants(raw):
    require(isinstance(raw, list), "INVALID_PARTICIPANTS")
    out = []
    for item in raw:
        if isinstance(item, str):
            item = {"label": item}
        require(
            isinstance(item, dict)
            and not item.keys() - {"label", "smiles", "node", "drawn", "role", "amount"}
            and isinstance(item.get("label"), str)
            and item["label"].strip(),
            "INVALID_PARTICIPANT",
        )
        if item.get("smiles") is not None:
            require(isinstance(item["smiles"], str), "BAD_SMILES")
            checked = db._verify_chem(item["smiles"])
            require(not checked["has_dummy"], "UNRESOLVED_ATOM")
            item = dict(item, smiles=checked["canonical_smiles"])
        out.append(item)
    return out


_OBSERVED_BEFORE_ION = re.compile(
    r"\bHRMS\s*\(\s*(?:(?:TOF\s+)?ESI|LSIMS)\s*\+\s*,\s*m\s*/\s*z\s*\)\s*"
    r"(\d{2,4}\.\d{3,6})\s*(\[\s*M(?:\s*\+\s*(?:H2O|H|Na))+\s*\]\s*\+)"
    r"\s*,\s*calcd\s+for\s+(?:[A-Z][a-z]?\d*)+\s+\d{2,4}\.\d{3,6}\b"
)


_FOUND_MASS = re.compile(
    r"\b(?i:found)\s*[:,=]?\s*"
    r"(?:(MH\+|\[\s*M\s*\+\s*(?:H|Na)\s*\]\s*\+)\s*(?:m\s*/\s*z\s*)?[:,=]?\s*)?"
    r"(\d+\.\d+)"
)


def _observed_values(quote, adduct):
    for printed, mass in _FOUND_MASS.findall(quote):
        ion = "[M+H]+" if printed == "MH+" else "".join(printed.split())
        if not ion or ion == adduct:
            yield mass
    # In this layout the first mass is observed. Bind only the printed ion.
    for mass, printed in _OBSERVED_BEFORE_ION.findall(quote):
        if "".join(printed.split()) == adduct:
            yield mass


def _unit(row, docs, opened, stack):
    uid = row["id"]
    refs = row.get("evidence")
    require(isinstance(refs, list) and refs, "EVIDENCE_REQUIRED")
    ev = [_evidence(ref, docs, opened, stack) for ref in refs]
    head = ev[0]
    outcome = row.get("outcome")
    require(outcome in ("formed", "not_formed", "trace", "complex_mixture", None), "INVALID_OUTCOME")
    lhs = _participants(row.get("reactants", []))
    rhs = _participants(row.get("products", []))
    require(outcome != "not_formed" or not rhs, "NO_ACTUAL_PRODUCT")
    require(
        isinstance(row.get("conditions", {}), dict)
        and isinstance(row.get("issues", []), list)
        and all(isinstance(x, str) for x in row.get("issues", [])),
        "BAD_FIELDS",
    )
    require(type(row.get("step", 1)) is int and row.get("step", 1) > 0, "BAD_STEP")
    stereo_scope = row.get("stereo_scope")
    require(stereo_scope in STEREO_SCOPES, "INVALID_STEREO_SCOPE")
    substeps = row.get("substeps")
    if substeps is not None:
        require(isinstance(substeps, list), "BAD_SUBSTEPS")
        allowed_sub = {"step_index", "reaction_type", "intermediate_label", "intermediate_smiles", "intermediate_drawn", "conditions", "yield_raw", "yield_scope", "notes"}
        for sub in substeps:
            require(isinstance(sub, dict) and not (set(sub) - allowed_sub), "BAD_SUBSTEPS")
    collapsed_warnings = detect_collapsed_multistep(
        conditions_raw=(row.get("conditions") or {}).get("conditions_raw") if isinstance(row.get("conditions"), dict) else None,
        reaction_type=row.get("reaction_type"),
        notes=row.get("notes"),
        substeps=substeps,
        is_one_pot_tandem=bool(row.get("is_one_pot_tandem")),
    )
    require(isinstance(row.get("label", uid), str), "INVALID_LABEL")
    group = row.get("group", uid)
    require(isinstance(group, str) and re.fullmatch(r"[\w.-]{1,100}", group), "BAD_GROUP")
    unit = _new_unit(
        unit_uid=uid,
        label=row.get("label") or uid,
        doc_id=head["doc_id"],
        page=head["page"],
        kind="reaction_edge",
        status="needs_review",
    )
    unit.update(
        record=row,
        graph_id=group,
        arrow_id=uid,
        scheme_id=group,
        step_index=row.get("step", 1),
        evidence=ev,
        reaction_outcome=outcome,
        conditions=row.get("conditions", {}),
        yield_raw=row.get("yield_raw"),
        notes=row.get("notes"),
        stop_reason="recursive_draft",
        gap_codes=list(row.get("issues", [])) + collapsed_warnings,
        substeps=substeps if substeps is not None else [],
        derivation={"reaction_type": row.get("reaction_type"), "rationale": row.get("inference")},
        reactant_labels=[x["label"] for x in lhs],
        product_labels=[x["label"] for x in rhs],
        product_label=rhs[0]["label"] if rhs else None,
        participants={"from": lhs, "to": rhs},
    )
    for side, key, items in (("r", "reactant", lhs), ("p", "product", rhs)):
        unit[key + "_node_ids"] = [x.get("node") or f"{uid}.{side}{i}" for i, x in enumerate(items)]
    a = [x["smiles"] for x in lhs if x.get("smiles")]
    b = [x["smiles"] for x in rhs if x.get("smiles")]
    unit.update(
        reactant_smiles=a,
        product_smiles=b[0] if len(rhs) == len(b) == 1 else None,
        product_smiles_list=b,
        structure_state="candidate" if b else "missing",
    )
    if len(b) < len(rhs) and b:
        unit["structure_state"] = "partial"
    check = None
    if a and b and len(a) == len(lhs) and len(b) == len(rhs):
        check = dict(prev_smiles=".".join(a), next_smiles=".".join(b),
                     reaction_type=row.get("reaction_type"),
                     text=" ".join(str(row.get(k) or "") for k in ("notes", "selectivity")),
                     multi_product=len(b) > 1, mcs_timeout=2,
                     _participant_smiles=(a, b))
    elif outcome == "formed":
        unit["gap_codes"].append("INCOMPLETE_STRUCTURE")
    if row.get("hrms") is not None:
        target = row["hrms"]
        require(
            isinstance(target, dict)
            and set(target) <= {"observed_mz", "adduct", "observed_formula", "calcd_mz", "ref"}
            and len(rhs) == len(b) == 1,
            "INVALID_HRMS",
        )
        index = target.get("ref")
        require(type(index) is int and 0 <= index < len(ev), "HRMS_REFERENCE")
        quote = ev[index].get("quote") or ""
        mz = target.get("observed_mz")
        observed = _observed_values(quote, target.get("adduct"))
        require(
            type(mz) in (int, float)
            and mz > 0
            and any(float(v) == mz for v in observed),
            "UNBOUND_MASS",
        )
        if target.get("observed_formula"):
            require(target["observed_formula"] in "".join(quote.split()), "UNBOUND_FORMULA")
        calcd_mz = target.get("calcd_mz")
        if calcd_mz is None:
            q_norm = re.sub(r"\s+", " ", quote)
            cm = re.search(
                r"(?i)\b(?:calcd|calculated|calc\.?)\s+(?:for\s+[A-Za-z0-9+\-\[\]]+\s*[:,=]?\s*)?(\d{2,4}\.\d{3,6})",
                q_norm,
            )
            if cm:
                calcd_mz = float(cm.group(1))
        target = dict(target, **ev[index])
        if calcd_mz is not None:
            target["calcd_mz"] = calcd_mz
        result = db._check_hrms(b[0], target)
        unit.update(
            hrms_target=target,
            hrms_result=result,
            hrms_status=result["status"],
            # Match the state used by summaries. This concerns the mass check alone.
            hrms_state="verified" if result["status"] == "MATCH" else "conflict",
            si_hrms_status=(
                "HRMS_" + result["status"] if docs[ev[index]["doc_id"]]["doc_type"] == "si" else None
            ),
        )
        if result["status"] == "MISMATCH":
            unit["gap_codes"].append("HRMS_MISMATCH")
        elif result["status"] == "MARGINAL_MASS":
            unit["gap_codes"].append("MARGINAL_MASS")
        elif result["status"] == "AUTHOR_SI_FORMULA_TYPO":
            unit["gap_codes"].append("AUTHOR_SI_FORMULA_TYPO")
    unit["stereo_scope"] = stereo_scope
    return unit, check


def _finish_unit(unit, check, patterns):
    b = unit["product_smiles_list"]
    stereo_scope = unit["stereo_scope"]
    outcome = unit["reaction_outcome"]
    if check is not None:
        sv = step_verify(check, infer_rule=False, patterns=patterns)
        unit.update(
            step_verify=sv,
            stereo_flag=sv.get("stereo_flag", False),
            stereo_audit=sv["layers"].get("stereo_audit", {}),
        )
        unit["gap_codes"].extend(sv["failures"] + sv["warnings"])
    # Deterministic Pass-2 stereo/visual trigger gate (never calls a model here).
    p2 = evaluate_pass2_triggers(
        product_smiles_list=b,
        stereo_scope=stereo_scope,
        step_verify_result=unit.get("step_verify"),
        gap_codes=unit["gap_codes"],
        hrms_status=unit.get("hrms_status"),
        outcome=outcome,
    )
    unit["stereo_completeness"] = (
        stereo_completeness_check(b[0], stereo_scope=stereo_scope) if len(b) == 1 else None
    )
    for code in ("RECONCILE_COMPOUND", "UNRESOLVED"):
        if code in unit["gap_codes"] and code not in p2["pass2_triggers"]:
            p2["pass2_triggers"].append(code)
    exhausted = unit["record"].get("pass2_round", 0) >= 2
    if exhausted and p2["pass2_triggers"] and "UNRESOLVED" not in unit["gap_codes"]:
        unit["gap_codes"].append("UNRESOLVED")
    unit["requires_stereo_pass2"] = bool(p2["pass2_triggers"]) and not exhausted
    unit["pass2_triggers"] = p2["pass2_triggers"]
    return unit


def _graph(units):
    nodes, edges = {}, []
    for u in units:
        for side, key in (("from", "reactant"), ("to", "product")):
            for nid, x in zip(u[key + "_node_ids"], u["participants"][side]):
                require(isinstance(nid, str) and re.fullmatch(r"[\w.-]{1,120}", nid), "BAD_NODE")
                n = nodes.setdefault(
                    nid, dict(node_id=nid, label=x["label"], drawn=x.get("drawn", False), roles=[])
                )
                require(n["label"] == x["label"], "NODE_CONFLICT")
                if x.get("smiles"):
                    require(n.setdefault("smiles", x["smiles"]) == x["smiles"], "NODE_CONFLICT")
                if key not in n["roles"]:
                    n["roles"].append(key)
        edges.append(
            dict(
                arrow_id=u["arrow_id"],
                unit_uid=u["unit_uid"],
                unit_label=u["label"],
                from_node_ids=u["reactant_node_ids"],
                to_node_ids=u["product_node_ids"],
                step_index=u["step_index"],
                reaction_outcome=u["reaction_outcome"],
                conditions=u["conditions"],
                yield_raw=u["yield_raw"],
                evidence_refs=u["evidence"],
            )
        )
    topology = (
        "single_step"
        if len(units) == 1
        else ("multi_step_route" if any(x["step_index"] > 1 for x in units) else "scope_or_divergent")
    )
    first = units[0]
    return dict(
        graph_id=first["graph_id"],
        topology=topology,
        applicable=True,
        doc_id=first["doc_id"],
        page=first["page"],
        unit_uids=[u["unit_uid"] for u in units],
        unit_labels=[u["label"] for u in units],
        nodes=list(nodes.values()),
        edges=edges,
    )


_ITEM_ERRORS = (ValueError, TypeError, KeyError, db.SkillError, AttributeError,
                OverflowError, sqlite3.IntegrityError)


def _replay(c, key):
    return c.execute("SELECT result_json FROM commits WHERE payload_sha256=?", (key,)).fetchone()


def _previous(c, uid):
    row = c.execute("SELECT data_json FROM units WHERE unit_uid=?", (uid,)).fetchone()
    return json.loads(row[0])["record"] if row else None


def _stamp(path):
    stat = Path(path).stat()
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns


def _register(raw, nodes, docs, opened, stack):
    allowed = set(COMPOUND_REQUIRED) | {"smiles", "salt_form", "stereo_scope", "evidence_ids"}
    require(isinstance(raw, dict) and not raw.keys() - allowed
            and all(raw.get(k) for k in COMPOUND_REQUIRED), "INVALID_COMPOUND")
    require(isinstance(raw["cid"], str) and re.fullmatch(r"[\w.-]{1,120}", raw["cid"])
            and isinstance(raw["label"], str) and raw["label"].strip()
            and isinstance(raw.get("salt_form", ""), str), "INVALID_COMPOUND")
    require(raw.get("stereo_scope") in STEREO_SCOPES, "INVALID_STEREO_SCOPE")
    require(isinstance(raw["evidence"], list) and isinstance(raw.get("evidence_ids",[]), list),
            "INVALID_REFERENCE")
    proofs = [_evidence(ref, docs, opened, stack) for ref in raw["evidence"]]
    info = _participants([dict(label=raw["label"], smiles=raw.get("smiles"))])[0]
    return add_version(nodes, dict(raw, smiles=info.get("smiles"), evidence=proofs))


def _assemble(row, prior, nodes, docs, opened, stack):
    data = dict(row)
    data.pop("compounds", None)
    rnd = data.get("pass2_round", 0)
    require(type(rnd) is int and (prior or {}).get("pass2_round",0) <= rnd <= 2, "PASS2_LIMIT")
    using_ids = any(k in data for k in ("reactant_cids","product_cids"))
    if using_ids:
        require(all(k in data for k in REQUIRED_FIELDS) and not {"reactants","products"} & data.keys(),
                "REFERENCE_ONLY")
    projected = dict(data)
    pins, conflicts = {}, []
    for side in ("reactant", "product"):
        key = side + "_cids"
        if using_ids:
            ids = data[key]
            require(isinstance(ids, list) and all(isinstance(v,str) and v in nodes for v in ids),
                    "UNKNOWN_CID")
            projected[side+"s"] = [participant(nodes[cid]) for cid in ids]
        else:
            # Legacy projection. Preserve explicit graph node identity, including conflicts.
            ids = []
            for i, part in enumerate(_participants(data.get(side+"s", []))):
                cid = part.get("node") or f'{data["id"]}.{side[0]}{i}'
                add_version(nodes, dict(cid=cid, label=part["label"], smiles=part.get("smiles"),
                                        evidence=data.get("evidence", [])))
                ids.append(cid)
        pins[key] = [nodes[cid]["preferred"] for cid in ids]
        if any(nodes[cid]["issues"] for cid in ids):
            conflicts.append("RECONCILE_COMPOUND")
        if prior and key in prior and ids != prior[key]:
            conflicts.append("RECONCILE_COMPOUND")
    unit, check = _unit(projected, docs, opened, stack)
    unit["record"] = data
    unit["compound_versions"] = pins
    products = unit["product_smiles_list"]
    if len(products) != len(set(products)):
        conflicts.extend(["RECONCILE_COMPOUND","MULTI_PRODUCT_UNSPLIT"])
    unit["gap_codes"] = list(dict.fromkeys(unit["gap_codes"] + conflicts))
    return unit, check


def _prepare(c, meta, body, workspace):
    """Snapshot patch inputs in a read transaction, then release it for all costly work."""
    paper = meta["paper_id"]
    docs = {d["doc_id"]: d for d in meta["documents"]}
    require(isinstance(body, dict) and body.get("paper_id") == paper, "PAPER_MISMATCH")
    require(
        set(body) <= {"paper_id", "items", "item", "revision", "compounds"}
        and not ("items" in body and "item" in body),
        "INVALID_BATCH",
    )
    declarations = body.get("compounds", [])
    require(isinstance(declarations, list), "INVALID_COMPOUND")
    items = body.get("items", [body["item"]] if "item" in body else [])
    if declarations and isinstance(items, list):
        items = [[part for entry in items for part in (entry if isinstance(entry,list) else [entry])]]
    require(isinstance(items, list) and items and type(body.get("revision")) is int, "INVALID_BATCH")
    plans = []
    for entry in items:
        group = entry if isinstance(entry, list) else [entry]
        plan = dict(group=group, previous={}, rows=[], units=[], key=None)
        plans.append(plan)
        try:
            require((group or declarations) and all(isinstance(x, dict) for x in group), "INVALID_ITEM")
            _safe(group)
            plan["compounds"] = declarations + [n for p in group for n in p.get("compounds", [])]
            _safe(plan["compounds"])
            plan["source"] = dict(compounds=declarations, items=group) if declarations else group
            key = db._sha_text(db._jdumps([body["revision"], plan["source"]]))
            plan["key"] = key
            if _replay(c, key):
                plan["replay"] = True
                continue
            require(body["revision"] == meta["revision"], "STALE_REVISION")
            for patch in group:
                uid = patch.get("id")
                require(isinstance(uid, str) and re.fullmatch(r"[\w.-]{1,80}", uid)
                        and uid not in plan["previous"] and not patch.keys() - FIELDS, "INVALID_PATCH")
                data = _previous(c, uid)
                plan["previous"][uid] = data
                if data is not None:
                    require(patch.get("group", data.get("group", uid)) == data.get("group", uid), "GROUP_CHANGED")
                prior = dict(data or {})
                if "reactant_cids" in patch and "product_cids" in patch:
                    prior.pop("reactants", None)
                    prior.pop("products", None)
                plan["rows"].append({**prior, **patch})
        except _ITEM_ERRORS as exc:
            plan["error"] = exc
    c.commit()
    requests, opened = [], {}
    with ExitStack() as stack:
        for plan in plans:
            if "error" in plan:
                continue
            try:
                nodes = deepcopy(meta.get("compounds", {}))
                for declaration in plan["compounds"]:
                    _register(declaration, nodes, docs, opened, stack)
                plan["units"] = [
                    _assemble(row, plan["previous"][row["id"]], nodes, docs, opened, stack)
                    for row in plan["rows"]
                ]
                plan["nodes"] = {k:v for k,v in nodes.items()
                                 if v != meta.get("compounds", {}).get(k)}
                requests.extend(step_request(check) for _, check in plan["units"] if check)
            except _ITEM_ERRORS as exc:
                plan["error"] = exc
    patterns, metrics = mcs_batch.resolve(requests, workspace=workspace)
    for plan in plans:
        if "error" in plan:
            continue
        try:
            for unit, check in plan["units"]:
                _finish_unit(unit, check, patterns)
        except _ITEM_ERRORS as exc:
            plan["error"] = exc
    # Recheck bytes after compute, then compare only cheap file stamps under the write lock.
    stamps = {}
    for did, doc in docs.items():
        if did in opened:
            path = doc["pdf_path"]
            stamp = _stamp(path)
            require(sha256_file(path) == doc["sha256"] and _stamp(path) == stamp, "DOCUMENT_CHANGED")
            stamps[path] = stamp
    return plans, metrics, stamps


def _commit(c, meta, body, plans):
    paper = meta["paper_id"]
    current = meta["revision"]
    results, touched = [], set()
    for plan in plans:
        c.execute("SAVEPOINT item")
        try:
            key, group = plan["key"], plan["group"]
            old = _replay(c, key) if key else None
            if old:
                results.append(dict(json.loads(old[0]), replayed=True))
                continue
            if "error" in plan:
                raise plan["error"]
            require(not plan.get("replay") and body["revision"] == current, "STALE_REVISION")
            changed, ids = set(), []
            for unit, _ in plan["units"]:
                uid = unit["unit_uid"]
                require(uid not in touched, "DUPLICATE_UPDATE")
                require(plan["previous"][uid] == _previous(c,uid), "STALE_REVISION")
                unit["revision"] = current + 1
                db._save_unit(c, paper, unit)
                changed.add(unit["graph_id"])
                ids.append(uid)
            for gid in sorted(changed):
                members = [
                    json.loads(r[0])
                    for r in c.execute(
                        "SELECT data_json FROM units WHERE json_extract(data_json,'$.graph_id')=? ORDER BY unit_uid",
                        (gid,),
                    )
                ]
                db._save_graph(c, paper, _graph(members))
            merged = deepcopy(meta.get("compounds", {}))
            for cid, node in plan["nodes"].items():
                if cid in merged:
                    for rec in node["versions"].values():
                        add_version(merged, dict(rec, cid=cid))
                else:
                    merged[cid] = node
            result = dict(ok=True, ids=ids, revision=current + 1,
                          reconcile=[v["cid"] for v in merged.values() if v["issues"]])
            db._log_commit(
                c,
                paper,
                task_id=None,
                kind="recursive",
                accepted=True,
                error_code=None,
                payload_sha=key,
                payload=plan["source"],
                result=result,
            )
            meta["compounds"] = merged
            results.append(result)
            touched.update(ids)
        except _ITEM_ERRORS as exc:
            c.execute("ROLLBACK TO item")
            results.append(dict(ok=False, error_code=getattr(exc,"code","INVALID_ITEM"),message=str(exc)))
        finally:
            c.execute("RELEASE item")
    if any(x["ok"] and not x.get("replayed") for x in results):
        meta["revision"] += 1
        meta["reaction_graphs"] = [graph_summary(g) for g in db._load_graphs(c, paper)]
        db._save_meta(c, meta)
    failed = sum(not x["ok"] for x in results)
    return dict(ok=not failed, failed=failed, succeeded=len(results) - failed, results=results)


def run(
    command, paper, *, workspace=None, state_root=None, body=None, cursor=0, limit=20, since=-1, focus=None
):
    require(command in ("skill-init", "skill-commit", "skill-next", "skill-audit-view"), "INVALID_COMMAND")
    ws = db._workspace_root(workspace).resolve()
    paper = db._validate_paper(paper)
    root = Path(state_root or ws / ".cache/chemex/recursive/skills").resolve()
    folder, file = db._paper_paths(paper, ws, root)
    require(
        not any(
            folder.resolve().is_relative_to((base / area).resolve())
            for base in (ws, paths.ROOT)
            for area in ("data/reactions", "dsh-plugin-chemdata", ".cache/chemex/v23_review", ".cache/chemex/unified-104")
        )
        and not file.is_symlink()
        and not folder.is_symlink(),
        "ISOLATED_ROOT_REQUIRED",
    )
    require(cursor >= 0 and 1 <= limit <= 100, "BAD_PAGE")
    init = command == "skill-init"
    require(init or file.is_file(), "PAPER_NOT_INITIALIZED")
    docs = _documents(ws, paper) if init else None
    write = init or command == "skill-commit"
    if file.exists() and write:
        require(file.stat().st_nlink == 1, "ISOLATED_ROOT_REQUIRED")
        probe = db._connect_ro(file)
        require(probe is not None, "STATE_UNREADABLE")
        with closing(probe):
            require((db._load_meta(probe, paper) or {}).get("mode") == MODE, "MODE_CONFLICT")
    connection = db._connect(file) if write else db._connect_ro(file)
    require(connection is not None, "STATE_UNREADABLE")
    with closing(connection) as c:
        c.execute("BEGIN IMMEDIATE" if init else "BEGIN")
        meta = db._load_meta(c, paper)
        if not meta and init:
            meta = dict(
                paper_id=paper,
                mode=MODE,
                documents=docs,
                revision=0,
                p6c_mode=True,
                created_at=db._utc_now(),
                engine_version=db.P6_ENGINE,
                no_legacy_structure_cache=True,
                phase="work",
                p6_gate={"m4_frozen": True, "manual_review_unlocked": False},
            )
            db._save_meta(c, meta)
        require(meta and meta.get("mode") == MODE, "MODE_CONFLICT")
        if write:
            require(
                meta["p6_gate"].get("m4_frozen")
                and not c.execute("SELECT 1 FROM sqlite_master WHERE name='human_reviews'").fetchone(),
                "REVIEW_PROTECTED",
            )
        if init:
            require(meta["documents"] == docs, "DOCUMENT_CHANGED")
            result = dict(documents=docs, state_db=str(file), ok=True)
        elif command == "skill-commit":
            plans, metrics, stamps = _prepare(c, meta, body, ws)
            snapshot = meta
            c.execute("BEGIN IMMEDIATE")
            acquired = perf_counter()
            meta = db._load_meta(c, paper)
            require(meta and meta.get("mode") == MODE, "MODE_CONFLICT")
            require(meta["p6_gate"].get("m4_frozen")
                    and not c.execute("SELECT 1 FROM sqlite_master WHERE name='human_reviews'").fetchone(),
                    "REVIEW_PROTECTED")
            require(meta["documents"] == snapshot["documents"]
                    and all(_stamp(p)==stamp for p,stamp in stamps.items()), "DOCUMENT_CHANGED")
            result = _commit(c, meta, body, plans)
            result["mcs_metrics"] = metrics
        else:
            rows = db._load_units(c, paper)
            selected = [
                u
                for u in rows
                if u["revision"] > since
                and (
                    not focus
                    or focus in (u["graph_id"], u["unit_uid"])
                    or focus in u["reactant_node_ids"] + u["product_node_ids"]
                )
            ]
            subset = selected[cursor : cursor + limit]
            result = dict(
                ok=True,
                total=len(selected),
                next_cursor=cursor + limit if cursor + limit < len(selected) else None,
                items=[
                    dict(
                        id=u["unit_uid"],
                        group=u["graph_id"],
                        page=u["page"],
                        issues=u["gap_codes"],
                        revision=u["revision"],
                        requires_stereo_pass2=bool(u.get("requires_stereo_pass2")),
                        pass2_triggers=list(u.get("pass2_triggers") or []),
                        **(
                            {
                                "record": u["record"],
                                "hrms_result": u.get("hrms_result"),
                                "step_verify": u.get("step_verify"),
                            }
                            if focus
                            else {}
                        ),
                    )
                    for u in subset
                ],
            )
            registry = meta.get("compounds", {})
            result["compound_count"] = len(registry)
            result["reconcile"] = [k for k,v in registry.items() if v["issues"]]
            if focus in registry:
                result["compound"] = registry[focus]
            if command == "skill-audit-view":
                cited = {(e["doc_id"], e["page"]) for u in rows for e in u["evidence"]}
                result.update(
                    unverified=len(rows),
                    pass2_queue_count=sum(1 for u in rows if u.get("requires_stereo_pass2")),
                    pass2_queue_ids=[u["unit_uid"] for u in rows if u.get("requires_stereo_pass2")],
                    uncited_pages={
                        d["doc_id"]: [
                            i for i in range(1, d["page_count"] + 1) if (d["doc_id"], i) not in cited
                        ]
                        for d in meta["documents"]
                    },
                )
        c.commit()
        if command == "skill-commit":
            result["write_lock_ms"] = round(1000*(perf_counter()-acquired),3)
        return dict(
            schema="chemex.draft.v1", paper_id=paper, revision=meta["revision"], m4_frozen=True, **result
        )
