from __future__ import annotations
import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from chemex.engine.metrics import (
    PROVENANCE_TIERS,
    SCHEME_TOPOLOGIES,
    STATE_SUMMARY_SCHEMA,
    _dedupe,
    _utc_now,
)
from chemex.engine.samples import (
    extract_metrics_payload,
)
from chemex.engine.thresholds import (
    evaluate_gates,
)
from chemex.engine.coverage import (
    _analyze_paper,
)


def _read_state_sqlite(db_path: Path) -> list[dict[str, Any]]:
    # Build a real file: URI.  Hand-built paths break on '#', '?', '%' and
    # non-ASCII directories; Path.as_uri() percent-encodes them for SQLite.
    con = sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA query_only=ON")
        tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "units" not in tables:
            return []
        metas: dict[str, dict[str, Any]] = {}
        if "papers" in tables:
            cols = {row[1] for row in con.execute("PRAGMA table_info(papers)")}
            for row in con.execute("SELECT * FROM papers"):
                paper_id = str(row["paper_id"]) if "paper_id" in cols else None
                if not paper_id:
                    continue
                meta: dict[str, Any] = {}
                if "meta_json" in cols and row["meta_json"]:
                    try:
                        parsed = json.loads(row["meta_json"])
                        if isinstance(parsed, Mapping):
                            meta = dict(parsed)
                    except Exception:
                        meta = {}
                metas[paper_id] = meta
        unit_cols = {row[1] for row in con.execute("PRAGMA table_info(units)")}
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in con.execute("SELECT * FROM units"):
            data: dict[str, Any] = {}
            if "data_json" in unit_cols and row["data_json"]:
                try:
                    parsed = json.loads(row["data_json"])
                    if isinstance(parsed, Mapping):
                        data = dict(parsed)
                except Exception:
                    data = {}
            for key in ("unit_uid", "paper_id", "label", "status", "page", "updated_at"):
                if key in unit_cols and row[key] is not None and not data.get(key):
                    data[key] = row[key]
            paper_id = str(row["paper_id"]) if "paper_id" in unit_cols and row["paper_id"] is not None else "unknown"
            grouped[paper_id].append(data)
        paper_ids = sorted(set(grouped) | set(metas))
        out: list[dict[str, Any]] = []
        for paper_id in paper_ids:
            meta = metas.get(paper_id, {})
            out.append({
                "paper_id": paper_id,
                "units": grouped.get(paper_id, []),
                "meta": meta,
                "phase": meta.get("phase"),
            })
        return out
    finally:
        con.close()


def _load_state_dir(state_dir: Path) -> tuple[list[dict[str, Any]], str, list[str]]:
    warnings: list[str] = []
    state_json = state_dir / "state.json"
    sqlite_path = state_dir / "state.sqlite3"
    if state_json.is_file():
        try:
            state = json.loads(state_json.read_text(encoding="utf-8-sig"))
            if isinstance(state, Mapping):
                units = state.get("units")
                units = list(units) if isinstance(units, list) else []
                meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
                state_copy = dict(state)
                state_copy["units"] = units
                state_copy["meta"] = meta
                return [state_copy], "state.json", warnings
            warnings.append(f"state_json_not_mapping:{state_dir}")
        except Exception as exc:  # pragma: no cover - defensive
            warnings.append(f"state_json_unreadable:{state_dir}:{type(exc).__name__}")
            if not sqlite_path.is_file():
                return [], "state.json", warnings
    if sqlite_path.is_file():
        try:
            papers = _read_state_sqlite(sqlite_path)
            return papers, "state.sqlite3", warnings
        except Exception as exc:  # pragma: no cover - defensive
            warnings.append(f"state_sqlite_unreadable:{state_dir}:{type(exc).__name__}")
            return [], "state.sqlite3", warnings
    warnings.append(f"state_files_missing:{state_dir}")
    return [], "missing", warnings


