"""ChemEx P4 real-VLM multi-agent pilot (W200, W2023, W440).

Run from the workspace root::

    .venv\\Scripts\\python.exe -m chemex.scripts.run_vlm_agent_pilot --papers W2007448868

The script is two-phase and resumable.  When a VLM request has no recorded
answer yet it writes the full request packet under ``<out>/<paper>/vlm/requests``
and exits with ``status='pending_vlm'``.  A DSH multimodal agent reads the
requested images, writes the response packet next to the request (see
``write_host_response``), and the same command is rerun.  Live OpenAI-compatible
endpoints are used automatically when ``CHEMEX_VLM_BASE_URL``/``CHEMEX_VLM_MODEL``
are configured and no recorded response exists.

Nothing is written to the production database or ``02_reactions`` tree.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path
from typing import Any, Mapping

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chemex import cache, candidates  # noqa: E402
from chemex.agent import candidate_bridge, ledger as ledger_mod  # noqa: E402
from chemex.agent import vlm_loop, vlm_prompts as P  # noqa: E402
from chemex.agent.navigator import DshSkillNavigator, build_pending_vlm_tasks  # noqa: E402
from chemex.agent.state import EvidenceRef, Hypothesis, SlotState, digest_of, to_jsonable, utc_now  # noqa: E402
from chemex.agent.vlm import (  # noqa: E402
    RESPONSE_SCHEMA, VLMGateway, VLMResponsePending, estimate_image_tokens,
    estimate_text_tokens, sha256_file,
)
from chemex.scripts.run_agent_pilot import _load_assets  # noqa: E402


DEFAULT_OUT = "_scratch/chemex_v2_p4_vlm/out"
P3_W200 = "_scratch/chemex_v2_p3_slim/e2e/W2007448868"
P3_W2023 = "_scratch/chemex_v2_p3_slim/e2e/W2023729038"
P2_W440_DB = "_scratch/chemex_v2_agent_eval/p1_5_p2_verify/round2/chemex.sqlite3"


def _now() -> str:
    return utc_now()


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(to_jsonable(data), ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")


def _read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return default


def _strip_private(value: Any) -> Any:
    """Drop volatile helper keys (e.g. _elapsed_ms) before persisting mappings."""
    if isinstance(value, dict):
        return {k: _strip_private(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, list):
        return [_strip_private(v) for v in value]
    return value


def _pending_info(exc: VLMResponsePending) -> dict[str, Any]:
    req = _read_json(Path(exc.request_path), {}) or {}
    return {"request_id": exc.request_id, "request_path": str(Path(exc.request_path).resolve()),
            "response_path": req.get("response_path"), "role": req.get("role"),
            "images": [i.get("path") for i in (req.get("images") or [])]}


def write_host_response(request_path: str | Path, data: Any, *,
                        provider: str = "dsh-subagent", model: str = "dsh-host-multimodal",
                        notes: str | None = None) -> str:
    """Wrap a DSH multimodal agent's JSON answer with request/digest provenance."""
    req = _read_json(Path(request_path), None)
    if not isinstance(req, dict):
        raise ValueError(f"not a request packet: {request_path}")
    if not isinstance(data, Mapping):
        raise ValueError("host response data must be a JSON object")
    out = {"schema": RESPONSE_SCHEMA, "request_id": req["request_id"],
           "request_digest": req["request_digest"], "provider": provider, "model": model,
           "ok": True, "data": dict(data), "notes": notes or ""}
    rp = Path(str(req["response_path"]))
    rp.parent.mkdir(parents=True, exist_ok=True)
    rp.write_text(json.dumps(out, ensure_ascii=False, indent=2, sort_keys=True), encoding="utf-8")
    return str(rp)


def _try_ask(gateway: VLMGateway, request_id: str, **kw: Any):
    try:
        return gateway.ask(request_id, **kw), None
    except VLMResponsePending as exc:
        return None, _pending_info(exc)


def _ensure_lowres_pages(assets: list[dict[str, Any]], out_dir: Path, *, zoom: float = 1.25) -> list[str]:
    paths: list[str] = []
    for a in assets:
        if str(a.get("doc_type") or "").casefold() != "main":
            continue
        pdf = str(a.get("_pdf_path") or "")
        doc_id = str(a.get("doc_id") or "main")
        for pg in a.get("pages") or []:
            p = int(pg.get("page") or 0)
            if p <= 0:
                continue
            out = out_dir / f"{doc_id}__p{p:02d}.png"
            if not out.is_file():
                w, h = float(pg.get("width") or 595.0), float(pg.get("height") or 842.0)
                cache.crop_region(pdf, p, [0.0, 0.0, w, h], out, padding=0.0, zoom=zoom)
            paths.append(str(out.resolve()))
    return paths


