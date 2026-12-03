#!/usr/bin/env python3
"""Fetch a pinned RxnMiner Silver complex-scope sample for consistency/stress tests only.

The upstream extraction is always machine_extracted, never Gold.  The script uses only the
HuggingFace API/datasets-server, pins every request to one commit, and stores each selected
image plus its unmodified machine extraction and SHA-256.  It deliberately computes no Gold
accuracy metric.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "benchmark" / "fixtures" / "rxnminer-silver-v012"
DATASET = "UniParser/RxnMiner-Dataset"
PINNED_REVISION = "7ae6716ee4770ca5095afbc5b5ecbef8f5bfd05b"
API = "https://huggingface.co/api/datasets/UniParser/RxnMiner-Dataset"
ROWS = "https://datasets-server.huggingface.co/rows"
USER_AGENT = "chemex-v012-a4-autonomous/1.0"


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def save_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")


def fetch_bytes(url: str, timeout: int, retries: int) -> tuple[bytes, dict]:
    last_error = None
    for attempt in range(retries + 1):
        started = time.perf_counter()
        try:
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(request, timeout=timeout) as response:
                payload = response.read()
                meta = {
                    "status": response.status,
                    "contentType": response.headers.get("Content-Type"),
                    "bytes": len(payload),
                    "attempts": attempt + 1,
                    "wallTimeSeconds": round(time.perf_counter() - started, 6),
                }
                return payload, meta
        except (urllib.error.URLError, urllib.error.HTTPError, OSError) as exc:
            last_error = f"{type(exc).__name__}: {exc}"
            if attempt < retries:
                time.sleep(min(20.0, 1.5 * (2**attempt)))
    raise RuntimeError(f"fetch failed after {retries + 1} attempts: {last_error}; url={url.split('?')[0]}")


def condition_key(reaction: dict) -> str:
    conditions = reaction.get("conditions") or []
    normalized = []
    for group in conditions:
        if isinstance(group, list):
            normalized.append(tuple(sorted((str(x.get("role") or ""), str(x.get("text") or "").strip()) for x in group if isinstance(x, dict))))
        elif isinstance(group, dict):
            normalized.append(((str(group.get("role") or ""), str(group.get("text") or "").strip()),))
    return json.dumps(normalized, ensure_ascii=False, sort_keys=True)


def iter_molecules(extraction: dict):
    for collection in ("selected_examples", "reaction_templates"):
        for reaction in extraction.get(collection) or []:
            if not isinstance(reaction, dict):
                continue
            for role in ("reactants", "products", "reagents"):
                for molecule in reaction.get(role) or []:
                    if isinstance(molecule, dict):
                        yield molecule


def selection_features(row: dict, extraction: dict) -> dict:
    selected = extraction.get("selected_examples") or []
    templates = extraction.get("reaction_templates") or []
    molecules = list(iter_molecules(extraction))
    markush = sum(1 for molecule in molecules if bool((molecule.get("_source") or {}).get("markush")))
    dummy_smiles = sum(1 for molecule in molecules if "[*" in str(molecule.get("smiles") or "") or "[*:" in str(molecule.get("E-SMILES") or ""))
    condition_variants = len({condition_key(reaction) for reaction in selected if isinstance(reaction, dict) and reaction.get("conditions")})
    condition_roles = sorted({str(item.get("role")) for reaction in selected if isinstance(reaction, dict) for group in (reaction.get("conditions") or []) for item in (group if isinstance(group, list) else [group]) if isinstance(item, dict) and item.get("role")})
    identifiers = [str(molecule.get("identifier") or "") for molecule in molecules]
    rgroup_identifier = sum(1 for value in identifiers if any(token in value.lower() for token in ("r1", "r2", "r3", "r-group", "r =")))
    is_scope = bool(templates) and len(selected) >= 2
    condition_expansion = condition_variants >= 2
    complex_scope = is_scope and len(selected) >= 3 and (condition_expansion or markush > 0 or dummy_smiles > 0 or rgroup_identifier > 0)
    # Deterministic rank: broad condition expansions and explicit Markush evidence first, then large scopes.
    rank = (1000 if complex_scope else 0) + (100 if condition_expansion else 0) + min(condition_variants, 30) * 10 + min(markush + dummy_smiles + rgroup_identifier, 10) * 5 + min(len(selected), 50)
    return {
        "reactionCount": len(selected),
        "templateCount": len(templates),
        "conditionVariantCount": condition_variants,
        "conditionRoles": condition_roles,
        "markushMoleculeCount": markush,
        "dummySmilesCount": dummy_smiles,
        "rgroupIdentifierCount": rgroup_identifier,
        "multistep": bool(extraction.get("is_multistep") or row.get("is_multistep")),
        "reactionGraphEdgeCount": len(extraction.get("reaction_graph") or []),
        "isScope": is_scope,
        "conditionExpansion": condition_expansion,
        "complexScope": complex_scope,
        "selectionRank": rank,
    }


def stable_image_url(url: str) -> str:
    return url.split("?", 1)[0]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--target", type=int, default=100)
    parser.add_argument("--page-size", type=int, default=100, choices=range(1, 101))
    parser.add_argument("--max-rows", type=int, default=15000)
    parser.add_argument("--start-offset", type=int, default=0)
    parser.add_argument("--seed", type=int, default=20261203)
    parser.add_argument("--timeout", type=int, default=120)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--download-images", action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args()
    if not 1 <= args.target <= 100:
        raise SystemExit("--target must be in 1..100 for this frozen track")

    OUT.mkdir(parents=True, exist_ok=True)
    metadata_bytes, metadata_fetch = fetch_bytes(API, args.timeout, args.retries)
    metadata = json.loads(metadata_bytes.decode("utf-8"))
    resolved_revision = metadata.get("sha")
    if resolved_revision != PINNED_REVISION:
        raise SystemExit(f"revision drift: API sha {resolved_revision!r} != pinned {PINNED_REVISION!r}")
    save_json(OUT / "source-metadata.json", metadata)
    provenance = {
        "schemaVersion": "rxnminer-silver-v012-provenance/1.0.0",
        "dataset": DATASET,
        "revision": PINNED_REVISION,
        "revisionSource": API,
        "revisionResolvedFromApi": True,
        "referenceConfidence": "machine_extracted",
        "silverIsNeverGold": True,
        "goldAccuracyComputed": False,
        "sourceMetadataSha256": sha256_bytes(metadata_bytes),
        "sourceMetadataFetch": metadata_fetch,
        "startedAt": utc_now(),
        "selection": {
            "rule": "templates>=1 AND reactions>=3 AND (condition variants>=2 OR explicit Markush/dummy/R-group evidence)",
            "target": args.target,
            "startOffset": args.start_offset,
            "maxRows": args.max_rows,
            "seed": args.seed,
            "note": "Rows are ranked deterministically within each streamed page; seed is recorded for downstream representative stratification, not random answer-guided selection.",
        },
    }
    save_json(OUT / "provenance.json", provenance)

    candidates = []
    scanned = 0
    parse_errors = []
    offset = args.start_offset
    while len(candidates) < args.target and offset < args.max_rows:
        length = min(args.page_size, args.max_rows - offset)
        query = urllib.parse.urlencode({
            "dataset": DATASET,
            "config": "default",
            "split": "train",
            "offset": offset,
            "length": length,
            "revision": PINNED_REVISION,
        })
        url = ROWS + "?" + query
        payload_bytes, fetch_meta = fetch_bytes(url, args.timeout, args.retries)
        payload = json.loads(payload_bytes.decode("utf-8"))
        rows = payload.get("rows") or []
        print(f"rows offset={offset} returned={len(rows)} candidates={len(candidates)}", flush=True)
        if not rows:
            break
        page = []
        for envelope in rows:
            row_idx = int(envelope.get("row_idx"))
            row = envelope.get("row") or {}
            scanned += 1
            try:
                extraction_raw = row.get("extraction") or "{}"
                extraction = json.loads(extraction_raw)
                features = selection_features(row, extraction)
            except (json.JSONDecodeError, TypeError, AttributeError) as exc:
                parse_errors.append({"rowIdx": row_idx, "id": row.get("id"), "error": f"{type(exc).__name__}: {exc}"})
                continue
            image = row.get("image") or {}
            page.append({
                "rowIdx": row_idx,
                "id": str(row.get("id") or f"row-{row_idx}"),
                "image": image,
                "extractionRaw": extraction_raw,
                "extraction": extraction,
                "features": features,
                "upstream": {key: row.get(key) for key in ("num_reactions", "num_templates", "is_multistep", "answer_complete", "model", "elapsed_sec", "tool_calls", "llm_calls", "input_tokens", "output_tokens", "reasoning_tokens", "source_dataset")},
                "rowsEndpoint": url.split("?", 1)[0],
                "rowsRequestSha256": sha256_bytes(url.encode("utf-8")),
                "rowPayloadSha256": sha256_bytes(json.dumps(row, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")),
                "http": fetch_meta,
            })
        # Prefer complex figures, but retain deterministic row order within equal rank.
        page.sort(key=lambda item: (-item["features"]["selectionRank"], item["rowIdx"]))
        for item in page:
            if item["features"]["complexScope"] and len(candidates) < args.target:
                candidates.append(item)
        offset += len(rows)
        # Do not stream the entire corpus after the target has been reached.
        if len(candidates) >= args.target:
            break

    selected = candidates[: args.target]
    records = []
    image_errors = []
    for index, item in enumerate(selected):
        figure_id = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in item["id"])
        image = item["image"]
        src = image.get("src")
        image_record = {"path": None, "sha256": None, "bytes": 0, "download": None}
        if args.download_images and src:
            suffix = ".jpg" if "jpg" in str(src).lower() or "jpeg" in str(src).lower() else ".png"
            image_path = OUT / "images" / f"{figure_id}{suffix}"
            try:
                if image_path.is_file():
                    image_bytes = image_path.read_bytes()
                    download = {"resumed": True, "attempts": 0}
                else:
                    image_bytes, download = fetch_bytes(src, args.timeout, args.retries)
                    image_path.parent.mkdir(parents=True, exist_ok=True)
                    image_path.write_bytes(image_bytes)
                image_record = {
                    "path": image_path.relative_to(REPO).as_posix(),
                    "sha256": sha256_bytes(image_bytes),
                    "bytes": len(image_bytes),
                    "download": download,
                    "width": image.get("width"),
                    "height": image.get("height"),
                    "sourceUrlWithoutSignature": stable_image_url(src),
                }
            except (RuntimeError, OSError) as exc:
                image_errors.append({"rowIdx": item["rowIdx"], "id": item["id"], "error": str(exc)})
        reference = {
            "schemaVersion": "rxnminer-silver-machine-reference/1.0.0",
            "dataset": DATASET,
            "revision": PINNED_REVISION,
            "figureId": item["id"],
            "rowIdx": item["rowIdx"],
            "referenceConfidence": "machine_extracted",
            "humanVerified": False,
            "candidateOnly": True,
            "goldAccuracyEligible": False,
            "selectionFeatures": item["features"],
            "upstream": item["upstream"],
            "image": image_record,
            "extraction": item["extraction"],
            "extractionRawSha256": sha256_bytes(item["extractionRaw"].encode("utf-8")),
        }
        reference_path = OUT / "references" / f"{figure_id}.json"
        save_json(reference_path, reference)
        records.append({
            "sampleId": f"silver-{index + 1:03d}-{figure_id}",
            "figureId": item["id"],
            "rowIdx": item["rowIdx"],
            "referenceConfidence": "machine_extracted",
            "humanVerified": False,
            "candidateOnly": True,
            "features": item["features"],
            "image": image_record,
            "machineReference": reference_path.relative_to(REPO).as_posix(),
            "machineReferenceSha256": sha256_file(reference_path),
            "extractionRawSha256": reference["extractionRawSha256"],
            "rowPayloadSha256": item["rowPayloadSha256"],
            "rowsRequestSha256": item["rowsRequestSha256"],
        })
        print(f"selected {len(records)}/{args.target} {figure_id} image={bool(image_record['path'])}", flush=True)

    with (OUT / "index.jsonl").open("w", encoding="utf-8", newline="\n") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n")

    # Representative candidates are stratified deterministically.  They are not human verified.
    rng = random.Random(args.seed)
    strata = {
        "condition_expansion": [r for r in records if r["features"]["conditionExpansion"]],
        "markush_or_dummy": [r for r in records if r["features"]["markushMoleculeCount"] or r["features"]["dummySmilesCount"] or r["features"]["rgroupIdentifierCount"]],
        "multistep": [r for r in records if r["features"]["multistep"]],
    }
    representatives = []
    for stratum, members in strata.items():
        if not members:
            continue
        member = sorted(members, key=lambda r: (-r["features"]["selectionRank"], r["rowIdx"]))[0]
        if all(x["sampleId"] != member["sampleId"] for x in representatives):
            representatives.append({"sampleId": member["sampleId"], "figureId": member["figureId"], "stratum": stratum, "humanVerified": False, "candidateOnly": True, "auditStatus": "pending_agent_visual_spot_check"})
    # One seeded additional candidate makes the subset non-identical across selection policies without changing selection.
    remaining = [r for r in records if all(x["sampleId"] != r["sampleId"] for x in representatives)]
    if remaining:
        member = remaining[rng.randrange(len(remaining))]
        representatives.append({"sampleId": member["sampleId"], "figureId": member["figureId"], "stratum": "seeded_additional", "humanVerified": False, "candidateOnly": True, "auditStatus": "pending_agent_visual_spot_check"})
    save_json(OUT / "representative-candidates.json", {"humanVerificationAvailable": False, "status": "candidate", "representatives": representatives})

    manifest = {
        "schemaVersion": "rxnminer-silver-v012/1.0.0",
        "generatedAt": utc_now(),
        "datasetId": "rxnminer-silver-complex-scope-v012",
        "dataset": DATASET,
        "revision": PINNED_REVISION,
        "referenceConfidence": "machine_extracted",
        "humanVerified": False,
        "candidateOnly": True,
        "goldAccuracyComputed": False,
        "usage": ["consistency", "stress", "development"],
        "excludedUsage": ["gold_accuracy", "human_confirmed", "release_accuracy"],
        "selection": provenance["selection"],
        "rowsScanned": scanned,
        "lastOffset": offset,
        "parseErrors": parse_errors,
        "requestedFigures": args.target,
        "selectedFigures": len(records),
        "downloadedFigures": sum(1 for r in records if r["image"]["path"]),
        "verifiedImageHashes": sum(1 for r in records if r["image"]["sha256"]),
        "uniqueImageHashes": len({r["image"]["sha256"] for r in records if r["image"]["sha256"]}),
        "imageErrors": image_errors,
        "complexScopeFigures": sum(1 for r in records if r["features"]["complexScope"]),
        "conditionExpansionFigures": sum(1 for r in records if r["features"]["conditionExpansion"]),
        "markushOrDummyFigures": sum(1 for r in records if r["features"]["markushMoleculeCount"] or r["features"]["dummySmilesCount"] or r["features"]["rgroupIdentifierCount"]),
        "multistepFigures": sum(1 for r in records if r["features"]["multistep"]),
        "totalConcreteReactions": sum(r["features"]["reactionCount"] for r in records),
        "totalTemplates": sum(r["features"]["templateCount"] for r in records),
        "index": "benchmark/fixtures/rxnminer-silver-v012/index.jsonl",
        "indexSha256": sha256_file(OUT / "index.jsonl"),
        "representativeCandidates": "benchmark/fixtures/rxnminer-silver-v012/representative-candidates.json",
        "complete": len(records) == args.target and not image_errors and all(r["image"]["sha256"] for r in records),
    }
    save_json(OUT / "manifest.json", manifest)
    provenance["finishedAt"] = utc_now()
    provenance["manifestSha256"] = sha256_file(OUT / "manifest.json")
    save_json(OUT / "provenance.json", provenance)
    print(json.dumps({k: manifest[k] for k in ("selectedFigures", "downloadedFigures", "uniqueImageHashes", "conditionExpansionFigures", "markushOrDummyFigures", "multistepFigures", "rowsScanned", "complete")}, ensure_ascii=False, indent=2), flush=True)
    return 0 if manifest["complete"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
