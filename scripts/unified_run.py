"""One entry point for the isolated refinement, optional MCS retry, evidence queue and report."""

from __future__ import annotations
import argparse, re, sqlite3, os, tempfile, shutil
from pathlib import Path
from contextlib import closing
from chemex import paths
from chemex.engine.unified.pipeline import run, current
from chemex.scripts.unified_queue import tasks
from chemex.scripts.unified_retry import retry
from chemex.scripts.unified_export import Export, read
from chemex.tools.util import write_json_atomic, sha256_file


def path(name):
    if not re.fullmatch(r"[A-Za-z0-9_-]+", name):
        raise ValueError("invalid run name")
    root = (paths.ROOT / ".cache/chemex").resolve()
    result = root / name
    if result.is_symlink() or result.resolve().parent != root:
        raise ValueError("isolated run required")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", required=True)
    parser.add_argument("--output-run", required=True)
    parser.add_argument("--workers", type=int, default=8, choices=range(1, 17))
    parser.add_argument(
        "--online", action="store_true", help="enable text inference for missing published context"
    )
    parser.add_argument("--tessdata", type=Path)
    parser.add_argument("--device", choices=["cuda", "cpu"], default="cuda")
    parser.add_argument("--deep-seconds", type=int, default=15, help="0 disables the extra pass")
    parser.add_argument("--report-only", action="store_true", help="reuse the current snapshot")
    parser.add_argument(
        "--refresh-deep", action="store_true", help="recheck pending requests after cache cooldown"
    )
    a = parser.parse_args()
    src, dest = path(a.run), path(a.output_run)
    if src == dest:
        parser.error("separate destination required")
    if a.deep_seconds != 0 and not 3 <= a.deep_seconds <= 300:
        parser.error("deep seconds outside 3..300")
    if not a.report_only:
        run(src, dest, workers=a.workers, online=a.online, tessdata=a.tessdata, device=a.device)
    snap = current(dest)
    meta = read(snap / "manifest.json")
    if meta["id"] != snap.name or meta["source"] != a.run:
        raise ValueError("source mismatch")
    if not all(sha256_file(snap / k) == v for k, v in meta["files"].items()):
        raise ValueError("corrupt snapshot")
    scope = src / "scope.json"
    if sha256_file(scope) != meta["inputs"][scope.relative_to(paths.ROOT).as_posix()]:
        raise ValueError("scope changed")
    output = dest / "reports" / snap.name
    output.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(dir=output, prefix=".review-"))
    try:
        deep = None
        if a.deep_seconds:
            name = "deep-" + str(a.deep_seconds) + ".json"
            deep = output / name
            if a.refresh_deep or not deep.exists():
                retry(snap, deep, a.deep_seconds, min(2, a.workers))
        windows = output / "windows.json"
        with closing(
            sqlite3.connect((snap / "unified.sqlite3").as_uri() + "?mode=ro", uri=True)
        ) as db:
            base = "ChemEx-" + str(read(snap / "summary.json")["totals"]["papers"])
            x = Export(snap, temp / base, db, deep=deep)
            x.windows = tasks(x.graphs, read(scope))
            write_json_atomic(
                temp / windows.name,
                dict(snapshot=snap.name, role="review_navigation_only", rows=x.windows),
            )
            x.excel()
            x.html(dest, scope)
        for item in temp.iterdir():
            os.replace(item, output / item.name)
        write_json_atomic(
            dest / "report.json",
            dict(
                snapshot=snap.name,
                report=(output / base).relative_to(dest).as_posix(),
                deep_seconds=a.deep_seconds,
            ),
        )
        print(output)
    finally:
        shutil.rmtree(temp, ignore_errors=True)


if __name__ == "__main__":
    main()
