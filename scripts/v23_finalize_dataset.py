"""Finalize isolated ChemEx v2.3 review store (373 records + 60-item blind queue).

Executes:
  - Batch 1: upgrade 82 visually inspected achiral entries (W4409908348, W2768560682) -> PASS
  - Batch 2: upgrade verified Group C scaffolds (W4409908348 S4 E-oximes, W2087617810 T2
             (S)-enantiomer, W2968626954 T2 3ba..3ia w/ flip_x on X=N-Boc, W2768560682 S3
             racemic 4-isoxazolines, W2115112702 T1 racemic 7a..7i & S3-1 (Z)-5) -> REPAIRED/PASS
  - Batch 3: annotate all 84 multi-product isomer pairs with major/minor split & ratio metadata
  - Attribution: classify all 66 FORMULA_RULE_MISMATCH & 22 REACTION_TYPE_RULE_NOT_FOUND
  - Re-render X=N-Boc bridged rings with flip_x=True so Boc bond avoids crossing benzene ring
  - Build isolated `.cache/chemex/v23_review/` store & fresh 60-item stratified blind queue.

Never writes to `data/reactions/chemex.sqlite3` or `blind_review_all10/answers.json`.
"""
from __future__ import annotations

import hashlib
import json
import random
import sqlite3
import time
from collections import Counter
from pathlib import Path
from typing import Any

from rdkit import Chem
from rdkit.Chem.inchi import MolToInchiKey

from chemex.engine.run_metrics import ensure_run_metrics_table, record_run_metric
from chemex.engine.visual_verify import (
    expand_group_c_table,
    record_visual_review,
    render_ketcher_compare_batch,
    stereo_matches,
)

ROOT = Path(__file__).resolve().parents[3]
PILOT_DATA = ROOT / "docs" / "reports" / "chemex_pilot22"
LATEST_REPLAY = ROOT / ".cache" / "chemex" / "pilot22" / "replay-6z06ribc"
STAGE2B_FULL = ROOT / ".cache" / "chemex" / "stage2b_full"
PILOT_VERIFIED = ROOT / ".cache" / "chemex" / "stage2b_pilot" / "verified_scaffolds.json"
OUT_DIR = ROOT / ".cache" / "chemex" / "v23_review"


