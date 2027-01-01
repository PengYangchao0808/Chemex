"""ChemEx P6-C single-page blind review tool (build / serve / status).

This tool prepares a blind human review round for the isolated P6-C state:

* 25 GREEN machine-pass reactions sampled at random (all GREEN when fewer than
  25 exist; sample_size < 25 is reported explicitly, never padded), plus
* 12 high-risk reactions (stereo_flag / STEREO_FLAG, INFERRED_BRIDGED,
  multi-step via/skipped intermediates, W2023 T1-03/07/08, W309 30e/30f/39/40/1),
  filled from remaining GREEN/YELLOW with an explicit fill reason.

The random and high-risk layers are disjoint.  The served packet is sanitised:
it never exposes triage light, machine_pass, layer assignment or selection
reasons, so the reviewer is not anchored by the machine conclusion.

Commands (run from the workspace root that contains the chemex package)::

    python -m chemex.scripts.p6c_blind_review --build
    python -m chemex.scripts.p6c_blind_review --serve --port 8765
    python -m chemex.scripts.p6c_blind_review --status

Defaults: state root data/reactions/p6c_state/skills, output directory
data/reactions/p6c_state/blind_review_all10.  --serve binds loopback only.

Guarantees / boundaries
------------------------
* Read-only on P6-C state: only state.json files are read; state is never
  written.  No production database or production export is opened or written.
* Only the blind_review output directory is written (refused if it lies inside
  a state root or protected production/code directory).
* --serve binds a loopback address only (127.0.0.1 / localhost / ::1);
  /api/save only writes answers.json / gold.json / sample.json /
  highrisk_sample.json in that output directory.
* The tool never unlocks state and never signs human_confirmed.

Answer semantics (error_code 1-5)
---------------------------------
    1  全对                  verdict=correct  human_blind_result=correct    structure correct=True
    2  骨架或官能团错         verdict=wrong    human_blind_result=incorrect  structure correct=False
    3  立体构型错             verdict=wrong    human_blind_result=incorrect  structure correct=False
    4  跳步中间体错           verdict=wrong    human_blind_result=incorrect  structure correct=False
    5  条件/产率错            verdict=wrong    human_blind_result=unsure     structure correct=True

Design notes for exports consumed by chemex.p6_gate / p6_acceptance:

* answers.json  : list of answered cards in manifest order (orphan answers from
  an older manifest are preserved but not exported).
* gold.json     : list of structure gold records, two per answered card (roles
  reactant and product), accepted by p6_gate.compute_structure_accuracy_from_gold
  and `p6_acceptance --gold`.  Code 5 is a conditions/yield error only, so the
  structures stay correct=True in gold.  Codes 2/3/4 mark both structure slots
  of the card incorrect (conservative: the UI has no per-slot correction).
  Both layers are included in gold; every record carries its layer.
* sample.json   : list for `p6_acceptance --sample`; only answered RANDOM-layer
  machine-pass (GREEN) cards.  Error codes 2/3/4 map to incorrect, code 1 to
  correct and code 5 to unsure.  p6_gate counts unsure conservatively inside
  effective_false_pass_count = false_pass_count + unsure_count, but code 5 is
  not a structural false pass.  Skipped cards are not written into the sample
  and therefore reduce sample_size (p6_gate fails closed below 20).
* highrisk_sample.json : the same shape for answered HIGH-RISK cards only; it
  is never mixed into the random-layer false-pass rate.
"""
from __future__ import annotations

import argparse
import ipaddress
import sys
from collections.abc import Sequence
from pathlib import Path
from urllib.parse import urlsplit

from chemex import paths
from chemex.engine.blind_sample import (
    DEFAULT_HIGHRISK_N, DEFAULT_RANDOM_N, DEFAULT_SEED, GREEN, RED, YELLOW,
    classify_blind_unit, formula_diff, highrisk_flags, select_cards,
)
from chemex.workbench.blind_review import (
    DEFAULT_OUT_DIR, DEFAULT_STATE_ROOT, ERROR_CODE_LABELS, EXPORTS_SCHEMA,
    HUMAN_RESULT_BY_CODE, MANIFEST_SCHEMA, PACKET_SCHEMA, STRUCTURE_CORRECT_BY_CODE,
    TEMPLATE_PATH, VERDICT_BY_CODE, SaveError, build_review, compute_exports,
    guard_out_dir, load_answers_file, load_manifest, packet_for_client, save_answer,
    status_info, summarize_hrms, validate_answer_item,
)

