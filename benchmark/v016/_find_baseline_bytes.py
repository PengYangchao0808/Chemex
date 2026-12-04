"""Find the CRLF combination that reproduces the recorded V0.1.5 aggregate fingerprint."""
from __future__ import annotations

import hashlib
import itertools
import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXPECTED = "358b5fc1f0c332d032c1c080a43d108e3f2e7ef6e0513d4e71935d995c29a1cb"

PATTERNS = ("src/tools.js", "src/python.js", "skills/chemdata/SKILL.md", "skills/chemdata/VERSION")
GLOBS = (
    "skills/chemdata/scripts/*.py",
    "skills/chemdata/references/*.md",
    "skills/chemdata/lessons/*.md",
)


def wanted(rel: str) -> bool:
    path = Path(rel)
    if rel in PATTERNS:
        return True
    if path.parent.as_posix() == "skills/chemdata/scripts" and path.suffix == ".py":
        return True
    if path.parent.as_posix() in ("skills/chemdata/references", "skills/chemdata/lessons") and path.suffix == ".md":
        return True
    return False


def aggregate(blobs: dict[str, bytes]) -> str:
    digest = hashlib.sha256()
    for rel in sorted(blobs):
        digest.update(rel.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(blobs[rel]).hexdigest().encode("ascii") + b"\0")
    return digest.hexdigest()


def main() -> int:
    tree = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", "v0.1.5", "--", "src", "skills"],
        cwd=REPO, capture_output=True, check=True,
    ).stdout.decode().splitlines()
    files = [rel for rel in tree if wanted(rel)]
    base = {}
    for rel in files:
        base[rel] = subprocess.run(
            ["git", "show", f"v0.1.5:{rel}"], cwd=REPO, capture_output=True, check=True
        ).stdout
    print("files", len(files), "lfAggregate", aggregate(base))
    candidates = [rel for rel in files if b"\n" in base[rel]]
    for size in range(0, min(len(candidates), 12) + 1):
        pass
    # Only text files can meaningfully be CRLF; try every subset of the 8 eol=crlf files first.
    likely = [
        "src/tools.js",
        "skills/chemdata/SKILL.md",
        "skills/chemdata/VERSION",
        "skills/chemdata/lessons/corpus-extraction.md",
        "skills/chemdata/references/evidence-grounding.md",
        "skills/chemdata/references/package-skeleton.md",
        "skills/chemdata/references/rgroup-reconstruction.md",
        "skills/chemdata/references/visual-extraction.md",
    ]
    likely = [rel for rel in likely if rel in files]
    print("crlf candidates", len(likely))
    found = None
    for mask in range(1 << len(likely)):
        blobs = dict(base)
        for index, rel in enumerate(likely):
            if mask >> index & 1:
                blobs[rel] = base[rel].replace(b"\n", b"\r\n")
        if aggregate(blobs) == EXPECTED:
            found = [rel for index, rel in enumerate(likely) if mask >> index & 1]
            break
    print("match:", found)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
