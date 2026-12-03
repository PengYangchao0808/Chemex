"""Emit the T2 track report: the Organic Syntheses tier named in the V0.1.2 brief is not published."""
from __future__ import annotations

import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
OUT = REPO / "benchmark" / "reports" / "v012" / "text"
access = json.loads((REPO / "benchmark" / "reports" / "v012" / "access" / "reactionseek-zenodo.json").read_text(encoding="utf-8"))
files = access.get("files") or []
report = {
    "schemaVersion": "chemex-v012-track-report/1.0.0",
    "trackId": "T2",
    "status": "blocked",
    "generatedAt": "2026-12-03T12:55:00Z",
    "generatedBy": "benchmark/v012/text/make_t2_report.py",
    "target": {"requestedSamples": 100, "completedSamples": 0, "scoredSamples": 0,
               "unit": "50 Organic Syntheses papers + 50 SI reactions with verifiable references"},
    "datasets": [{
        "datasetId": "reactionseek-organic-syntheses-subset",
        "access": "blocked",
        "referenceConfidence": "unavailable",
        "sampleCount": 0,
        "revision": "10.5281/zenodo.18523416",
        "accessEvidence": "benchmark/reports/v012/access/reactionseek-zenodo.json",
        "note": "The cited Zenodo record exposes exactly one file and the extracted archive contains only examples/ChEMU plus source code; no Organic Syntheses tier exists in it.",
    }],
    "runs": [],
    "capabilities": [{
        "capabilityId": "organic_synthesis_procedure_extraction",
        "status": "blocked",
        "metrics": {},
        "evidenceRefs": ["benchmark/reports/v012/access/reactionseek-zenodo.json"],
        "note": "No reference answers could be verified because the source tier is absent, not because extraction failed.",
    }],
    "blockers": [{
        "code": "T2_SOURCE_NOT_PUBLISHED",
        "reason": ("Zenodo record 18523416 publishes one file, DeepSynthesis/ReactionSeek-v1.0.1-nc.zip "
                   f"({files[0]['size'] if files else 'unknown'} bytes, {files[0]['checksum'] if files else 'unknown'}). "
                   "The local extraction of that archive contains examples/ChEMU (900 txt/ann pairs, used by T1) and "
                   "ReactionSeek source code; there is no Organic Syntheses 50-paper or 50-SI-reaction tier to verify."),
        "evidence": "benchmark/reports/v012/access/reactionseek-zenodo.json",
        "affectedTasks": ["T2"],
    }],
    "notes": ["T2 was not replaced by machine-extracted data: no unverified substitute is reported as a T2 result."],
}
(OUT / "T2_TRACK_REPORT.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
print("T2 blocked report written")
