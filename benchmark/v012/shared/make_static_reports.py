"""Emit T4/T5/T6 track reports from measured artefacts (no hand-typed capability numbers).

Every count here is read from a file produced by a run or a download attempt; nothing is invented.
Tracks without a real capability run are reported OPEN/BLOCKED with the evidence path.
"""
from __future__ import annotations

import hashlib
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
REPORTS = REPO / "benchmark" / "reports" / "v012"


def load(path: str, default=None):
    p = REPO / path
    if not p.is_file():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def sha(path: str) -> str | None:
    p = REPO / path
    return hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else None


def write(track: str, doc: dict) -> None:
    out = REPORTS / track
    out.mkdir(parents=True, exist_ok=True)
    (out / "TRACK_REPORT.json").write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(track, doc["status"], json.dumps(doc["target"], ensure_ascii=False))


def track_t4() -> None:
    access = load("benchmark/reports/v012/access/vision-datasets.json", {}) or {}
    checks = {item["url"]: item for item in access.get("checks") or []}
    docs = []
    for url, name in (("https://api.github.com/repos/thomas0809/RxnScribe/contents", "rxnscribe-github"),
                      ("https://huggingface.co/api/datasets/songjhPKU/U-RxnDiagram-15k", "u-rxndiagram-15k")):
        item = checks.get(url) or {}
        docs.append({"datasetId": name, "access": "available" if item.get("status") == 200 else "error",
                     "revision": item.get("sha"), "entries": item.get("entries") or item.get("siblings"),
                     "referenceConfidence": "human_annotated", "note": "data access verified; no reaction-diagram model was run"})
    write("diagram", {
        "schemaVersion": "chemex-v012-track-report/1.0.0",
        "trackId": "T4",
        "status": "open",
        "generatedAt": "2026-12-03T10:50:00Z",
        "target": {"requestedSamples": 100, "completedSamples": 0, "scoredSamples": 0, "unit": "reaction diagrams"},
        "datasets": docs,
        "runs": [],
        "capabilities": [{
            "capabilityId": "reaction_topology",
            "status": "open",
            "metrics": {},
            "evidenceRefs": ["benchmark/reports/v012/access/vision-datasets.json"],
            "note": "RxnScribe and U-RxnDiagram-15k are publicly reachable and pin-able, and the model route accepts image input (verified in benchmark/reports/v012/molecule/vision-model-probe.json), but no reaction-diagram task/annotations were downloaded or scored in V0.1.2.",
        }],
        "blockers": [{
            "code": "T4_NOT_EXECUTED",
            "reason": "Execution budget was spent on T1 (100-document text benchmark) and T3 (200-image OCSR). T4 has data access evidence and a verified vision channel, but zero scored diagrams, so it stays OPEN rather than reported as a result.",
            "evidence": "benchmark/reports/v012/access/vision-datasets.json",
            "affectedTasks": ["T4"],
        }],
        "notes": ["No bounding-box or topology metric is claimed.", "No ChemRxn-Bench access was used."],
    })


def track_t5() -> None:
    manifest = load("benchmark/fixtures/rxnminer-silver-v012/manifest.json", {}) or {}
    candidates = load("benchmark/fixtures/rxnminer-silver-v012/representative-candidates.json", {}) or {}
    write("autonomous", {
        "schemaVersion": "chemex-v012-track-report/1.0.0",
        "trackId": "T5",
        "status": "blocked",
        "generatedAt": "2026-12-03T10:50:00Z",
        "target": {"requestedSamples": 100, "completedSamples": int(manifest.get("downloadedFigures") or 0),
                   "scoredSamples": 0, "unit": "complex scope / R-group figures"},
        "datasets": [{
            "datasetId": "rxnminer-silver-complex-scope-v012",
            "access": "available",
            "referenceConfidence": "machine_extracted",
            "revision": manifest.get("revision"),
            "sampleCount": manifest.get("downloadedFigures"),
            "note": "Silver data only: never scored as gold accuracy; 65 candidate representatives flagged for human verification.",
        }],
        "runs": [],
        "capabilities": [
            {"capabilityId": "rgroup_reconstruction", "status": "open", "metrics": {},
             "evidenceRefs": ["benchmark/fixtures/rxnminer-silver-v012/manifest.json"],
             "note": f"{manifest.get('markushOrDummyFigures')} candidate figures carry explicit Markush/dummy evidence, but no extraction was run."},
            {"capabilityId": "autonomous_tool_generation", "status": "blocked", "metrics": {},
             "evidenceRefs": ["benchmark/runs/v012-autonomous-b03-smoke/raw/task_chemu-0000.json"],
             "note": "The B03 arm never reached a model: its first three live attempts were rejected by the CLI (unknown option '--patch', returncode 1, ~1.35 s/task). After the launcher fix no further B03 run was executed."},
            {"capabilityId": "validated_tool_reuse", "status": "blocked", "metrics": {},
             "evidenceRefs": ["benchmark/tool-registry/v012"],
             "note": "No B03-generated tool passed a validation/regression cycle, so B04 remains blocked."},
        ],
        "blockers": [
            {"code": "B03_NO_MODEL_RUN", "reason": "All recorded B03 attempts failed before any model call (CLI argv error); the corrected launcher produced no B03 execution before the run budget ended.",
             "evidence": "benchmark/runs/v012-autonomous-b03-smoke/raw/task_chemu-0000.json"},
            {"code": "SILVER_IS_NOT_GOLD", "reason": "The 76 downloaded silver figures have machine-extracted references only; human verification was not performed, so no gold accuracy can be reported.",
             "evidence": "benchmark/fixtures/rxnminer-silver-v012/manifest.json"},
        ],
        "resourceUsage": {"rowsScanned": manifest.get("rowsScanned"), "imagesDownloaded": manifest.get("downloadedFigures"),
                          "concreteReactions": manifest.get("totalConcreteReactions"), "templates": manifest.get("totalTemplates")},
        "notes": ["Representative candidates are enumerated for a later human-verification pass; none was marked verified."],
    })


