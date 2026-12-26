from __future__ import annotations
import argparse
from chemex.tools import cache
from chemex.tools import candidate_store as candidates
from chemex.tools import hrms
from chemex.tools import formula as p6_tools
from chemex.engine import step_tools as p6c_tools, mcs_batch
from chemex.tools.tool_cli import (
    CliError,
    DEFAULT_KETCHER_DIR,
    _Parser,
    _cmd_hrms,
    _cmd_inspect,
    _cmd_ocsr,
    _cmd_opsin,
    _cmd_render,
    _cmd_verify,
    _emit,
    _load_batch,
    _run_batch,
)
from chemex.tools.candidate_cli import (
    _cmd_save,
)
from chemex.tools.render import (
    _cmd_render_mol,
)
from chemex.tools.commands import (
    _cmd_abbrev_library,
    _cmd_bridge_check,
    _cmd_formula_delta,
)


# 12. P6-C: diff-endpoints / stereo-audit / step-verify --batch
def _cmd_diff_endpoints(args):
    if args.batch is not None:
        items = _load_batch(args.batch)

        def endpoints(item):
            return (item.get("start_smiles") or item.get("start") or item.get("prev_smiles"),
                    item.get("end_smiles") or item.get("end") or item.get("next_smiles"))

        requests = [p6c_tools.diff_request(*endpoints(item)) if isinstance(item, dict) else None
                    for item in items]
        patterns, metrics = mcs_batch.resolve(requests)

        def one(i, item):
            return p6c_tools.diff_endpoints(*endpoints(item), patterns=patterns)
        return dict(_run_batch(items, one), mcs_metrics=metrics)
    if not args.start_smiles or not args.end_smiles:
        raise CliError("BAD_ARGS", "--start-smiles and --end-smiles are required")
    return p6c_tools.diff_endpoints(args.start_smiles, args.end_smiles)


