from __future__ import annotations
from chemex.tools import formula as p6_tools
from chemex.tools.tool_cli import (
    CliError,
    _load_batch,
    _run_batch,
)


# 11. P6 chemistry tools: formula-delta, bridge-check, abbrev-library
def _cmd_formula_delta(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            payload = {}
            nested = item.get("hrms_result")
            if isinstance(nested, dict):
                payload.update(nested)
            payload.update({k: v for k, v in item.items() if k != "hrms_result"})
            hrms_like = any(payload.get(k) is not None for k in (
                "status", "formula_relation", "mass_match", "formula_match", "calc_mz",
                "delta_ppm", "delta_da", "adduct")) or (
                payload.get("calc_formula") is not None and payload.get("candidate_formula") is None)
            if hrms_like:
                kwargs = {"hrms_result": payload}
                if payload.get("observed_formula") is None and args.observed_formula is not None:
                    kwargs["observed_formula"] = args.observed_formula
                has_candidate = any(payload.get(k) is not None for k in (
                    "candidate_formula", "calc_formula", "candidate_smiles", "smiles"))
                if not has_candidate:
                    for key in ("candidate_formula", "calc_formula", "candidate_smiles", "smiles"):
                        value = getattr(args, key, None)
                        if value is not None:
                            kwargs[key] = value
                            break
            else:
                kwargs = {
                    "observed_formula": payload.get("observed_formula"),
                    "candidate_formula": payload.get("candidate_formula"),
                    "candidate_smiles": payload.get("candidate_smiles"),
                    "smiles": payload.get("smiles"),
                    "calc_formula": payload.get("calc_formula"),
                }
                if kwargs["observed_formula"] is None and args.observed_formula is not None:
                    kwargs["observed_formula"] = args.observed_formula
                has_candidate = any(kwargs.get(k) is not None for k in (
                    "candidate_formula", "calc_formula", "candidate_smiles", "smiles"))
                if not has_candidate:
                    for key in ("candidate_formula", "calc_formula", "candidate_smiles", "smiles"):
                        value = getattr(args, key, None)
                        if value is not None:
                            kwargs[key] = value
                            break
            return p6_tools.formula_delta(**kwargs)
        return _run_batch(items, one)
    if args.observed_formula is None:
        raise CliError("BAD_ARGS", "--observed-formula is required")
    cand_smiles = args.smiles if args.smiles is not None else args.candidate_smiles
    if args.candidate_formula is None and args.calc_formula is None and cand_smiles is None:
        raise CliError("BAD_ARGS", "formula-delta requires --candidate-formula/--calc-formula or --smiles")
    return p6_tools.formula_delta(args.observed_formula, args.candidate_formula,
                                  smiles=cand_smiles, calc_formula=args.calc_formula)

def _bridge_smiles_value(value):
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        for key in ("smiles", "candidate_smiles", "target_smiles", "canonical_smiles", "input_smiles"):
            if isinstance(value.get(key), str):
                return value[key]
    if isinstance(value, (list, tuple)) and len(value) == 1 and isinstance(value[0], str):
        return value[0]
    return None

def _cmd_bridge_check(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            cand = _bridge_smiles_value(item.get("candidate"))
            if cand is None or not cand.strip():
                cand = _bridge_smiles_value(item.get("candidate_smiles"))
            if cand is None or not cand.strip():
                cand = _bridge_smiles_value(item.get("smiles"))
            tgt = _bridge_smiles_value(item.get("target"))
            if tgt is None or not tgt.strip():
                tgt = _bridge_smiles_value(item.get("target_smiles"))
            if not isinstance(cand, str) or not cand.strip():
                raise CliError("BAD_ARGS", "candidate (or candidate_smiles / candidate.smiles) is required")
            if not isinstance(tgt, str) or not tgt.strip():
                raise CliError("BAD_ARGS", "target (or target_smiles / target.smiles) is required")
            return p6_tools.bridge_check(cand, tgt)
        return _run_batch(items, one)
    if args.candidate is None or args.target is None:
        raise CliError("BAD_ARGS", "--candidate and --target are required")
    return p6_tools.bridge_check(args.candidate, args.target)

def _cmd_abbrev_library(args):
    fmt = (getattr(args, "format", None) or "json").lower()
    query = args.query
    entries = p6_tools.list_abbrevs(query=query)
    total = len(p6_tools.ORGANIC_ABBREV_LIBRARY)
    if fmt == "compact":
        keep = ("name", "expansion", "fragment", "category", "aliases", "needs_context", "abbrev")
        entries = [{k: e.get(k) for k in keep} for e in entries]
    return {
        "format": fmt,
        "query": query,
        "count": len(entries),
        "total": total,
        "concrete_total": sum(1 for e in p6_tools.ORGANIC_ABBREV_LIBRARY if e.get("fragment")),
        "context_only_total": sum(1 for e in p6_tools.ORGANIC_ABBREV_LIBRARY if e.get("needs_context")),
        "entries": entries,
    }
