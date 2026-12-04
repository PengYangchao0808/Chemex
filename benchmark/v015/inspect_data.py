"""Inspect the downloaded V0.1.5 data JSONs and report schema + counts."""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DATA = REPO / "_data" / "v015"


def head(value, depth=0, max_items=3):
    pad = "  " * depth
    if isinstance(value, dict):
        print(f"{pad}dict[{len(value)}] keys={list(value)[:12]}")
        for key in list(value)[:max_items]:
            print(f"{pad}  .{key}:")
            head(value[key], depth + 2, max_items)
    elif isinstance(value, list):
        print(f"{pad}list[{len(value)}]")
        if value:
            head(value[0], depth + 2, max_items)
    else:
        text = repr(value)
        print(f"{pad}{type(value).__name__}: {text[:160]}")


def main() -> int:
    which = sys.argv[1] if len(sys.argv) > 1 else "openchemie"
    if which == "openchemie":
        path = DATA / "openchemie" / "r_group_resolution_data.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        print("type:", type(data).__name__)
        if isinstance(data, dict):
            print("top keys:", list(data)[:20], "n=", len(data))
            first_key = list(data)[0]
            print("\n-- first entry:", first_key)
            head(data[first_key], max_items=4)
            # aggregate counts
            entries = list(data.values())
        else:
            entries = data
        print("\nentries:", len(entries))
        n_tmpl = n_det = 0
        labels = Counter()
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            tmpl = entry.get("reaction_template") or {}
            det = entry.get("detailed_reactions") or {}
            if tmpl:
                n_tmpl += 1
            if det:
                n_det += 1
                labels[len(det)] += 1
        print("with reaction_template:", n_tmpl, "with detailed_reactions:", n_det)
        print("detailed count histogram:", dict(sorted(labels.items())))
        print("total detailed reactions:", sum(k * v for k, v in labels.items()))

    elif which == "reaxys":
        path = DATA / "openchemie" / "reaxys_data.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        print("type:", type(data).__name__, "len:", len(data) if hasattr(data, "__len__") else "?")
        if isinstance(data, dict):
            first_key = list(data)[0]
            print("first key:", first_key)
            head(data[first_key], max_items=4)
        else:
            head(data[0], max_items=4)

    elif which == "reactionseek":
        path = DATA / "reactionseek" / "evaluate_raw.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        print("type:", type(data).__name__, "len:", len(data))
        if isinstance(data, dict):
            print("top keys:", list(data)[:20])
            first_key = list(data)[0]
            print("\n-- first entry:", first_key)
            head(data[first_key], max_items=5)
        else:
            head(data[0], max_items=5)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