def discover_state_dirs(state_dirs: Any) -> tuple[list[Path], list[str], list[str]]:
    """Resolve one or more state roots / state dirs / state files to paper state dirs."""
    if state_dirs is None:
        raw_paths: list[Any] = []
    elif isinstance(state_dirs, (str, Path)):
        raw_paths = [state_dirs]
    else:
        raw_paths = list(state_dirs)
    dirs: list[Path] = []
    missing_roots: list[str] = []
    warnings: list[str] = []
    seen: set[str] = set()

    def add(path: Path) -> None:
        key = str(path.resolve()).lower()
        if key not in seen:
            seen.add(key)
            dirs.append(path.resolve())

    for raw in raw_paths:
        path = Path(raw).expanduser()
        try:
            path = path.resolve()
        except Exception:
            pass
        if not path.exists():
            missing_roots.append(str(path))
            warnings.append(f"state_root_missing:{path}")
            continue
        if path.is_file():
            if path.name in {"state.json", "state.sqlite3"}:
                add(path.parent)
            else:
                warnings.append(f"not_a_state_file:{path}")
            continue
        if path.is_dir():
            has_state = (path / "state.json").is_file() or (path / "state.sqlite3").is_file()
            if has_state:
                add(path)
                continue
            children = sorted([p for p in path.iterdir() if p.is_dir()], key=lambda p: p.name.lower())
            found = False
            for child in children:
                if (child / "state.json").is_file() or (child / "state.sqlite3").is_file():
                    add(child)
                    found = True
            if not found:
                warnings.append(f"state_dir_empty:{path}")
            continue
        warnings.append(f"state_path_unusable:{path}")
    return dirs, missing_roots, warnings


def _state_root_strings(state_dirs: Any) -> list[str]:
    if state_dirs is None:
        return []
    if isinstance(state_dirs, (str, Path)):
        return [str(Path(state_dirs))]
    if isinstance(state_dirs, Mapping):
        return []
    try:
        return [str(Path(p)) for p in state_dirs if isinstance(p, (str, Path))]
    except TypeError:
        return [str(state_dirs)]


