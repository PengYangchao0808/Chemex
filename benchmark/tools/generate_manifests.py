"""Generate the ChemData benchmark manifests from the frozen nitrone-3plus2 fixtures.

Run from the repo root:

    <python> benchmark\\tools\\generate_manifests.py

Reads (never writes) ``benchmark/fixtures/nitrone-3plus2/{papers,split,gold-seed}.json`` and writes:

    benchmark/fixtures/task-inputs/<paperId>.json      paper-level input stub (honest: no source doc)
    benchmark/manifests/smoke.json                     it:   p03,p04,p05
    benchmark/manifests/dev.json                       18 exps / 5 papers
    benchmark/manifests/release.json                   29 exps / 10 papers
    benchmark/manifests/chemrxn-bench.{smoke,_dev}.json  declared-but-blocked gated dataset manifests

Design decisions recorded in the manifests themselves:
* every ``tasks[]`` entry is a contract-valid ``TaskSpec`` (contracts/task-spec.schema.json);
* gold-derived counts live in the manifest's ``taskMeta`` map, **not** in the TaskSpec, so a model
  reading its task is not told how many experiments to find;
* ``origin`` and ``sourceAvailable`` are manifest-level because TaskSpec is closed
  (``additionalProperties: false``) and must not be extended.
"""

from __future__ import annotations

import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from benchmark import validate  # noqa: E402
from benchmark.common import MANIFEST_ROOT, REPO_ROOT, rel, save_json, sha256_file, utc_now  # noqa: E402

FIX = REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2"
INPUT_STUB_DIR = REPO_ROOT / "benchmark" / "fixtures" / "task-inputs"
ORIGIN = "nitrone-3plus2"
GENERATED_AT = "2026-11-30T00:00:00Z"