ROOT = paths.ROOT
DEFAULT_PORT = 8765
DEFAULT_HOST = "127.0.0.1"
_LOOPBACK_HOSTNAMES = {"127.0.0.1", "localhost", "::1"}

# Compatibility aliases for older in-repo callers/tests; new code uses the public names.
_classify_unit = classify_blind_unit
_highrisk_flags = highrisk_flags
_load_manifest = load_manifest
_load_answers_file = load_answers_file
_validate_answer_item = validate_answer_item

# ---------------------------------------------------------------------------
# CLI-only networking / loopback guard; HTTP itself is delegated to workbench.editor.
# ---------------------------------------------------------------------------

def validate_loopback_host(host: str | None) -> str:
    """Return a bindable loopback host or raise ValueError."""
    raw = (host or "").strip()
    if not raw:
        raise ValueError("loopback host required (127.0.0.1, localhost or ::1)")
    low = raw.lower()
    if low == "localhost":
        return "127.0.0.1"
    if low.startswith("[") and low.endswith("]"):
        low = low[1:-1]
    try:
        addr = ipaddress.ip_address(low)
    except ValueError as exc:
        raise ValueError(f"--host must be a loopback address (127.0.0.1, localhost or ::1); got {host!r}") from exc
    if not addr.is_loopback:
        raise ValueError(f"--host must be a loopback address; refusing non-loopback bind {host!r}")
    return str(addr)

def _hostname_is_loopback(hostname: str | None) -> bool:
    if not hostname:
        return False
    h = hostname.strip().lower()
    if h in _LOOPBACK_HOSTNAMES:
        return True
    try:
        return ipaddress.ip_address(h).is_loopback
    except ValueError:
        return False


def _host_header_allowed(host_header: str | None) -> bool:
    if not host_header:
        return True
    try:
        parsed = urlsplit("//" + host_header.strip())
    except ValueError:
        return False
    return _hostname_is_loopback(parsed.hostname)


def _origin_allowed(origin: str | None) -> bool:
    if not origin:
        return True
    try:
        parsed = urlsplit(origin.strip())
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and _hostname_is_loopback(parsed.hostname)

def make_server(out_dir: str | Path, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *, quiet: bool = True, v23_store: str | Path | None = None, snapshot=None, catalog=None, windows=None, host_root=None, collab_token: str | None = None, secure_cookies: bool = False):
    """Create a loopback-only (or token-guarded LAN) blind-review HTTP server."""
    from chemex.workbench import collab
    tok = collab_token if collab_token is not None else __import__("os").environ.get("CHEMEX_COLLAB_TOKEN")
    host_norm = collab.validate_bind_host(host, tok) if tok else validate_loopback_host(host)
    port_i = int(port)
    if port_i < 0 or port_i > 65535:
        raise ValueError("--port must be between 0 and 65535")
    from chemex.workbench.editor import make_server as workbench
    kwargs = {"host": host_norm, "collab_token": tok, "secure_cookies": secure_cookies}
    if snapshot:
        return workbench(ROOT / "data" / "reactions", port=port_i, blind_dir=out_dir,
                         v23_dir=v23_store, snapshot=snapshot, catalog=catalog,
                         windows=windows, host_root=host_root, **kwargs)[0]
    if v23_store is not None:
        v23_path = Path(v23_store).expanduser().resolve()
        out = Path(out_dir).expanduser().resolve() if out_dir else None
        return workbench(ROOT / "data" / "reactions", port=port_i, blind_dir=out, v23_dir=v23_path, **kwargs)[0]
    out = Path(out_dir).expanduser().resolve()
    if not (out / "blind_packet.json").is_file() or not (out / "index.html").is_file():
        raise FileNotFoundError(f"blind review not built in {out}; run --build first")
    return workbench(ROOT / "data" / "reactions", port=port_i, blind_dir=out, **kwargs)[0]


