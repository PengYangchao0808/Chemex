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
from pathlib import Path
from typing import Any, Sequence

from .app import VERSION

#: Exit code for commands that are registered but not implemented in this wave.
EXIT_NOT_IMPLEMENTED = 2
#: Exit code for a runtime failure of an implemented command.
EXIT_FAILURE = 1

EXPORT_FORMATS = ("jsonl", "xlsx", "rph", "zip")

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

    print(
        f"chemex-local {VERSION} serving on http://{args.host}:{args.port} "
        f"(workspace={app.state.workspace}, web_assets={app.state.features['web_assets']})",
        flush=True,
    )
    uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
    return 0


def _cmd_import(args: argparse.Namespace) -> int:
    return _fail_not_implemented("import", "W1-A", "wave 1")


def _cmd_publish(args: argparse.Namespace) -> int:
    return _fail_not_implemented("publish", "W3-C", "wave 3")


def _cmd_apply_patch(args: argparse.Namespace) -> int:
    return _fail_not_implemented("apply-patch", "W3-C", "wave 3")


def _cmd_export(args: argparse.Namespace) -> int:
    return _fail_not_implemented("export", "W1-A/W3-C", "wave 1")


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
    publish.add_argument("--publication", required=True, help="publication id (cloud-side)")
    publish.set_defaults(handler=_cmd_publish)

    apply_patch = subparsers.add_parser(
        "apply-patch",
        help="Replay a cloud review patch into the local workspace (W3-C).",
        description="Validate and replay a paper-level review patch produced in the cloud (W3-C).",
    )
    apply_patch.add_argument("--workspace", type=Path, required=True, help="workspace directory")
    apply_patch.add_argument("--patch", type=Path, required=True, help="patch JSON file")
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
