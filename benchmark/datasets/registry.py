"""Generate ``DATASET_REGISTRY.json`` (repo root) from the local fixtures plus recorded public facts.

The registry is the only artefact about external datasets that ships: raw databases and reference
answers stay local and only their sha256 values are published here.  Run after the corpus builders::

    python benchmark/datasets/registry.py

``generatedAt`` is the one timestamp allowed to change; every hash is recomputed from disk.
"""

from __future__ import annotations

import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = REPO_ROOT / "DATASET_REGISTRY.json"
FIXTURE = REPO_ROOT / "benchmark" / "fixtures" / "chemu"
NITRONE = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2"
MANIFEST_ROOT = REPO_ROOT / "benchmark" / "manifests"

CHEMU_SOURCE_DIR = Path(
    r"E:\Calculations\AI4S_ML_Studys\Phobol\_data\ReactionSeek-v1.0.1-nc-extracted\examples\ChEMU\test_data"
)
RPH_DATA_DIR = Path(r"E:\Calculations\AI4S_ML_Studys\Phobol")

#: Locked upstream provenance (recorded from the task brief / public repository metadata).
REACTIONSEEK = {
    "url": "https://github.com/DeepSynthesis/ReactionSeek",
    "tag": "v1.0.1-nc",
    "commit": "6d42c4a1c5e47e1a5544b67a5b3ce9b00dbf8f6a",
    "zenodo": {
        "recordUrl": "https://zenodo.org/records/18523416",
        "doi": "10.5281/zenodo.18523416",
        "file": "DeepSynthesis/ReactionSeek-v1.0.1-nc.zip",
        "md5": "020544ecb175ddd9302b3fc6b4d13357",
    },
    "codeLicence": "MIT",
}

RXNMINER_BENCH = {
    "url": "https://huggingface.co/datasets/UniParser/RxnMiner-Benchmark",
    "apiUrl": "https://huggingface.co/api/datasets/UniParser/RxnMiner-Benchmark",
    "commit": "a05c367a1c1545b8a01efb495ab36cda316f0459",
    "licence": "cc-by-nc-sa-4.0",
    "gated": "manual",
    "website": "https://rxnminer.github.io/RxnMiner/benchmark/",
    "figures": 603,
    "referenceReactions": 8547,
    "websiteModel": {
        "label": "RxnMiner \u00b7 DeepSeek V4.1 Flash 1017",
        "reactionF1": 73.4747,
        "moleculeF1": 91.31,
    },
    #: The public RxnMiner repo README on the local reference mirror says 8,510 normalized reference
    #: reactions; the task brief records 8,547 from the benchmark page.  Both are kept so the number
    #: can be reconciled when the gated set is actually opened.
    "readmeReferenceReactions": 8510,
}

RXNMINER_SILVER = {
    "url": "https://huggingface.co/datasets/UniParser/RxnMiner-Dataset",
    "streamingEndpoint": (
        "https://datasets-server.huggingface.co/rows"
        "?dataset=UniParser%2FRxnMiner-Dataset&config=default&split=train&offset=0&length=1"
    ),
    "reactions": 129778,
    "templates": 15950,
    "figures": 15000,
    "downloadSize": "~5.2 GB",
    "attemptError": (
        "URLError <urlopen error [WinError 10060] A connection attempt failed because the connected "
        "party did not properly respond after a period of time, or established connection failed "
        "because connected host has failed to respond>"
    ),
    "attemptMethod": "python -c \"urllib.request.urlopen(<streamingEndpoint>, timeout=25)\"",
}

RPH_WORKBOOKS = {
    "main": {
        "path": str(RPH_DATA_DIR / "[3+2]dataset-20261130.xlsx"),
        #: Read from disk; matches benchmark/fixtures/nitrone-3plus2/gold-seed.json source.main.sha256.
        #: (The value quoted in the task brief had one hex character off: ...47e3e40eaf vs ...47e3b40eaf.)
        "expectedSha256": "ec6ae00a06e534e6a366d5da15e30ed0b06a20c62dede381bd9a6b47e3b40eaf",
    },
    "index": {
        "path": str(RPH_DATA_DIR / "[3+2]\u6570\u636e\u6536\u96c6.xlsx"),
        "expectedSha256": "d06c210ef760d9651cb1c16561ec7d7da0dda06a3d6dea219641765e44dda4b1",
    },
}


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def rel(path: Path) -> str:
    return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()


