"""Hierarchical Project -> Core Reaction Family -> Paper -> Reaction projections.

Read-only layer sitting on top of ``p6c_review_adapter.queue_snapshot``, local
manifest JSON/JSONL files, LitScout ``results/all.csv``, and ``lit_graph.sqlite``
(opened strictly read-only via ``mode=ro``). Zero external calls, zero hardcoded
paper IDs, zero database schema changes.
"""
from __future__ import annotations

import collections
import csv
import json
import re
import sqlite3
from pathlib import Path
from typing import Any

from chemex import paths
from chemex.workbench import p6c_review_adapter as adapter

_FOLDER_META_RE = re.compile(r"^(\d{4})_([^_]+)_(.+)_W\d+$")
_META_CACHE: dict[str, tuple[tuple, dict[str, Any]]] = {}
_PROJECT_CACHE: dict[str, tuple[float | None, list[dict[str, Any]]]] = {}

FAMILY_DEFS: tuple[dict[str, str], ...] = (
    {"code": "nitrone", "label": "硝酮 [3+2]", "short": "硝酮", "tone": "nitrone"},
    {"code": "nitrile_oxide", "label": "氧化腈 [3+2]", "short": "氧化腈", "tone": "nitrile"},
    {"code": "azomethine_ylide", "label": "甲亚胺叶立德", "short": "甲亚胺叶立德", "tone": "azomethine"},
    {"code": "carbonyl_ylide", "label": "羰基叶立德", "short": "羰基叶立德", "tone": "carbonyl"},
    {"code": "azide", "label": "叠氮环加成", "short": "叠氮", "tone": "azide"},
    {"code": "nitrile_imine", "label": "腈亚胺", "short": "腈亚胺", "tone": "imine"},
    {"code": "diazo", "label": "重氮", "short": "重氮", "tone": "diazo"},
    {"code": "other", "label": "其他 / 混合", "short": "其他/混合", "tone": "other"},
)
_FAMILY_BY_CODE = {d["code"]: d for d in FAMILY_DEFS}
_CN_DIPOLE_MAP = {
    "硝酮": "nitrone",
    "氧化腈": "nitrile_oxide",
    "甲亚胺叶立德": "azomethine_ylide",
    "羰基叶立德": "carbonyl_ylide",
    "叠氮": "azide",
    "腈亚胺": "nitrile_imine",
    "重氮": "diazo",
    "其他或混合": "other",
}
_EN_DIPOLE_MAP = {
    "nitrone": "nitrone",
    "nitrile_oxide": "nitrile_oxide",
    "azomethine_ylide": "azomethine_ylide",
    "carbonyl_ylide": "carbonyl_ylide",
    "azide": "azide",
    "nitrile_imine": "nitrile_imine",
    "diazo": "diazo",
    "other": "other",
}
_FUNNEL_CODES = ("nitrone", "nitrile_oxide", "azomethine_ylide", "carbonyl_ylide", "azide", "nitrile_imine")


def _clean_author(raw: str) -> str:
    s = str(raw or "").replace("_", " ").strip()
    if not s or s.lower() == "unknown" or len(s) < 2:
        return ""
    return s


def _compact_csv_authors(raw: str) -> str:
    s = str(raw or "").strip()
    if not s:
        return ""
    parts = [p.strip() for p in re.split(r"[;,]", s) if p.strip()]
    if not parts:
        return ""
    first = parts[0].split()
    surname = first[-1] if first else parts[0]
    surname = _clean_author(surname) or _clean_author(parts[0])
    if not surname:
        return ""
    return f"{surname} 等" if len(parts) > 1 else surname


