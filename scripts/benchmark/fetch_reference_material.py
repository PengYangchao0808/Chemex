"""Fetch external reference material without checking out repos that cannot be checked out on Windows.

Two jobs, both idempotent:
1. Extract only the ChEMU text/annotation corpus + the ReactionSeek extractor sources from the
   locked tag zip (the repo contains a path with `*`, which Windows cannot create, so a plain
   `git clone` cannot check it out 鈥?see DATASET_REGISTRY notes).
2. Download the public RxnMiner documentation that defines the V2 output format and the public
   benchmark snapshot page (read-only reference; RxnMiner code is NOT vendored 鈥?its licence grants none).
"""
from __future__ import annotations

import base64
import io
import json
import sys
import urllib.request
import zipfile
from pathlib import Path

DATA = Path(r"E:\Calculations\AI4S_ML_Studys\Phobol\_data")
ZIP = DATA / "ReactionSeek-v1.0.1-nc.zip"
OUT = DATA / "ReactionSeek-v1.0.1-nc-extracted"

WANTED_PREFIXES = (
    "ReactionSeek-1.0.1-nc/examples/ChEMU/test_data/",
    "ReactionSeek-1.0.1-nc/examples/ChEMU/evaluate_code/",
    "ReactionSeek-1.0.1-nc/examples/ChEMU/GLM_evaluate.py",
    "ReactionSeek-1.0.1-nc/ReactionSeek/reaction_extract/",
    "ReactionSeek-1.0.1-nc/ReactionSeek/requirements.txt",
    "ReactionSeek-1.0.1-nc/ReactionSeek/reaction_data_collection_automatically.md",
    "ReactionSeek-1.0.1-nc/README.md",
    "ReactionSeek-1.0.1-nc/LICENSE",
)


def extract_zip() -> int:
    if not ZIP.is_file():
        print(f"missing {ZIP}", file=sys.stderr)
        return 1
    count = 0
    with zipfile.ZipFile(ZIP) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if not info.filename.startswith(WANTED_PREFIXES):
                continue
            target = OUT / info.filename.split("/", 1)[1]
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src:
                target.write_bytes(src.read())
            count += 1
    print(f"extracted {count} files -> {OUT}")
    return 0


RXNMINER_FILES = {
    # Interface documentation only: this states the output contract the adapter must emit.
    "RxnMiner/harness/skills/chem_extract/SCHEMA.md": "RxnMiner-SCHEMA.md",
    "RxnMiner/README.md": "RxnMiner-README.md",
    "README.md": "RxnMiner-root-README.md",
}
REF = DATA / "reference" / "rxnminer"


def fetch_github_blob(repo: str, path: str) -> bytes | None:
    api = f"https://api.github.com/repos/{repo}/contents/{path}"
    request = urllib.request.Request(api, headers={"User-Agent": "chemex-benchmark", "Accept": "application/vnd.github+json"})
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        print(f"  ! {path}: {type(exc).__name__}: {exc}")
        return None
    if isinstance(payload, list) or "content" not in payload:
        print(f"  ! {path}: unexpected payload")
        return None
    return base64.b64decode(payload["content"])


def fetch_references() -> int:
    REF.mkdir(parents=True, exist_ok=True)
    ok = 0
    for path, name in RXNMINER_FILES.items():
        blob = fetch_github_blob("rxnminer/RxnMiner", path)
        if blob is None:
            continue
        (REF / name).write_bytes(blob)
        print(f"  ok {name} ({len(blob)} bytes)")
        ok += 1
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(extract_zip() or fetch_references())

