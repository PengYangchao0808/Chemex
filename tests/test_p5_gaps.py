"""P5 data/caching gap tests (task-9): HRMS cache versioning, legacy structure
cache refresh, and reactant_structure support."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from chemex import hrms, tool_cli
from chemex.agent import candidate_bridge, vlm_loop
from chemex.agent.state import (
    EvidenceRef, Hypothesis, PaperLedger, ReactionFamily, ReactionUnit, SlotName, SlotState,
)
from chemex.agent.tools import ToolCache

W2023_T1_01 = "CC(C)(C)[Si](C)(C)OCCC1=NO[C@H]2[C@@H](O)CC[C@@H]12"


def _run(capsys, *argv):
    rc = tool_cli.main([str(a) for a in argv])
    captured = capsys.readouterr()
    lines = [ln for ln in captured.out.splitlines() if ln.strip()]
    assert len(lines) == 1, f"stdout must be one JSON object, got: {captured.out!r}"
    return rc, json.loads(lines[0])


# --------------------------------------------------------------------------- gap 1: HRMS cache
def test_hrms_cache_version_constants_are_explicit_and_reexported():
    assert isinstance(hrms.HRMS_ELECTRON_CORRECTION_VERSION, str) and hrms.HRMS_ELECTRON_CORRECTION_VERSION
    assert isinstance(hrms.HRMS_ADDUCT_RULE_VERSION, str) and hrms.HRMS_ADDUCT_RULE_VERSION
    assert tool_cli.HRMS_ELECTRON_CORRECTION_VERSION == hrms.HRMS_ELECTRON_CORRECTION_VERSION
    assert tool_cli.HRMS_ADDUCT_RULE_VERSION == hrms.HRMS_ADDUCT_RULE_VERSION
    assert tool_cli.hrms_cache_versions() == {
        "electron_correction": hrms.HRMS_ELECTRON_CORRECTION_VERSION,
        "adduct_rules": hrms.HRMS_ADDUCT_RULE_VERSION,
        "normalization": tool_cli.HRMS_CACHE_NORMALIZATION_VERSION,
    }


def test_hrms_cache_key_normalises_inputs_and_hashes_versions():
    key = tool_cli.hrms_cache_key("CCO", 47.0491, "[M+H]+", "C2H6O", 5.0, True)
    # Equivalent spelling of SMILES / mz / adduct / formula / tolerance -> same key.
    assert tool_cli.hrms_cache_key("OCC", 47.04910, "[M + H]+", "H6C2O", 5, True) == key
    # Every semantic input participant changes the key.
    assert tool_cli.hrms_cache_key("CCO", 47.0492, "[M+H]+", "C2H6O", 5.0, True) != key
    assert tool_cli.hrms_cache_key("CCO", 47.0491, "[M+Na]+", "C2H6O", 5.0, True) != key
    assert tool_cli.hrms_cache_key("CCO", 47.0491, "[M+H]+", "C2H7O", 5.0, True) != key
    assert tool_cli.hrms_cache_key("CCO", 47.0491, "[M+H]+", "C2H6O", 10.0, True) != key
    assert tool_cli.hrms_cache_key("CCO", 47.0491, "[M+H]+", "C2H6O", 5.0, False) != key
    # Version bumps are explicit arguments (no global monkeypatch needed).
    bumped_e = tool_cli.hrms_cache_key("CCO", 47.0491, "[M+H]+", "C2H6O", 5.0, True,
                                       electron_correction_version=hrms.HRMS_ELECTRON_CORRECTION_VERSION + "-next")
    bumped_a = tool_cli.hrms_cache_key("CCO", 47.0491, "[M+H]+", "C2H6O", 5.0, True,
                                       adduct_rule_version=hrms.HRMS_ADDUCT_RULE_VERSION + "-next")
    assert bumped_e != key and bumped_a != key and bumped_e != bumped_a
    # Defaults are exactly the current constants.
    assert tool_cli.hrms_cache_key("CCO", 47.0491, "[M+H]+", "C2H6O", 5.0, True,
                                   electron_correction_version=hrms.HRMS_ELECTRON_CORRECTION_VERSION,
                                   adduct_rule_version=hrms.HRMS_ADDUCT_RULE_VERSION) == key


def test_check_hrms_cli_cache_repeat_hit_and_distinct_electron_keys(capsys, tmp_path):
    db = tmp_path / "isolated_tool_cache.sqlite3"
    argv = ["check-hrms", "--smiles", W2023_T1_01, "--observed-mz", "308.1640", "--adduct", "[M+Na]+",
            "--observed-formula", "C14H27NO3SiNa"]
    rc, first = _run(capsys, *argv, "--cache-db", db)
    assert rc == 0 and first["cache_hit"] is False
    assert first["status"] == "MATCH" and first["electron_correction"] is True
    assert abs(first["calc_mz"] - 308.165241) < 1e-5 and abs(first["delta_ppm"] - (-4.027)) < 0.05
    assert first["cache_key"] and first["cache_versions"]["electron_correction"] == tool_cli.HRMS_ELECTRON_CORRECTION_VERSION
    assert first["cache_versions"]["adduct_rules"] == tool_cli.HRMS_ADDUCT_RULE_VERSION
    assert first["versions"] == first["cache_versions"]
    rc, second = _run(capsys, *argv, "--cache-db", db)
    assert rc == 0 and second["cache_hit"] is True and second["cache_key"] == first["cache_key"]
    # Cache hits return the exact same status and numbers (only cache_hit flips).
    assert {k: v for k, v in second.items() if k != "cache_hit"} == {k: v for k, v in first.items() if k != "cache_hit"}
    # Legacy no-electron result gets a different key and is never served for the default call.
    rc, legacy = _run(capsys, *argv, "--no-electron-correction", "--cache-db", db)
    assert rc == 0 and legacy["cache_hit"] is False and legacy["cache_key"] != first["cache_key"]
    assert legacy["status"] == "MISMATCH" and legacy["electron_correction"] is False
    assert abs(legacy["calc_mz"] - 308.16579) < 1e-5 and abs(legacy["delta_ppm"] - (-5.807)) < 0.05
    rc, legacy2 = _run(capsys, *argv, "--no-electron-correction", "--cache-db", db)
    assert rc == 0 and legacy2["cache_hit"] is True and legacy2["status"] == "MISMATCH"
    rc, again = _run(capsys, *argv, "--cache-db", db)
    assert rc == 0 and again["cache_hit"] is True and again["status"] == "MATCH"
    # Both rows live in the isolated cache DB only.
    conn = sqlite3.connect(str(db))
    try:
        rows = conn.execute("SELECT namespace, cache_key FROM tool_cache ORDER BY cache_key").fetchall()
    finally:
        conn.close()
    assert len(rows) == 2 and {r[0] for r in rows} == {tool_cli.HRMS_CACHE_NAMESPACE}
    assert {r[1] for r in rows} == {first["cache_key"], legacy["cache_key"]}


def test_check_hrms_cache_version_bump_invalidates_old_entries(tmp_path):
    store = ToolCache(tmp_path / "versioned.sqlite3")
    try:
        base_kwargs = dict(smiles="CCO", observed_mz=47.0491, adduct_text="[M+H]+",
                           observed_formula="C2H6O", ppm_tol=5.0, electron_correction=True)
        one = tool_cli.check_hrms_cached(store, **base_kwargs)
        two = tool_cli.check_hrms_cached(store, **base_kwargs)
        assert one["cache_hit"] is False and two["cache_hit"] is True
        assert one["cache_key"] == two["cache_key"] and one["status"] == two["status"]
        bumped = tool_cli.check_hrms_cached(store, **base_kwargs,
                                             electron_correction_version=hrms.HRMS_ELECTRON_CORRECTION_VERSION + "-next")
        assert bumped["cache_hit"] is False and bumped["cache_key"] != one["cache_key"]
        assert bumped["cache_versions"]["electron_correction"].endswith("-next")
        assert bumped["status"] == one["status"]
        bumped2 = tool_cli.check_hrms_cached(store, **base_kwargs,
                                              electron_correction_version=hrms.HRMS_ELECTRON_CORRECTION_VERSION + "-next")
        assert bumped2["cache_hit"] is True and bumped2["cache_key"] == bumped["cache_key"]
        adduct_bumped = tool_cli.check_hrms_cached(store, **base_kwargs,
                                                    adduct_rule_version=hrms.HRMS_ADDUCT_RULE_VERSION + "-next")
        assert adduct_bumped["cache_hit"] is False and adduct_bumped["cache_key"] not in {one["cache_key"], bumped["cache_key"]}
        # Old-version entry is still reachable only with the old version args.
        old_again = tool_cli.check_hrms_cached(store, **base_kwargs)
        assert old_again["cache_hit"] is True and old_again["cache_key"] == one["cache_key"]
        count = store.conn.execute("SELECT COUNT(*) FROM tool_cache WHERE namespace=?", (tool_cli.HRMS_CACHE_NAMESPACE,)).fetchone()[0]
        assert count == 3
    finally:
        store.close()


def test_hrms_cache_rejects_production_tree_as_cache_db(tmp_path):
    # _cache_db refuses any path under the production 02_reactions tree.
    prod_cache = tool_cli.PROD_DB.parent / "should_never_exist_cache.sqlite3"
    with pytest.raises(tool_cli.CliError) as ei:
        tool_cli._cache_db(str(prod_cache))
    assert ei.value.code == "PRODUCTION_DB_FORBIDDEN"
    assert not prod_cache.exists()




# --------------------------------------------------------------------------- gap 2: legacy structure cache refresh
def _seeded_legacy_ledger() -> tuple[PaperLedger, ReactionUnit]:
    fam = ReactionFamily(family_uid="fam-1", paper_id="P1", kind="scope_table", anchor="P1-main:table-001",
                         doc_id="P1-main", page=3, expected_units=1, count_confidence="exact")
    u = ReactionUnit(unit_uid="unit-1", paper_id="P1", family_uid="fam-1", labels=["12a"],
                     row_anchor="row:1", context={"doc_id": "P1-main", "page": 3, "product_label": "12a",
                                                  "table_id": "table-001", "entry_raw": "a",
                                                  "vlm_origin": "agent2_table_row"})
    u.evidence.append(EvidenceRef(doc_id="P1-main", page=3, quote="a | 77 | 12a", field_path="product_label"))
    u.set_slot(SlotName.ANCHOR, {"labels": ["12a"]}, state=SlotState.VERIFIED, required=True)
    u.set_slot(SlotName.PRODUCT_STRUCTURE, ["CCO"], state=SlotState.VERIFIED, required=True,
               updated_by="P3_CACHE_OCSR_SEED")
    u.set_slot(SlotName.HRMS, {"label": "12a", "status": "MATCH", "observed_mz": 47.0491,
                               "adduct": "[M+H]+", "observed_formula": "C2H6O", "ppm_tol": 5.0,
                               "calc_formula": "C2H7O", "delta_da": 0.0001, "delta_ppm": 1.2,
                               "calc_mz": 47.049}, state=SlotState.VERIFIED, required=True,
               updated_by="P4_CHECK_HRMS")
    u.hrms_target = {"observed_mz": 47.0491, "adduct": "[M+H]+", "observed_formula": "C2H6O", "ppm_tol": 5.0}
    u.add_hypothesis(Hypothesis(hypothesis_id="hyp-p3", smiles="CCO", role="product", origin="p3_cache_ocsr",
                                 status="verified", detail={"source": "P3 cache"}))
    u.context["structure_source"] = "ocsr+verify-chem (P3 cache)"
    u.context["p4_seed"] = {"source": "P3 e2e cached OCSR+verify", "compare_image": None}
    u.context["p3_mapping"] = {"entry": "a"}
    u.status, u.stop_reason = "converged", "no_action"
    return PaperLedger(ledger_id="led-1", paper_id="P1", families=[fam], units=[u]), u


def _png(path: Path) -> Path:
    from PIL import Image
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 40), (255, 255, 255)).save(path, format="PNG")
    return path


class _FakeTools:
    def __init__(self):
        self.calls = {"opsin": 0, "ocsr": 0, "verify": 0, "check_hrms": 0, "render_mol": 0}

    def _rows(self, items, data_fn):
        rows = []
        for i, it in enumerate(items):
            try:
                data = data_fn(it)
                rows.append({"index": i, "id": it.get("id"), "ok": data is not None, "data": data,
                             **({"error_code": "NOT_FOUND", "message": "none"} if data is None else {})})
            except Exception as exc:
                rows.append({"index": i, "id": it.get("id"), "ok": False, "error_code": "ERROR", "message": str(exc)})
        return {"batch": True, "total": len(rows), "succeeded": sum(1 for r in rows if r["ok"]),
                "failed": sum(1 for r in rows if not r["ok"]), "results": rows}

    def opsin(self, items):
        self.calls["opsin"] += 1
        return self._rows(items, lambda it: {"status": "OK", "smiles": "CCO"})

    def ocsr(self, items):
        self.calls["ocsr"] += 1
        return self._rows(items, lambda it: {"objects": [{"smiles": "CCO", "confidence": 0.9}], "cache_hit": True})

    def verify(self, items):
        self.calls["verify"] += 1
        return self._rows(items, lambda it: {"valid": True, "canonical_smiles": "CCO", "formula": "C2H6O",
                                              "has_dummy": False, "abbreviations_applied": 0})

    def check_hrms(self, items):
        self.calls["check_hrms"] += 1
        return self._rows(items, lambda it: {"status": "MATCH", "calc_formula": "C2H7O", "calc_mz": 47.049,
                                              "delta_da": 0.0001, "delta_ppm": 1.2, "observed_mz": 47.0491,
                                              "observed_formula": "C2H6O", "formula_match": True,
                                              "formula_relation": "neutral", "mass_match": True,
                                              "adduct": "[M+H]+", "cache_hit": False})

    def render_mol(self, items, *, renderer="ketcher"):
        self.calls["render_mol"] += 1
        def one(it):
            _png(Path(it["out"]))
            return {"out_path": str(Path(it["out"]).resolve()), "renderer": renderer,
                    "aligned": bool(it.get("align_template")), "compared": bool(it.get("compare_crop")),
                    "width": 64, "height": 40, "sha256": "abc", "canonical_smiles": it.get("smiles"),
                    "label": it.get("label")}
        return self._rows(items, one)


class _FakeGateway:
    def __init__(self, verdicts: dict[str, str] | None = None):
        self.verdicts = verdicts or {"12a": "MATCH"}
        self.requests: list[dict] = []

    def ask(self, request_id, *, role, prompt, images=None, expect_json=True, schema=None, metadata=None, model=None):
        from types import SimpleNamespace
        self.requests.append({"request_id": request_id, "role": role, "images": list(images or [])})
        labels = [str(x) for x in ((metadata or {}).get("labels") or [])]
        if not labels:
            labels = ["12a"]
        reviews = [{"label": lab, "verdict": self.verdicts.get(lab, "MATCH"), "confidence": 0.95, "issues": []}
                   for lab in labels]
        return SimpleNamespace(data={"reviews": reviews}, provider="fake-vlm", model="fake", cache_hit=False)


def test_legacy_structure_cache_policy_record_and_refresh_invalidation():
    led, u = _seeded_legacy_ledger()
    # Default (refresh=False): pure policy record, P4 seeded state untouched.
    reuse = vlm_loop.invalidate_legacy_structure_cache(led, refresh=False)
    assert reuse["policy"] == "reuse_legacy_cache" and reuse["invalidated"] == [] and reuse["count"] == 0
    assert u.status == "converged" and u.slots["product_structure"].state == SlotState.VERIFIED
    assert u.context["structure_source"] == "ocsr+verify-chem (P3 cache)"
    assert vlm_loop.pending_structure_refresh(led) == []
    assert "pending_structure_refresh" not in led.metadata
    assert vlm_loop.is_legacy_cached_structure(u) is True
    # refresh=True: cached structure is no longer usable for convergence.
    out = vlm_loop.invalidate_legacy_structure_cache(led, refresh=True)
    assert out["policy"] == "refresh" and out["count"] == 1
    assert out["pending"] == ["12a"] and out["status"] == "pending_structure_refresh"
    ps = u.slots["product_structure"]
    assert ps.required is True and ps.state == SlotState.MISSING and ps.value is None
    assert vlm_loop.LEGACY_STRUCTURE_REFRESH_BLOCKER in ps.blockers
    assert u.slots["hrms"].state == SlotState.TENTATIVE
    assert u.slots["hrms"].value["status"] == "MATCH"  # kept only as context
    assert u.context["structure_source"] is None and u.context["structure_refresh_required"] is True
    assert u.context["p4_seed"]["invalidated"] is True
    assert u.status == "needs_review" and "LEGACY_STRUCTURE_CACHE_INVALIDATED" in u.stop_reason
    assert u.hypotheses[0].status == "stale"
    lc = u.context["legacy_structure_cache"]
    assert lc["invalidated"] is True and lc["stale_smiles"] == ["CCO"]
    assert lc["previous_structure_source"] == "ocsr+verify-chem (P3 cache)"
    pending = vlm_loop.pending_structure_refresh(led)
    assert [p["label"] for p in pending] == ["12a"] and pending[0]["stale_smiles"] == ["CCO"]
    assert led.metadata["pending_structure_refresh"] == pending
    assert led.metadata["legacy_structure_cache"]["policy"] == "refresh"
    assert vlm_loop.structure_source_is_fresh(u) is False
    assert "product_structure" in u.missing_slots()
    # Candidate payload: stale cache can never be a clean "candidate".
    payload = candidate_bridge.candidate_payload(u, ledger_id=led.ledger_id)
    assert payload["status"] == "needs_review"
    assert payload["mapping"]["structure_refresh_required"] is True
    assert "STRUCTURE_REFRESH_REQUIRED" in payload["warnings"]
    assert payload["mapping"]["legacy_structure_cache"]["invalidated"] is True
    # Idempotent re-application: no double append, still pending.
    again = vlm_loop.invalidate_legacy_structure_cache(led, refresh=True)
    assert again["invalidated"] == [] and again["already_invalidated"] == ["12a"]
    assert [p["label"] for p in vlm_loop.pending_structure_refresh(led)] == ["12a"]
    assert len([h for h in u.hypotheses if h.origin == "p3_cache_ocsr"]) == 1


def test_refresh_flag_ignores_non_legacy_units():
    u = ReactionUnit(unit_uid="unit-2", paper_id="P1", family_uid="fam-1", labels=["13a"])
    u.set_slot(SlotName.PRODUCT_STRUCTURE, ["CCO"], state=SlotState.VERIFIED, required=True)
    u.context["structure_source"] = "opsin+verify-chem+hrms+ketcher-review"
    u.status, u.stop_reason = "converged", "no_action"
    led = PaperLedger(ledger_id="led-2", paper_id="P1", units=[u])
    out = vlm_loop.invalidate_legacy_structure_cache(led, refresh=True)
    assert out["invalidated"] == [] and vlm_loop.pending_structure_refresh(led) == []
    assert u.status == "converged" and u.slots["product_structure"].state == SlotState.VERIFIED
    assert u.context["structure_source"] == "opsin+verify-chem+hrms+ketcher-review"


def test_structure_loop_refresh_pass_clears_pending_and_marks_fresh_source(tmp_path):
    led, u = _seeded_legacy_ledger()
    vlm_loop.invalidate_legacy_structure_cache(led, refresh=True)
    crop = _png(tmp_path / "crop.png")
    tools = _FakeTools()
    gw = _FakeGateway()
    loop = vlm_loop.StructureLoop(led, gateway=gw, tools=tools, out_dir=tmp_path / "work",
                                  refresh_structure_cache=True)
    summ = loop.run([{"label": "12a", "route": "opsin", "name": "ethanol",
                      "compare_crop": str(crop), "source_crop": str(crop)}])
    assert summ["verified"] == 1 and summ["needs_review"] == 0
    assert summ["structure_refresh_pending"] == []
    assert u.status == "converged" and u.stop_reason == "no_action"
    assert u.slots["product_structure"].state == SlotState.VERIFIED
    assert u.slots["product_structure"].value == ["CCO"]
    assert u.slots["hrms"].state == SlotState.VERIFIED
    # New provenance is the fresh route, not the invalidated P3 cache label.
    assert u.context["structure_source"] == "opsin+verify-chem+hrms+ketcher-review"
    assert u.context["structure_refresh_required"] is False
    lc = u.context["legacy_structure_cache"]
    assert lc["refresh_completed"] is True and lc["resolved_by_route"] == "opsin"
    assert lc["resolved_structure_source"] == "opsin+verify-chem+hrms+ketcher-review"
    assert u.context["p4_seed"]["invalidated"] is True  # history retained
    assert vlm_loop.pending_structure_refresh(led) == []
    assert led.metadata["pending_structure_refresh"] == []
    assert vlm_loop.is_legacy_cached_structure(u) is False
    assert vlm_loop.structure_source_is_fresh(u) is True
    statuses = {h.origin: h.status for h in u.hypotheses}
    assert statuses["p3_cache_ocsr"] == "stale" and statuses["p4_agent2_opsin"] == "verified"
    payload = candidate_bridge.candidate_payload(u, ledger_id=led.ledger_id)
    assert payload["status"] == "candidate" and payload["mapping"]["structure_refresh_required"] is False
    assert tools.calls["opsin"] == 1 and tools.calls["verify"] == 1 and tools.calls["check_hrms"] == 1
    assert tools.calls["render_mol"] == 1


def test_pilot_cli_no_legacy_structure_cache_flags(tmp_path, monkeypatch, capsys):
    import chemex.scripts.run_vlm_agent_pilot as pilot
    seen: list[dict] = []
    def fake_w2023(workspace, out_root, **kw):
        seen.append(dict(kw))
        return {"paper_id": "W2023729038", "status": "pending_structure_refresh"}
    monkeypatch.setattr(pilot, "run_w2023", fake_w2023)
    base = ["--papers", "W2023729038", "--out-dir", str(tmp_path)]
    assert pilot.main(base) == 0
    capsys.readouterr()
    assert seen[-1].get("refresh_structure_cache") is False
    assert pilot.main(base + ["--no-legacy-structure-cache"]) == 0
    capsys.readouterr()
    assert seen[-1].get("refresh_structure_cache") is True
    assert pilot.main(base + ["--refresh-structure-cache"]) == 0
    capsys.readouterr()
    assert seen[-1].get("refresh_structure_cache") is True




# --------------------------------------------------------------------------- gap 3: reactant_structure support
class _ChemTools:
    """Fake ToolCLI that uses real RDKit/tool_cli verify-chem for minimal molecules."""

    OPSIN = {"hydrogen": "[H][H]", "ethene": "C=C", "propene": "C=CC", "ethanol": "CCO"}

    def __init__(self):
        self.calls = {"opsin": 0, "ocsr": 0, "verify": 0, "render_mol": 0}
        self.opsin_names: list[str] = []
        self.verify_items: list[dict] = []
        self.render_items: list[dict] = []

    @staticmethod
    def _rows(items, fn):
        rows = []
        for i, it in enumerate(items):
            try:
                data = fn(it)
                rows.append({"index": i, "id": it.get("id"), "ok": data is not None, "data": data,
                             **({"error_code": "NOT_FOUND", "message": "none"} if data is None else {})})
            except Exception as exc:
                rows.append({"index": i, "id": it.get("id"), "ok": False, "error_code": "ERROR", "message": str(exc)})
        return {"batch": True, "total": len(rows), "succeeded": sum(1 for r in rows if r["ok"]),
                "failed": sum(1 for r in rows if not r["ok"]), "results": rows}

    def opsin(self, items):
        self.calls["opsin"] += 1
        self.opsin_names.extend(str(it.get("name")) for it in items)
        def one(it):
            name = str(it.get("name") or "").strip().casefold()
            if name in self.OPSIN:
                return {"status": "OK", "smiles": self.OPSIN[name], "cache_hit": False}
            return {"status": "NOT_FOUND", "smiles": None, "cache_hit": False}
        return self._rows(items, one)

    def ocsr(self, items):
        self.calls["ocsr"] += 1
        return self._rows(items, lambda it: {"objects": [{"smiles": "C=C", "confidence": 0.9}], "cache_hit": False})

    def verify(self, items):
        self.calls["verify"] += 1
        self.verify_items.extend([dict(it) for it in items])
        def one(it):
            return tool_cli._verify_one(it.get("smiles"), it.get("abbrev") or [], it.get("reactants"))
        return self._rows(items, one)

    def render_mol(self, items, *, renderer="ketcher"):
        self.calls["render_mol"] += 1
        self.render_items.extend([dict(it) for it in items])
        def one(it):
            _png(Path(it["out"]))
            return {"out_path": str(Path(it["out"]).resolve()), "renderer": renderer,
                    "aligned": bool(it.get("align_template")), "compared": bool(it.get("compare_crop")),
                    "width": 64, "height": 40, "sha256": "abc", "canonical_smiles": it.get("smiles"),
                    "label": it.get("label")}
        return self._rows(items, one)


class _ReactantGateway:
    def __init__(self, default_verdict: str = "MATCH"):
        self.default_verdict = default_verdict
        self.requests: list[dict] = []

    def ask(self, request_id, *, role, prompt, images=None, expect_json=True, schema=None, metadata=None, model=None):
        from types import SimpleNamespace
        self.requests.append({"request_id": request_id, "role": role, "images": list(images or [])})
        labels = [str(x) for x in ((metadata or {}).get("labels") or [])]
        reviews = [{"label": lab, "verdict": self.default_verdict, "confidence": 0.95, "issues": []}
                   for lab in labels]
        return SimpleNamespace(data={"reviews": reviews}, provider="fake-vlm", model="fake", cache_hit=False)


def _reactant_ledger(products: dict[str, str] | None = None) -> tuple[PaperLedger, list[ReactionUnit]]:
    products = products or {"12a": "CC", "12b": "CCC"}
    fam = ReactionFamily(family_uid="fam-1", paper_id="P1", kind="scope_table", anchor="P1-main:table-001",
                         doc_id="P1-main", page=3, expected_units=len(products), count_confidence="exact")
    units: list[ReactionUnit] = []
    for label, product in products.items():
        u = ReactionUnit(unit_uid=f"unit-{label}", paper_id="P1", family_uid="fam-1", labels=[label],
                         row_anchor=f"row:{label}",
                         context={"doc_id": "P1-main", "page": 3, "product_label": label,
                                  "table_id": "table-001", "entry_raw": label})
        u.evidence.append(EvidenceRef(doc_id="P1-main", page=3, quote=f"{label} | 70 | {label}", field_path="product_label"))
        u.set_slot(SlotName.ANCHOR, {"labels": [label]}, state=SlotState.VERIFIED, required=True)
        u.set_slot(SlotName.PRODUCT_STRUCTURE, [product], state=SlotState.VERIFIED, required=True,
                   updated_by="P4_AGENT2_LOOP")
        u.context["structure_source"] = "opsin+verify-chem+hrms+ketcher-review"
        u.status, u.stop_reason = "converged", "no_action"
        units.append(u)
    return PaperLedger(ledger_id="led-r", paper_id="P1", families=[fam], units=units), units


def test_reactant_shared_scheme_inherited_once_and_per_row_substrates_verified(tmp_path):
    led, units = _reactant_ledger()
    assert "reactant_structure" not in units[0].slots  # P4 ledgers have no required reactant slot yet
    tools = _ChemTools()
    gw = _ReactantGateway()
    excerpts = [{"doc_id": "P1-main", "page": 2, "text": "hydrogen (H2) is the shared reductant. ethene and propene were used."}]
    payload = {
        "shared": {"reactants": [{"route": "opsin", "name": "hydrogen", "quote": "hydrogen (H2)"}],
                   "source": "scheme-1"},
        "per_row": {
            "12a": [{"reactant_id": "ethene", "route": "opsin", "name": "ethene", "quote": "ethene"}],
            "12b": [{"reactant_id": "propene", "route": "template_graft", "smiles": "C=CC", "quote": "propene"}],
        },
    }
    summ = vlm_loop.apply_reactant_proposals(led, payload, tools=tools, gateway=gw, out_dir=None,
                                              text_excerpts=excerpts)
    # No viewer output dir: pending visual gate is allowed only when caller has own gate; with
    # gateway given but no out_dir the pipeline must NOT claim verified yet.
    assert summ["verified"] == 0 and all(u.slots["reactant_structure"].state == SlotState.TENTATIVE for u in units)
    assert all("REACTANT_VISUAL_REVIEW_PENDING" in u.context["reactant_gap_codes"] for u in units)
    assert all(u.status == "needs_review" for u in units)
    # Reset the fake call log; the second run must resolve each unique spec exactly once.
    tools.calls = {"opsin": 0, "ocsr": 0, "verify": 0, "render_mol": 0}
    tools.opsin_names.clear(); tools.verify_items.clear(); tools.render_items.clear()
    # Now run the full chain with an output dir so Ketcher compare images + review run.
    summ = vlm_loop.apply_reactant_proposals(led, payload, tools=tools, gateway=gw, out_dir=tmp_path,
                                              text_excerpts=excerpts)
    assert summ["verified"] == 2 and summ["needs_review"] == 0
    # Shared "hydrogen" resolved once (one opsin batch with hydrogen+ethene, not repeated per row).
    assert tools.calls["opsin"] == 1
    assert sorted(tools.opsin_names) == ["ethene", "hydrogen"]
    assert tools.calls["render_mol"] == 1 and len(tools.render_items) == 3
    assert tools.calls["verify"] == 2  # canonicalise reactants + product>>reactants consistency
    assert len(gw.requests) == 1 and gw.requests[0]["role"] == "agent2_visual" and len(gw.requests[0]["images"]) == 3
    h2 = tool_cli._verify_one("[H][H]", [], None)["canonical_smiles"]
    ethene = tool_cli._verify_one("C=C", [], None)["canonical_smiles"]
    propene = tool_cli._verify_one("C=CC", [], None)["canonical_smiles"]
    a, b = units
    for u, expected, product in ((a, [h2, ethene], "CC"), (b, [h2, propene], "CCC")):
        assert u.slots["reactant_structure"].required is True
        assert u.slots["reactant_structure"].state == SlotState.VERIFIED
        assert u.slots["reactant_structure"].value == expected
        assert u.status == "converged" and u.stop_reason == "no_action"
        # shared + per-row provenance, with verbatim grounding evidence
        assert u.reactant_source == "shared-scheme+per-row" and u.reactant_shared is True
        assert u.reactant_shared_from == "scheme-1"
        assert u.context["reactant_shared_from"] == "scheme-1"
        assert u.context["reactant_gap_codes"] == []
        prov = u.context["reactant_provenance"]
        assert prov["verified"] is True and prov["balanced"] is True and prov["atom_diff"] == {}
        assert prov["mode"] == "shared+per-row" and prov["shared"] is True
        assert len([s for s in prov["specs"] if s["scope"] == "shared"]) == 1
        assert all(s["visual_verdict"] == "MATCH" for s in prov["specs"])
        assert any(e.field_path == "reactant_grounding" and e.quote for e in u.evidence)
        assert any(e.page == 2 for e in u.evidence if e.field_path == "reactant_grounding")
        assert product in u.slots["product_structure"].value
    # mapping exposes reactant_smiles + shared provenance for the review console
    mp = candidate_bridge.candidate_payload(a, ledger_id=led.ledger_id)["mapping"]
    assert mp["reactant_smiles"] == [h2, ethene]
    assert mp["reactant_source"] == "shared-scheme+per-row" and mp["reactant_shared"] is True
    assert mp["reactant_shared_from"] == "scheme-1" and mp["reactant_structure_state"] == "verified"
    assert mp["reactant_gap_codes"] == [] and mp["reactant_provenance"]["balanced"] is True
    assert candidate_bridge.candidate_payload(a, ledger_id=led.ledger_id)["status"] == "candidate"


def test_reactant_absent_or_ungrounded_stays_missing_needs_review(tmp_path):
    led, units = _reactant_ledger(products={"12a": "CC"})
    tools = _ChemTools()
    # No proposals at all -> required MISSING, gap code, needs_review.
    summ = vlm_loop.apply_reactant_proposals(led, {}, tools=tools)
    u = units[0]
    assert summ["verified"] == 0 and summ["needs_review"] == 1
    assert summ["gap_codes"] == [vlm_loop.REACTANT_STRUCTURE_MISSING]
    slot = u.slots["reactant_structure"]
    assert slot.required is True and slot.state == SlotState.MISSING and slot.value is None
    assert vlm_loop.REACTANT_STRUCTURE_MISSING in slot.blockers
    assert u.status == "needs_review" and "REACTANT_STRUCTURE_MISSING" in (u.stop_reason or "")
    assert "reactant_structure" in u.missing_slots()
    payload = candidate_bridge.candidate_payload(u, ledger_id=led.ledger_id)
    assert payload["status"] == "needs_review" and payload["mapping"]["reactant_smiles"] == []
    assert vlm_loop.REACTANT_STRUCTURE_MISSING in payload["mapping"]["reactant_gap_codes"]
    assert "MISSING_SLOT:reactant_structure" in payload["warnings"]
    assert tools.calls["opsin"] == 0 and tools.calls["verify"] == 0
    # Ungrounded quote (not in supplied excerpts) is never sent to OPSIN or verified.
    bad = {"per_row": {"12a": [{"route": "opsin", "name": "ethene", "quote": "ethene was NOT printed"}]}}
    summ2 = vlm_loop.apply_reactant_proposals(led, bad, tools=tools, text_excerpts=[
        {"doc_id": "P1-main", "page": 3, "text": "No mention of any substrate here."}])
    assert summ2["verified"] == 0
    assert vlm_loop.REACTANT_QUOTE_NOT_GROUNDED in summ2["gap_codes"]
    assert tools.calls["opsin"] == 0
    assert u.slots["reactant_structure"].state == SlotState.MISSING
    assert vlm_loop.REACTANT_QUOTE_NOT_GROUNDED in u.context["reactant_gap_codes"]
    assert u.status == "needs_review"
    # Unknown OPSIN name: never invent a reactant; gap code records the failure.
    missing = {"per_row": {"12a": [{"route": "opsin", "name": "unobtainium", "quote": "unobtainium"}]}}
    summ3 = vlm_loop.apply_reactant_proposals(led, missing, tools=tools)
    assert summ3["verified"] == 0 and any(g.startswith("REACTANT_OPSIN_") for g in summ3["gap_codes"])
    assert u.slots["reactant_structure"].state == SlotState.MISSING and u.status == "needs_review"
    assert tools.calls["opsin"] == 1  # only the grounded-but-unknown name was queried


def test_reactant_atoms_unbalanced_is_conflict_not_verified(tmp_path):
    led, units = _reactant_ledger(products={"12a": "CC"})
    tools = _ChemTools()
    gw = _ReactantGateway()
    payload = {"per_row": {"12a": [{"route": "opsin", "name": "ethene", "quote": "ethene"}]}}
    summ = vlm_loop.apply_reactant_proposals(led, payload, tools=tools, gateway=gw, out_dir=tmp_path)
    u = units[0]
    assert summ["verified"] == 0 and summ["needs_review"] == 1
    slot = u.slots["reactant_structure"]
    assert slot.state == SlotState.CONFLICT and slot.value == [tool_cli._verify_one("C=C", [], None)["canonical_smiles"]]
    assert vlm_loop.REACTANT_ATOMS_UNBALANCED in slot.blockers
    prov = u.context["reactant_provenance"]
    assert prov["balanced"] is False and prov["atom_diff"] == {"H": 2} and prov["verified"] is False
    assert u.status == "needs_review" and "REACTANT_ATOMS_UNBALANCED" in (u.stop_reason or "")
    mp = candidate_bridge.candidate_payload(u, ledger_id=led.ledger_id)["mapping"]
    assert mp["reactant_structure_state"] == "conflict" and mp["reactant_gap_codes"] == [vlm_loop.REACTANT_ATOMS_UNBALANCED]
    assert "reactant_structure" in u.missing_slots()


def test_reactant_visual_gate_pending_and_failed_never_verified(tmp_path):
    led, units = _reactant_ledger(products={"12a": "CC"})
    tools = _ChemTools()
    payload = {"shared": [{"route": "opsin", "name": "hydrogen", "quote": "hydrogen"}],
               "per_row": {"12a": [{"route": "opsin", "name": "ethene", "quote": "ethene"}]}}
    # Resolved + balanced, but the caller did not supply a visual gate/output dir.
    summ = vlm_loop.apply_reactant_proposals(led, payload, tools=tools, gateway=None, out_dir=None)
    u = units[0]
    assert summ["verified"] == 0 and u.slots["reactant_structure"].state == SlotState.TENTATIVE
    assert vlm_loop.REACTANT_VISUAL_REVIEW_PENDING in u.context["reactant_gap_codes"]
    assert u.status == "needs_review"
    # A reviewer MISMATCH keeps the slot TENTATIVE (not verified, canonical kept for review).
    bad_gw = _ReactantGateway(default_verdict="MISMATCH")
    summ2 = vlm_loop.apply_reactant_proposals(led, payload, tools=tools, gateway=bad_gw, out_dir=tmp_path)
    assert summ2["verified"] == 0 and u.slots["reactant_structure"].state == SlotState.TENTATIVE
    assert vlm_loop.REACTANT_VISUAL_REVIEW_FAILED in u.context["reactant_gap_codes"]
    assert u.context["reactant_provenance"]["visual_review"]["performed"] is True
    assert u.status == "needs_review"
    # A MATCH reviewer completes the chain and promotes the unit.
    good_gw = _ReactantGateway(default_verdict="MATCH")
    summ3 = vlm_loop.apply_reactant_proposals(led, payload, tools=tools, gateway=good_gw, out_dir=tmp_path)
    assert summ3["verified"] == 1
    assert u.slots["reactant_structure"].state == SlotState.VERIFIED and u.status == "converged"
    assert u.context["reactant_gap_codes"] == [] and u.reactant_gap_codes == []


def test_reactant_crop_grounded_ocsr_route_and_plan_ref(tmp_path):
    led, units = _reactant_ledger(products={"12a": "CC", "12b": "CC"})
    crop = _png(tmp_path / "substrate_crop.png")
    tools = _ChemTools()
    payload = {"shared": {"reactants": [{"route": "opsin", "name": "hydrogen", "plan_ref": "plan:shared-H2"}],
                          "source": "scheme-2"},
               "per_row": {"12a": [{"route": "ocsr", "compare_crop": str(crop)}],
                           "12b": [{"route": "ocsr", "compare_crop": str(crop)}]}}
    summ = vlm_loop.apply_reactant_proposals(led, payload, tools=tools, gateway=None, require_visual=False)
    assert summ["verified"] == 2 and tools.calls["ocsr"] == 1  # one OCSR batch, shared H2 OPSIN once
    assert tools.calls["opsin"] == 1
    for u in units:
        assert u.slots["reactant_structure"].state == SlotState.VERIFIED
        prov = u.context["reactant_provenance"]
        shared_spec = next(s for s in prov["specs"] if s["scope"] == "shared")
        row_spec = next(s for s in prov["specs"] if s["scope"] == "row")
        assert shared_spec["grounding"]["kind"] == "plan" and shared_spec["route_used"] == "opsin"
        assert row_spec["grounding"]["kind"] == "crop" and row_spec["route_used"] == "ocsr"
        assert u.context["reactant_shared"] is True and u.context["reactant_shared_from"] == "scheme-2"
    # Crop-only grounding with a non-existent crop path is rejected (never resolved).
    led2, units2 = _reactant_ledger(products={"12a": "CC"})
    bad = {"per_row": {"12a": [{"route": "ocsr", "compare_crop": str(tmp_path / "missing.png")}]}}
    s2 = vlm_loop.apply_reactant_proposals(led2, bad, tools=tools, require_visual=False)
    assert s2["verified"] == 0 and vlm_loop.REACTANT_GROUNDING_MISSING in s2["gap_codes"]
    assert units2[0].slots["reactant_structure"].state == SlotState.MISSING


__all__ = []