def _export_text_excerpts(assets: list[dict[str, Any]], *, out_dir: Path,
                          doc_types: tuple[str, ...] = ("main",), pages: set[int] | None = None) -> list[dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    excerpts: list[dict[str, Any]] = []
    for a in assets:
        if str(a.get("doc_type") or "").casefold() not in doc_types:
            continue
        doc_id = str(a.get("doc_id") or "")
        by_page: dict[int, list[str]] = {}
        for b in a.get("blocks") or []:
            try:
                p = int(b.get("page") or 0)
            except (TypeError, ValueError):
                continue
            if pages is not None and p not in pages:
                continue
            t = str(b.get("text") or "").strip()
            if t:
                by_page.setdefault(p, []).append(t)
        for p in sorted(by_page):
            text = "\n\n".join(by_page[p])
            (out_dir / f"{doc_id}__p{p:02d}.txt").write_text(text, encoding="utf-8")
            excerpts.append({"doc_id": doc_id, "page": p, "text": text})
    return excerpts


def _pages_by_doc(assets: list[dict[str, Any]]) -> dict[str, int]:
    return {str(a.get("doc_id")): int(a.get("page_count") or len(a.get("pages") or [])) for a in assets}


def _w200_product_labels(ledger: Any) -> list[str]:
    out = []
    for u in ledger.units:
        lab = u.context.get("product_label") or (u.labels[0] if u.labels else None)
        if lab:
            out.append(str(lab))
    return sorted(out, key=lambda x: (len(x), x))


def _w200_plan_units(ledger: Any) -> list[dict[str, Any]]:
    out = []
    for u in ledger.units:
        lab = u.context.get("product_label") or (u.labels[0] if u.labels else None)
        if not lab:
            continue
        out.append({"label": str(lab), "unit_uid": u.unit_uid, "page": u.context.get("page"),
                    "yield": u.slots.get("yield").value if u.slots.get("yield") else None,
                    "labels": list(u.labels)})
    return out


def _w200_crops(ledger: Any, out_dir: Path) -> list[dict[str, Any]]:
    """Copy the P3 high-res single-molecule crops into the P4 work tree."""
    crops = []
    src_dir = ROOT / P3_W200 / "crops"
    for u in ledger.units:
        lab = str(u.context.get("product_label") or (u.labels[0] if u.labels else ""))
        src = src_dir / f"{lab}.png"
        if not src.is_file():
            raise FileNotFoundError(f"missing W200 crop for {lab}: {src}")
        dst = out_dir / "agent2_crops" / f"{lab}.png"
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not dst.is_file():
            shutil.copyfile(src, dst)
        crops.append({"label": lab, "path": str(dst.resolve()), "page": u.context.get("page"),
                      "source": "P3.2 300-DPI table cell crop"})
    return crops


def _write_db_candidates(db_path: Path, ledger: Any) -> dict[str, Any]:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    try:
        candidates.ensure_candidate_schema(conn)
        return candidate_bridge.write_ledger_candidates(conn, ledger, ledger_id=ledger.ledger_id)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# W200 full loop
# ---------------------------------------------------------------------------
def run_w200(workspace: Path, out_root: Path, *, refresh_structure_cache: bool = False) -> dict[str, Any]:
    pid = "W2007448868"
    od = out_root / pid
    assets, manifest = _load_assets(pid)
    led = ledger_mod.build_paper_ledger(pid, assets)
    cache_policy = vlm_loop.invalidate_legacy_structure_cache(led, refresh=refresh_structure_cache)
    gw = VLMGateway.from_env(od / "vlm", responses_dir=od / "vlm" / "responses")
    pending: list[dict[str, Any]] = []
    page_paths = _ensure_lowres_pages(assets, od / "agent1_pages")
    summary = vlm_loop.ledger_summary(led)
    p1 = P.agent1_global_prompt(paper_id=pid, ledger_summary=summary, page_files=page_paths)
    r1, pend = _try_ask(gw, f"{pid}:agent1:global:r1", role="agent1_global", prompt=p1,
                        images=page_paths, schema=P.AGENT1_GLOBAL_SCHEMA,
                        metadata={"stage": "global_scan", "paper_id": pid})
    if pend:
        pending.append(pend)
    if r1 is not None:
        vlm_loop.apply_agent1_global(led, r1.data, pages_by_doc=_pages_by_doc(assets))

    excerpts = _export_text_excerpts(assets, out_dir=od / "texts", doc_types=("main",), pages={2, 3, 4, 5})
    p3 = P.agent3_prior_prompt(paper_id=pid, text_excerpts=excerpts, labels=_w200_product_labels(led))
    r3, pend = _try_ask(gw, f"{pid}:agent3:prior:r1", role="agent3_prior", prompt=p3,
                        images=[], schema=P.AGENT3_PRIOR_SCHEMA,
                        metadata={"stage": "text_prior", "paper_id": pid})
    if pend:
        pending.append(pend)
    prior_applied = None
    if r3 is not None:
        prior_applied = vlm_loop.apply_agent3_prior(led, r3.data, text_excerpts=excerpts)

    # Resolve deterministic family/table conditions before the structure loop
    # (the P1 diffusion engine normally does this in _prepare_unit).  This is
    # done *after* Agent 1's global request so its low-res scan prompt/cache is
    # independent of later condition-state changes.  Without this step W200
    # would carry a required conditions slot in state=missing.
    from chemex.agent.diffusion import footnote_safety_check, resolve_condition_inheritance
    _fam_by_uid = {f.family_uid: f for f in led.families}
    for _u in led.units:
        _fam = _fam_by_uid.get(_u.family_uid)
        _u.context.setdefault("has_si", any(str(a.get("doc_type") or "").casefold() == "si" for a in assets))
        _u.context.setdefault("doc_id", _fam.doc_id if _fam else None)
        if not _u.footnote_refs and _fam is not None:
            _u.footnote_refs = list(_fam.footnotes or [])
        _fs = footnote_safety_check(_u, _fam)
        _u.context["footnote_safety"] = _fs
        resolve_condition_inheritance(_u, _fam)

    proposals: list[dict[str, Any]] = []
    plan_resp = None
    if r1 is not None and r3 is not None:
        crops = _w200_crops(led, od)
        plan_prompt = P.agent2_plan_prompt(paper_id=pid, unit_summary=_w200_plan_units(led),
                                           agent3_prior=r3.data,
                                           agent1_global=led.metadata.get("agent1_global") or {},
                                           crops=crops)
        plan_resp, pend = _try_ask(gw, f"{pid}:agent2:plan:r1", role="agent2_plan", prompt=plan_prompt,
                                   images=[c["path"] for c in crops], schema=P.AGENT2_PLAN_SCHEMA,
                                   metadata={"stage": "structure_plan", "paper_id": pid})
        if pend:
            pending.append(pend)
        if plan_resp is not None:
            proposals = list((plan_resp.data or {}).get("proposals") or [])
            _write_json(od / "agent2_plan.json", plan_resp.data)

    loop_summary = None
    tools = None
    if proposals:
        tools = vlm_loop.ToolCLI(workspace, od / "tools", cache_db=ROOT / "_scratch" / "chemex_v2_p3_slim" / "tool_cache.sqlite3")
        pdf_paths = {str(a.get("doc_id")): a.get("_pdf_path") for a in assets if a.get("_pdf_path")}
        loop = vlm_loop.StructureLoop(led, gateway=gw, tools=tools, out_dir=od, pdf_paths=pdf_paths,
                                      refresh_structure_cache=refresh_structure_cache)
        try:
            loop_summary = loop.run(proposals)
        except VLMResponsePending as exc:
            pending.append(_pending_info(exc)); loop_summary = None
        except Exception as exc:
            _write_json(od / "error.json", {"stage": "structure_loop", "error": f"{type(exc).__name__}: {exc}"})
            raise
        _write_json(od / "structure_loop_summary.json", loop_summary or {})

    # P5 reactant stage: apply grounded shared-scheme reactants + per-row
    # substrate proposals when the Agent 2 plan supplies them (OPSIN / template
    # graft / OCSR -> Ketcher+review -> verify-chem product>>reactants), else
    # upgrade reactant_structure to a required MISSING slot with gap codes.
    reactant_summary = None
    if loop_summary is not None:
        plan_data = plan_resp.data if plan_resp is not None and isinstance(plan_resp.data, Mapping) else {}
        reactant_proposals = plan_data.get("reactant_proposals") if isinstance(plan_data, Mapping) else None
        if reactant_proposals is None and isinstance(plan_data, Mapping):
            reactant_proposals = plan_data.get("reactants")
        if reactant_proposals and tools is not None:
            reactant_summary = vlm_loop.apply_reactant_proposals(
                led, reactant_proposals, tools=tools, gateway=gw, out_dir=od)
        else:
            reactant_summary = vlm_loop.build_reactant_structure_slots(led)
        _write_json(od / "reactant_summary.json", reactant_summary)

    audit_applied = None
    audit_done = False
    if loop_summary is not None:
        final_summary = vlm_loop.ledger_summary(led)
        pa = P.agent1_audit_prompt(paper_id=pid, ledger_summary=final_summary)
        ra, pend = _try_ask(gw, f"{pid}:agent1:audit:r1", role="agent1_audit", prompt=pa,
                            images=[], schema=P.AGENT1_AUDIT_SCHEMA,
                            metadata={"stage": "final_audit", "paper_id": pid})
        if pend:
            pending.append(pend)
        if ra is not None:
            audit_applied = vlm_loop.apply_agent1_audit(led, ra.data); audit_done = True

    # token accounting is paper-level: batch visual reviews span several units,
    # so per-unit attribution would be fake precision.
    usage = gw.summary()
    led.token_usage = {"totals": usage["totals"], "by_role": usage["by_role"],
                       "by_model": usage["by_model"], "source": "vlm/token_usage.jsonl",
                       "attribution": "paper-level"}
    for u in led.units:
        u.token_usage = {"paper_total_tokens": usage["totals"].get("total_tokens", 0),
                         "attribution": "paper-level; batch review/repair calls cover multiple units"}

    _write_json(od / "ledger.json", {"ledger": led.to_dict(), "summary": vlm_loop.ledger_summary(led)})
    _write_json(od / "token_usage.json", usage)
    pending_refresh = vlm_loop.pending_structure_refresh(led)
    if pending_refresh:
        status = "pending_structure_refresh"
    elif pending:
        status = "pending_vlm"
    else:
        status = "complete"
    result = {"paper_id": pid, "status": status,
              "pending_vlm": pending, "pending_count": len(pending), "loop": loop_summary,
              "refresh_structure_cache": bool(refresh_structure_cache),
              "pending_structure_refresh": pending_refresh,
              "legacy_structure_cache": cache_policy,
              "reactant_summary": reactant_summary,
              "prior_applied": prior_applied, "audit_applied": audit_applied,
              "token_usage": usage["totals"], "roles": usage["by_role"],
              "proposals": len(proposals)}
    if not pending and loop_summary is not None and not pending_refresh:
        _write_json(od / "ledger_final.json", led.to_dict())
        db = out_root / "p4_vlm.sqlite3"
        bridge = _write_db_candidates(db, led)
        result["db"] = str(db.resolve()); result["candidate_bridge"] = bridge
        result["status"] = "complete"
    _write_json(od / "result.json", result)
    return result


# ---------------------------------------------------------------------------
# W2023 image-table unblocking (Agent 1 + Agent 2 table read + P3 structure seed)
# ---------------------------------------------------------------------------
def _w2023_entity_key(table_id: str, entry: Any) -> str:
    try:
        return f"T1-{int(str(entry)):02d}" if str(table_id) == "table-001" else f"T2-{int(str(entry)):02d}"
    except (TypeError, ValueError):
        return f"{table_id}-{entry}"


def _seed_w2023_cached_structures(led: Any, od: Path, workspace: Path, *,
                                   refresh_structure_cache: bool = False) -> dict[str, Any]:
    """Attach the already verified P3 OCSR+HRMS structures to the newly VLM-read rows.

    P4's contribution on W2023 is the previously blocked image-table layer: real
    Agent 1 scan + real Agent 2 table read -> 16 ledger rows.  Structural OCSR for
    these 16 cells was done in P3 and is carried forward as a cache (not re-claimed
    as a P4 VLM structure solve); every carried row keeps its original evidence.
    """
    p3_dir = ROOT / P3_W2023 / "units"
    by_key: dict[tuple[str, str], tuple[dict[str, Any], str]] = {}
    for f in sorted(p3_dir.glob("W2023729038-*.json")):
        d = _read_json(f, None)
        if not isinstance(d, dict):
            continue
        m = d.get("mapping") or {}
        # P3 Table 2 entries are written as '1 (row 1)' etc.; normalise to the
        # leading ordinal so they align with the VLM table reader's row order.
        mm = re.match(r"\s*(\d+)", str(m.get("entry") or ""))
        entry_norm = mm.group(1) if mm else str(m.get("entry") or "").strip()
        by_key[(str(m.get("table_id") or ""), entry_norm)] = (d, f.name)
    # Current P4 gate: recompute ALL 16 HRMS checks with the electron-corrected
    # check-hrms in one batch.  The P3 cache used the old no-electron convention;
    # in particular T1-01 was -5.807 ppm / MISMATCH then, but -4.027 ppm / MATCH
    # now.  Do not propagate the stale P3 status.
    hrms_items: list[dict[str, Any]] = []
    for _u in led.units:
        if not _u.context.get("vlm_origin"):
            continue
        _ti = str(_u.context.get("table_id") or "")
        _en = str(_u.context.get("entry_raw") or _u.context.get("entry") or "")
        _ek = _w2023_entity_key(_ti, _en)
        _item = by_key.get((_ti, _en)) or by_key.get((_ti, str(int(_en)) if _en.isdigit() else _en))
        if _item is None:
            continue
        _p3, _ = _item
        _m = _p3.get("mapping") or {}
        _smi = _p3.get("product_smiles")
        _hr = _m.get("hrms") or {}
        if _smi and _hr.get("observed_mz") is not None:
            _it = {"id": _ek, "smiles": _smi, "observed_mz": _hr.get("observed_mz"),
                   "adduct": _hr.get("adduct") or "[M+H]+"}
            if _hr.get("observed_formula"):
                _it["observed_formula"] = _hr["observed_formula"]
            if _hr.get("ppm_tol") is not None:
                _it["ppm_tol"] = _hr["ppm_tol"]
            hrms_items.append(_it)
    hrms_now: dict[str, dict[str, Any]] = {}
    if hrms_items:
        _payload = vlm_loop.ToolCLI(workspace, od / "tools",
                                    cache_db=od / "tools" / "tool_cache.sqlite3").check_hrms(hrms_items)
        for _row in _payload.get("results") or []:
            if isinstance(_row, dict) and _row.get("ok") and isinstance(_row.get("data"), dict):
                hrms_now[str(_row.get("id"))] = dict(_row["data"])
    seeded = 0; skipped = 0; rows = []
    for u in led.units:
        if not u.context.get("vlm_origin"):
            continue
        ti, en = str(u.context.get("table_id") or ""), str(u.context.get("entry_raw") or u.context.get("entry") or "")
        ek = _w2023_entity_key(ti, en)
        u.context["entity_label"] = ek
        p3_item = by_key.get((ti, en)) or by_key.get((ti, str(int(en)) if en.isdigit() else en))
        if p3_item is None:
            skipped += 1; rows.append({"entity": ek, "seeded": False, "reason": "NO_P3_CACHE"}); continue
        p3, p3_name = p3_item
        m = p3.get("mapping") or {}
        smi = p3.get("product_smiles")
        if not smi:
            skipped += 1; rows.append({"entity": ek, "seeded": False, "reason": "NO_P3_SMILES"}); continue
        ev_ids = []
        existing = {(e.doc_id, e.page, re.sub(r"\s+", " ", str(e.quote or "")).strip()) for e in u.evidence}
        for raw_ev in p3.get("evidence_refs") or []:
            if not isinstance(raw_ev, dict):
                continue
            bbox = raw_ev.get("bbox") or raw_ev.get("bbox_pdf_points")
            evd = {"doc_id": raw_ev.get("doc_id"), "page": raw_ev.get("page"),
                   "bbox_pdf_points": bbox, "quote": raw_ev.get("quote"),
                   "field_path": raw_ev.get("field_path"), "source": "p3_cached_evidence"}
            try:
                ev = EvidenceRef.from_dict(evd)
            except Exception:
                continue
            key = (ev.doc_id, ev.page, re.sub(r"\s+", " ", str(ev.quote or "")).strip())
            if key in existing:
                continue
            existing.add(key); u.evidence.append(ev); ev_ids.append(ev.evidence_id)
        ev_ids = sorted(set(ev_ids) | {e.evidence_id for e in u.evidence if e.evidence_id})
        hr_old = dict(m.get("hrms") or {})
        hr = dict(hrms_now.get(ek) or hr_old)
        mism = str(hr.get("status") or "MISMATCH").upper() != "MATCH"
        u.hrms_target = {"observed_mz": hr.get("observed_mz"), "adduct": hr.get("adduct"),
                         "observed_formula": hr.get("observed_formula"), "ppm_tol": hr.get("ppm_tol", 5.0),
                         "source": "p3_cached_observed; P4 electron-corrected check-hrms"}
        u.set_slot("product_structure", [smi], state="conflict" if mism else "verified", required=True,
                   evidence_ids=ev_ids, updated_by="P3_CACHE_OCSR_SEED")
        u.set_slot("hrms", {"label": ek, "status": hr.get("status"), "observed_formula": hr.get("observed_formula"),
                            "candidate_ion_formula": hr.get("calc_formula"), "delta_da": hr.get("delta_da"),
                            "delta_ppm": hr.get("delta_ppm"), "observed_mz": hr.get("observed_mz"),
                            "calc_mz": hr.get("calc_mz"), "adduct": hr.get("adduct"),
                            "review_packet": bool(mism)},
                   state="conflict" if mism else "verified", required=True, evidence_ids=ev_ids,
                   updated_by="P4_CHECK_HRMS", blockers=["MISMATCH"] if mism else [])
        cond = m.get("conditions")
        if isinstance(cond, dict) and cond:
            u.set_slot("conditions", dict(cond), state="verified", required=True, evidence_ids=ev_ids,
                       updated_by="P3_CACHE_CONDITIONS")
            u.context["condition_inheritance"] = {"resolved": dict(cond), "source": "P3 cached conditions",
                                                  "provenance": "p3_cache"}
        # Cross-run check of the two VLM table reads: current Agent 2 table
        # transcript vs the P3 transcript for the same row.  Only a matching
        # value is promoted; a disagreement stays a conflict.
        yslot = u.slots.get("yield")
        yval = None
        if yslot is not None and isinstance(yslot.value, dict):
            yval = yslot.value.get("value")
        try:
            p3_y = float(m.get("yield_percent")) if m.get("yield_percent") is not None else None
        except (TypeError, ValueError):
            p3_y = None
        yield_ok = (p3_y is not None and yval is not None and abs(float(yval) - p3_y) < 1e-6)
        if yield_ok and yslot is not None:
            yslot.state = SlotState.VERIFIED
            yslot.blockers = []
            yslot.updated_by = "P3_CACHE_YIELD_CROSSCHECK"
            yslot.evidence_ids = sorted(set(list(yslot.evidence_ids or []) + ev_ids))
        elif yslot is not None:
            yslot.state = SlotState.CONFLICT
            yslot.blockers = ["YIELD_CROSSCHECK_MISMATCH"]
            mism = True
        aslot = u.slots.get("anchor")
        if aslot is not None:
            aslot.state = SlotState.VERIFIED
            aslot.blockers = []
            aslot.updated_by = "P3_CACHE_ROW_CROSSCHECK"
            aslot.evidence_ids = sorted(set(list(aslot.evidence_ids or []) + ev_ids))
        u.context["structure_source"] = "ocsr+verify-chem (P3 cache)"
        u.context["p4_seed"] = {"source": "P3 e2e cached OCSR+verify", "compare_image": None,
                                "note": "structure not re-solved by P4 VLM loop; table layer is new; HRMS re-checked by P4 electron-corrected check-hrms"}
        u.context["p3_mapping"] = {"entry": m.get("entry"), "yield_raw": m.get("yield_raw"),
                                   "conditions": cond, "review_reason": m.get("review_reason"),
                                   "conflicts": m.get("conflicts"), "gap_codes": m.get("gap_codes"),
                                   "p3_hrms_old": hr_old}
        u.context["compare_image"] = None
        u.context["warnings"] = list(u.context.get("warnings") or [])
        hyp = Hypothesis(hypothesis_id="hyp-" + digest_of([u.unit_uid, "p3cache", smi]),
                         smiles=smi, role="product", origin="p3_cache_ocsr",
                         status="needs_review" if mism else "verified",
                         formula=(m.get("verify") or {}).get("formula") or hr.get("neutral_formula"),
                         observed_formula=hr.get("observed_formula"), delta_da=hr.get("delta_da"),
                         delta_ppm=hr.get("delta_ppm"), evidence_ids=ev_ids,
                         detail={"source": "P3 cache", "compare_image": None})
        u.add_hypothesis(hyp)
        if mism:
            u.status = "needs_review"; u.stop_reason = "needs_review:HRMS_MISMATCH"
            u.context["review_stop_reason"] = u.stop_reason
            u.review_packet = {
                "schema": "chemex.agent.review-packet.v4", "unit_uid": u.unit_uid,
                "paper_id": u.paper_id, "label": ek, "review_status": "needs_review",
                "reason": "HRMS_MISMATCH", "candidate_smiles": smi,
                "hrms_result": dict(hr), "hrms_target": dict(u.hrms_target),
                "compare_image": None, "p3_conflict": m.get("conflict"),
                "questions": ["SI printed calcd formula/mz vs candidate: confirm electron-mass convention and formula assignment."],
            }
        else:
            u.status = "converged"; u.stop_reason = "no_action"
        seeded += 1
        rows.append({"entity": ek, "seeded": True, "smiles": smi, "hrms_status": hr.get("status"),
                     "delta_ppm": hr.get("delta_ppm"), "old_p3_hrms_status": p3.get("hrms_status"),
                     "status": u.status, "evidence_added": len(ev_ids), "from": str(p3_name)})
    # P5 legacy-cache policy.  Default (refresh_structure_cache=False) keeps the
    # P4 behaviour: the P3 OCSR seed is carried forward with explicit P3-cache
    # provenance.  With --no-legacy-structure-cache the same helper the skill
    # state machine calls invalidates every cached product_structure (required
    # MISSING + LEGACY_STRUCTURE_CACHE_INVALIDATED), clears structure_source,
    # marks the P3 hypotheses stale, resets HRMS to TENTATIVE and queues the
    # units in ledger.metadata["pending_structure_refresh"] for a fresh solve.
    cache_policy = vlm_loop.invalidate_legacy_structure_cache(led, refresh=refresh_structure_cache)
    pending_items = vlm_loop.pending_structure_refresh(led)
    report = {"seeded": seeded, "skipped": skipped, "rows": rows,
              "refresh_structure_cache": bool(refresh_structure_cache),
              "cache_policy": cache_policy,
              "pending_structure_refresh": [p["label"] for p in pending_items]}
    _write_json(od / "w2023_seed_report.json", report)
    return {**report, "pending_structure_refresh_items": pending_items}


def run_w2023(workspace: Path, out_root: Path, *, refresh_structure_cache: bool = False) -> dict[str, Any]:
    pid = "W2023729038"
    od = out_root / pid
    assets, manifest = _load_assets(pid)
    led = ledger_mod.build_paper_ledger(pid, assets)
    gw = VLMGateway.from_env(od / "vlm", responses_dir=od / "vlm" / "responses")
    pending: list[dict[str, Any]] = []
    page_paths = _ensure_lowres_pages(assets, od / "agent1_pages")
    p1 = P.agent1_global_prompt(paper_id=pid, ledger_summary=vlm_loop.ledger_summary(led), page_files=page_paths)
    r1, pend = _try_ask(gw, f"{pid}:agent1:global:r1", role="agent1_global", prompt=p1,
                        images=page_paths, schema=P.AGENT1_GLOBAL_SCHEMA,
                        metadata={"stage": "global_scan", "paper_id": pid})
    if pend: pending.append(pend)
    if r1 is not None:
        vlm_loop.apply_agent1_global(led, r1.data, pages_by_doc=_pages_by_doc(assets))

    tasks = build_pending_vlm_tasks(led, assets, od)
    table_responses: dict[str, dict[str, Any]] = {}
    for task in tasks:
        tid = str(task.get("task_id") or "")
        prompt = P.agent2_table_prompt(task=task)
        resp, pend = _try_ask(gw, f"{pid}:agent2:table:{task.get('table_id')}", role="agent2_table",
                              prompt=prompt, images=[str(task.get("crop_path"))],
                              schema=P.AGENT2_TABLE_SCHEMA,
                              metadata={"task_id": tid, "table_id": task.get("table_id"), "page": task.get("page")})
        if pend: pending.append(pend); continue
        data = resp.data if isinstance(resp.data, dict) else {}
        data["task_id"] = tid
        table_responses[tid] = data
        # Persist the Skill-compatible result so DshSkillNavigator performs its
        # own strict schema / banned-field / grounding validation before attach.
        sk = od / "skill_results"; sk.mkdir(parents=True, exist_ok=True)
        (sk / f"{tid}.json").write_text(json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2), encoding="utf-8")

    intake = None
    seed_info = None
    if not pending and tasks:
        nav = DshSkillNavigator(od / "skill_results", tasks=tasks)
        intake = nav.consume(led, assets)
        _write_json(od / "vlm_intake.json", intake)
        if intake.get("consumed") == len(tasks):
            # W2023 pilot scope is the 16 image-table rows; scheme placeholders
            # are kept out of the candidate write so the count stays comparable
            # with the P3 baseline (16 rows).
            led.units = [u for u in led.units if u.context.get("vlm_origin")]
            seed_info = _seed_w2023_cached_structures(led, od, workspace,
                                                       refresh_structure_cache=refresh_structure_cache)
            for u in led.units:
                u.anchor_map = vlm_loop.build_anchor_map(led).get(vlm_loop._unit_label(u) or "", {})

    reactant_summary = None
    if seed_info is not None:
        # W2023 has no reactant proposals from the image-table layer yet:
        # upgrade reactant_structure to required MISSING with gap codes so the
        # gap is explicit and the skill state machine can dispatch shared /
        # per-row reactant proposals (apply_reactant_proposals) next.
        reactant_summary = vlm_loop.build_reactant_structure_slots(led)
        _write_json(od / "reactant_summary.json", reactant_summary)

    audit_applied = None
    if seed_info is not None:
        pa = P.agent1_audit_prompt(paper_id=pid, ledger_summary=vlm_loop.ledger_summary(led))
        ra, pend = _try_ask(gw, f"{pid}:agent1:audit:r1", role="agent1_audit", prompt=pa,
                            images=[], schema=P.AGENT1_AUDIT_SCHEMA,
                            metadata={"stage": "final_audit", "paper_id": pid})
        if pend: pending.append(pend)
        if ra is not None:
            audit_applied = vlm_loop.apply_agent1_audit(led, ra.data)

    usage = gw.summary()
    led.token_usage = {"totals": usage["totals"], "by_role": usage["by_role"], "by_model": usage["by_model"],
                       "source": "vlm/token_usage.jsonl", "attribution": "paper-level"}
    for u in led.units:
        u.token_usage = {"paper_total_tokens": usage["totals"].get("total_tokens", 0),
                         "attribution": "paper-level; batch review/repair calls cover multiple units"}
    _write_json(od / "ledger.json", {"ledger": led.to_dict(), "summary": vlm_loop.ledger_summary(led)})
    _write_json(od / "token_usage.json", usage)
    pending_refresh = (seed_info or {}).get("pending_structure_refresh_items") or []
    if pending_refresh:
        status = "pending_structure_refresh"
    elif pending:
        status = "pending_vlm"
    elif seed_info:
        status = "complete"
    else:
        status = "partial"
    result = {"paper_id": pid, "status": status,
              "pending_vlm": pending, "pending_count": len(pending), "tables_expected": len(tasks),
              "refresh_structure_cache": bool(refresh_structure_cache),
              "pending_structure_refresh": pending_refresh,
              "legacy_structure_cache": (seed_info or {}).get("cache_policy"),
              "reactant_summary": reactant_summary,
              "intake": {k: intake.get(k) for k in ("consumed", "pending", "rejected", "warnings", "per_table")}
              if isinstance(intake, dict) else None,
              "seed": seed_info, "audit_applied": audit_applied, "token_usage": usage["totals"],
              "roles": usage["by_role"]}
    if not pending and seed_info is not None and not pending_refresh:
        _write_json(od / "ledger_final.json", led.to_dict())
        db = out_root / "p4_vlm.sqlite3"
        bridge = _write_db_candidates(db, led)
        result["db"] = str(db.resolve()); result["candidate_bridge"] = bridge
        result["status"] = "complete"
    _write_json(od / "result.json", result)
    return result


