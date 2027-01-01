from __future__ import annotations
import argparse, json, os, sys
from pathlib import Path
from . import __version__, review, store
def _print_json(value) -> None: print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chemex", description="ChemEx P6-C: review and freeze reactions")
    p.add_argument("--version", action="version", version=__version__); sub = p.add_subparsers(dest="command", required=True)
    ed = sub.add_parser("editor", help="run the loopback human review workbench (user-started only)")
    ed.add_argument("--rxn", default=None); ed.add_argument("--port", type=int, default=8765); ed.add_argument("--data-dir", default="data/reactions")
    ed.add_argument("--vault-dir", default=None); ed.add_argument("--ketcher-dir", default=None); ed.add_argument("--no-browser", action="store_true")
    ed.add_argument("--snapshot", default=None, help="optional unified snapshot directory for /snapshot preview queue")
    ed.add_argument("--catalog", default=None, help="optional catalog.json path for /snapshot PDF crops")
    ed.add_argument("--windows", default=None, help="optional navigation windows.json path for /snapshot")
    ed.add_argument("--host-root", default=None, help="optional isolated host-agent root for /snapshot draft overlay")
    ed.add_argument("--state-dir", default=None, help="P6-C review state root (default: data/unified_reactions when present; env CHEMEX_P6C_STATE_DIR also works)")
    ed.add_argument("--v23-store", default=None, help="optional isolated v2.3 gold review store (default: .cache/chemex/v23_review when present)")
    c = sub.add_parser("cards", help="re-project current DB rows to read-only Obsidian cards")
    c.add_argument("--data-dir", default="data/reactions"); c.add_argument("--vault-dir", default=None)
    nt = sub.add_parser("note", help="create or target-update the Obsidian workbench host note and scoped snippet")
    nt.add_argument("--vault-dir", default="vault")
    nt.add_argument("--port", type=int, default=8765)
    nt.add_argument("--replace-body", action="store_true", help="migrate the legacy generated workbench note body to the compact template")
    st = sub.add_parser("status", help="show compact database/card status"); st.add_argument("--data-dir", default="data/reactions")
    ex = sub.add_parser("export", help="atomically export only human_confirmed rows")
    ex.add_argument("--out", required=True); ex.add_argument("--data-dir", default="data/reactions")
    au = sub.add_parser("autostart", help="install/uninstall/status current-user silent pythonw logon autostart")
    au.add_argument("action", choices=["install", "uninstall", "status"]); au.add_argument("--workspace", default=None); au.add_argument("--port", type=int, default=8765)
    si = sub.add_parser("skill-init", help="Initialize or resume a P6-C ledger")
    si.add_argument("--paper", required=True); si.add_argument("--no-legacy-structure-cache", action="store_true", dest="no_legacy_structure_cache")
    si.add_argument("--force", action="store_true"); si.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    si.add_argument("--p6c", action="store_true", help="P6-C strict mode: require reaction_outcome, step-verify, crop/visual provenance, forbid via/skipped shortcuts")
    sn = sub.add_parser("skill-next", help="emit the deterministic next batch of agent tasks")
    sn.add_argument("--paper", required=True); sn.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    sc = sub.add_parser("skill-commit", help="validate + apply a structured agent payload; prints result + next")
    sc.add_argument("--paper", required=True); sc.add_argument("--payload", required=True); sc.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    sa = sub.add_parser("skill-audit-view", help="concise incremental audit summary + review-workbench artifacts")
    sa.add_argument("--paper", required=True); sa.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    for command in (si, sn, sc, sa):
        command.add_argument("--mode", choices=("legacy","recursive"), default="legacy")
    for command in (sn, sa):
        command.add_argument("--cursor", type=int, default=0)
        command.add_argument("--limit", type=int, default=20)
        command.add_argument("--since", type=int, default=-1)
        command.add_argument("--focus", help="experiment, group or node ID")
    tl = sub.add_parser("tool", help="run offline parallel deterministic tools for the host agent")
    tl.add_argument("tool_args", nargs=argparse.REMAINDER)
    return p
