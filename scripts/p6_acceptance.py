"""Read-only P6 acceptance gate CLI (JSON or Markdown report).

Examples
--------
    python -m chemex.scripts.p6_acceptance
    python -m chemex.scripts.p6_acceptance --state-root data/reactions/p6c_state/skills \
        --cohort-metrics docs/reports/cohort_metrics.json \
        --sample docs/reports/false_pass_sample.json --format md
    python -m chemex.scripts.p6_acceptance --gold docs/reports/gold_structures.json \
        --out docs/reports/acceptance_report.json
    python -m chemex.scripts.p6_acceptance --precheck --state-root data/reactions/p6c_state/skills \
        --out docs/reports/precheck_report.json

--precheck is the P6-C three-light precheck mode: it reads the state roots,
runs the five precheck hard gates (legacy cache reuse, forward complete slot
rate + no via shortcuts, GREEN step-verify pass rate, SI HRMS binding rate,
stereo-audit completeness) and emits a precheck JSON/Markdown report.  It does
not need --gold/--sample and never reports missing_gold/missing_sample as a
precheck failure.  It always keeps manual_review_unlocked=false, frozen=true
and human_confirmed=false because blind review is still pending; the report
exposes blind_review_ready = precheck.passed.  With --strict, exit 1 when the
precheck fails (0 otherwise).  Without --precheck the legacy acceptance gate
behaviour and schema are unchanged.

The command only reads P6 state (state.json / state.sqlite3 opened read-only),
explicit gold/sample JSON and optional cohort metrics.  It never touches the
production database, never writes state, and never signs human_confirmed.  The
only possible write is the optional --out report file, which is refused inside
P6 state directories or protected production/code directories.

Exit codes: 0 report generated (locked or unlocked); 1 with --strict when the
gate is locked; 2 on input/IO error.
"""
from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chemex.p6_gate import (  # noqa: E402
    GATE_KEYS,
    THRESHOLDS,
    evaluate_gates,
    extract_metrics_payload,
    gate_from_state_dirs,
    load_json_file,
    metrics_from_state_summary,
)

from chemex.p6c_triage import (  # noqa: E402
    CHECK_KEYS as PRECHECK_CHECK_KEYS,
    cohort_summary,
    precheck,
)

from chemex.paths import state_root

DEFAULT_STATE_ROOT = state_root()
REPORT_SCHEMA = "chemex.p6-acceptance.v1"
PRECHECK_REPORT_SCHEMA = "chemex.p6c-precheck-report.v1"
BLIND_REVIEW_NOTE = (
    "Blind review is still pending: precheck only prepares the sample. "
    "manual_review_unlocked=false, frozen=true, human_confirmed=false; "
    "M4 unlocks only after explicit frozen gold + blind false-pass sample pass the full acceptance gate."
)
PRECHECK_NOTES = [
    "Precheck only: gold structure accuracy and blind false-pass rate are NOT evaluated in --precheck mode.",
    BLIND_REVIEW_NOTE,
    "blind_review_ready mirrors precheck.passed; it never unlocks manual review by itself.",
    "human_confirmed is always false here; a human must confirm rows in the loopback workbench.",
    "Thresholds: legacy_cache_reused==0; forward complete_slot_rate>=0.95 with via_shortcut_units==0 and skipped_steps_remaining==0; GREEN step-verify pass rate==100%; SI HRMS binding>=0.90; stereo audit 100% or all GREEN audited.",
]
# Report output may go to reports/scratch, but never into production data or code.
PROTECTED_OUT_DIRS = (
    ROOT / "data" / "reactions",
    ROOT / "data" / "literature" / "registry",
    ROOT / "data" / "exports",
    ROOT / "code" / "chemex",
)


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


def _load_optional(path: str | None) -> Any:
    if not path:
        return None
    return load_json_file(path)


def _embedded_gold(cohort: Any) -> Any:
    if not isinstance(cohort, Mapping):
        return None
    for key in ("gold", "structure_gold", "gold_structures"):
        if key in cohort and cohort[key] is not None:
            return cohort[key]
    return None


