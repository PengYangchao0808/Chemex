from __future__ import annotations
import argparse, json, sys
from pathlib import Path
from . import __version__, review, store
from .extract import PROMPT_VERSION, run_extract
def _print_json(value) -> None: print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))
def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="chemex", description="ChemEx V1.1: extract, review and freeze reactions")
    p.add_argument("--version", action="version", version=__version__); sub = p.add_subparsers(dest="command", required=True)
    e = sub.add_parser("extract", help="parse/cache PDFs and extract reaction drafts"); inp = e.add_mutually_exclusive_group(required=True)
    inp.add_argument("--pdf-dir", help="folder containing main/SI PDFs"); inp.add_argument("--manifest", help="document_manifest.jsonl")
    e.add_argument("--data-dir", default="02_reactions"); e.add_argument("--tier", type=int, choices=[1, 2], default=1)
    e.add_argument("--scope", default=None); e.add_argument("--prompt-version", default=PROMPT_VERSION)
    e.add_argument("--draft-file", default=None, help="curated or LLM JSON draft output"); e.add_argument("--no-cards", action="store_true")
    e.add_argument("--extractor", choices=["heuristic", "legacy-auto"], default="heuristic", help="auto extraction provider when no draft file is given")
    e.add_argument("--parser", choices=["pymupdf", "docling"], default="pymupdf", help="PDF parsing backend: legacy PyMuPDF cache (default) or Docling DocumentAssets in the single .venv")
    ed = sub.add_parser("editor", help="run the loopback human review workbench (user-started only)")
    ed.add_argument("--rxn", default=None); ed.add_argument("--port", type=int, default=8765); ed.add_argument("--data-dir", default="02_reactions")
    ed.add_argument("--vault-dir", default=None); ed.add_argument("--ketcher-dir", default=None); ed.add_argument("--no-browser", action="store_true")
    c = sub.add_parser("cards", help="re-project current DB rows to read-only Obsidian cards")
    c.add_argument("--data-dir", default="02_reactions"); c.add_argument("--vault-dir", default=None)
    nt = sub.add_parser("note", help="create or target-update the Obsidian workbench host note and scoped snippet")
    nt.add_argument("--vault-dir", default="03_obsidian_vault")
    nt.add_argument("--port", type=int, default=8765)
    nt.add_argument("--replace-body", action="store_true", help="migrate the legacy generated workbench note body to the compact template")
    st = sub.add_parser("status", help="show compact database/card status"); st.add_argument("--data-dir", default="02_reactions")
    ex = sub.add_parser("export", help="atomically export only human_confirmed rows")
    ex.add_argument("--out", required=True); ex.add_argument("--data-dir", default="02_reactions")
    au = sub.add_parser("autostart", help="install/uninstall/status current-user silent pythonw logon autostart")
    au.add_argument("action", choices=["install", "uninstall", "status"]); au.add_argument("--workspace", default=None); au.add_argument("--port", type=int, default=8765)
    si = sub.add_parser("skill-init", help="ChemEx P5 skill layer-0 init: seed/resume ledger under _scratch/chemex_v2_p5/skills/<paper>/")
    si.add_argument("--paper", required=True); si.add_argument("--no-legacy-structure-cache", action="store_true", dest="no_legacy_structure_cache")
    si.add_argument("--force", action="store_true"); si.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    si.add_argument("--p6", action="store_true", help="P6 reaction-graph mode: archive seeded units, start a reaction-graph survey, enforce four-tier provenance and M4 freeze")
    si.add_argument("--p6c", action="store_true", help="P6-C strict mode: require reaction_outcome, step-verify, crop/visual provenance, forbid via/skipped shortcuts")
    sn = sub.add_parser("skill-next", help="emit the deterministic next batch of DSH native subagent tasks")
    sn.add_argument("--paper", required=True); sn.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    sc = sub.add_parser("skill-commit", help="validate + apply a structured native-subagent payload; prints result + next")
    sc.add_argument("--paper", required=True); sc.add_argument("--payload", required=True); sc.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    sa = sub.add_parser("skill-audit-view", help="concise incremental audit summary + review-workbench artifacts")
    sa.add_argument("--paper", required=True); sa.add_argument("--state-root", default=None, help=argparse.SUPPRESS)
    return p
def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command.startswith("skill-"):
        from . import skill_state
        try:
            if args.command == "skill-init":
                result = skill_state.skill_init(args.paper, no_legacy_structure_cache=bool(args.no_legacy_structure_cache), force=bool(args.force), state_root=args.state_root, p6=bool(args.p6), p6c=bool(args.p6c))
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
        if args.command == "extract":
            result = run_extract(data_dir=args.data_dir, pdf_dir=args.pdf_dir, manifest=args.manifest, tier=args.tier,
                                 scope=args.scope, prompt_version=args.prompt_version, draft_file=args.draft_file, extractor=args.extractor, parser=args.parser)
            if not args.no_cards: result["cards"] = [str(p) for p in review.export_cards(args.data_dir, Path(args.data_dir).resolve().parent / "03_obsidian_vault")]
            _print_json(result); return 0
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
            return serve_editor(args.data_dir, args.vault_dir, rxn=args.rxn, port=args.port, open_browser=not args.no_browser, legacy_dir=args.ketcher_dir)
        if args.command == "export": _print_json(review.export_verified(args.data_dir, args.out)); return 0
        if args.command == "autostart":
            from . import autostart
            result = autostart.install(args.workspace, args.port) if args.action == "install" else autostart.uninstall() if args.action == "uninstall" else autostart.status()
            _print_json(result); return 0
    except Exception as exc:
        print(f"chemex: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2 if not isinstance(exc, (FileNotFoundError, ValueError, PermissionError)) else 1
    return 0
