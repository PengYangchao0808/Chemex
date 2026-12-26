"""Per-paper compound registry, Main+SI reference graph, and stereo-safe propagation.

Pure and strictly isolated: reads ``v23_records_373.json``, ``v23_human_verdicts.json``,
and ``docs/reports/chemex_pilot22/*.json``; caches per-paper graphs under
``<v23_dir>/compound_registry/<paper_id>.json``.  Never touches ``chemex.sqlite3``.
"""
from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

from rdkit import Chem

from chemex import paths
from chemex.workbench import v23_review as v23

_PILOT_DIR = paths.ROOT / "docs" / "reports" / "chemex_pilot22"
_P6C_STATE_DIR = paths.ROOT / "data" / "reactions" / "p6c_state"

_TIER_RANK = {
    "human_confirmed": 5,
    "verified_hrms": 4,
    "stereo_pass2": 3,
    "draft_full_stereo": 2,
    "draft_flat": 1,
}

# Match trailing salt / hydrate / solvate suffixes (NOT stereochemical prefixes).
_SALT_SUFFIX_RE = re.compile(
    r"(?:[\s·•.]*(?:HCl|HBr|HI|TFA|AcOH|HOAc|TfOH|MsOH|TsOH|H2O|MeOH|EtOH|2HCl|2TFA|1/2H2O|"
    r"hydrochloride|hydrobromide|trifluoroacetate|acetate|tosylate|mesylate|hydrate))+\s*$",
    re.I,
)
_STEREO_PREFIX_RE = re.compile(
    r"^(?:(?:\(\+\)|\(\-\)|\(±\)|\(\+/-\)|ent|rac|cis|trans|exo|endo|syn|anti|alpha|beta|α|β)[\-\s]*)+",
    re.I,
)
_RATIO_PAIR_RE = re.compile(r"([<>≤≥]?)\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)")

# In-process cache: (cache_key) -> (signature_tuple, registry_dict)
_REGISTRY_MEM: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}
_PILOT_MEM: dict[str, tuple[float, dict[str, dict[str, Any]]]] = {}
_MOL_INFO_MEM: dict[str, dict[str, Any] | None] = {}
_SI_REF_MEM: dict[str, tuple[int, dict[str, list[dict[str, Any]]]]] = {}


def _load_pilot_items(paper_id: str) -> dict[str, dict[str, Any]]:
    p = _PILOT_DIR / f"{paper_id}.json"
    if not p.is_file():
        return {}
    mt = p.stat().st_mtime
    hit = _PILOT_MEM.get(paper_id)
    if hit and hit[0] == mt:
        return hit[1]
    raw = json.loads(p.read_text(encoding="utf-8"))
    by_id = {str(it.get("id") or ""): it for it in (raw.get("items") or []) if isinstance(it, dict)}
    _PILOT_MEM[paper_id] = (mt, by_id)
    return by_id


def normalize_compound_label(raw: Any) -> tuple[str, str]:
    """Return ``(norm_base_label, salt_form)``.

    Strips salt/hydrate suffixes (e.g. ``18b.HCl`` -> ``("18b", "HCl")``) while
    STRICTLY preserving stereochemical prefixes (``cis-``, ``trans-``, ``exo-``,
    ``endo-``, ``(+)-``, ``(-)-``, ``ent-``, ``rac-``) so diastereomers never collide.
    """
    text = str(raw or "").strip()
    if not text:
        return "", ""
    # Strip leading entry prefix like "T3-3 → 18b" or "S5-1 -> 4"
    if "→" in text:
        text = text.split("→")[-1].strip()
    elif "->" in text:
        text = text.split("->")[-1].strip()
    # Strip trailing parenthetical annotations like "(major)" / "(isolated)" / "(3:1)"
    text = re.sub(r"\s*\([^)]*\)\s*$", "", text).strip()
    # If dual-product label like "18a / 19a", leave empty here (handled via isomer_split)
    if " / " in text:
        return "", ""
    salt_parts: list[str] = []
    m_salt = _SALT_SUFFIX_RE.search(text)
    if m_salt:
        raw_salt = m_salt.group(0).strip(" ·•.")
        if raw_salt:
            salt_parts.append(raw_salt)
        text = text[:m_salt.start()].strip(" ·•.")
    # Collapse internal whitespace and normalize unicode dashes
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = re.sub(r"\s+", " ", text).strip()
    # Ignore generic / non-compound tokens
    if not text or text.lower() in {
        "nr", "nd", "n.r.", "n.d.", "none", "product", "products", "aldehyde",
        "ketone", "alkene", "alkyne", "nitrone", "rcho", "substrate",
    }:
        return "", ".".join(salt_parts)
    # Ignore plain table entry keys (e.g. "T2-1", "S3-1") when used without compound name
    if re.fullmatch(r"[TS]\d+-\d+[a-z]?", text, re.I) or re.fullmatch(r"route-\d+", text, re.I):
        return "", ".".join(salt_parts)
    return text.lower(), ".".join(salt_parts)


