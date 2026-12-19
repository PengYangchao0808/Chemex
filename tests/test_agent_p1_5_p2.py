"""P1.5 + P2 tests: DSH Skill table intake, TENTATIVE cap, footnote merge,
and W200 diagnostic table-cell OCSR binding (strict no-promotion).
"""
from __future__ import annotations

import hashlib
import inspect
import json
from pathlib import Path

import pytest

from chemex import table_conditions as tc
from chemex.agent import ledger as ledger_mod
from chemex.agent import navigator as navmod
from chemex.agent import planner, tools as tools_mod
from chemex.agent.diffusion import footnote_safety_check, resolve_condition_inheritance
from chemex.agent.state import (
    EvidenceRef, LayoutComplexity, PaperLedger, ReactionFamily, ReactionUnit,
    SlotName, SlotState, TableExpectation,
)


def _make_pdf(path: Path, pages: int = 2) -> str:
    import pymupdf
    doc = pymupdf.open()
    for i in range(pages):
        page = doc.new_page(width=600, height=800)
        page.insert_text((60, 60), f"table fixture page {i + 1}")
    doc.save(str(path))
    doc.close()
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _make_asset(tmp_path: Path, *, tables: list[dict] | None = None,
                paper_id: str = "W2023TEST", doc_id: str = "W2023TEST-main") -> dict:
    pdf = tmp_path / "paper.pdf"
    if not pdf.exists():
        _make_pdf(pdf)
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    return {"paper_id": paper_id, "doc_id": doc_id, "doc_type": "main", "page_count": 2,
            "source_pdf": str(pdf), "_pdf_path": str(pdf), "_doc_dir": str(tmp_path),
            "pdf_sha256": sha, "tables": tables or [], "blocks": [], "schemes": [], "pages": []}


def _blocked_ledger(paper_id: str = "W2023TEST", doc_id: str = "W2023TEST-main") -> PaperLedger:
    bbox = [50.0, 50.0, 250.0, 180.0]
    exps = []
    for tid, cap in (("table-001", "Table 1. Scope reactions a"),
                     ("table-002", "Table 2. Reductive opening a")):
        ev = EvidenceRef(doc_id=doc_id, page=1, bbox_pdf_points=bbox, quote=cap,
                         table_id=tid, field_path="table_caption", source="test")
        exps.append(TableExpectation(
            expectation_id=f"{doc_id}:{tid}", table_id=tid, page=1, doc_id=doc_id, caption=cap,
            intent="SCOPE_TABLE", read_status="PRESENT_NO_CELLS", expected_rows=None,
            count_confidence="unknown", labels=[], reason_codes=["NO_CELLS"],
            evidence=[ev], footnote_refs=[], bbox_pdf_points=bbox,
        ))
    cov = {"documents": 1, "pages": 2, "tables_total": 2,
           "tables_by_intent": {"SCOPE_TABLE": 2},
           "tables_by_status": {"PRESENT_NO_CELLS": 2},
           "units_total": 0, "families_total": 0, "silent_zero": 0,
           "unknown_expected_tables": 2, "no_table_expected": False,
           "table_presence": "TABLES_PRESENT", "expected_exact_units": 0,
           "expected_lower_bound_units": 0, "unknown_expected_families": 0,
           "scope_table_families": 0, "scheme_families": 0,
           "layout_complexity": {"SLS": 0, "CLS": 0}}
    unc = [{"kind": "table_present_no_cells", "table_id": e.table_id, "doc_id": doc_id}
           for e in exps]
    return PaperLedger(ledger_id="ldg-test", paper_id=paper_id, documents=[{"doc_id": doc_id}],
                       families=[], units=[], table_expectations=exps, coverage=cov,
                       uncertainties=unc)


def _payload(task: dict, rows: list[dict], *, footnotes: dict | None = None) -> dict:
    return {"task_id": task["task_id"], "abstain": False,
            "headers": ["entry", "yield"], "rows": rows,
            "footnotes": footnotes or {}}


