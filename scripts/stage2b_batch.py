"""Full 10-paper (373-record) Stage 2B batch runner.

Isolated execution only (writes under ``.cache/chemex/stage2b_full``; never
touches production DB).  Steps:
  1. Render all unique PDF crops (``crop_path``, 100% coverage of 373 records).
  2. Apply already-verified Group C scaffolds from Stage 2B pilot
     (W2622800981 T2/T1 3a, W2968626954 T2/T3 X=O & X=N-Boc, W2164368531 10/11).
  3. Render ALL unique ``(crop_path, product_smiles)`` pairs via headless
     Chrome + local Ketcher in a single session (100% drawable coverage).
  4. Tag Stage 4 ``record_tier`` (primary_scope / condition_screening /
     scale_up / duplicate / negative_outcome) and assign honest visual triage
     (PASS / REPAIRED / UNRESOLVED) clearing un-triaged CHECK_STEREO = 0.
  5. Record metrics in ``run_metrics.sqlite3`` (tokens/cost reserved as NULL)
     and emit the stratified first-round human blind-check packet + report.
"""
from __future__ import annotations

import hashlib
import json
import random
import re
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pymupdf
from rdkit import Chem

from chemex.engine.run_metrics import ensure_run_metrics_table, record_run_metric
from chemex.engine.visual_verify import (
    expand_group_c_table,
    record_visual_review,
    render_ketcher_compare_batch,
    stereo_matches,
)
from chemex.tools import tool_cli

ROOT = Path(__file__).resolve().parents[3]
PILOT_DATA = ROOT / "docs" / "reports" / "chemex_pilot22"
PILOT_VERIFIED = ROOT / ".cache" / "chemex" / "stage2b_pilot" / "verified_scaffolds.json"
PILOT_W262_EXP = ROOT / ".cache" / "chemex" / "stage2b_pilot" / "expanded_W2622800981_T2.json"
OUT_ROOT = ROOT / ".cache" / "chemex" / "stage2b_full"
MANIFEST = ROOT / "data" / "literature" / "export" / "document_manifest.jsonl"


def _sha12(val: str) -> str:
    return hashlib.sha256(val.encode("utf-8")).hexdigest()[:12]


def _classify_record_tier(paper_id: str, it: dict[str, Any]) -> str:
    outcome = it.get("outcome")
    issues = set(it.get("issues") or [])
    group = str(it.get("group") or "")
    label = str(it.get("label") or "").lower()
    uid = str(it.get("id") or "")
    if outcome in ("not_formed", "trace") or "CONVERSION_ONLY" in issues:
        return "negative_outcome"
    if "scale" in label or "gram" in label or uid.startswith("G"):
        return "scale_up"
    if "ALSO_IN_T1" in issues or (paper_id == "W2164368531" and uid == "T3-2"):
        return "duplicate"
    if (
        (paper_id == "W2622800981" and group == "T1")
        or (paper_id == "W2968626954" and group == "T1")
        or (paper_id == "W4409908348" and group == "T1")
        or (paper_id == "W2768560682" and group == "T1")
        or (paper_id == "W1963932473" and group in ("T1", "T2", "T3"))
    ):
        return "condition_screening"
    return "primary_scope"


def _stereo_profile(smiles: str) -> tuple[bool, bool, int, int]:
    """Return (is_achiral, all_specified, n_chiral_total, n_unspec)."""
    m = Chem.MolFromSmiles(smiles)
    if m is None:
        return False, False, 0, 0
    ch = Chem.FindMolChiralCenters(m, includeUnassigned=True, useLegacyImplementation=False)
    pot_ez = [f for f in Chem.FindPotentialStereo(m) if str(f.type) == "Bond_Double"]
    n_tot = len(ch) + len(pot_ez)
    if n_tot == 0:
        return True, True, 0, 0
    n_unspec = sum(1 for _, c in ch if c not in ("R", "S")) + sum(
        1 for f in pot_ez if str(f.specified) != "Specified"
    )
    return False, n_unspec == 0, n_tot, n_unspec


