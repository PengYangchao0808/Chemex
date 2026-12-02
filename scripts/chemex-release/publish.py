#!/usr/bin/env python
"""ChemEx v0.2.0 release CLI — publish / apply-patch / export (W3-C).

Examples
--------
    python scripts/chemex-release/publish.py publish --config scripts/chemex-release/config.example.json --dry-run
    python scripts/chemex-release/publish.py publish --workspace W:/chemex --project proj_public_demo --stub
    python scripts/chemex-release/publish.py apply-patch --workspace W:/chemex --patch patch.json
    python scripts/chemex-release/publish.py export --workspace W:/chemex --paper p05

Mode matrix for ``publish``:

* ``--dry-run``  build + print the manifest, upload/commit nothing;
* ``--stub``     run against ``chemex_local.publication.cloud_stub.StubCloud``;
  this is an in-process DO-equivalent stub, **not** Cloudflare;
* ``--endpoint`` run against a real Worker deployment (``POST /publications/...``).
  It requires the deployment credentials and is not exercised by this repo's
  gates — ``docs/chemex-v2/publish.md`` records it as a blocked environment item.

Every subcommand prints one JSON object on stdout and returns 0/1.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
for entry in (str(REPO_ROOT / "apps" / "local"), str(REPO_ROOT)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

from chemex_local.publication import (  # noqa: E402
    PublicationError,
    StubCloud,
    apply_patch,
    export_reviewed,
    preview_patch,
    publish,
)


def _load_config(path: str | None) -> dict:
    if not path:
        return {}
    return json.loads(Path(path).read_text(encoding="utf-8"))


class HttpPublicationClient:
    """Minimal Worker client: ``POST /publications/{id}/assets/{sha256}`` + commit."""

    def __init__(self, endpoint: str, *, token: str | None = None, timeout: int = 60) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _request(self, url: str, payload: bytes, *, content_type: str) -> dict:
        import urllib.error
        import urllib.request

        request = urllib.request.Request(url, data=payload, method="POST")
        request.add_header("content-type", content_type)
        if self.token:
            # Cloudflare Access service auth is the Worker contract. A Bearer
            # Authorization header is not a substitute and is rejected as 401.
            request.add_header("Cf-Access-Jwt-Assertion", self.token)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:  # noqa: S310
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            # The Worker answers a structured {ok:false,error} envelope; surface it
            # verbatim so a refused publish says *why* instead of "Bad Request".
            body = error.read().decode("utf-8", errors="replace")
            try:
                envelope = json.loads(body)
            except json.JSONDecodeError:
                envelope = {"ok": False, "error": {"code": "http_error", "message": body[:2000]}}
            detail = envelope.get("error") or {}
            raise PublicationError(
                str(detail.get("code") or "commit_failed"),
                f"Worker refused POST {url.split(self.endpoint, 1)[-1]} (HTTP {error.code}): "
                f"{detail.get('message', body[:500])}",
                http_status=error.code,
                worker=detail,
            ) from error

    def put_asset(self, publication_id: str, media_id: str, digest: str, payload: bytes) -> dict:
        import urllib.parse

        query = urllib.parse.urlencode({"media_id": media_id})
        return self._request(
            f"{self.endpoint}/publications/{publication_id}/assets/{digest}?{query}",
            payload,
            content_type="application/octet-stream",
        )

    def commit(self, publication_id: str, commit: dict) -> dict:
        return self._request(
            f"{self.endpoint}/publications/{publication_id}/commit",
            json.dumps(commit, ensure_ascii=False).encode("utf-8"),
            content_type="application/json",
        )


def _workspace(args, config: dict):
    from chemex_local.workspace import open_workspace

    root = args.workspace or config.get("workspace")
    if not root:
        raise SystemExit("a workspace root is required (--workspace or config.workspace)")
    return open_workspace(root)


def _emit(payload: dict, code: int = 0) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return code


def _error(error: PublicationError) -> int:
    return _emit({"ok": False, "error": error.to_body()}, 1)


def cmd_publish(args, config) -> int:
    workspace = _workspace(args, config)
    project_id = args.project or config.get("project_id")
    if not project_id:
        raise SystemExit("a project id is required (--project or config.project_id)")
    client = None
    mode = "dry-run" if args.dry_run else "stub"
    if not args.dry_run:
        if args.endpoint:
            mode = "http"
            client = HttpPublicationClient(
                args.endpoint, token=args.token or config.get("token"), timeout=args.timeout
            )
        else:
            client = StubCloud()
    try:
        result = publish(
            workspace,
            project_id,
            paper_ids=args.paper or None,
            client=client,
            dry_run=args.dry_run,
        )
    except PublicationError as error:
        return _error(error)
    payload = {
        "ok": True,
        "mode": mode,
        "publication_id": result["publication_id"],
        "committed": result["committed"],
        "already_published": result["already_published"],
        "paper_count": len(result["paper_ids"]),
        "asset_count": result["asset_count"],
        "asset_bytes": result["asset_bytes"],
        "commit_sha256": result["commit_sha256"],
        "snapshot_sha256": result["snapshot_sha256"],
        "warnings": result["warnings"],
    }
    if args.dry_run:
        payload["manifest"] = result["manifest"]
    if args.out:
        Path(args.out).write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        payload["out"] = args.out
    return _emit(payload)


def cmd_apply_patch(args, config) -> int:
    workspace = _workspace(args, config)
    patch = json.loads(Path(args.patch).read_text(encoding="utf-8"))
    project_id = args.project or patch.get("project_id")
    paper_id = args.paper or patch.get("paper_id")
    try:
        if args.dry_run:
            result = preview_patch(workspace, patch, project_id=project_id, paper_id=paper_id)
        else:
            result = apply_patch(workspace, patch, project_id=project_id, paper_id=paper_id)
    except PublicationError as error:
        return _error(error)
    payload = dict(result)
    payload["ok"] = True
    payload["mode"] = "preview" if args.dry_run else "commit"
    return _emit(payload)


def cmd_export(args, config) -> int:
    workspace = _workspace(args, config)
    project_id = args.project or config.get("project_id")
    publication_id = args.publication_id or config.get("publication_id")
    if not project_id or not args.paper:
        raise SystemExit("--project and --paper are required for export")
    try:
        result = export_reviewed(
            workspace,
            project_id,
            args.paper,
            formats=tuple(args.formats),
            verified_only=not args.include_unverified,
            publication_id=publication_id,
            run_id=args.run_id,
            out_dir=args.out_dir,
        )
    except PublicationError as error:
        return _error(error)
    return _emit(
        {
            "ok": True,
            "out_dir": result["out_dir"],
            "manifest_path": result["manifest_path"],
            "file_count": len(result["files"]),
            "records": result["records"],
            "publication_id": result["publication_id"],
            "trace": result["trace"],
            "warnings": result["warnings"],
        }
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="chemex-release", description=__doc__)
    parser.add_argument("--config", help="JSON config with workspace/project_id/publication_id/token")
    subparsers = parser.add_subparsers(dest="command", required=True)

    publish_parser = subparsers.add_parser("publish", help="publish a consistent snapshot")
    publish_parser.add_argument("--workspace")
    publish_parser.add_argument("--project")
    publish_parser.add_argument("--paper", action="append", help="paper id (repeatable)")
    publish_parser.add_argument("--dry-run", action="store_true")
    publish_parser.add_argument("--stub", action="store_true", help="use the in-process DO stub (default)")
    publish_parser.add_argument("--endpoint", help="real Worker URL")
    publish_parser.add_argument("--token")
    publish_parser.add_argument("--timeout", type=int, default=60)
    publish_parser.add_argument("--out", help="write the full result JSON here")
    publish_parser.set_defaults(handler=cmd_publish)

    patch_parser = subparsers.add_parser("apply-patch", help="preview/import a paper patch")
    patch_parser.add_argument("--workspace")
    patch_parser.add_argument("--patch", required=True)
    patch_parser.add_argument("--project")
    patch_parser.add_argument("--paper")
    patch_parser.add_argument("--dry-run", action="store_true")
    patch_parser.set_defaults(handler=cmd_apply_patch)

    export_parser = subparsers.add_parser("export", help="export the post-patch snapshot")
    export_parser.add_argument("--workspace")
    export_parser.add_argument("--project")
    export_parser.add_argument("--paper")
    export_parser.add_argument("--publication-id")
    export_parser.add_argument("--run-id")
    export_parser.add_argument("--out-dir")
    export_parser.add_argument(
        "--formats",
        nargs="+",
        default=["rph", "ml-dataset", "verified-sdf"],
        choices=["review-package", "experiments", "ml-dataset", "rph", "xlsx", "verified-sdf"],
    )
    export_parser.add_argument("--include-unverified", action="store_true")
    export_parser.set_defaults(handler=cmd_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to a legacy code page; the CLI contract is UTF-8 JSON.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):  # pragma: no cover - redirected streams
            pass
    args = build_parser().parse_args(argv)
    config = _load_config(args.config)
    try:
        return args.handler(args, config)
    except SystemExit:
        raise
    except Exception as error:  # noqa: BLE001 - a CLI must answer with JSON
        return _emit({"ok": False, "error": {"code": "cli_failed", "message": str(error)}}, 1)


if __name__ == "__main__":
    raise SystemExit(main())