# ---------------------------------------------------------------------------
# W440 focused conflict audit (3ae / 3oi)
# ---------------------------------------------------------------------------
def _w440_cached_ledger() -> dict[str, Any]:
    path = ROOT / "_scratch/chemex_v2_agent_eval/p1_5_p2_verify/round2/ledgers/W4401793206.json"
    d = _read_json(path, None)
    if not isinstance(d, dict) or not isinstance(d.get("ledger"), dict):
        raise FileNotFoundError(f"W440 cached P2 ledger not found: {path}")
    return d["ledger"]


def _w440_base_summary(led: dict[str, Any]) -> dict[str, Any]:
    focus = []
    for u in led.get("units") or []:
        if not any(x in (u.get("labels") or []) for x in ("3ae", "3oi")):
            continue
        slots = u.get("slots") or {}
        required = [k for k, v in slots.items() if v.get("required")]
        missing = sorted(k for k in required if slots[k].get("state") in {"missing", "tentative", "conflict"})
        ps = slots.get("product_structure") or {}
        hr = slots.get("hrms") or {}
        focus.append({"label": (u.get("labels") or [""])[0], "labels": list(u.get("labels") or []),
                      "unit_uid": u.get("unit_uid"), "status": u.get("status"), "stop_reason": u.get("stop_reason"),
                      "missing_slots": missing, "round_id": int(u.get("round_id") or 1),
                      "repair_count": int(u.get("repair_count") or 0),
                      "blockers": sorted({b for v in slots.values() for b in (v.get("blockers") or [])}),
                      "product_structure_state": ps.get("state"), "product_smiles": (ps.get("value") or [None])[0],
                      "hrms_state": hr.get("state"),
                      "hrms_status": (hr.get("value") or {}).get("status") if isinstance(hr.get("value"), dict) else None,
                      "hrms_value": hr.get("value"), "review_packet": u.get("review_packet"),
                      "compare_image": (u.get("context") or {}).get("compare_image"),
                      "structure_source": (u.get("context") or {}).get("structure_source")})
    return {"paper_id": "W4401793206", "source": "cached P2 ledger (round2)",
            "scope": "focused hard-case audit only: 3ae MATCH control + 3oi formula conflict",
            "families": [], "tables": [], "units": focus,
            "counts": {"units": len(focus), "status": {s: sum(1 for x in focus if x["status"] == s)
                                                        for s in sorted({x["status"] for x in focus})},
                       "missing_slots": sorted({m for x in focus for m in x["missing_slots"]}),
                       "hrms_conflicts": sum(1 for x in focus if x["hrms_status"] == "MISMATCH")}}


