#!/usr/bin/env python
"""ChemEx V2 public-benchmark + local-evaluation harness (Stage 3).

Two kinds of measurement are deliberately kept separate:

* LOCAL: reproducible metrics on the frozen ChemEx reports (W217 condition/yield
  slot P/R/F1 against Docling Table 2, W440 HRMS audit, the 5 total-synthesis
  visual smoke and the 10 nitrile-oxide blind sample).
* EXTERNAL: inventory/download manifest for the public OpenChemIE annotations
  and MERMaid-100 metadata.  No external score is invented when the required
  gold fields/PDF corpus/predictions are absent.

Usage:
  python benchmarks/eval_chemex.py local --out <json>
  python benchmarks/eval_chemex.py manifest --out <json>
  python benchmarks/eval_chemex.py score --gold <jsonl> --pred <jsonl> --out <json>
  python benchmarks/eval_chemex.py all --out-dir <dir>
"""
from __future__ import annotations
import argparse, hashlib, json, sqlite3, urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "60_reports" / "chemex_v2_phase2_20261218"
P1 = ROOT / "60_reports" / "chemex_v2_phase1_20261218"
PROD = ROOT / "02_reactions" / "chemex.sqlite3"
BENCH = ROOT / "_scratch" / "chemex_v2_phase2_eval" / "20261218T125100Z" / "benchmarks"


def _now(): return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
def _load(path): return json.loads(Path(path).read_text(encoding="utf-8"))
def _sha(path):
    h = hashlib.sha256(); f = Path(path).open("rb")
    try:
        for b in iter(lambda: f.read(1 << 20), b""): h.update(b)
    finally: f.close()
    return h.hexdigest()


def _prf(tp, fp, fn):
    p = tp / (tp + fp) if tp + fp else 0.0; r = tp / (tp + fn) if tp + fn else 0.0
    return {"tp": tp, "fp": fp, "fn": fn, "precision": round(p, 4), "recall": round(r, 4), "f1": round(2 * p * r / (p + r), 4) if p + r else 0.0}


def _slot_prf(gold_rows, pred_rows, field, normalise=None):
    gold = {}; pred = {}
    for r in gold_rows:
        key = str(r.get("label") or r.get("reaction_id"))
        v = r.get(field)
        if v is not None: gold[(key, normalise(v) if normalise else v)] = 1
    for r in pred_rows:
        key = str(r.get("label") or r.get("reaction_id"))
        v = r.get(field)
        if v is not None: pred[(key, normalise(v) if normalise else v)] = 1
    tp = len(set(gold) & set(pred)); fp = len(pred) - tp; fn = len(gold) - tp
    return _prf(tp, fp, fn)


def local_w217():
    from chemex import v2_phase1
    plan = _load(P1 / "w217_condition_plan.json")
    gold = plan.get("scope_rows") or []
    c = sqlite3.connect("file:" + str(PROD) + "?mode=ro", uri=True); c.row_factory = sqlite3.Row
    try: rows = [dict(r) for r in c.execute("SELECT * FROM reactions WHERE paper_id=?", ("W2176528826",)).fetchall()]
    finally: c.close()
    pred = []
    for r in rows:
        p = v2_phase1._active(r)
        cond = p.get("conditions") or {}
        label = v2_phase1.reaction_label(p)
        pred.append({"reaction_id": r["reaction_id"], "label": label, "time_h": cond.get("time_h"), "temperature_c": cond.get("temperature_c"),
                     "yield_value": p.get("yield_value", r.get("yield_value"))})
    fields = ("time_h", "temperature_c", "yield_value")
    out = {"gold_rows": len(gold), "predicted_rows": len(pred), "per_field": {}}
    allg = {}; allp = {}
    for fld in fields:
        def norm(v):
            try: return round(float(v), 4)
            except Exception: return str(v)
        out["per_field"][fld] = _slot_prf(gold, pred, fld, norm)
        for g in gold:
            if g.get(fld) is not None: allg[(str(g.get("label")), fld, norm(g[fld]))] = 1
        for p in pred:
            if p.get(fld) is not None: allp[(str(p.get("label")), fld, norm(p[fld]))] = 1
    tp = len(set(allg) & set(allp)); out["micro"] = _prf(tp, len(allp) - tp, len(allg) - tp)
    out["gold_source"] = "w217_condition_plan.json (Docling Table 2 Time_b + main 60 C prose + Table 2 yield)"
    out["note"] = "Slot-level set P/R/F1: each (label, value) is a positive; missing or wrong values count as FN; wrong predicted values also FP."
    return out


