"""Round trips use only generated, isolated PDFs and draft ledgers."""

import hashlib
import json
import sqlite3

import pytest

from chemex.engine import recursive as draft, si_index
from chemex.engine.step_tools import step_verify
from chemex.state import db
from chemex.workbench.p6c_review_adapter import payload

PROTONATED_IONS = ("MH+\n,", "MH+ =", "MH+", "[M+H]+", "[M + H] +:", "[M+H]+ m/z")


@pytest.fixture
def paper(tmp_path):
    pdf = draft._pdf()
    folder = tmp_path / "data/literature/export"
    folder.mkdir(parents=True)
    path = folder / "paper.pdf"
    with pdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), "Table 1. NR, trace. HRMS [M+H]+ found 47.0491")
        for i, printed in enumerate(PROTONATED_IONS):
            page.insert_text((50, 200 + 40 * i), f"HRMS (ES) Found: {printed} 47.0491. C2H7O requires MH+, 47.0497")
        page.insert_text((50, 140), "HRMS (TOF ESI+, m/\nz) 47.0491 [M + H]+, calcd for C2H7O 47.0497")
        doc.new_page()
        doc.save(str(path))
    entry = dict(
        paper_id="W123",
        scope="experimental",
        v=1,
        si_status="missing",
        documents=[
            dict(
                path=path.relative_to(tmp_path).as_posix(),
                role="main",
                sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
            )
        ],
    )
    (folder / "document_manifest.jsonl").write_text(json.dumps(entry))

    def invoke(command, **kwargs):
        return draft.run("skill-" + command, "W123", workspace=tmp_path, **kwargs)

    init = invoke("init")
    evidence = [dict(doc_id=init["documents"][0]["doc_id"], page=1, quote="Table 1. NR")]
    row = dict(id="a", reactants=["test"], outcome="not_formed", evidence=evidence)

    def submit(*items, revision=0):
        return invoke("commit", body=dict(paper_id="W123", revision=revision, items=list(items)))

    return invoke, submit, row, init, path


def test_mixed_replay_restart_and_protection(paper):
    invoke, submit, a, init, path = paper
    failed = dict(a, id="b", conditions={"step_verify": {"passed": True}})
    result = submit(a, failed)
    assert result["revision"] == 1 and result["failed"] == result["succeeded"] == 1
    assert result["results"][1]["error_code"] == "PROTECTED_FIELD"
    assert submit(a)["results"][0]["replayed"]
    assert invoke("init")["revision"] == 1
    assert submit(dict(a, notes="x"))["results"][0]["error_code"] == "STALE_REVISION"
    assert submit(dict(id="a", notes="new"), revision=1)["revision"] == 2
    assert invoke("next", since=2)["total"] == 0
    result = invoke("audit-view", focus="a")
    assert result["items"][0]["record"]["notes"] == "new"
    assert result["unverified"] == 1 and list(result["uncited_pages"].values()) == [[2]]
    assert result["m4_frozen"]


def test_evidence_and_paper_identity(paper):
    invoke, submit, a, init, path = paper
    ref = a["evidence"][0]
    errors = submit(
        *[
            dict(a, evidence=[dict(ref, **changes)])
            for changes in (
                dict(quote="missing"),
                dict(page=2),
                dict(doc_id="another"),
                dict(bbox=[0, 0, 2000, 400]),
                dict(quote=None),
            )
        ]
    )
    assert errors["failed"] == 5 and errors["revision"] == 0
    assert not submit(dict(a, products=["fake"]))["ok"]
    path.write_bytes(path.read_bytes() + b" ")
    assert submit(a)["results"][0]["error_code"] == "DOCUMENT_CHANGED"
    with pytest.raises(db.SkillError, match="DOCUMENT_HASH_CONFLICT"):
        invoke("init")