def extract_stereo_prefix(norm_label: str) -> str:
    """Extract normalized stereochemical prefix (e.g. ``cis``, ``trans``, ``exo``)."""
    m = _STEREO_PREFIX_RE.match(str(norm_label or "").strip())
    if not m:
        return ""
    return re.sub(r"[\-\s]+", "-", m.group(0).strip("- ").lower())


def _split_parent_and_counterions(smiles: str) -> tuple[str, list[str]]:
    """Return ``(largest_parent_fragment_smiles, other_counterion_fragments)``."""
    parts = [p.strip() for p in str(smiles or "").split(".") if p.strip()]
    if len(parts) <= 1:
        return (parts[0] if parts else ""), []
    best_i = 0
    best_n = -1
    for i, part in enumerate(parts):
        m = Chem.MolFromSmiles(part)
        n = m.GetNumHeavyAtoms() if m is not None else -1
        if n > best_n:
            best_n = n
            best_i = i
    counterions = [p for i, p in enumerate(parts) if i != best_i]
    return parts[best_i], counterions


def analyze_smiles(smiles: str) -> dict[str, Any] | None:
    """Compute cached RDKit parent InChIKey-14, full InChIKey, and stereo stats."""
    raw = str(smiles or "").strip()
    if not raw:
        return None
    if raw in _MOL_INFO_MEM:
        return _MOL_INFO_MEM[raw]
    parent_raw, counterions = _split_parent_and_counterions(raw)
    if not parent_raw:
        _MOL_INFO_MEM[raw] = None
        return None
    mol = Chem.MolFromSmiles(parent_raw)
    if mol is None:
        _MOL_INFO_MEM[raw] = None
        return None
    try:
        Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
        can_smi = Chem.MolToSmiles(mol, isomericSmiles=True, canonical=True)
        full_ik = Chem.MolToInchiKey(mol)
        ik14 = full_ik[:14]
        chiral = Chem.FindMolChiralCenters(mol, includeUnassigned=True)
        assigned_chiral = sum(1 for _, lbl in chiral if lbl in ("R", "S"))
        db_pot = 0
        db_asgn = 0
        for b in mol.GetBonds():
            if b.GetBondType() != Chem.BondType.DOUBLE:
                continue
            st = b.GetStereo()
            if st in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ):
                db_pot += 1
                db_asgn += 1
            elif st in (Chem.BondStereo.STEREOANY,):
                db_pot += 1
        info = {
            "parent_smiles": can_smi,
            "counterions": counterions,
            "ik14": ik14,
            "full_ik": full_ik,
            "assigned_centers": assigned_chiral,
            "total_centers": len(chiral),
            "assigned_db": db_asgn,
            "total_db": db_pot,
            "is_flat": (len(chiral) > 0 and assigned_chiral == 0) or (db_pot > 0 and db_asgn == 0),
            "is_full_stereo": assigned_chiral == len(chiral) and db_asgn == db_pot,
            "svg_cache_key": hashlib.sha256(f"{can_smi}|{' .'.join(counterions)}".encode("utf-8")).hexdigest()[:16],
        }
    except Exception:
        info = None
    _MOL_INFO_MEM[raw] = info
    return info