def local_w440():
    h = _load(P1 / "w440_hrms_verification.json")
    out = {"reactions": h.get("reactions"), "status_counts": h.get("status_counts"), "per_record_status_counts": h.get("per_record_status_counts"),
           "labels_with_formula_mismatch": h.get("labels_with_formula_mismatch"), "mixed_record_rows": h.get("mixed_record_rows"),
           "flag_counts": h.get("flag_counts"), "audit_only": True}
    return out


def local_phase2():
    out = {}
    sf = REPORT / "scheme_filter_summary.json"
    if sf.is_file():
        d = _load(sf); out["scheme_filter"] = {"documents": d.get("document_count"), "papers": d.get("paper_count"), "totals": d.get("totals")}
    ts = REPORT / "stage3_total_synthesis.json"
    if ts.is_file():
        d = _load(ts); out["total_synthesis_5"] = d.get("totals")
    no = REPORT / "stage3_nitrile_oxide.json"
    if no.is_file():
        d = _load(no); out["nitrile_oxide_10"] = {"totals": d.get("totals"), "docling_cold_seconds": d.get("docling_cold_seconds"), "papers": [{k: p.get(k) for k in ("paper_id", "has_si", "si_status", "docling_pages", "docling_seconds", "docling_seconds_cold", "docling_seconds_warm_rerun", "scheme_filter", "objects", "rdkit_valid", "rdkit_valid_rate", "hrms_records", "hrms_match_objects", "hrms_mismatch_objects", "condition_coverage", "conditions", "candidates_written")} for p in d.get("papers", [])]}
    return out


def download_manifest():
    oc = {"dataset": "OpenChemIE annotations / reaction structures", "code": "https://github.com/CrystalEye42/OpenChemIE",
          "data_mirror": "https://huggingface.co/datasets/Ozymandias314/OpenChemIEData",
          "files": [
              {"name": "r_group_resolution_data.json", "url": "https://huggingface.co/datasets/Ozymandias314/OpenChemIEData/resolve/main/r_group_resolution_data.json", "bytes": 313433},
              {"name": "reaxys_data.json", "url": "https://huggingface.co/datasets/Ozymandias314/OpenChemIEData/resolve/main/reaxys_data.json", "bytes": 211925},
              {"name": "r_group_resolution_diagrams.zip", "url": "https://huggingface.co/datasets/Ozymandias314/OpenChemIEData/resolve/main/r_group_resolution_diagrams.zip", "bytes": 28072150},
          ],
          "license_note": "See CrystalEye42/OpenChemIE repository and the HF dataset card; third-party annotations are not ChemEx-verified gold.",
          "local_downloaded": str(BENCH / "openchemie"),
          "observed_inventory": {"figures": 78, "detailed_reactions": 1007, "reaxys_doi_keys": 21, "reaxys_reactions": 2679, "condition_yield_labels_present": False},
          "blocker": "The available OpenChemIE annotation files contain structures/reaction templates and Reaxys reaction SMILES, but no reaction condition or yield labels. A condition/yield P/R/F1 score cannot be computed honestly from this file; it needs the condition/yield-labelled subset or ChemRxnExtractor output+gold."}
    mh = {"dataset": "MERMaid-100", "record": "https://zenodo.org/records/14917752", "api": "https://zenodo.org/api/records/14917752",
          "files": [
              {"name": "MERMaid100_DOI_list.json", "url": "https://zenodo.org/records/14917752/files/MERMaid100_DOI_list.json?download=1", "bytes": 2382, "md5": "1819415d838449f3018daa1314b52d09"},
              {"name": "extracted_rxn_dictionaries.zip", "url": "https://zenodo.org/records/14917752/files/extracted_rxn_dictionaries.zip?download=1", "bytes": 225715, "md5": "4a4df7053764d4fc9c52e87fd1a910bb"},
              {"name": "prompts.zip", "url": "https://zenodo.org/records/14917752/files/prompts.zip?download=1", "bytes": 9035, "md5": "51ca017ce749e387ef5002de713268d8"},
          ],
          "local_downloaded": str(BENCH / "mermaid"),
          "blocker": "No PDF corpus is distributed in this record (only DOI lists, extracted reaction dictionaries, prompts and graphs); the record API succeeded but file downloads returned HTTP 429/403. Full Hard-Match requires the 100 PDFs + predictions; only the manifest/inventory is recorded."}
    return {"schema": "chemex.benchmark-download-manifest.v1", "generated_at": _now(), "openchemie": oc, "mermaid100": mh}


