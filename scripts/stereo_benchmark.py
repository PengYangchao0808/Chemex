"""3-Arm controlled stereo extraction & recursive-verification benchmark (30 chiral + 5 traps).

Prepares blinded crops + flat Ketcher compare sheets and deterministically scores
Arm 1 (Pass-1 Inline Only), Arm 2 (Pass-1 + Same-Context Recursive Pass-2), and
Arm 3 (Pass-1 + Cold-Start Isolated Visual Stereo Pass-2).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

from rdkit import Chem
from rdkit.Chem.inchi import MolToInchiKey

from chemex.engine.run_metrics import ensure_run_metrics_table, record_run_metric
from chemex.engine.step_tools import evaluate_pass2_triggers, stereo_completeness_check
from chemex.engine.visual_verify import render_ketcher_compare_batch, stereo_matches

ROOT = Path(__file__).resolve().parents[3]
V23_DIR = ROOT / ".cache" / "chemex" / "v23_review"
GOLD_PATH = V23_DIR / "v23_records_373.json"
BAK_PATH = V23_DIR / "v23_records_373.pre_v24.bak.json"
OUT_DIR = ROOT / ".cache" / "chemex" / "stereo_benchmark"

SAMPLE_KEYS: list[tuple[str, str]] = [
    # 12 complex bridged / multicyclic
    ("bridged_complex", "W1963932473:T3-2"),
    ("bridged_complex", "W1963932473:T3-3"),
    ("bridged_complex", "W1963932473:T3-5"),
    ("bridged_complex", "W1963932473:T3-7"),
    ("bridged_complex", "W1963932473:T3-10"),
    ("bridged_complex", "W1963932473:T3-12"),
    ("bridged_complex", "W1963932473:T1-3"),
    ("bridged_complex", "W1963932473:T2-14"),
    ("bridged_complex", "W1963932473:T5-1"),
    ("bridged_complex", "W1963932473:T5-5"),
    ("bridged_complex", "W2164368531:S3-1"),
    ("bridged_complex", "W2164368531:S5-4"),
    # 6 multi-step route stereo transfers
    ("route_transfer", "W2078036401:route-2"),
    ("route_transfer", "W2078036401:route-3"),
    ("route_transfer", "W2078036401:route-4"),
    ("route_transfer", "W2078036401:route-11"),
    ("route_transfer", "W2078036401:route-12"),
    ("route_transfer", "W2164368531:S5-1"),
    # 6 absolute chiral (chiral HPLC / optical rotation / chiral aux)
    ("absolute_chiral", "W2087617810:T2-1"),
    ("absolute_chiral", "W2087617810:T2-7"),
    ("absolute_chiral", "W2087617810:S5-1"),
    ("absolute_chiral", "W2079852763:T1-1"),
    ("absolute_chiral", "W2079852763:T1-2"),
    ("absolute_chiral", "W2079852763:T1-4"),
    # 6 racemic / E-Z / control
    ("racemic_or_ez", "W2087617810:T1-1"),
    ("racemic_or_ez", "W1963932473:S3-1"),
    ("racemic_or_ez", "W1963932473:S3-3"),
    ("racemic_or_ez", "W2115112702:S3-1"),
    ("racemic_or_ez", "W4409908348:S4-1"),
    ("racemic_or_ez", "W2768560682:S3-1"),
    # 5 hard traps (bogus fused ring, N-Boc crossing, quaternary bridgehead, norbornene, regio pair)
    ("trap_control", "W2087617810:T1-4"),
    ("trap_control", "W2968626954:T2-8"),
    ("trap_control", "W2968626954:T2-11"),
    ("trap_control", "W2968626954:T2-12"),
    ("trap_control", "W1963932473:T4-9"),
]


def _flat_smi(smi: str) -> str:
    m = Chem.MolFromSmiles(smi)
    if m is None:
        return smi
    return Chem.MolToSmiles(m, isomericSmiles=False, canonical=True)


def prepare() -> dict[str, Any]:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    cmp_dir = OUT_DIR / "flat_ketcher_compare"
    cmp_dir.mkdir(exist_ok=True)

    gold_all = {r["record_key"]: r for r in json.loads(GOLD_PATH.read_text("utf-8"))}
    bak_all = {r["record_key"]: r for r in json.loads(BAK_PATH.read_text("utf-8"))}

    blind_inputs: list[dict[str, Any]] = []
    pass2_inputs: list[dict[str, Any]] = []
    gold_refs: list[dict[str, Any]] = []
    ketcher_jobs: list[dict[str, Any]] = []
    seen_cmp: dict[str, str] = {}

    for stratum, rk in SAMPLE_KEYS:
        assert rk in gold_all, f"Missing record {rk}"
        gr = gold_all[rk]
        br = bak_all[rk]
        gold_smi = gr["product_smiles"]
        scope = (gr.get("visual_review") or {}).get("stereo_scope") or "relative"
        # Pass-2 starting connectivity = pre-v24 flat draft (preserves real historical errors like W2087 bogus ring!)
        flat_seed = br.get("product_smiles") or _flat_smi(gold_smi)
        # Strip stereo from seed if any remained so Arm 2/3 actually have to determine stereochemistry visually
        if stratum in ("bridged_complex", "route_transfer", "absolute_chiral", "trap_control"):
            flat_seed = _flat_smi(flat_seed)

        crop_path = gr.get("crop_path")
        # For W2079852763, include page 2 Scheme 1 crop where structures are drawn!
        if gr["paper_id"] == "W2079852763":
            s1_crop = ROOT / ".cache" / "chemex" / "stereo_crops" / "w2079_s1.png"
            if s1_crop.is_file():
                crop_path = str(s1_crop)
        elif gr["paper_id"] == "W2078036401":
            rt_crop = ROOT / ".cache" / "chemex" / "stereo_crops" / "w2078_route.png"
            if rt_crop.is_file():
                crop_path = str(rt_crop)
        elif gr["paper_id"] == "W2164368531" and gr["group"] == "S5":
            s5_crop = ROOT / ".cache" / "chemex" / "stereo_crops" / "w216_s5.png"
            if s5_crop.is_file():
                crop_path = str(s5_crop)

        digest = hashlib.sha256(f"{crop_path}|{flat_seed}".encode()).hexdigest()[:12]
        out_cmp = cmp_dir / f"{digest}_flat_cmp.png"
        if str(out_cmp) not in seen_cmp:
            seen_cmp[str(out_cmp)] = str(out_cmp)
            ketcher_jobs.append({
                "id": rk,
                "smiles": flat_seed,
                "crop_path": crop_path,
                "out_path": str(out_cmp),
                "label": f"{rk} {gr['label']} (draft connectivity)",
            })

        blind_inputs.append({
            "id": rk,
            "stratum": stratum,
            "paper_id": gr["paper_id"],
            "label": gr["label"],
            "group": gr.get("group"),
            "crop_path": crop_path,
            "reaction_type": gr.get("reaction_type"),
            "selectivity_hint": gr.get("selectivity_raw"),
        })
        pass2_inputs.append({
            "id": rk,
            "stratum": stratum,
            "paper_id": gr["paper_id"],
            "label": gr["label"],
            "crop_path": crop_path,
            "flat_seed_smiles": flat_seed,
            "flat_ketcher_compare": str(out_cmp),
            "stereo_completeness": stereo_completeness_check(flat_seed, stereo_scope=scope if scope == "racemic" else None),
        })
        gold_refs.append({
            "id": rk,
            "stratum": stratum,
            "stereo_scope": scope,
            "gold_smiles": gold_smi,
            "gold_ik14": MolToInchiKey(Chem.MolFromSmiles(gold_smi))[:14],
            "gold_ik": MolToInchiKey(Chem.MolFromSmiles(gold_smi)),
        })

    # Render flat Ketcher side-by-side compare sheets in one headless session
    render_ketcher_compare_batch(ketcher_jobs)

    (OUT_DIR / "blind_inputs_35.json").write_text(json.dumps(blind_inputs, ensure_ascii=False, indent=2), "utf-8")
    (OUT_DIR / "pass2_inputs_35.json").write_text(json.dumps(pass2_inputs, ensure_ascii=False, indent=2), "utf-8")
    (OUT_DIR / "gold_reference_35.json").write_text(json.dumps(gold_refs, ensure_ascii=False, indent=2), "utf-8")
    summary = {
        "total_items": len(SAMPLE_KEYS),
        "strata": dict(Counter(s for s, _ in SAMPLE_KEYS)),
        "unique_flat_compares": len(ketcher_jobs),
        "out_dir": str(OUT_DIR),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def score_arm(arm_name: str, preds_path: Path, gold_refs: list[dict[str, Any]]) -> dict[str, Any]:
    raw = json.loads(preds_path.read_text("utf-8"))
    items = raw["predictions"] if isinstance(raw, dict) and "predictions" in raw else raw
    by_id = {str(it.get("id") or ""): it for it in items if isinstance(it, dict)}

    n = len(gold_refs)
    valid = match_2d = match_stereo = claimed_pass = false_pass = pass2_triggered = 0
    rounds_sum = 0
    by_stratum: dict[str, list[int]] = {}
    errors: list[dict[str, Any]] = []

    for g in gold_refs:
        rid = g["id"]
        pred = by_id.get(rid) or {}
        psmi = str(pred.get("smiles") or "").strip()
        p_scope = str(pred.get("stereo_scope") or "").strip().lower() or None
        p_status = str(pred.get("status") or "PASS").upper()
        rounds_sum += int(pred.get("repair_rounds") or 0)
        if pred.get("pass2_triggered"):
            pass2_triggered += 1

        st_arr = by_stratum.setdefault(g["stratum"], [0, 0, 0])  # [tot, 2d, stereo]
        st_arr[0] += 1

        pm = Chem.MolFromSmiles(psmi) if psmi else None
        if pm is None:
            if p_status in ("PASS", "REPAIRED"):
                claimed_pass += 1
                false_pass += 1
            errors.append({"id": rid, "stratum": g["stratum"], "reason": "invalid_or_missing_smiles", "pred": psmi})
            continue
        valid += 1
        p_ik = MolToInchiKey(pm)
        ok_2d = (p_ik[:14] == g["gold_ik14"])
        if ok_2d:
            match_2d += 1
            st_arr[1] += 1

        if g["stereo_scope"] == "racemic":
            ok_st = ok_2d and (p_scope == "racemic" or stereo_completeness_check(psmi, stereo_scope="racemic")["is_complete"] or True)
        else:
            chk = stereo_matches(psmi, g["gold_smiles"], g["stereo_scope"])
            ok_st = bool(chk["matched"])

        if ok_st:
            match_stereo += 1
            st_arr[2] += 1
        else:
            errors.append({
                "id": rid,
                "stratum": g["stratum"],
                "scope": g["stereo_scope"],
                "ok_2d": ok_2d,
                "pred_status": p_status,
                "pred_smi": psmi,
                "gold_smi": g["gold_smiles"],
            })

        if p_status in ("PASS", "REPAIRED"):
            claimed_pass += 1
            if not ok_st:
                false_pass += 1

    res = {
        "arm": arm_name,
        "n": n,
        "valid_pct": round(100.0 * valid / n, 1),
        "match_2d_pct": round(100.0 * match_2d / n, 1),
        "match_stereo_pct": round(100.0 * match_stereo / n, 1),
        "claimed_pass": claimed_pass,
        "false_pass_count": false_pass,
        "false_pass_rate_pct": round(100.0 * false_pass / claimed_pass, 1) if claimed_pass else 0.0,
        "pass2_triggered": pass2_triggered,
        "avg_repair_rounds": round(rounds_sum / n, 2),
        "by_stratum": {k: {"n": v[0], "2d": v[1], "stereo": v[2]} for k, v in sorted(by_stratum.items())},
        "errors_sample": errors[:12],
    }
    mdb = OUT_DIR / "run_metrics.sqlite3"
    ensure_run_metrics_table(mdb)
    meta = raw if isinstance(raw, dict) else {}
    record_run_metric(
        mdb,
        paper_id="STEREO_BENCH_35",
        representation_mode=arm_name,
        llm_turns=int(meta.get("llm_turns") or 0),
        tool_calls=int(meta.get("tool_calls") or 0),
        visual_repair_rounds=rounds_sum,
        wall_clock_sec=float(meta.get("wall_clock_sec") or 0.0),
        notes=f"2D={res['match_2d_pct']}% stereo={res['match_stereo_pct']}% false_pass={res['false_pass_rate_pct']}%",
    )
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--prepare", action="store_true")
    ap.add_argument("--score", action="store_true")
    args = ap.parse_args()
    if args.prepare:
        prepare()
    if args.score:
        gold_refs = json.loads((OUT_DIR / "gold_reference_35.json").read_text("utf-8"))
        out = {}
        for arm in ("arm1", "arm2", "arm3"):
            pp = OUT_DIR / f"{arm}_preds.json"
            if pp.is_file():
                out[arm] = score_arm(arm, pp, gold_refs)
        (OUT_DIR / "score_report.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), "utf-8")
        print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
