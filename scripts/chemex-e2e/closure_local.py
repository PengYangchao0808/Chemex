#!/usr/bin/env python
"""Local-workspace helper for the real ChemEx v0.2.0 closure run.

Three read/write subcommands driven by ``real_closure.mjs``:

    ingest   --workspace W --project P   build the two-paper local workspace
    snapshot --workspace W --project P   journal lines, versions, event ids
    verify-exports --zip-dir D           re-read exported ZIPs as a downstream consumer

Everything printed is a single JSON object on stdout. Nothing here talks to the
cloud side; the cloud is the real workerd Worker started by the orchestrator.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
for entry in (str(REPO_ROOT / "apps" / "local"), str(REPO_ROOT / "apps" / "local" / "tests" / "w3_roundtrip")):
    if entry not in sys.path:
        sys.path.insert(0, entry)

P05_PACKAGE = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"


def _emit(payload: dict, code: int = 0) -> int:
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    return code


def cmd_ingest(args) -> int:
    from chemex_local.workspace import open_workspace
    from chemex_local.workspace.import_v1 import import_v1_package
    from fixtures import ingest_synthetic

    workspace = open_workspace(args.workspace)
    synthetic = ingest_synthetic(workspace, project_id=args.project)
    p05 = import_v1_package(workspace, P05_PACKAGE, args.project, title="p05 public baseline")
    return _emit({"ok": True, "project_id": args.project, "synthetic_paper": synthetic["paper_id"], "p05": p05})


def _journal_lines(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def cmd_snapshot(args) -> int:
    from chemex_local.workspace import open_workspace

    workspace = open_workspace(args.workspace)
    papers = []
    for paper in sorted((Path(workspace.root) / "projects" / args.project / "papers").iterdir()):
        if not paper.is_dir():
            continue
        state = workspace.paper_state({"project_id": args.project, "paper_id": paper.name})
        journal = _journal_lines(workspace.journal_path(args.project, paper.name))
        journal = _journal_lines(workspace.journal_path(args.project, paper.name))
        reactions = []
        for reaction in state.reactions.values():
            products = reaction.get("products") or []
            structure = products[0].get("structure") if products else None
            value = (structure or {}).get("value") if isinstance(structure, dict) else None
            reactions.append({
                "reaction_id": reaction.get("reaction_id"),
                "version": reaction.get("version"),
                "status": reaction.get("status"),
                "product_smiles": value.get("canonical_smiles") if isinstance(value, dict) else None,
            })
        papers.append({
            "paper_id": paper.name,
            "journal_lines": len(journal),
            "journal_sha256": hashlib.sha256(workspace.journal_path(args.project, paper.name).read_bytes()).hexdigest() if journal else None,
            "reactions": reactions,
            "events": [
                {"event_id": event.get("event_id"), "reaction_id": event.get("reaction_id"), "kind": (event.get("operation") or {}).get("kind"),
                 "next_version": event.get("next_version"), "actor": (event.get("actor") or {}).get("actor_id")}
                for event in state.events.values()
            ],
            "apply_patch_lines": sum(1 for line in journal if (line.get("body") or {}).get("kind") == "apply_patch"),
        })
    return _emit({"ok": True, "project_id": args.project, "papers": papers})


def _jsonl(payload: bytes) -> list[dict]:
    return [json.loads(line) for line in payload.decode("utf-8").splitlines() if line]


def verify_zip(path: Path) -> dict:
    payload = path.read_bytes()
    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        names = archive.namelist()
        manifest = json.loads(archive.read("manifest.json"))
        mismatches = []
        for entry in manifest["files"]:
            actual = hashlib.sha256(archive.read(entry["path"])).hexdigest()
            if actual != entry["sha256"]:
                mismatches.append({"path": entry["path"], "expected": entry["sha256"], "actual": actual})
        result = {
            "zip": path.name,
            "sha256": hashlib.sha256(payload).hexdigest(),
            "bytes": len(payload),
            "verified_only": manifest["verified_only"],
            "journal_archive": manifest["journal_archive"],
            "files": len(names),
            "manifest_digest_mismatches": mismatches,
            "contains_review_log": any(name.endswith("review_log.jsonl") for name in names),
            "contains_proposals": any("proposal" in name.lower() for name in names),
        }
        suffix = ".rph.jsonl" if path.name.startswith("rph") else ".ml-dataset.jsonl"
        data_names = [name for name in names if name.endswith(suffix)]
        result["data_files"] = data_names
        rows: list[dict] = []
        for name in data_names:
            rows.extend(_jsonl(archive.read(name)))
        result["rows"] = len(rows)
        result["experiment_ids"] = sorted({row.get("experimentId") for row in rows})
        result["papers"] = sorted({row.get("paperId") for row in rows})
        result["columns"] = sorted(rows[0].keys()) if rows else []
        result["all_verified"] = all(
            row.get("verified") in (True, "true") or row.get("experimentStatus") == "human_confirmed" for row in rows
        ) if rows else None
        csv_names = [name for name in names if name.endswith(".ml-dataset.csv")]
        if csv_names:
            csv_total = 0
            header: list[str] | None = None
            for name in csv_names:
                reader = csv.DictReader(io.StringIO(archive.read(name).decode("utf-8")))
                csv_total += len(list(reader))
                header = header or reader.fieldnames
            result["csv_rows"] = csv_total
            result["csv_header"] = header
        sdf_names = [name for name in names if name.endswith(".verified-sdf")]
        if sdf_names:
            text = "\n".join(archive.read(name).decode("utf-8", errors="replace") for name in sdf_names)
            result["data_files"] = sdf_names
            result["sdf_records"] = text.count("$$$$")
            result["sdf_reaction_props"] = sorted({
                match for match in re.findall(r">\s+<reaction_id>[^\n]*\n\s*(\S+)", text)
            })
            result["all_verified"] = result["sdf_records"] > 0 and bool(result["sdf_reaction_props"])
    return result


def cmd_verify_exports(args) -> int:
    directory = Path(args.zip_dir)
    results = [verify_zip(path) for path in sorted(directory.glob("*.zip"))]
    def healthy(item: dict) -> bool:
        if item["manifest_digest_mismatches"] or item["contains_review_log"] or item["contains_proposals"]:
            return False
        if item["zip"].endswith("verified-sdf.zip"):
            return item.get("sdf_records", 0) > 0 and item["all_verified"] is True
        return item["rows"] > 0 and item["all_verified"] is True

    ok = bool(results) and all(healthy(item) for item in results)
    return _emit({"ok": ok, "exports": results}, 0 if ok else 1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="closure_local")
    sub = parser.add_subparsers(dest="command", required=True)
    ingest = sub.add_parser("ingest")
    ingest.add_argument("--workspace", required=True)
    ingest.add_argument("--project", required=True)
    ingest.set_defaults(handler=cmd_ingest)
    snapshot = sub.add_parser("snapshot")
    snapshot.add_argument("--workspace", required=True)
    snapshot.add_argument("--project", required=True)
    snapshot.set_defaults(handler=cmd_snapshot)
    exports = sub.add_parser("verify-exports")
    exports.add_argument("--zip-dir", required=True)
    exports.set_defaults(handler=cmd_verify_exports)
    args = parser.parse_args(argv)
    return args.handler(args)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    raise SystemExit(main())