def test_multiple_participants_atomic_group_and_focus(paper):
    invoke, submit, a, init, path = paper
    x = dict(label="EtOH", smiles="CCO", node="x")
    b = dict(a, id="b", group="g", reactants=[x, x], products=[x, "unknown"], outcome="formed")
    c = dict(b, id="c", products=[dict(x, smiles="CC")])
    assert submit([b, c])["failed"] == 1
    assert invoke("next")["total"] == 0
    assert submit([a, b])["ok"]
    assert invoke("next", focus="x")["total"] == 1
    assert invoke("next", limit=1)["next_cursor"] == 1
    assert len(invoke("next", cursor=1)["items"]) == 1
    with sqlite3.connect(init["state_db"]) as conn:
        u = json.loads(conn.execute("SELECT data_json FROM units WHERE unit_uid='b'").fetchone()[0])
    assert u["reactant_smiles"] == ["CCO", "CCO"]
    assert u["structure_state"] == "partial"
    assert payload(u)["structure"]["structure_status"] == "unresolved"
    assert u["status"] == "needs_review"


def test_local_checks_and_unbound_mass(paper):
    invoke, submit, a, init, path = paper
    ref = dict(a["evidence"][0], quote="HRMS [M+H]+ found 47.0491")
    mol = dict(label="ethanol", smiles="CCO")
    b = dict(
        a,
        outcome="formed",
        products=[mol],
        reactants=[mol],
        evidence=[ref],
        hrms=dict(ref=0, observed_mz=47.0491, adduct="[M+H]+"),
    )
    assert not submit(dict(b, hrms=dict(b["hrms"], observed_mz=49.0)))["ok"]
    assert not submit(dict(b, products=[dict(mol, smiles="*")]))["ok"]
    assert submit(b)["ok"]
    result = invoke("next", focus="a")["items"][0]
    assert result["hrms_result"]["status"] == "MATCH"
    with sqlite3.connect(init["state_db"]) as c:
        def stored():
            return json.loads(c.execute("SELECT data_json FROM units WHERE unit_uid='a'").fetchone()[0])
        assert stored()["hrms_state"] == "verified"
        assert stored()["status"] == "needs_review"
        assert submit(dict(b, products=[dict(mol, smiles="CC")]), revision=1)["ok"]
        assert stored()["hrms_state"] == "conflict"
        assert submit(dict(b, hrms=None), revision=2)["ok"]
        assert stored()["hrms_state"] == "missing"
    assert result["step_verify"]["reaction_type_recognized"] is None


@pytest.mark.parametrize("printed", PROTONATED_IONS)
def test_protonated_ion_between_found_and_mass(paper, printed):
    invoke, submit, a, _, _ = paper
    quote = f"HRMS (ES) Found: {printed} 47.0491. C2H7O requires MH+, 47.0497"
    mol = dict(label="ethanol", smiles="CCO")
    b = dict(a, outcome="formed", products=[mol], reactants=[mol],
             evidence=[dict(a["evidence"][0], quote=quote)])
    for mz, adduct in [(47.0497, "[M+H]+"), (47.0491, "[M+Na]+")]:
        result = submit(dict(b, hrms=dict(ref=0, observed_mz=mz, adduct=adduct)))
        assert result["results"][0]["error_code"] == "UNBOUND_MASS"
    assert submit(dict(b, hrms=dict(ref=0, observed_mz=47.0491, adduct="[M+H]+")))["ok"]
    assert invoke("next", focus="a")["items"][0]["hrms_result"]["status"] == "MATCH"


def test_found_sodium_requires_printed_ion():
    quote = "HRMS calcd for [M+Na]+ C2H6NaO 69.0311, found: [M+Na]+ 69.0310"
    assert list(draft._observed_values(quote, "[M+Na]+")) == ["69.0310"]
    assert not list(draft._observed_values(quote, "[M+H]+"))
    assert not list(draft._observed_values(quote.replace("found:", "calcd:"), "[M+Na]+"))


def test_hrms_observed_before_explicit_ion(paper):
    invoke, submit, a, _, _ = paper
    quote = "HRMS (TOF ESI+, m/\nz) 47.0491 [M + H]+, calcd for C2H7O 47.0497"
    mol = dict(label="ethanol", smiles="CCO")
    row = dict(a, outcome="formed", products=[mol], reactants=[mol],
               evidence=[dict(a["evidence"][0], quote=quote)])
    for mz, adduct in [(47.0497, "[M+H]+"), (47.0491, "[M]+"), (47.0491, "[M+Na]+")]:
        result = submit(dict(row, hrms=dict(ref=0, observed_mz=mz, adduct=adduct)))
        assert result["results"][0]["error_code"] == "UNBOUND_MASS"
    assert submit(dict(row, hrms=dict(ref=0, observed_mz=47.0491, adduct="[M+H]+")))["ok"]
    assert invoke("next", focus="a")["items"][0]["hrms_result"]["status"] == "MATCH"