def run_server(out_dir: str | Path, host: str = DEFAULT_HOST, port: int = DEFAULT_PORT, *, quiet: bool = False, v23_store: str | Path | None = None, **mount) -> int:
    server = make_server(out_dir, host, port, quiet=quiet, v23_store=v23_store, **mount)
    addr = server.server_address
    bind_host = str(addr[0])
    bind_port = int(addr[1])
    url_host = f"[{bind_host}]" if ":" in bind_host else bind_host
    if mount.get("snapshot"):
        print(f"ChemEx snapshot workbench: http://{url_host}:{bind_port}/snapshot", flush=True)
    elif v23_store is not None:
        url = f"http://{url_host}:{bind_port}/?review=0&v23=1"
        print(f"ChemEx v2.3 unified review workbench: {url}")
        print(f"v2.3 store: {Path(v23_store).expanduser().resolve()}")
        print("loopback only; verdicts persist ONLY to v23_human_verdicts.json (production DB & legacy answers.json untouched); Ctrl+C to stop.")
    else:
        url = f"http://{url_host}:{bind_port}/blind"
        print(f"ChemEx P6-C blind review: {url}")
        print(f"output dir: {Path(out_dir).expanduser().resolve()}")
        print("loopback only; answers persist via /api/save into the output dir; Ctrl+C to stop.")
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\nstopped.")
    finally:
        server.server_close()
    return 0

# ---------------------------------------------------------------------------
# CLI status / argument parsing (all build/save/export logic is in workbench).
# ---------------------------------------------------------------------------

def status_main(out_dir: str | Path) -> int:
    try:
        info = status_info(out_dir)
    except (SaveError, ValueError, OSError) as exc:
        print(f"p6c_blind_review status error: {exc}", file=sys.stderr)
        return 2
    prog = info["progress"]
    lines = [
        f"P6-C 盲检状态  out={info['out_dir']}",
        f"packet_id={info['packet_id']}  seed={info['seed']}  总数={info['total']}",
        f"已答: {info['answered']} / {info['total']}   未答: {info['unanswered']}",
        f"随机层已答: {prog['random_answered']}/{prog['random_total']} (sample_size={prog['sample_size']}, 需 >=20 才满足 p6_gate 最小样本)",
        f"高危层已答: {prog['highrisk_answered']}/{prog['highrisk_total']} (单独导出 highrisk_sample.json，不计入随机层假通过率)",
    ]
    err_counts = prog.get("error_code_counts") or {}
    if err_counts:
        lines.append("答案分布(error_code): " + ", ".join(f"{k}={v}" for k, v in err_counts.items()))
    if prog.get("orphans"):
        lines.append(f"孤立答案(不在当前 manifest): {prog['orphans']}")
    lines.append("已答条目:" if info["answered_ids"] else "已答条目: (无)")
    for item in info["answered_items"]:
        note = f" note={item['note']!r}" if item.get("note") else ""
        lines.append(f"  - {item['reaction_id']} [{item['layer']}] code={item['error_code']} {item['verdict']}{note}")
    lines.append("未答条目:" if info["unanswered_ids"] else "未答条目: (无)")
    for rid in info["unanswered_ids"]:
        lines.append(f"  - {rid}")
    if info.get("acceptance_command"):
        lines.append("验收命令: " + str(info["acceptance_command"]))
    print("\n".join(lines))
    return 0