def _cmd_stereo_audit(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        def one(i, item):
            return p6c_tools.stereo_audit(item.get("smiles"), item.get("text") or item.get("stereo_text"))
        return _run_batch(items, one)
    if not args.smiles:
        raise CliError("BAD_ARGS", "--smiles is required")
    return p6c_tools.stereo_audit(args.smiles, args.text)

def _cmd_step_verify(args):
    if args.batch is not None:
        items = _load_batch(args.batch)
        patterns, metrics = mcs_batch.resolve(p6c_tools.step_request(item) for item in items)
        def one(i, item):
            return p6c_tools.step_verify(item, patterns=patterns)
        return dict(_run_batch(items, one), mcs_metrics=metrics)
    item = {"prev_smiles": args.prev_smiles, "next_smiles": args.next_smiles,
            "reaction_type": args.reaction_type, "reagents": args.reagents or [],
            "site_hint": args.site_hint, "text": args.text,
            "target_smiles": args.target_smiles, "is_terminal": bool(args.is_terminal)}
    return p6c_tools.step_verify(item)


def _cmd_analyze(args):
    from chemex.tools.chem import analyze_reaction_general

    def one(_, item):
        if not isinstance(item, dict):
            raise CliError("BAD_ARGS", "Expected reaction object")
        left = item.get("reaction") or item.get("reactants")
        result = analyze_reaction_general(left, item.get("products"),
                                          allow_retro_template=bool(args.template))
        if not result["ok"]:
            raise CliError(result["status"], result["error"])
        if args.full:
            return result
        keys = ("ok", "status", "mapping_source", "mapping_coverage", "formed_bonds",
                "broken_bonds", "formed_ring_sizes", "bond_order_changes", "flags", "warnings")
        return {key: result.get(key) for key in keys}

    if args.batch is not None:
        return _run_batch(_load_batch(args.batch), one)
    return one(0, {"reaction": args.reaction})


def _build_parser():
    p = _Parser(prog="python -m chemex.tool_cli", description="Stateless deterministic ChemEx tools; each command prints one JSON object.")
    sp = p.add_subparsers(dest="command", required=True, parser_class=_Parser)
    s = sp.add_parser("inspect-pdf"); s.add_argument("--pdf"); s.add_argument("--batch"); s.add_argument("--si-pdf"); s.add_argument("--cache-dir"); s.set_defaults(func=_cmd_inspect)
    s = sp.add_parser("render-crop"); s.add_argument("--pdf"); s.add_argument("--page", type=int); s.add_argument("--bbox"); s.add_argument("--zoom", type=float, default=2.5); s.add_argument("--out"); s.add_argument("--batch"); s.set_defaults(func=_cmd_render)
    s = sp.add_parser("ocsr"); s.add_argument("--image"); s.add_argument("--cache-db"); s.add_argument("--batch"); s.set_defaults(func=_cmd_ocsr)
    s = sp.add_parser("verify-chem"); s.add_argument("--smiles"); s.add_argument("--abbrev", action="append", default=[]); s.add_argument("--reactants"); s.add_argument("--batch"); s.set_defaults(func=_cmd_verify)
    s = sp.add_parser("opsin"); s.add_argument("--name"); s.add_argument("--timeout", type=float, default=5.0); s.add_argument("--cache-db"); s.add_argument("--batch"); s.set_defaults(func=_cmd_opsin)
    s = sp.add_parser("check-hrms"); s.add_argument("--smiles"); s.add_argument("--observed-mz", type=float); s.add_argument("--adduct", default="[M+H]+"); s.add_argument("--observed-formula"); s.add_argument("--calcd-mz", type=float); s.add_argument("--ppm-tol", type=float, default=5.0); s.add_argument("--marginal-ppm", type=float, default=10.0); s.add_argument("--no-isotopes", dest="match_isotopes", action="store_false", default=True); s.add_argument("--include-isotope-extensions", action="store_true", default=False); s.add_argument("--no-electron-correction", dest="electron_correction", action="store_false", default=True); s.add_argument("--cache-db"); s.add_argument("--batch"); s.set_defaults(func=_cmd_hrms)
    s = sp.add_parser("render-mol"); s.add_argument("--smiles"); s.add_argument("--out"); s.add_argument("--compare-crop"); s.add_argument("--align-template"); s.add_argument("--rotate", type=float, default=0.0); s.add_argument("--flip-x", action="store_true"); s.add_argument("--flip-y", action="store_true"); s.add_argument("--label"); s.add_argument("--renderer", default="ketcher"); s.add_argument("--ketcher-dir", default=str(DEFAULT_KETCHER_DIR)); s.add_argument("--batch"); s.set_defaults(func=_cmd_render_mol)
    s = sp.add_parser("save-candidate"); s.add_argument("--db", required=True); s.add_argument("--input"); s.add_argument("--batch"); s.set_defaults(func=_cmd_save)
    s = sp.add_parser("formula-delta", help="exact element delta (observed - candidate) with chemistry hints")
    s.add_argument("--observed-formula"); s.add_argument("--candidate-formula"); s.add_argument("--calc-formula"); s.add_argument("--smiles"); s.add_argument("--candidate-smiles"); s.add_argument("--batch"); s.set_defaults(func=_cmd_formula_delta)
    s = sp.add_parser("bridge-check", help="dual-anchor structure closure with RDKit stereo checks")
    s.add_argument("--candidate"); s.add_argument("--target"); s.add_argument("--batch"); s.set_defaults(func=_cmd_bridge_check)
    s = sp.add_parser("abbrev-library", help="searchable organic abbreviation / protecting-group library")
    s.add_argument("--query"); s.add_argument("--batch"); s.add_argument("--format", choices=["json", "compact"], default="json"); s.set_defaults(func=_cmd_abbrev_library)
    s = sp.add_parser("diff-endpoints", help="RDKit MCS endpoint differ: locked core, formula/functional-group/stereo changes")
    s.add_argument("--start-smiles"); s.add_argument("--end-smiles"); s.add_argument("--batch"); s.set_defaults(func=_cmd_diff_endpoints)
    s = sp.add_parser("stereo-audit", help="RDKit stereo completeness audit (unassigned centers/double bonds + text hints)")
    s.add_argument("--smiles"); s.add_argument("--text"); s.add_argument("--batch"); s.set_defaults(func=_cmd_stereo_audit)
    s = sp.add_parser("step-verify", help="RDKit step-wise verification: valence, stereo lock, transformation rule, stereo audit, endpoint closure")
    s.add_argument("--prev-smiles"); s.add_argument("--next-smiles"); s.add_argument("--reaction-type"); s.add_argument("--reagents", nargs="*")
    s.add_argument("--site-hint", nargs="*"); s.add_argument("--text"); s.add_argument("--target-smiles"); s.add_argument("--is-terminal", action="store_true"); s.add_argument("--batch"); s.set_defaults(func=_cmd_step_verify)
    s = sp.add_parser("analyze-reaction", help="RDKit graph differences on supplied endpoints")
    source = s.add_mutually_exclusive_group(required=True)
    source.add_argument("--reaction")
    source.add_argument("--batch")
    s.add_argument("--full", action="store_true")
    s.add_argument("--template", action="store_true", help="try a matching retro template first")
    s.set_defaults(func=_cmd_analyze)
    return p

def main(argv=None):
    try:
        args = _build_parser().parse_args(argv)
        if args.func in (_cmd_inspect, _cmd_abbrev_library) and args.batch is not None:
            def run_item(_, item):
                values = vars(args).copy()
                for key in ("pdf", "si_pdf", "cache_dir", "query", "format"):
                    if key in values and key in item:
                        values[key] = item[key]
                values["batch"] = None
                return args.func(argparse.Namespace(**values))
            result = _run_batch(_load_batch(args.batch), run_item)
        else:
            if args.func is _cmd_inspect and not args.pdf:
                raise CliError("BAD_ARGS", "--pdf or --batch required")
            result = args.func(args)
        _emit(result)
        return 0
    except (CliError, p6_tools.P6ToolError) as exc:
        _emit({"error_code": exc.code, "message": str(exc), **exc.extra}); return 1
    except Exception as exc:
        _emit({"error_code": type(exc).__name__.upper(), "message": str(exc)}); return 1