@pytest.mark.parametrize("ion,formula", [("Na", "C2H6ONa"), ("H + H2O", "C2H9O2")])
def test_hrms_requires_complete_clause_and_same_adduct(ion, formula):
    quoted = f"HRMS (LSIMS+, m/z)\n65.0123 [M + {ion}]+, calcd for\n{formula} 65.0124"
    adduct = f"[M+{ion.replace(' ', '')}]+"
    assert list(draft._observed_values(quoted, adduct)) == ["65.0123"]
    assert not list(draft._observed_values(quoted, "[M+H]+"))
    for invalid in (quoted.replace("HRMS", "LRMS"), quoted.replace("calcd for", "found in"),
                    quoted.split(", calcd")[0], quoted.replace("65.0123", "calcd 65.0123")):
        assert not list(draft._observed_values(invalid, adduct))


def test_production_root_block(paper, tmp_path):
    invoke, *_ = paper
    with pytest.raises(db.SkillError):
        invoke("init", state_root=tmp_path / "data/reactions/p6c_state/skills")


def test_si_headings_and_no_guess():
    found = si_index._heading_events("Table 3, entry 14c and (3aq)", "si")
    assert [x[1] for x in found] == ["T3-14c", "3aq"]
    result = si_index._parse_hrms_window("HRMS calcd 123.456; 1H NMR 1.29")
    assert result["observed_mz"] is None


@pytest.mark.parametrize("kind", [None, "", "   ", "unlisted"])
def test_unknown_reaction(kind):
    result = step_verify(dict(prev_smiles="C=CC=C.C=C", next_smiles="C1=CCCCC1", reaction_type=kind))
    assert result["reaction_type_recognized"] is None
    assert "FORMULA_RULE_MISMATCH" not in result["failures"]