def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m chemex.scripts.p6c_blind_review",
        description=("ChemEx P6-C single-page blind review: --build packet, --serve loopback page, --status progress. "
                     "Read-only on P6-C state; never writes production or signs human_confirmed."),
    )
    parser.add_argument("--build", action="store_true", help="read P6-C state and build blind_packet.json + index.html + images (idempotent; existing answers preserved)")
    parser.add_argument("--serve", action="store_true", help="serve the built page on loopback (auto-builds if missing); saves answers via /api/save")
    parser.add_argument("--status", action="store_true", help="show answered / unanswered progress for the built blind review")
    parser.add_argument("--state-root", "--state-dir", dest="state_root", action="append", default=None,
                        help="P6-C state root or paper state dir (repeatable; default: data/reactions/p6c_state/skills)")
    parser.add_argument("--out", default=None, help="blind review output directory (default: data/reactions/p6c_state/blind_review_all10)")
    parser.add_argument("--v23-store", default=None, help="mount an isolated v2.3 review store (e.g. .cache/chemex/v23_review); writes only v23_human_verdicts.json")
    parser.add_argument("--snapshot", help="mount a verified snapshot folder or directory containing current.json")
    parser.add_argument("--catalog", help="registered local PDF catalog for snapshot evidence")
    parser.add_argument("--windows", help="navigation windows bound to this snapshot ID")
    parser.add_argument("--host-root", help="isolated host paper ledgers under .cache/chemex")
    parser.add_argument("--host", default=DEFAULT_HOST, help="bind host: loopback by default; non-loopback requires --collab-token")
    parser.add_argument("--collab-token", default=None, help="enable collaborator login/claims/locks (or set CHEMEX_COLLAB_TOKEN, >=12 chars)")
    parser.add_argument("--secure-cookies", action="store_true", help="mark session cookies Secure (use behind HTTPS reverse proxy/tunnel)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="loopback port (default 8765; 0 picks a free port)")
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"random seed for sampling (default {DEFAULT_SEED})")
    parser.add_argument("--random-n", type=int, default=DEFAULT_RANDOM_N, help=f"random GREEN sample target (default {DEFAULT_RANDOM_N})")
    parser.add_argument("--highrisk-n", type=int, default=DEFAULT_HIGHRISK_N, help=f"high-risk layer target (default {DEFAULT_HIGHRISK_N})")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    if not (args.build or args.serve or args.status):
        parser.error("one of --build, --serve or --status is required")
    if args.port < 0 or args.port > 65535:
        parser.error("--port must be between 0 and 65535")
    if args.random_n < 0 or args.highrisk_n < 0:
        parser.error("--random-n and --highrisk-n must be non-negative")
    state_roots = list(args.state_root) if args.state_root else [str(DEFAULT_STATE_ROOT)]
    out_dir = Path(args.out).expanduser() if args.out else DEFAULT_OUT_DIR
    try:
        from chemex.workbench import collab as _collab
        tok = args.collab_token if args.collab_token is not None else __import__("os").environ.get("CHEMEX_COLLAB_TOKEN")
        host = _collab.validate_bind_host(args.host, tok) if (args.serve and tok) else (validate_loopback_host(args.host) if args.serve else None)
        if args.build:
            summary = build_review(state_roots, out_dir, seed=args.seed, random_n=args.random_n, highrisk_n=args.highrisk_n)
            rnd = summary["random"]
            hr = summary["highrisk"]
            print(f"[build] out={summary['out_dir']} packet_id={summary['packet_id']} total={summary['total']}")
            print(f"        随机层 {rnd['sample_size']}/{rnd['requested']} (GREEN population={rnd['green_population']}, shortfall={rnd['shortfall']})")
            print(f"        高危层 {hr['sample_size']}/{hr['requested']} (flagged={hr['flagged_selected']}, fillers={hr['fillers_selected']}, shortfall={hr['shortfall']})")
            if summary["warnings"]:
                for w in summary["warnings"][:20]:
                    print(f"        warning: {w}")
            print(f"        已答保留: {summary['answers_loaded']} 条; exports refreshed={summary['exports_refreshed']}")
            print(f"        验收命令: {summary['acceptance_command']}")
        if args.serve:
            assert host is not None
            collab_kw = {"collab_token": tok, "secure_cookies": args.secure_cookies}
            if args.snapshot:
                return run_server(out_dir, host, args.port, v23_store=args.v23_store,
                                  snapshot=args.snapshot, catalog=args.catalog,
                                  windows=args.windows, host_root=args.host_root, **collab_kw)
            if args.v23_store:
                run_server(out_dir, host, args.port, v23_store=args.v23_store, **collab_kw)
                return 0
            resolved_out = Path(out_dir).expanduser().resolve()
            if not (resolved_out / "blind_packet.json").is_file() or not (resolved_out / "index.html").is_file():
                summary = build_review(state_roots, out_dir, seed=args.seed, random_n=args.random_n, highrisk_n=args.highrisk_n)
                print(f"[build] out={summary['out_dir']} packet_id={summary['packet_id']} total={summary['total']}")
            run_server(out_dir, host, args.port, **collab_kw)
            return 0
        if args.status:
            return status_main(out_dir)
        return 0
    except (FileNotFoundError, ValueError, SaveError, OSError) as exc:
        print(f"p6c_blind_review: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