def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if raw and raw[0] == "tool":
        from .engine.host_cli import main as tool_main
        return tool_main(raw[1:])
    args = build_parser().parse_args(raw)
    if args.command.startswith("skill-"):
        from . import skill_state
        try:
            if args.mode == "recursive":
                from .engine.recursive import run
                if getattr(args, "force", False):
                    raise skill_state.SkillError("FORCE_FORBIDDEN", "Choose a fresh isolated root")
                body = None
                if args.command == "skill-commit":
                    raw = sys.stdin.read() if args.payload == "-" else Path(args.payload).read_text("utf-8-sig")
                    body = json.loads(raw)
                options = {k: vars(args)[k] for k in ("cursor","limit","since","focus") if k in vars(args)}
                result = run(args.command, args.paper, state_root=args.state_root, body=body, **options)
                print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
                return 0 if result["ok"] else 1
            if args.command == "skill-init":
                result = skill_state.skill_init(args.paper, no_legacy_structure_cache=True, force=bool(args.force), state_root=args.state_root)
            elif args.command == "skill-next":
                result = skill_state.skill_next(args.paper, state_root=args.state_root)
            elif args.command == "skill-commit":
                result = skill_state.skill_commit(args.paper, args.payload, state_root=args.state_root)
            else:
                result = skill_state.skill_audit_view(args.paper, state_root=args.state_root)
            _print_json(result); return 0
        except skill_state.SkillError as exc:
            _print_json({"ok": False, "schema": skill_state.SCHEMA, "command": args.command, "paper": getattr(args, "paper", None), "error_code": exc.code, "message": exc.message, **exc.detail}); return 1
        except Exception as exc:
            _print_json({"ok": False, "schema": skill_state.SCHEMA, "command": args.command, "paper": getattr(args, "paper", None), "error_code": type(exc).__name__.upper(), "message": f"{type(exc).__name__}: {exc}"}); return 1
    try:
        if args.command == "cards":
            paths = review.export_cards(args.data_dir, args.vault_dir); _print_json({"cards": [str(p) for p in paths], "count": len(paths)}); return 0
        if args.command == "note":
            from .workbench_note import ensure_workbench_note
            result = ensure_workbench_note(args.vault_dir, port=args.port, replace_body=args.replace_body)
            _print_json(result); return 0
        if args.command == "status":
            conn = store.connect(args.data_dir)
            try:
                counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("documents", "series", "reactions", "evidence", "reviews")}
                statuses = {r[0]: r[1] for r in conn.execute("SELECT review_status, COUNT(*) FROM reactions GROUP BY review_status")}
                view_count = conn.execute("SELECT COUNT(*) FROM v_reactions_v1").fetchone()[0]; journal = conn.execute("PRAGMA journal_mode").fetchone()[0]
            finally: conn.close()
            _print_json({"tables": counts, "review_status": statuses, "v_reactions_v1": view_count, "journal_mode": journal}); return 0
        if args.command == "editor":
            from .editor import serve_editor
            if args.state_dir:
                os.environ["CHEMEX_P6C_STATE_DIR"] = args.state_dir
            return serve_editor(
                args.data_dir, args.vault_dir, rxn=args.rxn, port=args.port,
                open_browser=not args.no_browser, legacy_dir=args.ketcher_dir,
                snapshot=args.snapshot, catalog=args.catalog, windows=args.windows,
                host_root=args.host_root, v23_store=args.v23_store,
            )
        if args.command == "export": _print_json(review.export_verified(args.data_dir, args.out)); return 0
        if args.command == "autostart":
            from . import autostart
            result = autostart.install(args.workspace, args.port) if args.action == "install" else autostart.uninstall() if args.action == "uninstall" else autostart.status()
            _print_json(result); return 0
    except Exception as exc:
        print(f"chemex: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2 if not isinstance(exc, (FileNotFoundError, ValueError, PermissionError)) else 1
    return 0
