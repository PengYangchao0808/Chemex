"""T3 real molecular-structure benchmark: vision-model OCSR on public OCSR-Benchmarks.

Data: huggingface `Keylab/OCSR-Benchmarks` (public, gated=false), pinned revision.
For each real molecule image the model must return SMILES only; every prediction is canonicalised
with RDKit and scored against the dataset reference at two levels:

  connectivityExactMatch : non-isomeric canonical SMILES equality
  stereoAwareExactMatch  : isomeric canonical SMILES equality
  invalidSmilesRate      : prediction unparseable by RDKit

References that RDKit cannot parse (R-group / Markush labels) are excluded from the match
denominators and reported separately. No prediction is repaired toward the reference.

Usage:
  python benchmark/v012/molecule/vision_ocsr.py --samples ACS=80 CLEF=60 JPO=60 \
      --out benchmark/runs/v012-molecule-vision
"""
from __future__ import annotations

import argparse
import base64
import concurrent.futures
import hashlib
import json
import pathlib
import random
import re
import sys
import time
import urllib.error
import urllib.request
import uuid

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
from benchmark.runners import _read_credential  # noqa: E402

DATASET = "Keylab/OCSR-Benchmarks"
REVISION = "2fdcdc59067acb36d84ddc82c1ace24c91d5ad71"
BASE = f"https://huggingface.co/datasets/{DATASET}/resolve/{REVISION}"
CONFIGS = ("ACS", "CLEF", "JPO")
PROMPT = (
    "You are an optical chemical structure recognition (OCSR) system. "
    "Convert the molecule drawing in this image into one SMILES string. "
    "Reply with ONLY the SMILES on a single line: no prose, no markdown, no label, no explanation. "
    "If the drawing contains R-groups, use [*:1]-style dummy atoms only when a label is a generic R group."
)
FENCE = re.compile(r"^```[a-zA-Z]*\s*|\s*```$")


def fetch(url: str, timeout: int = 300) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "chemex-v012-ocsr/1.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def load_rows(config: str, limit: int, seed: int) -> list[dict]:
    # The base Anaconda pyarrow build predates NumPy 2.x; a NumPy-2-compatible wheel is kept in an
    # isolated dir (never installed into the shared environment).
    local_libs = REPO / "tmp" / "v012-molecule" / "pylibs"
    if local_libs.is_dir() and str(local_libs) not in sys.path:
        sys.path.insert(0, str(local_libs))
    import pyarrow.parquet as pq

    cache = REPO / "benchmark" / "fixtures" / "ocsr-v012" / "parquet"
    cache.mkdir(parents=True, exist_ok=True)
    path = cache / f"{config}.parquet"
    if not path.is_file():
        data = fetch(f"{BASE}/{config}/test-00000-of-00001.parquet")
        path.write_bytes(data)
    table = pq.ParquetFile(path).read()
    names = table.column_names
    rows = table.to_pylist()
    rng = random.Random(seed)
    if limit and len(rows) > limit:
        index = sorted(rng.sample(range(len(rows)), limit))
        rows = [rows[i] for i in index]
    out = []
    for offset, row in enumerate(rows):
        image = row.get("image") or {}
        raw = image.get("bytes") if isinstance(image, dict) else None
        if raw is None:
            continue
        out.append({
            "sampleId": f"{config}-{offset:04d}",
            "config": config,
            "imageId": row.get("image_id"),
            "imageBytes": raw,
            "imageSha256": hashlib.sha256(raw).hexdigest(),
            "goldSmiles": row.get("SMILES"),
            "columns": names,
        })
    return out