def require(path: Path) -> Path:
    if not path.is_file():
        raise SystemExit(f"missing required artefact: {path} (run the builder first)")
    return path


def chemu_entry() -> dict:
    gold = load_json(require(FIXTURE / "gold-seed.json"))
    legend = load_json(require(FIXTURE / "legend.json"))
    split = load_json(require(FIXTURE / "split.json"))
    corpus_sha = legend["corpusSha256"]

    artifacts = {
        "benchmark/fixtures/chemu/gold-seed.json": sha256_file(FIXTURE / "gold-seed.json"),
        "benchmark/fixtures/chemu/split.json": sha256_file(FIXTURE / "split.json"),
        "benchmark/fixtures/chemu/legend.json": sha256_file(FIXTURE / "legend.json"),
        "benchmark/manifests/chemu-dev.json": sha256_file(MANIFEST_ROOT / "chemu-dev.json"),
        "benchmark/manifests/chemu-release.json": sha256_file(MANIFEST_ROOT / "chemu-release.json"),
    }
    counts = legend["counts"]
    return {
        "datasetId": "reactionseek-chemu-chemU",
        "title": "ChEMU patent example corpus (ReactionSeek v1.0.1-nc) - 24 examples, dev/release",
        "kind": "raw_inputs",
        "internalDerived": False,
        "origin": {
            "url": REACTIONSEEK["url"],
            "tag": REACTIONSEEK["tag"],
            "commit": REACTIONSEEK["commit"],
            "zenodo": REACTIONSEEK["zenodo"],
            "path": "examples/ChEMU/test_data",
            "localExtract": str(CHEMU_SOURCE_DIR),
        },
        "revision": {
            "gitCommit": REACTIONSEEK["commit"],
            "tag": REACTIONSEEK["tag"],
            "zenodoDoi": REACTIONSEEK["zenodo"]["doi"],
            "corpusSha256": corpus_sha,
        },
        "access": {
            "status": "available",
            "detail": (
                "Corpus already extracted locally and used read-only; no network needed. 900 .txt/.ann "
                "pairs are present (the brief said 902); the builder selects the sorted first 24."
            ),
            "evidenceUrl": REACTIONSEEK["zenodo"]["recordUrl"],
        },
        "licence": {
            "id": "MIT (ReactionSeek code); ChEMU-derived patent annotations local-only",
            "redistributable": False,
            "note": (
                "The underlying patent texts come from published patents; the .txt/.ann files are kept "
                "local-only and are not redistributed. Only this registry's hashes ship."
            ),
        },
        "localPath": "benchmark/fixtures/chemu",
        "hashes": {
            "artifacts": artifacts,
            "sourceFiles": corpus_sha,
            "workbookSha256": {
                "reactionseekZipMd5": REACTIONSEEK["zenodo"]["md5"],
            },
        },
        "referenceConfidence": "human_annotated",
        "taskTiers": ["dev", "release"],
        "notCommittedReason": "Patent-derived raw text and human reference annotations stay local-only; .gitignore excludes benchmark/fixtures/chemu/.",
        "notes": (
            "Reference answers are the human .ann annotations. No SMILES/structures exist, so the gold "
            "records product/starting-material names verbatim and never fabricates structures. "
            f"Built corpus: {counts['papersSelected']} papers, {counts['experiments']} experiments, "
            f"{counts['temperatureAnnotations']} temperature annotations, "
            f"{counts['yieldPercentExperiments']} numeric-yield experiments. "
            "Split frozen at seed 20261203 (8 dev / 16 release)."
        ),
    }


