#!/usr/bin/env python3
"""Download immutable public OCSR sources and record hashes/licenses.

Only acquisition is performed here. Dataset selection and scoring live in separate scripts.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import time
import urllib.request

REPO = Path(__file__).resolve().parents[3]
TMP = REPO / "tmp" / "v012-molecule"
DATA = TMP / "data"
MODEL = TMP / "models"

DATASETS = ("ACS", "CLEF", "JPO", "WildMol-10K")
HF_DATA = "https://huggingface.co/datasets/Keylab/OCSR-Benchmarks"
HF_MODEL = "https://huggingface.co/yujieq/MolScribe"
DATA_REVISION = "2fdcdc59067acb36d84ddc82c1ace24c91d5ad71"
MODEL_REVISION = "a0189776b7415b82795c7ee81eed311bf5c8724b"
CHECKPOINT = "swin_base_char_aux_1m680k.pth"
EXPECTED = {
    "ACS/test-00000-of-00001.parquet": "b16857a4accba1d3d991113257d216cb1a086cc4fd130b7dcaa42392b29c9227",
    "swin_base_char_aux_1m680k.pth": "32821fa4ba8d17f9a92e374601438c5e757947dbf1141e9ad0ef51cccfa1c501",
}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(8 << 20), b""):
            h.update(block)
    return h.hexdigest()


def download(url: str, path: Path) -> dict:
    path.parent.mkdir(parents=True, exist_ok=True)
    started = time.perf_counter()
    request = urllib.request.Request(url, headers={"User-Agent": "ChemEx-v012-OCSR-benchmark/1.0"})
    with urllib.request.urlopen(request, timeout=120) as response, path.with_suffix(path.suffix + ".part").open("wb") as out:
        final_url = response.geturl()
        status = getattr(response, "status", None)
        while True:
            block = response.read(8 << 20)
            if not block:
                break
            out.write(block)
    part = path.with_suffix(path.suffix + ".part")
    part.replace(path)
    return {
        "url": url,
        "resolvedUrl": final_url,
        "httpStatus": status,
        "path": path.relative_to(REPO).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": sha256(path),
        "downloadSeconds": round(time.perf_counter() - started, 3),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", action="store_true")
    parser.add_argument("--weights-only", action="store_true")
    args = parser.parse_args()
    records = []
    if not args.weights_only:
        for dataset in DATASETS:
            name = f"{dataset}/test-00000-of-00001.parquet"
            url = f"{HF_DATA}/resolve/{DATA_REVISION}/{name}?download=true"
            records.append(download(url, DATA / name))
        for name in ("README.md", "LICENSE"):
            records.append(download(f"{HF_DATA}/resolve/{DATA_REVISION}/{name}", DATA / name))
    if args.weights or args.weights_only:
        records.append(download(f"{HF_MODEL}/resolve/{MODEL_REVISION}/{CHECKPOINT}?download=true", MODEL / CHECKPOINT))
        records.append(download(f"{HF_MODEL}/resolve/{MODEL_REVISION}/README.md", MODEL / "README.md"))
    for record in records:
        expected = EXPECTED.get(Path(record["path"]).name if record["path"].endswith(".pth") else "/".join(record["path"].split("/")[-2:]))
        record["expectedSha256"] = expected
        record["hashVerified"] = expected is None or expected == record["sha256"]
        print(json.dumps(record, ensure_ascii=False), flush=True)
    output = TMP / "source-downloads.json"
    if args.weights_only and output.exists():
        previous = json.loads(output.read_text(encoding="utf-8")).get("records", [])
        by_path = {record["path"]: record for record in previous}
        by_path.update({record["path"]: record for record in records})
        records = list(by_path.values())
    output.write_text(json.dumps({
        "datasetRepository": HF_DATA,
        "datasetRevision": DATA_REVISION,
        "modelRepository": HF_MODEL,
        "modelRevision": MODEL_REVISION,
        "checkpoint": CHECKPOINT,
        "records": records,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