def ask(sample: dict, model: str, api_key: str, timeout: int, retries: int = 3) -> dict:
    b64 = base64.b64encode(sample["imageBytes"]).decode()
    body = {
        "model": model,
        "messages": [{
            "role": "user",
            "content": [
                {"type": "text", "text": PROMPT},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64}},
            ],
        }],
        "max_tokens": 8000,
        "temperature": 0.0,
        "reasoning_effort": "low",
        "stream": False,
    }
    request = urllib.request.Request(
        "https://opencode.ai/inference/go/v1/chat/completions",
        data=json.dumps(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
            "User-Agent": "chemex-v012-ocsr/1.0",
            "x-opencode-session": str(uuid.uuid5(uuid.NAMESPACE_URL, "chemex-v012-ocsr:" + sample["sampleId"])),
        },
        method="POST",
    )
    started = time.perf_counter()
    last = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
            choice = (payload.get("choices") or [{}])[0]
            message = choice.get("message") or {}
            text = message.get("content") or ""
            if isinstance(text, list):
                text = "".join(part.get("text", "") for part in text if isinstance(part, dict))
            return {
                "rawResponse": text,
                "usage": payload.get("usage"),
                "finishReason": choice.get("finish_reason"),
                "attempts": attempt + 1,
                "wallTimeSeconds": round(time.perf_counter() - started, 3),
                "httpStatus": 200,
            }
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", "replace")[:600]
            last = {"httpStatus": exc.code, "rawResponse": "", "error": f"HTTP {exc.code}: {detail}",
                    "attempts": attempt + 1, "wallTimeSeconds": round(time.perf_counter() - started, 3)}
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(min(30.0, 3.0 * 2 ** attempt))
                continue
            return last
        except Exception as exc:  # noqa: BLE001
            last = {"httpStatus": None, "rawResponse": "", "error": f"{type(exc).__name__}: {exc}",
                    "attempts": attempt + 1, "wallTimeSeconds": round(time.perf_counter() - started, 3)}
            if attempt < retries:
                time.sleep(min(30.0, 3.0 * 2 ** attempt))
                continue
            return last
    return last or {"rawResponse": "", "error": "unknown", "attempts": 0}


def clean_smiles(text: str) -> str:
    if not text:
        return ""
    line = [item.strip() for item in str(text).strip().splitlines() if item.strip()]
    if not line:
        return ""
    candidate = FENCE.sub("", line[0]).strip().strip("`").strip()
    candidate = candidate.replace("SMILES:", "").replace("smiles:", "").strip()
    return candidate.split()[0] if candidate else ""


def canonical(smiles: str) -> dict:
    from rdkit import Chem, RDLogger

    RDLogger.DisableLog("rdApp.*")
    value = {"input": smiles, "valid": False, "canonical": None, "connectivity": None, "formula": None, "error": None}
    if not smiles:
        value["error"] = "empty"
        return value
    try:
        mol = Chem.MolFromSmiles(smiles)
    except Exception as exc:  # noqa: BLE001
        value["error"] = f"{type(exc).__name__}: {exc}"
        return value
    if mol is None:
        value["error"] = "unparseable"
        return value
    value["valid"] = True
    value["canonical"] = Chem.MolToSmiles(mol, isomericSmiles=True)
    value["connectivity"] = Chem.MolToSmiles(mol, isomericSmiles=False)
    try:
        from rdkit.Chem import rdMolDescriptors
        value["formula"] = rdMolDescriptors.CalcMolFormula(mol)
    except Exception:  # noqa: BLE001
        pass
    return value


