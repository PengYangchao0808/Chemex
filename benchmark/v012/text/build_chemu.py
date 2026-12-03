"""Build the frozen ChemEx V0.1.2 ChEMU Extended corpus.

This scoped builder reuses the V0.1.1 ChEMU parser/normalizer without modifying it.
It preserves the original eight development documents, excludes the original 16
release documents from both new tiers, and freezes 100 disjoint holdout documents.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from benchmark.datasets import chemu as base  # noqa: E402
from benchmark.common import load_json, save_json, sha256_file, utc_now  # noqa: E402

BUILDER_VERSION = "0.1.2"
SEED = 20261203
LEGACY_DEV = [f"{i:04d}" for i in range(8)]
LEGACY_RELEASE = [f"{i:04d}" for i in range(8, 24)]
NEW_DEV = [f"{i:04d}" for i in range(24, 36)]
DEV_IDS = LEGACY_DEV + NEW_DEV
FIXTURE_REL = "benchmark/fixtures/chemu-v012"
MANIFEST_REL = "benchmark/manifests/v012/text"
GOLD_REL = f"{FIXTURE_REL}/gold-seed.json"
SPLIT_REL = f"{FIXTURE_REL}/split.json"
EXTENDED_PREFIX = "CHEMU_EXTENDED_JSON:"
ENTITY_TYPES = list(base.ENTITY_TYPES)

EXTENDED_INSTRUCTION = (
    " Additionally, preserve ALL ChEMU entity mentions (including repeated mentions, aliases, every "
    "temperature/time and every yield amount) in package meta.notes. Set meta.notes to the prefix "
    f"'{EXTENDED_PREFIX}' followed by one compact JSON object with exactly these ten keys: "
    + ", ".join(ENTITY_TYPES)
    + ". Each value must be an array of verbatim entity strings copied from the input, in document order; "
    "use [] when absent. Do not put annotation offsets or any reference answer in that object. This "
    "benchmark side channel is inside the valid ReviewPackage meta.notes string; the normal experiments/"
    "outcomes/evidence extraction remains mandatory. Use one document-level experiment whose entryLabel "
    "is the first procedural example/step label (or the source id if none); put every EXAMPLE_LABEL in "
    "the side channel rather than creating duplicate experiments for step markers."
)


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")


def goal_for(path: str, paper_id: str) -> str:
    return base.goal_for(path, paper_id) + EXTENDED_INSTRUCTION


NORMALIZATION_FAILURES = []
_BASE_BUILD_TEMPERATURE = base.build_temperature
_BASE_BUILD_TIME = base.build_time
_BASE_BUILD_YIELD = base.build_yield


def _safe_measure(builder, raw, kind):
    try:
        return builder(raw)
    except Exception as exc:  # preserve unparseable upstream text; never invent a value
        NORMALIZATION_FAILURES.append({"kind": kind, "raw": raw, "error": f"{type(exc).__name__}: {exc}"})
        return {"raw": raw, "value": None, "operator": None, "unit": None, "normalizationError": f"{type(exc).__name__}: {exc}"}


def _install_scoped_normalization_fallbacks():
    base.build_temperature = lambda norm, raw: _safe_measure(lambda value: _BASE_BUILD_TEMPERATURE(norm, value), raw, "temperature")
    base.build_time = lambda norm, raw: _safe_measure(lambda value: _BASE_BUILD_TIME(norm, value), raw, "time")

    def safe_yield(norm, percent_row, other_row):
        try:
            return _BASE_BUILD_YIELD(norm, percent_row, other_row)
        except Exception as exc:
            raw = (percent_row or other_row or {}).get("text", "not reported")
            NORMALIZATION_FAILURES.append({"kind": "yield", "raw": raw, "error": f"{type(exc).__name__}: {exc}"})
            return {"raw": raw, "value": None, "operator": "not_reported" if not (percent_row or other_row) else None,
                    "unit": None, "scope": None, "qualifier": "not_reported" if not (percent_row or other_row) else "missing",
                    "normalizationError": f"{type(exc).__name__}: {exc}"}
    base.build_yield = safe_yield


def parse_pair(source: Path, source_id: str):
    txt = source / f"{source_id}.txt"
    ann = source / f"{source_id}.ann"
    raw = txt.read_bytes()
    text = raw.decode("utf-8")
    rows = base.parse_annotations(ann)
    for row in rows:
        if text[row["start"]:row["end"]] != row["text"]:
            raise ValueError(f"offset mismatch {source_id} {row['annotationId']}")
    return txt, ann, raw, text, rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", required=True)
    parser.add_argument("--out", default=str(REPO_ROOT / FIXTURE_REL))
    parser.add_argument("--manifests", default=str(REPO_ROOT / MANIFEST_REL))
    parser.add_argument("--holdout-count", type=int, default=100)
    args = parser.parse_args(argv)
    source = Path(args.source)
    out = Path(args.out)
    manifests = Path(args.manifests)
    txt_ids = {p.stem for p in source.glob("*.txt")}
    ann_ids = {p.stem for p in source.glob("*.ann")}
    paired = sorted(txt_ids & ann_ids)
    if len(paired) != 900 or txt_ids != ann_ids:
        raise SystemExit(f"expected exactly 900 complete pairs; txt={len(txt_ids)} ann={len(ann_ids)} paired={len(paired)}")
    for required in DEV_IDS:
        if required not in paired:
            raise SystemExit(f"missing required dev pair {required}")

    # Content hashes, not just filenames, enforce isolation from historical and new dev documents.
    isolated_ids = LEGACY_DEV + LEGACY_RELEASE + NEW_DEV
    isolated_txt_hashes = {hashlib.sha256((source / f"{i}.txt").read_bytes()).hexdigest() for i in isolated_ids}
    holdout = []
    deferred = []
    for source_id in (i for i in paired if int(i) >= 200):
        if source_id in isolated_ids:
            continue
        digest = hashlib.sha256((source / f"{source_id}.txt").read_bytes()).hexdigest()
        if digest in isolated_txt_hashes:
            deferred.append({"sourceId": source_id, "reason": "byte-identical text occurs in dev/legacy exclusion set"})
            continue
        holdout.append(source_id)
        isolated_txt_hashes.add(digest)
        if len(holdout) >= args.holdout_count:
            break
    if len(holdout) < args.holdout_count:
        raise SystemExit(f"only {len(holdout)} isolated holdout documents available")
    if set(DEV_IDS) & set(holdout):
        raise SystemExit("dev/holdout source-id overlap")

    _install_scoped_normalization_fallbacks()
    norm = base.load_normalize()
    source_out = out / "source"
    ann_out = out / "annotations"
    ref_out = out / "references"
    source_out.mkdir(parents=True, exist_ok=True)
    ann_out.mkdir(parents=True, exist_ok=True)
    ref_out.mkdir(parents=True, exist_ok=True)
    selected = DEV_IDS + holdout
    experiments = []
    corpus_sha = {}
    annotation_sha = {}
    ref_sha = {}
    annotation_counts = {name: 0 for name in ENTITY_TYPES}
    attribution_counts = {}
    text_to_id = {}
    for source_id in selected:
        txt, ann, raw, text, rows = parse_pair(source, source_id)
        paper_id = f"chemu-{source_id}"
        duplicate = text_to_id.get(hashlib.sha256(raw).hexdigest())
        if duplicate is not None:
            raise SystemExit(f"duplicate selected source text: {source_id} and {duplicate}")
        text_to_id[hashlib.sha256(raw).hexdigest()] = source_id
        (source_out / f"{paper_id}.txt").write_bytes(raw)
        (ann_out / f"{paper_id}.ann").write_bytes(ann.read_bytes())
        corpus_sha[paper_id] = sha256_file(source_out / f"{paper_id}.txt")
        annotation_sha[paper_id] = sha256_file(ann_out / f"{paper_id}.ann")
        for row in rows:
            annotation_counts[row["type"]] += 1
        reference = {
            "schemaVersion": "chemu-entity-reference/0.1.2",
            "paperId": paper_id,
            "sourceId": source_id,
            "sourceTxtSha256": corpus_sha[paper_id],
            "sourceAnnSha256": annotation_sha[paper_id],
            "referenceConfidence": "human_annotated_upstream_not_independently_reannotated",
            "annotationKind": "ChEMU brat text-bound entities (T rows); no relation rows observed in this pair",
            "annotations": rows,
        }
        write_json(ref_out / f"{paper_id}.json", reference)
        ref_sha[paper_id] = sha256_file(ref_out / f"{paper_id}.json")
        groups, attribution = base.build_experiment_groups(source_id, text, rows)
        attribution_counts[attribution] = attribution_counts.get(attribution, 0) + 1
        for group in groups:
            experiments.append(base.build_experiment(norm, source_id, text, group, attribution, rows))

    tiers = {"dev": DEV_IDS, "holdout": holdout}
    gold = {
        "fixtureId": "chemu-v012",
        "fixtureVersion": BUILDER_VERSION,
        "generatedBy": "benchmark/v012/text/build_chemu.py",
        "status": "annotated_reference",
        "referenceConfidence": "human_annotated_upstream_not_independently_reannotated",
        "sourceVerified": True,
        "splitSeed": SEED,
        "source": {
            "corpus": "ReactionSeek v1.0.1-nc / examples/ChEMU/test_data",
            "pairsAvailable": len(paired),
            "pairsSelected": len(selected),
            "selectionRule": "legacy dev 0000-0007 + new dev 0024-0035; holdout from 0200 upward, content-hash isolated",
        },
        "parseRules": base.build_parse_rules(),
        "counts": {
            "papers": len(selected),
            "experiments": len(experiments),
            "devPapers": len(DEV_IDS),
            "holdoutPapers": len(holdout),
            "annotationsByType": annotation_counts,
            "attribution": dict(sorted(attribution_counts.items())),
        },
        "experiments": sorted(experiments, key=lambda e: (e["paperId"], e["entryLabel"])),
    }
    write_json(out / "gold-seed.json", gold)
    split = {
        "fixtureId": "chemu-v012",
        "splitVersion": BUILDER_VERSION,
        "seed": SEED,
        "frozen": True,
        "legacyHistory": {
            "devIds": LEGACY_DEV,
            "releaseIdsExcludedFromV012Tiers": LEGACY_RELEASE,
            "originalDevManifest": "benchmark/manifests/chemu-dev.json",
            "originalReleaseManifest": "benchmark/manifests/chemu-release.json",
            "originalDevManifestSha256": sha256_file(REPO_ROOT / "benchmark/manifests/chemu-dev.json"),
            "originalReleaseManifestSha256": sha256_file(REPO_ROOT / "benchmark/manifests/chemu-release.json"),
        },
        "dev": {"ids": DEV_IDS, "paperIds": [f"chemu-{i}" for i in DEV_IDS]},
        "holdout": {"ids": holdout, "paperIds": [f"chemu-{i}" for i in holdout]},
        "isolation": {
            "unit": "one txt/ann document-level snippet pair",
            "sourceIdOverlap": [],
            "byteIdenticalTextOverlap": [],
            "excludedForContentDuplication": deferred,
            "rule": "No source id or byte-identical text may occur in both tiers; all original release ids 0008-0023 are excluded from both new tiers.",
            "limitation": "The archive has no parent-patient/patent identifier map; isolation is proven at snippet id and byte-content level, not inferred parent-patent level.",
        },
    }
    write_json(out / "split.json", split)

    manifest_paths = {}
    for tier, ids in tiers.items():
        tasks = []
        task_meta = {}
        for source_id in ids:
            paper_id = f"chemu-{source_id}"
            task_id = f"task_chemu-{source_id}"
            path = f"{FIXTURE_REL}/source/{paper_id}.txt"
            paper_exps = [e for e in experiments if e["paperId"] == paper_id]
            tasks.append({
                "schemaVersion": "0.1.0",
                "taskId": task_id,
                "kind": "extract_text",
                "goal": goal_for(path, paper_id),
                "paperId": paper_id,
                "inputs": [{"role": "text", "path": path, "sha256": corpus_sha[paper_id], "note": "byte-identical ChEMU document-level snippet"}],
                "constraints": {"budgetTokens": 200000, "timeoutSeconds": 1800, "requireEvidence": True, "allowNetwork": False, "workspaceRoot": "."},
                "output": {"contract": "review-package/0.1.0"},
            })
            task_meta[task_id] = {
                "paperId": paper_id,
                "goldRef": GOLD_REL,
                "entityReferenceRef": f"{FIXTURE_REL}/references/{paper_id}.json",
                "entityReferenceSha256": ref_sha[paper_id],
                "sourceSha256": corpus_sha[paper_id],
                "annotationSha256": annotation_sha[paper_id],
                "experimentCount": len(paper_exps),
                "sourceAvailable": True,
                "split": tier,
                "historicalDev": source_id in LEGACY_DEV,
            }
        manifest = {
            "manifestId": f"chemex-v012-chemu.{tier}",
            "manifestVersion": BUILDER_VERSION,
            "generatedBy": "benchmark/v012/text/build_chemu.py",
            "origin": "reactionseek-v1.0.1-nc/examples/ChEMU/test_data",
            "tier": tier,
            "status": "declared",
            "seed": SEED,
            "splitRule": "Frozen source-id and byte-content isolation; holdout is answer-blind and never used for prompt/tool development.",
            "fixtureRef": FIXTURE_REL,
            "goldRef": GOLD_REL,
            "splitRef": SPLIT_REL,
            "referenceConfidence": "human_annotated_upstream_not_independently_reannotated",
            "taskCount": len(tasks),
            "experimentCount": sum(m["experimentCount"] for m in task_meta.values()),
            "sourceAvailableSummary": {"tasksWithSource": len(tasks), "tasksWithoutSource": 0},
            "tasks": tasks,
            "taskMeta": task_meta,
        }
        path = manifests / f"chemu-{tier}.json"
        write_json(path, manifest)
        manifest_paths[tier] = path

    legend = {
        "fixtureId": "chemu-v012",
        "fixtureVersion": BUILDER_VERSION,
        "builder": "benchmark/v012/text/build_chemu.py",
        "counts": gold["counts"],
        "annotationCounts": annotation_counts,
        "normalizationFailures": NORMALIZATION_FAILURES,
        "corpusSha256": dict(sorted(corpus_sha.items())),
        "annotationSha256": dict(sorted(annotation_sha.items())),
        "entityReferenceSha256": dict(sorted(ref_sha.items())),
        "selection": split,
        "extendedSideChannel": {
            "location": "ReviewPackage.meta.notes",
            "prefix": EXTENDED_PREFIX,
            "entityTypes": ENTITY_TYPES,
            "reason": "Frozen ReviewPackage/0.1.0 has no lossless ChEMU 10-type repeated-entity field; this declared string side channel keeps the shared contract valid and is scored separately from core fields.",
        },
        "notes": [
            "Original eight dev documents are retained byte-for-byte and flagged historicalDev.",
            "Original dev/release manifests are hashed and never modified.",
            "References are upstream ChEMU human annotations, not machine-generated silver and not newly re-annotated by this run.",
            "No SMILES/structures exist in these annotations; structure metrics are not applicable.",
        ],
    }
    write_json(out / "legend.json", legend)
    summary = {
        "schemaVersion": "chemex-v012-chemu-build/1.0.0",
        "generatedAt": utc_now(),
        "sourceDir": str(source),
        "pairsAvailable": len(paired),
        "dev": len(DEV_IDS),
        "historicalDev": len(LEGACY_DEV),
        "holdout": len(holdout),
        "total": len(selected),
        "experiments": len(experiments),
        "annotationsByType": annotation_counts,
        "goldSha256": sha256_file(out / "gold-seed.json"),
        "splitSha256": sha256_file(out / "split.json"),
        "legendSha256": sha256_file(out / "legend.json"),
        "manifests": {tier: {"path": str(path.relative_to(REPO_ROOT).as_posix()), "sha256": sha256_file(path)} for tier, path in manifest_paths.items()},
        "isolation": split["isolation"],
    }
    write_json(out / "build-summary.json", summary)
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