def _embedded_sample(cohort: Any) -> Any:
    if not isinstance(cohort, Mapping):
        return None
    for key in ("sample", "false_pass_sample", "samples", "false_pass_samples"):
        if key in cohort and cohort[key] is not None:
            return cohort[key]
    return None


def build_report(args: argparse.Namespace) -> dict[str, Any]:
    """Build the acceptance report without writing anything."""
    state_roots = list(args.state_root) if getattr(args, "state_root", None) else [str(DEFAULT_STATE_ROOT)]
    summary = gate_from_state_dirs(state_roots)
    state_metrics = metrics_from_state_summary(summary)

    cohort = _load_optional(getattr(args, "cohort_metrics", None))
    cohort_is_mapping = isinstance(cohort, Mapping)
    cohort_metrics = extract_metrics_payload(cohort) if cohort_is_mapping else {}
    gold_payload = _load_optional(getattr(args, "gold", None))
    sample_payload = _load_optional(getattr(args, "sample", None))
    cli_warnings: list[str] = []
    if cohort is not None and not cohort_is_mapping:
        cli_warnings.append("cohort_metrics_not_a_mapping")

    gold_source: str | None = "file" if gold_payload is not None else None
    sample_source: str | None = "file" if sample_payload is not None else None
    if gold_payload is None:
        embedded = _embedded_gold(cohort)
        if embedded is not None:
            gold_payload = embedded
            gold_source = "cohort_metrics"
    if sample_payload is None:
        embedded = _embedded_sample(cohort)
        if embedded is not None:
            sample_payload = embedded
            sample_source = "cohort_metrics"
    if gold_source is None and "structure_accuracy" in cohort_metrics:
        gold_source = "cohort_metrics.structure_accuracy"
    if sample_source is None and "false_pass_rate" in cohort_metrics:
        sample_source = "cohort_metrics.false_pass_rate"

    merged = dict(state_metrics)
    merged.update(cohort_metrics)
    gate = evaluate_gates(
        merged,
        sample=sample_payload,
        gold=gold_payload,
        state_legacy_cache_used=(summary.get("legacy") or {}).get("legacy_cache_used"),
    )

    state_compact = {
        "state_available": summary.get("state_available"),
        "papers_total": summary.get("papers_total"),
        "units_total": summary.get("units_total"),
        "tiers": summary.get("tiers"),
        "topology": summary.get("topology"),
        "graph_topology": summary.get("graph_topology"),
        "graphs": {
            key: (summary.get("graphs") or {}).get(key)
            for key in ("total", "applicable", "not_applicable", "applicable_edges",
                        "not_applicable_edges", "extracted_edges", "deduplicated",
                        "deduplicated_edges", "topology")
        },
        "coverage": summary.get("coverage"),
        "slots": summary.get("slots"),
        "legacy": summary.get("legacy"),
        "reported_counts": summary.get("reported_counts"),
        "warnings": summary.get("warnings"),
    }
    explicit_keys = sorted(k for k in cohort_metrics if k in GATE_KEYS)
    explicit_cov = ("extractable_reaction_coverage" in cohort_metrics) or (
        "applicable_reactions" in cohort_metrics and "extracted_reactions" in cohort_metrics
    )
    explicit_slot = ("complete_slot_rate" in cohort_metrics) or (
        "eligible_reactions" in cohort_metrics and "complete_reactions" in cohort_metrics
    )
    coverage_source = (
        "explicit_metrics" if explicit_cov
        else "state" if "extractable_reaction_coverage" in state_metrics else None
    )
    slot_source = (
        "explicit_metrics" if explicit_slot
        else "state" if "complete_slot_rate" in state_metrics else None
    )
    inputs = {
        "state_roots": [str(p) for p in state_roots],
        "state_dirs": summary.get("state_dirs"),
        "state_available": summary.get("state_available"),
        "cohort_metrics": getattr(args, "cohort_metrics", None),
        "gold": getattr(args, "gold", None),
        "sample": getattr(args, "sample", None),
        "out": None,
        "read_only": True,
        "state_metric_keys": sorted(state_metrics),
        "explicit_metric_keys": explicit_keys,
        "coverage_source": coverage_source,
        "slot_source": slot_source,
        "gold_source": gold_source,
        "sample_source": sample_source,
        "thresholds": dict(THRESHOLDS),
    }
    report: dict[str, Any] = {
        **gate,
        "schema": REPORT_SCHEMA,
        "gate_schema": gate.get("schema"),
        "inputs": inputs,
        "state": state_compact,
        "state_summary": summary,
        "warnings": _dedupe(list(gate.get("warnings") or []) + list(summary.get("warnings") or []) + cli_warnings),
    }
    return report


