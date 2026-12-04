"""Verify the frozen V0.1.5 toolset can be materialised byte-exactly, without touching the tree.

Agent D claims the recorded V0.1.5 fingerprint ``358b5fc1...`` is reproducible from the release
snapshot plus ``git show v0.1.5:<path>``.  This script materialises the 30 capability files into a
temporary directory using D's own reconstruction helpers, verifies every per-file sha256 and then
recomputes the aggregate fingerprint, and reports the result.  It is read-only with respect to the
repository.
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

from benchmark.v016 import arms_v016

EXPECTED = "358b5fc1f0c332d032c1c080a43d108e3f2e7ef6e0513d4e71935d995c29a1cb"


def main() -> int:
    frozen = arms_v016.frozen_v015_fingerprint()
    print("frozen aggregate:", frozen.get("aggregateSha256"))
    print("file count:", len(frozen.get("files") or []))
    problems = []
    with tempfile.TemporaryDirectory(prefix="chemex-v015-verify-") as tmp:
        root = Path(tmp)
        for entry in frozen["files"]:
            path = entry["path"]
            expected = entry["sha256"]
            result = arms_v016.frozen_bytes_for(path, expected)
            data = result.get("bytes") if isinstance(result, dict) else None
            if data is None:
                problems.append(f"no bytes for {path}: {result}")
                continue
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        computed = arms_v016.fingerprint_root(root)
        print("recomputed aggregate:", computed.get("aggregateSha256"))
        print("matches expected:", computed.get("aggregateSha256") == EXPECTED)
        print("matches frozen record:", computed.get("aggregateSha256") == frozen.get("aggregateSha256"))
        print("problems:", problems[:5], "count", len(problems))
        if computed.get("aggregateSha256") != EXPECTED:
            for entry in frozen["files"]:
                target = root / entry["path"]
                if not target.exists():
                    continue
                import hashlib

                got = hashlib.sha256(target.read_bytes()).hexdigest()
                if got != entry["sha256"]:
                    print("FILE MISMATCH", entry["path"], "expected", entry["sha256"][:12], "got", got[:12])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