def _stereo_signature(smiles: str) -> tuple[dict[str, str], dict[str, str]]:
    """Map canonical-rank / atom index keys when comparing subset compatibility."""
    mol = Chem.MolFromSmiles(smiles)
    if mol is None:
        return {}, {}
    Chem.AssignStereochemistry(mol, cleanIt=True, force=True)
    ranks = list(Chem.CanonicalRankAtoms(mol, breakTies=False))
    chiral: dict[str, str] = {}
    for idx, lbl in Chem.FindMolChiralCenters(mol, includeUnassigned=True):
        if lbl in ("R", "S"):
            chiral[f"{ranks[idx]}"] = lbl
    db: dict[str, str] = {}
    for b in mol.GetBonds():
        st = b.GetStereo()
        if st in (Chem.BondStereo.STEREOE, Chem.BondStereo.STEREOZ):
            a1, a2 = sorted((ranks[b.GetBeginAtomIdx()], ranks[b.GetEndAtomIdx()]))
            db[f"{a1}-{a2}"] = "E" if st == Chem.BondStereo.STEREOE else "Z"
    return chiral, db


def _is_stereo_superset(high_smi: str, low_smi: str) -> bool:
    """Return True iff ``high_smi`` strictly adds stereo without contradicting ``low_smi``."""
    hi = analyze_smiles(high_smi)
    lo = analyze_smiles(low_smi)
    if not hi or not lo or hi["ik14"] != lo["ik14"]:
        return False
    if hi["assigned_centers"] < lo["assigned_centers"] or hi["assigned_db"] < lo["assigned_db"]:
        return False
    if hi["assigned_centers"] == lo["assigned_centers"] and hi["assigned_db"] == lo["assigned_db"]:
        return False
    if lo["assigned_centers"] == 0 and lo["assigned_db"] == 0:
        return True
    # Conservative non-contradiction check: verify matching atom chiral labels via MCS/rank
    lo_c, lo_d = _stereo_signature(lo["parent_smiles"])
    hi_c, hi_d = _stereo_signature(hi["parent_smiles"])
    for k, v in lo_c.items():
        if k in hi_c and hi_c[k] != v:
            return False
    for k, v in lo_d.items():
        if k in hi_d and hi_d[k] != v:
            return False
    return True


def _reattach_counterions(parent_smiles: str, counterions: list[str]) -> str:
    if not counterions:
        return parent_smiles
    return ".".join([parent_smiles] + counterions)


def _si_refs_for_paper(paper_id: str) -> dict[str, list[dict[str, Any]]]:
    """Scan existing P6-C SI text index (if present) for compound label/HRMS cross-refs."""
    tdir = _P6C_STATE_DIR / paper_id / "texts"
    if not tdir.is_dir():
        return {}
    files = sorted(tdir.glob("*__p*.txt"))
    sig = len(files)
    hit = _SI_REF_MEM.get(paper_id)
    if hit and hit[0] == sig:
        return hit[1]
    out: dict[str, list[dict[str, Any]]] = defaultdict(list)
    heading_re = re.compile(r"\(\s*((?:cis-|trans-)?\d+[a-z]{0,3})\s*\)", re.I)
    for f in files:
        if "__si" not in f.name.lower() and "supp" not in f.name.lower():
            continue
        m_page = re.search(r"__p(\d+)\.txt$", f.name)
        page = int(m_page.group(1)) if m_page else 1
        try:
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        has_hrms = "hrms" in text.lower()
        seen_on_page: set[str] = set()
        for m in heading_re.finditer(text):
            lbl, _ = normalize_compound_label(m.group(1))
            if not lbl or lbl in seen_on_page:
                continue
            seen_on_page.add(lbl)
            out[lbl].append({
                "doc_type": "si",
                "page": page,
                "file": f.name,
                "has_hrms": has_hrms,
            })
    result = dict(out)
    _SI_REF_MEM[paper_id] = (sig, result)
    return result


