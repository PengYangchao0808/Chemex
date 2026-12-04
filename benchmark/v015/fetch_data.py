"""Fetch the three real third-party literature datasets used by ChemEx V0.1.5.

The data is intentionally NOT vendored into git: archives and PDFs land in
``_data/v015/`` (gitignored) and every download is recorded with its URL,
expected size, byte size and sha256 in ``_data/v015/DOWNLOAD_MANIFEST.json``.

Downloads are resume-aware (HTTP Range against the ``.part`` file) and run
concurrently, because the Hugging Face CDN throttles a single connection.

Usage::

    python benchmark/v015/fetch_data.py --list          # HF repo inventory only
    python benchmark/v015/fetch_data.py --fetch         # download everything
    python benchmark/v015/fetch_data.py --fetch --only chemeagle
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import sys
import time
from pathlib import Path

import requests

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "_data" / "v015"
MANIFEST = DATA / "DOWNLOAD_MANIFEST.json"

TAG = "v1.0.1-nc"
GH = f"https://raw.githubusercontent.com/DeepSynthesis/ReactionSeek/{TAG}"

HF_API = "https://huggingface.co/api/datasets/{repo}/tree/main?recursive=true"

SOURCES: dict[str, list[dict]] = {
    "chemeagle": [
        {"repo": "CYF200127/ChemEagle", "name": "Benchmark.zip", "min_bytes": 80_000_000,
         "note": "reaction-figure benchmark archive"},
        {"repo": "CYF200127/ChemEagle", "name": "PDF_groundtruth.zip", "min_bytes": 20_000_000,
         "note": "paper-level ground truth archive"},
    ],
    "openchemie": [
        {"repo": "Ozymandias314/OpenChemIEData", "name": "r_group_resolution_data.json",
         "min_bytes": 100_000, "note": "human-annotated templates + detailed reactions"},
        {"repo": "Ozymandias314/OpenChemIEData", "name": "r_group_resolution_diagrams.zip",
         "min_bytes": 20_000_000, "note": "source reaction diagrams for the annotations"},
        {"repo": "Ozymandias314/OpenChemIEData", "name": "r_group_annotation_notebooks.zip",
         "min_bytes": 80_000_000, "note": "annotation notebooks / auxiliary material"},
        {"repo": "Ozymandias314/OpenChemIEData", "name": "reaxys_data.json",
         "min_bytes": 50_000, "note": "Reaxys comparison data"},
        {"repo": "Ozymandias314/OpenChemIEData", "name": "reaxys_diagrams.zip",
         "min_bytes": 50_000_000, "note": "Reaxys comparison diagrams"},
    ],
    "reactionseek": [
        {"url": f"{GH}/examples/OrganicSyntheses/reaction_extract/evaluate_raw.json",
         "name": "evaluate_raw.json", "min_bytes": 10_000,
         "note": "50 real Organic Syntheses article records (extraction input)"},
        {"url": f"{GH}/examples/OrganicSyntheses/OrgS_cite.csv",
         "name": "OrgS_cite.csv", "min_bytes": 1_000,
         "note": "Organic Syntheses citation index"},
    ],
}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hf_sizes() -> dict[str, dict]:
    """path -> {size, sha256?} for every HF file in the two repos of interest."""
    out: dict[str, dict] = {}
    for repo in ("CYF200127/ChemEagle", "Ozymandias314/OpenChemIEData"):
        r = requests.get(HF_API.format(repo=repo), timeout=60)
        r.raise_for_status()
        for item in r.json():
            if item.get("type") != "file":
                continue
            out[f"{repo}/{item['path']}"] = {"size": item.get("size"), "lfs": item.get("lfs")}
    return out


def resolve(item: dict, sizes: dict[str, dict]) -> dict:
    if "url" in item:
        url = item["url"]
        expected = None
    else:
        url = f"https://huggingface.co/datasets/{item['repo']}/resolve/main/{item['name']}"
        meta = sizes.get(f"{item['repo']}/{item['name']}", {})
        expected = (meta.get("lfs") or {}).get("size") or meta.get("size")
    return {**item, "url": url, "expected_bytes": expected}


def download(item: dict, dest_dir: Path, retries: int = 6) -> dict:
    dest = dest_dir / item["name"]
    part = dest.with_suffix(dest.suffix + ".part")
    record = {
        "source": dest_dir.name,
        "name": item["name"],
        "url": item["url"],
        "note": item["note"],
        "expectedBytes": item.get("expected_bytes"),
        "path": str(dest.relative_to(REPO)).replace("\\", "/"),
    }
    expected = item.get("expected_bytes")
    if dest.exists() and dest.stat().st_size >= item["min_bytes"] and (
        expected is None or dest.stat().st_size == expected
    ):
        record.update(status="cached", bytes=dest.stat().st_size, sha256=sha256_of(dest))
        return record

    last_err = None
    for attempt in range(1, retries + 1):
        try:
            t0 = time.time()
            have = part.stat().st_size if part.exists() else 0
            if expected is not None and have > expected:
                part.unlink()
                have = 0
            headers = {"Range": f"bytes={have}-"} if have else {}
            with requests.get(item["url"], stream=True, timeout=600, headers=headers) as r:
                if r.status_code == 416:  # already complete
                    r.close()
                    part.replace(dest)
                    break
                r.raise_for_status()
                if have and r.status_code != 206:
                    have = 0  # server ignored Range: restart
                mode = "ab" if have else "wb"
                with part.open(mode) as fh:
                    for chunk in r.iter_content(1 << 20):
                        fh.write(chunk)
                if expected is not None and part.stat().st_size < expected:
                    raise IOError(
                        f"short read {part.stat().st_size} < {expected}; retrying")
            if expected is not None and part.stat().st_size != expected:
                raise IOError(f"size {part.stat().st_size} != expected {expected}")
            part.replace(dest)
            record.update(status="downloaded", bytes=dest.stat().st_size,
                          sha256=sha256_of(dest), seconds=round(time.time() - t0, 1))
            return record
        except Exception as exc:  # noqa: BLE001 - transient network/HTTP
            last_err = f"{type(exc).__name__}: {exc}"
            print(f"  retry {attempt}/{retries} {item['name']} -> {last_err}", flush=True)
            time.sleep(min(60, 5 * attempt))
    record.update(status="error", error=last_err,
                  bytes=part.stat().st_size if part.exists() else 0)
    return record


def list_hf() -> None:
    for repo in ("CYF200127/ChemEagle", "Ozymandias314/OpenChemIEData"):
        print(f"== hf dataset {repo}")
        r = requests.get(HF_API.format(repo=repo), timeout=60)
        r.raise_for_status()
        for item in r.json():
            print(f"  {item['type']:5s} {item.get('size', 0):>14,}  {item['path']}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args(argv)

    if args.list:
        list_hf()
        return 0
    if not args.fetch:
        ap.print_help()
        return 2

    sizes = hf_sizes()
    sources = args.only or list(SOURCES)
    jobs = []
    for source in sources:
        (DATA / source).mkdir(parents=True, exist_ok=True)
        for item in SOURCES[source]:
            jobs.append({**resolve(item, sizes), "_source": source})

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.workers) as pool:
        results = list(pool.map(lambda job: download(job, DATA / job["_source"]), jobs))

    files = results
    failures = sum(1 for r in results if r["status"] == "error")
    MANIFEST.parent.mkdir(parents=True, exist_ok=True)
    MANIFEST.write_text(
        json.dumps(
            {
                "schema": "chemex.v015.download-manifest/1",
                "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "files": sorted(files, key=lambda r: (r["source"], r["name"])),
                "failures": failures,
            },
            indent=2,
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    total = sum(r.get("bytes", 0) for r in files)
    print(f"\n{len(files)} files, {total / 1e6:.1f} MB, failures={failures}")
    print(f"manifest: {MANIFEST}")
    return 1 if failures else 0


def source_of(job: dict) -> str:
    return job["_source"]


if __name__ == "__main__":
    sys.exit(main())