def test_task_id_is_metadata_deterministic_and_crops_stable(tmp_path):
    led = _blocked_ledger()
    asset = _make_asset(tmp_path)
    run = tmp_path / "run"
    tasks = navmod.build_pending_vlm_tasks(led, [asset], run)
    assert [t["table_id"] for t in tasks] == ["table-001", "table-002"]
    t0 = tasks[0]
    assert len(t0["task_id"]) == 16 and all(c in "0123456789abcdef" for c in t0["task_id"])
    expect = navmod.compute_task_id(
        pdf_sha256=asset["pdf_sha256"], doc_id=asset["doc_id"], table_id="table-001",
        page=1, bbox_pdf_points=[50.0, 50.0, 250.0, 180.0], caption="Table 1. Scope reactions a")
    assert t0["task_id"] == expect
    crop = Path(t0["crop_path"])
    assert crop.is_file() and crop.name.startswith("W2023TEST-main__table-001__") and crop.name.endswith(".png")
    assert hashlib.sha256(crop.read_bytes()).hexdigest() == t0["crop_sha256"]
    # Same PDF/bbox/metadata -> identical task_id and byte-identical crop.
    again = navmod.build_pending_vlm_tasks(led, [asset], run)
    assert [t["task_id"] for t in again] == [t["task_id"] for t in tasks]
    assert again[0]["crop_sha256"] == t0["crop_sha256"]
    # Caption change changes the deterministic id; no crop-bytes dependency.
    changed = navmod.compute_task_id(
        pdf_sha256=asset["pdf_sha256"], doc_id=asset["doc_id"], table_id="table-001",
        page=1, bbox_pdf_points=[50.0, 50.0, 250.0, 180.0], caption="Table 1. Changed caption")
    assert changed != t0["task_id"]
    # No subprocess/VLM command channel in this phase.
    assert "vlm_cmd" not in inspect.signature(navmod.DshSkillNavigator.__init__).parameters


def test_validate_strips_banned_fields_and_parses_science_text(tmp_path):
    led = _blocked_ledger()
    asset = _make_asset(tmp_path)
    task = navmod.build_pending_vlm_tasks(led, [asset], tmp_path / "run")[0]
    raw = _payload(task, [{
        "entry": "1", "labels": ["3a"], "conditions": "60 °C, 12 h", "yield_raw": "66%",
        "footnote_markers": ["a"], "smiles": "CCO", "inchi": "InChI=1S",
        "nested": {"formula": "C2H6O", "hrms": "calcd 46.0419", "note": "keep"},
    }], footnotes={"a": "The reaction was conducted in CH2Cl2 at 60 °C."})
    res = navmod.validate_skill_result(raw, task=task, expected_labels=[])
    assert res["ok"] and res["status"] == "OK"
    row = res["rows"][0]
    assert row["entry"] == "1"
    assert row["labels"] == []                      # no hallucinated label with empty allow-list
    assert row["yield_raw"] == "66%" and row["yield_value"] == 66.0
    assert row["parsed_conditions"].get("temperature_c") == 60.0
    assert row["parsed_conditions"].get("time_h") == 12
    banned = res["validation"]["disallowed_fields_removed"]
    assert any("smiles" in p for p in banned) and any("inchi" in p for p in banned)
    assert any("formula" in p for p in banned) and any("hrms" in p for p in banned)
    assert "smiles" not in row and "inchi" not in row
    # expected labels are an allow-list when nonempty
    res2 = navmod.validate_skill_result(
        _payload(task, [{"entry": "1", "labels": ["3a", "3b"], "yield_raw": "82%"}]),
        task=task, expected_labels=["3a"])
    assert res2["ok"] and res2["rows"][0]["labels"] == ["3a"]


