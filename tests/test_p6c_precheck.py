from __future__ import annotations

import json
import subprocess
import sys
import pytest
from chemex.p6c_triage import CHECK_KEYS, cohort_summary, precheck
from chemex.scripts import p6_acceptance
from chemex.tests.test_p6c_triage import (
    ROOT,
    _audit,
    _unit,
    _negative,
    _si_docs,
    _main_docs,
    _write_state,
    _snapshot,
    _good_root,
    _base_metrics,
)


# ---------------------------------------------------------------------------
# precheck: 5 hard gates & boundaries
# ---------------------------------------------------------------------------


def _metrics_precheck(**overrides):
    metrics = _base_metrics()
    metrics.update(overrides)
    return precheck(metrics)


def test_precheck_passes_with_good_state_and_metrics():
    result = _metrics_precheck()
    assert result["schema"] == "chemex.p6c-precheck.v1"
    assert result["passed"] is True
    assert result["failures"] == []
    assert list(result["checks"].keys()) == list(CHECK_KEYS)
    for key in CHECK_KEYS:
        check = result["checks"][key]
        assert check["passed"] is True
        assert {"passed", "value", "threshold", "detail"} <= set(check)
    assert result["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(1.0)
    assert result["checks"]["si_hrms_binding_rate"]["value"] == pytest.approx(0.9)
    assert result["checks"]["green_step_verify_pass_rate"]["value"] == pytest.approx(1.0)
    assert result["checks"]["stereo_audit_complete"]["passed"] is True
    assert result["counts"]["triage_lights"] == {"GREEN": 5, "YELLOW": 0, "RED": 0}
    assert result["counts"]["si_hrms_bound_units"] == 90
    assert result["counts"]["si_hrms_eligible_units"] == 100
    assert result["notes"]
    assert any("Blind review" in note for note in result["notes"])
    # Pure metrics: no missing_gold / missing_sample anywhere.
    assert "missing_gold" not in result["failures"]
    assert "missing_sample" not in result["failures"]

    # No state at all -> fails closed on every gate.
    empty = precheck()
    assert empty["passed"] is False
    assert set(empty["failures"]) >= {
        "legacy_cache_metrics_missing", "forward_slot_metrics_missing",
        "no_green_units", "si_hrms_metrics_missing", "stereo_audit_unverifiable",
    }


def test_precheck_forward_slot_boundary_0949_vs_095():
    below = _metrics_precheck(forward_eligible_reactions=1000, forward_complete_reactions=949)
    assert below["passed"] is False
    check = below["checks"]["forward_complete_slot_rate"]
    assert check["passed"] is False
    assert check["value"] == pytest.approx(0.949)
    assert "forward_slot_rate_below_threshold" in below["failures"]

    at = _metrics_precheck(forward_eligible_reactions=1000, forward_complete_reactions=950)
    assert at["checks"]["forward_complete_slot_rate"]["passed"] is True
    assert at["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(0.95)
    assert at["passed"] is True

    # 19/20 == 0.95 passes; 18/20 == 0.90 fails.
    assert _metrics_precheck(forward_eligible_reactions=20, forward_complete_reactions=19)["passed"] is True
    below2 = _metrics_precheck(forward_eligible_reactions=20, forward_complete_reactions=18)
    assert below2["checks"]["forward_complete_slot_rate"]["passed"] is False

    # Zero denominator fails closed even when all reported complete counts are 0.
    zero = _metrics_precheck(forward_eligible_reactions=0, forward_complete_reactions=0)
    assert zero["passed"] is False
    assert "forward_slot_zero_denominator" in zero["failures"]


def test_precheck_forward_slots_inferred_from_units(tmp_path):
    # 19/20 complete = 0.95 -> pass.
    root_ok = _good_root(tmp_path / "ok", n=20)
    paper = root_ok / "P_SI" / "state.json"
    state = json.loads(paper.read_text(encoding="utf-8"))
    state["units"][0]["conditions"] = {}
    paper.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res_ok = precheck(root_ok)
    assert res_ok["passed"] is True, res_ok["failures"]
    c2 = res_ok["checks"]["forward_complete_slot_rate"]
    assert c2["value"] == pytest.approx(0.95)
    assert c2["counts"]["forward_complete_reactions"] == 19
    assert c2["counts"]["forward_eligible_reactions"] == 20
    assert res_ok["counts"]["forward_basis"] == "inferred_units"

    # 18/20 complete = 0.90 -> fail.
    state["units"][1]["conditions"] = {}
    paper.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res_bad = precheck(root_ok)
    assert res_bad["passed"] is False
    assert "forward_slot_rate_below_threshold" in res_bad["failures"]
    assert res_bad["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(0.90)

    # Negative outcomes leave the forward denominator: 2 negative units without
    # conditions/product do not drag the rate below 0.95.
    root_neg = tmp_path / "neg" / "skills"
    units = [_unit(f"u{i:02d}", f"A{i:02d}") for i in range(20)]
    units += [_negative("n1", "N1", outcome="trace")]
    _write_state(root_neg, "P_SI", units)
    res_neg = precheck(root_neg)
    assert res_neg["passed"] is True, res_neg["failures"]
    assert res_neg["checks"]["forward_complete_slot_rate"]["counts"]["forward_eligible_reactions"] == 20
    assert res_neg["counts"]["triage_lights"]["YELLOW"] == 1


def test_precheck_hrms_binding_boundary_0899_vs_090():
    below = _metrics_precheck(si_hrms_bound_units=899, si_hrms_eligible_units=1000)
    assert below["passed"] is False
    check = below["checks"]["si_hrms_binding_rate"]
    assert check["passed"] is False
    assert check["value"] == pytest.approx(0.899)
    assert "si_hrms_binding_rate_below_threshold" in below["failures"]

    at = _metrics_precheck(si_hrms_bound_units=900, si_hrms_eligible_units=1000)
    assert at["checks"]["si_hrms_binding_rate"]["passed"] is True
    assert at["checks"]["si_hrms_binding_rate"]["value"] == pytest.approx(0.9)
    assert at["passed"] is True

    # 9/10 == 0.9 passes, 8/10 == 0.8 fails.
    assert _metrics_precheck(si_hrms_bound_units=9, si_hrms_eligible_units=10)["passed"] is True
    assert _metrics_precheck(si_hrms_bound_units=8, si_hrms_eligible_units=10)["passed"] is False

    # Zero eligible units fails closed (no SI papers / no forward units).
    zero = _metrics_precheck(si_hrms_bound_units=0, si_hrms_eligible_units=0)
    assert zero["passed"] is False
    assert "si_hrms_zero_eligible_units" in zero["failures"]


def test_precheck_hrms_inferred_from_units_and_no_si_papers_excluded(tmp_path):
    # SI paper: 10 forward units; 9 with HRMS target bound, 1 visual_only -> 0.9 pass.
    for n_bound, expected_pass in ((10, True), (9, True), (8, False)):
        root = tmp_path / f"b{n_bound}" / "skills"
        units = []
        for i in range(10):
            if i < n_bound:
                units.append(_unit(f"u{i:02d}", f"A{i:02d}"))
            else:
                units.append(_unit(
                    f"u{i:02d}", f"A{i:02d}", hrms_state="missing", hrms_status=None,
                    hrms_target={}, hrms_result={}, verification_strength="visual_only",
                ))
        # A paper without SI (like W200) must be excluded from the SI denominator.
        w200_units = [
            _unit(f"w{i:02d}", f"W{i:02d}", hrms_state="missing", hrms_status=None,
                  hrms_target={}, hrms_result={}, verification_strength="visual_only")
            for i in range(5)
        ]
        _write_state(root, "P_SI", units, docs=_si_docs("P_SI"))
        _write_state(root, "W200", w200_units, docs=_main_docs("W200"))
        res = precheck(root)
        c4 = res["checks"]["si_hrms_binding_rate"]
        assert c4["counts"]["si_hrms_eligible_units"] == 10
        assert c4["counts"]["si_hrms_bound_units"] == n_bound
        assert c4["value"] == pytest.approx(n_bound / 10)
        assert c4["passed"] is expected_pass
        assert res["passed"] is expected_pass
        assert c4["counts"]["si_papers_total"] == 1
        assert c4["counts"]["si_papers_without_si"] == 1
        assert c4["basis"] == "inferred_units"
        assert res["counts"]["green"] == n_bound
        if not expected_pass:
            assert "si_hrms_binding_rate_below_threshold" in res["failures"]
        # W200 units never count as GREEN (visual_only) and never enter SI denominator.
        assert res["counts"]["triage_lights"]["GREEN"] == n_bound
        assert res["counts"]["triage_lights"]["YELLOW"] == (10 - n_bound) + 5


def test_precheck_legacy_gt_zero_fails(tmp_path):
    root = _good_root(tmp_path, n=3)
    res = precheck(root)
    assert res["passed"] is True
    assert res["checks"]["legacy_cache_reused"]["value"] == 0

    # Metrics-declared legacy > 0 fails.
    bad = _metrics_precheck(legacy_cache_reused=1)
    assert bad["passed"] is False
    assert "legacy_cache_reused" in bad["failures"]
    assert bad["checks"]["legacy_cache_reused"]["passed"] is False
    assert bad["checks"]["legacy_cache_reused"]["value"] == 1

    # Unit-level legacy flag also fails (via cohort inference), and the unit is RED.
    root2 = tmp_path / "legacy" / "skills"
    units = [_unit("g1", "G1"), _unit("g2", "G2", legacy_cache=True)]
    _write_state(root2, "P_SI", units)
    res2 = precheck(root2)
    assert res2["passed"] is False
    assert "legacy_cache_reused" in res2["failures"]
    assert res2["checks"]["legacy_cache_reused"]["value"] == 1
    assert res2["counts"]["triage_lights"]["RED"] == 1

    # A lower declared count cannot hide unit-level legacy reuse (conservative max).
    root3 = _good_root(tmp_path / "decl", n=2)
    res3 = precheck(root3, metrics={"legacy_cache_reused": 2})
    assert res3["checks"]["legacy_cache_reused"]["value"] == 2
    assert res3["passed"] is False


def test_precheck_via_shortcut_and_skipped_steps_fail(tmp_path):
    # Metrics-only: slot rate 100% but via shortcut > 0 -> fail.
    via = _metrics_precheck(via_shortcut_units=1)
    assert via["passed"] is False
    assert "via_shortcut_units" in via["failures"]
    assert via["checks"]["forward_complete_slot_rate"]["passed"] is False

    # skipped steps > 0 -> fail.
    skipped = _metrics_precheck(skipped_steps_remaining=2)
    assert skipped["passed"] is False
    assert "skipped_steps_remaining" in skipped["failures"]

    # Unit-derived: via_node_ids and derivation.skipped_steps are detected.
    root = _good_root(tmp_path / "via", n=20)
    state_path = root / "P_SI" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["units"][0]["via_node_ids"] = ["undrawn-node-1"]
    state["units"][0]["derivation"]["skipped_steps"] = 2
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res = precheck(root)
    assert res["passed"] is False
    assert "via_shortcut_units" in res["failures"]
    assert "skipped_steps_remaining" in res["failures"]
    c2 = res["checks"]["forward_complete_slot_rate"]["counts"]
    assert c2["via_shortcut_units"] == 1
    assert c2["skipped_steps_remaining"] == 2
    assert c2["via_shortcut_units_inferred"] == 1
    assert c2["skipped_steps_remaining_inferred"] == 2
    # Slot rate itself is still 100%, so the failure is only about the shortcut.
    assert res["checks"]["forward_complete_slot_rate"]["value"] == pytest.approx(1.0)


def test_precheck_stereo_flag_not_green_and_stereo_leaks_fail(tmp_path):
    # 19 clean GREEN + 1 stereo_flag unit -> YELLOW, not GREEN; precheck still passes.
    root = tmp_path / "stereo" / "skills"
    units = [_unit(f"u{i:02d}", f"A{i:02d}") for i in range(19)]
    units.append(_unit("sf", "SF", stereo_flag=True, stereo_audit=_audit(stereo_flag=True)))
    _write_state(root, "P_SI", units)
    res = precheck(root)
    assert res["counts"]["triage_lights"] == {"GREEN": 19, "YELLOW": 1, "RED": 0}
    assert res["checks"]["green_step_verify_pass_rate"]["counts"]["green_units"] == 19
    assert res["checks"]["green_step_verify_pass_rate"]["passed"] is True
    assert res["checks"]["stereo_audit_complete"]["counts"]["green_with_stereo_flag_units"] == 0
    assert res["checks"]["stereo_audit_complete"]["counts"]["stereo_flag_units"] == 1
    assert res["passed"] is True, res["failures"]

    # Explicit leak counts (e.g. from an external sampler) fail check 5.
    for key, code in (
        ("green_with_stereo_flag_units", "stereo_flag_in_green"),
        ("green_missing_stereo_audit_units", "green_missing_stereo_audit"),
        ("green_stereo_warning_units", "green_stereo_warning"),
    ):
        leak = precheck(root, metrics={key: 1})
        assert leak["passed"] is False
        assert leak["checks"]["stereo_audit_complete"]["passed"] is False
        assert code in leak["failures"]

    # Declared GREEN total larger than classified GREEN units -> inconsistent -> fail.
    inflated = precheck(root, metrics={"triage_lights": {"GREEN": 20, "YELLOW": 0, "RED": 0}})
    assert inflated["passed"] is False
    assert "green_step_verify_below_100pct" in inflated["failures"]
    assert "green_missing_stereo_audit" in inflated["failures"]
    assert inflated["checks"]["green_step_verify_pass_rate"]["value"] == pytest.approx(19 / 20)


def test_precheck_missing_stereo_audit_yields_no_green(tmp_path):
    root = tmp_path / "noaudit" / "skills"
    units = [_unit(f"u{i:02d}", f"A{i:02d}", stereo_audit={}) for i in range(4)]
    _write_state(root, "P_SI", units)
    res = precheck(root)
    assert res["passed"] is False
    assert res["counts"]["triage_lights"]["GREEN"] == 0
    assert res["counts"]["stereo_audit_done_units"] == 0
    assert "no_green_units" in res["failures"]
    assert "stereo_audit_incomplete" in res["failures"]
    assert res["checks"]["stereo_audit_complete"]["passed"] is False

    # One unit missing step_verify is YELLOW, the other stays GREEN: precheck passes with green=1.
    root2 = tmp_path / "nostep" / "skills"
    _write_state(root2, "P_SI", [_unit("u1", "A1", step_verify={}), _unit("u2", "A2")])
    res2 = precheck(root2)
    assert res2["passed"] is True, res2["failures"]
    assert res2["counts"]["triage_lights"] == {"GREEN": 1, "YELLOW": 1, "RED": 0}
    assert res2["checks"]["green_step_verify_pass_rate"]["passed"] is True
    assert res2["checks"]["green_step_verify_pass_rate"]["counts"]["green_units"] == 1

    # Only a missing-step_verify unit -> no GREEN -> check 3 fails closed.
    root3 = tmp_path / "nostep_only" / "skills"
    _write_state(root3, "P_SI", [_unit("u1", "A1", step_verify={})])
    res3 = precheck(root3)
    assert res3["passed"] is False
    assert res3["counts"]["triage_lights"] == {"GREEN": 0, "YELLOW": 1, "RED": 0}
    assert "no_green_units" in res3["failures"]
    assert res3["checks"]["green_step_verify_pass_rate"]["passed"] is False


def test_precheck_counts_priority_and_state_summary(tmp_path):
    # counts.triage_lights / counts.legacy_cache_reused are read and flagged on mismatch.
    root = _good_root(tmp_path, n=3)
    state_path = root / "P_SI" / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8"))
    state["counts"] = {
        "triage_lights": {"GREEN": 3, "YELLOW": 0, "RED": 0},
        "reaction_outcome_counts": {"formed": 3, "not_formed": 0, "trace": 0, "complex_mixture": 0},
        "via_shortcut_units": 0, "skipped_steps_remaining": 0, "legacy_cache_reused": 0,
        "si_hrms_eligible_units": 3, "si_hrms_bound_units": 3,
        "stereo_audit_done_units": 3, "stereo_flag_units": 0,
        "step_verify_passed_units": 3, "step_verify_failed_units": 0,
    }
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")

    cohort = cohort_summary(root)
    assert cohort["declared_counts"]["si_hrms_bound_units"] == 3
    assert cohort["declared_counts"]["triage_lights"] == {"GREEN": 3, "YELLOW": 0, "RED": 0}
    res = precheck(cohort)
    assert res["passed"] is True, res["failures"]
    assert res["counts"]["si_hrms_basis"] == "inferred_units"
    assert res["checks"]["si_hrms_binding_rate"]["value"] == pytest.approx(1.0)
    assert res["warnings"] == [] or all("explicit_metrics" not in w for w in res["warnings"])

    # A declared bad count that conflicts with units is NOT hidden: conservative max.
    state["counts"]["via_shortcut_units"] = 1
    state_path.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    res_bad = precheck(cohort_summary(root))
    assert res_bad["checks"]["forward_complete_slot_rate"]["counts"]["via_shortcut_units"] == 1
    assert "via_shortcuts" not in res_bad["failures"]
    assert "via_shortcut_units" in res_bad["failures"]
    assert res_bad["passed"] is False

    # A p6_gate state summary (no unit lists) is accepted but fails closed on unit-level gates.
    from chemex.p6_gate import gate_from_state_dirs
    gate_summary = gate_from_state_dirs(root)
    summary_res = precheck(gate_summary)
    assert summary_res["passed"] is False
    assert summary_res["counts"]["units_available"] is False
    assert "no_green_units" in summary_res["failures"]
    assert "stereo_audit_unverifiable" in summary_res["failures"]

    # Wrapper form {"state_dirs": [...], "metrics": {...}} is accepted.
    wrapped = precheck({"state_dirs": [str(root)]})
    assert wrapped["passed"] is False  # counts override above declares via=1
    assert "via_shortcut_units" in wrapped["failures"]


def test_precheck_empty_or_missing_state_fails_closed(tmp_path):
    missing = precheck(tmp_path / "does-not-exist")
    assert missing["passed"] is False
    assert "forward_slot_zero_denominator" in missing["failures"]
    assert "no_green_units" in missing["failures"]
    assert "si_hrms_zero_eligible_units" in missing["failures"]
    assert "stereo_audit_incomplete" in missing["failures"]
    assert missing["counts"]["units_available"] is True  # cohort exists but has no papers
    assert any("state_root_missing" in w for w in missing["warnings"])

    empty_paper = tmp_path / "empty" / "skills"
    _write_state(empty_paper, "P_EMPTY", [])
    res = precheck(empty_paper)
    assert res["passed"] is False
    assert res["counts"]["units_total"] == 0
    assert "no_green_units" in res["failures"]


# ---------------------------------------------------------------------------
# p6_acceptance --precheck CLI
# ---------------------------------------------------------------------------


def test_cli_precheck_json_report(tmp_path, capsys):
    root = _good_root(tmp_path, n=20)
    before = _snapshot(root)
    out = tmp_path / "reports" / "precheck.json"
    rc = p6_acceptance.main([
        "--precheck", "--state-root", str(root), "--out", str(out),
    ])
    captured = capsys.readouterr()
    assert rc == 0
    assert out.is_file()
    report = json.loads(captured.out)
    on_disk = json.loads(out.read_text(encoding="utf-8"))
    assert report == on_disk
    assert report["schema"] == "chemex.p6c-precheck-report.v1"
    assert report["mode"] == "precheck"
    assert report["passed"] is True
    assert report["blind_review_ready"] is True
    assert report["blind_review_pending"] is True
    assert report["manual_review_unlocked"] is False
    assert report["frozen"] is True
    assert report["human_confirmed"] is False
    assert report["failures"] == []
    assert "missing_gold" not in report["failures"]
    assert "missing_sample" not in report["failures"]
    assert "missing_gold" not in captured.out
    assert set(report["checks"]) == set(CHECK_KEYS)
    assert report["precheck"]["passed"] is True
    assert report["precheck"]["schema"] == "chemex.p6c-precheck.v1"
    assert report["inputs"]["mode"] == "precheck"
    assert report["inputs"]["read_only"] is True
    assert report["inputs"]["out"] == str(out.resolve())
    assert report["counts"]["triage_lights"] == {"GREEN": 20, "YELLOW": 0, "RED": 0}
    assert report["counts"]["units_total"] == 20
    assert report["cohort"]["papers_total"] == 1
    assert report["cohort"]["papers"][0]["paper_id"] == "P_SI"
    # Read-only: state directory untouched and no report written inside it.
    assert _snapshot(root) == before
    assert not (root / "P_SI" / "report.json").exists()
    assert any("Blind review is still pending" in note for note in report["notes"])

    # --strict passes (rc 0) when precheck passes.
    rc_strict = p6_acceptance.main(["--precheck", "--state-root", str(root), "--strict"])
    capsys.readouterr()
    assert rc_strict == 0


def test_cli_precheck_markdown_and_out_guard(tmp_path, capsys):
    root = _good_root(tmp_path, n=5)
    out = tmp_path / "reports" / "precheck.md"
    rc = p6_acceptance.main([
        "--precheck", "--state-root", str(root), "--format", "md", "--out", str(out),
    ])
    captured = capsys.readouterr().out
    assert rc == 0
    assert captured.startswith("# ChemEx P6-C precheck report")
    assert "**Precheck passed:** YES" in captured
    assert "**Blind review ready:** YES" in captured
    assert "**Manual review unlocked:** NO" in captured
    assert "**Blind review pending:** True" in captured
    assert "**Frozen:** True" in captured
    assert "**Human confirmed:** False" in captured
    assert "## Precheck hard gates" in captured
    assert "stereo_audit_complete" in captured
    assert "missing_gold" not in captured
    assert out.is_file()
    assert out.read_text(encoding="utf-8").startswith("# ChemEx P6-C precheck report")

    # .md --out without --format infers Markdown.
    out2 = tmp_path / "reports" / "inferred.md"
    rc2 = p6_acceptance.main(["--precheck", "--state-root", str(root), "--out", str(out2)])
    capsys.readouterr()
    assert rc2 == 0
    assert out2.read_text(encoding="utf-8").startswith("# ChemEx P6-C precheck report")

    # --out inside a state dir is refused (exit 2) and nothing is written.
    inside = root / "P_SI" / "report.json"
    rc3 = p6_acceptance.main(["--precheck", "--state-root", str(root), "--out", str(inside)])
    err = capsys.readouterr().err
    assert rc3 == 2
    assert "must not be inside" in err
    assert not inside.exists()

    # --out inside protected code dir is refused too.
    rc4 = p6_acceptance.main(["--precheck", "--state-root", str(root),
                              "--out", str(ROOT / "code" / "chemex" / "precheck_report.json")])
    err4 = capsys.readouterr().err
    assert rc4 == 2
    assert "must not be inside" in err4
    assert not (ROOT / "code" / "chemex" / "precheck_report.json").exists()


def test_cli_precheck_failure_strict_and_missing_inputs(tmp_path, capsys):
    # Failing precheck: one legacy-cache unit.
    root = tmp_path / "bad" / "skills"
    _write_state(root, "P_BAD", [_unit("u1", "A1"), _unit("u2", "A2", legacy_cache=True)])

    rc = p6_acceptance.main(["--precheck", "--state-root", str(root)])
    captured = capsys.readouterr().out
    assert rc == 0
    report = json.loads(captured)
    assert report["passed"] is False
    assert report["blind_review_ready"] is False
    assert report["manual_review_unlocked"] is False
    assert report["frozen"] is True
    assert report["human_confirmed"] is False
    assert "legacy_cache_reused" in report["failures"]
    assert "missing_gold" not in report["failures"]
    assert "missing_sample" not in report["failures"]

    # --strict exits 1 when precheck fails.
    rc_strict = p6_acceptance.main(["--precheck", "--state-root", str(root), "--strict"])
    capsys.readouterr()
    assert rc_strict == 1

    # Missing state root: report still generated (no missing_gold), rc 0 / strict rc 1.
    missing = tmp_path / "nope"
    rc_missing = p6_acceptance.main(["--precheck", "--state-root", str(missing)])
    out_missing = capsys.readouterr().out
    assert rc_missing == 0
    rep_missing = json.loads(out_missing)
    assert rep_missing["passed"] is False
    assert rep_missing["failures"]
    assert "missing_gold" not in rep_missing["failures"]
    assert "missing_sample" not in rep_missing["failures"]
    rc_missing_strict = p6_acceptance.main(["--precheck", "--state-root", str(missing), "--strict"])
    capsys.readouterr()
    assert rc_missing_strict == 1

    # --gold/--sample are ignored in precheck mode (even nonexistent paths) and noted.
    ok_root = _good_root(tmp_path / "ok", n=3)
    rc_ignored = p6_acceptance.main([
        "--precheck", "--state-root", str(ok_root),
        "--gold", str(tmp_path / "no_gold.json"), "--sample", str(tmp_path / "no_sample.json"),
    ])
    out_ignored = capsys.readouterr().out
    assert rc_ignored == 0
    rep_ok = json.loads(out_ignored)
    assert rep_ok["passed"] is True
    assert rep_ok["inputs"]["ignored_inputs"] == ["--gold", "--sample"]
    assert rep_ok["inputs"]["needs_gold"] is False and rep_ok["inputs"]["needs_sample"] is False
    assert any("precheck_ignores" in w for w in rep_ok["warnings"])


def test_cli_precheck_module_entrypoint(tmp_path):
    root = _good_root(tmp_path, n=4)
    proc = subprocess.run(
        [sys.executable, "-m", "chemex.scripts.p6_acceptance", "--precheck", "--state-root", str(root)],
        cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", timeout=90,
    )
    assert proc.returncode == 0, proc.stderr
    report = json.loads(proc.stdout)
    assert report["schema"] == "chemex.p6c-precheck-report.v1"
    assert report["passed"] is True
    assert report["blind_review_ready"] is True
    assert report["manual_review_unlocked"] is False
    assert report["frozen"] is True
    assert report["human_confirmed"] is False


def test_reported_denominator_requires_evidence_and_overrides_old_counts(tmp_path):
    absent = dict(hrms_state="missing", hrms_target={}, hrms_status=None, hrms_result={},
                  verification_strength="visual_only", product_label="B")
    proof = {"doc_id": "P-si", "pages": [4], "reason": "used crude", "product_label": "B",
             "status": "HRMS_NOT_REPORTED"}
    units = [_unit("a", "A"), _unit("b", "B", **absent, hrms_reporting_evidence=proof),
             _unit("c", "C", **absent), _unit("d", "D", hrms_status="MISMATCH"),
             _unit("e", "E", **absent, hrms_reporting_evidence=proof,
                   si_hrms_match={"status": "ambiguous"})]
    _write_state(tmp_path, "P", units, docs=_si_docs("P"))
    path = tmp_path / "P" / "state.json"
    doc = json.loads(path.read_text(encoding="utf8"))
    doc["counts"] = {"si_hrms_bound_units": 5, "si_hrms_eligible_units": 5}
    path.write_text(json.dumps(doc), encoding="utf8")
    summary = cohort_summary(tmp_path)
    paper = summary["papers"][0]
    assert paper["si_hrms"]["not_reported"] == 1
    assert paper["si_hrms"]["unbound"] == 2
    assert next(x for x in paper["units"] if x["label"] == "D")["light"] == "RED"
    result = precheck(summary)
    assert result["counts"]["reported_hrms_bind_rate"] == 1 / 4
    assert result["counts"]["global_hrms_coverage"] == 1 / 5
    assert not result["checks"]["si_hrms_binding_rate"]["passed"]


def test_precheck_tier_b_waives_hrms_and_full_graph_but_keeps_floor(tmp_path):
    root = tmp_path / "tb" / "skills"
    units = [
        _unit(
            f"u{i}",
            f"A{i}",
            hrms_state="missing",
            hrms_status=None,
            hrms_target={},
            hrms_result={},
            verification_strength="visual_only",
            via_node_ids=["skipped-intermediate"],
            conditions={"conditions_raw": "toluene, 80 C, 12 h"},
            evidence=[{"doc_id": "P_TB-main", "page": 1, "quote": "toluene, 80 C, 12 h"}],
        )
        for i in range(5)
    ]
    _write_state(root, "P_TB", units, docs=_si_docs("P_TB"))

    # Default tier_a still strictly fails
    assert precheck(root)["passed"] is False

    # tier_b without review sampling metrics fails closed
    tb_missing = precheck(root, tier="tier_b")
    assert tb_missing["tier"] == "tier_b"
    assert tb_missing["passed"] is False
    assert tb_missing["checks"]["full_graph_expansion"]["waived"] is True
    assert tb_missing["checks"]["si_hrms_binding_rate"]["waived"] is True
    assert tb_missing["checks"]["valence_conservation"]["passed"] is True
    assert tb_missing["checks"]["conditions_anchored"]["passed"] is True
    assert "tier_b_stratified_sample_metrics_missing" in tb_missing["failures"]

    # tier_b with 100% flagged reviewed and 20% stratified sample passes
    tb_ok = precheck(
        root,
        tier="tier_b",
        metrics={"flagged_reviewed_units": 5, "stratified_sample_rate": 0.20},
    )
    assert tb_ok["passed"] is True, tb_ok["failures"]
    assert tb_ok["checks"]["review_sampling_coverage"]["passed"] is True

    # Invalid tier rejected
    with pytest.raises(ValueError, match="unsupported precheck tier"):
        precheck(root, tier="tier_c")
