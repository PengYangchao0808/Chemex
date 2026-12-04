"""Freeze the V0.1.6 OpenChemIE algorithm dev/held-out split (deterministic, data-driven).

Rule: DOIs are sorted by sha256("chemex-v016-openchemie|" + doi); taking that order's prefix until
the figure count reaches 18 gives the held-out algorithm test set.  The algorithm is revised only
on the dev DOIs; the test DOIs are never inspected during revision.
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
from collections import Counter
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
if str(REPO) not in sys.path:
    sys.path.insert(0, str(REPO))

from benchmark.v015.common import read_json, utc_now, write_json  # noqa: E402

SEED = "chemex-v016-openchemie"
TARGET_TEST_FIGURES = 18

# DOIs that were already inspected while diagnosing the V0.1.5 reconstruction gap (the seven
# V0.1.5 recon task figures plus the figures whose failures the Wave-0 audit printed in full).
# They stay in the algorithm-development set by construction, so the held-out set is genuinely
# unseen by the revision loop.
FORCED_DEV_FIGURES = [
    "acs.joc.2c00176 example 1.png",
    "acs.joc.2c00176 example 2.png",
    "10.1002:anie.202313578 example 1.png",
    "10.1002:anie.202314701 example 1.png",
    "acs.joc.3c00067 example 1.png",
    "acs.joc.3c00690 example 1.png",
    "acs.orglett.2c03900 example 1.png",
    "acs.orglett.3c01437 example 1.png",
]


def _forced_dev() -> set[str]:
    forced: set[str] = set()
    for split in ("dev", "test"):
        path = REPO / "benchmark" / "datasets" / "v015" / f"tasks_recon_{split}.json"
        if not path.exists():
            continue
        for task in read_json(path).get("tasks") or []:
            forced.add((task.get("meta") or {}).get("figureName") or "")
    for figure in FORCED_DEV_FIGURES:
        forced.add(figure)
    forced.discard("")
    return forced



def main() -> int:
    gt = read_json(REPO / "_data" / "v015" / "derived" / "GT_RECON.json")["figures"]
    figures = Counter()
    reactions = Counter()
    names: dict[str, list[str]] = {}
    for key, value in gt.items():
        doi = re.sub(r" example \d+\.png$", "", key)
        figures[doi] += 1
        reactions[doi] += len(value["detailedReactions"])
        names.setdefault(doi, []).append(key)
    dois = sorted(figures)
    forced = _forced_dev()
    forced_dois = {doi for doi in dois if any(name.startswith(doi + " ") for name in forced)}
    order = sorted(
        (doi for doi in dois if doi not in forced_dois),
        key=lambda doi: hashlib.sha256(f"{SEED}|{doi}".encode()).hexdigest(),
    )
    test: list[str] = []
    built = 0
    for doi in order:
        if built >= TARGET_TEST_FIGURES:
            break
        test.append(doi)
        built += figures[doi]
    dev = [doi for doi in dois if doi not in set(test)]
    payload = {
        "schema": "chemex.v016.openchemie-split/1",
        "generatedAt": utc_now(),
        "rule": (
            "DOIs sorted by sha256('chemex-v016-openchemie|<doi>'); the prefix whose figure count "
            "first reaches 18 is the held-out algorithm test set, never inspected during revision"
        ),
        "seed": SEED,
        "dev": {
            "dois": dev,
            "figures": sum(figures[doi] for doi in dev),
            "reactions": sum(reactions[doi] for doi in dev),
            "figureKeys": [name for doi in dev for name in names[doi]],
        },
        "test": {
            "dois": test,
            "figures": sum(figures[doi] for doi in test),
            "reactions": sum(reactions[doi] for doi in test),
            "figureKeys": [name for doi in test for name in names[doi]],
        },
    }
    out = REPO / "benchmark" / "datasets" / "v016" / "SPLITS_RECON_V016.json"
    write_json(out, payload)
    print(
        json.dumps(
            {
                "devFigures": payload["dev"]["figures"],
                "devReactions": payload["dev"]["reactions"],
                "testFigures": payload["test"]["figures"],
                "testReactions": payload["test"]["reactions"],
                "testDois": test,
            },
            indent=1,
        )
    )
    print("wrote", out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