def test_task_crop_includes_caption_footnote_but_not_body_prose(tmp_path):
    import pymupdf
    pdf = tmp_path / "footnote.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=600, height=800)
    pg.insert_text((60, 260), "a The reaction was warmed at 80 C.")
    pg.insert_text((60, 330), "This body paragraph is outside the footnote region and must not be cropped.")
    doc.save(str(pdf)); doc.close()
    sha = hashlib.sha256(pdf.read_bytes()).hexdigest()
    table = {"table_id": "table-001", "page": 1, "caption": "Table 1. Scope a",
             "headers": ["entry", "yield"], "bbox_pdf_points": [50.0, 50.0, 250.0, 200.0],
             "cells": [], "grid": []}
    asset = {"paper_id": "P", "doc_id": "P-main", "doc_type": "main", "page_count": 1,
             "source_pdf": str(pdf), "_pdf_path": str(pdf), "_doc_dir": str(tmp_path),
             "pdf_sha256": sha, "tables": [table], "blocks": [], "schemes": [], "pages": []}
    led = _blocked_ledger(paper_id="P", doc_id="P-main")
    led.table_expectations = [led.table_expectations[0]]
    led.table_expectations[0].bbox_pdf_points = [50.0, 50.0, 250.0, 200.0]
    led.coverage.update({"tables_total": 1, "tables_by_intent": {"SCOPE_TABLE": 1},
                         "tables_by_status": {"PRESENT_NO_CELLS": 1}, "unknown_expected_tables": 1})
    led.uncertainties = [{"kind": "table_present_no_cells", "table_id": "table-001", "doc_id": "P-main"}]
    task = navmod.build_pending_vlm_tasks(led, [asset], tmp_path / "run")[0]
    assert task["bbox_pdf_points"] == [50.0, 50.0, 250.0, 200.0]
    assert task["crop_bbox_pdf_points"][3] > 200.0
    assert task["crop_bbox_pdf_points"][3] < 300.0      # footnote included, body at 330 excluded
    assert task["footnote_markers_in_scope"] == ["a"]
    assert task["crop_sha256"] and Path(task["crop_path"]).is_file()


def test_validate_abstain_mismatch_empty_and_duplicate(tmp_path):
    led = _blocked_ledger()
    asset = _make_asset(tmp_path)
    task = navmod.build_pending_vlm_tasks(led, [asset], tmp_path / "run")[0]
    abstain = {"task_id": task["task_id"], "abstain": True, "rows": [], "footnotes": {}}
    r = navmod.validate_skill_result(abstain, task=task, expected_labels=[])
    assert not r["ok"] and r["status"] == "ABSTAINED"
    mism = _payload(task, [{"entry": "1", "yield_raw": "66%"}])
    mism["task_id"] = "0" * 16
    r = navmod.validate_skill_result(mism, task=task, expected_labels=[])
    assert not r["ok"] and r["reason"] == "TASK_ID_MISMATCH"
    for rows, code in (([], "EMPTY_TABLE"), ([{"entry": "1", "yield_raw": "66%"}], None)):
        raw = _payload(task, rows)
        if rows and code is None:
            raw["rows"].append({"entry": "1", "yield_raw": "70%"})
            code = "DUPLICATE_ENTRY"
        r = navmod.validate_skill_result(raw, task=task, expected_labels=[])
        assert not r["ok"] and (r.get("reason") or "").upper().startswith(code)


def test_header_footnote_default_and_row_footnote_override(tmp_path):
    led = _blocked_ledger()
    asset = _make_asset(tmp_path)
    task = navmod.build_pending_vlm_tasks(led, [asset], tmp_path / "run")[0]
    raw = _payload(task, [
        {"entry": "1", "yield_raw": "66%", "footnote_markers": []},
        {"entry": "2", "yield_raw": "70%", "footnote_markers": ["b"]},
    ], footnotes={"a": "The reaction was conducted in CH2Cl2 at 60 °C.",
                  "b": "The reaction was warmed at 80 °C."})
    res = navmod.validate_skill_result(raw, task=task, expected_labels=[])
    assert res["ok"]
    scopes = res["validation"]["footnote_scopes"]
    assert scopes["header"] == ["a"]
    assert "b" in scopes["row"].get("2", []) and "b" not in scopes["row"].get("1", [])
    out = ledger_mod.attach_skill_table_rows(led, asset, led.table_expectations[0], res,
                                             task_id=task["task_id"])
    assert out["units"] == 2
    units = [u for u in led.units if u.context.get("table_id") == "table-001"]
    u1, u2 = units
    for u in units:
        assert u.labels == [] and u.context["source"] == "dsh_skill"
        assert u.slots["anchor"].state == SlotState.TENTATIVE
        assert u.slots["product_structure"].state == SlotState.MISSING and u.slots["product_structure"].required
        assert u.slots["yield"].state == SlotState.TENTATIVE
        assert u.slots["si_experiment"].state == SlotState.NOT_APPLICABLE
        assert u.slots["hrms"].state == SlotState.NOT_APPLICABLE
        fs = footnote_safety_check(u, None)
        u.context["footnote_safety"] = fs
        resolve_condition_inheritance(u, None)
        assert u.slots["conditions"].state == SlotState.TENTATIVE
    assert u1.slots["conditions"].value["solvent"] == "CH2Cl2"
    assert u1.slots["conditions"].value["temperature_c"] == 60.0
    # row-marked footnote b is applied after header default a and overrides temperature.
    assert u2.slots["conditions"].value["solvent"] == "CH2Cl2"
    assert u2.slots["conditions"].value["temperature_c"] == 80.0
    order = u2.context["footnote_safety"]["merge_order"]
    assert [x["marker"] for x in order] == ["a", "b"]
    assert led.table_expectations[0].read_status == "VLM_PARSED"
    assert led.coverage["tables_by_status"] == {"PRESENT_NO_CELLS": 1, "VLM_PARSED": 1}
    assert led.coverage["unknown_expected_tables"] == 1
    assert not any(u.get("table_id") == "table-001" for u in led.uncertainties)
    assert any(u.get("table_id") == "table-002" for u in led.uncertainties)


