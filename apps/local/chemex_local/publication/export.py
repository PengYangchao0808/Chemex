"""Reviewed exports of the post-patch snapshot (W3-C).

The five V1 formats are produced by **W1-C's bridge + the existing V1
exporter** (`src/chemex-v2/project.js#projectToLegacyPackage` →
`src/export.js#createExporter`), driven through ``export_bridge.mjs``. The
Python side never re-implements the V1 contract; it verifies the digests and
writes a bridge manifest that carries the review-event provenance.

``verified-sdf`` has no V1 exporter, so it is written here from verified v2
reactions by :mod:`chemex_local.publication.sdf`.

Every digest in ``export-manifest.json`` is recomputed from the bytes on disk
after the export, and a mismatch is a hard failure (never a warning).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .errors import PublicationError
from .sdf import write_verified_sdf
from .snapshot import json_text

SCHEMA_VERSION = "2.0.0"
BRIDGE = Path(__file__).with_name("export_bridge.mjs")
DEFAULT_NODE = (
    r"C:\Users\彭扬超\.dsh\dsh-runtimes\dsh-primary-runtime\dependencies\node\bin\node.exe"
)
V1_FORMATS = ("review-package", "experiments", "ml-dataset", "rph", "xlsx")
ALL_FORMATS = (*V1_FORMATS, "verified-sdf")


def node_executable() -> str:
    override = os.environ.get("CHEMEX_NODE")
    if override:
        return override
    if Path(DEFAULT_NODE).is_file():
        return DEFAULT_NODE
    found = shutil.which("node")
    if found:
        return found
    raise PublicationError("export_failed", "no Node.js runtime found (set CHEMEX_NODE)")


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")


def _export_state(workspace: Any, project_id: str, paper_id: str) -> dict[str, Any]:
    """Read everything an export needs under one writer-lock acquisition."""
    with workspace.lock:
        state = workspace._state_locked(project_id, paper_id)  # noqa: SLF001
        if state.paper is None:
            raise PublicationError("invalid_payload", f"paper {paper_id!r} has no committed snapshot")
        paper = json.loads(json_text(state.paper))
        reactions = json.loads(json_text(list(state.reactions.values())))
        events = {
            event_id: json.loads(json_text(event)) for event_id, event in state.events.items()
        }
        patches: list[dict[str, Any]] = []
        for line in state.journal_lines:
            body = line.get("body") or {}
            if body.get("kind") == "apply_patch":
                patches.append(
                    {
                        "patch_id": body.get("patch_id"),
                        "seq": line.get("seq"),
                        "event_ids": [event.get("event_id") for event in body.get("events") or []],
                    }
                )
        return {"paper": paper, "reactions": reactions, "events": events, "patches": patches, "seq": state.seq}


def build_trace(state: dict[str, Any], *, publication_id: str | None) -> dict[str, Any]:
    """Per-reaction event/version provenance plus the applied patch list."""
    latest: dict[str, dict[str, Any]] = {}
    for event_id, event in sorted(state["events"].items()):
        reaction_id = event.get("reaction_id")
        if not isinstance(reaction_id, str):
            continue
        current = latest.get(reaction_id)
        if current is None or (event.get("next_version") or 0) >= (current.get("next_version") or 0):
            latest[reaction_id] = {
                "reaction_id": reaction_id,
                "event_id": event_id,
                "next_version": event.get("next_version"),
                "base_version": event.get("base_version"),
                "actor_id": (event.get("actor") or {}).get("actor_id"),
                "operation": (event.get("operation") or {}).get("kind"),
            }
    event_ids_by_reaction: dict[str, list[str]] = {}
    for event_id, event in sorted(state["events"].items()):
        reaction_id = event.get("reaction_id")
        if isinstance(reaction_id, str):
            event_ids_by_reaction.setdefault(reaction_id, []).append(event_id)
    return {
        "publication_id": publication_id,
        "paper_seq": state["seq"],
        "patches": state["patches"],
        "reactions": [
            {
                **info,
                "event_ids": [event["event_id"] for event in state["events"].values()
                              if event.get("reaction_id") == info["reaction_id"]],
                "version": next(
                    (
                        reaction.get("version")
                        for reaction in state["reactions"]
                        if reaction.get("reaction_id") == info["reaction_id"]
                    ),
                    None,
                ),
            }
            for info in sorted(latest.values(), key=lambda item: item["reaction_id"])
        ],
        "event_count": len(state["events"]),
    }


def _resolve_run(
    reactions: list[dict[str, Any]], run_id: str | None, paper_id: str | None = None
) -> tuple[str, int, str | None]:
    runs = sorted({(reaction.get("legacy") or {}).get("run_id") for reaction in reactions if (reaction.get("legacy") or {}).get("run_id")})
    revisions = sorted(
        {
            (reaction.get("legacy") or {}).get("package_revision")
            for reaction in reactions
            if isinstance((reaction.get("legacy") or {}).get("package_revision"), int)
        }
    )
    baselines = sorted(
        {
            (reaction.get("legacy") or {}).get("baseline_sha256")
            for reaction in reactions
            if isinstance((reaction.get("legacy") or {}).get("baseline_sha256"), str)
        }
    )
    resolved = run_id or (runs[0] if len(runs) == 1 else None)
    if resolved is None:
        if not runs and paper_id:
            # A v2-native paper (ingested as Paper/Reaction JSON, not through a
            # V1 package) has no legacy run to inherit. The V1 exporter still
            # needs one stable run id, so it gets a deterministic one instead of
            # the whole project export failing as `run_ambiguous`.
            fallback = re.sub(r"[^A-Za-z0-9_.:-]", "-", f"v2-{paper_id}")
            resolved = fallback if re.match(r"^[A-Za-z0-9]", fallback) else f"v2-{fallback}"
        else:
            raise PublicationError(
                "run_ambiguous",
                "cannot infer one run id for this paper; pass run_id explicitly",
                runs=runs,
            )
    if len(baselines) > 1:
        raise PublicationError("invalid_payload", "reactions disagree about the baseline package", baselines=baselines)
    return resolved, (revisions[-1] if revisions else 1), (baselines[0] if baselines else None)


def _run_bridge(request: dict[str, Any], *, node: str, timeout: int = 120) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="cxbridge-") as temp:
        request_path = Path(temp) / "request.json"
        request_path.write_text(json.dumps(request, ensure_ascii=False), encoding="utf-8")
        completed = subprocess.run(
            [node, str(BRIDGE), str(request_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
    stdout = (completed.stdout or "").strip().splitlines()
    payload: dict[str, Any] | None = None
    if stdout:
        try:
            payload = json.loads(stdout[-1])
        except json.JSONDecodeError:
            payload = None
    if not isinstance(payload, dict):
        raise PublicationError(
            "export_failed",
            "the export bridge produced no JSON result",
            exit_code=completed.returncode,
            stderr=(completed.stderr or "")[-2000:],
        )
    if not payload.get("ok"):
        error = payload.get("error") or {}
        raise PublicationError(
            "export_failed",
            f"V1 exporter failed: {error.get('message')}",
            bridge_code=error.get("code"),
            details=error.get("details"),
        )
    return payload


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _relative(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def verify_export_manifest(manifest: dict[str, Any], root: Path) -> list[dict[str, Any]]:
    """Re-read every exported file and compare it with the manifest digest."""
    verified: list[dict[str, Any]] = []
    for entry in manifest.get("files") or []:
        path = root / entry["path"]
        if not path.is_file():
            raise PublicationError("checksum_mismatch", f"exported file {entry['path']!r} is missing")
        actual = _sha256_file(path)
        if actual != entry["sha256"]:
            raise PublicationError(
                "checksum_mismatch",
                f"exported file {entry['path']!r} does not match the manifest digest",
                expected=entry["sha256"],
                actual=actual,
            )
        verified.append({**entry, "bytes": path.stat().st_size, "sha256": actual})
    return verified


def export_reviewed(
    workspace: Any,
    project_id: str,
    paper_id: str,
    *,
    formats: tuple[str, ...] = ALL_FORMATS,
    out_dir: str | None = None,
    verified_only: bool = True,
    run_id: str | None = None,
    publication_id: str | None = None,
    node: str | None = None,
    now: Any = None,
) -> dict[str, Any]:
    """Export any contract format from one consistent local projection."""
    unknown = [name for name in formats if name not in ALL_FORMATS]
    if unknown:
        raise PublicationError("invalid_payload", f"unknown export format(s): {unknown}", supported=list(ALL_FORMATS))
    state = _export_state(workspace, project_id, paper_id)
    reactions = state["reactions"]
    selected = [reaction for reaction in reactions if not verified_only or reaction.get("status") == "verified"]
    if verified_only and not selected:
        raise PublicationError(
            "nothing_verified",
            "no verified reaction on this paper; nothing may be exported as reviewed",
            paper_id=paper_id,
        )
    resolved_run, revision, baseline = _resolve_run(selected, run_id, paper_id)
    generated_at = (now or utc_now)
    generated_at = generated_at() if callable(generated_at) else generated_at

    exports_root = (Path(workspace.root) / "exports").resolve()
    relative_dir = out_dir or f"publication/{publication_id or 'local'}/{paper_id}/{resolved_run}"
    target = (exports_root / relative_dir).resolve() if not Path(relative_dir).is_absolute() else Path(relative_dir).resolve()
    if target != exports_root and exports_root not in target.parents:
        raise PublicationError(
            "invalid_payload",
            f"export directory {str(target)!r} must stay under {str(exports_root)!r}",
        )
    target.mkdir(parents=True, exist_ok=True)

    # A reviewed export carries only the provenance needed by its selected
    # reactions. In particular, verified_only must not leak decisions for
    # pending/rejected reactions through an otherwise-correct data file.
    selected_ids = {reaction.get("reaction_id") for reaction in selected}
    selected_events = {
        event_id: event
        for event_id, event in state["events"].items()
        if event.get("reaction_id") in selected_ids
    }
    selected_patches = []
    for patch in state["patches"]:
        event_ids = [event_id for event_id in patch["event_ids"] if event_id in selected_events]
        if event_ids:
            selected_patches.append({**patch, "event_ids": event_ids})
    trace = build_trace(
        {**state, "reactions": selected, "events": selected_events, "patches": selected_patches},
        publication_id=publication_id,
    )
    trace_by_reaction = {entry["reaction_id"]: entry for entry in trace["reactions"]}
    node_path = node or (node_executable() if any(format in V1_FORMATS for format in formats) else None)
    package_dir = Path(__file__).resolve().parents[4]

    records: dict[str, Any] = {}
    warnings: list[str] = []
    for format in formats:
        if format in V1_FORMATS:
            request = {
                "format": format,
                "workspaceRoot": str(Path(workspace.root).resolve()),
                "outDir": str(target / format),
                "packageDir": str(package_dir),
                "generatedAt": generated_at,
                "pythonExecutable": sys.executable,
                "runId": resolved_run,
                "revision": revision,
                "baselineSha256": baseline,
                "paper": state["paper"],
                "reactions": selected,
            }
            result = _run_bridge(request, node=node_path)
            records[format] = {
                "files": [file.get("name") for file in result.get("files") or []],
                "rows": sum(int(file.get("rows") or 0) for file in result.get("files") or []),
                "exporter_revision": result.get("revision"),
            }
        elif format == "verified-sdf":
            sdf_info = write_verified_sdf(
                target / "verified-sdf" / f"{paper_id}__{resolved_run}__r{revision}.verified-sdf",
                selected,
                trace=trace_by_reaction,
                publication_id=publication_id,
                project_id=project_id,
                paper_id=paper_id,
            )
            if sdf_info["skipped"]:
                warnings.append(
                    f"{len(sdf_info['skipped'])} reported structure(s) could not be parsed into the SDF"
                )
            records[format] = {"files": [sdf_info["name"]], "records": sdf_info["records"]}

    files: list[dict[str, Any]] = []
    for path in sorted(target.rglob("*")):
        if not path.is_file():
            continue
        relative = _relative(path, target)
        if relative == "export-manifest.json":
            continue
        format_guess = relative.split("/")[0] if "/" in relative else Path(relative).stem
        files.append(
            {
                "path": relative,
                "sha256": _sha256_file(path),
                "bytes": path.stat().st_size,
                "format": format_guess,
                "reaction_versions": [
                    {
                        "reaction_id": entry["reaction_id"],
                        "next_version": entry["next_version"],
                        "event_id": entry["event_id"],
                        "version": entry.get("version"),
                    }
                    for entry in trace["reactions"]
                ],
            }
        )
    manifest = {
        "schema_version": SCHEMA_VERSION,
        "format": "bridge-export-bundle",
        "project_id": project_id,
        "paper_id": paper_id,
        "run_id": resolved_run,
        "revision": revision,
        "verified_only": verified_only,
        "publication_id": publication_id,
        "generated_at": generated_at,
        "manifest_path": str(target / "export-manifest.json"),
        "trace": trace,
        "records": records,
        "files": files,
        "warnings": warnings,
        "bridge": {
            "projection": "src/chemex-v2/project.js#projectToLegacyPackage (W1-C)",
            "exporter": "src/export.js#createExporter (V1)",
            "node": node_path,
        },
    }
    manifest["files"] = verify_export_manifest(manifest, target)
    (target / "export-manifest.json").write_bytes(json_text(manifest).encode("utf-8"))
    return {
        "out_dir": str(target),
        "manifest_path": str(target / "export-manifest.json"),
        "files": manifest["files"],
        "records": records,
        "trace": trace,
        "warnings": warnings,
        "verified_only": verified_only,
        "run_id": resolved_run,
        "publication_id": publication_id,
    }
