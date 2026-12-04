"""End-to-end tests for the four ChemEx V0.1.5 ChemData CLI tools.

Every test drives the real command line with `python -X utf8 <tool>.py ...` and
checks the JSON envelope contract, then asserts on the returned data.  The
tests use the real benchmark fixtures:

* ``_data/v015/openchemie/r_group_resolution_data.json`` (78 OpenChemIE figures)
* ``_data/v015/chemeagle/extracted/PDF_groundtruth/acs.joc.2c00176.pdf``
* ``_data/v015/opsin/opsin-cli.jar`` through the local `java`

Run from anywhere with::

    python -X utf8 tests/test_tools.py
    pytest tests/test_tools.py -q
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

STAGE = Path(__file__).resolve().parents[1]
SCRIPTS = STAGE / "scripts"


def _find_repo() -> Path:
    for parent in (STAGE, *STAGE.parents):
        if (parent / "_data" / "v015").is_dir():
            return parent
    raise RuntimeError(f"cannot locate _data/v015 above {STAGE}")


REPO = _find_repo()
PDF = (
    REPO
    / "_data"
    / "v015"
    / "chemeagle"
    / "extracted"
    / "PDF_groundtruth"
    / "acs.joc.2c00176.pdf"
)
RGROUP_DATA = REPO / "_data" / "v015" / "openchemie" / "r_group_resolution_data.json"
ERROR_CODES = {
    "invalid_smiles",
    "cannot_map",
    "provider_not_configured",
    "unsupported_unit",
    "missing_input",
    "internal_error",
}
SUPPORTED_QUOTE = (
    "a broad substrate scope, good product yields, and atom economy"
)


def run_cli(tool: str, *args: str, env: dict[str, str] | None = None):
    command = [sys.executable, "-X", "utf8", str(SCRIPTS / f"{tool}.py"), *args]
    return subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        cwd=str(SCRIPTS),
        env=env,
    )


def run_ok(tool: str, *args: str, env: dict[str, str] | None = None) -> dict:
    completed = run_cli(tool, *args, env=env)
    if completed.returncode != 0 or completed.stderr.strip():
        raise AssertionError(
            f"{tool} {' '.join(args[:3])} failed:\n"
            f"exit={completed.returncode}\nstdout={completed.stdout}\nstderr={completed.stderr}"
        )
    payload = json.loads(completed.stdout)
    assert payload["ok"] is True, payload
    assert payload["tool"] == tool, payload
    assert isinstance(payload["data"], dict), payload
    return payload["data"]


def run_error(
    tool: str,
    *args: str,
    expected_code: str | None = None,
    env: dict[str, str] | None = None,
) -> dict:
    completed = run_cli(tool, *args, env=env)
    assert completed.returncode == 1, (
        f"{tool} expected exit 1, got {completed.returncode}: {completed.stderr}"
    )
    assert completed.stdout.strip() == "", f"stdout must be empty on failure: {completed.stdout}"
    payload = json.loads(completed.stderr)
    assert payload["ok"] is False, payload
    assert payload["tool"] == tool, payload
    error = payload["error"]
    assert error["code"] in ERROR_CODES, error
    assert error["message"], error
    if expected_code is not None:
        assert error["code"] == expected_code, error
    return error


def canonical(smiles: str) -> str:
    from rdkit import Chem

    return Chem.MolToSmiles(Chem.MolFromSmiles(smiles))


def load_openchemie_entry(index: int = 0) -> dict:
    entries = json.loads(RGROUP_DATA.read_text(encoding="utf-8"))
    assert len(entries) == 78, len(entries)
    return entries[index]


class TestEnvelopeContract(unittest.TestCase):
    """Every tool emits one JSON object on stdout or one error object on stderr."""

    def test_unknown_subcommands_are_typed_errors(self) -> None:
        for tool in ("registry", "name2structure", "reconstruct", "evidence"):
            with self.subTest(tool=tool):
                error = run_error(tool, "no-such-command", expected_code="missing_input")
                self.assertIn("subcommands", error.get("hint", ""))

    def test_invalid_smiles_is_typed(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = str(Path(tmp) / "registry.json")
            error = run_error(
                "registry",
                "add-compound",
                "--path",
                path,
                "--label",
                "3a",
                "--smiles",
                "this-is-not-a-smiles",
                expected_code="invalid_smiles",
            )
            self.assertIn("RDKit", error["message"])


class TestRegistry(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self._tmp.name) / "registry.json")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _add(self, label: str, smiles: str, **extra: str) -> dict:
        args = ["add-compound", "--path", self.path, "--label", label, "--smiles", smiles]
        for key, value in extra.items():
            args.extend([f"--{key}", value])
        return run_ok("registry", *args)

    def test_add_compound_new_duplicate_conflict(self) -> None:
        first = self._add(
            "2a",
            "COc1ccc(C=O)cc1",
            page="1",
            source="figure",
            evidence="2a",
            name="4-methoxybenzaldehyde",
        )
        self.assertEqual(first["status"], "new")
        self.assertEqual(first["compoundCount"], 1)
        self.assertEqual(first["structureKey"], "COc1ccc(C=O)cc1")
        self.assertEqual(first["conflicts"], [])

        duplicate = self._add("2a", "O=Cc1ccc(OC)cc1", page="3")
        self.assertEqual(duplicate["status"], "duplicate")
        self.assertEqual(duplicate["compoundId"], first["compoundId"])
        self.assertEqual(duplicate["compoundCount"], 1)

        conflict = self._add("2a", "CC(=O)O", page="4")
        self.assertEqual(conflict["status"], "conflict")
        self.assertEqual(conflict["compoundCount"], 2)
        self.assertEqual(len(conflict["conflicts"]), 1)
        recorded = conflict["conflicts"][0]
        self.assertEqual(recorded["label"], "2a")
        self.assertEqual(recorded["existingStructureKey"], "COc1ccc(C=O)cc1")
        self.assertEqual(recorded["newStructureKey"], "CC(=O)O")
        self.assertEqual(recorded["pages"], [1, 3, 4])

    def test_lookup_by_label_and_smiles(self) -> None:
        self._add("3a", "COc1ccc(C=O)cc1", page="2", source="scheme")
        self._add("3a", "CC(=O)O", page="5")
        self._add("4b", "c1ccccc1", page="6", source="text")

        by_label = run_ok("registry", "lookup", "--path", self.path, "--label", "3a")
        self.assertTrue(by_label["found"])
        self.assertEqual(by_label["count"], 2)
        self.assertEqual([entry["structureKey"] for entry in by_label["entries"]],
                         ["COc1ccc(C=O)cc1", "CC(=O)O"])
        self.assertEqual(by_label["entries"][0]["pages"], [2])
        self.assertEqual(by_label["entries"][0]["sources"], ["scheme"])
        self.assertEqual(by_label["entries"][0]["evidenceCount"], 1)
        self.assertEqual(by_label["entries"][0]["conflictCount"], 1)

        by_smiles = run_ok(
            "registry", "lookup", "--path", self.path, "--smiles", "O=Cc1ccc(OC)cc1"
        )
        self.assertEqual(by_smiles["count"], 1)
        self.assertEqual(by_smiles["entries"][0]["label"], "3a")

        missing = run_ok("registry", "lookup", "--path", self.path, "--label", "zz")
        self.assertFalse(missing["found"])
        self.assertEqual(missing["count"], 0)

    def test_add_reaction_new_and_duplicate(self) -> None:
        reactants = json.dumps(
            [
                {"smiles": "*C(=O)NN=CC(F)(F)F", "label": "1"},
                {"smiles": "N#CN"},
            ]
        )
        products = json.dumps([{"smiles": "*C(=O)N1NC(C(F)(F)F)N=C1N"}])
        first = run_ok(
            "registry",
            "add-reaction",
            "--path",
            self.path,
            "--reactants",
            reactants,
            "--products",
            products,
            "--page",
            "2",
            "--evidence",
            "1a",
        )
        self.assertEqual(first["status"], "new")
        self.assertEqual(first["reactionCount"], 1)
        self.assertEqual(first["reactionId"], "R1")

        # Same reaction with reordered reactants must be a duplicate.
        reordered = json.dumps(
            [{"smiles": "N#CN"}, {"smiles": "*C(=O)NN=CC(F)(F)F"}]
        )
        second = run_ok(
            "registry",
            "add-reaction",
            "--path",
            self.path,
            "--reactants",
            reordered,
            "--products",
            products,
        )
        self.assertEqual(second["status"], "duplicate")
        self.assertEqual(second["reactionId"], first["reactionId"])
        self.assertEqual(second["reactionCount"], 1)

        document = run_ok("registry", "export", "--path", self.path)
        self.assertEqual(document["schema"], "chemdata.registry/1")
        self.assertEqual(len(document["reactions"]), 1)
        self.assertEqual(document["reactions"][0]["pages"], [2])

    def test_conflicts_stats_export(self) -> None:
        self._add("3a", "c1ccccc1", page="1")
        self._add("3b", "c1ccccc1", page="2")  # same structure, different label
        self._add("3a", "CC", page="3")  # label conflict

        conflicts = run_ok("registry", "conflicts", "--path", self.path)
        self.assertEqual(conflicts["conflictCount"], 1)
        self.assertEqual(conflicts["labelConflicts"], 1)
        self.assertEqual(len(conflicts["structureConflicts"]), 1)
        group = conflicts["structureConflicts"][0]
        self.assertEqual(group["structureKey"], "c1ccccc1")
        self.assertEqual(group["labels"], ["3a", "3b"])

        stats = run_ok("registry", "stats", "--path", self.path)
        self.assertEqual(stats["compoundCount"], 3)
        self.assertEqual(stats["reactionCount"], 0)
        self.assertEqual(stats["conflictCount"], 1)
        self.assertEqual(stats["pages"], [1, 2, 3])
        self.assertEqual(stats["labelCount"], 2)

        document = run_ok("registry", "export", "--path", self.path)
        self.assertEqual(set(document), {"schema", "createdAt", "updatedAt",
                                         "compounds", "reactions", "conflicts"})
        self.assertEqual(len(document["compounds"]), 3)
        self.assertEqual(len(document["conflicts"]), 1)

    def test_duplicate_add_appends_evidence_once(self) -> None:
        self._add("5", "CCO", page="7", source="figure", evidence="5")
        self._add("5", "CCO", page="7", source="figure", evidence="5")
        self._add("5", "CCO", page="9", source="text", evidence="5b")
        entry = run_ok("registry", "lookup", "--path", self.path, "--label", "5")[
            "entries"
        ][0]
        self.assertEqual(entry["pages"], [7, 9])
        self.assertEqual(entry["sources"], ["figure", "text"])
        self.assertEqual(entry["evidenceCount"], 2)

    def test_missing_registry_file_reads_are_empty(self) -> None:
        missing = str(Path(self._tmp.name) / "absent.json")
        lookup = run_ok("registry", "lookup", "--path", missing)
        self.assertFalse(lookup["found"])
        stats = run_ok("registry", "stats", "--path", missing)
        self.assertEqual(stats["compoundCount"], 0)
        exported = run_ok("registry", "export", "--path", missing)
        self.assertEqual(exported["compounds"], [])


class TestName2Structure(unittest.TestCase):
    def test_resolve_known_name(self) -> None:
        data = run_ok("name2structure", "resolve", "--name", "4-methoxybenzaldehyde")
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["canonicalSmiles"], "COc1ccc(C=O)cc1")
        self.assertEqual(data["formula"], "C8H8O2")
        self.assertTrue(data["inchiKey"].startswith("ZRSNZINYAWTAHE"))
        self.assertIsNone(data["error"])

    def test_resolve_unparsed_name(self) -> None:
        data = run_ok(
            "name2structure", "resolve", "--name", "not a chemical name xyz"
        )
        self.assertEqual(data["status"], "unparsed")
        self.assertIsNone(data["smiles"])
        self.assertIsNone(data["canonicalSmiles"])
        self.assertIsNone(data["inchiKey"])
        self.assertIn("unparsable", data["error"])

    def test_batch_preserves_order_and_ids(self) -> None:
        names = json.dumps(
            [
                {"id": "1", "name": "benzoic acid"},
                {"id": "2", "name": "not a chemical name xyz"},
                {"id": "3", "name": "ethanol"},
                {"id": "4", "name": "benzoic acid"},
            ]
        )
        data = run_ok("name2structure", "batch", "--names", names)
        self.assertEqual(data["okCount"], 3)
        self.assertEqual(data["unparsedCount"], 1)
        self.assertEqual(
            [result["id"] for result in data["results"]], ["1", "2", "3", "4"]
        )
        self.assertEqual(
            [result["status"] for result in data["results"]],
            ["ok", "unparsed", "ok", "ok"],
        )
        self.assertEqual(data["results"][0]["canonicalSmiles"], "O=C(O)c1ccccc1")
        self.assertEqual(data["results"][2]["canonicalSmiles"], "CCO")
        # A repeated name is served from the in-process cache in the same order.
        self.assertEqual(
            data["results"][3]["canonicalSmiles"],
            data["results"][0]["canonicalSmiles"],
        )

    def test_batch_from_names_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            names_file = Path(tmp) / "names.json"
            names_file.write_text(
                json.dumps(["benzoic acid", "benzene"]), encoding="utf-8"
            )
            data = run_ok(
                "name2structure", "batch", "--names-file", str(names_file)
            )
        self.assertEqual(data["okCount"], 2)
        self.assertEqual(
            [result["canonicalSmiles"] for result in data["results"]],
            ["O=C(O)c1ccccc1", "c1ccccc1"],
        )
        self.assertNotIn("id", data["results"][0])

    def test_compare_structure_and_stereo(self) -> None:
        same = run_ok(
            "name2structure",
            "compare",
            "--name",
            "(E)-stilbene",
            "--smiles",
            "c1ccc(/C=C/c2ccccc2)cc1",
        )
        self.assertEqual(same["status"], "ok")
        self.assertTrue(same["sameStructure"])
        self.assertTrue(same["sameConnectivity"])
        self.assertFalse(same["stereoDifference"])
        self.assertEqual(same["inchiKeyName"], same["inchiKeyGiven"])

        stereo = run_ok(
            "name2structure",
            "compare",
            "--name",
            "(E)-stilbene",
            "--smiles",
            "c1ccc(/C=C\\c2ccccc2)cc1",
        )
        self.assertFalse(stereo["sameStructure"])
        self.assertTrue(stereo["sameConnectivity"])
        self.assertTrue(stereo["stereoDifference"])
        self.assertNotEqual(stereo["inchiKeyName"], stereo["inchiKeyGiven"])

    def test_compare_with_unparsed_name(self) -> None:
        data = run_ok(
            "name2structure",
            "compare",
            "--name",
            "not a chemical name xyz",
            "--smiles",
            "CCO",
        )
        self.assertEqual(data["status"], "unparsed")
        self.assertIsNone(data["sameStructure"])
        self.assertIsNone(data["sameConnectivity"])
        self.assertEqual(data["givenCanonical"], "CCO")

    def test_cas_number_stripping(self) -> None:
        stripped = run_ok(
            "name2structure", "resolve", "--name", "ethanol (64-17-5)"
        )
        self.assertEqual(stripped["status"], "ok")
        self.assertEqual(stripped["canonicalSmiles"], "CCO")
        self.assertEqual(stripped["name"], "ethanol (64-17-5)")

        kept = run_ok(
            "name2structure", "resolve", "--name", "ethanol (64-17-5)", "--keep-cas"
        )
        self.assertEqual(kept["status"], "unparsed")

    def test_provider_not_configured(self) -> None:
        env = dict(os.environ)
        env["CHEMEX_OPSIN_JAR"] = str(Path(tempfile.gettempdir()) / "no-such.jar")
        error = run_error(
            "name2structure",
            "resolve",
            "--name",
            "benzoic acid",
            expected_code="provider_not_configured",
            env=env,
        )
        self.assertIn("CHEMEX_OPSIN_JAR", error["message"])


class TestReconstruct(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.entry = load_openchemie_entry(0)
        cls.template = cls.entry["reaction_template"]
        cls.concrete = cls.entry["detailed_reactions"]["a"]
        cls.expected_product = "NC1=NC(C(F)(F)F)NN1C(=O)c1ccccc1"

    def test_stats_real_template(self) -> None:
        data = run_ok(
            "reconstruct", "stats", "--template", json.dumps(self.template)
        )
        self.assertEqual(data["dummyCount"], 2)
        self.assertEqual(data["labels"], ["1"])
        self.assertEqual(data["unlabeledDummyCount"], 2)
        self.assertFalse(data["ambiguous"])
        self.assertIn("1", data["hint"])

    def test_assemble_real_openchemie(self) -> None:
        data = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            json.dumps(self.template),
            "--substituents",
            json.dumps({"1": "c1ccccc1"}),
        )
        self.assertTrue(data["valid"])
        self.assertEqual(data["problems"], [])
        self.assertEqual(data["dummiesReplaced"], 2)
        self.assertEqual(data["method"], "chemdata_reconstruct/1")
        self.assertEqual(data["products"], [canonical(self.expected_product)])
        self.assertEqual(
            sorted(data["reactants"]),
            sorted(canonical(smiles) for smiles in self.concrete["reactants"]),
        )
        self.assertEqual(
            data["reactionSmiles"],
            ".".join(data["reactants"]) + ">>" + ".".join(data["products"]),
        )

    def test_assemble_multi_dummy_chemeagle_template(self) -> None:
        template = json.dumps(
            {"reactants": ["[1*]C([2*])=O"], "products": ["[1*]C(=O)[2*]"]}
        )
        ethyl = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            template,
            "--substituents",
            json.dumps({"1": "c1ccccc1", "2": "CC"}),
        )
        self.assertTrue(ethyl["valid"])
        # Substituents attach through their atom 0, so "CC" is an ethyl group.
        self.assertEqual(ethyl["products"], [canonical("CCC(=O)c1ccccc1")])
        self.assertEqual(ethyl["dummiesReplaced"], 4)

        methyl = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            template,
            "--substituents",
            json.dumps({"1": "c1ccccc1", "2": "C"}),
        )
        self.assertEqual(methyl["products"], [canonical("CC(=O)c1ccccc1")])

    def test_assemble_accepts_object_side_and_key_aliases(self) -> None:
        object_template = json.dumps(
            {
                "reactants": [
                    {"smiles": "*C(=O)NN=CC(F)(F)F", "label": "1"},
                    {"smiles": "N#CN"},
                ],
                "products": [{"smiles": "*C(=O)N1NC(C(F)(F)F)N=C1N"}],
            }
        )
        by_alias = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            object_template,
            "--substituents",
            json.dumps({"R1": "c1ccccc1"}),
        )
        self.assertEqual(by_alias["products"], [canonical(self.expected_product)])
        by_bare = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            json.dumps(self.template),
            "--substituents",
            json.dumps({"R": "c1ccccc1"}),
        )
        self.assertEqual(by_bare["products"], [canonical(self.expected_product)])
        for alias in ("[*:1]", "[1*]", "r1"):
            with self.subTest(alias=alias):
                aliased = run_ok(
                    "reconstruct",
                    "assemble",
                    "--template",
                    json.dumps(self.template),
                    "--substituents",
                    json.dumps({alias: "c1ccccc1"}),
                )
                self.assertEqual(aliased["products"], [canonical(self.expected_product)])

    def test_assemble_batch_mixed(self) -> None:
        cases = [
            {
                "id": "a",
                "template": self.template,
                "substituents": {"1": "c1ccccc1"},
            },
            {
                "id": "broken",
                "template": {"reactants": ["notasmiles"], "products": ["C"]},
                "substituents": {},
            },
            {
                "id": "unmapped",
                "template": self.template,
                "substituents": {"2": "C"},
            },
        ]
        data = run_ok(
            "reconstruct", "assemble-batch", "--cases", json.dumps(cases)
        )
        self.assertEqual(data["okCount"], 1)
        self.assertEqual(data["failedCount"], 2)
        self.assertEqual([result["id"] for result in data["results"]],
                         ["a", "broken", "unmapped"])
        self.assertEqual(
            data["results"][0]["products"], [canonical(self.expected_product)]
        )
        self.assertFalse(data["results"][1]["valid"])
        self.assertEqual(data["results"][1]["error"]["code"], "invalid_smiles")
        self.assertEqual(data["results"][2]["error"]["code"], "cannot_map")

    def test_check_consistent_real(self) -> None:
        data = run_ok(
            "reconstruct",
            "check",
            "--template",
            json.dumps(self.template),
            "--substituents",
            json.dumps({"1": "c1ccccc1"}),
            "--concrete",
            json.dumps(self.concrete),
        )
        self.assertTrue(data["consistent"])
        self.assertEqual(data["differences"], [])
        self.assertEqual(
            data["assembled"]["products"], [canonical(self.expected_product)]
        )

    def test_check_inconsistent_real(self) -> None:
        other_concrete = self.entry["detailed_reactions"]["b"]
        data = run_ok(
            "reconstruct",
            "check",
            "--template",
            json.dumps(self.template),
            "--substituents",
            json.dumps({"1": "c1ccccc1"}),
            "--concrete",
            json.dumps(other_concrete),
        )
        self.assertFalse(data["consistent"])
        self.assertTrue(data["differences"])
        differing_sides = {difference["side"] for difference in data["differences"]}
        self.assertEqual(differing_sides, {"reactants", "products"})
        product_difference = next(
            difference
            for difference in data["differences"]
            if difference["side"] == "products"
        )
        self.assertIn(canonical(self.expected_product), product_difference["actual"])
        self.assertNotEqual(
            product_difference["expected"], product_difference["actual"]
        )

    def test_derive_real_roundtrip(self) -> None:
        derived = run_ok(
            "reconstruct",
            "derive",
            "--template",
            json.dumps(self.template),
            "--concrete",
            json.dumps(self.concrete),
        )
        self.assertEqual(derived["substituents"], {"1": "c1ccccc1"})
        self.assertEqual(derived["warnings"], [])
        self.assertEqual(len(derived["matches"]), 2)
        self.assertEqual(
            [match["side"] for match in derived["matches"]],
            ["reactants", "products"],
        )
        assembled = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            json.dumps(self.template),
            "--substituents",
            json.dumps(derived["substituents"]),
        )
        self.assertEqual(assembled["products"], [canonical(self.expected_product)])

    def test_derive_hydrogen_substituent(self) -> None:
        template = json.dumps(
            {
                "reactants": ["[*:1]C(=O)N[*:2]"],
                "products": ["[*:1]C(=O)N[*:2]"],
            }
        )
        concrete = json.dumps(
            {"reactants": ["CC(N)=O"], "products": ["CC(N)=O"]}
        )
        derived = run_ok(
            "reconstruct",
            "derive",
            "--template",
            template,
            "--concrete",
            concrete,
        )
        self.assertEqual(derived["substituents"], {"1": "C", "2": "[H]"})
        assembled = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            template,
            "--substituents",
            json.dumps(derived["substituents"]),
        )
        self.assertEqual(
            assembled["products"], [canonical("CC(N)=O")]
        )
        # A bare "H" is accepted as the hydrogen substituent and means "[H]".
        bare_h = run_ok(
            "reconstruct",
            "assemble",
            "--template",
            template,
            "--substituents",
            json.dumps({"1": "C", "2": "H"}),
        )
        self.assertEqual(bare_h["products"], [canonical("CC(N)=O")])

    def test_ambiguous_unlabelled_template(self) -> None:
        template = json.dumps(
            {"reactants": ["*CC*"], "products": ["*CC*"]}
        )
        stats = run_ok("reconstruct", "stats", "--template", template)
        self.assertTrue(stats["ambiguous"])
        self.assertEqual(stats["labels"], ["R"])
        error = run_error(
            "reconstruct",
            "assemble",
            "--template",
            template,
            "--substituents",
            json.dumps({"1": "C"}),
            expected_code="cannot_map",
        )
        self.assertIn("[*:1]", error["hint"])

    def test_invalid_template_is_typed(self) -> None:
        run_error(
            "reconstruct",
            "stats",
            "--template",
            json.dumps({"reactants": ["notasmiles"], "products": ["C"]}),
            expected_code="invalid_smiles",
        )


class TestEvidence(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.pdf_sha256 = hashlib.sha256(PDF.read_bytes()).hexdigest()

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = str(Path(self._tmp.name) / "evidence.json")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_verify_supported_real_quote(self) -> None:
        data = run_ok(
            "evidence",
            "verify",
            "--pdf",
            str(PDF),
            "--page",
            "1",
            "--quote",
            SUPPORTED_QUOTE,
        )
        self.assertTrue(data["supported"])
        self.assertFalse(data["partial"])
        self.assertEqual(data["pageNumber"], 1)
        self.assertEqual(data["quoteLength"], len(SUPPORTED_QUOTE))
        self.assertEqual(data["ratio"], 1.0)
        self.assertEqual(data["reason"], "verbatim_match")
        self.assertIn("broad substrate scope", data["bestSnippet"])

    def test_verify_invented_quote_unsupported(self) -> None:
        data = run_ok(
            "evidence",
            "verify",
            "--pdf",
            str(PDF),
            "--page",
            "1",
            "--quote",
            "the catalyst was recycled five times without loss of activity",
        )
        self.assertFalse(data["supported"])
        self.assertFalse(data["partial"])
        self.assertLess(data["ratio"], 0.85)
        self.assertEqual(data["reason"], "no_match")
        self.assertLessEqual(len(data["bestSnippet"]), 300)

    def test_verify_partial_quote(self) -> None:
        data = run_ok(
            "evidence",
            "verify",
            "--pdf",
            str(PDF),
            "--page",
            "1",
            "--quote",
            "a broad substrate scope, good product yields, and atom conservation",
        )
        self.assertFalse(data["supported"])
        self.assertTrue(data["partial"])
        self.assertGreaterEqual(data["ratio"], 0.85)
        self.assertEqual(data["reason"], "partial_match")

    def test_verify_missing_page_is_typed(self) -> None:
        run_error(
            "evidence",
            "verify",
            "--pdf",
            str(PDF),
            "--page",
            "999",
            "--quote",
            SUPPORTED_QUOTE,
            expected_code="missing_input",
        )

    def test_verify_non_pdf_is_typed(self) -> None:
        text_file = Path(self._tmp.name) / "not-a.pdf"
        text_file.write_text("plain text, not a PDF", encoding="utf-8")
        run_error(
            "evidence",
            "verify",
            "--pdf",
            str(text_file),
            "--page",
            "1",
            "--quote",
            "anything",
            expected_code="missing_input",
        )

    def test_record_list_audit_dedupe(self) -> None:
        first = run_ok(
            "evidence",
            "record",
            "--path",
            self.path,
            "--pdf",
            str(PDF),
            "--page",
            "1",
            "--quote",
            SUPPORTED_QUOTE,
            "--kind",
            "reaction",
            "--id",
            "R1",
        )
        self.assertTrue(first["record"]["supported"])
        self.assertEqual(first["record"]["pdfSha256"], self.pdf_sha256)
        self.assertEqual(
            first["totals"], {"records": 1, "supported": 1, "partial": 0, "unsupported": 0}
        )

        repeated = run_ok(
            "evidence",
            "record",
            "--path",
            self.path,
            "--pdf",
            str(PDF),
            "--page",
            "1",
            "--quote",
            "  " + SUPPORTED_QUOTE + "  ",
            "--kind",
            "reaction",
            "--id",
            "R1",
        )
        self.assertEqual(repeated["totals"]["records"], 1)

        run_ok(
            "evidence",
            "record",
            "--path",
            self.path,
            "--pdf",
            str(PDF),
            "--page",
            "1",
            "--quote",
            "the catalyst was recycled five times without loss of activity",
            "--kind",
            "yield",
            "--id",
            "R2",
        )
        listed = run_ok("evidence", "list", "--path", self.path)
        self.assertEqual(len(listed["records"]), 2)
        self.assertEqual(
            listed["totals"], {"records": 2, "supported": 1, "partial": 0, "unsupported": 1}
        )
        audit = run_ok("evidence", "audit", "--path", self.path)
        self.assertEqual(audit["records"], 2)
        self.assertEqual(audit["supported"], 1)
        self.assertEqual(audit["unsupported"], 1)
        self.assertEqual(audit["supportRate"], 0.5)
        self.assertEqual(len(audit["unsupportedRecords"]), 1)
        self.assertEqual(audit["unsupportedRecords"][0]["id"], "R2")

    def test_missing_evidence_file_lists_empty(self) -> None:
        missing = str(Path(self._tmp.name) / "absent.json")
        listed = run_ok("evidence", "list", "--path", missing)
        self.assertEqual(listed["records"], [])
        self.assertEqual(listed["totals"]["records"], 0)
        audit = run_ok("evidence", "audit", "--path", missing)
        self.assertEqual(audit["records"], 0)
        self.assertEqual(audit["supportRate"], 0.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