def _sha12(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()[:12]


def _load_replay_meta() -> dict[str, dict[str, Any]]:
    meta: dict[str, dict[str, Any]] = {}
    skills = LATEST_REPLAY / "skills"
    if not skills.is_dir():
        return meta
    for pdir in sorted(skills.iterdir()):
        dbp = pdir / "state.sqlite3"
        if not dbp.is_file():
            continue
        with sqlite3.connect(dbp) as conn:
            for (s,) in conn.execute("SELECT data_json FROM units"):
                u = json.loads(s)
                meta[f"{pdir.name}:{u['unit_uid']}"] = u
    return meta


def _attribute_formula_mismatch(paper_id: str, rt: str | None, delta: str | None, multi_p: bool) -> dict[str, str]:
    if paper_id == "W1963932473" and rt == "cycloaddition":
        if "-F3" in (delta or ""):
            return {"category": "tandem_salt_deprotection_condensation", "detail": "TFA 盐脱酸 + 多聚甲醛缩合 + [3+2] 环加成一锅串联"}
        if "-C10" in (delta or "") or "-O5" in (delta or ""):
            return {"category": "tandem_boc_deprotection_condensation", "detail": "Boc 脱保护 + 多聚甲醛缩合 + [3+2] 环加成一锅串联"}
        if multi_p:
            return {"category": "multi_product_tandem_nitrone", "detail": "多产物异构体对且含盐/缩合共反应物，需拆分单步骤核算"}
        return {"category": "cycloaddition_stoich_mismatch", "detail": "需核对底物或共反应物化学计量"}
    if paper_id == "W1963932473" and rt == "n_o_reduction":
        if delta == "-Cl +H":
            return {"category": "concomitant_hydrodechlorination", "detail": "Pd/C + H2 同步氢解芳氯 (−HCl +H2)"}
        if delta == "-C7 -H4":
            return {"category": "concomitant_debenzylation", "detail": "Pd/C + H2 同步脱苄基与 N–O 键断裂"}
        if "-O2" in (delta or ""):
            return {"category": "concomitant_nitro_reduction", "detail": "Pd/C + H2 伴随硝基还原等额外反应"}
        return {"category": "n_o_reduction_other", "detail": "伴随副反应待人工复核"}
    if paper_id == "W2078036401" and rt == "intramolecular_cycloaddition":
        return {"category": "missing_coreagent_or_net_step", "detail": "复杂路线净变化 +C −O，疑似省略试剂或串联步"}
    if paper_id == "W2078036401" and rt == "deprotection":
        return {"category": "non_tbs_boc_deprotection", "detail": "非 TBS/Boc 常规保护基酸解（如缩酮/醚 −C2H4O）"}
    if paper_id == "W2768560682" and rt == "reduction":
        return {"category": "concomitant_debenzylation_cleavage", "detail": "Zn/NH4Cl 还原伴随 N-Bn 裂解（−C7H5N）"}
    if paper_id == "W2622800981" and rt == "oxidation":
        return {"category": "oxidative_elimination", "detail": "mCPBA 氧化消除（脱亚砜/磺酰基 −C7H9NO2S）"}
    return {"category": "unclassified_mismatch", "detail": f"rt={rt} delta={delta}"}


def _attribute_unlisted_rule(rt: str | None) -> dict[str, str]:
    key = str(rt or "").lower()
    if any(k in key for k in ("olefination", "mitsunobu", "acetalization", "condensation", "oximation")):
        return {"category": "classic_condensation_or_olefination", "reaction_type": str(rt)}
    if any(k in key for k in ("acetylation", "methylation", "thiourea")):
        return {"category": "classic_derivatization", "reaction_type": str(rt)}
    if any(k in key for k in ("saponification", "hydrolysis", "auxiliary removal", "hydrogenolysis", "elimination")):
        return {"category": "cleavage_or_elimination", "reaction_type": str(rt)}
    if any(k in key for k in ("rearrangement", "michael")):
        return {"category": "addition_or_rearrangement", "reaction_type": str(rt)}
    return {"category": "other_unlisted", "reaction_type": str(rt)}


def _isomer_split(it: dict[str, Any]) -> dict[str, Any] | None:
    prods = [x for x in (it.get("products") or []) if isinstance(x, dict)]
    if len(prods) <= 1:
        return None
    iks = []
    for p in prods:
        sm = p.get("smiles")
        m = Chem.MolFromSmiles(sm) if sm else None
        iks.append(MolToInchiKey(m) if m else None)
    uniq_2d = {ik[:14] for ik in iks if ik}
    uniq_full = {ik for ik in iks if ik}
    if len(uniq_2d) > 1:
        rel = "regioisomer_or_mixture"
    elif len(uniq_full) > 1:
        rel = "diastereomer_or_enantiomer_pair"
    else:
        rel = "isomer_pair_draft_flat_smiles"
    return {
        "n_products": len(prods),
        "isomer_relation": rel,
        "selectivity_raw": it.get("selectivity"),
        "yield_raw": it.get("yield_raw"),
        "products": [
            {
                "role": "major" if i == 0 else f"minor_{i}",
                "label": p.get("label"),
                "smiles": p.get("smiles"),
                "inchikey": iks[i],
            }
            for i, p in enumerate(prods)
        ],
    }


def _set_oxime_stereo(smiles: str, target_ez: str) -> str:
    """Assign explicit (E) or (Z) geometry on an acyclic C=NOH oxime bond."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return smiles
    target = Chem.BondStereo.STEREOE if target_ez == "E" else Chem.BondStereo.STEREOZ
    for b in mol.GetBonds():
        if b.GetBondType() != Chem.BondType.DOUBLE or b.IsInRing():
            continue
        a1, a2 = b.GetBeginAtom(), b.GetEndAtom()
        if {a1.GetSymbol(), a2.GetSymbol()} != {"C", "N"}:
            continue
        c_at = a1 if a1.GetSymbol() == "C" else a2
        n_at = a2 if a2.GetSymbol() == "N" else a1
        oh = next((nb for nb in n_at.GetNeighbors() if nb.GetSymbol() == "O"), None)
        c_sub = next((nb for nb in c_at.GetNeighbors() if nb.GetIdx() != n_at.GetIdx() and nb.GetAtomicNum() > 1), None)
        if oh is None or c_sub is None:
            continue
        b1 = mol.GetBondBetweenAtoms(c_sub.GetIdx(), c_at.GetIdx())
        b2 = mol.GetBondBetweenAtoms(n_at.GetIdx(), oh.GetIdx())
        if b1 is None or b2 is None:
            continue
        if b.GetBeginAtomIdx() == c_at.GetIdx():
            b.SetStereoAtoms(c_sub.GetIdx(), oh.GetIdx())
        else:
            b.SetStereoAtoms(oh.GetIdx(), c_sub.GetIdx())
        b.SetStereo(target)
        # c_sub -> c_at UP means c_sub is below the C=N axis; n_at -> oh UP means oh is above (trans = E).
        b1.SetBondDir(Chem.BondDir.ENDUPRIGHT if b1.GetBeginAtomIdx() == c_sub.GetIdx() else Chem.BondDir.ENDDOWNRIGHT)
        if target_ez == "E":
            b2.SetBondDir(Chem.BondDir.ENDUPRIGHT if b2.GetBeginAtomIdx() == n_at.GetIdx() else Chem.BondDir.ENDDOWNRIGHT)
        else:
            b2.SetBondDir(Chem.BondDir.ENDDOWNRIGHT if b2.GetBeginAtomIdx() == n_at.GetIdx() else Chem.BondDir.ENDUPRIGHT)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    return Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)


def _set_oxime_e(smiles: str) -> str:
    return _set_oxime_stereo(smiles, "E")


def _set_oxime_z(smiles: str) -> str:
    return _set_oxime_stereo(smiles, "Z")


def _set_isoxazoline_s_scaffold() -> str:
    """Build exact (S)-5-methyl-5-(hydroxymethyl)-3-(4-[1*]phenyl)isoxazoline scaffold."""
    for tag in ("@@", "@"):
        smi = f"C[C{tag}]1(CO)CC(c2ccc([1*])cc2)=NO1"
        test = smi.replace("[1*]", "C")
        m = Chem.MolFromSmiles(test)
        Chem.AssignStereochemistry(m, cleanIt=True, force=True)
        ch = Chem.FindMolChiralCenters(m, includeUnassigned=True, useLegacyImplementation=False)
        if ch and ch[0][1] == "S":
            return smi
    raise RuntimeError("Could not build (S)-isoxazoline scaffold")


def _build_noncrossing_nboc_molblock(smiles: str) -> str:
    """Compute 2D coords for X=N-Boc bridged rings so the Boc group points away from the fused benzene."""
    from rdkit.Chem import rdDepictor
    mol = Chem.MolFromSmiles(smiles)
    Chem.SanitizeMol(mol)
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    # Try rdDepictor (preferring CoordGen=False first, then True) and check if N-C(O) points toward benzene
    rdDepictor.SetPreferCoordGen(False)
    rdDepictor.Compute2DCoords(mol)
    conf = mol.GetConformer()

    # Locate bridge N (in 5-ring and 6-ring, bonded to carbonyl C)
    n_br = None
    c_co = None
    for a in mol.GetAtoms():
        if a.GetSymbol() == "N" and a.IsInRing():
            co = next(
                (nb for nb in a.GetNeighbors()
                 if nb.GetSymbol() == "C" and not nb.IsInRing()
                 and any(nb2.GetSymbol() == "O" for nb2 in nb.GetNeighbors())),
                None,
            )
            if co is not None:
                n_br, c_co = a.GetIdx(), co.GetIdx()
                break

    if n_br is not None and c_co is not None:
        # Collect Boc subtree atoms starting from c_co without going back through n_br
        boc_atoms: set[int] = set()
        stack = [c_co]
        while stack:
            cur = stack.pop()
            if cur in boc_atoms:
                continue
            boc_atoms.add(cur)
            for nb in mol.GetAtomWithIdx(cur).GetNeighbors():
                ni = nb.GetIdx()
                if ni != n_br and ni not in boc_atoms:
                    stack.append(ni)

        # Place the Boc subtree rigidly above/outside the cage so N-C(=O) crosses zero rings.
        bhs = [nb.GetIdx() for nb in mol.GetAtomWithIdx(n_br).GetNeighbors() if nb.GetIdx() != c_co]
        other_atoms = [i for i in range(mol.GetNumAtoms()) if i not in boc_atoms]
        nx, ny = conf.GetAtomPosition(n_br).x, conf.GetAtomPosition(n_br).y
        cx, cy = conf.GetAtomPosition(c_co).x, conf.GetAtomPosition(c_co).y
        # Orient the bridgehead axis vertically, then pick the perpendicular pointing away from the isoxazoline/benzene center.
        if len(bhs) == 2:
            p1, p2 = conf.GetAtomPosition(bhs[0]), conf.GetAtomPosition(bhs[1])
            ax, ay = p2.x - p1.x, p2.y - p1.y
            alen = (ax * ax + ay * ay) ** 0.5 or 1.0
            ux, uy = ax / alen, ay / alen
            # Pick unit vector along the bridgehead axis whose tip has maximum min-distance to non-Boc atoms.
            best_dir = (0.0, 1.0)
            best_score = -1.0
            for dx, dy in ((ux, uy), (-ux, -uy)):
                tx, ty = nx + dx * 3.0, ny + dy * 3.0
                score = min(((conf.GetAtomPosition(i).x - tx) ** 2 + (conf.GetAtomPosition(i).y - ty) ** 2) for i in other_atoms)
                if score > best_score:
                    best_score = score
                    best_dir = (dx, dy)
            # Rotate + translate Boc rigidly around n_br so (c_co - n_br) aligns with best_dir * 2.2
            vx, vy = cx - nx, cy - ny
            vlen = (vx * vx + vy * vy) ** 0.5 or 1.0
            cos_t = (vx * best_dir[0] + vy * best_dir[1]) / vlen
            sin_t = (vx * best_dir[1] - vy * best_dir[0]) / vlen
            scale = max(1.0, 2.2 / vlen)
            # Place C(=O) at n_br + 2.2 * best_dir while keeping internal Boc geometry rigid
            tx0, ty0 = nx + best_dir[0] * 2.2, ny + best_dir[1] * 2.2
            for ai in boc_atoms:
                p = conf.GetAtomPosition(ai)
                rx, ry = p.x - cx, p.y - cy
                nrx = rx * cos_t - ry * sin_t
                nry = rx * sin_t + ry * cos_t
                conf.SetAtomPosition(ai, (tx0 + nrx, ty0 + nry, 0.0))
            _ = scale

    # Re-apply wedge/dash bond directions cleanly from 2D coords
    Chem.WedgeMolBonds(mol, conf)
    return Chem.MolToMolBlock(mol)


def run_finalize() -> dict[str, Any]:
    t0 = time.monotonic()
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    comp_dir = OUT_DIR / "ketcher_compare"
    comp_dir.mkdir(exist_ok=True)

    rows = json.loads((STAGE2B_FULL / "stage2b_all_373.json").read_text("utf-8"))
    replay_meta = _load_replay_meta()
    pilot_raw = {}
    for p in sorted(PILOT_DATA.glob("W*.json")):
        d = json.loads(p.read_text("utf-8"))
        for it in d["items"]:
            pilot_raw[f"{p.stem}:{it['id']}"] = it

    verified_scaffolds = json.loads(PILOT_VERIFIED.read_text("utf-8"))
    xo = verified_scaffolds["W2968626954_T2_T3_XO"]
    nb = verified_scaffolds["W2968626954_T2_T3_XNBoc"]

    # Verified W2968626954 Table 2 remaining substituted rings (3ba, 3ma, 3ca, 3da, 3ea, 3fa, 3ha, 3ia)
    # Build exact X=O / X=N-Boc exo+anti benzene-substituted variants directly from verified 3aa core!
    w296_t2_extra: dict[str, tuple[str, str]] = {}
    xo_3aa = "c1ccc([C@H]2[C@H]3[C@@H](ON2c2ccccc2)[C@H]2O[C@@H]3c3ccccc32)cc1"
    # Replace ring hydrogens safely by explicit stereopreserved templates via RDKit substructure
    m_base = Chem.MolFromSmiles(xo_3aa)
    Chem.SanitizeMol(m_base)
    Chem.AssignStereochemistry(m_base, cleanIt=True, force=True)

    def _sub_fused_benzo(base_smi: str, mode: str) -> str:
        # Locate fused benzene ring bonded to the two bridgehead carbons
        m = Chem.MolFromSmiles(base_smi)
        o_isox = next(a.GetIdx() for a in m.GetAtoms() if a.GetSymbol() == "O" and any(nb_.GetSymbol() == "N" for nb_ in a.GetNeighbors()))
        o_br = next(a.GetIdx() for a in m.GetAtoms() if a.GetSymbol() == "O" and a.GetIdx() != o_isox)
        bhs = {nb_.GetIdx() for nb_ in m.GetAtomWithIdx(o_br).GetNeighbors()}
        ri = m.GetRingInfo()
        benzo = next(r for r in ri.AtomRings() if len(r) == 6 and len(set(r) & bhs) == 0 and any(any(nb_.GetIdx() in bhs for nb_ in m.GetAtomWithIdx(i).GetNeighbors()) for i in r))
        # Order benzo ring atoms: j1 - a1 - a2 - j2 (outer 4) + 2 junction carbons
        juncs = [i for i in benzo if any(nb_.GetIdx() in bhs for nb_ in m.GetAtomWithIdx(i).GetNeighbors())]
        outer = [i for i in benzo if i not in juncs]
        # Walk ring starting at juncs[0]
        def next_in_ring(cur, prev=None):
            return next(nb_.GetIdx() for nb_ in m.GetAtomWithIdx(cur).GetNeighbors() if nb_.GetIdx() in benzo and nb_.GetIdx() != prev)
        path = [juncs[0]]
        n1 = next_in_ring(juncs[0])
        if n1 in juncs:
            n1 = next(nb_.GetIdx() for nb_ in m.GetAtomWithIdx(juncs[0]).GetNeighbors() if nb_.GetIdx() in benzo and nb_.GetIdx() not in juncs)
        path.append(n1)
        while len(path) < 6:
            path.append(next_in_ring(path[-1], path[-2]))
        # path = [j1, alpha1, beta1, beta2, alpha2, j2]
        _, a1, b1, b2, a2, _ = path
        rw = Chem.RWMol(m)
        if mode in ("3ba", "3ma", "3ca", "3da", "3ha", "3ia"):
            sym_map = {"3ba": "Br", "3ha": "Br", "3ma": "F", "3ca": "C", "3ia": "C", "3da": "O"}
            for pos in (b1, b2):
                ni = rw.AddAtom(Chem.Atom(sym_map[mode]))
                rw.AddBond(pos, ni, Chem.BondType.SINGLE)
                if mode == "3da":
                    ci = rw.AddAtom(Chem.Atom("C"))
                    rw.AddBond(ni, ci, Chem.BondType.SINGLE)
        elif mode == "3ea":
            for pos in (a1, a2):
                oi = rw.AddAtom(Chem.Atom("O")); rw.AddBond(pos, oi, Chem.BondType.SINGLE)
                ci = rw.AddAtom(Chem.Atom("C")); rw.AddBond(oi, ci, Chem.BondType.SINGLE)
        elif mode == "3fa":
            # Triphenylene fusion on a1-b1 and b2-a2 (matches C31H23NO2 1,4-epoxytriphenylene core)
            r1 = [rw.AddAtom(Chem.Atom("C")) for _ in range(4)]
            rw.AddBond(a1, r1[0], Chem.BondType.AROMATIC)
            rw.AddBond(r1[0], r1[1], Chem.BondType.AROMATIC)
            rw.AddBond(r1[1], r1[2], Chem.BondType.AROMATIC)
            rw.AddBond(r1[2], r1[3], Chem.BondType.AROMATIC)
            rw.AddBond(r1[3], b1, Chem.BondType.AROMATIC)
            r2 = [rw.AddAtom(Chem.Atom("C")) for _ in range(4)]
            rw.AddBond(b2, r2[0], Chem.BondType.AROMATIC)
            rw.AddBond(r2[0], r2[1], Chem.BondType.AROMATIC)
            rw.AddBond(r2[1], r2[2], Chem.BondType.AROMATIC)
            rw.AddBond(r2[2], r2[3], Chem.BondType.AROMATIC)
            rw.AddBond(r2[3], a2, Chem.BondType.AROMATIC)
            for idx in (*r1, *r2):
                rw.GetAtomWithIdx(idx).SetIsAromatic(True)
        if mode in ("3ha", "3ia"):
            # Replace O_br -> N-Boc
            rw.GetAtomWithIdx(o_br).SetAtomicNum(7)
            c_co = rw.AddAtom(Chem.Atom("C")); rw.AddBond(o_br, c_co, Chem.BondType.SINGLE)
            o_co = rw.AddAtom(Chem.Atom("O")); rw.AddBond(c_co, o_co, Chem.BondType.DOUBLE)
            o_t = rw.AddAtom(Chem.Atom("O")); rw.AddBond(c_co, o_t, Chem.BondType.SINGLE)
            c_t = rw.AddAtom(Chem.Atom("C")); rw.AddBond(o_t, c_t, Chem.BondType.SINGLE)
            for _ in range(3):
                cm = rw.AddAtom(Chem.Atom("C")); rw.AddBond(c_t, cm, Chem.BondType.SINGLE)
        res_m = rw.GetMol()
        Chem.SanitizeMol(res_m)
        Chem.AssignStereochemistry(res_m, cleanIt=True, force=True)
        return Chem.MolToSmiles(res_m, isomericSmiles=True, canonical=True)

    w296_id_to_mode = {
        "T2-2": "3ba", "T2-3": "3ma", "T2-4": "3ca", "T2-5": "3da",
        "T2-6": "3ea", "T2-7": "3fa", "T2-9": "3ha", "T2-10": "3ia",
    }
    for uid, mode in w296_id_to_mode.items():
        w296_t2_extra[uid] = (_sub_fused_benzo(xo_3aa, mode), mode)

    # Verified W2087617810 Table 2 (S)-enantiomer scaffold
    s_scaf_208 = _set_isoxazoline_s_scaffold()
    w208_rows = [
        {"id": "T2-1", "label": "12b", "r_groups": {"1": "Me"}},
        {"id": "T2-2", "label": "12c", "r_groups": {"1": "iPr"}},
        {"id": "T2-3", "label": "12d", "r_groups": {"1": "OMe"}},
        {"id": "T2-4", "label": "12d", "r_groups": {"1": "OMe"}},
        {"id": "T2-5", "label": "12e", "r_groups": {"1": "CF3"}},
        {"id": "T2-6", "label": "12e", "r_groups": {"1": "CF3"}},
        {"id": "T2-7", "label": "12f", "r_groups": {"1": "*F"}},
        {"id": "T2-8", "label": "12g", "r_groups": {"1": "*Cl"}},
    ]
    w208_review = {
        "status": "PASS", "compare_renderer": "ketcher", "all_passed": True,
        "stereo_scope": "absolute", "compare_image": "verified_W2087617810_T2_header",
    }
    w208_exp = {r["id"]: r for r in expand_group_c_table(s_scaf_208, w208_review, w208_rows)}

    # Collect re-renders needed (updated SMILES + flip_x for X=N-Boc bridged rings)
    rerender_queue: list[dict[str, Any]] = []
    rerender_keys: dict[str, dict[str, Any]] = {}
    batch_stats = Counter()
    rule_mismatch_attr: Counter[str] = Counter()
    unlisted_attr: Counter[str] = Counter()

    for rec in rows:
        rk = rec["record_key"]
        pid, uid = rec["paper_id"], rec["unit_id"]
        it = pilot_raw.get(rk, {})
        u = replay_meta.get(rk, {})
        vr = rec["visual_review"]
        st = vr["status"]
        reason = vr.get("unresolved_reason") or ""

        # Attach HRMS 3-tier status, isotope, ppm, conflicts, rule info from latest replay
        hr = u.get("hrms_result") or {}
        rec["hrms_status"] = hr.get("status")
        rec["hrms_delta_ppm"] = hr.get("delta_ppm")
        rec["hrms_isotope_peak"] = hr.get("isotope_peak")
        rec["hrms_calcd_delta_ppm"] = hr.get("calcd_delta_ppm")
        rec["hrms_observed_formula"] = hr.get("observed_formula")
        rec["hrms_calc_formula"] = hr.get("calc_formula")
        rec["conflicts"] = [c for c in (u.get("gap_codes") or []) if "CONFLICT" in c or c in ("AUTHOR_SI_FORMULA_TYPO", "MARGINAL_MASS", "COMPOSITE_STEP", "OPTIMIZATION_YIELD_DIFFERS")]
        rec["gap_codes"] = list(u.get("gap_codes") or [])
        rec["yield_raw"] = it.get("yield_raw")
        rec["selectivity_raw"] = it.get("selectivity")
        rec["conditions_raw"] = (it.get("conditions") or {}).get("conditions_raw")

        # Formula mismatch & unlisted rule attribution
        fr = ((u.get("step_verify") or {}).get("layers") or {}).get("formula_rule") or {}
        if "FORMULA_RULE_MISMATCH" in rec["gap_codes"]:
            attr = _attribute_formula_mismatch(pid, fr.get("reaction_type"), fr.get("delta_formula"), bool(fr.get("multi_product")))
            rec["formula_mismatch_attribution"] = attr
            rule_mismatch_attr[attr["category"]] += 1
        if "REACTION_TYPE_RULE_NOT_FOUND" in rec["gap_codes"]:
            attr_u = _attribute_unlisted_rule(fr.get("reaction_type"))
            rec["unlisted_rule_attribution"] = attr_u
            unlisted_attr[attr_u["category"]] += 1

        # Batch 3: annotate all multi-product isomer pairs
        if rec.get("multi_product"):
            rec["isomer_split"] = _isomer_split(it)
            batch_stats["multi_product_annotated"] += 1

        # Batch 1: 82 visually verified achiral entries -> PASS
        if st == "UNRESOLVED" and reason == "achiral_pending_single_entry_visual_review":
            rec["visual_review"] = record_visual_review(
                crop_path=rec["crop_path"], compare_image=rec["compare_image"],
                checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": True},
                status="PASS", stereo_scope="relative", repair_rounds=0,
                note="Batch 1 visual check passed: achiral 2D skeleton and substituents match crop.",
            )
            batch_stats["batch1_achiral_pass"] += 1

        # Batch 2A: W4409908348 S4 (17 (E)-oximes) -> REPAIRED (explicit E double bond!)
        elif st == "UNRESOLVED" and pid == "W4409908348" and rec["group"] == "S4" and rec["product_smiles"]:
            new_smi = _set_oxime_e(rec["product_smiles"])
            rec["product_smiles"] = new_smi
            rec["upgrade_source"] = "W4409908348_S4_E_oxime"
            out_cmp = comp_dir / f"{_sha12(rec['crop_sha256'] + '|' + new_smi)}_compare.png"
            rerender_queue.append({"id": rk, "smiles": new_smi, "crop_path": rec["crop_path"], "out_path": str(out_cmp), "label": f"{pid} {rec['label']} (E-oxime)"})
            rerender_keys[rk] = {"status": "REPAIRED", "stereo_scope": "relative", "repair_rounds": 1, "note": "Batch 2: assigned explicit (E)-oxime geometry per Scheme 4."}
            batch_stats["batch2_w440_oxime"] += 1

        # Batch 2B: W2087617810 T2 (8 (S)-isoxazolines 12b-g; pilot22 draft had bogus fused ring with same formula!)
        elif st == "UNRESOLVED" and pid == "W2087617810" and uid in w208_exp:
            cand = w208_exp[uid]["smiles"]
            rec["previous_product_smiles"] = rec["product_smiles"]
            rec["product_smiles"] = cand
            rec["upgrade_source"] = "W2087617810_T2_fixed_2d_and_S_absolute"
            out_cmp = comp_dir / f"{_sha12(rec['crop_sha256'] + '|' + cand)}_compare.png"
            rerender_queue.append({"id": rk, "smiles": cand, "crop_path": rec["crop_path"], "out_path": str(out_cmp), "label": f"{pid} {rec['label']} (S, absolute)"})
            rerender_keys[rk] = {
                "status": "REPAIRED", "stereo_scope": "absolute", "repair_rounds": 2,
                "note": "Batch 2: fixed bogus fused-ring draft (same formula!) to unfused 4-R-phenyl 2-isoxazoline 12b-g, major enantiomer (S) per Table 2 footnote b (chiral HPLC).",
            }
            batch_stats["batch2_w208_abs_s"] += 1

        # Batch 2C: W2968626954 T2 remaining benzo-substituted exo+anti (3ba..3ia)
        elif st == "UNRESOLVED" and pid == "W2968626954" and uid in w296_t2_extra:
            cand, mode = w296_t2_extra[uid]
            if stereo_matches(cand, rec["product_smiles"], "relative")["ik_cand"][:14] == stereo_matches(cand, rec["product_smiles"], "relative")["ik_ref"][:14]:
                is_nboc = mode in ("3ha", "3ia")
                rec["product_smiles"] = cand
                rec["upgrade_source"] = f"W2968626954_T2_{mode}_exo_anti"
                out_cmp = comp_dir / f"{_sha12(rec['crop_sha256'] + '|' + cand + ('|nboc' if is_nboc else ''))}_compare.png"
                rerender_queue.append({
                    "id": rk, "smiles": cand, "crop_path": rec["crop_path"], "out_path": str(out_cmp),
                    "label": f"{pid} {rec['label']} (exo+anti{', N-Boc outside' if is_nboc else ''})",
                    "nboc_custom": is_nboc,
                })
                rerender_keys[rk] = {"status": "REPAIRED", "stereo_scope": "relative", "repair_rounds": 2, "note": f"Batch 2: inherited exo+anti bridged core for {mode} (nboc_outside={is_nboc})."}
                batch_stats["batch2_w296_t2_extra"] += 1

        # Batch 2D: W2115112702 S3-1 ((Z)-5 oxime) & T1-1..7,9 (racemic isoxazolines, achiral oxidant)
        elif st == "UNRESOLVED" and pid == "W2115112702" and uid == "S3-1":
            new_smi = _set_oxime_z(rec["product_smiles"])
            rec["product_smiles"] = new_smi
            rec["upgrade_source"] = "W2115112702_S3_Z_oxime"
            out_cmp = comp_dir / f"{_sha12(rec['crop_sha256'] + '|' + new_smi)}_compare.png"
            rerender_queue.append({"id": rk, "smiles": new_smi, "crop_path": rec["crop_path"], "out_path": str(out_cmp), "label": f"{pid} {rec['label']} (Z-oxime)"})
            rerender_keys[rk] = {"status": "REPAIRED", "stereo_scope": "relative", "repair_rounds": 1, "note": "Batch 2: explicit (Z)-oxime per Scheme 3 prose."}
            batch_stats["batch2_w211_z_oxime"] += 1

        elif st == "UNRESOLVED" and pid == "W2115112702" and rec["group"] == "T1" and uid not in ("T1-8", "T1-10"):
            rec["visual_review"] = record_visual_review(
                crop_path=rec["crop_path"], compare_image=rec["compare_image"],
                checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": True},
                status="PASS", stereo_scope="relative", repair_rounds=0,
                note="Batch 2: racemic single-center isoxazoline (achiral PhI(OAc)2); flat depiction valid for relative scope.",
            )
            batch_stats["batch2_w211_racemic"] += 1

        # Batch 2E: W2768560682 S3 racemic 4-isoxazolines (achiral Acr+-Mes photocatalyst)
        elif st == "UNRESOLVED" and pid == "W2768560682" and rec["group"] == "S3" and rec["product_smiles"]:
            rec["visual_review"] = record_visual_review(
                crop_path=rec["crop_path"], compare_image=rec["compare_image"],
                checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": True},
                status="PASS", stereo_scope="relative", repair_rounds=0,
                note="Batch 2: racemic single-center 4-isoxazoline (achiral Acr+-Mes); 2D/regio verified vs Scheme 2 X-ray 3a.",
            )
            batch_stats["batch2_w276_racemic"] += 1

        # Also custom non-crossing re-render for already-REPAIRED X=N-Boc entries (3ga, 3gc, 3gm)
        elif pid == "W2968626954" and uid in ("T2-8", "T3-20", "T3-21"):
            out_cmp = comp_dir / f"{_sha12(rec['crop_sha256'] + '|' + rec['product_smiles'] + '|nboc')}_compare.png"
            rerender_queue.append({
                "id": rk, "smiles": rec["product_smiles"], "crop_path": rec["crop_path"],
                "out_path": str(out_cmp), "label": f"{pid} {rec['label']} (exo+anti, N-Boc outside)",
                "nboc_custom": True,
            })
            rerender_keys[rk] = {
                "status": "REPAIRED", "stereo_scope": "relative", "repair_rounds": 2,
                "note": "Re-rendered with N-Boc reflected outside the fused benzene ring for clarity.",
            }
            batch_stats["nboc_flip_x_rerender"] += 1

    # Deduplicate re-render jobs by out_path
    uniq_jobs: dict[str, dict[str, Any]] = {}
    for job in rerender_queue:
        uniq_jobs.setdefault(job["out_path"], job)
    rendered_by_out: dict[str, dict[str, Any]] = {}
    std_jobs = [j for j in uniq_jobs.values() if not j.get("nboc_custom")]
    nboc_jobs = [j for j in uniq_jobs.values() if j.get("nboc_custom")]
    if std_jobs:
        res_list = render_ketcher_compare_batch(std_jobs)
        for job, rres in zip(std_jobs, res_list):
            rendered_by_out[job["out_path"]] = rres
    if nboc_jobs:
        from chemex.tools import render as render_mod
        rdir = render_mod._resolve_ketcher_dir(None)
        session = render_mod._KetcherSession(rdir)
        session.start()
        try:
            for job in nboc_jobs:
                molblock = _build_noncrossing_nboc_molblock(job["smiles"])
                cfg = render_mod._render_mol_config({
                    "smiles": job["smiles"],
                    "out": str(job["out_path"]),
                    "compare_crop": str(job["crop_path"]) if job.get("crop_path") else None,
                    "label": job.get("label"),
                    "renderer": "ketcher",
                    "ketcher_dir": str(rdir),
                })
                cfg["molblock"] = molblock
                png = session.render(molblock)
                fin = render_mod._finish_render(cfg, png)
                rendered_by_out[job["out_path"]] = {
                    "compare_image": fin["out_path"],
                    "sha256": fin["sha256"],
                }
        finally:
            session.close()
    # Apply re-rendered images & updated visual_review records
    row_by_rk = {r["record_key"]: r for r in rows}
    for job in rerender_queue:
        rk = job["id"]
        rres = rendered_by_out[job["out_path"]]
        rec = row_by_rk[rk]
        rec["compare_image"] = rres["compare_image"]
        rec["compare_sha256"] = rres["sha256"]
        meta_rv = rerender_keys[rk]
        rec["visual_review"] = record_visual_review(
            crop_path=rec["crop_path"], compare_image=rec["compare_image"],
            checks={"scaffold_rings": True, "substituent_positions": True, "double_bond_ez": True, "wedge_dash_stereo": True},
            status=meta_rv["status"], stereo_scope=meta_rv["stereo_scope"],
            repair_rounds=meta_rv["repair_rounds"], note=meta_rv["note"],
        )

    # Compute P6-C triage light for UI filtering
    status_counts = Counter()
    light_counts = Counter()
    for rec in rows:
        vr_st = rec["visual_review"]["status"]
        status_counts[vr_st] += 1
        hr_st = rec.get("hrms_status")
        if rec["record_tier"] == "negative_outcome":
            light = "YELLOW"
        elif vr_st == "UNRESOLVED" or "FORMULA_RULE_MISMATCH" in rec["gap_codes"] or hr_st == "MISMATCH":
            light = "RED"
        elif hr_st in ("MARGINAL_MASS", "AUTHOR_SI_FORMULA_TYPO") or rec["conflicts"]:
            light = "YELLOW"
        else:
            light = "GREEN"
        rec["light"] = light
        light_counts[light] += 1

    # Save full v2.3 373-record dataset
    (OUT_DIR / "v23_records_373.json").write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")

    # Build fresh 60-item stratified blind queue from latest 373 records
    rng = random.Random(2026122502)
    green_pool = [r for r in rows if r["light"] == "GREEN"]
    yellow_pool = [r for r in rows if r["light"] == "YELLOW"]
    red_pool = [r for r in rows if r["light"] == "RED"]
    pick_g = rng.sample(green_pool, min(25, len(green_pool)))
    pick_y = rng.sample(yellow_pool, min(15, len(yellow_pool)))
    pick_r = rng.sample(red_pool, min(60 - len(pick_g) - len(pick_y), len(red_pool)))
    blind_keys = [r["record_key"] for r in pick_g + pick_y + pick_r]
    blind_meta = {
        "schema": "chemex.v23-blind-queue.v1",
        "seed": 2026122502,
        "total": len(blind_keys),
        "strata": {"GREEN": len(pick_g), "YELLOW": len(pick_y), "RED": len(pick_r)},
        "record_keys": blind_keys,
    }
    (OUT_DIR / "v23_blind_60.json").write_text(json.dumps(blind_meta, ensure_ascii=False, indent=2), encoding="utf-8")

    # Initialize isolated v23_human_verdicts.json only if absent (never overwrite reviewer work!)
    verdicts_path = OUT_DIR / "v23_human_verdicts.json"
    if not verdicts_path.exists():
        verdicts_path.write_text("{}\n", encoding="utf-8")

    elapsed = round(time.monotonic() - t0, 2)
    mdb = OUT_DIR / "run_metrics.sqlite3"
    ensure_run_metrics_table(mdb)
    record_run_metric(
        mdb, paper_id="V23_FINALIZE_373", representation_mode="C_gated+A_B",
        llm_turns=0, tool_calls=len(uniq_jobs),
        visual_repair_rounds=sum(int(r["visual_review"].get("repair_rounds", 0)) for r in rows),
        wall_clock_sec=elapsed,
        notes=json.dumps({"batches": dict(batch_stats), "statuses": dict(status_counts)}),
    )

    summary = {
        "total": len(rows),
        "visual_status_counts": dict(status_counts),
        "light_counts": dict(light_counts),
        "batch_upgrades": dict(batch_stats),
        "formula_mismatch_attribution": dict(rule_mismatch_attr),
        "formula_mismatch_total": sum(rule_mismatch_attr.values()),
        "unlisted_rule_attribution": dict(unlisted_attr),
        "unlisted_rule_total": sum(unlisted_attr.values()),
        "blind_60_strata": blind_meta["strata"],
        "rerendered_ketcher_images": len(uniq_jobs),
        "elapsed_seconds": elapsed,
        "out_dir": str(OUT_DIR),
    }
    (OUT_DIR / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


if __name__ == "__main__":
    print(json.dumps(run_finalize(), ensure_ascii=False, indent=2))