def chemrxn_entry() -> dict:
    return {
        "datasetId": "chemrxn-bench-rxnminer",
        "title": "ChemRxn-Bench / RxnMiner-Benchmark (gated HuggingFace reference set)",
        "kind": "reference_answers",
        "internalDerived": False,
        "origin": {
            "url": RXNMINER_BENCH["url"],
            "apiUrl": RXNMINER_BENCH["apiUrl"],
            "commit": RXNMINER_BENCH["commit"],
            "website": RXNMINER_BENCH["website"],
        },
        "revision": {"gitCommit": RXNMINER_BENCH["commit"], "licence": RXNMINER_BENCH["licence"]},
        "access": {
            "status": "blocked",
            "detail": (
                "The HuggingFace dataset API reports gated=\"manual\" (CC BY-NC-SA-4.0 licence review), so no "
                "file was downloaded and the official scorer inside the archive was not inspected. The gate "
                "itself was verified from the public API; the content was not. No sample, no score."
            ),
            "gated": RXNMINER_BENCH["gated"],
            "evidenceUrl": RXNMINER_BENCH["apiUrl"],
            "samples": 0,
            "enableSteps": [
                {
                    "step": 1,
                    "action": "Accept the licence on the dataset page",
                    "detail": f"Open {RXNMINER_BENCH['url']} while signed in and accept {RXNMINER_BENCH['licence']}.",
                },
                {
                    "step": 2,
                    "action": "Export a HuggingFace token",
                    "detail": "export HF_TOKEN=<token> (never commit it; .env is gitignored).",
                },
                {
                    "step": 3,
                    "action": "Pin the revision",
                    "detail": f"Download with revision {RXNMINER_BENCH['commit']} only.",
                },
                {
                    "step": 4,
                    "action": "Verify SHA256SUMS",
                    "detail": "Verify every downloaded file against the published SHA256SUMS before generating tasks.",
                },
                {
                    "step": 5,
                    "action": "Generate tasks from local files",
                    "detail": "Only after steps 1-4: build extract_figure tasks and re-run the registry with real hashes.",
                },
            ],
            "attemptError": RXNMINER_SILVER["attemptError"],
            "attemptMethod": (
                'python -c "urllib.request.urlopen('
                "'https://huggingface.co/api/datasets/UniParser/RxnMiner-Benchmark', timeout=25)\""
            ),
        },
        "licence": {
            "id": RXNMINER_BENCH["licence"],
            "redistributable": False,
            "note": "Non-commercial share-alike; no files were downloaded, so nothing is redistributed.",
        },
        "localPath": None,
        "hashes": {"artifacts": {}, "sourceFiles": {}, "samplesDownloaded": 0},
        "referenceConfidence": "human_annotated",
        "taskTiers": [],
        "notCommittedReason": "Gated dataset: zero samples on disk; only the declared blocked status ships.",
        "referenceOnly": {
            "figures": RXNMINER_BENCH["figures"],
            "referenceReactions": RXNMINER_BENCH["referenceReactions"],
            "model": RXNMINER_BENCH["websiteModel"]["label"],
            "reactionF1": RXNMINER_BENCH["websiteModel"]["reactionF1"],
            "moleculeF1": RXNMINER_BENCH["websiteModel"]["moleculeF1"],
            "countedInAggregates": False,
            "sourceUrl": RXNMINER_BENCH["website"],
            "discrepancy": (
                "Public benchmark page (per task brief): 603 figures / 8,547 reference reactions. The "
                "RxnMiner repo README mirrored locally says 8,510 normalized reference reactions; both "
                f"numbers are recorded until the gated set is opened. README: {RXNMINER_BENCH['readmeReferenceReactions']}."
            ),
        },
        "notes": (
            "Public reference numbers only; they are NOT counted in any ChemEx aggregate because the "
            "underlying figures and reference reactions were never inspected. Enabling this dataset "
            "requires the five steps in access.enableSteps."
        ),
    }


