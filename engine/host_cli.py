"""Unified offline CLI dispatching deterministic host-agent tools. Zero LLM API calls."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

from chemex import paths
from chemex.engine import host_documents, host_snapshot, host_verify

DOC_COMMANDS = (
    "index-pdf",
    "prep-paper",
    "prep-batch",
    "evidence-search",
    "table-bundle",
    "render-batch",
    "vision-propose",
    "chem-lookup",
)
VERIFY_COMMANDS = ("verify-batch", "step-verify", "diff-endpoints", "mcs-retry")
SNAPSHOT_COMMANDS = ("work-queue", "snapshot", "validate", "lookup")
READ_COMMANDS = ("si-digest", "si-index", "si-recall", "reconcile", "stereo-review", "discover-local")
ALL_COMMANDS = (*DOC_COMMANDS, *VERIFY_COMMANDS, *SNAPSHOT_COMMANDS, *READ_COMMANDS, "cohort-review")

_FORBIDDEN_FLAGS = ("--online",)


def _load_payload(source: str | None) -> dict:
    if not source:
        return {}
    raw = sys.stdin.read() if source == "-" else Path(source).read_text("utf-8-sig")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("tool input JSON must be an object")
    return data


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m chemex tool",
        description="Stateless, offline, parallel deterministic tools for the host agent.",
    )
    parser.add_argument("command", choices=ALL_COMMANDS)
    parser.add_argument("--input", help="JSON request file path, or '-' for stdin")
    parser.add_argument(
        "--root",
        type=Path,
        default=paths.ROOT / ".cache/chemex/host-agent",
        help="Isolated working cache root under .cache/chemex",
    )
    parser.add_argument("--paper-id")
    parser.add_argument("--paper-ids", help="Comma-separated paper IDs")
    parser.add_argument("--workers", type=int)
    parser.add_argument("--limit", type=int)
    parser.add_argument("--cursor", type=int)
    parser.add_argument("--compact", action="store_true")
    parser.add_argument("--no-vision", action="store_true")
    parser.add_argument("--no-cache", action="store_true")
    parser.add_argument("--run", dest="source_run", help="Compatibility flag for legacy prep-batch alias")
    parser.add_argument("--output-run", help="Isolated output directory name under .cache/chemex")
    parser.add_argument("--tessdata", type=Path)
    parser.add_argument("--device", choices=("cuda", "cpu"))
    return parser


def main(argv: list[str] | None = None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    if any(arg == flag or arg.startswith(flag + "=") for arg in raw for flag in _FORBIDDEN_FLAGS):
        print(
            json.dumps(
                {
                    "ok": False,
                    "error_code": "OFFLINE_ONLY",
                    "message": "External LLM inference is forbidden; the host agent reads documents directly.",
                },
                ensure_ascii=False,
            )
        )
        return 2
    parser = _build_parser()
    try:
        args = parser.parse_args(raw)
        payload = _load_payload(args.input)
        if args.paper_id:
            payload["paper_id"] = args.paper_id
        if args.paper_ids:
            payload["paper_ids"] = [p.strip() for p in args.paper_ids.split(",") if p.strip()]
        if args.workers is not None:
            payload["workers"] = args.workers
        if args.limit is not None:
            payload["limit"] = args.limit
        if args.cursor is not None:
            payload["cursor"] = args.cursor
        if args.compact:
            payload["compact"] = True
        if args.no_vision:
            payload["vision"] = False
        if args.no_cache:
            payload["cache"] = False
        if args.tessdata is not None:
            payload["tessdata"] = str(args.tessdata)
        if args.device is not None:
            payload["device"] = args.device
        if args.source_run and "catalog" not in payload:
            scope = (paths.ROOT / ".cache/chemex" / args.source_run / "catalog.json").resolve()
            if scope.is_file():
                payload["catalog"] = str(scope)
        root = args.root
        if args.output_run:
            root = paths.ROOT / ".cache/chemex" / args.output_run
        if args.command == "cohort-review":
            from chemex.engine import cohort_review
            result = cohort_review.run(payload, root)
        elif args.command in READ_COMMANDS[:3]:
            from chemex.engine import reading
            result = reading.run(args.command, payload, root)
        elif args.command in ("reconcile","stereo-review"):
            from chemex.engine import alignment
            result = alignment.run(args.command, payload, root)
        elif args.command == "discover-local":
            from chemex.engine import discovery
            result = discovery.run(payload)
        elif args.command in DOC_COMMANDS:
            result = host_documents.run(args.command, payload, root)
        elif args.command in VERIFY_COMMANDS:
            result = host_verify.run(args.command, payload, root)
        else:
            result = host_snapshot.run(args.command, payload, root)
        print(json.dumps(result, ensure_ascii=False, separators=(",", ":") if args.command in READ_COMMANDS else None))
        failed = result.get("failed", 0) or result.get("errors", 0)
        return 0 if (not failed and result.get("status") != "error") else 1
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    except Exception as exc:
        print(
            json.dumps(
                {
                    "ok": False,
                    "error_code": type(exc).__name__.upper(),
                    "message": str(exc),
                },
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