def _clean_journal(raw: str) -> str:
    s = str(raw or "").replace("_", " ").strip()
    if not s or s.lower() == "unknown":
        return ""
    s_cmp = re.sub(r"^the\s+", "", s, flags=re.I)
    for old, new in (
        ("European Journal of Organic Chemistry", "Eur. J. Org. Chem."),
        ("Journal of the American Chemical Society", "J. Am. Chem. Soc."),
        ("Journal of Organic Chemistry", "J. Org. Chem."),
        ("Tetrahedron Letters", "Tetrahedron Lett."),
        ("Organic Letters", "Org. Lett."),
        ("Chemical Communications", "Chem. Commun."),
        ("Advanced Synthesis & Catalysis", "Adv. Synth. Catal."),
        ("Synthesis and Catalysis", "Synth. Catal."),
        ("Organic & Biomolecular Chemistry", "Org. Biomol. Chem."),
        ("Beilstein Journal of Organic Chemistry", "Beilstein J. Org. Chem."),
        ("RSC Advances", "RSC Adv."),
        ("Asian Journal of Organic Chemistry", "Asian J. Org. Chem."),
        ("Angewandte Chemie International Edition", "Angew. Chem. Int. Ed."),
        ("Journal of Heterocyclic Chemistry", "J. Heterocycl. Chem."),
    ):
        if s_cmp.lower() == old.lower():
            return new
    return s


def _infer_dipole_from_title(title: str) -> str:
    tl = str(title or "").lower()
    if re.search(r"\bnitrile\s*oxide|\binoc\b|\bnoc\b|hydroximoyl|furoxan", tl):
        return "nitrile_oxide"
    if re.search(r"\bnitrone|isoxazolidin|\binc\b|n-alkylhydroxylamine", tl):
        return "nitrone"
    if re.search(r"azomethine\s*ylide", tl):
        return "azomethine_ylide"
    if re.search(r"carbonyl\s*ylide", tl):
        return "carbonyl_ylide"
    if re.search(r"\bazide\b|1,2,3-triazol", tl):
        return "azide"
    if re.search(r"nitrile\s*imine|hydrazonoyl", tl):
        return "nitrile_imine"
    if re.search(r"\bdiazo\b", tl):
        return "diazo"
    return ""


def _resolve_dipole(rec: dict[str, Any]) -> tuple[str, str]:
    ls_raw = str(rec.get("ls_primary_dipole") or "").strip()
    if ls_raw in _CN_DIPOLE_MAP:
        return _CN_DIPOLE_MAP[ls_raw], "litscout"
    lg_raw = str(rec.get("lg_dipole_type") or "").strip().lower()
    if lg_raw in _EN_DIPOLE_MAP:
        return _EN_DIPOLE_MAP[lg_raw], "lit_graph"
    inferred = _infer_dipole_from_title(str(rec.get("title") or ""))
    if inferred:
        return inferred, "title"
    return "other", "unclassified"


def _load_projects_cfg(root: Path) -> list[dict[str, Any]]:
    cfg_path = Path(root).resolve() / "projects.json"
    mt = cfg_path.stat().st_mtime if cfg_path.is_file() else None
    key = str(cfg_path)
    hit = _PROJECT_CACHE.get(key)
    if hit and hit[0] == mt:
        return hit[1]
    projects: list[dict[str, Any]] = []
    if mt is not None:
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            for it in (data.get("projects") or []):
                if isinstance(it, dict) and it.get("id") and it.get("name"):
                    projects.append({
                        "id": str(it["id"]),
                        "name": str(it["name"]),
                        "default": bool(it.get("default", False)),
                        "paper_ids": {str(x) for x in (it.get("paper_ids") or []) if x},
                        "groups": {str(x) for x in (it.get("groups") or []) if x},
                    })
        except Exception:
            projects = []
    if not projects:
        projects = [{"id": "default", "name": "全部文献", "default": True, "paper_ids": set(), "groups": set()}]
    elif not any(p["default"] for p in projects):
        projects[0]["default"] = True
    _PROJECT_CACHE[key] = (mt, projects)
    return projects


def _assign_project(paper_id: str, group: str, projects: list[dict[str, Any]]) -> str:
    for p in projects:
        if paper_id in p["paper_ids"]:
            return p["id"]
    for p in projects:
        if group and group in p["groups"]:
            return p["id"]
    for p in projects:
        if p["default"]:
            return p["id"]
    return projects[0]["id"]


def _mtime_or_none(p: Path) -> float | None:
    try:
        return p.stat().st_mtime if p.is_file() else None
    except OSError:
        return None