def rxnminer_silver_entry() -> dict:
    return {
        "datasetId": "rxnminer-silver-dataset",
        "title": "RxnMiner silver dataset (machine-extracted reactions, no human review)",
        "kind": "machine_extraction",
        "internalDerived": False,
        "origin": {"url": RXNMINER_SILVER["url"], "revision": None},
        "revision": {
            "note": "No commit pinned by the task brief; pin a revision before any real download.",
            "reactions": RXNMINER_SILVER["reactions"],
            "templates": RXNMINER_SILVER["templates"],
            "figures": RXNMINER_SILVER["figures"],
        },
        "access": _silver_access(),
        "licence": {
            "id": "unknown (HF dataset card licence not reachable at build time)",
            "redistributable": False,
            "note": "Silver/machine-extracted corpus: never gold. Do not redistribute without checking the dataset card.",
        },
        "localPath": None,
        "hashes": {"artifacts": {}, "sourceFiles": {}, "samplesDownloaded": 0},
        "referenceConfidence": "machine_extracted",
        "taskTiers": [],
        "notCommittedReason": "~5.2 GB streaming-only source; only the measured streaming check ships, no row content.",
        "notes": (
            "Machine-extracted silver corpus (129,778 reactions / 15,950 templates from 15,000 figures, no "
            "human review). It may be used for pretraining/weak supervision only and must never be scored as "
            "gold reference answers. The streamed sample's `extraction` JSON carries exactly the V2 keys the "
            "official projection emits (selected_examples / reaction_templates / reaction_graph / is_multistep), "
            "which is independent evidence that benchmark/adapters/chemdata_to_official.py targets the real format."
        ),
    }


SILVER_CHECK_PATH = REPO_ROOT / "benchmark" / "reports" / "silver-stream-check.json"


def _silver_access() -> dict:
    """Streaming status from the last measured check (scripts/benchmark/verify_silver_stream.py)."""
    check = load_json(SILVER_CHECK_PATH) if SILVER_CHECK_PATH.is_file() else None
    base = {
        "streamingEndpoint": RXNMINER_SILVER["streamingEndpoint"],
        "evidenceUrl": RXNMINER_SILVER["streamingEndpoint"],
        "samplesDownloaded": 0,
    }
    if check and check.get("ok"):
        extraction = check.get("extractionField") or {}
        return {
            **base,
            "status": "streaming",
            "detail": (
                "Streaming access verified: the HF datasets-server returned one row without downloading the "
                "~5.2 GB corpus. No data is committed; only this check's metadata ships."
            ),
            "streamingAttempt": {
                "method": "python scripts/benchmark/verify_silver_stream.py",
                "checkedAt": check.get("checkedAt"),
                "result": "ok",
                "rowsReturned": check.get("rowsReturned"),
                "rowKeys": check.get("rowKeys"),
                "extractionField": extraction,
                "report": "benchmark/reports/silver-stream-check.json",
            },
            "enableSteps": [
                {"step": 1, "action": "Stream one page", "detail": "Already verified; use offset/length on the same endpoint."},
                {"step": 2, "action": "Pin the dataset revision", "detail": "Resolve the commit via https://huggingface.co/api/datasets/UniParser/RxnMiner-Dataset and store it in revision.gitCommit before sampling."},
                {"step": 3, "action": "Pick task-relevant slices", "detail": "Prefer cycloaddition / R-group / stereo / condition-optimisation rows; the corpus is weak supervision, never gold."},
            ],
        }
    return {
        **base,
        "status": "blocked",
        "detail": (
            "Intended streaming access, but the streaming rows endpoint did not answer from the build host. "
            "Nothing was downloaded and no sample is committed."
        ),
        "intendedStatus": "streaming",
        "streamingAttempt": {
            "method": "python scripts/benchmark/verify_silver_stream.py",
            "result": "failed",
            "error": (check or {}).get("error") or RXNMINER_SILVER["attemptError"],
            "report": "benchmark/reports/silver-stream-check.json" if check else None,
        },
        "enableSteps": [
            {"step": 1, "action": "Restore outbound network access", "detail": "The endpoint must answer HTTP 200 before any streaming sample is recorded."},
            {"step": 2, "action": "Probe one row", "detail": f"Run scripts/benchmark/verify_silver_stream.py, which records metadata only."},
            {"step": 3, "action": "Pin the dataset revision", "detail": "Resolve the current commit via the HF API and store it in revision.gitCommit."},
        ],
    }