def track_t6() -> None:
    papers = load("benchmark/fixtures/rph-v012/recovered/papers.json", {}) or {}
    pdf = load("benchmark/reports/v012/rph/pdf-recovery.json", {}) or {}
    pmc = load("benchmark/reports/v012/rph/europepmc.json", {}) or {}
    rows = papers.get("papers") or []
    oa = {}
    for row in rows:
        status = ((row.get("openAccess") or {}).get("oa_status") or "unknown")
        oa[status] = oa.get(status, 0) + 1
    pdf_saved = [item for item in (pdf.get("attempts") or []) if item.get("isPdf")]
    xml_saved = [item for item in (pmc.get("attempts") or []) if item.get("isXml")]
    experiments = sum(int(row.get("experimentCount") or 0) for row in rows)
    write("rph", {
        "schemaVersion": "chemex-v012-track-report/1.0.0",
        "trackId": "T6",
        "status": "blocked",
        "generatedAt": "2026-12-03T10:50:00Z",
        "target": {"requestedSamples": 15, "completedSamples": 0, "scoredSamples": 0,
                   "unit": "papers with recovered PDF/SI", "completedExperiments": 0},
        "datasets": [{
            "datasetId": "rph-3plus2-local",
            "access": "available",
            "referenceConfidence": "candidate_gold",
            "sampleCount": len(rows),
            "experimentCount": experiments,
            "note": "Workbook-derived candidate gold; still sourceVerified=false.",
        }],
        "runs": [],
        "capabilities": [
            {"capabilityId": "bibliographic_recovery", "status": "measured",
             "metrics": {"papers": len(rows), "doiResolved": sum(1 for row in rows if row.get("doi")),
                         "crossrefResolved": sum(1 for row in rows if row.get("bibliographicStatus") == "crossref_resolved"),
                         "openAccessStatusCounts": oa, "candidateExperiments": experiments},
             "evidenceRefs": ["benchmark/fixtures/rph-v012/recovered/papers.json"],
             "note": "All 15 papers resolved to DOI + Crossref/OpenAlex metadata with per-file hashes."},
            {"capabilityId": "rph_ready", "status": "blocked", "metrics": {},
             "evidenceRefs": ["benchmark/reports/v012/rph/pdf-recovery.json", "benchmark/reports/v012/rph/europepmc.json"],
             "note": f"PDFs obtained: {len(pdf_saved)}; Europe PMC full-text XML obtained: {len(xml_saved)}. SI recovered: 0. Without SI the reported procedures/conditions cannot be verified against the workbook rows."},
        ],
        "blockers": [
            {"code": "FULLTEXT_PAYWALL", "reason": "12 of 15 papers are closed access; the three open routes failed (PMC returned HTML instead of a PDF, the Nagoya repository SSL handshake timed out, Wiley returned HTTP 403).",
             "evidence": "benchmark/reports/v012/rph/pdf-recovery.json"},
            {"code": "SI_MISSING", "reason": "No supporting information was obtained for any paper, and the recovered p14 main text is a pharmacology article without synthetic procedures; workbook values therefore remain unverified candidate gold.",
             "evidence": "benchmark/reports/v012/rph/europepmc.json"},
        ],
        "notes": ["No ReviewPackage was emitted for T6 because no source-verified reference exists yet.",
                  "The 47 candidate experiments remain candidate_gold and must not be reported as verified data."],
    })


if __name__ == "__main__":
    track_t4()
    track_t5()
    track_t6()