def test_vlm_cap_tentative_does_not_change_legacy_verified(tmp_path):
    def _unit() -> ReactionUnit:
        u = ReactionUnit(unit_uid="u-foot", paper_id="P", family_uid="f", labels=["4a"])
        u.footnote_refs = [
            {"marker": "a", "scope": "header", "text": "The reaction was conducted in CH2Cl2 at 60 °C."},
            {"marker": "b", "scope": "row", "text": "The reaction was warmed at 80 °C."},
        ]
        u.context["condition_levels"] = {"table_row": {"conditions": {}}}
        u.set_slot(SlotName.CONDITIONS, None, state=SlotState.MISSING, required=True)
        return u
    legacy = _unit()
    fs = footnote_safety_check(legacy, None)
    legacy.context["footnote_safety"] = fs
    resolve_condition_inheritance(legacy, None)
    assert legacy.slots["conditions"].state == SlotState.VERIFIED
    assert legacy.slots["conditions"].value["temperature_c"] == 80.0
    vlm = _unit()
    vlm.context["value_state_cap"] = "tentative"
    fs2 = footnote_safety_check(vlm, None)
    vlm.context["footnote_safety"] = fs2
    resolve_condition_inheritance(vlm, None)
    assert vlm.slots["conditions"].state == SlotState.TENTATIVE
    assert vlm.slots["conditions"].value == {"solvent": "CH2Cl2", "temperature_c": 80.0}


def test_navigator_consume_from_skill_fn_and_file_cache(tmp_path):
    led = _blocked_ledger()
    asset = _make_asset(tmp_path)
    tasks = navmod.build_pending_vlm_tasks(led, [asset], tmp_path / "run")
    results = tmp_path / "skill_results"
    results.mkdir()

    def skill_fn(task):
        if task["table_id"] == "table-001":
            return _payload(task, [{"entry": "1", "yield_raw": "66%"}],
                            footnotes={"a": "The reaction was conducted in CH2Cl2 at 60 °C."})
        return _payload(task, [{"entry": "1", "yield_raw": "63%"}])

    nav = navmod.DshSkillNavigator(results, tasks=tasks, skill_fn=skill_fn)
    summary = nav.consume(led, [asset])
    assert summary["consumed"] == 2 and len(summary["pending"]) == 0 and summary["skill_fn_calls"] == 2
    assert len(led.units) == 2 and all(e.read_status == "VLM_PARSED" for e in led.table_expectations)
    assert all((results / f"{t['task_id']}.json").is_file() for t in tasks)
    assert nav.skill_fn_calls == 2
    # Fresh ledger, no callback: same files are consumed from disk.
    led2 = _blocked_ledger()
    nav2 = navmod.DshSkillNavigator(results, tasks=navmod.build_pending_vlm_tasks(led2, [asset], tmp_path / "run"))
    summary2 = nav2.consume(led2, [asset])
    assert summary2["consumed"] == 2 and summary2["skill_fn_calls"] == 0
    # Missing files stay explicit pending; read_table remains UNAVAILABLE for diffusion.
    led3 = _blocked_ledger()
    empty = tmp_path / "empty_results"; empty.mkdir()
    nav3 = navmod.DshSkillNavigator(empty, tasks=navmod.build_pending_vlm_tasks(led3, [asset], tmp_path / "run"))
    summary3 = nav3.consume(led3, [asset])
    assert summary3["consumed"] == 0 and len(summary3["pending"]) == 2
    resp = nav3.read_table("", "caption", [])
    assert resp["status"] == "UNAVAILABLE" and resp["reason"] == "VLM_UNAVAILABLE"