def build_precheck_report(args: argparse.Namespace) -> dict[str, Any]:
    """Build a P6-C precheck report (read-only; never needs gold/sample)."""
    state_roots = list(args.state_root) if getattr(args, "state_root", None) else [str(DEFAULT_STATE_ROOT)]
    cohort = cohort_summary(state_roots)
    pre = precheck(cohort)
    warnings = _dedupe(list(cohort.get("warnings") or []) + list(pre.get("warnings") or []))
    ignored: list[str] = []
    for flag, value in (("--gold", getattr(args, "gold", None)),
                        ("--sample", getattr(args, "sample", None)),
                        ("--cohort-metrics", getattr(args, "cohort_metrics", None))):
        if value:
            ignored.append(flag)
    if ignored:
        warnings.append("precheck_ignores: " + ",".join(ignored) + " (gold/sample/cohort metrics are not part of precheck)")
    notes = _dedupe(list(pre.get("notes") or []) + PRECHECK_NOTES)
    inputs = {
        "state_roots": [str(p) for p in state_roots],
        "state_dirs": cohort.get("state_dirs"),
        "state_available": cohort.get("state_available"),
        "gold": getattr(args, "gold", None),
        "sample": getattr(args, "sample", None),
        "cohort_metrics": getattr(args, "cohort_metrics", None),
        "ignored_inputs": ignored,
        "out": None,
        "read_only": True,
        "mode": "precheck",
        "needs_gold": False,
        "needs_sample": False,
        "thresholds": dict(pre.get("thresholds") or {}),
    }
    report: dict[str, Any] = {
        "schema": PRECHECK_REPORT_SCHEMA,
        "mode": "precheck",
        "generated_at": pre.get("generated_at"),
        "passed": bool(pre.get("passed")),
        "precheck": pre,
        "checks": pre.get("checks"),
        "failures": list(pre.get("failures") or []),
        "failure_details": pre.get("failure_details") or {},
        "counts": pre.get("counts"),
        "reported_hrms_bind_rate": pre["counts"]["reported_hrms_bind_rate"],
        "global_hrms_coverage": pre["counts"]["global_hrms_coverage"],
        "notes": notes,
        "warnings": warnings,
        "blind_review_ready": bool(pre.get("passed")),
        "blind_review_pending": True,
        "manual_review_unlocked": False,
        "frozen": True,
        "human_confirmed": False,
        "m4_state": "frozen_pending_blind_review",
        "gold_required_for_precheck": False,
        "sample_required_for_precheck": False,
        "cohort": cohort,
        "inputs": inputs,
    }
    return report


def _fmt_opt(value: Any) -> str:
    if value is None:
        return "missing"
    if isinstance(value, float):
        return f"{value:.4f}"
    return str(value)


