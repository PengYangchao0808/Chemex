"""Read-only queries on portable ChemEx unified snapshots. No model, PDF or RDKit required."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from chemex.tools.snapshot_io import lookup


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("db", type=Path)
    p.add_argument("paper")
    q = p.add_mutually_exclusive_group()
    for name in ("terms", "cid", "reaction"):
        q.add_argument("--" + name)
    p.add_argument("--limit", type=int, default=20)
    print(json.dumps(lookup(**vars(p.parse_args())), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