def load(path: pathlib.Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_input_stubs(papers: dict) -> dict[str, str]:
    """One tiny per-paper input stub: what the agent actually gets when no PDF exists locally."""
    paths = {}
    INPUT_STUB_DIR.mkdir(parents=True, exist_ok=True)
    for paper in papers["papers"]:
        paper_id = paper["paperId"]
        stub = {
            "paperId": paper_id,
            "origin": ORIGIN,
            "doi": paper.get("doi"),
            "doiRaw": paper.get("doiRaw"),
            "sourceAvailable": bool(paper.get("sourceAvailable")),
            "source": {
                "kind": "absent",
                "note": "No local paper PDF or SI exists in this workspace. This stub is the only input; "
                "a run must report the missing source explicitly (coverage.skipped) instead of inventing text.",
            },
            "localFiles": [],
            "synthetic": False,
        }
        path = INPUT_STUB_DIR / f"{paper_id}.json"
        save_json(path, stub)
        paths[paper_id] = rel(path)
    return paths


def task_spec(paper: dict, input_path: str) -> dict:
    paper_id = paper["paperId"]
    return {
        "schemaVersion": "0.1.0",
        "taskId": f"task_{ORIGIN}-{paper_id}",
        "kind": "extract_paper",
        "goal": (
            f"Extract every reported experiment for paper {paper_id} (DOI {paper.get('doi') or 'unknown'}) "
            "into a ReviewPackage/0.1.0: reaction templates, per-entry conditions with raw+parsed values, "
            "product outcomes with yield qualifiers preserved verbatim, and an evidence anchor for every "
            "confirmed key field. Record absent sources and unparsable cells explicitly; never guess."
        ),
        "paperId": paper_id,
        "inputs": [
            {
                "role": "manifest",
                "path": input_path,
                "note": "paper-level input stub; declares whether a local source document exists",
            }
        ],
        "constraints": {
            "budgetTokens": 200000,
            "timeoutSeconds": 1800,
            "requireEvidence": True,
            "allowNetwork": False,
            "workspaceRoot": ".",
        },
        "output": {"contract": "review-package/0.1.0"},
    }


def build_manifest(tier: str, paper_ids: list[str], papers: dict, gold: dict, split: dict, stubs: dict[str, str]) -> dict:
    by_id = {p["paperId"]: p for p in papers["papers"]}
    counts: dict[str, int] = {}
    entries: dict[str, list[str]] = {}
    for experiment in gold["experiments"]:
        pid = experiment["paperId"]
        counts[pid] = counts.get(pid, 0) + 1
        entries.setdefault(pid, []).append(experiment["entryLabel"])
    ordered = sorted(paper_ids)
    tasks = [task_spec(by_id[pid], stubs[pid]) for pid in ordered]
    task_meta = {}
    for pid in ordered:
        paper = by_id[pid]
        task_meta[f"task_{ORIGIN}-{pid}"] = {
            "paperId": pid,
            "doi": paper.get("doi"),
            "entryLabels": entries.get(pid, []),
            "experimentCount": counts.get(pid, 0),
            "sourceAvailable": bool(paper.get("sourceAvailable")),
            "split": "dev" if pid in split["dev"] else "release",
            "goldRef": rel(FIX / "gold-seed.json"),
            "papersRef": rel(FIX / "papers.json"),
        }
    source_available = sum(1 for pid in ordered if by_id[pid].get("sourceAvailable"))
    manifest = {
        "manifestId": f"chemdata-{ORIGIN}.{tier}",
        "manifestVersion": "0.1.0",
        "generatedAt": GENERATED_AT,
        "generatedBy": "benchmark/tools/generate_manifests.py",
        "origin": ORIGIN,
        "tier": tier,
        "status": "declared",
        "seed": split["seed"],
        "splitRule": split["rule"],
        "fixtureRef": rel(FIX),
        "goldRef": rel(FIX / "gold-seed.json"),
        "papersRef": rel(FIX / "papers.json"),
        "splitRef": rel(FIX / "split.json"),
        "taskCount": len(tasks),
        "experimentCount": sum(counts.get(pid, 0) for pid in ordered),
        "sourceAvailableSummary": {
            "tasksWithSource": source_available,
            "tasksWithoutSource": len(ordered) - source_available,
            "meaning": "false = no local PDF/SI for that DOI, so image/figure extraction is impossible "
            "here; the task degrades to 'report the missing source', never to invented evidence",
        },
        "tasks": tasks,
        "taskMeta": task_meta,
        "notes": (
            "Every tasks[] entry is a contract-valid TaskSpec. Experiment counts and entry labels are in "
            "taskMeta (harness only) so the model-facing TaskSpec does not leak the gold row count."
        ),
    }
    if tier == "smoke":
        manifest["notes"] += (
            " The smoke tier includes p04, which the split assigns to release: it is present only because "
            "the scorer regression needs the '<10%' upper-bound yield; it is never used for extraction "
            "development (see docs/BENCHMARK.md)."
        )
    return manifest


def chemrxn_blocked(tier: str) -> dict:
    rev = "a05c367a1c1545b8a01efb495ab36cda316f0459"
    return {
        "manifestId": f"chemrxn-bench.{tier}",
        "manifestVersion": "0.1.0",
        "generatedAt": GENERATED_AT,
        "generatedBy": "benchmark/tools/generate_manifests.py",
        "origin": "chemrxn-bench",
        "tier": tier,
        "status": "blocked",
        "blockedBy": "gated HuggingFace access",
        "dataset": {
            "repo": "UniParser/RxnMiner-Benchmark",
            "revision": rev,
            "licence": "CC BY-NC-SA-4.0",
            "gated": "manual",
            "bytes": 212512479,
            "testShards": 4,
            "figures": 603,
            "officialScorer": "scorer/score_reaction_strict.py (ships inside the gated archive only)",
        },
        "taskCount": 0,
        "tasks": [],
        "taskMeta": {},
        "notShipped": True,
        "whyNothingHere": (
            "No ChemRxn-Bench item is shipped: the dataset is gated (manual approval) and its official "
            "scorer is unavailable locally, so no item, gold reaction or score can exist in this repo. "
            "This manifest is a declaration, not a placeholder: it contains zero tasks by design."
        ),
        "enableSteps": [
            {
                "step": 1,
                "action": "request access",
                "detail": "Submit the HuggingFace access request at https://huggingface.co/datasets/UniParser/"
                "RxnMiner-Benchmark with name, affiliation, institutional email and intended use; accept the "
                "CC BY-NC-SA-4.0 non-commercial and citation terms. Record the grant in THIRD_PARTY_NOTICES.md.",
            },
            {
                "step": 2,
                "action": "download and pin",
                "detail": "hg download UniParser/RxnMiner-Benchmark --revision " + rev + " --local-dir "
                "upstream/chemrxn-bench (authenticated). Keep the revision pinned to the value in upstream.lock.json.",
            },
            {
                "step": 3,
                "action": "verify integrity",
                "detail": f"Check total size == 212512479 bytes, 4 test shards under test/, and that "
                "scorer/score_reaction_strict.py is present. Compute a local sha256 manifest and store it under "
                "upstream/ (not in this repo).",
            },
            {
                "step": 4,
                "action": "generate tasks",
                "detail": "Run the adapter that expands the dataset index into one contract-valid TaskSpec per "
                "reaction figure (kind=extract_figure, inputs=[figure image + caption]), pointing goldRef at the "
                "gated gold file. Never hand-write items.",
            },
            {
                "step": 5,
                "action": "enable the run",
                "detail": "Create benchmark/configs/B06-chemrxn-official.json with runner.type=command invoking a "
                "wrapper around the dataset's own scorer, set this manifest's status to 'ready', then run "
                "`python benchmark/run.py --config benchmark/configs/B06-chemrxn-official.json` followed by "
                "`python benchmark/score.py --run B06`. Until then the capability report keeps these metrics blocked.",
            },
        ],
        "notOfficialCompatibleYet": [
            "the declared adapter (benchmark/adapters/chemdata_to_official.py) cannot be verified against the "
            "real field names until the archive is available",
            "our scoring unit is the paper, ChemRxn-Bench's is the reaction figure",
        ],
        "notes": "Declared-but-unavailable manifest. Never ship fake items.",
    }


def main() -> int:
    papers = load(FIX / "papers.json")
    split = load(FIX / "split.json")
    gold = load(FIX / "gold-seed.json")
    stubs = write_input_stubs(papers)

    smoke_papers = ["p03", "p04", "p05"]
    manifests = {
        "smoke.json": build_manifest("smoke", smoke_papers, papers, gold, split, stubs),
        "dev.json": build_manifest("dev", list(split["dev"]), papers, gold, split, stubs),
        "release.json": build_manifest("release", list(split["release"]), papers, gold, split, stubs),
        "chemrxn-bench.smoke.json": chemrxn_blocked("smoke"),
        "chemrxn-bench._dev.json": chemrxn_blocked("dev"),
    }
    failures = 0
    for name, manifest in manifests.items():
        for task in manifest["tasks"]:
            errors = validate.validate_task_spec(task)
            if errors:
                failures += 1
                print(f"INVALID TaskSpec {task.get('taskId')}: {errors[:3]}")
        path = save_json(MANIFEST_ROOT / name, manifest)
        print(
            f"{rel(path)}: tasks={manifest.get('taskCount')} "
            f"experiments={manifest.get('experimentCount', 0)} status={manifest['status']}"
        )
    total = sum(m["experimentCount"] for m in manifests.values() if m["status"] != "blocked")
    print(f"total nitrone experiments across tiers: {total} (fixture has {len(gold['experiments'])})")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