def gate_from_state_dirs(state_dirs: Any) -> dict[str, Any]:
    """Read P6 state.json / state.sqlite3 read-only and summarise gate inputs.

    The summary includes units_total, tiers, topology, graphs, coverage, slots
    and legacy counts.  It never writes state, never computes a gold structure
    accuracy, and never reads the production database.  A state.sqlite3 is
    opened with SQLite mode=ro + PRAGMA query_only.
    """
    dirs, missing_roots, discovery_warnings = discover_state_dirs(state_dirs)
    papers: list[dict[str, Any]] = []
    warnings: list[str] = list(discovery_warnings)
    for state_dir in dirs:
        loaded, source, load_warnings = _load_state_dir(state_dir)
        warnings.extend(load_warnings)
        for state in loaded:
            units = state.get("units") if isinstance(state.get("units"), list) else []
            meta = state.get("meta") if isinstance(state.get("meta"), Mapping) else {}
            paper_id = state.get("paper_id") or meta.get("paper_id") or state_dir.name
            papers.append(_analyze_paper(str(paper_id), list(units), dict(meta), state,
                                         state_dir, source))

    tiers: Counter[str] = Counter({t: 0 for t in PROVENANCE_TIERS})
    topology: Counter[str] = Counter({t: 0 for t in SCHEME_TOPOLOGIES})
    graph_topology: Counter[str] = Counter()
    missing_slot_counts = {"reactant_smiles": 0, "product_smiles": 0, "conditions": 0, "yield": 0}
    legacy_examples: list[dict[str, Any]] = []
    legacy_total = 0
    flag_total = 0
    provenance_total = 0
    units_total = 0
    eligible_total = 0
    complete_total = 0
    extracted_eligible_total = 0
    extracted_complete_total = 0
    yield_expected_total = 0
    explicit_total = 0
    inferred_total = 0
    cov_app_total = 0
    cov_ext_total = 0
    cov_notapp_total = 0
    cov_app_known = True
    cov_ext_known = True
    cov_notapp_known = True
    applicable_units_total = 0
    graph_totals = {
        "total": 0, "applicable": 0, "not_applicable": 0,
        "applicable_edges": 0, "not_applicable_edges": 0, "extracted_edges": 0,
        "deduplicated": 0, "deduplicated_edges": 0,
    }
    graph_edges_known = True
    no_legacy_flags: list[bool | None] = []
    cov_dedup_total = 0
    cov_dedup_known = True
    reported_totals: Counter[str] = Counter()
    for paper in papers:
        units_total += int(paper.get("units_total") or 0)
        for key, value in (paper.get("tiers") or {}).items():
            tiers[key] += int(value or 0)
        for key, value in (paper.get("topology") or {}).items():
            topology[key] += int(value or 0)
        graphs = paper.get("graphs") or {}
        for key, value in (graphs.get("topology") or {}).items():
            graph_topology[key] += int(value or 0)
        for key in ("total", "applicable", "not_applicable", "deduplicated"):
            graph_totals[key] += int(graphs.get(key) or 0)
        for key in ("applicable_edges", "not_applicable_edges", "extracted_edges", "deduplicated_edges"):
            value = graphs.get(key)
            if value is None:
                graph_edges_known = False
            else:
                graph_totals[key] += int(value)
        cov = paper.get("coverage") or {}
        app = cov.get("applicable_reactions")
        ext = cov.get("extracted_reactions")
        notapp = cov.get("not_applicable_reactions")
        dedup = cov.get("deduplicated_reactions")
        if app is None:
            cov_app_known = False
        else:
            cov_app_total += int(app)
        if ext is None:
            cov_ext_known = False
        else:
            cov_ext_total += int(ext)
        if notapp is None:
            cov_notapp_known = False
        else:
            cov_notapp_total += int(notapp)
        if dedup is None:
            cov_dedup_known = False
        else:
            cov_dedup_total += int(dedup)
        applicable_units_total += int(cov.get("applicable_units") or 0)
        slots = paper.get("slots") or {}
        eligible_total += int(slots.get("eligible_reactions") or 0)
        complete_total += int(slots.get("complete_reactions") or 0)
        extracted_eligible_total += int(slots.get("extracted_eligible_reactions") or 0)
        extracted_complete_total += int(slots.get("extracted_complete_reactions") or 0)
        yield_expected_total += int(slots.get("yield_expected_units") or 0)
        explicit_total += int(slots.get("yield_expectation_explicit_units") or 0)
        inferred_total += int(slots.get("yield_expectation_inferred_units") or 0)
        for key, value in (slots.get("missing_slot_counts") or {}).items():
            missing_slot_counts[key] = missing_slot_counts.get(key, 0) + int(value or 0)
        legacy = paper.get("legacy") or {}
        legacy_total += int(legacy.get("legacy_cache_used") or 0)
        flag_total += int(legacy.get("units_with_legacy_cache_flag") or 0)
        provenance_total += int(legacy.get("units_with_legacy_provenance") or 0)
        legacy_examples.extend(list(legacy.get("examples") or []))
        no_legacy_flags.append(legacy.get("no_legacy_structure_cache"))
        warnings.extend(paper.get("warnings") or [])
        for key in ("applicable_reaction_edges", "legacy_cache_units", "reaction_graphs_total",
                    "not_applicable_graphs", "deduplicated_graphs"):
            value = (paper.get("reported_counts") or {}).get(key)
            if isinstance(value, int) and not isinstance(value, bool):
                reported_totals[key] += value

    state_available = bool(papers)
    if state_available:
        coverage = {
            "applicable_reactions": cov_app_total if cov_app_known else None,
            "extracted_reactions": cov_ext_total if cov_ext_known else None,
            "not_applicable_reactions": cov_notapp_total if cov_notapp_known else None,
            "deduplicated_reactions": cov_dedup_total if cov_dedup_known else None,
            "applicable_units": applicable_units_total,
            "basis": "state_summary" if len(papers) > 1 else (papers[0].get("coverage") or {}).get("basis"),
            "rate": (cov_ext_total / cov_app_total) if (cov_app_known and cov_ext_known and cov_app_total > 0) else None,
        }
        slots_summary = {
            "eligible_reactions": eligible_total,
            "complete_reactions": complete_total,
            "complete_slot_rate": (complete_total / eligible_total) if eligible_total > 0 else None,
            "extracted_eligible_reactions": extracted_eligible_total,
            "extracted_complete_reactions": extracted_complete_total,
            "missing_slot_counts": missing_slot_counts,
            "yield_expected_units": yield_expected_total,
            "yield_expectation_explicit_units": explicit_total,
            "yield_expectation_inferred_units": inferred_total,
        }
    else:
        coverage = {
            "applicable_reactions": None,
            "extracted_reactions": None,
            "not_applicable_reactions": None,
            "deduplicated_reactions": None,
            "applicable_units": 0,
            "basis": "unavailable",
            "rate": None,
        }
        slots_summary = {
            "eligible_reactions": None,
            "complete_reactions": None,
            "complete_slot_rate": None,
            "extracted_eligible_reactions": None,
            "extracted_complete_reactions": None,
            "missing_slot_counts": missing_slot_counts,
            "yield_expected_units": 0,
            "yield_expectation_explicit_units": 0,
            "yield_expectation_inferred_units": 0,
        }

    no_legacy_agg: bool | None
    known_flags = [f for f in no_legacy_flags if f is not None]
    if not known_flags:
        no_legacy_agg = None
    else:
        no_legacy_agg = all(known_flags)

    summary = {
        "schema": STATE_SUMMARY_SCHEMA,
        "generated_at": _utc_now(),
        "state_roots": _state_root_strings(state_dirs),
        "state_dirs": [str(d) for d in dirs],
        "missing_state_roots": missing_roots,
        "state_available": state_available,
        "papers_total": len(papers),
        "units_total": units_total,
        "tiers": dict(tiers),
        "topology": dict(topology),
        "graph_topology": dict(graph_topology),
        "graphs": {
            "total": graph_totals["total"],
            "applicable": graph_totals["applicable"],
            "not_applicable": graph_totals["not_applicable"],
            "deduplicated": graph_totals["deduplicated"],
            "applicable_edges": graph_totals["applicable_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "not_applicable_edges": graph_totals["not_applicable_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "extracted_edges": graph_totals["extracted_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "deduplicated_edges": graph_totals["deduplicated_edges"] if (state_available and graph_edges_known) else (0 if state_available else None),
            "topology": dict(graph_topology),
        },
        "coverage": coverage,
        "slots": slots_summary,
        "legacy": {
            "legacy_cache_used": legacy_total,
            "units_with_legacy_cache_flag": flag_total,
            "units_with_legacy_provenance": provenance_total,
            "no_legacy_structure_cache": no_legacy_agg,
            "examples": legacy_examples[:40],
        },
        "papers": papers,
        "reported_counts": dict(reported_totals) if state_available else {},
        "warnings": _dedupe(warnings),
    }
    return summary


def metrics_from_state_summary(summary: Any) -> dict[str, Any]:
    """Build explicit coverage/slot counts from a state summary (never gold)."""
    if not isinstance(summary, Mapping):
        return {}
    metrics: dict[str, Any] = {}
    cov = summary.get("coverage") if isinstance(summary.get("coverage"), Mapping) else {}
    app = cov.get("applicable_reactions")
    ext = cov.get("extracted_reactions")
    if app is not None and ext is not None:
        item: dict[str, Any] = {
            "applicable_reactions": app,
            "extracted_reactions": ext,
        }
        if cov.get("not_applicable_reactions") is not None:
            item["not_applicable_reactions"] = cov["not_applicable_reactions"]
        metrics["extractable_reaction_coverage"] = item
    slots = summary.get("slots") if isinstance(summary.get("slots"), Mapping) else {}
    eligible = slots.get("eligible_reactions")
    complete = slots.get("complete_reactions")
    if eligible is not None and complete is not None:
        metrics["complete_slot_rate"] = {
            "eligible_reactions": eligible,
            "complete_reactions": complete,
        }
    return metrics


def evaluate_state_dirs(state_dirs: Any, metrics: Any = None, sample: Any = None, *,
                        gold: Any = None, evaluated_at: str | None = None) -> dict[str, Any]:
    """Convenience helper: state summary + explicit metrics/gold/sample -> gate result.

    Explicit metrics override state-derived coverage/slot counts.  The state
    legacy count is always cross-checked into the structure gate.
    """
    summary = gate_from_state_dirs(state_dirs)
    merged = metrics_from_state_summary(summary)
    if isinstance(metrics, Mapping):
        if gold is None:
            for key in ("gold", "structure_gold", "gold_structures"):
                if key in metrics and metrics[key] is not None:
                    gold = metrics[key]
                    break
        if sample is None:
            for key in ("sample", "false_pass_sample", "samples", "false_pass_samples"):
                if key in metrics and metrics[key] is not None:
                    sample = metrics[key]
                    break
        merged.update(extract_metrics_payload(metrics))
    elif metrics is not None:
        merged = metrics  # let evaluate_gates flag invalid_metrics
    result = evaluate_gates(
        merged, sample=sample, gold=gold,
        state_legacy_cache_used=(summary.get("legacy") or {}).get("legacy_cache_used"),
        evaluated_at=evaluated_at,
    )
    result["state_summary"] = summary
    return result


# Friendly aliases for integration callers.
summarize_state_dirs = gate_from_state_dirs
load_state_summary = gate_from_state_dirs

__all__ = [
    "SCHEMA",
    "STATE_SUMMARY_SCHEMA",
    "THRESHOLDS",
    "GATE_KEYS",
    "PROVENANCE_TIERS",
    "TERMINAL_TIERS",
    "ACCURACY_TIERS",
    "CRITERIA",
    "NOTES",
    "normalize_metrics",
    "normalize_sample",
    "compute_structure_accuracy_from_gold",
    "evaluate_gates",
    "is_legacy_provenance",
    "extract_metrics_payload",
    "gate_from_state_dirs",
    "summarize_state_dirs",
    "load_state_summary",
    "metrics_from_state_summary",
    "evaluate_state_dirs",
    "load_json_file",
]
