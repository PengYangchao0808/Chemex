"""V0.1.3 T4/T5 status: data and vision channel are verified, but no scored reaction-diagram run
exists in this version. Reported OPEN/BLOCKED rather than as a result."""
from __future__ import annotations

import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
OUT = REPO / "benchmark" / "reports" / "v013" / "association"
ACCESS = REPO / "benchmark" / "reports" / "v012" / "access" / "vision-datasets.json"
SILVER = REPO / "benchmark" / "fixtures" / "rxnminer-silver-v012" / "manifest.json"
PROBE = REPO / "benchmark" / "reports" / "v012" / "molecule" / "vision-model-probe.json"


def read(path: pathlib.Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main() -> int:
    access = read(ACCESS)
    silver = read(SILVER)
    probe = read(PROBE)
    checks = {item.get("url"): item for item in access.get("checks") or []}
    vision_ok = any(result.get("contentChars", 0) > 0 for result in probe.get("results") or [])
    t4 = {
        "schemaVersion": "chemex-v013-association/1.0.0",
        "trackId": "T4",
        "status": "open",
        "target": {"requestedSamples": 20, "completedSamples": 0, "scoredSamples": 0, "unit": "annotated reaction diagrams"},
        "access": {
            "rxnscribe": checks.get("https://api.github.com/repos/thomas0809/RxnScribe/contents", {}).get("entries"),
            "uRxnDiagram": checks.get("https://huggingface.co/api/datasets/songjhPKU/U-RxnDiagram-15k", {}).get("sha"),
            "visionChannelVerified": vision_ok,
            "probe": "benchmark/reports/v012/molecule/vision-model-probe.json",
        },
        "blockers": [{
            "code": "T4_NOT_EXECUTED",
            "reason": "The V0.1.3 run budget was spent on the Condition Guard (O03) and the Stereo Guard (S00-S03). Reaction-diagram annotation download/parsing was not completed, so there are zero scored diagrams.",
            "evidence": "benchmark/reports/v012/access/vision-datasets.json",
        }],
        "claims": ["No bounding-box, role or topology F1 is claimed for this version."],
    }
    t5 = {
        "schemaVersion": "chemex-v013-association/1.0.0",
        "trackId": "T5",
        "status": "blocked",
        "target": {"requestedSamples": int(silver.get("downloadedFigures") or 0), "completedSamples": 0,
                   "scoredSamples": 0, "unit": "complex scope / R-group figures"},
        "dataset": {
            "datasetId": "rxnminer-silver-complex-scope-v012",
            "revision": silver.get("revision"),
            "referenceConfidence": "machine_extracted",
            "imagesDownloaded": silver.get("downloadedFigures"),
            "markushOrDummyFigures": silver.get("markushOrDummyFigures"),
            "conditionExpansionFigures": silver.get("conditionExpansionFigures"),
        },
        "blockers": [{
            "code": "T5_NO_VERIFIED_REFERENCE",
            "reason": "Silver references are machine-extracted and no human verification was performed, so R-group accuracy cannot be reported; no ChemEx extraction run was executed on these figures in V0.1.3 either.",
            "evidence": "benchmark/fixtures/rxnminer-silver-v012/manifest.json",
        }],
        "rgroupToolStatus": {
            "expand": "available (deterministic)",
            "reverse_rgroup": "available (deterministic)",
            "reverse_assemble": "available for acyclic single-bond cuts only; not usable for ring-forming [3+2] reactants",
            "detect_dummies": "available",
            "measuredOnRealFigures": False,
        },
        "claims": ["No R-group accuracy is claimed; Silver consistency was not scored in this version."],
    }
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "T4_REPORT.json").write_text(json.dumps(t4, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    (OUT / "T5_REPORT.json").write_text(json.dumps(t5, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"T4": t4["status"], "T5": t5["status"], "visionChannelVerified": vision_ok}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
