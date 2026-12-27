"""Serve existing single-resource URLs from ordered, local source files."""
from pathlib import Path

STATIC = Path(__file__).resolve().parent / "static"
BUNDLES = {'js/app.js': ['js/app.js', 'js/field_events.js', 'js/navigation.js', 'js/group_views.js', 'js/bootstrap.js'], 'js/pdf_viewer.js': ['js/pdf_viewer.js', 'js/pdf_events.js'], 'workbench.css': ['workbench.css', 'conditions.css']}


def asset_text(name):
    parts = BUNDLES.get(name, [name])
    text = "".join((STATIC / part).read_text("utf8") for part in parts)
    if name == "p6c_blind_review.html":
        text = text.replace('@import url("/static/blind.css");', (STATIC / "blind.css").read_text("utf8"))
    return text


def ledger_digests(workspace):
    """Bind P6-C IDs to registered hashes before using an old vault-only PDF route."""
    from contextlib import closing
    import hashlib
    import json
    from chemex import paths
    from chemex.state import audit
    from .workbench_api import resolve_inside

    catalog = workspace / "data/literature/registry/cohorts/cohort73.jsonl"
    expected = {(row["paper_id"], doc["role"], doc["sha256"])
                for row in map(json.loads, catalog.read_text("utf-8-sig").splitlines())
                for doc in row["documents"]}
    result = {}
    for db in audit.databases(paths.p6c_state_dir(workspace)):
        paper = db.parent.name
        with closing(audit.connect(db)) as conn:
            docs = audit.metadata(conn, paper)["documents"]
        for doc in docs:
            pdf = resolve_inside(workspace, doc["pdf_path"], suffix=".pdf")
            if pdf is None:
                raise ValueError("Invalid registered PDF path")
            with pdf.open("rb") as stream:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            key = doc["doc_id"]
            if key in result or (paper, doc["doc_type"], digest) not in expected:
                raise ValueError(f"Unverified or ambiguous document: {key}")
            result[key] = digest
    return result


if __name__ == "__main__":
    import argparse
    import json
    from chemex import paths

    parser = argparse.ArgumentParser(description="Prepare SHA-256 checks for pre-migration editors.")
    parser.add_argument("--legacy-pdf-index", action="store_true", required=True)
    parser.parse_args()
    hashes = ledger_digests(paths.ROOT)
    target = STATIC / "ledger-digests.local.json"
    target.write_text(json.dumps(hashes, sort_keys=True), encoding="utf8")
    print(f"Indexed {len(hashes)} registered documents")