def _evidence_tier_for_record(rec: dict[str, Any], entry: dict[str, Any] | None, info: dict[str, Any]) -> str:
    if isinstance(entry, dict) and entry.get("decision") == "confirm":
        return "human_confirmed"
    if str(rec.get("hrms_status") or "").upper() == "MATCH" and info["is_full_stereo"]:
        return "verified_hrms"
    vr_status = str((rec.get("visual_review") or {}).get("status") or "")
    if vr_status in ("PASS", "REPAIRED") and info["is_full_stereo"]:
        return "stereo_pass2"
    if info["is_full_stereo"] or info["assigned_centers"] > 0 or info["assigned_db"] > 0:
        return "draft_full_stereo"
    return "draft_flat"


def _source_rank(occ: dict[str, Any]) -> tuple[int, int, int, int]:
    return (
        _TIER_RANK.get(str(occ.get("evidence_tier") or "draft_flat"), 0),
        int(occ.get("assigned_centers") or 0) + int(occ.get("assigned_db") or 0),
        1 if occ.get("role") == "product" else 0,
        -int(occ.get("page") or 999),
    )


def _product_label_entries(rec: dict[str, Any]) -> list[tuple[str, str]]:
    """Extract ``[(label, smiles), ...]`` for primary product and isomer_split products."""
    out: list[tuple[str, str]] = []
    iso = rec.get("isomer_split")
    if isinstance(iso, dict) and isinstance(iso.get("products"), list):
        for p in iso["products"]:
            if isinstance(p, dict) and str(p.get("smiles") or "").strip():
                out.append((str(p.get("label") or ""), str(p["smiles"]).strip()))
    main_smi = str(rec.get("product_smiles") or "").strip()
    if main_smi:
        main_lbl = str(rec.get("label") or "")
        # Avoid overwriting distinct isomer labels if already included with identical SMILES
        main_info = analyze_smiles(main_smi)
        already = any(
            (analyze_smiles(s) or {}).get("full_ik") == (main_info or {}).get("full_ik")
            for _, s in out
            if main_info
        )
        if not already:
            out.append((main_lbl, main_smi))
    return out


