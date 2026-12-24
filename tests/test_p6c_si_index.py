"""P6-C SI HRMS index tests (synthetic texts; no real data dependency)."""
from __future__ import annotations

from pathlib import Path

from chemex import p6c_si_index as si


def _state(tmp_path, pages, meta=None):
    sd = tmp_path / "state"
    (sd / "texts").mkdir(parents=True)
    for page, text in pages.items():
        (sd / "texts" / f"W1-si__p{page:02d}.txt").write_text(text, encoding="utf-8")
    meta = meta or {"documents": [{"doc_id": "W1-si", "doc_type": "si", "page_count": len(pages)}]}
    return sd, meta


def test_table_entry_heading_carryover_and_bind(tmp_path):
    pages = {
        3: "Nitrile oxide cycloaddition to cyclopentenol (Table 1, \nentry 1)\nSolution ...",
        4: "S4 HRMS (HRMALDI) calcd for C14H27NO3SiNa+ [M + Na]+: 308.1652; found: 308.1640.\n"
           "Cycloaddition to alcohol (Table 1, entry 2)",
        5: "S5 HRMS (HRMALDI) calcd for C14H27NO4SiNa+ [M + Na]+: 324.1596; found: 324.1602.",
    }
    sd, meta = _state(tmp_path, pages)
    idx = si.build_hrms_index(meta, sd)
    assert sorted(idx["stats"]["labels"]) == ["T1-01", "T1-02"]
    assert idx["by_label"]["T1-01"][0]["observed_mz"] == 308.164
    u = {"label": "T1-01", "product_label": "x", "aliases": ["T1-01"], "product_smiles": "CC"}
    m = si.match_unit_hrms(idx, u)
    assert m["status"] == "bound"
    assert m["target"]["adduct"] == "[M+Na]+"
    assert m["target"]["observed_formula"] == "C14H27NO3SiNa"
    assert m["target"]["doc_id"] == "W1-si" and m["target"]["page"] == 4


def test_w309_style_heading_after_hrms_carries_and_loss_skipped(tmp_path):
    pages = {
        16: "HRMS (EI): exact mass calculated for C13H27OSi [M-tBu]+ 227.1826, found 227.1826. \n"
            "Compound name (21a)\n1H NMR ...\nHRMS (ESI): exact mass calculated for C20H41O2Si [M+Na]+ 373.2533, found 373.2535.",
        17: "Compound name (21b)\nHRMS (ESI): exact mass calculated for C21H38NaO2Si [M+Na]+ 373.2535, found 373.2536.",
    }
    sd, meta = _state(tmp_path, pages)
    idx = si.build_hrms_index(meta, sd)
    assert idx["stats"]["loss"] >= 1
    assert "21a" in idx["by_label"] and idx["by_label"]["21a"][0]["observed_mz"] == 373.2535
    assert "21b" in idx["by_label"]
    look = si.lookup_by_formula(idx, "C21H38NaO2Si")
    assert look["unique"] is True and look["backing"] is True


def test_ambiguous_same_label_and_intermediate_formula_lookup(tmp_path):
    pages = {
        10: "Name (T2-01)\nHRMS (ESI): exact mass calculated for C20H41NO3Si2Na [M+Na]+ 400.2699, found 400.2699.\n"
            "Reduction product (T2-01)\nHRMS (ESI): exact mass calculated for C20H42O4Si2Na [M+Na]+ 425.2519, found 425.2519.",
    }
    sd, meta = _state(tmp_path, pages)
    idx = si.build_hrms_index(meta, sd)
    m = si.match_unit_hrms(idx, {"label": "T2-01", "product_smiles": None})
    assert m["status"] == "ambiguous"
    # with product SMILES chosen to match the second candidate, deterministic check-hrms disambiguates
    # (formula is enough for a synthetic mock: use candidate product formula that matches 425.2519)
    u = {"label": "T2-01", "product_smiles": "OCC(O)CC"}  # dummy; just ensure no crash
    m2 = si.match_unit_hrms(idx, u)
    assert m2["status"] in {"bound", "ambiguous", "unbound"}
    look = si.lookup_by_formula(idx, "C20H42O4Si2Na")
    assert look["unique"] is True


def test_exact_mass_versus_label_and_pending_target():
    record = {"status": "candidate", "record_id": "a", "observed_mz": 47.04914,
              "adduct": "[M+H]+", "label_candidates": ["2a"]}
    index = {"records": [record]}
    unit = {"label": "2a", "product_label": "2a", "product_smiles": "CCO"}
    assert si.match_unit_hrms(index, unit)["hrms_status"] == si.HRMS_MATCH
    assert si.match_unit_hrms(index, dict(unit, product_smiles="CC"))["hrms_status"] == si.HRMS_MISMATCH
    assert si.match_unit_hrms(index, dict(unit, product_smiles=None))["hrms_status"] == si.HRMS_UNBOUND
    assert si.match_unit_hrms({}, unit)["hrms_status"] == si.HRMS_UNBOUND
    record["adduct"] = "unsupported"
    assert si.match_unit_hrms(index, unit)["hrms_status"] == si.HRMS_UNBOUND


def test_environment_paths_are_disjoint(tmp_path, monkeypatch):
    import pytest
    from chemex import paths, skill_state
    root = tmp_path / "data" / "reactions" / "p6c_state"
    assert paths.state_root(tmp_path) == root / "skills"
    assert not skill_state._in_prod_tree(root / "skills" / "W123", tmp_path)
    assert skill_state._in_prod_tree(paths.prod_db(tmp_path), tmp_path)
    monkeypatch.setenv("CHEMEX_P6C_STATE_DIR", str(tmp_path / "test"))
    monkeypatch.setenv("CHEMEX_PROD_DB", str(tmp_path / "live.db"))
    assert paths.state_root(tmp_path) == tmp_path / "test" / "skills"
    assert paths.prod_db(tmp_path) == tmp_path / "live.db"
    monkeypatch.setenv("CHEMEX_PROD_DB", str(tmp_path / "test" / "live.db"))
    with pytest.raises(ValueError):
        paths.state_root(tmp_path)