def _table_unit(uid: str, labels: list[str], *, table_id: str = "table-001", row_index: int = 1,
                product: str | None = None) -> ReactionUnit:
    u = ReactionUnit(unit_uid=uid, paper_id="W200TEST", family_uid="fam-1", labels=labels,
                     row_anchor=f"row:{row_index}")
    u.context.update({"table_id": table_id, "row_index": row_index, "doc_id": "W200TEST-main",
                      "page": 1, "family_kind": "scope_table", "product_label": product or (labels[0] if labels else None)})
    u.set_slot(SlotName.PRODUCT_STRUCTURE, None if product is None else [product],
               state=SlotState.MISSING if product is None else SlotState.VERIFIED, required=True)
    return u


def test_w200_eligibility_is_family_level_and_planner_action():
    # W200-like: every unit in the scope family lacks product structure and has labels.
    fam = ReactionFamily(family_uid="fam-1", paper_id="W200TEST", kind="scope_table", anchor="d:t",
                         layout_complexity=LayoutComplexity.SLS.value)
    u1 = _table_unit("u1", ["12a", "11a"], row_index=1)
    u2 = _table_unit("u2", ["12b", "11b"], row_index=2)
    led = PaperLedger(ledger_id="l", paper_id="W200TEST", families=[fam], units=[u1, u2])
    assert tools_mod.annotate_table_structure_eligibility(led) == 2
    assert u1.context["structure_binding_eligible"] and u2.context["structure_binding_eligible"]
    acts = planner.plan_actions(u1)
    assert acts and acts[0].kind == "VISION_TABLE_STRUCT"
    # W217-like: only one of several units lacks structure -> family not eligible.
    fam2 = ReactionFamily(family_uid="fam-2", paper_id="W200TEST", kind="scope_table", anchor="d:t2")
    ok = _table_unit("ok", ["4a"], product="CCO"); ok.family_uid = "fam-2"
    bad = _table_unit("bad", ["4b"]); bad.family_uid = "fam-2"; bad.context["doc_id"] = "W217-main"
    led2 = PaperLedger(ledger_id="l2", paper_id="W200TEST", families=[fam2], units=[ok, bad])
    assert tools_mod.annotate_table_structure_eligibility(led2) == 0
    assert not bad.context.get("structure_binding_eligible")
    # VLM entry-only units never trigger OCSR.
    fam3 = ReactionFamily(family_uid="fam-3", paper_id="W2023TEST", kind="scope_table", anchor="d:t3",
                          shared_context={"source": "dsh_skill"})
    v = _table_unit("v", ["12a"]); v.family_uid = "fam-3"; v.context["source"] = "dsh_skill"
    led3 = PaperLedger(ledger_id="l3", paper_id="W2023TEST", families=[fam3], units=[v])
    assert tools_mod.annotate_table_structure_eligibility(led3) == 0


def _w200_asset(tmp_path: Path, bbox: list[float] | None = None) -> dict:
    bbox = bbox or [40.0, 40.0, 300.0, 300.0]
    cell = {"row": 1, "col": 2, "text": "product drawing",
            "bbox_pdf_points": [100.0, 100.0, 200.0, 140.0]}
    table = {"table_id": "table-001", "page": 1, "caption": "Table 1. Cycloadditions",
             "bbox_pdf_points": bbox, "headers": ["Entry", "Dipolarophile 11a-11g", "Cycloadducts 12a-12g A", "Yield B [%]"],
             "grid": [["Entry", "Dipolarophile 11a-11g", "Cycloadducts 12a-12g A", "Yield B [%]"],
                      ["a", "alkene", "product", "77"]],
             "cells": [cell, {"row": 1, "col": 0, "text": "a", "bbox_pdf_points": [45, 100, 55, 110]}],
             "num_rows": 2, "num_cols": 4}
    return _make_asset(tmp_path, tables=[table], paper_id="W200TEST", doc_id="W200TEST-main")