def _load_bundle(root: Path) -> dict[str, Any]:
    """Load paper metadata, LitScout CSV classifications & pool counts with mtime caching."""
    root_path = Path(root).resolve()
    ws = paths.ROOT
    files = [
        root_path / "unified_manifest.json",
        ws / "data" / "literature" / "export" / "document_manifest.jsonl",
        ws / ".cache" / "chemex" / "scale" / "cohort104_document_manifest.jsonl",
        ws / "data" / "literature" / "inoc-32-20261227" / "coverage" / "results" / "all.csv",
        ws / "data" / "literature" / "pipeline" / "lit_graph.sqlite",
    ]
    sig = tuple(_mtime_or_none(f) for f in files)
    cache_key = str(root_path)
    hit = _META_CACHE.get(cache_key)
    if hit and hit[0] == sig:
        return hit[1]

    out: dict[str, dict[str, Any]] = {}
    doi_to_pid: dict[str, str] = {}
    um_path, doc_manifest, cohort_manifest, ls_csv, lg_db = files
    if um_path.is_file():
        try:
            um = json.loads(um_path.read_text(encoding="utf-8"))
            papers_map = um.get("papers") or {}
            if isinstance(papers_map, dict):
                for pid, info in papers_map.items():
                    if isinstance(info, dict):
                        out[str(pid)] = {
                            "group": str(info.get("group") or ""),
                            "tier": str(info.get("tier") or ""),
                        }
        except Exception:
            pass

    for mf in (doc_manifest, cohort_manifest):
        if not mf.is_file():
            continue
        try:
            for line in mf.read_text(encoding="utf-8").splitlines():
                if not line.strip():
                    continue
                row = json.loads(line)
                pid = str(row.get("paper_id") or "").strip()
                if not pid:
                    continue
                rec = out.setdefault(pid, {})
                if row.get("title") and not rec.get("title"):
                    rec["title"] = str(row["title"]).strip()
                if row.get("doi") and not rec.get("doi"):
                    d = str(row["doi"]).strip()
                    rec["doi"] = d
                    doi_to_pid[d.lower()] = pid
                if row.get("year") and not rec.get("year"):
                    try:
                        rec["year"] = int(row["year"])
                    except (TypeError, ValueError):
                        pass
                if row.get("si_status") and not rec.get("si_status"):
                    rec["si_status"] = str(row["si_status"]).strip()
                for doc in (row.get("documents") or []):
                    if isinstance(doc, dict) and doc.get("role") == "main" and doc.get("path"):
                        folder = Path(str(doc["path"]).replace("\\", "/")).parent.name
                        m = _FOLDER_META_RE.match(folder)
                        if m:
                            if not rec.get("year"):
                                rec["year"] = int(m.group(1))
                            if not rec.get("author"):
                                rec["author"] = _clean_author(m.group(2))
                            if not rec.get("journal"):
                                rec["journal"] = _clean_journal(m.group(3))
                        break
        except Exception:
            continue

    pool_counts: dict[str, int] = collections.Counter()
    pool_source = "none"
    if ls_csv.is_file():
        try:
            with ls_csv.open("r", encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    if (row.get("status") or "").strip() == "实验候选":
                        cn = (row.get("primary_dipole") or "").strip()
                        if cn in _CN_DIPOLE_MAP:
                            pool_counts[_CN_DIPOLE_MAP[cn]] += 1
                    oa = (row.get("openalex_id") or "").strip()
                    rpid = (row.get("paper_id") or "").strip()
                    rdoi = (row.get("doi") or "").strip().lower()
                    target = oa if oa in out else (rpid if rpid in out else doi_to_pid.get(rdoi, ""))
                    if not target:
                        continue
                    rec = out[target]
                    if (row.get("primary_dipole") or "").strip():
                        rec["ls_primary_dipole"] = (row.get("primary_dipole") or "").strip()
                    if (row.get("tag") or "").strip():
                        rec["ls_tag"] = (row.get("tag") or "").strip()
                    if (row.get("categories") or "").strip():
                        rec["ls_categories"] = (row.get("categories") or "").strip()
                    if (row.get("case_id") or "").strip():
                        rec["has_case"] = True
                    nc = str(row.get("n_cards") or "").strip()
                    if nc.isdigit():
                        rec["n_cards"] = int(nc)
                    au = _compact_csv_authors(row.get("authors") or "")
                    if au:
                        rec["author"] = au
                    jn = _clean_journal(row.get("journal") or "")
                    if jn:
                        rec["journal"] = jn
            if pool_counts:
                pool_source = "litscout_coverage"
        except Exception:
            pass

    lg_direct_by_family: dict[str, int] = collections.Counter()
    if lg_db.is_file():
        try:
            con = sqlite3.connect(f"file:{lg_db.as_posix()}?mode=ro", uri=True)
            try:
                for dt, n in con.execute(
                    "SELECT LOWER(TRIM(COALESCE(dipole_type, ''))), COUNT(*) "
                    "FROM papers WHERE label='DIRECT' AND dipole_type IS NOT NULL AND TRIM(dipole_type)!='' "
                    "GROUP BY LOWER(TRIM(dipole_type))"
                ):
                    if dt in _EN_DIPOLE_MAP:
                        lg_direct_by_family[_EN_DIPOLE_MAP[dt]] += int(n)
                target_ids = list(out.keys())
                for i in range(0, len(target_ids), 400):
                    chunk = target_ids[i:i + 400]
                    ph = ",".join("?" * len(chunk))
                    for pid, dt, ring, is_ts, ev_lvl in con.execute(
                        f"SELECT id, dipole_type, ring_size, is_total_synthesis, evidence_level "
                        f"FROM papers WHERE id IN ({ph})",
                        tuple(chunk),
                    ):
                        rec = out.get(str(pid))
                        if rec is None:
                            continue
                        if dt:
                            rec["lg_dipole_type"] = str(dt).strip()
                        if ring:
                            rec["ring_size"] = str(ring).strip()
                        if str(is_ts) == "1":
                            rec["is_total_synthesis"] = True
                        if ev_lvl:
                            rec["evidence_level"] = str(ev_lvl).strip()
            finally:
                con.close()
        except Exception:
            pass

    for rec in out.values():
        code, src = _resolve_dipole(rec)
        rec["dipole_code"] = code
        rec["dipole_source"] = src

    bundle = {
        "papers": out,
        "pool_counts": dict(pool_counts),
        "lg_direct_counts": dict(lg_direct_by_family),
        "pool_source": pool_source,
    }
    _META_CACHE[cache_key] = (sig, bundle)
    return bundle


def _pending_of(pstat: dict[str, Any]) -> int:
    return max(0, int(pstat.get("count") or 0) - int(pstat.get("verified") or 0) - int(pstat.get("rejected") or 0))


def _bucket_code(actual: str) -> str:
    return actual if actual in {"A", "B", "C", "D"} else "KEEP"


def _status_matches(row: dict[str, Any], status: str) -> bool:
    st = (status or "all").strip().lower()
    if st in ("", "all"):
        return True
    cs = row.get("candidate_status")
    rv = row.get("review_status")
    if st == "pending":
        return cs in ("candidate", "needs_review")
    if st in ("verified", "confirmed"):
        return cs == "verified" or rv in ("CONFIRMED", "EDITED_CONFIRMED", "human_confirmed")
    if st == "rejected":
        return cs == "rejected" or rv == "REJECTED"
    if st == "flagged":
        return bool(row.get("flags"))
    if st == "missing":
        return bool(row.get("structure_missing"))
    return cs == st


def _slice_matches_paper(paper_item: dict[str, Any], slice_name: str) -> bool:
    sl = (slice_name or "").strip().lower()
    if not sl:
        return True
    if sl == "rejected":
        return int(paper_item.get("rejected") or 0) > 0
    if sl == "hrms":
        return int(paper_item.get("hrms_conflict") or 0) > 0
    if sl == "missing":
        return int(paper_item.get("structure_missing") or 0) > 0
    if sl == "no_si":
        return not bool(paper_item.get("has_si"))
    if sl == "cards":
        return int(paper_item.get("n_cards") or 0) > 0
    if sl == "total_synth":
        return bool(paper_item.get("is_total_synthesis"))
    if sl == "pending":
        return int(paper_item.get("pending") or 0) > 0
    if sl == "verified":
        return int(paper_item.get("verified") or 0) > 0
    if sl == "done":
        return int(paper_item.get("count") or 0) > 0 and int(paper_item.get("pending") or 0) == 0
    return True


def _row_matches_slice(row: dict[str, Any], slice_name: str) -> bool:
    sl = (slice_name or "").strip().lower()
    if not sl:
        return True
    if sl == "rejected":
        return row.get("candidate_status") == "rejected"
    if sl == "hrms":
        return bool(row.get("hrms_conflict"))
    if sl == "missing":
        return bool(row.get("structure_missing"))
    if sl == "pending":
        return row.get("candidate_status") in ("candidate", "needs_review")
    return True


def _enrich_paper(pstat: dict[str, Any], meta: dict[str, Any], projects: list[dict[str, Any]], claims: dict[str, Any]) -> dict[str, Any]:
    pid = str(pstat["paper_id"])
    m = meta.get(pid) or {}
    group = str(m.get("group") or "")
    ab_raw = str(pstat.get("audit_bucket") or "")
    bucket = _bucket_code(ab_raw)
    count = int(pstat.get("count") or 0)
    verified = int(pstat.get("verified") or 0)
    rejected = int(pstat.get("rejected") or 0)
    pending = _pending_of(pstat)
    done = verified + rejected
    pct = round((done / count) * 100, 1) if count else 0.0
    si_status = str(m.get("si_status") or "")
    cl = claims.get(pid) if isinstance(claims, dict) else None
    claim_info = {"owner": str(cl.get("owner") or ""), "expires_at": cl.get("expires_at")} if isinstance(cl, dict) and cl.get("owner") else None
    d_code = str(m.get("dipole_code") or "other")
    d_def = _FAMILY_BY_CODE.get(d_code, _FAMILY_BY_CODE["other"])
    return {
        "paper_id": pid,
        "short": pstat.get("short") or pid[:5],
        "project_id": _assign_project(pid, group, projects),
        "title": str(m.get("title") or pid),
        "year": m.get("year"),
        "author": str(m.get("author") or ""),
        "journal": str(m.get("journal") or ""),
        "doi": str(m.get("doi") or ""),
        "si_status": si_status,
        "has_si": si_status == "available",
        "group": group,
        "tier": str(m.get("tier") or ""),
        "audit_bucket": ab_raw,
        "bucket_code": bucket,
        "dipole_code": d_def["code"],
        "dipole_label": d_def["short"],
        "dipole_tone": d_def["tone"],
        "dipole_source": str(m.get("dipole_source") or "unclassified"),
        "is_total_synthesis": bool(m.get("is_total_synthesis")),
        "has_case": bool(m.get("has_case")),
        "n_cards": int(m.get("n_cards") or 0),
        "count": count,
        "verified": verified,
        "rejected": rejected,
        "pending": pending,
        "candidate": int(pstat.get("candidate") or 0),
        "needs_review": int(pstat.get("needs_review") or 0),
        "hrms_conflict": int(pstat.get("hrms_conflict") or 0),
        "structure_missing": int(pstat.get("structure_missing") or 0),
        "table_group_count": int(pstat.get("table_group_count") or 0),
        "progress_pct": pct,
        "claim": claim_info,
    }


def _row_sort_key(r: dict[str, Any]) -> tuple:
    pg = r.get("page")
    pg_num = int(pg) if isinstance(pg, int) and pg > 0 else 999999
    return (
        str(r.get("paper_id") or ""),
        pg_num,
        adapter._natural_sort_key(r.get("entry_label")),
        str(r.get("reaction_id") or ""),
    )


def _make_group(key: str, title: str, group_type: str, items: list[dict[str, Any]]) -> dict[str, Any]:
    pages = [int(x["page"]) for x in items if isinstance(x.get("page"), int) and x["page"] > 0]
    verified = sum(1 for x in items if x.get("candidate_status") == "verified")
    rejected = sum(1 for x in items if x.get("candidate_status") == "rejected")
    pending = max(0, len(items) - verified - rejected)
    hrms_conflict = sum(1 for x in items if x.get("hrms_conflict"))
    return {
        "kind": "group",
        "key": key,
        "title": title,
        "group_type": group_type,
        "page": min(pages) if pages else None,
        "count": len(items),
        "verified": verified,
        "rejected": rejected,
        "pending": pending,
        "hrms_conflict": hrms_conflict,
        "items": items,
    }


def _fold_paper_rows(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Fold same-Table and same-(R,P) screening siblings into collapsible group rows."""
    sorted_rows = sorted(rows, key=_row_sort_key)
    by_table: dict[str, list[dict[str, Any]]] = {}
    for r in sorted_rows:
        tk = str(r.get("table_key") or "")
        if tk:
            by_table.setdefault(tk, []).append(r)

    assigned: set[str] = set()
    groups_map: dict[str, dict[str, Any]] = {}
    for tk, items in by_table.items():
        if len(items) < 2:
            continue
        title = str(items[0].get("table_title") or tk)
        distinct_rp = {str(x.get("rp_key") or "") for x in items if x.get("rp_key")}
        gtype = "screening" if len(distinct_rp) <= max(1, len(items) // 2) else "table"
        groups_map[f"table:{tk}"] = _make_group(f"table:{tk}", title, gtype, items)
        for x in items:
            assigned.add(x["reaction_id"])

    by_rp: dict[str, list[dict[str, Any]]] = {}
    for r in sorted_rows:
        if r["reaction_id"] in assigned:
            continue
        rk = str(r.get("rp_key") or "")
        if rk:
            by_rp.setdefault(rk, []).append(r)

    for rk, items in by_rp.items():
        if len(items) < 2:
            continue
        gkey = f"rp:{rk}"
        groups_map[gkey] = _make_group(gkey, "同反应条件对比", "screening", items)
        for x in items:
            assigned.add(x["reaction_id"])

    entries: list[dict[str, Any]] = []
    emitted_groups: set[str] = set()
    rid_to_gkey = {
        it["reaction_id"]: gk
        for gk, g in groups_map.items()
        for it in g["items"]
    }
    for r in sorted_rows:
        gk = rid_to_gkey.get(r["reaction_id"])
        if gk:
            if gk not in emitted_groups:
                emitted_groups.add(gk)
                entries.append(groups_map[gk])
        else:
            entries.append({"kind": "single", "item": r})
    return entries, len(groups_map)


def projects_summary(root, *, project: str = "") -> dict[str, Any]:
    root_path = Path(root).resolve()
    projects = _load_projects_cfg(root_path)
    bundle = _load_bundle(root_path)
    meta = bundle["papers"]
    pstats, _ = adapter.queue_snapshot(root_path, include_rows=False)

    proj_acc: dict[str, dict[str, Any]] = {
        p["id"]: {
            "id": p["id"],
            "name": p["name"],
            "paper_count": 0,
            "reaction_count": 0,
            "verified": 0,
            "rejected": 0,
            "pending": 0,
            "hrms_conflict": 0,
            "structure_missing": 0,
            "buckets": {"KEEP": 0, "A": 0, "B": 0, "C": 0, "D": 0},
        }
        for p in projects
    }
    selected_project = project if (project and project in proj_acc) else projects[0]["id"]
    slices = {
        "KEEP": 0, "A": 0, "B": 0, "C": 0, "D": 0,
        "rejected_rxns": 0, "rejected_papers": 0,
        "hrms_rxns": 0, "hrms_papers": 0,
        "missing_rxns": 0, "missing_papers": 0,
        "no_si_papers": 0, "cards_papers": 0, "total_synth_papers": 0,
    }
    totals = {
        "projects": len(projects), "papers": 0, "reactions": 0,
        "verified": 0, "rejected": 0, "pending": 0,
        "hrms_conflict": 0, "structure_missing": 0,
    }
    fam_acc: dict[str, dict[str, Any]] = {
        d["code"]: {
            "code": d["code"],
            "label": d["label"],
            "short": d["short"],
            "tone": d["tone"],
            "paper_count": 0,
            "reaction_count": 0,
            "verified": 0,
            "rejected": 0,
            "pending": 0,
            "hrms_conflict": 0,
            "done_papers": 0,
            "fallback_count": 0,
            "total_synth_papers": 0,
            "pool_count": int(bundle["pool_counts"].get(d["code"], 0)),
            "lg_direct_count": int(bundle["lg_direct_counts"].get(d["code"], 0)),
        }
        for d in FAMILY_DEFS
    }

    for pstat in pstats:
        item = _enrich_paper(pstat, meta, projects, {})
        acc = proj_acc[item["project_id"]]
        acc["paper_count"] += 1
        acc["reaction_count"] += item["count"]
        acc["verified"] += item["verified"]
        acc["rejected"] += item["rejected"]
        acc["pending"] += item["pending"]
        acc["hrms_conflict"] += item["hrms_conflict"]
        acc["structure_missing"] += item["structure_missing"]
        acc["buckets"][item["bucket_code"]] += 1

        if item["project_id"] != selected_project:
            continue

        slices[item["bucket_code"]] += 1
        slices["rejected_rxns"] += item["rejected"]
        slices["rejected_papers"] += int(item["rejected"] > 0)
        slices["hrms_rxns"] += item["hrms_conflict"]
        slices["hrms_papers"] += int(item["hrms_conflict"] > 0)
        slices["missing_rxns"] += item["structure_missing"]
        slices["missing_papers"] += int(item["structure_missing"] > 0)
        slices["no_si_papers"] += int(not item["has_si"])
        slices["cards_papers"] += int(item["n_cards"] > 0)
        slices["total_synth_papers"] += int(item["is_total_synthesis"])

        totals["papers"] += 1
        totals["reactions"] += item["count"]
        totals["verified"] += item["verified"]
        totals["rejected"] += item["rejected"]
        totals["pending"] += item["pending"]
        totals["hrms_conflict"] += item["hrms_conflict"]
        totals["structure_missing"] += item["structure_missing"]

        fa = fam_acc.get(item["dipole_code"], fam_acc["other"])
        fa["paper_count"] += 1
        fa["reaction_count"] += item["count"]
        fa["verified"] += item["verified"]
        fa["rejected"] += item["rejected"]
        fa["pending"] += item["pending"]
        fa["hrms_conflict"] += item["hrms_conflict"]
        fa["done_papers"] += int(item["count"] > 0 and item["pending"] == 0)
        fa["fallback_count"] += int(item["dipole_source"] != "litscout")
        fa["total_synth_papers"] += int(item["is_total_synthesis"])

    out_projects = []
    for p in projects:
        acc = proj_acc[p["id"]]
        done = acc["verified"] + acc["rejected"]
        acc["progress_pct"] = round((done / acc["reaction_count"]) * 100, 1) if acc["reaction_count"] else 0.0
        out_projects.append(acc)

    families = []
    funnel = []
    for d in FAMILY_DEFS:
        fa = fam_acc[d["code"]]
        done = fa["verified"] + fa["rejected"]
        fa["progress_pct"] = round((done / fa["reaction_count"]) * 100, 1) if fa["reaction_count"] else 0.0
        fa["pool_pct"] = round((fa["paper_count"] / fa["pool_count"]) * 100, 1) if fa["pool_count"] else 0.0
        if fa["paper_count"] > 0:
            families.append(fa)
        if d["code"] in _FUNNEL_CODES and (fa["pool_count"] > 0 or fa["paper_count"] > 0):
            funnel.append({
                "code": fa["code"],
                "label": fa["short"],
                "tone": fa["tone"],
                "pool_count": fa["pool_count"],
                "lg_direct_count": fa["lg_direct_count"],
                "extracted_papers": fa["paper_count"],
                "done_papers": fa["done_papers"],
                "verified_rxns": fa["verified"],
                "total_rxns": fa["reaction_count"],
                "pool_pct": fa["pool_pct"],
            })

    return {
        "selected_project": selected_project,
        "projects": out_projects,
        "totals": totals,
        "slices": slices,
        "families": families,
        "funnel": funnel,
        "pool_source": bundle["pool_source"],
    }


def papers_list(
    root,
    *,
    project: str = "",
    bucket: str = "",
    dipole: str = "",
    slice_name: str = "",
    q: str = "",
    sort: str = "pending_first",
    claims: dict[str, Any] | None = None,
) -> dict[str, Any]:
    root_path = Path(root).resolve()
    projects = _load_projects_cfg(root_path)
    bundle = _load_bundle(root_path)
    meta = bundle["papers"]
    pstats, _ = adapter.queue_snapshot(root_path, include_rows=False)
    claims_map = claims if isinstance(claims, dict) else {}

    all_items = [_enrich_paper(ps, meta, projects, claims_map) for ps in pstats]
    query = (q or "").strip().lower()
    bk = (bucket or "").strip().upper()
    dp = (dipole or "").strip().lower()

    filtered = []
    for it in all_items:
        if project and it["project_id"] != project:
            continue
        if bk and it["bucket_code"] != bk:
            continue
        if dp and it["dipole_code"] != dp:
            continue
        if not _slice_matches_paper(it, slice_name):
            continue
        if query:
            hay = " ".join(str(it.get(k) or "") for k in ("paper_id", "title", "author", "journal", "doi", "year", "dipole_label")).lower()
            if query not in hay:
                continue
        filtered.append(it)

    if sort == "progress":
        filtered.sort(key=lambda x: (-x["progress_pct"], -x["pending"], x["paper_id"]))
    elif sort == "progress_asc":
        filtered.sort(key=lambda x: (x["progress_pct"], -x["pending"], x["paper_id"]))
    elif sort == "count":
        filtered.sort(key=lambda x: (-x["count"], x["paper_id"]))
    elif sort == "year_desc":
        filtered.sort(key=lambda x: (-(int(x["year"]) if x.get("year") else 0), x["paper_id"]))
    elif sort == "year_asc":
        filtered.sort(key=lambda x: (int(x["year"]) if x.get("year") else 9999, x["paper_id"]))
    elif sort == "paper_id":
        filtered.sort(key=lambda x: x["paper_id"])
    else:
        bk_rank = {"KEEP": 0, "A": 1, "B": 2, "C": 3, "D": 4}
        filtered.sort(key=lambda x: (
            1 if x["pending"] == 0 else 0,
            bk_rank.get(x["bucket_code"], 9),
            -x["pending"],
            x["paper_id"],
        ))

    return {
        "project": project,
        "bucket": bk,
        "dipole": dp,
        "slice": slice_name,
        "total": len(all_items),
        "count": len(filtered),
        "papers": filtered,
    }


def reactions_for_paper(
    root,
    *,
    paper: str = "",
    status: str = "all",
    light: str = "",
    tier: str = "",
    bucket: str = "",
    slice_name: str = "",
    group_tables: bool = True,
    sort: str = "paper",
    include_flat: bool = True,
) -> dict[str, Any]:
    root_path = Path(root).resolve()
    projects = _load_projects_cfg(root_path)
    bundle = _load_bundle(root_path)
    meta = bundle["papers"]
    pstats, raw_rows = adapter.queue_snapshot(root_path, paper=paper, include_rows=True)
    paper_info = None
    if paper:
        ps = next((x for x in pstats if x["paper_id"] == paper), None)
        if ps:
            paper_info = _enrich_paper(ps, meta, projects, {})

    bk = (bucket or "").strip().upper()
    filtered = []
    for r in raw_rows:
        if light and r.get("light") != light:
            continue
        if tier and r.get("provenance_tier") != tier:
            continue
        if bk and _bucket_code(str(r.get("audit_bucket") or "")) != bk:
            continue
        if not _row_matches_slice(r, slice_name):
            continue
        if not _status_matches(r, status):
            continue
        filtered.append(r)

    if sort == "light":
        rank = {"YELLOW": 0, "RED": 1, "GREEN": 2}
        filtered.sort(key=lambda r: (rank.get(r.get("light"), 9), *_row_sort_key(r)))
    else:
        filtered.sort(key=_row_sort_key)

    truncated = False
    max_cross = 500
    if not paper and len(filtered) > max_cross:
        filtered = filtered[:max_cross]
        truncated = True

    if paper and group_tables and sort != "light":
        groups, group_count = _fold_paper_rows(filtered)
    else:
        groups, group_count = [{"kind": "single", "item": r} for r in filtered], 0

    return {
        "paper": paper_info,
        "total": len(raw_rows),
        "count": len(filtered),
        "truncated": truncated,
        "group_count": group_count,
        "groups": groups,
        "reactions": filtered if include_flat else [],
    }
