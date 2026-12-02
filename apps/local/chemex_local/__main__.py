"""``chemex-local`` command line entry point.

Subcommand registry frozen in wave 0 (TASKBOOK W0-B). Only ``serve`` is
implemented here; the remaining four commands fail loudly with a structured
JSON error and exit code 2 until the owning wave lands:

==================  ==========================  ==================
command             owner                       state
==================  ==========================  ==================
``serve``           W0-B (shell) / W1-A        implemented
``import``          W1-A                        not implemented
``publish``         W3-C                        not implemented
``apply-patch``     W3-C                        not implemented
``export``          W1-A / W3-C                 not implemented
==================  ==========================  ==================

Exit codes: 0 success, 1 runtime failure (e.g. uvicorn missing), 2 "this
subcommand is not implemented in this wave" and argparse usage errors.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
from pathlib import Path
from typing import Any, Sequence

from .app import VERSION

#: Exit code for commands that are registered but not implemented in this wave.
EXIT_NOT_IMPLEMENTED = 2
#: Exit code for a runtime failure of an implemented command.
EXIT_FAILURE = 1

#: Must stay identical to `ExportFormat` in contracts/v2/model.ts (TASKBOOK 3.2).
#: W0-B shipped a provisional list (jsonl/xlsx/rph/zip); the frozen contract wins.
EXPORT_FORMATS = (
    "review-package",
    "experiments",
    "ml-dataset",
    "rph",
    "xlsx",
    "verified-sdf",
)

SUBCOMMANDS = ("serve", "import", "publish", "apply-patch", "export")


def _emit_error(command: str, code: str, message: str, **details: Any) -> int:
    """Print one structured error envelope on stderr and return an exit code."""
    envelope = {
        "ok": False,
        "command": command,
        "version": VERSION,
        "error": {"code": code, "message": message, **details},
    }
    print(json.dumps(envelope, ensure_ascii=False, sort_keys=False), file=sys.stderr)
    return EXIT_NOT_IMPLEMENTED if code == "not_implemented" else EXIT_FAILURE


def _fail_not_implemented(command: str, owner: str, wave: str) -> int:
    return _emit_error(
        command,
        "not_implemented",
        f"`chemex-local {command}` is not implemented in this wave ({wave}, owner {owner}). "
        "Nothing was read, written or published.",
        owner=owner,
        wave=wave,
    )


def _watch_all(workspace: Any) -> None:
    """Background thread: import every package dropped into a paper's inbox.

    Runs in its own thread with its own event loop, but shares the *same*
    ``Workspace`` instance as the HTTP app, so the single-writer lock still
    serializes every mutation (TASKBOOK 3.1).
    """
    import asyncio

    asyncio.run(_watch_forever(workspace))


async def _watch_forever(workspace: Any) -> None:
    """Discover paper inboxes and keep an ``awatch`` task alive per paper."""
    import asyncio

    from .watch import awatch
    from .workspace.import_v1 import import_v1_package

    async def watch_ref(project_id: str, paper_id: str) -> None:
        def handler(path: Any) -> None:
            try:
                import_v1_package(workspace, path, project_id)
            except Exception as error:  # keep the watcher alive; a bad package must not kill it
                print(f"chemex-local: inbox import failed for {path}: {error}", file=sys.stderr, flush=True)

        ref = {"project_id": project_id, "paper_id": paper_id}
        async for _record in awatch(workspace, ref, handler):
            pass

    tasks: dict[tuple[str, str], asyncio.Task[None]] = {}
    while True:
        try:
            projects_dir = workspace.projects_dir
            for paper_dir in projects_dir.glob("*/papers/*"):
                if not paper_dir.is_dir():
                    continue
                project_id = paper_dir.parent.parent.name
                paper_id = paper_dir.name
                key = (project_id, paper_id)
                existing = tasks.get(key)
                if existing is not None and not existing.done():
                    continue
                tasks[key] = asyncio.create_task(watch_ref(project_id, paper_id))
        except Exception as error:  # pragma: no cover - defensive
            print(f"chemex-local: inbox scan failed: {error}", file=sys.stderr, flush=True)
        await asyncio.sleep(2.0)


def _cmd_serve(args: argparse.Namespace) -> int:
    """Run the local FastAPI service (HTTP + WebSocket on one port)."""
    try:
        import uvicorn  # imported lazily so `--help` never needs the server stack
    except ImportError as error:  # pragma: no cover - depends on the environment
        return _emit_error("serve", "dependency_missing", f"uvicorn is not installed: {error}")

    from .app import create_app

    workspace: Path | None = getattr(args, "workspace", None)
    try:
        app = create_app(workspace)
    except OSError as error:
        return _emit_error("serve", "workspace_unavailable", f"cannot prepare the workspace: {error}")

    if getattr(args, "watch", False):
        from .api.routes import resolve_workspace

        opened = resolve_workspace(app)
        if opened is None:
            return _emit_error(
                "serve",
                "watch_requires_workspace",
                "--watch needs a workspace: pass --workspace or set CHEMEX_WORKSPACE",
            )
        # Pin the one instance the routes already resolved, so the watcher and the
        # HTTP layer share a writer lock instead of racing two Workspace objects.
        app.state.chemex_workspace = opened
        threading.Thread(target=_watch_all, args=(opened,), name="chemex-inbox-watch", daemon=True).start()
        print(f"chemex-local watch: importing from {opened.root}", flush=True)

    print(
        f"chemex-local {VERSION} serving on http://{args.host}:{args.port} "
        f"(workspace={app.state.workspace}, web_assets={app.state.features['web_assets']})",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    """Validate a frozen ReviewPackage and import it as the machine baseline."""
    from .workspace import open_workspace
    from .workspace.import_v1 import import_v1_package

    try:
        workspace = open_workspace(args.workspace)
        result = import_v1_package(workspace, args.package, args.project)
    except Exception as error:  # ImportValidationError / PathEscapeError / OSError
        return _emit_error("import", getattr(error, "code", "import_failed"), str(error))

    print(json.dumps({"ok": True, "value": result}, ensure_ascii=False), flush=True)
    return 0


def _cmd_publish(args: argparse.Namespace) -> int:
    """Freeze a consistent snapshot and publish it (W3-C)."""
    from .publication import publish as publish_project
    from .publication.cloud_stub import StubCloud
    from .workspace import open_workspace

    try:
        workspace = open_workspace(args.workspace)
        paper_ids = list(args.paper) if getattr(args, "paper", None) else None
        result = publish_project(
            workspace,
            args.project,
            paper_ids=paper_ids,
            client=StubCloud(),
            dry_run=bool(getattr(args, "dry_run", False)),
        )
    except Exception as error:
        return _emit_error("publish", getattr(error, "code", "publish_failed"), str(error))

    print(json.dumps({"ok": True, "value": result}, ensure_ascii=False), flush=True)
    return 0


def _cmd_apply_patch(args: argparse.Namespace) -> int:
    """Replay a paper-level review patch into the local workspace (W3-C)."""
    from .publication import apply_patch, preview_patch
    from .workspace import open_workspace

    try:
        patch = json.loads(Path(args.patch).read_text(encoding="utf-8"))
        if not isinstance(patch, dict):
            raise ValueError("a Patch must be a JSON object")
        project_id = args.project or patch.get("project_id")
        paper_id = args.paper or patch.get("paper_id")
        if not isinstance(project_id, str) or not isinstance(paper_id, str):
            raise ValueError("a Patch must name its project_id and paper_id (or pass --project/--paper)")
        workspace = open_workspace(args.workspace)
        if getattr(args, "dry_run", False):
            result = preview_patch(workspace, patch, project_id=project_id, paper_id=paper_id)
        else:
            result = apply_patch(workspace, patch, project_id=project_id, paper_id=paper_id)
    except Exception as error:
        if hasattr(error, "to_body"):
            body = error.to_body()
            return _emit_error(
                "apply-patch",
                body["code"],
                body["message"],
                current_version=body.get("current_version"),
                conflict_event_ids=body.get("conflict_event_ids") or [],
                details=body.get("details") or {},
            )
        return _emit_error("apply-patch", getattr(error, "code", "patch_failed"), str(error))

    print(json.dumps({"ok": True, "value": result}, ensure_ascii=False), flush=True)
    return 0


def _cmd_export(args: argparse.Namespace) -> int:
    """Export a reviewed project as a ZIP with a per-file SHA-256 manifest."""
    from .api.content_routes import export_archive
    from .workspace import open_workspace

    try:
        workspace = open_workspace(args.workspace)
        archive = export_archive(
            workspace, args.project, args.format, verified_only=args.verified_only
        )
    except Exception as error:
        return _emit_error("export", getattr(error, "code", "export_failed"), str(error))

    out = getattr(args, "out", None) or Path(f"{args.project}-{args.format}.zip")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(archive)
    print(
        json.dumps(
            {"ok": True, "value": {"path": str(out), "bytes": len(archive)}},
            ensure_ascii=False,
        ),
        flush=True,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser; every subcommand must answer ``--help``."""
    parser = argparse.ArgumentParser(
        prog="chemex-local",
        description=(
            "ChemEx v0.2.0 local review service. "
            "Subcommands: " + ", ".join(SUBCOMMANDS) + "."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"chemex-local {VERSION}")
    subparsers = parser.add_subparsers(
        dest="command",
        required=True,
        metavar="{" + ",".join(SUBCOMMANDS) + "}",
    )

    serve = subparsers.add_parser(
        "serve",
        help="Run the local FastAPI service (HTTP + WebSocket).",
        description="Run the local review service on host/port (default http://127.0.0.1:8765).",
    )
    serve.add_argument("--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    serve.add_argument("--port", type=int, default=8765, help="bind port (default: 8765)")
    serve.add_argument(
        "--workspace",
        type=Path,
        default=None,
        help="workspace directory opened by the W1-A layer (default: $CHEMEX_WORKSPACE or none)",
    )
    serve.add_argument(
        "--log-level",
        default="info",
        choices=("critical", "error", "warning", "info", "debug", "trace"),
        help="uvicorn log level (default: info)",
    )
    serve.add_argument(
        "--watch",
        action="store_true",
        default=False,
        help="also import any ReviewPackage dropped into a paper's inbox/ (needs --workspace)",
    )
    serve.set_defaults(handler=_cmd_serve)

    cmd_import = subparsers.add_parser(
        "import",
        help="Import a ReviewPackage into the workspace (W1-A).",
        description="Validate a frozen ReviewPackage and import it as the machine baseline (W1-A).",
    )
    cmd_import.add_argument("--workspace", type=Path, required=True, help="workspace directory")
    cmd_import.add_argument("--package", type=Path, required=True, help="ReviewPackage JSON file")
    cmd_import.add_argument("--project", required=True, help="target project id")
    cmd_import.set_defaults(handler=_cmd_import)

    publish = subparsers.add_parser(
        "publish",
        help="Publish a reviewed project snapshot to the cloud (W3-C).",
        description="Freeze a reviewed snapshot and upload it as a publication (W3-C).",
    )
    publish.add_argument("--workspace", type=Path, required=True, help="workspace directory")
    publish.add_argument("--project", required=True, help="project id to publish")
    publish.add_argument(
        "--publication",
        required=False,
        default=None,
        help="publication id to record (default: derived from the content-addressed snapshot)",
    )
    publish.add_argument(
        "--paper",
        action="append",
        default=None,
        metavar="PAPER_ID",
        help="publish only these papers (repeatable; default: the whole project)",
    )
    publish.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="build and validate the publication without committing it",
    )
    publish.set_defaults(handler=_cmd_publish)

    apply_patch = subparsers.add_parser(
        "apply-patch",
        help="Replay a cloud review patch into the local workspace (W3-C).",
        description="Validate and replay a paper-level review patch produced in the cloud (W3-C).",
    )
    apply_patch.add_argument("--workspace", type=Path, required=True, help="workspace directory")
    apply_patch.add_argument("--patch", type=Path, required=True, help="patch JSON file")
    apply_patch.add_argument("--project", default=None, help="override the patch's project_id")
    apply_patch.add_argument("--paper", default=None, help="override the patch's paper_id")
    apply_patch.add_argument(
        "--dry-run",
        action="store_true",
        default=False,
        help="validate the whole patch and report conflicts without writing anything",
    )
    apply_patch.set_defaults(handler=_cmd_apply_patch)

    export = subparsers.add_parser(
        "export",
        help="Export a reviewed project (W1-A / W3-C).",
        description="Export reviewed reactions with a SHA-256 manifest (W1-A / W3-C).",
    )
    export.add_argument("--workspace", type=Path, required=True, help="workspace directory")
    export.add_argument("--project", required=True, help="project id to export")
    export.add_argument("--format", required=True, choices=EXPORT_FORMATS, help="export format")
    export.add_argument(
        "--out",
        type=Path,
        default=None,
        help="output ZIP path (default: <project>-<format>.zip in the current directory)",
    )
    export.add_argument(
        "--verified-only",
        action="store_true",
        default=False,
        help="export only reactions whose review is verified",
    )
    export.set_defaults(handler=_cmd_export)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point used by the ``chemex-local`` console script."""
    parser = build_parser()
    args = parser.parse_args(argv)
    handler = getattr(args, "handler", None)
    if handler is None:  # pragma: no cover - argparse enforces required subcommands
        parser.error("a subcommand is required")
    return int(handler(args))


if __name__ == "__main__":  # pragma: no cover - exercised through `python -m`
    sys.exit(main())