def score_sample(sample: dict, prediction: str) -> dict:
    gold = canonical(sample.get("goldSmiles") or "")
    pred = canonical(prediction)
    stereo_match = bool(gold["valid"] and pred["valid"] and gold["canonical"] == pred["canonical"])
    connectivity_match = bool(gold["valid"] and pred["valid"] and gold["connectivity"] == pred["connectivity"])
    return {
        "gold": gold,
        "prediction": pred,
        "stereoAwareExactMatch": stereo_match,
        "connectivityExactMatch": connectivity_match,
        "formulaMatch": bool(gold.get("formula") and pred.get("formula") and gold["formula"] == pred["formula"]),
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--samples", nargs="+", default=["ACS=80", "CLEF=60", "JPO=60"])
    parser.add_argument("--out", default="benchmark/runs/v012-molecule-vision")
    parser.add_argument("--model", default="deepseek-v4.1-flash")
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--timeout", type=int, default=300)
    parser.add_argument("--seed", type=int, default=20261203)
    parser.add_argument("--limit", type=int, default=0, help="debug: stop after N samples")
    args = parser.parse_args()

    out = REPO / args.out
    (out / "raw").mkdir(parents=True, exist_ok=True)
    api_key = _read_credential("OPENCODE_GO_API_KEY")
    if not api_key:
        raise SystemExit("missing credential OPENCODE_GO_API_KEY")
    samples: list[dict] = []
    for spec in args.samples:
        config, _, count = spec.partition("=")
        config = config.upper()
        if config not in CONFIGS:
            raise SystemExit(f"unknown config {config}")
        rows = load_rows(config, int(count or 0), args.seed)
        print(f"{config}: {len(rows)} rows", flush=True)
        samples.extend(rows)
    if args.limit:
        samples = samples[: args.limit]
    records = []

    def work(sample: dict) -> dict:
        answer = ask(sample, args.model, api_key, args.timeout)
        prediction = clean_smiles(answer.get("rawResponse") or "")
        scoring = score_sample(sample, prediction)
        record = {
            "schemaVersion": "chemex-v012-ocsr-sample/1.0.0",
            "sampleId": sample["sampleId"],
            "config": sample["config"],
            "imageId": sample["imageId"],
            "imageSha256": sample["imageSha256"],
            "goldSmiles": sample["goldSmiles"],
            "datasetRevision": REVISION,
            "model": args.model,
            "prompt": PROMPT,
            "rawResponse": answer.get("rawResponse"),
            "predictedSmiles": prediction,
            "httpStatus": answer.get("httpStatus"),
            "finishReason": answer.get("finishReason"),
            "attempts": answer.get("attempts"),
            "wallTimeSeconds": answer.get("wallTimeSeconds"),
            "usage": answer.get("usage"),
            "error": answer.get("error"),
            **{key: scoring[key] for key in ("gold", "prediction", "stereoAwareExactMatch", "connectivityExactMatch", "formulaMatch")},
        }
        (out / "raw" / f"{sample['sampleId']}.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return record

    with concurrent.futures.ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        for index, record in enumerate(pool.map(work, samples), 1):
            records.append(record)
            if index % 10 == 0:
                print(f"  {index}/{len(samples)} done", flush=True)
    (out / "samples.jsonl").write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in records) + "\n", encoding="utf-8")

    by_config: dict[str, dict] = {}
    for config in sorted({row["config"] for row in records}):
        rows = [row for row in records if row["config"] == config]
        by_config[config] = summarize(rows)
    overall = summarize(records)
    summary = {
        "schemaVersion": "chemex-v012-ocsr-summary/1.0.0",
        "generatedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "dataset": DATASET,
        "datasetRevision": REVISION,
        "model": args.model,
        "task": "image -> SMILES (single call, no tools, no reference access)",
        "samples": len(records),
        "overall": overall,
        "byConfig": by_config,
        "notes": [
            "A reference SMILES that RDKit cannot parse (R-group/Markush labels) is excluded from match denominators and counted as goldUnparseable.",
            "No prediction is repaired or canonicalised toward the reference; the model output is scored as produced (RDKit canonicalisation only for comparison).",
        ],
    }
    (out / "scores.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"samples": len(records), "overall": overall}, ensure_ascii=False, indent=2))
    return 0


def summarize(rows: list[dict]) -> dict:
    valid = [row for row in rows if row["prediction"]["valid"]]
    gold_valid = [row for row in rows if row["gold"]["valid"]]
    matchable = [row for row in rows if row["gold"]["valid"]]
    connectivity = sum(1 for row in matchable if row["connectivityExactMatch"])
    stereo = sum(1 for row in matchable if row["stereoAwareExactMatch"])
    connected_but_flat = sum(1 for row in matchable if row["connectivityExactMatch"] and not row["stereoAwareExactMatch"])
    total = len(rows)
    return {
        "samples": total,
        "invalidSmilesRate": (1 - len(valid) / total) if total else None,
        "validPredictions": len(valid),
        "goldParseable": len(gold_valid),
        "goldUnparseable": total - len(gold_valid),
        "matchableSamples": len(matchable),
        "connectivityExactMatch": (connectivity / len(matchable)) if matchable else None,
        "connectivityMatched": connectivity,
        "stereoAwareExactMatch": (stereo / len(matchable)) if matchable else None,
        "stereoMatched": stereo,
        "connectivityOnlyLoss": connected_but_flat,
        "emptyResponses": sum(1 for row in rows if not row["predictedSmiles"]),
        "transportFailures": sum(1 for row in rows if row.get("httpStatus") != 200),
        "averageAttempts": (sum(int(row.get("attempts") or 0) for row in rows) / total) if total else None,
        "averageWallTimeSeconds": (sum(float(row.get("wallTimeSeconds") or 0) for row in rows) / total) if total else None,
        "totalPromptTokens": sum(int((row.get("usage") or {}).get("prompt_tokens") or 0) for row in rows),
        "totalCompletionTokens": sum(int((row.get("usage") or {}).get("completion_tokens") or 0) for row in rows),
    }


if __name__ == "__main__":
    raise SystemExit(main())
