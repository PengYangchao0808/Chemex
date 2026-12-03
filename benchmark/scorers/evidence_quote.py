"""Quote-grounded evidence score — a strict complement to the anchor-resolvability metric.

`scorers/fields.py` counts an evidence ref as "anchored" when its anchor carries something locator-like
(`page`, `sourcePath`, `entry`, ...). That is the right minimum for a paper-based package, but it is
too weak for a text task: an anchor with a `sourcePath` resolves even when the `quote` is invented.

This scorer answers the stricter question: **is the evidence quote actually in the declared source
file?** It reads the run's raw packages, resolves each declared `inputs[].path`, strips whitespace
runs, and checks the quote as a verbatim substring. A quote that does not appear is scored as
ungrounded — never assumed.

    python benchmark/scorers/evidence_quote.py --run B02-chemu-dev

Output (also embedded by `benchmark/score.py` under `details.evidenceQuote`)::

    {"quotedRefs": 11, "groundedRefs": 9, "groundedRate": 0.818,
     "filesFound": 8, "filesMissing": 0, "exactRate": 0.818,
     "perTask": {taskId: {...}}, "blocked": null}
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

if __package__ in (None, ""):  # allow direct execution
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "benchmark.scorers"

from benchmark.common import REPO_ROOT, RUN_ROOT, load_json, rel  # noqa: E402

WHITESPACE = re.compile(r"\s+")


def _normalise(text: str) -> str:
    return WHITESPACE.sub(" ", text or "").strip()


def _load_source(paths: dict[str, str]) -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for declared, resolved in paths.items():
        candidate = Path(resolved)
        if not candidate.is_absolute():
            candidate = REPO_ROOT / candidate
        try:
            out[declared] = _normalise(candidate.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            out[declared] = None
    return out


def score_run(run_id: str, out_root: Path = RUN_ROOT) -> dict:
    run_dir = out_root / run_id
    if not (run_dir / "run.json").is_file():
        return {"blocked": f"run not found: {run_id}"}
    manifest_doc = load_json(run_dir / "manifest.json") if (run_dir / "manifest.json").is_file() else {}
    specs = {task.get("taskId"): task.get("effectiveSpec") or {} for task in manifest_doc.get("tasks") or []}

    per_task: dict[str, dict] = {}
    quoted = grounded = files_found = files_missing = 0
    for raw_path in sorted((run_dir / "raw").glob("*.json")):
        task_id = raw_path.stem
        try:
            payload = load_json(raw_path)
        except json.JSONDecodeError:
            continue
        package = payload.get("reviewPackageRepaired") or payload.get("reviewPackage")
        if not isinstance(package, dict):
            continue
        spec = specs.get(task_id) or {}
        sources = _load_source({entry.get("path"): entry.get("path") for entry in spec.get("inputs") or [] if entry.get("path")})
        resolved_sources = {key: value for key, value in sources.items() if value is not None}
        files_found += len(resolved_sources)
        files_missing += len(sources) - len(resolved_sources)
        task_quoted = task_grounded = 0
        examples = []
        for entry in package.get("evidence") or []:
            if not isinstance(entry, dict):
                continue
            quote = _normalise(entry.get("quote") or "")
            if not quote:
                continue
            task_quoted += 1
            anchor = entry.get("anchor") or {}
            declared = anchor.get("sourcePath")
            haystack = resolved_sources.get(declared)
            if haystack is None and len(resolved_sources) == 1:
                # A single-source task tolerates an anchor that names the source loosely (file stem).
                haystack = next(iter(resolved_sources.values()))
            ok = bool(haystack and quote in haystack)
            if ok:
                task_grounded += 1
            elif len(examples) < 3:
                examples.append({"evidenceId": entry.get("evidenceId"), "sourcePath": declared, "quote": entry.get("quote")[:200]})
        quoted += task_quoted
        grounded += task_grounded
        per_task[task_id] = {
            "quotedRefs": task_quoted,
            "groundedRefs": task_grounded,
            "groundedRate": round(task_grounded / task_quoted, 6) if task_quoted else None,
            "sourcesResolved": sorted(resolved_sources),
            "ungroundedExamples": examples,
        }
    return {
        "scorer": "evidence-quote/0.1.0",
        "runId": run_id,
        "quotedRefs": quoted,
        "groundedRefs": grounded,
        "groundedRate": round(grounded / quoted, 6) if quoted else None,
        "filesFound": files_found,
        "filesMissing": files_missing,
        "perTask": per_task,
        "blocked": None if quoted else "no evidence quote was reported by any task",
        "note": "Whitespace-normalised verbatim substring test against the declared input file. "
                "A missing quote counts as ungrounded; a missing source file is reported, never assumed.",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Score evidence-quote grounding for a run.")
    parser.add_argument("--run", required=True)
    parser.add_argument("--out", default=None, help="write the JSON here (default: stdout only)")
    args = parser.parse_args(argv)
    result = score_run(args.run)
    if args.out:
        path = Path(args.out)
        if not path.is_absolute():
            path = REPO_ROOT / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n")
        print(f"wrote {rel(path)}")
    print(json.dumps({key: result.get(key) for key in ("runId", "quotedRefs", "groundedRefs", "groundedRate", "filesFound", "filesMissing", "blocked")},
                     ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
