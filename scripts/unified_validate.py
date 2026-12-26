"""Read-only offline consistency checks for a frozen ChemEx snapshot and optional drawings."""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from chemex.tools.snapshot_io import check, load, verify, verify_file

__all__ = ["check", "load", "verify", "verify_file"]


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("snapshot", type=Path)
    p.add_argument("--assets", type=Path)
    p.add_argument("--extras", nargs="*", type=Path, default=[])
    print(json.dumps(verify(**vars(p.parse_args()))))
