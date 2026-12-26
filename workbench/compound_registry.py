"""Two-level SSoT compound store: Global Catalog + Paper Compound Graph.

Core architecture:
- ``compound_overrides.json``: authoritative user/PDF-verified structures (per-paper
  ``canonical_cid`` or global ``parent_ik14``), highest priority over all reaction drafts.
- ``global_compounds.json``: cross-paper catalog of canonical verified compounds
  (reagents, ligands, common substrates like ``N-methyl-C-phenylnitrone``).
- Per-paper ``compound_registry/<paper_id>.json``: authoritative ``nodes``,
  ``superseded_candidates`` (stale draft graphs upgraded by higher-tier evidence,
  e.g. W2078036401 6-ring -> 5-ring), and 4 edge types (PRODUCES, CONSUMES,
  SALT_OF, SI_REF).
- Uses ``Chem.FindPotentialStereo`` so unassigned alkenes/oximes/nitrones are
  accurately counted as incomplete rather than triggering false conflicts.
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

OVERRIDES_FILENAME = "compound_overrides.json"
GLOBAL_CATALOG_FILENAME = "global_compounds.json"

_TIER_RANK = {
    "human_confirmed": 6,
    "pdf_verified_ssot": 5,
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

# In-process caches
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


def _load_overrides(base: Path) -> dict[str, Any]:
    data = v23._load_json(base / OVERRIDES_FILENAME, {})
    if not isinstance(data, dict):
        return {"paper_overrides": {}, "global_overrides": {}}
    data.setdefault("paper_overrides", {})
    data.setdefault("global_overrides", {})
    return data


def _load_global_catalog(base: Path) -> dict[str, Any]:
    data = v23._load_json(base / GLOBAL_CATALOG_FILENAME, {})
    if not isinstance(data, dict):
        return {"schema": "chemex.global-compounds.v1", "by_ik14": {}}
    data.setdefault("schema", "chemex.global-compounds.v1")
    data.setdefault("by_ik14", {})
    return data


def normalize_compound_label(raw: Any) -> tuple[str, str]:
    """Return ``(norm_base_label, salt_form)``.

    Strips salt/hydrate suffixes (e.g. ``18b.HCl`` -> ``("18b", "HCl")``) while
    STRICTLY preserving stereochemical prefixes (``cis-``, ``trans-``, ``exo-``,
    ``endo-``, ``(+)-``, ``(-)-``, ``ent-``, ``rac-``).
    """
    text = str(raw or "").strip()
    if not text:
        return "", ""
    if "→" in text:
        text = text.split("→")[-1].strip()
    elif "->" in text:
        text = text.split("->")[-1].strip()
    text = re.sub(r"\s*\([^)]*\)\s*$", "", text).strip()
    if " / " in text:
        return "", ""
    salt_parts: list[str] = []
    m_salt = _SALT_SUFFIX_RE.search(text)
    if m_salt:
        raw_salt = m_salt.group(0).strip(" ·•.")
        if raw_salt:
            salt_parts.append(raw_salt)
        text = text[:m_salt.start()].strip(" ·•.")
    text = text.replace("\u2013", "-").replace("\u2014", "-").replace("\u2212", "-")
    text = re.sub(r"\s+", " ", text).strip()
    if not text or text.lower() in {
        "nr", "nd", "n.r.", "n.d.", "none", "product", "products", "aldehyde",
        "ketone", "alkene", "alkyne", "nitrone", "rcho", "substrate",
    }:
        return "", ".".join(salt_parts)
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
    """Compute cached RDKit InChIKey-14, full InChIKey, and ``FindPotentialStereo`` stats."""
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
        p_stereo = Chem.FindPotentialStereo(mol, cleanIt=True, flagPossible=True)
        tet_all = [si for si in p_stereo if si.type == Chem.StereoType.Atom_Tetrahedral]
        db_all = [si for si in p_stereo if si.type == Chem.StereoType.Bond_Double]
        assigned_chiral = sum(1 for si in tet_all if si.specified == Chem.StereoSpecified.Specified)
        assigned_db = sum(1 for si in db_all if si.specified == Chem.StereoSpecified.Specified)
        total_chiral = len(tet_all)
        total_db = len(db_all)
        info = {
            "parent_smiles": can_smi,
            "counterions": counterions,
            "ik14": ik14,
            "full_ik": full_ik,
            "assigned_centers": assigned_chiral,
            "total_centers": total_chiral,
            "assigned_db": assigned_db,
            "total_db": total_db,
            "is_flat": (total_chiral > 0 and assigned_chiral == 0) or (total_db > 0 and assigned_db == 0),
            "is_full_stereo": assigned_chiral == total_chiral and assigned_db == total_db,
            "svg_cache_key": hashlib.sha256(f"{can_smi}|{' .'.join(counterions)}".encode("utf-8")).hexdigest()[:16],
        }
    except Exception:
        info = None
    _MOL_INFO_MEM[raw] = info
    return info


def _stereo_signature(smiles: str) -> tuple[dict[str, str], dict[str, str]]:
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
            out[lbl].append({"doc_type": "si", "page": page, "file": f.name, "has_hrms": has_hrms})
    result = dict(out)
    _SI_REF_MEM[paper_id] = (sig, result)
    return result


def _evidence_tier_for_record(rec: dict[str, Any], entry: dict[str, Any] | None, info: dict[str, Any]) -> str:
    if isinstance(entry, dict) and entry.get("decision") == "confirm":
        return "human_confirmed"
    if str(rec.get("hrms_status") or "").upper() == "MATCH" and info["is_full_stereo"]:
        return "verified_hrms"
    vr_status = str((rec.get("visual_review") or {}).get("status") or "")
    if vr_status in ("PASS", "REPAIRED") and (info["is_full_stereo"] or info["assigned_centers"] > 0):
        return "stereo_pass2"
    if info["assigned_centers"] > 0 or info["assigned_db"] > 0:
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
    out: list[tuple[str, str]] = []
    iso = rec.get("isomer_split")
    main_smi = str(rec.get("product_smiles") or "").strip()
    main_info = analyze_smiles(main_smi) if main_smi else None
    upgraded_major = False
    if isinstance(iso, dict) and isinstance(iso.get("products"), list):
        for p in iso["products"]:
            if not isinstance(p, dict) or not str(p.get("smiles") or "").strip():
                continue
            ps = str(p["smiles"]).strip()
            p_info = analyze_smiles(ps)
            # Upgrade the major isomer_split flat draft with the authoritative 5/5 product_smiles
            if (
                not upgraded_major
                and main_info
                and p_info
                and p.get("role") == "major"
                and p_info["ik14"] == main_info["ik14"]
                and (main_info["assigned_centers"] > p_info["assigned_centers"] or main_info["assigned_db"] > p_info["assigned_db"])
            ):
                ps = main_smi
                upgraded_major = True
            out.append((str(p.get("label") or ""), ps))
    if main_smi and not upgraded_major:
        main_lbl = str(rec.get("label") or "")
        already = any(
            (analyze_smiles(s) or {}).get("full_ik") == (main_info or {}).get("full_ik")
            for _, s in out
            if main_info
        )
        if not already:
            out.append((main_lbl, main_smi))
    return out


def _detect_true_conflict(occs: list[dict[str, Any]]) -> bool:
    """Return True ONLY when >=2 occurrences at the SAME highest tier disagree on full_ik."""
    if not occs:
        return False
    # Ignore pure flat occurrences (0 assigned centers AND 0 assigned double bonds)
    stereo_occs = [o for o in occs if (o["assigned_centers"] > 0 or o["assigned_db"] > 0)]
    if len(stereo_occs) < 2:
        return False
    top_tier = max(_TIER_RANK.get(str(o.get("evidence_tier") or ""), 0) for o in stereo_occs)
    # Require top_tier >= stereo_pass2 or identical full-stereo drafts with conflicting R/S / E/Z
    top_occs = [o for o in stereo_occs if _TIER_RANK.get(str(o.get("evidence_tier") or ""), 0) == top_tier]
    full_top = [o for o in top_occs if o["is_full_stereo"]]
    if len(full_top) >= 2:
        return len({o["full_ik"] for o in full_top}) > 1
    return len({o["full_ik"] for o in top_occs}) > 1 and top_tier >= _TIER_RANK["stereo_pass2"]


def build_paper_registry(
    v23_dir: str | Path,
    paper_id: str,
    *,
    records: list[dict[str, Any]] | None = None,
    verdicts: dict[str, Any] | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Build (or return cached) SSoT compound graph for one paper."""
    base = v23.guard_v23_dir(v23_dir)
    if records is None or verdicts is None:
        all_recs, _, all_verdicts = v23.load_v23_bundle(base)
        records = [r for r in all_recs if str(r.get("paper_id") or "") == paper_id]
        verdicts = all_verdicts
    else:
        records = [r for r in records if str(r.get("paper_id") or "") == paper_id]

    rec_path = base / v23.RECORDS_FILENAME
    vrd_path = base / v23.VERDICTS_FILENAME
    ov_path = base / OVERRIDES_FILENAME
    gl_path = base / GLOBAL_CATALOG_FILENAME
    pil_path = _PILOT_DIR / f"{paper_id}.json"
    sig = (
        rec_path.stat().st_mtime if rec_path.is_file() else 0.0,
        vrd_path.stat().st_mtime if vrd_path.is_file() else 0.0,
        ov_path.stat().st_mtime if ov_path.is_file() else 0.0,
        gl_path.stat().st_mtime if gl_path.is_file() else 0.0,
        pil_path.stat().st_mtime if pil_path.is_file() else 0.0,
        len(records),
    )
    mem_key = f"{base}|{paper_id}"
    cached = _REGISTRY_MEM.get(mem_key)
    if cached and cached[0] == sig:
        return cached[1]

    overrides = _load_overrides(base)
    paper_ov = overrides.get("paper_overrides") or {}
    global_ov = overrides.get("global_overrides") or {}
    global_cat = _load_global_catalog(base).get("by_ik14") or {}

    pilot_items = _load_pilot_items(paper_id)
    si_refs = _si_refs_for_paper(paper_id)
    occurrences: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []

    for rec in records:
        rk = str(rec.get("record_key") or "")
        uid = str(rec.get("unit_id") or "")
        page = int(rec.get("page") or 1)
        entry = verdicts.get(rk) if isinstance(verdicts.get(rk), dict) else None
        p_item = pilot_items.get(uid) or {}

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
                occurrences.append({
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
                })

    # Group labeled occurrences strictly by norm_label (authoritative superseding merges stale ik14!)
    nodes_by_cid: dict[str, dict[str, Any]] = {}
    label_to_cid: dict[str, str] = {}
    ik14_to_cids: dict[str, list[str]] = defaultdict(list)
    occs_by_label: dict[str, list[dict[str, Any]]] = defaultdict(list)
    unlabeled_occs: list[dict[str, Any]] = []
    for occ in occurrences:
        if occ["norm_label"]:
            occs_by_label[occ["norm_label"]].append(occ)
        else:
            unlabeled_occs.append(occ)

    def _build_node(cid: str, norm_lbl: str, occs: list[dict[str, Any]]) -> dict[str, Any]:
        ranked = sorted(occs, key=_source_rank, reverse=True)
        best = ranked[0]
        auth_smi = best["parent_smiles"]
        auth_info = analyze_smiles(auth_smi) or {}
        auth_tier = best["evidence_tier"]
        auth_scope = best["stereo_scope"]
        auth_rxn = best["reaction_id"]
        auth_unit = best["unit_id"]
        auth_role = best["role"]
        auth_page = best["page"]
        override_note = ""
        override_source = None

        # Priority 1: explicit SSoT override in compound_overrides.json (per-paper cid -> global ik14)
        ov = paper_ov.get(cid) or global_ov.get(best["ik14"])
        if isinstance(ov, dict) and ov.get("smiles"):
            ov_info = analyze_smiles(str(ov["smiles"]))
            if ov_info:
                auth_smi = ov_info["parent_smiles"]
                auth_info = ov_info
                auth_tier = str(ov.get("evidence_tier") or "pdf_verified_ssot")
                auth_scope = str(ov.get("stereo_scope") or auth_scope)
                override_note = str(ov.get("note") or "")
                override_source = str(ov.get("source") or ("global_override" if cid not in paper_ov else "paper_override"))
                if ov.get("authoritative_reaction_id"):
                    auth_rxn = str(ov["authoritative_reaction_id"])
                    auth_unit = auth_rxn.split(":")[-1]
        elif (auth_info.get("is_flat") or not auth_info.get("is_full_stereo")) and best["ik14"] in global_cat:
            g_entry = global_cat[best["ik14"]]
            g_smi = str(g_entry.get("canonical_smiles") or "")
            g_info = analyze_smiles(g_smi)
            if g_info and not g_entry.get("conflict") and _is_stereo_superset(g_smi, auth_smi):
                g_pref = extract_stereo_prefix(str(g_entry.get("norm_label") or ""))
                cur_pref = extract_stereo_prefix(norm_lbl)
                if not cur_pref or not g_pref or cur_pref == g_pref:
                    auth_smi = g_info["parent_smiles"]
                    auth_info = g_info
                    auth_tier = "pdf_verified_ssot"
                    auth_scope = str(g_entry.get("stereo_scope") or auth_scope)
                    override_source = f"global:{g_entry.get('origin_paper', '')}"

        auth_ik14 = auth_info.get("ik14") or best["ik14"]
        # Superseded stale draft graphs (different ik14 but strictly lower evidence tier -> auto-upgraded!)
        superseded: list[dict[str, Any]] = []
        seen_sup: set[tuple[str, str]] = set()
        for o in occs:
            if o["ik14"] != auth_ik14:
                sig_sup = (o["ik14"], o["reaction_id"])
                if sig_sup not in seen_sup:
                    seen_sup.add(sig_sup)
                    superseded.append({
                        "ik14": o["ik14"],
                        "smiles": o["parent_smiles"],
                        "reaction_id": o["reaction_id"],
                        "role": o["role"],
                        "evidence_tier": o["evidence_tier"],
                    })

        # Conflict check: NEVER fire when overridden by explicit SSoT or when only stale lower-tier drafts differ
        if override_source in ("paper_override", "global_override") or auth_tier in ("human_confirmed", "pdf_verified_ssot"):
            conflict = None
        else:
            conflict = "STEREO_CONFLICT" if _detect_true_conflict(occs) else None

        aliases = sorted({o["raw_label"] for o in occs if o["raw_label"]})
        salts = sorted({o["salt_form"] for o in occs if o["salt_form"]})
        node_si_refs = list(si_refs.get(norm_lbl, [])) if norm_lbl else []
        for o in occs:
            if o["has_hrms"]:
                node_si_refs.append({"doc_type": "si", "reaction_id": o["reaction_id"], "page": o["page"], "has_hrms": True})

        sources = [
            {
                "reaction_id": o["reaction_id"],
                "unit_id": o["unit_id"],
                "role": o["role"],
                "page": o["page"],
                "salt_form": o["salt_form"],
                "ik14": o["ik14"],
                "assigned_centers": o["assigned_centers"],
                "total_centers": o["total_centers"],
                "assigned_db": o["assigned_db"],
                "total_db": o["total_db"],
                "evidence_tier": o["evidence_tier"],
            }
            for o in occs
        ]
        return {
            "canonical_cid": cid,
            "paper_id": paper_id,
            "norm_label": norm_lbl,
            "display_label": best["raw_label"].split("→")[-1].strip() if "→" in best["raw_label"] else (norm_lbl or auth_ik14),
            "aliases": aliases,
            "salt_forms": salts,
            "parent_ik14": auth_ik14,
            "full_inchikey": auth_info.get("full_ik") or best["full_ik"],
            "canonical_smiles": auth_smi,
            "svg_cache_key": auth_info.get("svg_cache_key") or best["svg_cache_key"],
            "evidence_tier": auth_tier,
            "stereo_scope": auth_scope,
            "override_source": override_source,
            "override_note": override_note,
            "assigned_centers": auth_info.get("assigned_centers", best["assigned_centers"]),
            "total_centers": auth_info.get("total_centers", best["total_centers"]),
            "assigned_db": auth_info.get("assigned_db", best["assigned_db"]),
            "total_db": auth_info.get("total_db", best["total_db"]),
            "is_full_stereo": bool(auth_info.get("is_full_stereo", best["is_full_stereo"])),
            "is_flat": bool(auth_info.get("is_flat", best["is_flat"])),
            "conflict_flag": conflict,
            "superseded_candidates": superseded,
            "authoritative_reaction_id": auth_rxn,
            "authoritative_unit_id": auth_unit,
            "authoritative_role": auth_role,
            "authoritative_page": auth_page,
            "sources": sources,
            "si_refs": node_si_refs,
        }

    # Build one authoritative SSoT node per norm_label (NO LABEL_IK14_SPLIT for stale drafts!)
    for norm_lbl, group_occs in sorted(occs_by_label.items()):
        cid = f"{paper_id}:{norm_lbl}"
        ik_set = {o["ik14"] for o in group_occs}
        # Only split into separate nodes if >=2 HIGH-tier occurrences have genuinely different graphs (e.g. generic name "formaldehyde" error)
        high_iks = {
            o["ik14"] for o in group_occs
            if _TIER_RANK.get(o["evidence_tier"], 0) >= _TIER_RANK["stereo_pass2"]
        }
        has_ov = cid in paper_ov
        if len(ik_set) > 1 and len(high_iks) > 1 and not has_ov:
            sub_by_ik: dict[str, list[dict[str, Any]]] = defaultdict(list)
            for o in group_occs:
                sub_by_ik[o["ik14"]].append(o)
            for ik14, sub_occs in sorted(sub_by_ik.items()):
                scid = f"{paper_id}:{norm_lbl}:{ik14[:6]}"
                node = _build_node(scid, norm_lbl, sub_occs)
                node["conflict_flag"] = node["conflict_flag"] or "LABEL_IK14_SPLIT"
                nodes_by_cid[scid] = node
                ik14_to_cids[node["parent_ik14"]].append(scid)
        else:
            node = _build_node(cid, norm_lbl, group_occs)
            nodes_by_cid[cid] = node
            label_to_cid[norm_lbl] = cid
            ik14_to_cids[node["parent_ik14"]].append(cid)

    # Attach unlabeled occurrences by ik14
    unlab_by_ik: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for o in unlabeled_occs:
        unlab_by_ik[o["ik14"]].append(o)
    for ik14, u_occs in sorted(unlab_by_ik.items()):
        existing = ik14_to_cids.get(ik14, [])
        if len(existing) == 1:
            t_node = nodes_by_cid[existing[0]]
            merged_occs = u_occs + [o for o in occurrences if o["norm_label"] == t_node["norm_label"] and o["norm_label"]]
            nodes_by_cid[t_node["canonical_cid"]] = _build_node(t_node["canonical_cid"], t_node["norm_label"], merged_occs)
        else:
            cid = f"{paper_id}:ik:{ik14}"
            node = _build_node(cid, "", u_occs)
            nodes_by_cid[cid] = node
            ik14_to_cids[ik14].append(cid)

    # Resolve every reaction occurrence against the SSoT node table
    resolved_by_rxn: dict[str, dict[str, Any]] = defaultdict(lambda: {"reactants": {}, "products": {}, "refs": []})
    propagated_count = 0
    superseded_count = 0
    conflict_count = 0

    for occ in occurrences:
        rk = occ["reaction_id"]
        role = occ["role"]
        idx = occ["index"]
        norm_lbl = occ["norm_label"]
        ik14 = occ["ik14"]

        node: dict[str, Any] | None = None
        match_mode = "self"
        if norm_lbl and norm_lbl in label_to_cid:
            node = nodes_by_cid[label_to_cid[norm_lbl]]
            match_mode = "label"
        elif ik14 in ik14_to_cids:
            cands = [nodes_by_cid[c] for c in ik14_to_cids[ik14]]
            occ_pref = occ["stereo_prefix"]
            if len(cands) == 1:
                cand_pref = extract_stereo_prefix(cands[0]["norm_label"])
                if (not occ_pref or not cand_pref or occ_pref == cand_pref) and not cands[0]["conflict_flag"]:
                    node = cands[0]
                    match_mode = "ik14_unique"
            elif occ_pref:
                pref_hits = [c for c in cands if extract_stereo_prefix(c["norm_label"]) == occ_pref]
                if len(pref_hits) == 1:
                    node = pref_hits[0]
                    match_mode = "ik14_prefix"
            else:
                hi_iks = {c["full_inchikey"] for c in cands if c["assigned_centers"] > 0 or c["assigned_db"] > 0}
                if len(hi_iks) == 1:
                    node = max(cands, key=lambda c: (c["assigned_centers"] + c["assigned_db"], _TIER_RANK.get(c["evidence_tier"], 0)))
                    match_mode = "ik14_consensus"

        inherited_from = None
        inherited_label = None
        inherited_page = None
        upgrade_kind = None
        resolved_smi = occ["original_smiles"]
        conflict_flag = node["conflict_flag"] if node else None

        if node and not node["conflict_flag"] and node["canonical_smiles"]:
            node_rank = _TIER_RANK.get(node["evidence_tier"], 0)
            occ_rank = _TIER_RANK.get(occ["evidence_tier"], 0)
            occ_pref = occ["stereo_prefix"]
            node_pref = extract_stereo_prefix(node["norm_label"])
            prefix_ok = (not occ_pref or not node_pref or occ_pref == node_pref)

            # Case A: explicit SSoT override or superseded stale draft graph (different ik14, e.g. 6-ring -> 5-ring!)
            if prefix_ok and (
                node["override_source"] in ("paper_override", "global_override")
                or (node["parent_ik14"] != ik14 and node_rank > occ_rank)
            ):
                if node["canonical_smiles"] != occ["parent_smiles"]:
                    resolved_smi = _reattach_counterions(node["canonical_smiles"], occ["counterions"])
                    inherited_from = node["authoritative_reaction_id"]
                    inherited_label = node["display_label"]
                    inherited_page = node["authoritative_page"]
                    upgrade_kind = "override" if node["override_source"] in ("paper_override", "global_override") else "superseded_graph"
                    if upgrade_kind == "superseded_graph":
                        superseded_count += 1
                    else:
                        propagated_count += 1
            # Case B: same ik14 stereo superset inheritance (e.g. 0/4 flat -> 4/4, 0/1 E/Z -> 1/1)
            elif prefix_ok and _is_stereo_superset(node["canonical_smiles"], occ["original_smiles"]):
                resolved_smi = _reattach_counterions(node["canonical_smiles"], occ["counterions"])
                inherited_from = node["authoritative_reaction_id"]
                inherited_label = node["display_label"]
                inherited_page = node["authoritative_page"]
                upgrade_kind = "stereo_inherit"
                propagated_count += 1
        elif node and node["conflict_flag"]:
            conflict_count += 1

        cid = node["canonical_cid"] if node else f"{paper_id}:ik:{ik14}"
        if role == "product":
            edges.append({"type": "PRODUCES", "from": rk, "to": cid})
        else:
            edges.append({"type": "CONSUMES", "from": cid, "to": rk})
        if occ["salt_form"]:
            edges.append({"type": "SALT_OF", "from": occ["raw_label"], "to": cid, "salt_form": occ["salt_form"]})

        bucket = "reactants" if role == "reactant" else "products"
        resolved_by_rxn[rk][bucket][str(idx)] = resolved_smi
        total_occ = len(node["sources"]) if node else 1
        if total_occ >= 2 or inherited_from or upgrade_kind or conflict_flag or (node and node["si_refs"]):
            other_rxns = sorted({s["reaction_id"] for s in (node["sources"] if node else []) if s["reaction_id"] != rk})
            res_info = analyze_smiles(resolved_smi) or {}
            resolved_by_rxn[rk]["refs"].append({
                "canonical_cid": cid,
                "label": node["display_label"] if node else (occ["raw_label"] or ik14[:8]),
                "role": role,
                "salt_form": occ["salt_form"] or None,
                "match_mode": match_mode,
                "upgrade_kind": upgrade_kind,
                "inherited_from": inherited_from,
                "inherited_label": inherited_label,
                "inherited_page": inherited_page,
                "stereo_conflict": conflict_flag,
                "stereo_scope": node["stereo_scope"] if node else occ["stereo_scope"],
                "original_centers": f"{occ['assigned_centers']}/{occ['total_centers']}",
                "resolved_centers": f"{res_info.get('assigned_centers', occ['assigned_centers'])}/{res_info.get('total_centers', occ['total_centers'])}",
                "original_db": f"{occ['assigned_db']}/{occ['total_db']}",
                "resolved_db": f"{res_info.get('assigned_db', occ['assigned_db'])}/{res_info.get('total_db', occ['total_db'])}",
                "occurrence_count": total_occ,
                "other_reactions": other_rxns[:20],
                "si_ref_count": len(node["si_refs"]) if node else 0,
                "svg_cache_key": node["svg_cache_key"] if node else occ["svg_cache_key"],
            })

    for cid, node in nodes_by_cid.items():
        for sr in node["si_refs"]:
            edges.append({"type": "SI_REF", "from": f"si:p{sr.get('page', 1)}", "to": cid, "has_hrms": bool(sr.get("has_hrms"))})

    registry = {
        "schema": "chemex.compound-registry.v2",
        "paper_id": paper_id,
        "node_count": len(nodes_by_cid),
        "edge_count": len(edges),
        "propagated_count": propagated_count,
        "superseded_count": superseded_count,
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


def rebuild_global_catalog(v23_dir: str | Path) -> dict[str, Any]:
    """Aggregate authoritative cross-paper compounds into ``global_compounds.json``."""
    base = v23.guard_v23_dir(v23_dir)
    records, _, verdicts = v23.load_v23_bundle(base)
    by_ik14_cands: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for pid in sorted({str(r.get("paper_id") or "") for r in records if r.get("paper_id")}):
        reg = build_paper_registry(base, pid, records=records, verdicts=verdicts, persist=True)
        for node in reg["nodes"].values():
            if node["is_full_stereo"] and not node["conflict_flag"]:
                by_ik14_cands[node["parent_ik14"]].append(node)
    by_ik14: dict[str, Any] = {}
    for ik14, nodes in sorted(by_ik14_cands.items()):
        iks = {n["full_inchikey"] for n in nodes}
        top = max(nodes, key=lambda n: (_TIER_RANK.get(n["evidence_tier"], 0), len(n["sources"])))
        by_ik14[ik14] = {
            "ik14": ik14,
            "canonical_smiles": top["canonical_smiles"],
            "full_inchikey": top["full_inchikey"],
            "norm_label": top["norm_label"],
            "display_label": top["display_label"],
            "stereo_scope": top["stereo_scope"],
            "evidence_tier": top["evidence_tier"],
            "origin_paper": top["paper_id"],
            "papers": sorted({n["paper_id"] for n in nodes}),
            "conflict": len(iks) > 1,
        }
    catalog = {"schema": "chemex.global-compounds.v1", "total": len(by_ik14), "by_ik14": by_ik14}
    v23._atomic_write_json(base / GLOBAL_CATALOG_FILENAME, catalog)
    return catalog


def list_all_compounds(v23_dir: str | Path, *, paper: str = "", filter_mode: str = "all") -> dict[str, Any]:
    """Return high-leverage compound list for the workbench Compound Library modal."""
    base = v23.guard_v23_dir(v23_dir)
    records, _, verdicts = v23.load_v23_bundle(base)
    pids = sorted({str(r.get("paper_id") or "") for r in records if r.get("paper_id")})
    if paper:
        pids = [p for p in pids if p == paper]
    items: list[dict[str, Any]] = []
    stats = {"total": 0, "missing_stereo": 0, "conflicts": 0, "superseded": 0, "verified": 0}
    for pid in pids:
        reg = build_paper_registry(base, pid, records=records, verdicts=verdicts, persist=False)
        for node in reg["nodes"].values():
            missing = bool(
                (node["total_centers"] > 0 and node["assigned_centers"] < node["total_centers"])
                or (node["total_db"] > 0 and node["assigned_db"] < node["total_db"])
            ) and node["stereo_scope"] not in ("racemic", "epimeric_mixture", "meso")
            has_conf = bool(node["conflict_flag"])
            has_sup = bool(node["superseded_candidates"])
            stats["total"] += 1
            if missing:
                stats["missing_stereo"] += 1
            if has_conf:
                stats["conflicts"] += 1
            if has_sup:
                stats["superseded"] += 1
            if node["evidence_tier"] in ("human_confirmed", "pdf_verified_ssot"):
                stats["verified"] += 1
            if filter_mode == "missing" and not missing:
                continue
            if filter_mode == "conflict" and not has_conf:
                continue
            if filter_mode == "high_freq" and len(node["sources"]) < 2:
                continue
            items.append({
                "canonical_cid": node["canonical_cid"],
                "paper_id": node["paper_id"],
                "label": node["display_label"],
                "aliases": node["aliases"][:6],
                "salt_forms": node["salt_forms"],
                "parent_ik14": node["parent_ik14"],
                "canonical_smiles": node["canonical_smiles"],
                "evidence_tier": node["evidence_tier"],
                "stereo_scope": node["stereo_scope"],
                "centers": f"{node['assigned_centers']}/{node['total_centers']}",
                "db": f"{node['assigned_db']}/{node['total_db']}",
                "missing_stereo": missing,
                "conflict_flag": node["conflict_flag"],
                "superseded_count": len(node["superseded_candidates"]),
                "occurrence_count": len(node["sources"]),
                "authoritative_reaction_id": node["authoritative_reaction_id"],
                "authoritative_page": node["authoritative_page"],
                "override_note": node["override_note"],
                "reaction_ids": sorted({s["reaction_id"] for s in node["sources"]})[:30],
            })
    # Sort: conflicts first, then missing stereo by highest occurrence count, then high frequency
    items.sort(key=lambda x: (
        0 if x["conflict_flag"] else (1 if x["missing_stereo"] else 2),
        -x["occurrence_count"],
        x["paper_id"],
        x["label"],
    ))
    return {"schema": "chemex.compound-list.v1", "stats": stats, "items": items}


def update_compound_override(v23_dir: str | Path, body: dict[str, Any]) -> dict[str, Any]:
    """Persist an authoritative compound SMILES override (heals all referencing reactions)."""
    base = v23.guard_v23_dir(v23_dir)
    cid = str(body.get("canonical_cid") or "").strip()
    smiles = str(body.get("smiles") or "").strip()
    promote_global = bool(body.get("promote_global", False))
    scope = str(body.get("stereo_scope") or "relative").strip()
    note = str(body.get("note") or "")[:1000]
    if not cid or not smiles:
        raise v23.V23StoreError("canonical_cid and smiles are required", status=400)
    info = analyze_smiles(smiles)
    if not info:
        raise v23.V23StoreError(f"Invalid SMILES: {smiles!r}", status=400)
    if scope not in ("absolute", "relative", "racemic", "meso", "epimeric_mixture"):
        scope = "relative"
    overrides = _load_overrides(base)
    entry = {
        "canonical_cid": cid,
        "smiles": info["parent_smiles"],
        "ik14": info["ik14"],
        "full_inchikey": info["full_ik"],
        "stereo_scope": scope,
        "evidence_tier": str(body.get("evidence_tier") or "human_confirmed"),
        "source": str(body.get("source") or "human_compound_library"),
        "note": note,
    }
    overrides["paper_overrides"][cid] = entry
    if promote_global:
        overrides["global_overrides"][info["ik14"]] = entry
    v23._atomic_write_json(base / OVERRIDES_FILENAME, overrides)
    invalidate_registry_cache()
    pid = cid.split(":", 1)[0]
    reg = build_paper_registry(base, pid, persist=True)
    if promote_global:
        rebuild_global_catalog(base)
    node = reg["nodes"].get(cid)
    return {
        "ok": True,
        "canonical_cid": cid,
        "node": node,
        "affected_reactions": sorted({s["reaction_id"] for s in (node or {}).get("sources", [])}),
    }


def invalidate_registry_cache(paper_id: str | None = None) -> None:
    if paper_id is None:
        _REGISTRY_MEM.clear()
        return
    for k in [k for k in _REGISTRY_MEM if k.endswith(f"|{paper_id}")]:
        _REGISTRY_MEM.pop(k, None)


def resolve_reaction_compounds(v23_dir: str | Path, paper_id: str, record_key: str) -> dict[str, Any]:
    reg = build_paper_registry(v23_dir, paper_id, persist=True)
    return reg["resolved_by_reaction"].get(record_key) or {"reactants": {}, "products": {}, "refs": []}