def run_w440(workspace: Path, out_root: Path, *, refresh_structure_cache: bool = False) -> dict[str, Any]:
    pid = "W4401793206"
    od = out_root / pid
    assets, manifest = _load_assets(pid)
    gw = VLMGateway.from_env(od / "vlm", responses_dir=od / "vlm" / "responses")
    pending: list[dict[str, Any]] = []
    base_led = _w440_cached_ledger()
    base_summary = _w440_base_summary(base_led)

    excerpts = _export_text_excerpts(assets, out_dir=od / "texts", doc_types=("si",), pages={4, 16})
    p3 = P.agent3_prior_prompt(paper_id=pid, text_excerpts=excerpts, labels=["3ae", "3oi"])
    r3, pend = _try_ask(gw, f"{pid}:agent3:prior:r1", role="agent3_prior", prompt=p3,
                        images=[], schema=P.AGENT3_PRIOR_SCHEMA,
                        metadata={"stage": "text_prior_focus", "paper_id": pid})
    if pend:
        pending.append(pend)

    prior = None
    hrms_check = None
    if r3 is not None:
        prior = dict(r3.data or {})
        by_label = {str(h.get("label")): h for h in (prior.get("hrms") or []) if isinstance(h, dict)}
        items = []
        for u in base_summary["units"]:
            h = by_label.get(u["label"])
            smi = u.get("product_smiles")
            if not h or not smi:
                continue
            it = {"id": u["label"], "smiles": smi, "observed_mz": h.get("observed_mz"),
                  "adduct": h.get("adduct") or "[M+H]+"}
            if h.get("observed_formula"):
                it["observed_formula"] = h["observed_formula"]
            if h.get("ppm_tol") is not None:
                it["ppm_tol"] = h["ppm_tol"]
            items.append(it)
        if items:
            tools = vlm_loop.ToolCLI(workspace, od / "tools",
                                     cache_db=od / "tools" / "tool_cache.sqlite3")
            hrms_check = tools.check_hrms(items)
        _write_json(od / "agent3_prior.json", prior)

    audit = None
    audit_applied = None
    if r3 is not None:
        summary = dict(base_summary)
        if hrms_check:
            rows = {str(x.get("id")): x for x in hrms_check.get("results") or []}
            for u in summary["units"]:
                row = rows.get(u["label"])
                if row and row.get("ok"):
                    d = row.get("data") or {}
                    u = dict(u)
                    u["deterministic_hrms_gate"] = d
                    u["hrms_status"] = d.get("status")
                    # mutate copied item in summary
                    for i, x in enumerate(summary["units"]):
                        if x["label"] == u["label"]:
                            summary["units"][i] = u
                            break
            summary["counts"]["hrms_conflicts"] = sum(1 for x in summary["units"] if x.get("hrms_status") == "MISMATCH")
        pa = P.agent1_audit_prompt(paper_id=pid, ledger_summary=summary)
        ra, pend = _try_ask(gw, f"{pid}:agent1:audit:r1", role="agent1_audit", prompt=pa,
                            images=[], schema=P.AGENT1_AUDIT_SCHEMA,
                            metadata={"stage": "focus_audit", "paper_id": pid})
        if pend:
            pending.append(pend)
        elif ra is not None:
            audit = dict(ra.data or {})
            audit_applied = {"findings": len(audit.get("findings") or []),
                             "dispatch": len(audit.get("dispatch") or [])}
            _write_json(od / "agent1_audit.json", audit)

    usage = gw.summary()
    _write_json(od / "token_usage.json", usage)
    _write_json(od / "final_summary.json", {"base": base_summary, "agent3_prior": prior,
                                             "hrms_check": hrms_check, "agent1_audit": audit})
    # W440 has no fresh structure-solve stage in P4: its two focus rows are a
    # cached P2 snapshot import.  With --no-legacy-structure-cache the cached
    # rows must not be imported as candidates; report them as pending refresh.
    pending_refresh: list[dict[str, Any]] = []
    cache_policy = None
    if refresh_structure_cache:
        pending_refresh = [{"unit_uid": u.get("unit_uid"), "label": u.get("label"),
                            "reason": vlm_loop.LEGACY_STRUCTURE_REFRESH_BLOCKER,
                            "stale_smiles": [u.get("product_smiles")] if u.get("product_smiles") else [],
                            "previous_structure_source": u.get("structure_source")}
                           for u in base_summary["units"]]
        cache_policy = {"schema": vlm_loop.SCHEMA_STRUCTURE_CACHE, "refresh_requested": True,
                        "policy": "refresh", "legacy_units": [{"label": u["label"]} for u in pending_refresh],
                        "invalidated": [], "already_invalidated": [],
                        "pending": [u["label"] for u in pending_refresh]}
    if pending_refresh:
        status = "pending_structure_refresh"
    elif pending:
        status = "pending_vlm"
    elif audit is not None:
        status = "complete"
    else:
        status = "partial"
    result = {"paper_id": pid, "status": status,
              "pending_vlm": pending, "pending_count": len(pending),
              "refresh_structure_cache": bool(refresh_structure_cache),
              "pending_structure_refresh": pending_refresh,
              "legacy_structure_cache": cache_policy,
              "hrms_check": hrms_check, "agent1_audit": audit, "audit_applied": audit_applied,
              "token_usage": usage["totals"], "roles": usage["by_role"]}
    if not pending and audit is not None and not pending_refresh:
        # Import only the two audited focus rows from the cached P2 candidate DB
        # into the P4 isolated DB; their structures are not re-solved or
        # re-claimed as P4 VLM output.
        db = out_root / "p4_vlm.sqlite3"
        db.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(db)); candidates.ensure_candidate_schema(conn)
        try:
            conn.execute("ATTACH DATABASE ? AS olddb", (str((ROOT / P2_W440_DB).resolve()),))
            rows = conn.execute("SELECT * FROM olddb.structure_candidates WHERE paper_id=? AND reaction_id IN ('RXN-189090','RXN-481013')", (pid,)).fetchall()
            cols = [r[1] for r in conn.execute("PRAGMA table_info(structure_candidates)")]
            imported = []
            for row in rows:
                rd = dict(zip(cols, row))
                m = json.loads(rd.get("mapping_json") or "{}")
                this_label = (m.get("labels") or [None])[0]
                hc_this = None
                if hrms_check:
                    hc_this = {**hrms_check, "results": [r for r in (hrms_check.get("results") or [])
                                                              if r.get("id") == this_label]}
                m["p4_audit"] = {"source": "cached P2 candidate row; P4 focused VLM audit only",
                                  "agent3_prior": {"iupac": [x for x in (prior.get("iupac") if prior else [])
                                                                 if x.get("label") == this_label],
                                                   "hrms": [x for x in (prior.get("hrms") if prior else [])
                                                            if x.get("label") == this_label]},
                                  "hrms_check": _strip_private(hc_this), "agent1_audit": audit,
                                  "note": "no new structure solve in P4; status unchanged by audit"}
                rd["mapping_json"] = json.dumps(m, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                conn.execute("INSERT OR REPLACE INTO structure_candidates(" + ",".join(cols) + ") VALUES(" + ",".join("?" for _ in cols) + ")", [rd.get(c) for c in cols])
                imported.append(rd.get("candidate_id"))
            conn.commit()
            conn.execute("DETACH DATABASE olddb")
            result["cached_focus_imported"] = imported
            result["db"] = str(db.resolve())
        finally:
            conn.close()
    _write_json(od / "result.json", result)
    return result


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--workspace", default=str(ROOT))
    ap.add_argument("--out-dir", default=DEFAULT_OUT)
    ap.add_argument("--papers", nargs="+", default=["W2007448868"],
                    choices=["W2007448868", "W2023729038", "W4401793206"])
    ap.add_argument("--write-response", help="write a host response for a request packet")
    ap.add_argument("--data-file", help="JSON data file for --write-response")
    ap.add_argument("--notes", default="")
    ap.add_argument("--no-legacy-structure-cache", dest="legacy_structure_cache", action="store_false", default=True,
                    help="Do not reuse legacy cached P3/P2 product structures; invalidate them and schedule a fresh structure solve.")
    ap.add_argument("--refresh-structure-cache", dest="legacy_structure_cache", action="store_false",
                    help="Alias for --no-legacy-structure-cache.")
    args = ap.parse_args(argv)
    if args.write_response:
        data = _read_json(Path(args.data_file), None) if args.data_file else None
        if data is None:
            raise SystemExit("--data-file with JSON object required")
        print(write_host_response(args.write_response, data, notes=args.notes))
        return 0
    workspace = Path(args.workspace).resolve()
    out_root = (workspace / args.out_dir).resolve() if not Path(args.out_dir).is_absolute() else Path(args.out_dir).resolve()
    out_root.mkdir(parents=True, exist_ok=True)
    refresh_structure_cache = not args.legacy_structure_cache
    results = []
    for pid in args.papers:
        if pid == "W2007448868":
            r = run_w200(workspace, out_root, refresh_structure_cache=refresh_structure_cache)
        elif pid == "W2023729038":
            r = run_w2023(workspace, out_root, refresh_structure_cache=refresh_structure_cache)
        elif pid == "W4401793206":
            r = run_w440(workspace, out_root, refresh_structure_cache=refresh_structure_cache)
        else:
            raise SystemExit(f"unsupported paper in this build: {pid}")
        results.append(r)
    print(json.dumps({"schema": "chemex.p4-vlm-pilot.v1", "orchestrator": "dsh", "at": _now(),
                      "results": results}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
