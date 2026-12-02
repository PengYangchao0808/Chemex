"""Import a V1 ``ReviewPackage`` into the workspace as an immutable baseline.

Gate A (TASKBOOK W1-A): the public ``p05`` package yields exactly six reactions,
a second delivery of the same bytes adds nothing, and every reaction keeps its
``legacy`` tuple plus its ``Sheet1!13..18`` seed-row anchors.

Flow, all inside the single writer transaction:

1. validate the *raw* package against the frozen V1 schema
   (``contracts/review-package.schema.json``) — an invalid package never reaches
   the journal;
2. compute ``package_sha256`` from the file bytes and archive them under
   ``baseline/<sha256>.review-package.json``;
3. derive a deterministic ``import_id`` so a replay is recognised before any
   write;
4. migrate to V2 (``migrate_v1``) and append one ``ingest`` journal line with the
   ``ingest:<import_id>`` dedupe key;
5. record the import in ``inbox/imported/<import_id>.import.json`` (provenance,
   not an inbound package: ``inbox/`` top level stays reserved for packages
   awaiting import, so the watcher can never re-import its own bookkeeping, and
   the ``.import.json`` suffix never collides with the claimed package).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .hashing import sha256_hex
from .migrate_v1 import migrate_package, portable_id
from .paths import safe_segment
from .store import Workspace, append_transaction_ex, archive_bytes, atomic_write_json

__all__ = [
    "ImportValidationError",
    "compute_import_id",
    "import_v1_package",
    "import_v1_package_bytes",
    "load_v1_schema",
    "validate_v1_package",
]

#: The three V1 schemas are byte-frozen (decision D4); this is the package one.
V1_PACKAGE_SCHEMA = "review-package.schema.json"


class ImportValidationError(ValueError):
    """The uploaded bytes are not a valid V1 ReviewPackage."""

    code = "invalid_package"


def _contracts_dir() -> Path:
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "contracts"
        if (candidate / V1_PACKAGE_SCHEMA).is_file():
            return candidate
    raise FileNotFoundError(
        f"contracts/{V1_PACKAGE_SCHEMA} not found above {Path(__file__).resolve()}"
    )


def load_v1_schema() -> dict[str, Any]:
    return json.loads((_contracts_dir() / V1_PACKAGE_SCHEMA).read_text(encoding="utf-8"))


def validate_v1_package(package: object) -> None:
    """Validate against the frozen V1 schema with ``jsonschema``."""
    import jsonschema

    validator = jsonschema.Draft202012Validator(load_v1_schema())
    errors = sorted(validator.iter_errors(package), key=lambda error: list(error.absolute_path))
    if errors:
        first = errors[0]
        location = "/".join(str(part) for part in first.absolute_path) or "$"
        raise ImportValidationError(
            f"V1 ReviewPackage is invalid ({len(errors)} error(s)); first at {location}: {first.message}"
        )


def compute_import_id(project_id: str, paper_id: str, run_id: str, package_sha256: str) -> str:
    """Deterministic import id: ``sha256(project|paper|run|package_sha256)[:32]``."""
    return sha256_hex(f"{project_id}|{paper_id}|{run_id}|{package_sha256}")[:32]


def import_v1_package(
    workspace: Workspace,
    package_path: str | Path,
    project_id: str,
    *,
    title: str | None = None,
) -> dict[str, Any]:
    """Import the package file at *package_path* (see module docstring)."""
    path = Path(package_path)
    return import_v1_package_bytes(
        workspace,
        path.read_bytes(),
        project_id,
        filename=path.name,
        title=title,
    )


def import_v1_package_bytes(
    workspace: Workspace,
    data: bytes,
    project_id: str,
    *,
    filename: str = "package.json",
    title: str | None = None,
) -> dict[str, Any]:
    """Import raw package bytes (used by ``POST P/imports`` multipart)."""
    project_id = safe_segment(project_id, kind="project_id")
    package_sha256 = sha256_hex(data)
    try:
        package = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ImportValidationError(f"{filename} is not UTF-8 JSON: {error}") from None
    validate_v1_package(package)

    paper_id = portable_id(package.get("paperId"), kind="paper_id")
    run_id = package.get("runId")
    if not isinstance(run_id, str) or not run_id:
        raise ImportValidationError("V1 package requires a non-empty runId")
    import_id = compute_import_id(project_id, paper_id, run_id, package_sha256)

    workspace.ensure_project(
        project_id,
        title=title or f"Project {project_id}",
        description=f"Created by import_v1_package from {filename}",
    )
    ref = {"project_id": project_id, "paper_id": paper_id}
    archive_bytes(workspace, ref, "baseline", package_sha256, data)

    payload = migrate_package(package, project_id=project_id, package_sha256=package_sha256)
    payload["import_id"] = import_id
    body = {"kind": "ingest", "payload": payload}
    outcome = append_transaction_ex(
        workspace,
        ref,
        body,
        dedupe_key=f"ingest:{import_id}",
    )
    state = outcome.state

    record = {
        "import_id": import_id,
        "package_sha256": package_sha256,
        "baseline_path": f"baseline/{package_sha256}.review-package.json",
        "filename": filename,
        "project_id": project_id,
        "paper_id": paper_id,
        "run_id": run_id,
        "seq": outcome.line["seq"],
        "created": outcome.created,
        "reaction_ids": [
            candidate["reaction_id"] for candidate in payload["candidates"]
        ],
    }
    # Provenance record, NOT an inbound package. `inbox/` top level is reserved
    # for packages the extraction agent (or the DSH bridge) drops in and the
    # watcher consumes; writing the record there made the watcher re-import its
    # own bookkeeping file on the next start. It lives beside the claimed
    # packages under `inbox/imported/`, which the watcher never scans, and it
    # carries a distinct suffix so it cannot overwrite the claimed package that
    # the watcher just archived under the same `import_id`.
    inbox_dir = workspace.inbox_dir(project_id, paper_id)
    record_dir = inbox_dir / "imported"
    record_dir.mkdir(parents=True, exist_ok=True)
    atomic_write_json(
        record_dir / f"{safe_segment(import_id, kind='import_id')}.import.json", record
    )

    return {
        "import_id": import_id,
        "project_id": project_id,
        "paper_id": paper_id,
        "seq": outcome.line["seq"],
        "reaction_count": len(state.reactions),
        "new_reaction_count": len(payload["candidates"]) if outcome.created else 0,
        "created": outcome.created,
        "package_sha256": package_sha256,
    }
