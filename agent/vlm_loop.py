"""P4 VLM-led multi-agent loop: Agent 1 -> Agent 3 -> Agent 2 -> Agent 1.

The module is deliberately split into three seams so that it can be tested and
audited without a live model:

* :func:`apply_agent1_global`, :func:`apply_agent3_prior` and
  :func:`apply_agent1_audit` merge validated, evidence-grounded VLM proposals
  into the shared :class:`PaperLedger`; they never accept a chemistry answer
  from Agent 1 or Agent 3.
* :class:`ToolCLI` is a thin batch-only wrapper around ``chemex.tool_cli``;
  every deterministic chemistry result (OPSIN, canonical SMILES, formula,
  HRMS, Ketcher rendering) comes from that CLI.
* :class:`StructureLoop` runs Agent 2's micro loop: resolve a route, verify
  chemistry, check HRMS, render a Ketcher side-by-side image, ask a separate
  visual reviewer, and (only if needed) repair at most ``max_repair_steps``
  times.  The outer attempt cap is ``max_repair_steps + 1`` (3 by default).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence
import hashlib
import json
import re
import subprocess
import sys
import time

from .state import EvidenceRef, Hypothesis, ReactionUnit, SlotName, SlotState, digest_of
from . import vlm_prompts as P
from .. import cache, hrms as hrms_mod


MAX_MACRO_ROUNDS = 3
MAX_REPAIR_STEPS = 2
SCHEMA_LOOP = "chemex.agent.vlm-structure-loop.v1"
SCHEMA_AUDIT = "chemex.agent.vlm-audit.v1"


def _norm(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip().casefold()


def _ws_drop(text: Any) -> str:
    return re.sub(r"\s+", "", str(text or "")).casefold()


def _safe_key(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(text or ""))[:60] or "item"


def _unit_label(unit: ReactionUnit) -> str | None:
    ctx = unit.context or {}
    for key in ("product_label", "entity_label", "label"):
        if ctx.get(key):
            return str(ctx[key])
    return str(unit.labels[0]) if unit.labels else None


def _find_unit(ledger: Any, key: Any) -> ReactionUnit | None:
    k = str(key or "").strip()
    if not k:
        return None
    for u in ledger.units:
        if (k == str(u.unit_uid) or k == str(u.context.get("product_label") or "")
                or k == str(u.context.get("entity_label") or "") or k in u.labels):
            return u
    return None


def build_anchor_map(ledger: Any) -> dict[str, dict[str, Any]]:
    """Cross-modal index: label -> family / row / table / page anchors."""
    out: dict[str, dict[str, Any]] = {}
    for u in ledger.units:
        label = _unit_label(u)
        if not label:
            continue
        ctx = u.context or {}
        out[label] = {
            "unit_uid": u.unit_uid, "family_uid": u.family_uid, "row_anchor": u.row_anchor,
            "doc_id": ctx.get("doc_id"), "page": ctx.get("page"),
            "table_id": ctx.get("table_id"), "entry": ctx.get("entry_raw"),
            "product_label": label, "substrate_label": ctx.get("substrate_label"),
            "scheme_id": ctx.get("scheme_id"),
        }
    return out


def ledger_summary(ledger: Any, *, include_text: bool = False) -> dict[str, Any]:
    """Incremental summary for Agent 1 audit: gaps/conflicts, not whole text."""
    units = []
    for u in ledger.units:
        ctx = u.context or {}
        hr = u.slots.get(SlotName.HRMS.value)
        ps = u.slots.get(SlotName.PRODUCT_STRUCTURE.value)
        sl = u.context.get("structure_loop") or {}
        units.append({
            "label": _unit_label(u), "labels": list(u.labels), "unit_uid": u.unit_uid,
            "status": u.status, "stop_reason": u.stop_reason,
            "missing_slots": u.missing_slots(), "round_id": int(getattr(u, "round_id", 1) or 1),
            "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "blockers": sorted({b for s in u.slots.values() for b in (s.blockers or [])}),
            "product_structure_state": ps.state.value if ps else None,
            "hrms_state": hr.state.value if hr else None,
            "hrms_status": (hr.value or {}).get("status") if hr and isinstance(hr.value, Mapping) else None,
            "compare_image": ctx.get("compare_image") or sl.get("compare_image"),
            "structure_source": ctx.get("structure_source"),
            "warnings": list(ctx.get("warnings") or [])[:20],
        })
    tables = [{"table_id": getattr(e, "table_id", None), "page": getattr(e, "page", None),
               "intent": getattr(e, "intent", None), "read_status": getattr(e, "read_status", None),
               "labels": list(getattr(e, "labels", None) or [])}
              for e in (getattr(ledger, "table_expectations", None) or [])]
    families = [{"family_uid": f.family_uid, "anchor": f.anchor, "kind": f.kind,
                 "page": f.page, "caption": (f.caption or "")[:240],
                 "expected_units": f.expected_units, "count_confidence": f.count_confidence,
                 "strategy": (f.shared_context.get("agent1") or {}).get("strategy")}
                for f in ledger.families]
    return {"paper_id": ledger.paper_id, "ledger_id": ledger.ledger_id,
            "families": families, "tables": tables, "units": units,
            "counts": {"units": len(units),
                       "status": {s: sum(1 for x in units if x["status"] == s)
                                  for s in sorted({x["status"] for x in units})},
                       "missing_slots": sorted({m for x in units for m in x["missing_slots"]}),
                       "hrms_conflicts": sum(1 for x in units if x["hrms_status"] == "MISMATCH")}}


# ---------------------------------------------------------------------------
# Agent 1 (global navigation) and Agent 3 (text prior) proposal application
# ---------------------------------------------------------------------------
def _anchor_lookup(ledger: Any) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for f in ledger.families:
        out[str(f.family_uid)] = f
        out[str(f.anchor)] = f
    return out


def apply_agent1_global(ledger: Any, data: Mapping[str, Any], *, pages_by_doc: Mapping[str, int] | None = None) -> dict[str, Any]:
    """Apply a global map proposal (strategy + anchors) without chemistry answers."""
    warnings: list[str] = []
    if not isinstance(data, Mapping):
        raise ValueError("Agent 1 global payload must be an object")
    families = data.get("families")
    if not isinstance(families, list):
        raise ValueError("Agent 1 global payload requires a families array")
    anchor_map = build_anchor_map(ledger)
    for u in ledger.units:
        u.anchor_map = dict(anchor_map.get(_unit_label(u) or "", {}))
        u.round_id = max(int(getattr(u, "round_id", 1) or 1), 1)
    lookup = _anchor_lookup(ledger)
    applied: list[str] = []
    strategy_hint: dict[str, str] = {}
    for i, fam in enumerate(families):
        if not isinstance(fam, Mapping):
            warnings.append(f"family_{i}_not_object"); continue
        key = str(fam.get("family_anchor") or fam.get("family_uid") or fam.get("anchor") or "")
        f = lookup.get(key)
        if f is None:
            warnings.append(f"UNKNOWN_FAMILY_ANCHOR:{key}"); continue
        if pages_by_doc is not None and fam.get("page") is not None:
            doc = str(getattr(f, "doc_id", "") or fam.get("doc_id") or "")
            try:
                pg = int(fam.get("page"))
                if doc in pages_by_doc and not (1 <= pg <= int(pages_by_doc[doc])):
                    warnings.append(f"PAGE_OUT_OF_RANGE:{key}:{pg}"); continue
            except (TypeError, ValueError):
                warnings.append(f"PAGE_INVALID:{key}")
        bbox = fam.get("bbox_pdf_points")
        if bbox is not None:
            if isinstance(bbox, (list, tuple)) and len(bbox) == 4 and all(isinstance(x, (int, float)) for x in bbox):
                bbox = [float(x) for x in bbox]
            else:
                warnings.append(f"BBOX_INVALID:{key}"); bbox = None
        routes = fam.get("route_by_label") if isinstance(fam.get("route_by_label"), Mapping) else {}
        record = {k: fam.get(k) for k in ("strategy", "core_template_hint", "notes", "page", "bbox_pdf_points")}
        record["family_anchor"] = f.anchor
        record["route_by_label"] = dict(routes)
        record["bbox_pdf_points"] = bbox
        record["round"] = 1
        f.shared_context["agent1"] = record
        for u in ledger.units:
            if u.family_uid != f.family_uid:
                continue
            lab = _unit_label(u)
            u.context["macro_round"] = 1
            if fam.get("strategy"):
                u.context["strategy"] = fam.get("strategy")
            if lab and lab in routes:
                u.context["route_hint"] = routes[lab]
                strategy_hint[lab] = str(routes[lab])
        applied.append(str(f.family_uid))
    ledger.metadata["agent1_global"] = dict(data)
    ledger.metadata["agent1_global_applied"] = {"families": applied, "warnings": warnings,
                                               "route_hints": strategy_hint}
    return {"families_applied": len(applied), "route_hints": strategy_hint, "warnings": warnings}


def _grounded_quote(quote: Any, excerpts: Sequence[Mapping[str, Any]] | None) -> tuple[bool, str | None, int | None]:
    if excerpts is None:
        return True, None, None
    q = _ws_drop(quote)
    if not q:
        return False, None, None
    for ex in excerpts:
        if q in _ws_drop(ex.get("text") or ""):
            return True, str(ex.get("doc_id") or "") or None, ex.get("page")
    return False, None, None


def apply_agent3_prior(ledger: Any, data: Mapping[str, Any], *,
                       text_excerpts: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
    """Apply grounded abbreviations / IUPAC names / HRMS targets from Agent 3."""
    warnings: list[str] = []
    if not isinstance(data, Mapping):
        raise ValueError("Agent 3 prior payload must be an object")
    ev_added = 0

    def add_ev(unit: ReactionUnit, *, doc_id: str | None, page: Any, quote: str | None, field_path: str) -> str | None:
        try:
            pg = int(page) if page is not None else None
        except (TypeError, ValueError):
            pg = None
        if not doc_id or not pg or not quote:
            return None
        if any(e.doc_id == doc_id and e.page == pg and _norm(e.quote) == _norm(quote)
               and e.field_path == field_path for e in unit.evidence):
            return next(e.evidence_id for e in unit.evidence if e.doc_id == doc_id and e.page == pg
                        and _norm(e.quote) == _norm(quote) and e.field_path == field_path)
        ev = EvidenceRef(doc_id=doc_id, page=pg, quote=quote, field_path=field_path,
                         source="vlm_agent3_prior")
        unit.evidence.append(ev)
        return ev.evidence_id

    # abbreviations, applied to every unit in the paper (they are usually shared table footnotes)
    abbrevs = data.get("abbreviations") or {}
    if not isinstance(abbrevs, Mapping):
        warnings.append("ABBREVIATIONS_NOT_OBJECT"); abbrevs = {}
    abbrev_clean: dict[str, str] = {}
    for name, raw in abbrevs.items():
        if isinstance(raw, str):
            exp, quote, doc_id, page = raw, None, None, None
        elif isinstance(raw, Mapping):
            exp = str(raw.get("expansion") or raw.get("value") or "").strip()
            quote, doc_id, page = raw.get("quote"), raw.get("doc_id"), raw.get("page")
        else:
            warnings.append(f"ABBREV_INVALID:{name}"); continue
        if not str(name).strip() or not exp:
            warnings.append(f"ABBREV_INVALID:{name}"); continue
        ok, inferred_doc, inferred_page = _grounded_quote(quote, text_excerpts)
        if not ok:
            warnings.append(f"ABBREV_QUOTE_NOT_GROUNDED:{name}"); continue
        doc_id = doc_id or inferred_doc
        page = page if page is not None else inferred_page
        abbrev_clean[str(name)] = exp
        for u in ledger.units:
            u.abbreviations[str(name)] = exp
            add_ev(u, doc_id=doc_id, page=page, quote=quote, field_path="agent3_prior")
    ledger.metadata["abbreviations"] = dict(abbrev_clean)

    # IUPAC names
    n_names = 0
    for item in data.get("iupac") or []:
        if not isinstance(item, Mapping):
            continue
        label = str(item.get("label") or "")
        name = str(item.get("name") or "").strip()
        u = _find_unit(ledger, label)
        if u is None or not name:
            warnings.append(f"IUPAC_UNMATCHED_OR_EMPTY:{label}"); continue
        ok, inferred_doc, inferred_page = _grounded_quote(item.get("quote"), text_excerpts)
        if not ok:
            warnings.append(f"IUPAC_QUOTE_NOT_GROUNDED:{label}"); continue
        doc_id = item.get("doc_id") or inferred_doc
        page = item.get("page") if item.get("page") is not None else inferred_page
        u.context.setdefault("iupac_names", [])
        if name not in u.context["iupac_names"]:
            u.context["iupac_names"].append(name)
        u.context.setdefault("iupac_evidence", []).append({"name": name, "doc_id": doc_id, "page": page,
                                                           "quote": str(item.get("quote") or "")})
        add_ev(u, doc_id=doc_id, page=page, quote=item.get("quote"), field_path="agent3_prior")
        n_names += 1

    # HRMS targets
    n_hrms = 0
    for item in data.get("hrms") or []:
        if not isinstance(item, Mapping):
            continue
        label = str(item.get("label") or "")
        u = _find_unit(ledger, label)
        if u is None:
            warnings.append(f"HRMS_UNMATCHED_LABEL:{label}"); continue
        try:
            mz = float(item.get("observed_mz"))
        except (TypeError, ValueError):
            warnings.append(f"HRMS_BAD_MZ:{label}"); continue
        if not (mz > 0):
            warnings.append(f"HRMS_BAD_MZ:{label}"); continue
        adduct = str(item.get("adduct") or item.get("ion") or "").strip()
        formula = str(item.get("observed_formula") or "").strip() or None
        if formula:
            try:
                if hrms_mod.parse_formula(formula) is None:
                    warnings.append(f"HRMS_BAD_FORMULA:{label}:{formula}"); formula = None
            except Exception:
                warnings.append(f"HRMS_BAD_FORMULA:{label}:{formula}"); formula = None
        ok, inferred_doc, inferred_page = _grounded_quote(item.get("quote"), text_excerpts)
        if not ok:
            warnings.append(f"HRMS_QUOTE_NOT_GROUNDED:{label}"); continue
        doc_id = item.get("doc_id") or inferred_doc
        page = item.get("page") if item.get("page") is not None else inferred_page
        target = {"observed_mz": mz, "adduct": adduct, "observed_formula": formula,
                  "ppm_tol": float(item.get("ppm_tol") or 5.0),
                  "doc_id": doc_id, "page": page, "quote": str(item.get("quote") or "")}
        u.hrms_target = target
        add_ev(u, doc_id=doc_id, page=page, quote=item.get("quote"), field_path="agent3_prior")
        n_hrms += 1
    ledger.metadata["agent3_prior"] = dict(data)
    ledger.metadata["agent3_prior_applied"] = {"abbreviations": abbrev_clean, "iupac": n_names,
                                              "hrms": n_hrms, "warnings": warnings}
    return {"abbreviations": len(abbrev_clean), "iupac": n_names, "hrms": n_hrms, "warnings": warnings}


def apply_agent1_audit(ledger: Any, data: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(data, Mapping):
        raise ValueError("Agent 1 audit payload must be an object")
    findings = data.get("findings") if isinstance(data.get("findings"), list) else []
    dispatch = data.get("dispatch") if isinstance(data.get("dispatch"), list) else []
    ledger.metadata["agent1_audit"] = dict(data)
    warnings: list[str] = []
    applied = 0
    for item in dispatch:
        if not isinstance(item, Mapping):
            continue
        u = _find_unit(ledger, item.get("label"))
        if u is None:
            warnings.append(f"AUDIT_DISPATCH_UNKNOWN_LABEL:{item.get('label')}"); continue
        u.context["agent1_audit_dispatch"] = dict(item)
        applied += 1
    ledger.metadata["agent1_audit_applied"] = {"findings": len(findings), "dispatch": applied,
                                              "warnings": warnings}
    return {"findings": len(findings), "dispatch": applied, "warnings": warnings}


# ---------------------------------------------------------------------------
# Deterministic tool CLI wrapper (batch only; no SMILES is invented here)
# ---------------------------------------------------------------------------
class ToolCLIError(RuntimeError):
    def __init__(self, message: str, *, command: str = "", stdout: str = "", stderr: str = ""):
        super().__init__(message)
        self.command, self.stdout, self.stderr = command, stdout, stderr


class ToolCLI:
    """Run batch subcommands of ``python -m chemex.tool_cli`` and log every call."""

    def __init__(self, workspace: str | Path, out_dir: str | Path, *, python: str | None = None,
                 cache_db: str | Path | None = None, timeout_s: float = 300.0):
        self.workspace = Path(workspace).resolve()
        self.out_dir = Path(out_dir).resolve()
        self.batch_dir = self.out_dir / "tool_batches"
        self.batch_dir.mkdir(parents=True, exist_ok=True)
        self.python = python or sys.executable
        self.cache_db = str(Path(cache_db).resolve()) if cache_db else None
        self.timeout_s = float(timeout_s)
        self.log_path = self.out_dir / "tool_calls.jsonl"
        self._seq = 0
        self.calls: list[dict[str, Any]] = []

    def _run(self, command: str, items: list[dict[str, Any]], extra: list[str] | None = None) -> dict[str, Any]:
        self._seq += 1
        slug = f"{self._seq:03d}_{command}"
        batch_path = self.batch_dir / f"{slug}.json"
        batch_path.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
        cmd = [self.python, "-m", "chemex.tool_cli", command, "--batch", str(batch_path), *(extra or [])]
        t0 = time.perf_counter()
        try:
            proc = subprocess.run(cmd, cwd=str(self.workspace), capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=self.timeout_s)
        except Exception as exc:
            raise ToolCLIError(f"{command} failed to start: {type(exc).__name__}: {exc}", command=command) from exc
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        stdout, stderr = proc.stdout or "", proc.stderr or ""
        log = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "command": command,
               "n_items": len(items), "batch_path": str(batch_path), "returncode": proc.returncode,
               "elapsed_ms": elapsed_ms}
        if proc.returncode != 0:
            self._append_log({**log, "ok": False, "error": (stdout or stderr)[-1500:]})
            raise ToolCLIError(f"{command} exited {proc.returncode}: {(stdout or stderr)[-700:]}",
                               command=command, stdout=stdout, stderr=stderr)
        try:
            payload = json.loads(stdout.strip().splitlines()[-1])
        except Exception as exc:
            self._append_log({**log, "ok": False, "error": "NON_JSON_STDOUT"})
            raise ToolCLIError(f"{command} returned non-JSON stdout: {stdout[-500:]}",
                               command=command, stdout=stdout, stderr=stderr) from exc
        payload["_elapsed_ms"] = elapsed_ms
        self._append_log({**log, "ok": True, "succeeded": payload.get("succeeded"),
                          "failed": payload.get("failed")})
        self.calls.append(payload)
        return payload

    def _append_log(self, entry: Mapping[str, Any]) -> None:
        with open(self.log_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(dict(entry), ensure_ascii=False, sort_keys=True) + "\n")

    def _with_cache(self, extra: list[str]) -> list[str]:
        if self.cache_db:
            return extra + ["--cache-db", self.cache_db]
        return extra

    def opsin(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self._run("opsin", items, self._with_cache(["--timeout", "5"]))

    def ocsr(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self._run("ocsr", items, self._with_cache([]))

    def verify(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self._run("verify-chem", items, [])

    def check_hrms(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        return self._run("check-hrms", items, [])

    def render_mol(self, items: list[dict[str, Any]], *, renderer: str = "ketcher") -> dict[str, Any]:
        return self._run("render-mol", items, ["--renderer", renderer])


def _result_map(payload: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for row in payload.get("results") or []:
        if isinstance(row, Mapping):
            out[str(row.get("id"))] = dict(row)
    return out


def _abbrev_specs(raw: Any) -> list[str]:
    if raw is None:
        return []
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, Mapping):
        if isinstance(raw.get("definitions"), Mapping):
            raw = raw["definitions"]
        out = []
        for name, frag in raw.items():
            f = str(frag).strip()
            if f.startswith("*"):
                out.append(f"{name}={f}")
            elif f.startswith("="):
                out.append(f"{name}{f}")
            else:
                out.append(f"{name}=*{f}")
        return out
    if isinstance(raw, (list, tuple)):
        out = []
        for x in raw:
            if isinstance(x, str):
                out.append(x)
            elif isinstance(x, Mapping) and x.get("name") and x.get("fragment"):
                f = str(x["fragment"]).strip()
                out.append(f"{x['name']}={f if f.startswith('*') else '*' + f}")
        return out
    return []


def formula_delta(calc_formula: str | None, observed_formula: str | None) -> dict[str, int]:
    """Neutral/ion formula difference as a compact atom-delta hint for repairs."""
    if not calc_formula or not observed_formula:
        return {}
    try:
        a = hrms_mod.parse_formula(str(calc_formula)) or {}
        b = hrms_mod.parse_formula(str(observed_formula)) or {}
    except Exception:
        return {}
    keys = set(a) | set(b)
    return {str(k): int(b.get(k, 0)) - int(a.get(k, 0)) for k in sorted(keys)
            if int(b.get(k, 0)) != int(a.get(k, 0))}


@dataclass
class _State:
    key: str
    unit: ReactionUnit
    proposal: dict[str, Any]
    attempt: int = 1
    route_used: str | None = None
    raw_smiles: str | None = None
    canonical: str | None = None
    verify: dict[str, Any] = field(default_factory=dict)
    hrms: dict[str, Any] = field(default_factory=dict)
    compare: dict[str, Any] = field(default_factory=dict)
    review: dict[str, Any] = field(default_factory=dict)
    failure: str | None = None
    hrms_failure: str | None = None
    finalized: bool = False


class StructureLoop:
    """Agent 2 local micro loop with deterministic tool and visual gating."""

    def __init__(self, ledger: Any, *, gateway: Any, tools: ToolCLI, out_dir: str | Path,
                 pdf_paths: Mapping[str, str | Path] | None = None,
                 max_repair_steps: int = MAX_REPAIR_STEPS, max_macro_rounds: int = MAX_MACRO_ROUNDS,
                 prompt_version: str | None = None):
        self.ledger = ledger
        self.gateway = gateway
        self.tools = tools
        self.out_dir = Path(out_dir).resolve()
        self.compare_dir = self.out_dir / "compare"
        self.crop_dir = self.out_dir / "crops"
        self.pdf_paths = {k: str(Path(v).resolve()) for k, v in (pdf_paths or {}).items()}
        self.max_repair_steps = min(int(max_repair_steps), MAX_REPAIR_STEPS)
        self.max_macro_rounds = min(int(max_macro_rounds), MAX_MACRO_ROUNDS)
        self._max_attempts = max(1, min(self.max_repair_steps + 1, self.max_macro_rounds))
        self.prompt_version = prompt_version
        self._states: dict[str, _State] = {}
        self.pending_request: dict[str, str] | None = None

    # -- unit/proposal matching ------------------------------------------------
    def _match_unit(self, p: Mapping[str, Any]) -> tuple[str, ReactionUnit]:
        if p.get("unit_uid"):
            u = _find_unit(self.ledger, p["unit_uid"])
            if u is None:
                raise ValueError(f"proposal references unknown unit_uid: {p['unit_uid']}")
            return str(p.get("label") or _unit_label(u) or u.unit_uid), u
        key = p.get("label") or p.get("key") or p.get("id")
        if not key:
            raise ValueError("proposal needs label or unit_uid")
        u = _find_unit(self.ledger, key)
        if u is None:
            raise ValueError(f"proposal label does not match a ledger unit: {key}")
        return str(key), u

    def _add_review_evidence(self, s: _State) -> str | None:
        if not s.review:
            return None
        u = s.unit
        doc_id = str(u.context.get("doc_id") or "")
        page = u.context.get("page") or s.proposal.get("page")
        if not doc_id or page is None:
            return None
        quote = f"visual review {s.review.get('verdict')}: {s.review.get('notes') or s.review.get('issues') or ''}"[:500]
        try:
            ev = EvidenceRef(doc_id=doc_id, page=int(page), quote=quote,
                             field_path="visual_review", source="vlm_agent2_visual_review")
        except Exception:
            return None
        if not any(e.evidence_id == ev.evidence_id for e in u.evidence):
            u.evidence.append(ev)
        return ev.evidence_id

    # -- main loop ---------------------------------------------------------------
    def run(self, proposals: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
        self._states = {}
        order: list[str] = []
        for raw in proposals:
            if not isinstance(raw, Mapping):
                raise ValueError("structure proposal must be an object")
            key, unit = self._match_unit(raw)
            if key in self._states:
                raise ValueError(f"duplicate proposal label: {key}")
            prop = dict(raw)
            unit.repair_count = 0
            unit.round_id = 1
            unit.anchor_map = unit.anchor_map or build_anchor_map(self.ledger).get(_unit_label(unit) or "", {})
            order.append(key)
            self._states[key] = _State(key=key, unit=unit, proposal=prop)
        self.ledger.metadata.setdefault("structure_loop", {})
        self.pending_request = None
        for attempt in range(1, self._max_attempts + 1):
            active = [self._states[k] for k in order if not self._states[k].finalized]
            if not active:
                break
            self._run_attempt(active, attempt)
        summary = self.summarize()
        self.ledger.metadata["structure_loop"] = summary
        return summary

    def _run_attempt(self, active: list[_State], attempt: int) -> None:
        for s in active:
            s.attempt = attempt
            s.route_used = None; s.raw_smiles = None; s.canonical = None
            s.verify = {}; s.hrms = {}; s.compare = {}; s.review = {}
            s.failure = None; s.hrms_failure = None
            s.unit.round_id = attempt
        self._resolve_raw(active)
        self._verify(active)
        self._check_hrms(active)
        self._render(active)
        self._review(active, attempt)
        self._judge_and_repair(active, attempt)

    # -- route resolution --------------------------------------------------------
    def _resolve_raw(self, active: list[_State]) -> None:
        # A proposal may declare an OPSIN name with a template fallback.  Resolve
        # names first (cheaper and deterministic), then fall back once if needed.
        for _ in range(2):
            opsin_states = [s for s in active if not s.failure and not s.raw_smiles
                            and str(s.proposal.get("route") or "") == "opsin"]
            if opsin_states:
                items = [{"id": s.key, "name": str(s.proposal.get("name") or "")} for s in opsin_states]
                if any(not i["name"].strip() for i in items):
                    for s in opsin_states:
                        if not str(s.proposal.get("name") or "").strip():
                            s.failure = "OPSIN_NAME_MISSING"
                    opsin_states = [s for s in opsin_states if not s.failure]
                if not opsin_states:
                    continue
                payload = self.tools.opsin([{"id": s.key, "name": str(s.proposal.get("name") or "")} for s in opsin_states])
                rmap = _result_map(payload)
                for s in opsin_states:
                    row = rmap.get(s.key) or {}
                    data = row.get("data") or {}
                    if row.get("ok") and data.get("status") == "OK" and data.get("smiles"):
                        s.raw_smiles = str(data["smiles"]); s.route_used = "opsin"
                        s.proposal["_opsin_status"] = "OK"
                    else:
                        st = data.get("status") if data else row.get("error_code")
                        s.proposal["_opsin_status"] = st or "ERROR"
                        fb = s.proposal.get("fallback")
                        if isinstance(fb, Mapping):
                            s.proposal = {**s.proposal, **dict(fb)}
                            s.proposal["_fallback_reason"] = f"OPSIN_{st or 'NOT_FOUND'}"
                            s.route_used = None
                        else:
                            s.failure = f"OPSIN_{st or 'NOT_FOUND'}"

            ocsr_states = [s for s in active if not s.failure and not s.raw_smiles
                           and str(s.proposal.get("route") or "") == "ocsr"]
            if ocsr_states:
                items = []
                for s in ocsr_states:
                    img = s.proposal.get("source_crop") or s.proposal.get("compare_crop")
                    if not img:
                        s.failure = "OCSR_CROP_MISSING"
                    else:
                        items.append({"id": s.key, "image": str(img)})
                if items:
                    payload = self.tools.ocsr(items)
                    rmap = _result_map(payload)
                    for s in ocsr_states:
                        if s.failure:
                            continue
                        row = rmap.get(s.key) or {}
                        data = row.get("data") or {}
                        objs = data.get("objects") or []
                        pick = next((o for o in objs if isinstance(o, Mapping) and o.get("smiles")), None)
                        if row.get("ok") and pick is not None:
                            s.raw_smiles = str(pick.get("smiles")); s.route_used = "ocsr"
                            s.proposal["_ocsr_confidence"] = pick.get("confidence")
                            s.proposal["_ocsr_abbreviations"] = pick.get("abbreviations")
                            s.proposal["_ocsr_esmiles"] = pick.get("esmiles")
                            s.proposal["_ocsr_cache_hit"] = bool(data.get("cache_hit"))
                        else:
                            s.failure = "OCSR_" + str(row.get("error_code") or "NO_OBJECT")

            for s in active:
                if s.failure or s.raw_smiles:
                    continue
                route = str(s.proposal.get("route") or "")
                if route in {"template_graft", "vlm_smiles", "smiles", "ocsr"}:
                    raw = s.proposal.get("smiles") or s.proposal.get("template_smiles") or s.proposal.get("raw_smiles")
                    if raw:
                        s.raw_smiles = str(raw)
                        s.route_used = "template_graft" if route == "template_graft" else ("vlm_smiles" if route == "vlm_smiles" else "ocsr" if route == "ocsr" else "smiles")
                    else:
                        s.failure = "STRUCTURE_PROPOSAL_MISSING"
                elif route not in {"opsin"}:
                    s.failure = f"UNKNOWN_ROUTE:{route or 'none'}"
            if not any(s.failure is None and s.raw_smiles is None and str(s.proposal.get("route")) == "opsin" for s in active):
                # all OPSIN names either resolved or became failures/fallbacks
                if not any(s.failure is None and s.raw_smiles is None for s in active):
                    break

    def _verify(self, active: list[_State]) -> None:
        run = [s for s in active if not s.failure and s.raw_smiles]
        if not run:
            return
        items = [{"id": s.key, "smiles": s.raw_smiles,
                  "abbrev": _abbrev_specs(s.proposal.get("abbrev") or s.proposal.get("abbreviations")) or None,
                  "reactants": s.proposal.get("reactants") or s.proposal.get("reactant_smiles")}
                 for s in run]
        for it in items:
            if it["abbrev"] is None:
                it.pop("abbrev")
            if it["reactants"] is None:
                it.pop("reactants")
        payload = self.tools.verify(items)
        rmap = _result_map(payload)
        for s in run:
            row = rmap.get(s.key) or {}
            data = row.get("data") or {}
            s.verify = dict(data)
            if not row.get("ok"):
                s.failure = "VERIFY_" + str(row.get("error_code") or "ERROR")
            elif not data.get("valid"):
                s.failure = "VERIFY_INVALID"
            elif data.get("has_dummy"):
                s.failure = "HAS_DUMMY"
            else:
                s.canonical = str(data.get("canonical_smiles") or "") or None
                if not s.canonical:
                    s.failure = "CANONICAL_SMILES_MISSING"

    def _check_hrms(self, active: list[_State]) -> None:
        run = [s for s in active if s.canonical]
        targets = [s for s in run if s.unit.hrms_target]
        for s in run:
            if not s.unit.hrms_target:
                s.hrms_failure = "HRMS_TARGET_MISSING"
        if not targets:
            return
        items = []
        for s in targets:
            t = s.unit.hrms_target
            it = {"id": s.key, "smiles": s.canonical, "observed_mz": t.get("observed_mz"),
                  "adduct": t.get("adduct") or "[M+H]+"}
            if t.get("observed_formula"):
                it["observed_formula"] = t["observed_formula"]
            if t.get("ppm_tol") is not None:
                it["ppm_tol"] = t["ppm_tol"]
            items.append(it)
        payload = self.tools.check_hrms(items)
        rmap = _result_map(payload)
        for s in targets:
            row = rmap.get(s.key) or {}
            data = row.get("data") or {}
            s.hrms = dict(data)
            if not row.get("ok"):
                s.hrms_failure = "HRMS_" + str(row.get("error_code") or "ERROR")
            elif data.get("status") != "MATCH":
                s.hrms_failure = str(data.get("status") or "MISMATCH")

    def _compare_path(self, s: _State, attempt: int) -> Path:
        return self.compare_dir / f"{_safe_key(self.ledger.paper_id)}_{_safe_key(s.key)}_a{attempt}_ketcher.png"

    def _render(self, active: list[_State]) -> None:
        run = [s for s in active if s.canonical]
        items = []
        for s in run:
            crop = s.proposal.get("compare_crop") or s.proposal.get("source_crop")
            it: dict[str, Any] = {"id": s.key, "smiles": s.canonical, "out": str(self._compare_path(s, s.attempt)),
                                  "label": f"{self.ledger.paper_id} {s.key}", "renderer": "ketcher"}
            if crop:
                it["compare_crop"] = str(crop)
            for k in ("align_template", "rotate", "flip_x", "flip_y"):
                if s.proposal.get(k) is not None:
                    it[k] = s.proposal[k]
            if s.proposal.get("ketcher_dir"):
                it["ketcher_dir"] = s.proposal["ketcher_dir"]
            items.append(it)
        if not items:
            return
        payload = self.tools.render_mol(items)
        rmap = _result_map(payload)
        for s in run:
            row = rmap.get(s.key) or {}
            data = row.get("data") or {}
            s.compare = dict(data)
            if not row.get("ok"):
                s.failure = s.failure or ("RENDER_" + str(row.get("error_code") or "ERROR"))
            else:
                if s.proposal.get("align_template") and not data.get("aligned"):
                    s.failure = s.failure or "TEMPLATE_ALIGN_FAILED"
                if not data.get("compared"):
                    s.failure = s.failure or "COMPARE_NOT_CREATED"

    def _review(self, active: list[_State], attempt: int) -> None:
        run = [s for s in active if s.canonical and s.compare.get("out_path") and
               Path(str(s.compare.get("out_path"))).is_file()]
        if not run:
            return
        items = []
        for s in run:
            items.append({"label": s.key, "page": s.unit.context.get("page") or s.proposal.get("page"),
                          "smiles": s.canonical, "compare_image": s.compare.get("out_path"),
                          "route": s.route_used})
        prompt = P.agent2_review_prompt(paper_id=self.ledger.paper_id, items=items)
        request_id = f"{self.ledger.paper_id}:agent2:review:round{attempt}"
        try:
            resp = self.gateway.ask(request_id, role="agent2_visual", prompt=prompt,
                                    images=[s.compare["out_path"] for s in run],
                                    expect_json=True, schema=P.AGENT2_REVIEW_SCHEMA,
                                    metadata={"labels": [s.key for s in run], "round": attempt})
        except Exception as exc:
            if getattr(exc, "code", "") == "VLM_RESPONSE_PENDING":
                raise
            # A provider error means the visual gate cannot pass; do not crash
            # the deterministic part, record the failure for repair/review.
            for s in run:
                s.review = {"verdict": "MISMATCH", "issues": [f"VLM_REVIEW_ERROR:{exc}"]}
            return
        data = resp.data if isinstance(resp.data, Mapping) else {}
        reviews = data.get("reviews") if isinstance(data.get("reviews"), list) else []
        by_label = {str(r.get("label")): dict(r) for r in reviews if isinstance(r, Mapping)}
        for s in run:
            s.review = by_label.get(s.key) or {"verdict": "MISMATCH", "issues": ["REVIEW_MISSING_FOR_LABEL"]}
            s.review["_request_id"] = request_id
            s.review["_provider"] = resp.provider
            s.review["_model"] = resp.model

    # -- pass/fail + repair -------------------------------------------------------
    def _passes(self, s: _State) -> bool:
        verdict = str(s.review.get("verdict") or "").upper()
        return (not s.failure and not s.hrms_failure and bool(s.canonical) and
                verdict in {"MATCH", "PASS", "OK"} and bool(s.compare.get("out_path")))

    def _judge_and_repair(self, active: list[_State], attempt: int) -> None:
        for s in active:
            if s.failure or s.hrms_failure:
                # If the reviewer explicitly requested RECROP and supplied a bbox,
                # do that before spending a VLM repair turn.
                pass
            if self._passes(s):
                self._finalize_pass(s)
                continue
            if attempt >= self._max_attempts:
                self._finalize_fail(s, "repair_budget_exhausted")
                continue
            # 1) explicit repair proposal in the reviewer payload
            rep = s.review.get("repair") if isinstance(s.review.get("repair"), Mapping) else None
            if rep:
                s.proposal = {**s.proposal, **dict(rep)}
                s.unit.repair_count += 1; s.unit.round_id = attempt + 1
                continue
            # 2) recrop requested by reviewer
            if str(s.review.get("suggested_action") or "").upper() == "RECROP" and s.review.get("recrop_bbox_pdf_points"):
                if self._apply_recrop(s, attempt):
                    continue
            # 3) ask Agent 2 for a structured repair using the compare image + delta
            try:
                outcome = self._request_repair(s, attempt)
            except Exception as exc:
                if getattr(exc, "code", "") == "VLM_RESPONSE_PENDING":
                    raise
                outcome = "error"
            if outcome == "proposed":
                continue
            if outcome == "declined":
                self._finalize_fail(s, "agent2_declined_repair")
                continue
            # no visual image or no repair channel -> deterministic failure
            self._finalize_fail(s, "repair_not_possible")

    def _apply_recrop(self, s: _State, attempt: int) -> bool:
        try:
            bbox = [float(x) for x in s.review.get("recrop_bbox_pdf_points")]
            if len(bbox) != 4:
                return False
            doc_id = str(s.unit.context.get("doc_id") or "")
            pdf = self.pdf_paths.get(doc_id)
            page = s.unit.context.get("page")
            if not pdf or page is None:
                return False
            out = self.crop_dir / f"{_safe_key(self.ledger.paper_id)}_{_safe_key(s.key)}_recrop_a{attempt}.png"
            cache.crop_region(pdf, int(page), bbox, out, padding=2.0, zoom=float(s.proposal.get("recrop_zoom") or 4.5))
            s.proposal["compare_crop"] = str(out)
            s.proposal["source_crop"] = str(out)
            s.proposal["recrop_bbox_pdf_points"] = bbox
            s.proposal["_recrop_history"] = list(s.proposal.get("_recrop_history") or []) + [
                {"attempt": attempt, "bbox": bbox, "path": str(out),
                 "previous_compare": s.compare.get("out_path"),
                 "review": dict(s.review or {})}]
            s.unit.repair_count += 1; s.unit.round_id = attempt + 1
            return True
        except Exception:
            return False

    def _request_repair(self, s: _State, attempt: int) -> str:
        item = {
            "label": s.key, "route": s.proposal.get("route"), "route_used": s.route_used,
            "attempt": attempt, "proposal": {k: v for k, v in s.proposal.items() if not str(k).startswith("_")},
            "failure": s.failure, "hrms_failure": s.hrms_failure,
            "hrms_target": s.unit.hrms_target, "hrms_result": s.hrms,
            "verify_result": s.verify, "visual_review": s.review,
            "compare_image": s.compare.get("out_path"),
            "formula_delta_observed_minus_calc": formula_delta(s.hrms.get("calc_formula"),
                                                                 s.unit.hrms_target.get("observed_formula")),
        }
        images = [s.compare["out_path"]] if s.compare.get("out_path") and Path(str(s.compare["out_path"])).is_file() else []
        req_id = f"{self.ledger.paper_id}:agent2:repair:{_safe_key(s.key)}:round{attempt}"
        resp = self.gateway.ask(req_id, role="agent2_repair", prompt=P.agent2_repair_prompt(paper_id=self.ledger.paper_id, item=item),
                                images=images, expect_json=True, schema=P.AGENT2_REPAIR_SCHEMA,
                                metadata={"label": s.key, "attempt": attempt})
        data = resp.data if isinstance(resp.data, Mapping) else {}
        if data.get("decline"):
            return "declined"
        prop = data.get("proposal")
        if not isinstance(prop, Mapping) or not prop:
            return "error"
        s.proposal = {**s.proposal, **dict(prop)}
        s.proposal["_repair_history"] = list(s.proposal.get("_repair_history") or []) + [
            {"attempt": attempt, "request_id": req_id, "proposal": dict(prop),
             "previous_compare": s.compare.get("out_path"),
             "previous_review": dict(s.review or {}),
             "failure": s.failure, "hrms_failure": s.hrms_failure}]
        s.unit.repair_count += 1; s.unit.round_id = attempt + 1
        return "proposed"

    # -- terminal state writers ---------------------------------------------------
    def _slot_evidence_ids(self, s: _State) -> list[str]:
        eid = self._add_review_evidence(s)
        ids = sorted({e.evidence_id for e in s.unit.evidence if e.evidence_id})
        if eid and eid not in ids:
            ids.append(eid)
        return ids

    def _finalize_pass(self, s: _State) -> None:
        s.finalized = True
        u = s.unit
        ev_ids = self._slot_evidence_ids(s)
        route = s.route_used or "unknown"
        src = {"opsin": "opsin+verify-chem", "template_graft": "template-graft+verify-chem",
               "ocsr": "ocsr+verify-chem", "vlm_smiles": "vlm-smiles+verify-chem"}.get(route, route + "+verify-chem")
        src += "+hrms+ketcher-review"
        u.context["structure_source"] = src
        u.context["compare_image"] = s.compare.get("out_path")
        u.context["structure_loop"] = {
            "schema": SCHEMA_LOOP, "status": "verified", "route_used": route,
            "attempt": s.attempt, "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "round_id": int(getattr(u, "round_id", s.attempt) or s.attempt),
            "compare_image": s.compare.get("out_path"),
            "aligned": s.compare.get("aligned"), "renderer": s.compare.get("renderer"),
            "verify": s.verify, "hrms": s.hrms, "visual_review": s.review,
            "route_history": [route],
            "recrop_history": list(s.proposal.get("_recrop_history") or []),
            "repair_history": list(s.proposal.get("_repair_history") or []),
        }
        u.set_slot(SlotName.PRODUCT_STRUCTURE, [s.canonical], state=SlotState.VERIFIED, required=True,
                   evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP")
        h = s.hrms
        u.set_slot(SlotName.HRMS, {
            "label": s.key, "status": h.get("status"),
            "observed_formula": h.get("observed_formula") or u.hrms_target.get("observed_formula"),
            "candidate_ion_formula": h.get("calc_formula"),
            "delta_da": h.get("delta_da"), "delta_ppm": h.get("delta_ppm"),
            "observed_mz": h.get("observed_mz"), "calc_mz": h.get("calc_mz"),
            "adduct": h.get("adduct"), "record_id": None,
        }, state=SlotState.VERIFIED, required=True, evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP")
        hyp = Hypothesis(
            hypothesis_id="hyp-" + digest_of([u.unit_uid, "p4", s.canonical, route]),
            smiles=s.canonical, role="product", origin=f"p4_agent2_{route}",
            status="verified", formula=s.verify.get("formula"),
            observed_formula=h.get("observed_formula") or u.hrms_target.get("observed_formula"),
            delta_da=h.get("delta_da"), delta_ppm=h.get("delta_ppm"), evidence_ids=ev_ids,
            detail={"route_used": route, "attempt": s.attempt,
                    "compare_image": s.compare.get("out_path"),
                    "visual_review": s.review.get("verdict"),
                    "structure_source": src, "round_id": u.round_id,
                    "repair_count": u.repair_count},
        )
        u.add_hypothesis(hyp)
        u.review_packet = None
        if not u.missing_slots():
            u.status, u.stop_reason = "converged", "no_action"
        else:
            u.status, u.stop_reason = "partial", "structure_verified_other_gaps"

    def _finalize_fail(self, s: _State, reason: str) -> None:
        s.finalized = True
        u = s.unit
        ev_ids = self._slot_evidence_ids(s)
        verify_reason = s.failure or s.hrms_failure or "visual_review_failed"
        u.context["structure_source"] = None
        if s.compare.get("out_path"):
            u.context["compare_image"] = s.compare.get("out_path")
        loop_rec = {
            "schema": SCHEMA_LOOP, "status": "needs_review", "reason": reason,
            "failure": s.failure, "hrms_failure": s.hrms_failure,
            "route_used": s.route_used, "attempt": s.attempt,
            "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "round_id": int(getattr(u, "round_id", s.attempt) or s.attempt),
            "compare_image": s.compare.get("out_path"),
            "verify": s.verify, "hrms": s.hrms, "visual_review": s.review,
            "compare": s.compare,
            "recrop_history": list(s.proposal.get("_recrop_history") or []),
            "repair_history": list(s.proposal.get("_repair_history") or []),
        }
        u.context["structure_loop"] = loop_rec
        if s.canonical:
            u.set_slot(SlotName.PRODUCT_STRUCTURE, [s.canonical], state=SlotState.CONFLICT, required=True,
                       evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP", blockers=[str(verify_reason)])
            hyp = Hypothesis(
                hypothesis_id="hyp-" + digest_of([u.unit_uid, "p4", s.canonical, s.route_used or "unknown"]),
                smiles=s.canonical, role="product", origin=f"p4_agent2_{s.route_used or 'unknown'}",
                status="needs_review", formula=s.verify.get("formula"),
                observed_formula=(s.hrms.get("observed_formula") or u.hrms_target.get("observed_formula")),
                delta_da=s.hrms.get("delta_da"), delta_ppm=s.hrms.get("delta_ppm"), evidence_ids=ev_ids,
                warnings=[str(verify_reason)],
                detail={"attempt": s.attempt, "compare_image": s.compare.get("out_path"),
                        "visual_review": s.review.get("verdict")},
            )
            u.add_hypothesis(hyp)
        else:
            u.set_slot(SlotName.PRODUCT_STRUCTURE, None, state=SlotState.MISSING, required=True,
                       evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP", blockers=[str(verify_reason)])
        if s.hrms:
            u.set_slot(SlotName.HRMS, {
                "label": s.key, "status": s.hrms.get("status"),
                "observed_formula": s.hrms.get("observed_formula"),
                "candidate_ion_formula": s.hrms.get("calc_formula"),
                "delta_da": s.hrms.get("delta_da"), "delta_ppm": s.hrms.get("delta_ppm"),
                "review_packet": True,
            }, state=SlotState.CONFLICT if s.hrms_failure else SlotState.TENTATIVE,
               required=True, evidence_ids=ev_ids, updated_by="P4_AGENT2_LOOP",
               blockers=[s.hrms_failure] if s.hrms_failure else [])
        u.status = "needs_review"
        u.stop_reason = f"needs_review:{reason}"
        u.context["review_stop_reason"] = u.stop_reason
        u.review_packet = {
            "schema": "chemex.agent.review-packet.v4", "unit_uid": u.unit_uid,
            "paper_id": u.paper_id, "label": s.key, "review_status": "needs_review",
            "reason": verify_reason, "failure": s.failure, "hrms_failure": s.hrms_failure,
            "candidate_smiles": s.canonical, "candidate_formula": s.verify.get("formula"),
            "hrms_target": dict(u.hrms_target or {}), "hrms_result": dict(s.hrms or {}),
            "visual_review": dict(s.review or {}), "compare_image": s.compare.get("out_path"),
            "recrop_history": s.proposal.get("_recrop_history") or [],
            "repair_history": s.proposal.get("_repair_history") or [],
            "repair_count": int(getattr(u, "repair_count", 0) or 0),
            "questions": ["Is the original crop complete and correctly anchored to this label?",
                          "Does the SI HRMS formula/mz belong to this label, or is the printed formula inconsistent?",
                          "If a proposed structure is shown, should it be accepted, rejected, or corrected?"],
        }

    def summarize(self) -> dict[str, Any]:
        passed = [s for s in self._states.values() if s.finalized and s.unit.status == "converged"]
        failed = [s for s in self._states.values() if s.finalized and s.unit.status == "needs_review"]
        pending = [s for s in self._states.values() if not s.finalized]
        return {
            "schema": SCHEMA_LOOP, "paper_id": self.ledger.paper_id,
            "max_repair_steps": self.max_repair_steps, "max_macro_rounds": self.max_macro_rounds,
            "proposed": len(self._states), "verified": len(passed), "needs_review": len(failed),
            "pending": len(pending),
            "units": [{"label": s.key, "status": (s.unit.status if s.finalized else "pending"),
                       "route_used": s.route_used, "attempt": s.attempt,
                       "repair_count": int(getattr(s.unit, "repair_count", 0) or 0),
                       "round_id": int(getattr(s.unit, "round_id", 1) or 1),
                       "failure": s.failure, "hrms_failure": s.hrms_failure,
                       "compare_image": s.compare.get("out_path"),
                       "review_verdict": s.review.get("verdict")}
                      for s in self._states.values()],
        }


__all__ = ["MAX_MACRO_ROUNDS", "MAX_REPAIR_STEPS", "ToolCLI", "ToolCLIError", "StructureLoop",
           "build_anchor_map", "ledger_summary", "apply_agent1_global", "apply_agent3_prior",
           "apply_agent1_audit", "formula_delta"]