def test_repeat_update_and_cli(paper, monkeypatch, tmp_path, capsys):
    from chemex.cli import main

    invoke, submit, a, init, path = paper
    outcome = submit(a, dict(a, notes="second change"))
    assert outcome["results"][1]["error_code"] == "DUPLICATE_UPDATE"
    monkeypatch.setenv("CHEMEX_SKILL_WORKSPACE", str(tmp_path))
    assert main(["skill-next", "--paper", "W123", "--mode", "recursive"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 1
    assert main(["skill-init", "--paper", "W123", "--mode", "recursive", "--force"]) == 1
    assert json.loads(capsys.readouterr().out)["error_code"] == "FORCE_FORBIDDEN"


def test_jar_priority(tmp_path, monkeypatch):
    from chemex import paths
    from chemex.tools.tool_cache import opsin_jar
    from chemex.tools.tool_cli import _opsin_cache_identity

    monkeypatch.setattr(paths, "ROOT", tmp_path)
    monkeypatch.delenv("CHEMEX_OPSIN_JAR", raising=False)
    for rel in ("data/assets/opsin", ".cache/chemex/opsin"):
        jar = tmp_path / rel / "opsin-cli.jar"
        jar.parent.mkdir(parents=True)
        jar.write_bytes(b"fixture")
        assert _opsin_cache_identity()[0] == opsin_jar() == jar
    monkeypatch.setenv("CHEMEX_OPSIN_JAR", str(tmp_path / "custom.jar"))
    assert opsin_jar() == tmp_path / "custom.jar"


def test_wrong_mode_and_frozen_directory(paper, tmp_path):
    from chemex.engine import ledger

    invoke, submit, a, init, path = paper
    with pytest.raises(db.SkillError, match="ISOLATED_ROOT_REQUIRED"):
        invoke("init", state_root=tmp_path / "dsh-plugin-chemdata")
    with pytest.raises(db.SkillError) as exc:
        ledger.skill_next("W123", workspace=tmp_path, state_root=tmp_path / ".cache/chemex/recursive/skills")
    assert exc.value.code == "MODE_CONFLICT"


def test_unknown_name_does_not_trigger_substring_rule():
    check = step_verify(dict(prev_smiles="CC", next_smiles="CC", reaction_type="red"), infer_rule=False)
    assert check["reaction_type_recognized"] is None


def _stereo_record(row):
    return dict(
        row,
        outcome="formed",
        reactants=[dict(label="x", smiles="C[C@H](O)CC")],
        products=[dict(label="y", smiles="C[C@H](O)CC")],
    )


def test_computation_releases_write_lock_and_loses_stale_race(paper, monkeypatch):
    invoke, submit, a, init, _ = paper
    old = draft.mcs_batch.resolve

    def racing(*args, **kwargs):
        with sqlite3.connect(init["state_db"], timeout=0.1) as probe:
            probe.execute("BEGIN IMMEDIATE")
            probe.rollback()
        monkeypatch.setattr(draft.mcs_batch, "resolve", old)
        assert submit(dict(a, notes="other writer"))["revision"] == 1
        return old(*args, **kwargs)

    monkeypatch.setattr(draft.mcs_batch, "resolve", racing)
    outcome = submit(_stereo_record(a))
    assert outcome["results"][0]["error_code"] == "STALE_REVISION"
    assert invoke("next", focus="a")["items"][0]["record"]["notes"] == "other writer"


def test_cas_preserves_replay_when_another_writer_wins_with_same_group(paper, monkeypatch):
    invoke, submit, a, init, _ = paper
    old = draft.mcs_batch.resolve

    def racing(*args, **kwargs):
        monkeypatch.setattr(draft.mcs_batch, "resolve", old)
        assert submit(a)["revision"] == 1
        return old(*args, **kwargs)

    monkeypatch.setattr(draft.mcs_batch, "resolve", racing)
    result = submit(a)
    assert result["results"][0]["replayed"] and result["revision"] == 1


def test_commit_rechecks_protection_after_compute(paper, monkeypatch):
    invoke, submit, a, init, _ = paper
    old = draft.mcs_batch.resolve

    def protect(*args, **kwargs):
        with sqlite3.connect(init["state_db"]) as c:
            c.execute("CREATE TABLE human_reviews (id TEXT)")
        return old(*args, **kwargs)

    monkeypatch.setattr(draft.mcs_batch, "resolve", protect)
    with pytest.raises(db.SkillError, match="REVIEW_PROTECTED"):
        submit(_stereo_record(a))
    assert invoke("next")["total"] == 0


def test_changed_pdf_during_compute_prevents_stale_evidence(paper, monkeypatch):
    invoke, submit, a, _, path = paper
    old = draft.mcs_batch.resolve

    def change(*args, **kwargs):
        path.write_bytes(path.read_bytes() + b" ")
        return old(*args, **kwargs)

    monkeypatch.setattr(draft.mcs_batch, "resolve", change)
    with pytest.raises(db.SkillError, match="DOCUMENT_CHANGED"):
        submit(_stereo_record(a))
    assert invoke("next")["total"] == 0


def test_yield_patch_reuses_pattern_and_replay_skips_compute(paper, monkeypatch):
    invoke, submit, a, _, _ = paper
    monkeypatch.delenv("CHEMEX_MCS_CACHE", raising=False)
    first = submit(_stereo_record(a))
    assert first["mcs_metrics"]["submitted"] == 1
    patch = dict(id="a", yield_raw="68%")
    again = submit(patch, revision=1)
    assert again["mcs_metrics"]["hits"] == 1 and not again["mcs_metrics"]["submitted"]
    replay = submit(patch, revision=1)
    assert replay["results"][0]["replayed"] and replay["mcs_metrics"]["requests"] == 0
    assert invoke("next", focus="a")["items"][0]["record"]["yield_raw"] == "68%"


def test_cancellation_retains_pending_status_and_pass2(paper, monkeypatch):
    invoke, submit, a, _, _ = paper
    from chemex.tools import mcs_solver

    monkeypatch.setattr(mcs_solver, "solve", lambda *_: mcs_solver.Result("canceled"))
    monkeypatch.setenv("CHEMEX_MCS_BACKEND", "inline")
    assert submit(_stereo_record(a))["ok"]
    check = invoke("next", focus="a")["items"][0]
    assert check["requires_stereo_pass2"] and "MCS_CANCELED" in check["pass2_triggers"]
    assert not check["step_verify"]["passed"]