def test_bind_table_structure_strict_no_promotion_and_cache_key(tmp_path):
    asset = _w200_asset(tmp_path)
    fam = ReactionFamily(family_uid="fam-1", paper_id="W200TEST", kind="scope_table", anchor="W200TEST-main:table-001")
    u = _table_unit("u1", ["12a", "11a"], row_index=1)
    u.paper_id = "W200TEST"
    led = PaperLedger(ledger_id="l", paper_id="W200TEST", families=[fam], units=[u])
    tools_mod.annotate_table_structure_eligibility(led)
    tb = tools_mod.ToolBelt(tmp_path / "tb")
    calls: list[dict] = []
    replies = [
        {"objects": [{"smiles": "*C(*)C1=NOC(COC(C)=O)C1",
                      "esmiles": "*C(*)C1=NOC(COC(C)=O)C1<sep><a>0:Bt</a><a>2:Bt</a>",
                      "esmi": "*C(*)C1=NOC(COC(C)=O)C1<sep><a>0:Bt</a><a>2:Bt</a>",
                      "confidence": 0.94}]},
        {"objects": [{"smiles": "CCO", "esmiles": "CCO", "confidence": 0.99}]},
        {"objects": []},
    ]

    def fake_vision(scheme, doc_dir, pages=None):
        calls.append(dict(scheme))
        return tools_mod.ToolOutcome("vision_scheme", tools_mod.ToolStatus.OK.value,
                                     payload=replies.pop(0), cache_hit=False)

    tb.vision_scheme = fake_vision  # instance override; no GPU in unit test
    try:
        oc1 = tb.bind_table_structure(u, asset)
        p1 = oc1.payload
        assert p1["blocker"] == "UNRESOLVED_ABBREVIATION:Bt"
        assert p1["accepted_smiles"] is None and p1["blockers"] == ["UNRESOLVED_ABBREVIATION:Bt"]
        assert p1["column"] == 2 and p1["cell_bbox_pdf_points"] == [100.0, 100.0, 200.0, 140.0]
        assert Path(p1["crop_path_abs"]).is_file()
        assert p1["crop_path"].startswith("table_crops/W200TEST/")
        assert calls and calls[0]["image_path"].endswith("W200TEST-main__table-001__r1_c2.png")
        assert oc1.status == tools_mod.ToolStatus.INVALID.value
        oc2 = tb.bind_table_structure(u, asset)
        assert oc2.payload["blocker"] == "OCSR_UNVERIFIED_NO_INDEPENDENT_CHECK"
        assert oc2.payload["accepted_smiles"] is None
        oc3 = tb.bind_table_structure(u, asset)
        assert oc3.payload["blocker"] == "NO_MOLECULE_DETECTED"
    finally:
        tb.close()


def test_attach_two_tables_clears_accounting_and_marks_lower_bound(tmp_path):
    led = _blocked_ledger()
    asset = _make_asset(tmp_path)
    tasks = navmod.build_pending_vlm_tasks(led, [asset], tmp_path / "run")
    first = navmod.validate_skill_result(
        _payload(tasks[0], [{"entry": "1", "yield_raw": "66%"}]),
        task=tasks[0], expected_labels=[])
    second = navmod.validate_skill_result(
        _payload(tasks[1], [{"entry": str(i), "yield_raw": f"{60 + i}%" } for i in range(1, 6)]),
        task=tasks[1], expected_labels=[])
    ledger_mod.attach_skill_table_rows(led, asset, led.table_expectations[0], first, task_id=tasks[0]["task_id"])
    ledger_mod.attach_skill_table_rows(led, asset, led.table_expectations[1], second, task_id=tasks[1]["task_id"])
    assert len(led.units) == 6 and len(led.families) == 2
    assert all(e.read_status == "VLM_PARSED" and e.count_confidence == "lower_bound"
               and e.expected_rows == n for e, n in zip(led.table_expectations, (1, 5)))
    assert led.coverage["tables_by_status"] == {"VLM_PARSED": 2}
    assert led.coverage["unknown_expected_tables"] == 0
    assert led.coverage["silent_zero"] == 0
    assert led.coverage["units_total"] == 6 and led.coverage["families_total"] == 2
    assert not any(u.get("kind") == "table_present_no_cells" for u in led.uncertainties)
    # idempotent second attach is a no-op
    dup = ledger_mod.attach_skill_table_rows(led, asset, led.table_expectations[0], first, task_id=tasks[0]["task_id"])
    assert dup["units"] == 0 and dup.get("duplicate_skill_result") and len(led.units) == 6
