#!/usr/bin/env python3
"""Materialize deterministic development/holdout images and published gold SMILES."""
from __future__ import annotations

import hashlib
import io
import json
from functools import lru_cache
from pathlib import Path
import sys

import pyarrow.parquet as pq
from PIL import Image
from rdkit import Chem, RDLogger

RDLogger.DisableLog("rdApp.*")
REPO = Path(__file__).resolve().parents[3]
TMP = REPO / "tmp" / "v012-molecule"
FIXTURES = REPO / "benchmark" / "fixtures" / "ocsr-v012"
MANIFESTS = REPO / "benchmark" / "manifests" / "v012" / "molecule"
CONFIG = json.loads((REPO / "benchmark" / "configs" / "v012" / "molecule" / "selection.json").read_text(encoding="utf-8"))


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@lru_cache(maxsize=None)
def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def canonical(smiles: str, connectivity: bool = False) -> tuple[str | None, str | None]:
    try:
        mol = Chem.MolFromSmiles(smiles)
        if mol is None:
            return None, "rdkit_parse_returned_none"
        if connectivity:
            mol = Chem.Mol(mol)
            Chem.RemoveStereochemistry(mol)
        return Chem.MolToSmiles(mol, canonical=True, isomericSmiles=True), None
    except Exception as exc:  # diagnostic, never a gold correction
        return None, f"{type(exc).__name__}: {exc}"


def image_bytes(value) -> tuple[bytes, str | None]:
    if isinstance(value, dict):
        payload = value.get("bytes")
        source_path = value.get("path")
        if payload is not None:
            return bytes(payload), source_path
        if source_path:
            candidate = Path(source_path)
            if candidate.exists():
                return candidate.read_bytes(), source_path
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value), None
    raise ValueError(f"unsupported parquet image value: {type(value).__name__}")


def emit_row(dataset: str, row_index: int, row: dict, split: str) -> dict:
    raw, parquet_image_path = image_bytes(row["image"])
    with Image.open(io.BytesIO(raw)) as im:
        image_format = im.format
        width, height = im.size
        im.verify()
    extension = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(image_format, ".bin")
    original_id = str(row["image_id"])
    sample_id = f"{dataset.lower().replace('-', '_')}-{split}-{row_index:05d}"
    relative = Path("images") / dataset / f"{sample_id}{extension}"
    destination = FIXTURES / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(raw)
    gold = row["SMILES"]
    if not isinstance(gold, str) or not gold.strip():
        gold = "" if gold is None else str(gold)
    stereo, stereo_error = canonical(gold) if gold else (None, "empty_gold")
    connectivity, connectivity_error = canonical(gold, connectivity=True) if gold else (None, "empty_gold")
    return {
        "sampleId": sample_id,
        "datasetId": dataset,
        "split": split,
        "sourceRowIndex": row_index,
        "sourceImageId": original_id,
        "sourceParquet": f"tmp/v012-molecule/data/{dataset}/test-00000-of-00001.parquet",
        "sourceParquetSha256": sha256_file(TMP / "data" / dataset / "test-00000-of-00001.parquet"),
        "sourceParquetImagePath": parquet_image_path,
        "imagePath": (Path("benchmark/fixtures/ocsr-v012") / relative).as_posix(),
        "imageBytes": len(raw),
        "imageSha256": sha256_bytes(raw),
        "imageFormat": image_format,
        "imageWidth": width,
        "imageHeight": height,
        "goldSource": "Keylab/OCSR-Benchmarks field SMILES (published benchmark gold)",
        "goldSmilesRaw": gold,
        "goldSmilesSha256": sha256_bytes(gold.encode("utf-8")),
        "goldValidRdkit": stereo is not None,
        "goldCanonicalStereo": stereo,
        "goldCanonicalConnectivity": connectivity,
        "goldError": stereo_error or connectivity_error,
    }


def main() -> None:
    records = []
    for dataset in CONFIG["datasets"]:
        parquet_path = TMP / "data" / dataset / "test-00000-of-00001.parquet"
        reader = pq.ParquetFile(parquet_path)
        wanted_stop = CONFIG["holdoutRows"]["stop"]
        seen = 0
        finished = False
        for batch in reader.iter_batches(batch_size=wanted_stop):
            rows = batch.to_pylist()
            for offset, row in enumerate(rows):
                index = seen + offset
                if index >= wanted_stop:
                    finished = True
                    break
                if CONFIG["developmentRows"]["start"] <= index < CONFIG["developmentRows"]["stop"]:
                    records.append(emit_row(dataset, index, row, "development"))
                elif CONFIG["holdoutRows"]["start"] <= index < CONFIG["holdoutRows"]["stop"]:
                    records.append(emit_row(dataset, index, row, "holdout"))
            seen += len(rows)
            if finished or seen >= wanted_stop:
                break
        if sum(1 for r in records if r["datasetId"] == dataset and r["split"] == "holdout") != 50:
            raise RuntimeError(f"{dataset}: fewer than 50 holdout rows")
    FIXTURES.mkdir(parents=True, exist_ok=True)
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    for split in ("development", "holdout"):
        selected = [record for record in records if record["split"] == split]
        path = FIXTURES / f"{split}.jsonl"
        path.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in selected), encoding="utf-8", newline="\n")
    source_downloads = json.loads((TMP / "source-downloads.json").read_text(encoding="utf-8"))
    manifest = {
        "schemaVersion": "chemex-v012-ocsr-fixture-manifest/1.0.0",
        "selectionConfig": CONFIG,
        "sourceRepository": source_downloads["datasetRepository"],
        "sourceRevision": source_downloads["datasetRevision"],
        "sourceFiles": [r for r in source_downloads["records"] if r["path"].startswith("tmp/v012-molecule/data/")],
        "counts": {
            "development": sum(r["split"] == "development" for r in records),
            "holdout": sum(r["split"] == "holdout" for r in records),
            "holdoutByDataset": {d: sum(r["split"] == "holdout" and r["datasetId"] == d for r in records) for d in CONFIG["datasets"]},
            "invalidGoldHoldout": sum(r["split"] == "holdout" and not r["goldValidRdkit"] for r in records),
        },
        "files": {},
    }
    for split in ("development", "holdout"):
        path = FIXTURES / f"{split}.jsonl"
        manifest["files"][split] = {
            "path": path.relative_to(REPO).as_posix(),
            "sha256": sha256_file(path),
        }
    manifest_path = MANIFESTS / "fixtures.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(json.dumps({"manifest": manifest_path.relative_to(REPO).as_posix(), "counts": manifest["counts"]}, indent=2))


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
        raise
