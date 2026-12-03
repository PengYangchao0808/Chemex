#!/usr/bin/env python3
"""Build the deterministic V0.1.4 task lists (T4 / T5 / O06-Live mixed).

The task list is the frozen contract between the builder and the runner: it names the input files
copied into each isolated workspace, carries the prompt bytes, and records the reference paths the
scorer may read later.  References never travel into the workspace.

Usage::

    python -m benchmark.v014.build_tasks            # writes all task files
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v014.common import read_json, sha256_file, utc_now, write_json  # noqa: E402
from benchmark.v014.prompts import T3_STEREO_PROMPT, T4_PROMPT, T5_PROMPT, TEXT_PROMPT  # noqa: E402

T4_DIR = REPO / "benchmark" / "fixtures" / "assoc-v013" / "t4-rxnscribe"
T5_SUBSET = REPO / "benchmark" / "fixtures" / "assoc-v013" / "t5-subset.json"
T3_SAMPLES = REPO / "benchmark" / "runs" / "v012-molecule-vision-200" / "samples.jsonl"
T3_IMAGES = REPO / "tmp" / "v013-stereo" / "images"
CHEMU_MANIFEST = REPO / "benchmark" / "manifests" / "v012" / "text" / "chemu-dev.json"
TASKS_DIR = REPO / "benchmark" / "v014" / "tasks"


def t4_tasks() -> dict:
    annotations = read_json(T4_DIR / "test0.json")
    images_dir = T4_DIR / "images"
    names = sorted(path.name for path in images_dir.glob("*.png"))
    by_name = {image["file_name"]: image for image in annotations["images"]}
    missing = [name for name in names if name not in by_name]
    if missing:
        raise SystemExit(f"T4 annotations missing for images: {missing}")
    tasks = []
    for name in names:
        image = by_name[name]
        task_id = "t4-" + name[:-4]
        tasks.append(
            {
                "taskId": task_id,
                "track": "T4",
                "prompt": T4_PROMPT,
                "inputFiles": [
                    {
                        "src": (images_dir / name).relative_to(REPO).as_posix(),
                        "dst": "diagram.png",
                    }
                ],
                "meta": {
                    "imageName": name,
                    "annotationFile": (T4_DIR / "test0.json").relative_to(REPO).as_posix(),
                    "annotationImageId": image["id"],
                    "diagramType": image.get("diagram_type"),
                    "goldReactionCount": len(image["reactions"]),
                    "goldStructureCount": sum(1 for box in image["bboxes"] if box["category_id"] == 1),
                    "imageSha256": sha256_file(images_dir / name),
                },
            }
        )
    return {
        "schemaVersion": "chemex-v014-tasklist/1.0.0",
        "track": "T4",
        "generatedAt": utc_now(),
        "dataset": "RxnScribe (Qian et al., JCIM 2023) test0 split, 24 annotated reaction diagrams",
        "referenceNote": "RxnScribe COCO annotations: structure/text/identifier bounding boxes plus reaction role and arrow-association ground truth (human annotated upstream).",
        "tasks": tasks,
    }


def t5_tasks() -> dict:
    subset = read_json(T5_SUBSET)
    tasks = []
    for sample in subset["samples"]:
        image_path = REPO / sample["imagePath"]
        task_id = "t5-" + sample["sampleId"]
        tasks.append(
            {
                "taskId": task_id,
                "track": "T5",
                "prompt": T5_PROMPT,
                "inputFiles": [{"src": sample["imagePath"], "dst": "figure.png"}],
                "meta": {
                    "sampleId": sample["sampleId"],
                    "figureId": sample["figureId"],
                    "machineReference": sample["machineReference"],
                    "machineReferenceSha256": sample["machineReferenceSha256"],
                    "referenceConfidence": sample["referenceConfidence"],
                    "humanVerified": bool(subset.get("humanVerified", False)),
                    "markush": sample.get("markush"),
                    "conditionExpansion": sample.get("conditionExpansion"),
                    "reactionCount": sample.get("reactionCount"),
                    "templateCount": sample.get("templateCount"),
                    "conditionVariantCount": sample.get("conditionVariantCount"),
                    "isScope": sample.get("isScope"),
                    "imageSha256": sample["imageSha256"],
                },
            }
        )
    return {
        "schemaVersion": "chemex-v014-tasklist/1.0.0",
        "track": "T5",
        "generatedAt": utc_now(),
        "dataset": "RxnMiner-Dataset silver complex-scope subset (UniParser, machine extracted; never human Gold)",
        "referenceNote": "Silver machine reference is used for consistency metrics only; accuracy claims require the independent verification reference under benchmark/reports/v014/t5/verified-reference.json.",
        "tasks": tasks,
    }


def _stereo_samples(limit: int) -> list[dict]:
    rows = [__import__("json").loads(line) for line in T3_SAMPLES.read_text(encoding="utf-8").splitlines() if line.strip()]
    selected = []
    for row in rows:
        if not (T3_IMAGES / f"{row['sampleId']}.png").is_file():
            continue
        gold = row.get("goldSmiles") or ""
        if not gold:
            continue
        try:
            from rdkit import Chem

            if Chem.MolFromSmiles(gold) is None:
                continue
        except Exception:  # noqa: BLE001
            continue
        if not any(token in gold for token in ("@", "/", "\\")):
            continue
        selected.append(row)
        if len(selected) >= limit:
            break
    return selected


def _text_tasks(limit: int) -> list[dict]:
    manifest = read_json(CHEMU_MANIFEST)
    tasks = []
    for task in manifest["tasks"][:limit]:
        paper = task.get("paperId") or task["taskId"].replace("task_", "")
        source = f"benchmark/fixtures/chemu-v012/source/{paper}.txt"
        if not (REPO / source).is_file():
            continue
        tasks.append(
            {
                "taskId": "t1-" + paper,
                "track": "T1-text",
                "prompt": TEXT_PROMPT,
                "inputFiles": [{"src": source, "dst": "source.txt"}],
                "meta": {"paperId": paper, "goldRef": "benchmark/fixtures/chemu-v012/gold-seed.json"},
            }
        )
    return tasks


def o06_tasks() -> dict:
    t4 = t4_tasks()["tasks"]
    t5 = t5_tasks()["tasks"]
    stereo = _stereo_samples(4)
    text = _text_tasks(6)
    mixed = []
    mixed.extend(text)
    for row in stereo:
        mixed.append(
            {
                "taskId": "t3-" + row["sampleId"],
                "track": "T3-stereo",
                "prompt": T3_STEREO_PROMPT,
                "inputFiles": [
                    {
                        "src": (T3_IMAGES / f"{row['sampleId']}.png").relative_to(REPO).as_posix(),
                        "dst": "molecule.png",
                    }
                ],
                "meta": {
                    "sampleId": row["sampleId"],
                    "goldSmiles": row["goldSmiles"],
                    "imageSha256": row.get("imageSha256"),
                },
            }
        )
    mixed.extend(t4[index] for index in range(0, len(t4), 3))  # 8 diagrams
    mixed.extend(t5[index] for index in (0, 4, 8, 12, 16, 20))  # 6 figures
    return {
        "schemaVersion": "chemex-v014-tasklist/1.0.0",
        "track": "O06-Live",
        "generatedAt": utc_now(),
        "composition": {
            "T1-text": sum(1 for task in mixed if task["track"] == "T1-text"),
            "T3-stereo": sum(1 for task in mixed if task["track"] == "T3-stereo"),
            "T4": sum(1 for task in mixed if task["track"] == "T4"),
            "T5": sum(1 for task in mixed if task["track"] == "T5"),
        },
        "tasks": mixed,
    }


def main() -> int:
    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    for name, payload in (("t4.json", t4_tasks()), ("t5.json", t5_tasks()), ("o06.json", o06_tasks())):
        write_json(TASKS_DIR / name, payload)
        print(f"{name}: {len(payload['tasks'])} tasks")
    # Frozen subsets used by the Wave-2 factorial and the integrated O06 arm: the FIRST N tasks of
    # the parent list, so every arm runs byte-identical inputs.  Written here (not ad hoc) so the
    # subset is reproducible from the builder.
    for parent, name, count, note in (
        ("t5.json", "t5-core20.json", 20, "first 20 frozen T5 samples; all four factorial arms run this exact set"),
    ):
        payload = read_json(TASKS_DIR / parent)
        subset = {**payload, "tasks": payload["tasks"][:count], "subsetNote": note, "parentTaskFile": parent}
        write_json(TASKS_DIR / name, subset)
        print(f"{name}: {len(subset['tasks'])} tasks")
    # The integrated O06 arm keeps a fixed four-family composition (6 text + 4 stereo + 6 diagrams +
    # 4 scope figures = 20), selected in that order so the subset is reproducible.
    o06 = read_json(TASKS_DIR / "o06.json")
    selection = (
        [task for task in o06["tasks"] if task["track"] == "T1-text"][:6]
        + [task for task in o06["tasks"] if task["track"] == "T3-stereo"][:4]
        + [task for task in o06["tasks"] if task["track"] == "T4"][:6]
        + [task for task in o06["tasks"] if task["track"] == "T5"][:4]
    )
    composition = {track: sum(1 for task in selection if task["track"] == track)
                   for track in ("T1-text", "T3-stereo", "T4", "T5")}
    subset = {
        **o06,
        "tasks": selection,
        "composition": composition,
        "subsetNote": "integrated subset: 6 text + 4 stereo + 6 diagrams + 4 scope figures",
        "parentTaskFile": "o06.json",
    }
    write_json(TASKS_DIR / "o06-core20.json", subset)
    print(f"o06-core20.json: {len(subset['tasks'])} tasks {composition}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
