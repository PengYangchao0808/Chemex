"""Deduplicate CPU work across papers, split mixtures by product and verify before publishing a snapshot."""

from __future__ import annotations
from collections import Counter
import json
from time import perf_counter
from pathlib import Path
from rdkit import rdBase
from chemex.tools.util import sha256_json, sha256_file, read_json, write_json_atomic
from chemex.engine import mcs_batch, step_tools as st, reaction_center as rc
from .graph import resolve, require
from .visual import verified


def endpoint_jobs(graphs):
    jobs = {}
    for g in graphs:
        for row in g["rows"]:
            parts = resolve(row, g["nodes"])
            left = parts["mapping"] or parts["reactants"]
            row["checks"] = []
            for i, p in enumerate(parts["products"]):
                item = dict(
                    slot=i,
                    cid=row["products"][i]["cid"],
                    version=row["products"][i]["version"],
                    status="incomplete",
                )
                row["checks"].append(item)
                if (
                    not left
                    or not all(left)
                    or not p
                    or row["outcome"] in ("not_formed", "complex_mixture")
                ):
                    continue
                payload = dict(
                    prev_smiles=".".join(left),
                    next_smiles=p,
                    reaction_type=row.get("reaction_type"),
                    text=" ".join(str(row.get(k) or "") for k in ("notes", "selectivity")),
                    mcs_timeout=2,
                    _participant_smiles=(left, [p]),
                )
                key = sha256_json(payload)
                jobs[key] = payload
                item["job"] = key
    return jobs


def valence_witness(m):
    from rdkit import Chem

    if m["status"] != "exact":
        return
    a, b = [Chem.MolFromSmiles(v) for v in m["representative_smiles"].split(">>")]

    def atoms(mol):
        d = {x.GetAtomMapNum(): (x.GetAtomicNum(), x.GetIsotope()) for x in mol.GetAtoms()}
        require(len(d) == mol.GetNumAtoms() and 0 not in d, "atom mapping not bijective")
        return d

    require(atoms(a) == atoms(b), "element mismatch")

    def pairs(mol):
        return {
            tuple(sorted((x.GetBeginAtom().GetAtomMapNum(), x.GetEndAtom().GetAtomMapNum())))
            for x in mol.GetBonds()
        }

    require(not pairs(a) - pairs(b) and len(pairs(b) - pairs(a)) == 2, "unexpected bond changes")


def run_jobs(jobs, dest, workers, cache=True):
    start = perf_counter()
    deps = [Path(x.__file__) for x in (st, rc, st.stereo_mapping, st.mcs_solver)] + [Path(__file__)]
    version = sha256_json(["unified-checks-1", rdBase.rdkitVersion, [sha256_file(f) for f in deps]])
    path = dest / "verification" / f"{version}.json"
    saved = (verified(path, version) or {}) if cache else {}
    todo = {k: v for k, v in jobs.items() if k not in saved}
    requests = {k: st.step_request(v) for k, v in todo.items()}
    patterns, cost = mcs_batch.resolve(requests.values(), workers=workers, cache=cache)
    done = {}
    for k, request in requests.items():
        v = todo[k]
        step = st.step_verify(v, patterns=patterns)
        m = rc.map_reaction(v["prev_smiles"], v["next_smiles"])
        valence_witness(m)
        result = dict(
            step=step,
            center=m,
            solver=patterns[request].status if request is not None else "not_requested",
        )
        # A cancellation is a retryable pending check. Never cache as a successful calculation.
        if result["solver"] in {"completed", "not_requested"}:
            saved[k] = result
        done[k] = result
    if cache and todo:
        write_json_atomic(path, dict(key=version, rows=saved, checksum=sha256_json([version, saved])))
    answers = {k: done.get(k) or saved[k] for k in jobs}
    return answers, dict(
        time_s=round(perf_counter() - start, 4),
        pairs=len(jobs),
        hits=len(jobs) - len(todo),
        engine=version,
        mcs=cost,
    )


def finish(graphs, results):
    for g in graphs:
        for row in g["rows"]:
            codes = set(row["issues"])
            trigger = set()
            sides = resolve(row, g["nodes"])
            b = [s for s in sides["products"] if s]
            if not all(sides["reactants"]) or not sides["reactants"]:
                codes.add("MISSING_REACTANT")
            if row["outcome"] == "formed" and (not b or len(b) != len(sides["products"])):
                codes.add("INCOMPLETE_STRUCTURE")
            for c in row["checks"]:
                if "job" not in c:
                    continue
                result = results[c["job"]]
                step = result["step"]
                c["status"] = result["center"]["status"]
                c["passed"] = step["passed"]
                c["solver"] = result["solver"]
                codes.update(step["failures"])
                codes.update(step.get("warnings") or [])
                if result["solver"] not in ("completed", "not_requested"):
                    codes.add("MCS_PENDING")
                if c["status"] == "exact" and result["center"]["family"] != g["paper"]["family"]:
                    codes.add("FAMILY_CONFLICT")
                trigger.update(
                    st.evaluate_pass2_triggers(
                        product_smiles_list=b,
                        step_verify_result=step,
                        stereo_scope=row.get("stereo_scope"),
                        gap_codes=list(codes),
                        outcome=row.get("outcome"),
                        hrms_status=row["mass"],
                    )["pass2_triggers"]
                )
            trigger.update(
                st.evaluate_pass2_triggers(
                    product_smiles_list=b,
                    stereo_scope=row.get("stereo_scope"),
                    gap_codes=list(codes),
                    outcome=row.get("outcome"),
                    hrms_status=row["mass"],
                )["pass2_triggers"]
            )
            if row.get("outcome") == "formed" and (
                "MISSING_REACTANT" in codes or "INCOMPLETE_STRUCTURE" in codes
            ):
                trigger.add("INCOMPLETE_STRUCTURE")
            if row["mass"] in ["MARGINAL_MASS", "AUTHOR_SI_FORMULA_TYPO"]:
                codes.add(row["mass"])
            if row["origin"] == "text" and "TEXT_ONLY" in codes:
                codes.remove("TEXT_ONLY")
                codes.add("TEXT_SOURCE_CHECK")
            codes.update(trigger)
            row["stereo_pass2"] = sorted(trigger)
            row["issues"] = sorted(codes)
            row["center_exact_slots"] = sum(c["status"] == "exact" for c in row["checks"])
            row["all_centers_exact"] = (
                bool(row["checks"]) and len(row["checks"]) == row["center_exact_slots"]
            )
            row["endpoints_complete"] = bool(row["checks"]) and all("job" in c for c in row["checks"])
            row["review"] = (
                "conflict"
                if codes.intersection(
                    {
                        "HRMS_MISMATCH",
                        "STEREO_FLIP",
                        "FAMILY_CONFLICT",
                        "FORMULA_RULE_MISMATCH",
                        "MULTI_PRODUCT_UNSPLIT",
                        "MULTISTEP_COLLAPSED",
                        "PRINTED_ID_CONFLICT",
                        "RECONCILE_COMPOUND",
                        "NEGATIVE_PRODUCT_CONFLICT",
                        "CHECK_ASSAY_CONFLICT",
                    }
                )
                else (
                    "incomplete"
                    if not row["endpoints_complete"] and row.get("outcome") == "formed"
                    else "recheck" if trigger else "needs_review"
                )
            )
        for row in g["rows"]:
            for ref in row["reactants"] + row["products"] + row["mapping"]:
                n = g["nodes"][ref["cid"]]
                require(not ref["version"] or ref["version"] in n["versions"], "missing pinned version")