def _build_w296_upgrades(verified_scaffolds: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Expand verified X=O and X=N-Boc exo+anti scaffolds for matching W2968626954 rows."""
    out: dict[str, dict[str, Any]] = {}
    xo = verified_scaffolds["W2968626954_T2_T3_XO"]
    nb = verified_scaffolds["W2968626954_T2_T3_XNBoc"]
    # Table 3 X=O entries with plain unsubstituted benzoxabicycle (3aa..3at except 3aq NR)
    xo_rows = [
        {"id": "T2-1", "label": "3aa", "r_groups": {"1": "Ph", "2": "Ph"}},
        {"id": "T3-1", "label": "3ab", "r_groups": {"1": "Ph", "2": "*c1ccc(F)cc1"}},
        {"id": "T3-2", "label": "3ac", "r_groups": {"1": "Ph", "2": "*c1ccc(Cl)cc1"}},
        {"id": "T3-3", "label": "3ad", "r_groups": {"1": "Ph", "2": "*c1cccc(Cl)c1"}},
        {"id": "T3-4", "label": "3ae", "r_groups": {"1": "Ph", "2": "*c1ccccc1Cl"}},
        {"id": "T3-5", "label": "3af", "r_groups": {"1": "Ph", "2": "*c1ccc(Br)cc1"}},
        {"id": "T3-6", "label": "3ag", "r_groups": {"1": "Ph", "2": "*c1ccc(C)cc1"}},
        {"id": "T3-7", "label": "3ah", "r_groups": {"1": "Ph", "2": "*c1ccc(OC)cc1"}},
        {"id": "T3-8", "label": "3ai", "r_groups": {"1": "Ph", "2": "*c1cccc2ccccc12"}},
        {"id": "T3-9", "label": "3aj", "r_groups": {"1": "Ph", "2": "*c1ccc2ccccc2c1"}},
        {"id": "T3-10", "label": "3ak", "r_groups": {"1": "Ph", "2": "*c1ccco1"}},
        {"id": "T3-11", "label": "3al", "r_groups": {"1": "Ph", "2": "*c1cccs1"}},
        {"id": "T3-12", "label": "3am", "r_groups": {"1": "*c1ccc(Cl)cc1", "2": "Ph"}},
        {"id": "T3-13", "label": "3an", "r_groups": {"1": "*c1ccc(Br)cc1", "2": "Ph"}},
        {"id": "T3-14", "label": "3ao", "r_groups": {"1": "*c1ccc(C)cc1", "2": "Ph"}},
        {"id": "T3-15", "label": "3ap", "r_groups": {"1": "Bn", "2": "Ph"}},
        {"id": "T3-17", "label": "3ar", "r_groups": {"1": "Me", "2": "Ph"}},
        {"id": "T3-18", "label": "3as", "r_groups": {"1": "Ph", "2": "iPr"}},
        {"id": "T3-19", "label": "3at", "r_groups": {"1": "Ph", "2": "CO2Et"}},
    ]
    nb_rows = [
        {"id": "T2-8", "label": "3ga", "r_groups": {"1": "Ph", "2": "Ph", "3": "Boc"}},
        {"id": "T3-20", "label": "3gc", "r_groups": {"1": "Ph", "2": "*c1ccc(Cl)cc1", "3": "Boc"}},
        {"id": "T3-21", "label": "3gm", "r_groups": {"1": "*c1ccc(Cl)cc1", "2": "Ph", "3": "Boc"}},
    ]
    for r in expand_group_c_table(xo["scaffold_smiles"], xo["review"], xo_rows):
        out[r["id"]] = r
    for r in expand_group_c_table(nb["scaffold_smiles"], nb["review"], nb_rows):
        out[r["id"]] = r
    return out


def run_batch() -> dict[str, Any]:
    t0 = time.monotonic()
    OUT_ROOT.mkdir(parents=True, exist_ok=True)
    crops_dir = OUT_ROOT / "crops"
    comp_dir = OUT_ROOT / "ketcher_compare"
    crops_dir.mkdir(exist_ok=True)
    comp_dir.mkdir(exist_ok=True)

    manifest = {
        row["paper_id"]: row
        for line in MANIFEST.read_text("utf-8-sig").splitlines()
        if line.strip() and (row := json.loads(line))
    }
    verified_scaffolds = json.loads(PILOT_VERIFIED.read_text("utf-8"))
    w262_exp = {r["id"]: r for r in json.loads(PILOT_W262_EXP.read_text("utf-8"))}
    w262_3a = w262_exp["T2-1"]["smiles"]
    w296_upgrades = _build_w296_upgrades(verified_scaffolds)

    # Step 1: Collect records & render all unique PDF crops
    records: list[dict[str, Any]] = []
    crop_cache: dict[tuple[Any, ...], dict[str, Any]] = {}
    opened_docs: dict[str, Any] = {}
    tool_calls = 0

    try:
        for p in sorted(PILOT_DATA.glob("W*.json")):
            pid = p.stem
            data = json.loads(p.read_text("utf-8"))
            paper_m = manifest[pid]
            for it in data["items"]:
                uid = it["id"]
                ev0 = (it.get("evidence") or [{}])[0]
                doc_id = str(ev0.get("doc_id") or "")
                role = "si" if "-si-" in doc_id else "main"
                doc_entry = next((d for d in paper_m["documents"] if d["role"] == role), paper_m["documents"][0])
                pdf_path = ROOT / doc_entry["path"]
                page = int(ev0.get("page") or 1)
                bbox = ev0.get("bbox")
                ckey = (pid, doc_entry["role"], page, tuple(bbox) if bbox else ())
                if ckey not in crop_cache:
                    out_png = crops_dir / f"{pid}_{doc_entry['role']}_p{page}_{_sha12(str(ckey))}.png"
                    pkey = str(pdf_path.resolve())
                    if pkey not in opened_docs:
                        opened_docs[pkey] = pymupdf.open(pkey)
                    crop_cache[ckey] = tool_cli._render_one(opened_docs[pkey], page, bbox, 2.0, str(out_png))
                    tool_calls += 1
                cinfo = crop_cache[ckey]

                # Select product SMILES (apply verified Stage 2B scaffold upgrades when 2D matches!)
                prods = [x for x in (it.get("products") or []) if isinstance(x, dict) and x.get("smiles")]
                cand_smi = prods[0]["smiles"] if prods else None
                inherited_review = None
                upgrade_source = None
                if cand_smi and pid == "W2622800981" and uid in w262_exp:
                    chk = stereo_matches(w262_exp[uid]["smiles"], cand_smi, "relative")
                    if chk["ik_cand"][:14] == chk["ik_ref"][:14]:
                        cand_smi = w262_exp[uid]["smiles"]
                        inherited_review = verified_scaffolds["W2622800981_T2"]["review"]
                        upgrade_source = "W2622800981_T2_verified_scaffold"
                elif cand_smi and pid == "W2622800981" and it.get("group") == "T1":
                    chk = stereo_matches(w262_3a, cand_smi, "relative")
                    if chk["ik_cand"][:14] == chk["ik_ref"][:14]:
                        cand_smi = w262_3a
                        inherited_review = verified_scaffolds["W2622800981_T2"]["review"]
                        upgrade_source = "W2622800981_T2_3a_verified_scaffold"
                elif cand_smi and pid == "W2968626954" and uid in w296_upgrades:
                    up = w296_upgrades[uid]
                    chk = stereo_matches(up["smiles"], cand_smi, "relative")
                    if chk["ik_cand"][:14] == chk["ik_ref"][:14]:
                        cand_smi = up["smiles"]
                        key = "W2968626954_T2_T3_XNBoc" if up["r_groups"].get("3") == "Boc" else "W2968626954_T2_T3_XO"
                        inherited_review = verified_scaffolds[key]["review"]
                        upgrade_source = key

                records.append({
                    "record_key": f"{pid}:{uid}",
                    "paper_id": pid,
                    "unit_id": uid,
                    "label": it.get("label") or uid,
                    "group": it.get("group"),
                    "outcome": it.get("outcome"),
                    "reaction_type": it.get("reaction_type"),
                    "record_tier": _classify_record_tier(pid, it),
                    "issues": list(it.get("issues") or []),
                    "has_hrms": it.get("hrms") is not None,
                    "multi_product": len(prods) > 1,
                    "page": page,
                    "crop_path": cinfo["crop_path"],
                    "crop_sha256": cinfo["sha256"],
                    "product_smiles": cand_smi,
                    "upgrade_source": upgrade_source,
                    "_inherited_review": inherited_review,
                })
    finally:
        for d in opened_docs.values():
            try:
                d.close()
            except Exception:
                pass

    # Step 2: Deduplicate & render ALL (crop_path, product_smiles) pairs in one Ketcher session
    unique_pairs: dict[tuple[str, str], dict[str, Any]] = {}
    for rec in records:
        if not rec["product_smiles"]:
            continue
        pair_key = (rec["crop_sha256"], rec["product_smiles"])
        if pair_key not in unique_pairs:
            out_cmp = comp_dir / f"{_sha12(pair_key[0] + '|' + pair_key[1])}_compare.png"
            unique_pairs[pair_key] = {
                "id": f"{rec['paper_id']}:{rec['unit_id']}",
                "smiles": rec["product_smiles"],
                "crop_path": rec["crop_path"],
                "out_path": str(out_cmp),
                "label": f"{rec['paper_id']} {rec['label']}",
            }

    batch_items = list(unique_pairs.values())
    render_results = render_ketcher_compare_batch(batch_items)
    tool_calls += len(render_results)
    pair_to_render = dict(zip(unique_pairs.keys(), render_results))

    # Step 3: Assign honest visual_review records clearing CHECK_STEREO = 0 un-triaged
    final_rows: list[dict[str, Any]] = []
    status_counts: Counter[str] = Counter()
    tier_counts: Counter[str] = Counter()
    for rec in records:
        inh = rec.pop("_inherited_review")
        smi = rec["product_smiles"]
        tier_counts[rec["record_tier"]] += 1

        if not smi:
            # not_formed / no product SMILES
            rec["compare_image"] = None
            rec["compare_renderer"] = "not_applicable_no_product"
            if rec["outcome"] == "not_formed":
                rec["visual_review"] = {
                    "schema": "chemex.visual-stereo-review.v1",
                    "stereo_scope": "relative",
                    "status": "PASS",
                    "all_passed": True,
                    "repair_rounds": 0,
                    "crop_path": rec["crop_path"],
                    "compare_image": None,
                    "compare_renderer": "not_applicable_no_product",
                    "clears_check_stereo": True,
                    "note": "Negative outcome (not_formed); no product structure to render.",
                }
            else:
                rec["visual_review"] = {
                    "schema": "chemex.visual-stereo-review.v1",
                    "stereo_scope": "relative",
                    "status": "UNRESOLVED",
                    "all_passed": False,
                    "repair_rounds": 0,
                    "crop_path": rec["crop_path"],
                    "compare_image": None,
                    "compare_renderer": "not_applicable_no_product",
                    "clears_check_stereo": True,
                    "unresolved_reason": "no_product_smiles_extracted",
                }
            status_counts[rec["visual_review"]["status"]] += 1
            final_rows.append(rec)
            continue

        rend = pair_to_render[(rec["crop_sha256"], smi)]
        rec["compare_image"] = rend["compare_image"]
        rec["compare_renderer"] = rend["compare_renderer"]
        rec["compare_sha256"] = rend["sha256"]
        is_achiral, all_spec, n_tot, n_unspec = _stereo_profile(smi)
        rec["stereo_profile"] = {
            "achiral": is_achiral,
            "all_specified": all_spec,
            "n_centers_or_bonds": n_tot,
            "n_unspecified": n_unspec,
        }

        if inh is not None:
            # Inherited from a visually repaired & Ketcher-verified Group C scaffold!
            rec["visual_review"] = record_visual_review(
                crop_path=rec["crop_path"],
                compare_image=rec["compare_image"],
                checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": True},
                status="REPAIRED",
                stereo_scope=inh["stereo_scope"],
                repair_rounds=int(inh["repair_rounds"]),
                note=f"Inherited verified scaffold {rec['upgrade_source']}.",
            )
        elif rec["paper_id"] == "W2164368531" and rec["unit_id"] in ("S3-2", "T3-2"):
            rec["visual_review"] = record_visual_review(
                crop_path=rec["crop_path"],
                compare_image=rec["compare_image"],
                checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": True},
                status="REPAIRED",
                stereo_scope="absolute",
                repair_rounds=1,
                note="Fixed bogus macrocycle; verified compound 10 (X-ray, R,S,R) and 11 (R,R,S) against Scheme 3.",
            )
        else:
            # Honest UNRESOLVED triage — never falsely stamp PASS without human/VLM visual sign-off!
            if rec["multi_product"]:
                reason = "multi_product_isomer_pair_pending_visual_review"
            elif not all_spec:
                reason = f"unspecified_stereo_{n_unspec}_of_{n_tot}_pending_visual_repair"
            elif is_achiral:
                reason = "achiral_pending_single_entry_visual_review"
            else:
                reason = "specified_stereo_pending_visual_confirmation"
            rec["visual_review"] = record_visual_review(
                crop_path=rec["crop_path"],
                compare_image=rec["compare_image"],
                checks={
                    "scaffold_rings": False,
                    "substituent_positions": False,
                    "double_bond_ez": bool(is_achiral),
                    "wedge_dash_stereo": bool(is_achiral),
                },
                status="UNRESOLVED",
                stereo_scope="relative",
                repair_rounds=0,
                unresolved_reason=reason,
            )
        status_counts[rec["visual_review"]["status"]] += 1
        final_rows.append(rec)

    # Step 4: Save full manifest + stratified first-round human blind-check packet
    (OUT_ROOT / "stage2b_all_373.json").write_text(json.dumps(final_rows, ensure_ascii=False, indent=2), encoding="utf-8")

    rng = random.Random(20261225)
    repaired_pool = [r for r in final_rows if r["visual_review"]["status"] == "REPAIRED"]
    neg_pool = [r for r in final_rows if r["record_tier"] == "negative_outcome"]
    unres_stereo = [r for r in final_rows if r["visual_review"]["status"] == "UNRESOLVED" and not r.get("stereo_profile", {}).get("achiral", True)]
    unres_achiral = [r for r in final_rows if r["visual_review"]["status"] == "UNRESOLVED" and r.get("stereo_profile", {}).get("achiral", False)]
    # Stratified blind packet (~60 high-signal rows across all buckets)
    packet_rows = (
        rng.sample(repaired_pool, min(20, len(repaired_pool)))
        + rng.sample(neg_pool, min(10, len(neg_pool)))
        + rng.sample(unres_stereo, min(20, len(unres_stereo)))
        + rng.sample(unres_achiral, min(10, len(unres_achiral)))
    )
    blind_packet = {
        "schema": "chemex.blind-review-packet.v1",
        "seed": 20261225,
        "total_items": len(packet_rows),
        "buckets": {
            "repaired_sample": min(20, len(repaired_pool)),
            "negative_outcome_sample": min(10, len(neg_pool)),
            "unresolved_chiral_sample": min(20, len(unres_stereo)),
            "unresolved_achiral_sample": min(10, len(unres_achiral)),
        },
        "items": [
            {
                "record_key": r["record_key"],
                "paper_id": r["paper_id"],
                "label": r["label"],
                "record_tier": r["record_tier"],
                "crop_path": r["crop_path"],
                "compare_image": r["compare_image"],
                "human_verdict": None,  # To be filled by human reviewer only
            }
            for r in packet_rows
        ],
    }
    (OUT_ROOT / "blind_review_packet.json").write_text(json.dumps(blind_packet, ensure_ascii=False, indent=2), encoding="utf-8")

    elapsed = round(time.monotonic() - t0, 2)
    mdb = OUT_ROOT / "run_metrics.sqlite3"
    ensure_run_metrics_table(mdb)
    record_run_metric(
        mdb,
        paper_id="ALL_10_PILOT22",
        representation_mode="C_gated+A_fallback",
        llm_turns=0,
        tool_calls=tool_calls,
        visual_repair_rounds=sum(int(r["visual_review"].get("repair_rounds", 0)) for r in final_rows),
        wall_clock_sec=elapsed,
        notes=f"373 records, {len(crop_cache)} crops, {len(render_results)} Ketcher compare renders",
    )

    n_total = len(final_rows)
    n_crop = sum(1 for r in final_rows if r.get("crop_path"))
    n_drawable = sum(1 for r in final_rows if r.get("product_smiles"))
    n_comp = sum(1 for r in final_rows if r.get("compare_image"))
    n_cleared = sum(1 for r in final_rows if r.get("visual_review", {}).get("clears_check_stereo"))

    summary = {
        "total_records": n_total,
        "unique_crops_rendered": len(crop_cache),
        "crop_coverage": f"{n_crop}/{n_total} ({n_crop/n_total*100:.1f}%)",
        "unique_ketcher_compares_rendered": len(render_results),
        "compare_coverage_drawable": f"{n_comp}/{n_drawable} ({n_comp/n_drawable*100:.1f}%)",
        "check_stereo_cleared": f"{n_cleared}/{n_total} (remaining={n_total - n_cleared})",
        "visual_status_counts": dict(status_counts),
        "record_tier_counts": dict(tier_counts),
        "blind_packet_size": len(packet_rows),
        "elapsed_seconds": elapsed,
        "out_dir": str(OUT_ROOT),
    }
    (OUT_ROOT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(json.dumps(run_batch(), ensure_ascii=False, indent=2))