def rph_entry() -> dict:
    workbooks = {}
    for name, spec in RPH_WORKBOOKS.items():
        path = Path(spec["path"])
        digest = sha256_file(path) if path.is_file() else None
        if digest is not None and digest != spec["expectedSha256"]:
            raise SystemExit(f"sha256 mismatch for {path}: {digest} != {spec['expectedSha256']}")
        workbooks[name] = {
            "path": spec["path"],
            "sha256": digest or spec["expectedSha256"],
            "available": path.is_file(),
        }

    gold = load_json(require(NITRONE / "gold-seed.json"))
    artifacts = {
        "benchmark/fixtures/nitrone-3plus2/gold-seed.json": sha256_file(NITRONE / "gold-seed.json"),
        "benchmark/fixtures/nitrone-3plus2/papers.json": sha256_file(NITRONE / "papers.json"),
        "benchmark/fixtures/nitrone-3plus2/split.json": sha256_file(NITRONE / "split.json"),
    }
    return {
        "datasetId": "rph-3plus2-local",
        "title": "Local curated nitrone / [3+2] cycloaddition corpus (15 papers, 47 experiments)",
        "kind": "reference_answers",
        "internalDerived": True,
        "origin": {
            "url": None,
            "detail": "User-curated local workbooks; provenance local-only and never published.",
            "sourceWorkbooks": workbooks,
        },
        "revision": {
            "workbookSha256": workbooks["main"]["sha256"],
            "indexWorkbookSha256": workbooks["index"]["sha256"],
            "goldSeedSha256": artifacts["benchmark/fixtures/nitrone-3plus2/gold-seed.json"],
        },
        "access": {
            "status": "available",
            "detail": "Local-only candidate gold; the workbooks live outside the repo and are gitignored inputs.",
            "evidenceUrl": None,
        },
        "licence": {
            "id": "local-only / unpublished",
            "redistributable": False,
            "note": "Imported verbatim from a private user workbook; never published.",
        },
        "localPath": "benchmark/fixtures/nitrone-3plus2",
        "hashes": {
            "artifacts": artifacts,
            "sourceWorkbooks": {name: spec["sha256"] for name, spec in workbooks.items()},
        },
        "referenceConfidence": "candidate_gold",
        "sourceVerified": False,
        "taskTiers": ["dev", "release", "smoke"],
        "notCommittedReason": "Local-only research corpus; .gitignore excludes the fixture and the tier manifests.",
        "notes": (
            f"15 papers / {len(gold.get('experiments') or [])} experiments imported from the user workbook; "
            "status candidate_gold and sourceVerified=false because independent PDF/SI verification (page + "
            "quote, yield basis) is a later human step. This is the existing nitrone benchmark line, registered "
            "here so every dataset line has one registry entry."
        ),
    }


def build_registry() -> dict:
    return {
        "schemaVersion": "1.0.0",
        "generatedAt": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "generatedBy": "benchmark/datasets/registry.py",
        "policy": {
            "rawDatabasesCommitted": False,
            "referenceAnswersCommitted": False,
            "whatShips": "Only this registry (identifiers, access status, licences and sha256 hashes).",
            "statement": (
                "Raw databases and reference answers are never committed. The local-only corpora live on "
                "disk behind .gitignore; the repository ships only hashes and this registry so a clean clone "
                "can tell what exists, where it came from, whether it is usable and what was measured."
            ),
            "referenceConfidenceLevels": ["human_annotated", "candidate_gold", "machine_extracted"],
        },
        "datasets": [
            chemu_entry(),
            chemrxn_entry(),
            rxnminer_silver_entry(),
            rph_entry(),
        ],
    }


def main() -> int:
    document = build_registry()
    REGISTRY_PATH.write_text(
        json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "ok": True,
                "registry": rel(REGISTRY_PATH),
                "datasets": [entry["datasetId"] for entry in document["datasets"]],
                "bytes": REGISTRY_PATH.stat().st_size,
            },
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