def build_paper_registry(
    v23_dir: str | Path,
    paper_id: str,
    *,
    records: list[dict[str, Any]] | None = None,
    verdicts: dict[str, Any] | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Build (or return cached) canonical compound registry + Main/SI graph for one paper."""
    base = v23.guard_v23_dir(v23_dir)
    if records is None or verdicts is None:
        all_recs, _, all_verdicts = v23.load_v23_bundle(base)
        records = [r for r in all_recs if str(r.get("paper_id") or "") == paper_id]
        verdicts = all_verdicts
    else:
        records = [r for r in records if str(r.get("paper_id") or "") == paper_id]

    rec_path = base / v23.RECORDS_FILENAME
    vrd_path = base / v23.VERDICTS_FILENAME
    pil_path = _PILOT_DIR / f"{paper_id}.json"
    sig = (
        rec_path.stat().st_mtime if rec_path.is_file() else 0.0,
        vrd_path.stat().st_mtime if vrd_path.is_file() else 0.0,
        pil_path.stat().st_mtime if pil_path.is_file() else 0.0,
        len(records),
    )
    mem_key = f"{base}|{paper_id}"
    cached = _REGISTRY_MEM.get(mem_key)
    if cached and cached[0] == sig:
        return cached[1]

    pilot_items = _load_pilot_items(paper_id)
    si_refs = _si_refs_for_paper(paper_id)
    occurrences: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    salt_aliases: dict[str, tuple[str, str]] = {}

    for rec in records:
        rk = str(rec.get("record_key") or "")
        uid = str(rec.get("unit_id") or "")
        page = int(rec.get("page") or 1)
        entry = verdicts.get(rk) if isinstance(verdicts.get(rk), dict) else None
        p_item = pilot_items.get(uid) or {}

        # Respect human-edited reaction_smiles when building authoritative registry nodes
        reviewed_smi = ""
        if isinstance(entry, dict) and isinstance(entry.get("reviewed_payload"), dict):
            reviewed_smi = str(((entry["reviewed_payload"].get("structure") or {}).get("reaction_smiles")) or "").strip()

        r_entries: list[tuple[str, str]] = []
        p_entries: list[tuple[str, str]] = []
        if reviewed_smi and ">>" in reviewed_smi:
            lhs_s, rhs_s = reviewed_smi.split(">>", 1)
            raw_rs = [x for x in lhs_s.split(".") if x.strip()]
            raw_ps = [x for x in rhs_s.split(".") if x.strip()]
            orig_rs = [r for r in (p_item.get("reactants") or []) if isinstance(r, dict)]
            for idx, smi in enumerate(raw_rs):
                lbl = str(orig_rs[idx].get("label") or "") if idx < len(orig_rs) else ""
                r_entries.append((lbl, smi))
            orig_ps = _product_label_entries(rec)
            for idx, smi in enumerate(raw_ps):
                lbl = orig_ps[idx][0] if idx < len(orig_ps) else str(rec.get("label") or "")
                p_entries.append((lbl, smi))
        else:
            for r in (p_item.get("reactants") or []):
                if isinstance(r, dict) and str(r.get("smiles") or "").strip():
                    r_entries.append((str(r.get("label") or ""), str(r["smiles"]).strip()))
            p_entries = _product_label_entries(rec)

        for role, items in (("reactant", r_entries), ("product", p_entries)):
            for idx, (raw_lbl, smi) in enumerate(items):
                info = analyze_smiles(smi)
                if not info:
                    continue
                norm_lbl, salt_form = normalize_compound_label(raw_lbl)
                tier = _evidence_tier_for_record(rec, entry, info)
                if role == "reactant" and tier in ("verified_hrms", "stereo_pass2") and info["is_flat"]:
                    tier = "draft_flat"
                occ = {
                    "reaction_id": rk,
                    "unit_id": uid,
                    "group": str(rec.get("group") or ""),
                    "page": page,
                    "role": role,
                    "index": idx,
                    "raw_label": raw_lbl,
                    "norm_label": norm_lbl,
                    "stereo_prefix": extract_stereo_prefix(norm_lbl),
                    "salt_form": salt_form,
                    "original_smiles": smi,
                    "parent_smiles": info["parent_smiles"],
                    "counterions": info["counterions"],
                    "ik14": info["ik14"],
                    "full_ik": info["full_ik"],
                    "assigned_centers": info["assigned_centers"],
                    "total_centers": info["total_centers"],
                    "assigned_db": info["assigned_db"],
                    "total_db": info["total_db"],
                    "is_flat": info["is_flat"],
                    "is_full_stereo": info["is_full_stereo"],
                    "evidence_tier": tier,
                    "stereo_scope": str((rec.get("visual_review") or {}).get("stereo_scope") or "relative"),
                    "svg_cache_key": info["svg_cache_key"],
                    "has_hrms": str(rec.get("hrms_status") or "").upper() == "MATCH" and role == "product",
                }
                occurrences.append(occ)
                if salt_form and norm_lbl:
                    salt_aliases[raw_lbl] = (norm_lbl, salt_form)

    # Group occurrences into canonical compound nodes:
    # 1. Primarily by norm_label (preserving cis/trans/exo/endo/(+)/(-)/ent/rac).
    # 2. Label-less occurrences cluster by parent_ik14 (attached to a unique compatible labeled node if safe).
    nodes_by_cid: dict[str, dict[str, Any]] = {}
    label_to_cids: dict[str, list[str]] = defaultdict(list)
    ik14_to_cids: dict[str, list[str]] = defaultdict(list)
    occs_by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unlabeled_occs: list[dict[str, Any]] = []

    for occ in occurrences:
        if occ["norm_label"]:
            occs_by_label[occ["norm_label"]].append(occ)
        else:
            unlabeled_occs.append(occ)

    def _make_node(cid: str, norm_lbl: str, occs: list[dict[str, Any]]) -> dict[str, Any]:
        # Choose authoritative occurrence: highest evidence tier, most assigned stereo, prefer product
        ranked = sorted(occs, key=_source_rank, reverse=True)
        best = ranked[0]
        # Detect conflict among distinct high-stereo full_iks inside the SAME label group
        full_stereo_iks = {
            o["full_ik"] for o in occs if o["is_full_stereo"] or (o["assigned_centers"] > 0 and o["assigned_centers"] == o["total_centers"])
        }
        conflict = len(full_stereo_iks) > 1
        aliases = sorted({o["raw_label"] for o in occs if o["raw_label"]})
        salts = sorted({o["salt_form"] for o in occs if o["salt_form"]})
        node_si_refs = si_refs.get(norm_lbl, []) if norm_lbl else []
        for o in occs:
            if o["has_hrms"]:
                node_si_refs = list(node_si_refs) + [{
                    "doc_type": "si",
                    "reaction_id": o["reaction_id"],
                    "page": o["page"],
                    "has_hrms": True,
                }]
        sources = [
            {
                "reaction_id": o["reaction_id"],
                "unit_id": o["unit_id"],
                "role": o["role"],
                "page": o["page"],
                "salt_form": o["salt_form"],
                "assigned_centers": o["assigned_centers"],
                "total_centers": o["total_centers"],
                "evidence_tier": o["evidence_tier"],
            }
            for o in occs
        ]
        # Deduplicate occurrences list by (reaction_id, role, index)
        return {
            "canonical_cid": cid,
            "paper_id": paper_id,
            "norm_label": norm_lbl,
            "display_label": best["raw_label"].split("→")[-1].strip() if "→" in best["raw_label"] else (norm_lbl or best["ik14"]),
            "aliases": aliases,
            "salt_forms": salts,
            "parent_ik14": best["ik14"],
            "full_inchikey": best["full_ik"],
            "canonical_smiles": best["parent_smiles"],
            "svg_cache_key": best["svg_cache_key"],
            "evidence_tier": best["evidence_tier"],
            "stereo_scope": best["stereo_scope"],
            "assigned_centers": best["assigned_centers"],
            "total_centers": best["total_centers"],
            "assigned_db": best["assigned_db"],
            "total_db": best["total_db"],
            "is_full_stereo": best["is_full_stereo"],
            "conflict_flag": "STEREO_CONFLICT" if conflict else None,
            "authoritative_reaction_id": best["reaction_id"],
            "authoritative_unit_id": best["unit_id"],
            "authoritative_role": best["role"],
            "authoritative_page": best["page"],
            "sources": sources,
            "si_refs": node_si_refs,
        }

    # Build labeled nodes (if same norm_label unexpectedly maps to >1 ik14, split by ik14)
    for norm_lbl, group_occs in sorted(occs_by_label.items()):
        sub_by_ik: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for o in group_occs:
            sub_by_ik[o["ik14"]].append(o)
        if len(sub_by_ik) == 1:
            cid = f"{paper_id}:{norm_lbl}"
            node = _make_node(cid, norm_lbl, group_occs)
            nodes_by_cid[cid] = node
            label_to_cids[norm_lbl].append(cid)
            ik14_to_cids[node["parent_ik14"]].append(cid)
        else:
            for ik14, sub_occs in sorted(sub_by_ik.items()):
                cid = f"{paper_id}:{norm_lbl}:{ik14[:6]}"
                node = _make_node(cid, norm_lbl, sub_occs)
                node["conflict_flag"] = node["conflict_flag"] or "LABEL_IK14_SPLIT"
                nodes_by_cid[cid] = node
                label_to_cids[norm_lbl].append(cid)
                ik14_to_cids[ik14].append(cid)

    # Attach unlabeled occurrences by ik14
    unlab_by_ik: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in unlabeled_occs:
        unlab_by_ik[o["ik14"]].append(o)
    for ik14, u_occs in sorted(unlab_by_ik.items()):
        existing_cids = ik14_to_cids.get(ik14, [])
        if len(existing_cids) == 1:
            target = nodes_by_cid[existing_cids[0]]
            # Merge only metadata; keep node's stereo authority safe
            all_occs = u_occs + [o for o in occurrences if o["norm_label"] == target["norm_label"] and o["ik14"] == ik14]
            nodes_by_cid[target["canonical_cid"]] = _make_node(target["canonical_cid"], target["norm_label"], all_occs)
        else:
            cid = f"{paper_id}:ik:{ik14}"
            node = _make_node(cid, "", u_occs)
            nodes_by_cid[cid] = node
            ik14_to_cids[ik14].append(cid)

    # Map every occurrence -> resolved SMILES (safe stereo inheritance) + graph edges
    resolved_by_rxn: dict[str, dict[str, Any]] = defaultdict(lambda: {"reactants": {}, "products": {}, "refs": []})
    propagated_count = 0
    conflict_count = 0

    for occ in occurrences:
        rk = occ["reaction_id"]
        role = occ["role"]
        idx = occ["index"]
        norm_lbl = occ["norm_label"]
        ik14 = occ["ik14"]

        node: dict[str, Any] | None = None
        match_mode = "self"
        # Priority 1: exact norm_label (stereoprefix preserved!) + matching ik14
        if norm_lbl and norm_lbl in label_to_cids:
            cands = [nodes_by_cid[c] for c in label_to_cids[norm_lbl] if nodes_by_cid[c]["parent_ik14"] == ik14]
            if len(cands) == 1:
                node = cands[0]
                match_mode = "label"
        # Priority 2: unique parent_ik14 fallback (ONLY if no stereoprefix mismatch & unique full stereo!)
        if node is None and ik14 in ik14_to_cids:
            cands = [nodes_by_cid[c] for c in ik14_to_cids[ik14]]
            occ_pref = occ["stereo_prefix"]
            if len(cands) == 1:
                cand_pref = extract_stereo_prefix(cands[0]["norm_label"])
                # Guard: never cross-inherit between opposing stereoprefixes (e.g. cis vs trans, (+)/(-), ent)
                if (not occ_pref or not cand_pref or occ_pref == cand_pref) and not cands[0]["conflict_flag"]:
                    node = cands[0]
                    match_mode = "ik14_unique"
            elif len(cands) > 1:
                # Try narrowing by matching stereoprefix if present
                if occ_pref:
                    pref_hits = [c for c in cands if extract_stereo_prefix(c["norm_label"]) == occ_pref]
                    if len(pref_hits) == 1:
                        node = pref_hits[0]
                        match_mode = "ik14_prefix"
                else:
                    # Only propagate if ALL high-stereo nodes share the exact same full_inchikey
                    hi_iks = {c["full_inchikey"] for c in cands if c["assigned_centers"] > 0 or c["assigned_db"] > 0}
                    if len(hi_iks) == 1:
                        node = max(cands, key=lambda c: (c["assigned_centers"] + c["assigned_db"], _TIER_RANK.get(c["evidence_tier"], 0)))
                        match_mode = "ik14_consensus"

        inherited_from = None
        inherited_label = None
        inherited_page = None
        resolved_smi = occ["original_smiles"]
        conflict_flag = node["conflict_flag"] if node else None

        if node and not node["conflict_flag"] and node["canonical_smiles"]:
            if _is_stereo_superset(node["canonical_smiles"], occ["original_smiles"]):
                # Final safety check against diastereomer prefix mismatch on label-less fallback
                occ_pref = occ["stereo_prefix"]
                node_pref = extract_stereo_prefix(node["norm_label"])
                if not occ_pref or not node_pref or occ_pref == node_pref:
                    resolved_smi = _reattach_counterions(node["canonical_smiles"], occ["counterions"])
                    inherited_from = node["authoritative_reaction_id"]
                    inherited_label = node["display_label"]
                    inherited_page = node["authoritative_page"]
                    propagated_count += 1
        elif node and node["conflict_flag"]:
            conflict_count += 1

        cid = node["canonical_cid"] if node else f"{paper_id}:ik:{ik14}"
        # Record graph edges
        if role == "product":
            edges.append({"type": "PRODUCES", "from": rk, "to": cid})
        else:
            edges.append({"type": "CONSUMES", "from": cid, "to": rk})
        if occ["salt_form"]:
            edges.append({"type": "SALT_OF", "from": occ["raw_label"], "to": cid, "salt_form": occ["salt_form"]})

        bucket = "reactants" if role == "reactant" else "products"
        resolved_by_rxn[rk][bucket][str(idx)] = resolved_smi
        # Build compact UI reference card if compound appears >=2 times or inherited or has SI ref
        total_occ = len(node["sources"]) if node else 1
        if total_occ >= 2 or inherited_from or (node and node["si_refs"]):
            other_rxns = sorted({s["reaction_id"] for s in (node["sources"] if node else []) if s["reaction_id"] != rk})
            resolved_by_rxn[rk]["refs"].append({
                "canonical_cid": cid,
                "label": node["display_label"] if node else (occ["raw_label"] or ik14[:8]),
                "role": role,
                "salt_form": occ["salt_form"] or None,
                "match_mode": match_mode,
                "inherited_from": inherited_from,
                "inherited_label": inherited_label,
                "inherited_page": inherited_page,
                "stereo_conflict": conflict_flag,
                "original_centers": f"{occ['assigned_centers']}/{occ['total_centers']}",
                "resolved_centers": f"{node['assigned_centers']}/{node['total_centers']}" if (inherited_from and node) else f"{occ['assigned_centers']}/{occ['total_centers']}",
                "occurrence_count": total_occ,
                "other_reactions": other_rxns[:20],
                "si_ref_count": len(node["si_refs"]) if node else 0,
                "svg_cache_key": node["svg_cache_key"] if node else occ["svg_cache_key"],
            })

    # Add SI_REF edges once per node
    for cid, node in nodes_by_cid.items():
        for sr in node["si_refs"]:
            edges.append({"type": "SI_REF", "from": f"si:p{sr.get('page', 1)}", "to": cid, "has_hrms": bool(sr.get("has_hrms"))})

    registry = {
        "schema": "chemex.compound-registry.v1",
        "paper_id": paper_id,
        "node_count": len(nodes_by_cid),
        "edge_count": len(edges),
        "propagated_count": propagated_count,
        "conflict_count": conflict_count,
        "nodes": nodes_by_cid,
        "edges": edges,
        "resolved_by_reaction": dict(resolved_by_rxn),
    }

    if persist:
        out_dir = base / "compound_registry"
        out_dir.mkdir(parents=True, exist_ok=True)
        v23._atomic_write_json(out_dir / f"{paper_id}.json", registry)

    _REGISTRY_MEM[mem_key] = (sig, registry)
    return registry


def invalidate_registry_cache(paper_id: str | None = None) -> None:
    if paper_id is None:
        _REGISTRY_MEM.clear()
        return
    for k in [k for k in _REGISTRY_MEM if k.endswith(f"|{paper_id}")]:
        _REGISTRY_MEM.pop(k, None)


def resolve_reaction_compounds(
    v23_dir: str | Path,
    paper_id: str,
    record_key: str,
) -> dict[str, Any]:
    """Return inherited reactant/product overrides and ``compound_refs`` for one reaction."""
    reg = build_paper_registry(v23_dir, paper_id, persist=True)
    return reg["resolved_by_reaction"].get(record_key) or {"reactants": {}, "products": {}, "refs": []}