def render_precheck_markdown(report: Mapping[str, Any]) -> str:
    """Render a human-readable Markdown P6-C precheck report."""
    lines: list[str] = []
    passed = bool(report.get("passed"))
    lines.append("# ChemEx P6-C precheck report")
    lines.append("")
    lines.append(f"- **Precheck passed:** {'YES' if passed else 'NO'}")
    lines.append(f"- **Blind review ready:** {'YES' if report.get('blind_review_ready') else 'NO'}")
    lines.append(f"- **Blind review pending:** {report.get('blind_review_pending')}")
    lines.append(f"- **Manual review unlocked:** {'YES' if report.get('manual_review_unlocked') else 'NO'} (precheck never unlocks)")
    lines.append(f"- **Frozen:** {report.get('frozen')}")
    lines.append(f"- **M4 state:** {report.get('m4_state')}")
    lines.append(f"- **Human confirmed:** {report.get('human_confirmed')} (the gate never signs; manual review is still required)")
    lines.append(f"- **Evaluated at:** {report.get('generated_at')}")
    lines.append("")
    lines.append("## Precheck hard gates")
    lines.append("")
    lines.append("| Check | Value | Threshold | Status | Detail |")
    lines.append("|---|---|---|---|---|")
    checks = report.get("checks") or {}
    for key in PRECHECK_CHECK_KEYS:
        check = checks.get(key) or {}
        operator = check.get("operator", ">=")
        threshold = check.get("threshold")
        status = "PASS" if check.get("passed") else "FAIL"
        lines.append(
            f"| {key} | {_fmt_opt(check.get('value'))} | {operator} {threshold} | {status} | {check.get('detail')} |"
        )
    lines.append("")
    lines.append("## Failures")
    lines.append("")
    failures = report.get("failures") or []
    details = report.get("failure_details") or {}
    if failures:
        for code in failures:
            lines.append(f"- `{code}`: {details.get(code, '')}")
    else:
        lines.append("- none")
    lines.append("")
    counts = report.get("counts") or {}
    lines.append("## Counts summary")
    lines.append("")
    lights = counts.get("triage_lights") or {}
    lines.append(f"- Triage lights: GREEN={lights.get('GREEN')}, YELLOW={lights.get('YELLOW')}, RED={lights.get('RED')} (units={counts.get('units_total')})")
    lines.append(f"- Forward slots: {counts.get('forward_complete_reactions')}/{counts.get('forward_eligible_reactions')} = {_fmt_opt(counts.get('forward_complete_slot_rate'))}; via_shortcut_units={counts.get('via_shortcut_units')}; skipped_steps_remaining={counts.get('skipped_steps_remaining')}")
    lines.append(f"- GREEN step-verify: {counts.get('green_step_verify_passed_units')}/{lights.get('GREEN', 0)}; inferred bridge closed={counts.get('inferred_bridge_closed_units')}/{counts.get('inferred_bridged_units')}")
    lines.append(f"- Global HRMS coverage (observational only): {_fmt_opt(counts.get('global_hrms_coverage'))}")
    lines.append(f"- Unbound: {counts.get('hrms_unbound_units')}, documented non-reports: {counts.get('hrms_not_reported_units')}")
    lines.append(f"- SI HRMS match/reported: {counts.get('si_hrms_bound_units')}/{counts.get('si_hrms_eligible_units')} = {_fmt_opt(counts.get('si_hrms_binding_rate'))} (SI papers={counts.get('si_papers_total')}; non-SI papers excluded={counts.get('si_papers_without_si')})")
    lines.append(f"- Stereo audit: done={counts.get('stereo_audit_done_units')}/{counts.get('units_total')}; stereo_flag_units={counts.get('stereo_flag_units')}; GREEN leaks flag/missing/warning={counts.get('green_with_stereo_flag_units')}/{counts.get('green_missing_stereo_audit_units')}/{counts.get('green_stereo_warning_units')}")
    lines.append(f"- Legacy cache reused: {counts.get('legacy_cache_reused')}")
    lines.append("")
    cohort = report.get("cohort") or {}
    papers = cohort.get("papers") or []
    lines.append("## Cohort (read-only)")
    lines.append("")
    if papers:
        lines.append("| Paper | Units | GREEN | YELLOW | RED | Forward | Slot rate | SI HRMS match/reported | Legacy | Via shortcut | Skipped | State source |")
        lines.append("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for paper in papers:
            lights_p = paper.get("lights") or {}
            si = paper.get("si_hrms") or {}
            lines.append(
                f"| {paper.get('paper_id')} | {paper.get('units_total')} | {lights_p.get('GREEN')} | {lights_p.get('YELLOW')} | {lights_p.get('RED')} | "
                f"{paper.get('forward_units')} | {_fmt_opt(paper.get('forward_complete_slot_rate'))} | {si.get('bound')}/{si.get('eligible')} ({si.get('basis')}) | "
                f"{paper.get('legacy_cache_reused')} | {paper.get('via_shortcut_units')} | {paper.get('skipped_steps_remaining')} | {paper.get('state_source')} |"
            )
    else:
        lines.append("- no state papers found")
    lines.append("")
    warnings = report.get("warnings") or []
    if warnings:
        lines.append("## Warnings")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")
    lines.append("## Inputs")
    lines.append("")
    inputs = report.get("inputs") or {}
    for key in ("state_roots", "state_dirs", "mode", "gold", "sample", "cohort_metrics", "ignored_inputs", "out"):
        lines.append(f"- {key}: {inputs.get(key)}")
    lines.append("")
    lines.append("## Notes")
    lines.append("")
    for note in report.get("notes") or []:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def _fmt_rate(value: Any) -> str:
    if value is None:
        return "missing"
    try:
        f = float(value)
    except (TypeError, ValueError):
        return str(value)
    return f"{f:.4f} ({f * 100:.2f}%)"


def render_markdown(report: Mapping[str, Any]) -> str:
    """Render a human-readable Markdown acceptance report."""
    lines: list[str] = []
    unlocked = bool(report.get("manual_review_unlocked"))
    lines.append("# ChemEx P6 acceptance gate report")
    lines.append("")
    lines.append(f"- **Manual review unlocked:** {'YES' if unlocked else 'NO'}")
    lines.append(f"- **M4 state:** {report.get('m4_state')}")
    lines.append(f"- **Frozen:** {report.get('frozen')}")
    lines.append(f"- **Eligible:** {report.get('eligible')}")
    lines.append(f"- **All gates passed:** {report.get('all_gates_passed')}")
    lines.append(f"- **Evaluated at:** {report.get('evaluated_at')}")
    lines.append(f"- **Human confirmed:** {report.get('human_confirmed')} (the gate never signs; manual review is still required)")
    lines.append("")
    lines.append("## Hard gates")
    lines.append("")
    lines.append("| Gate | Value | Threshold | Status | Basis | Counts |")
    lines.append("|---|---|---|---|---|---|")
    checks = report.get("checks") or {}
    for key in GATE_KEYS:
        check = checks.get(key) or {}
        counts = check.get("counts") or {}
        if key == "extractable_reaction_coverage":
            count_text = f"{counts.get('extracted_reactions')}/{counts.get('applicable_reactions')}"
        elif key == "structure_accuracy":
            count_text = f"{counts.get('structures_correct_eligible')}/{counts.get('structures_expected')}"
        elif key == "complete_slot_rate":
            count_text = f"{counts.get('complete_reactions')}/{counts.get('eligible_reactions')}"
        else:
            count_text = (f"effective {counts.get('effective_false_pass_count')}/"
                          f"{counts.get('sample_size')} (unsure={counts.get('unsure_count')})")
        threshold = f"{check.get('operator', '>=')} {check.get('threshold')}"
        if key == "false_pass_rate":
            threshold += f", n>={check.get('min_sample_size', int(THRESHOLDS['min_false_pass_sample']))}"
        status = "PASS" if check.get("passed") else str(check.get("status", "fail")).upper()
        lines.append(f"| {key} | {_fmt_rate(check.get('value'))} | {threshold} | {status} | {check.get('basis')} | {count_text} |")
    lines.append("")
    failures = report.get("failures") or []
    lines.append("## Failures")
    lines.append("")
    if failures:
        details = report.get("failure_details") or {}
        for code in failures:
            lines.append(f"- `{code}`: {details.get(code, '')}")
    else:
        lines.append("- none")
    lines.append("")
    lines.append("## Missing data")
    lines.append("")
    missing = report.get("missing_data") or []
    lines.append("- " + (", ".join(missing) if missing else "none"))
    lines.append("")
    lines.append("## Gate details")
    lines.append("")
    for key in GATE_KEYS:
        check = checks.get(key) or {}
        lines.append(f"- **{key}**: {check.get('detail')} [{check.get('status')}]")
        warnings = check.get("warnings") or []
        for warning in warnings:
            lines.append(f"  - warning: {warning}")
    lines.append("")
    state = report.get("state") or {}
    lines.append("## P6 state summary (read-only)")
    lines.append("")
    lines.append(f"- State available: {state.get('state_available')} (papers={state.get('papers_total')}, units={state.get('units_total')})")
    lines.append(f"- Tiers: {json.dumps(state.get('tiers'), ensure_ascii=False, sort_keys=True)}")
    lines.append(f"- Topology (units): {json.dumps(state.get('topology'), ensure_ascii=False, sort_keys=True)}")
    graphs = state.get("graphs") or {}
    lines.append(f"- Graphs: total={graphs.get('total')}, applicable={graphs.get('applicable')}, "
                 f"not_applicable={graphs.get('not_applicable')}, applicable_edges={graphs.get('applicable_edges')}, "
                 f"extracted_edges={graphs.get('extracted_edges')}")
    slots = state.get("slots") or {}
    lines.append(f"- Slots: complete={slots.get('complete_reactions')}/{slots.get('eligible_reactions')}, "
                 f"missing={json.dumps(slots.get('missing_slot_counts'), ensure_ascii=False, sort_keys=True)}, "
                 f"yield_expected={slots.get('yield_expected_units')} "
                 f"(explicit={slots.get('yield_expectation_explicit_units')}, "
                 f"inferred={slots.get('yield_expectation_inferred_units')})")
    legacy = state.get("legacy") or {}
    lines.append(f"- Legacy cache: used={legacy.get('legacy_cache_used')}, "
                 f"flag_units={legacy.get('units_with_legacy_cache_flag')}, "
                 f"provenance_units={legacy.get('units_with_legacy_provenance')}")
    papers = (report.get("state_summary") or {}).get("papers") or []
    if papers:
        lines.append("")
        lines.append("| Paper | Units | Tiers | Topology | Coverage | Slots | Legacy | State source |")
        lines.append("|---|---|---|---|---|---|---|---|")
        for paper in papers:
            cov = paper.get("coverage") or {}
            pslots = paper.get("slots") or {}
            lines.append(
                f"| {paper.get('paper_id')} | {paper.get('units_total')} | "
                f"{json.dumps(paper.get('tiers'), ensure_ascii=False, sort_keys=True)} | "
                f"{json.dumps(paper.get('topology'), ensure_ascii=False, sort_keys=True)} | "
                f"{cov.get('extracted_reactions')}/{cov.get('applicable_reactions')} ({cov.get('basis')}) | "
                f"{pslots.get('complete_reactions')}/{pslots.get('eligible_reactions')} | "
                f"{(paper.get('legacy') or {}).get('legacy_cache_used')} | {paper.get('state_source')} |"
            )
    lines.append("")
    warnings = report.get("warnings") or []
    if warnings:
        lines.append("## Warnings")
        lines.append("")
        for warning in warnings:
            lines.append(f"- {warning}")
        lines.append("")
    lines.append("## Inputs")
    lines.append("")
    inputs = report.get("inputs") or {}
    for key in ("state_roots", "cohort_metrics", "gold", "sample", "coverage_source",
                "slot_source", "gold_source", "sample_source", "out"):
        lines.append(f"- {key}: {inputs.get(key)}")
    lines.append("")
    lines.append("## Notes")
    lines.append("")
    for note in report.get("notes") or []:
        lines.append(f"- {note}")
    lines.append("")
    return "\n".join(lines)


def _is_within(path: Path, parent: Path) -> bool:
    try:
        path.resolve().relative_to(parent.resolve())
        return True
    except ValueError:
        return False


def guard_out_path(out: str | Path, summary: Mapping[str, Any]) -> Path:
    """Refuse --out inside read-only state or protected production/code dirs."""
    out_path = Path(out).expanduser().resolve()
    if out_path.exists() and out_path.is_dir():
        raise ValueError("--out must be a file path, not a directory")
    protected: list[Path] = [Path(p) for p in (summary.get("state_dirs") or [])]
    protected.extend(Path(p) for p in (summary.get("state_roots") or []) if p)
    protected.extend(PROTECTED_OUT_DIRS)
    for parent in protected:
        if _is_within(out_path, parent):
            raise ValueError(f"--out must not be inside a read-only state or protected directory: {parent}")
    return out_path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m chemex.scripts.p6_acceptance",
        description=(
            "Read-only ChemEx P6 acceptance gate: coverage >=95%, structure accuracy >=90%, "
            "complete slot rate >=90%, false-pass rate <=5% (n>=20). Gold and sample data must be "
            "provided explicitly; missing data keeps M4 frozen."
        ),
    )
    parser.add_argument(
        "--state-root", action="append", default=None,
        help="P6 state root, paper state dir, or state.json/sqlite3 path (repeatable; default: data/reactions/p6c_state/skills)",
    )
    parser.add_argument("--cohort-metrics", default=None, help="optional JSON with explicit gate metrics/counts")
    parser.add_argument("--gold", default=None, help="optional explicit frozen gold JSON (structure records or counts)")
    parser.add_argument("--sample", default=None, help="optional false-pass blind-review sample JSON (list or aggregate counts)")
    parser.add_argument("--out", default=None, help="optional report output file (only write; JSON or Markdown by format)")
    parser.add_argument("--format", choices=["json", "md"], default=None, help="stdout/out format (default: json, or md for .md --out)")
    parser.add_argument("--strict", action="store_true", help="exit 1 when the legacy gate is locked, or when --precheck fails")
    parser.add_argument(
        "--precheck", action="store_true",
        help="P6-C precheck mode: read state roots, run the 5 precheck hard gates, emit precheck JSON/MD; needs no gold/sample",
    )
    return parser