def _inventory():
    out = {}
    oc = BENCH / "openchemie"
    if oc.is_dir():
        out["openchemie_files"] = [{"name": p.name, "bytes": p.stat().st_size, "sha256": _sha(p)} for p in sorted(oc.glob("*.json"))]
        r = _load(oc / "r_group_resolution_data.json"); rx = _load(oc / "reaxys_data.json")
        out["openchemie"] = {"figures": len(r), "detailed_reactions": sum(len(x.get("detailed_reactions") or {}) for x in r), "reaxys_doi_keys": len(rx), "reaxys_reactions": sum(len(v) if isinstance(v, list) else 0 for v in rx.values()), "condition_yield_labels_present": False}
    mh = BENCH / "mermaid"
    out["mermaid100"] = {"metadata_downloaded": [p.name for p in mh.glob("*")] if mh.is_dir() else [], "download_blocked": not any((mh / n).exists() for n in ("MERMaid100_DOI_list.json", "extracted_rxn_dictionaries.zip"))}
    return out


def score_files(gold_path, pred_path, out_path):
    g = [json.loads(x) for x in Path(gold_path).read_text(encoding="utf-8").splitlines() if x.strip()]
    p = [json.loads(x) for x in Path(pred_path).read_text(encoding="utf-8").splitlines() if x.strip()]
    fields = ("time_h", "temperature_c", "yield_value")
    out = {"schema": "chemex.benchmark-score.v1", "gold_rows": len(g), "pred_rows": len(p), "per_field": {}, "micro": None}
    allg = set(); allp = set()
    for fld in fields:
        gs = {(str(r.get("reaction_id") or r.get("label")), fld, r.get(fld)) for r in g if r.get(fld) is not None}; ps = {(str(r.get("reaction_id") or r.get("label")), fld, r.get(fld)) for r in p if r.get(fld) is not None}
        out["per_field"][fld] = _prf(len(gs & ps), len(ps - gs), len(gs - ps)); allg |= gs; allp |= ps
    out["micro"] = _prf(len(allg & allp), len(allp - allg), len(allg - allp))
    Path(out_path).parent.mkdir(parents=True, exist_ok=True); Path(out_path).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8"); return out


def main():
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("local", "manifest", "all"):
        p = sub.add_parser(name); p.add_argument("--out", default=str(REPORT / ("benchmark_results.json" if name != "manifest" else "benchmark_download_manifest.json")))
        if name == "all": p.add_argument("--out-dir", default=str(REPORT))
    sc = sub.add_parser("score"); sc.add_argument("--gold", required=True); sc.add_argument("--pred", required=True); sc.add_argument("--out", required=True)
    a = ap.parse_args()
    if a.cmd == "score": print(json.dumps(score_files(a.gold, a.pred, a.out), ensure_ascii=False, indent=2)); return
    if a.cmd == "manifest":
        x = download_manifest(); Path(a.out).parent.mkdir(parents=True, exist_ok=True); Path(a.out).write_text(json.dumps({**x, "inventory": _inventory()}, ensure_ascii=False, indent=2), encoding="utf-8"); print("wrote", a.out); return
    local = {"schema": "chemex.local-benchmark.v1", "generated_at": _now(), "W217_condition_yield": local_w217(), "W440_hrms": local_w440(), "phase2": local_phase2()}
    if a.cmd == "local":
        Path(a.out).parent.mkdir(parents=True, exist_ok=True); Path(a.out).write_text(json.dumps(local, ensure_ascii=False, indent=2), encoding="utf-8"); print("wrote", a.out); return
    od = Path(a.out_dir); od.mkdir(parents=True, exist_ok=True)
    (od / "benchmark_results.json").write_text(json.dumps({**local, "external": {"openchemie": {"status": "not_scored", "reason": download_manifest()["openchemie"]["blocker"]}, "mermaid100": {"status": "blocked", "reason": download_manifest()["mermaid100"]["blocker"]}, "manifest": download_manifest(), "inventory": _inventory()}}, ensure_ascii=False, indent=2), encoding="utf-8")
    (od / "benchmark_download_manifest.json").write_text(json.dumps({**download_manifest(), "inventory": _inventory()}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"local": local["W217_condition_yield"]["micro"], "external": {k: v["status"] for k, v in {"openchemie": {"status": "not_scored"}, "mermaid100": {"status": "blocked"}}.items()}}, ensure_ascii=False))


if __name__ == "__main__": main()