def _emit(text: str, out_path: Path | None) -> None:
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    print(text)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if getattr(args, "precheck", False):
            report = build_precheck_report(args)
            fmt = args.format
            if fmt is None:
                out_suffix = Path(args.out).suffix.lower() if args.out else ""
                fmt = "md" if out_suffix in {".md", ".markdown"} else "json"
            out_path: Path | None = None
            if args.out:
                out_path = guard_out_path(args.out, report.get("cohort") or {})
                report.setdefault("inputs", {})["out"] = str(out_path)
            if fmt == "md":
                text = render_precheck_markdown(report)
            else:
                text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
            _emit(text, out_path)
            if args.strict and not report.get("passed"):
                return 1
            return 0
        report = build_report(args)
        fmt = args.format
        if fmt is None:
            out_suffix = Path(args.out).suffix.lower() if args.out else ""
            fmt = "md" if out_suffix in {".md", ".markdown"} else "json"
        out_path = None
        if args.out:
            out_path = guard_out_path(args.out, report.get("state_summary") or {})
            report.setdefault("inputs", {})["out"] = str(out_path)
        if fmt == "md":
            text = render_markdown(report)
        else:
            text = json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True)
        _emit(text, out_path)
        if args.strict and not report.get("manual_review_unlocked"):
            return 1
        return 0
    except (FileNotFoundError, json.JSONDecodeError, ValueError, OSError) as exc:
        print(f"p6_acceptance: error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
