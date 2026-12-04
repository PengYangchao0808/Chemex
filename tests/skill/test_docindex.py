"""Tests for the V0.1.6 deterministic Chemical Document Index (docindex + extensions).

Run with the documented interpreter from the repository root:

    python -m pytest tests/skill/test_docindex.py -q

These tests never touch the network, a model endpoint or OPSIN (java).  They exercise the
deterministic text/layout heuristics on a synthetic PDF, the byte-identical rebuild guarantee,
the bounded lookup contract, the coverage manifest statuses, the registry conflict detection and
the evidence semantic audit.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS_DIR = REPO_ROOT / "skills" / "chemdata" / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import docindex  # noqa: E402
import document  # noqa: E402
import evidence  # noqa: E402
import registry  # noqa: E402

PAGES = [
    [
        "Synthesis of Triazoles and Triazolines",
        "Scheme 1. Synthesis of compound 3a.",
        "Compound 3a was obtained in 78% yield after 12 h at 25 C.",
    ],
    [
        "Table 1. Scope of substrates",
        "entry substrate yield",
        "1 4-methoxybenzaldehyde 85%",
        "2 benzaldehyde 78%",
    ],
    [
        "Figure 2. Yield versus time.",
        "The reaction of 3a gave the product in 78% yield.",
    ],
]


def _make_pdf(path: Path, pages: list[list[str]] | None = None) -> Path:
    """Build a real, tiny PDF with pymupdf; each line is its own text block."""
    import pymupdf  # noqa: PLC0415

    document_handle = pymupdf.open()
    for lines in pages or PAGES:
        page = document_handle.new_page(width=612, height=792)
        y = 72.0
        for line in lines:
            page.insert_text((72, y), line, fontsize=11)
            y += 28
    document_handle.save(str(path))
    document_handle.close()
    return path


@pytest.fixture
def tiny_pdf(tmp_path: Path) -> Path:
    return _make_pdf(tmp_path / "paper.pdf")


@pytest.fixture
def tiny_index(tiny_pdf: Path, tmp_path: Path) -> Path:
    out = tmp_path / "document_index.json"
    docindex.build(str(tiny_pdf), out=str(out), cache_dir=str(tmp_path / "cache"), use_cache=False)
    return out


# ---------------------------------------------------------------------------
# Pure extraction heuristics on synthetic text
# ---------------------------------------------------------------------------
def test_caption_candidates_only_at_line_start() -> None:
    text = "Scheme 1. Synthesis of 3a\nFigure 2. Plot of yields"
    candidates = docindex._caption_candidates(text)
    assert [(c["kind"], c["label"]) for c in candidates] == [
        ("scheme", "Scheme 1"),
        ("figure", "Figure 2"),
    ]
    assert all(candidate["atLineStart"] for candidate in candidates)

    inline = "as proposed in Scheme 4. At first the reagent"
    inline_candidates = docindex._caption_candidates(inline)
    assert len(inline_candidates) == 1
    assert inline_candidates[0]["atLineStart"] is False


def test_compound_labels_respect_boundaries_and_units() -> None:
    text = "compound 3a and 4b were isolated; the reaction ran for 3h with 1e-3 M 5d and 12 h"
    labels = {label for label, _ in docindex._compound_occurrences(text)}
    assert "3a" in labels and "4b" in labels
    # units / scientific notation are not compound labels
    assert "3h" not in labels
    assert "1e" not in labels
    # 12 h and 5d: "5d" is a compound-shaped token, "12" alone is not a label
    assert "12" not in labels


def test_name_hint_recovers_the_full_name_before_a_label() -> None:
    text = (
        "The residue was purified to afford pure product 3. "
        "(phenyl)methanone (3a). Purified by chromatography."
    )
    start = text.find("3a")
    assert docindex._name_hint_before(text, start) == "(phenyl)methanone"


def test_build_extracts_pages_sections_captions_tables_compounds_procedures(tiny_index: Path) -> None:
    index = docindex.load_index(str(tiny_index))
    assert index["schema"] == docindex.INDEX_SCHEMA
    assert index["pdf"]["pageCount"] == 3
    assert index["pdf"]["sha256"] == hashlib.sha256(
        (tiny_index.parent / "paper.pdf").read_bytes()
    ).hexdigest()
    assert index["pages"][0]["charCount"] > 0
    assert index["sections"], "at least the fallback body section must exist"

    labels = {figure["label"] for figure in index["figures"]}
    assert {"Scheme 1", "Figure 2"} <= labels
    assert index["tables"][0]["label"] == "Table 1"
    assert index["tables"][0]["isRgroupScope"] is True
    compounds = {compound["label"]: compound for compound in index["compounds"]}
    assert "3a" in compounds
    assert 1 in compounds["3a"]["pages"]
    assert index["procedures"] and index["procedures"][0]["yields"] == ["78%"]
    # a figure bbox is either recovered or explicitly marked as the caption block
    for figure in index["figures"]:
        assert figure["bbox"] is None or len(figure["bbox"]) == 4
        assert figure["bboxSource"] in (
            "caption_block",
            "vector_drawings_approx",
            "raster_images",
            None,
        )


def test_build_is_byte_identical_and_cache_round_trips(tiny_pdf: Path, tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    first = docindex.build(
        str(tiny_pdf), out=str(tmp_path / "a.json"), cache_dir=str(cache_dir), use_cache=True
    )
    second = docindex.build(
        str(tiny_pdf), out=str(tmp_path / "b.json"), cache_dir=str(cache_dir), use_cache=False
    )
    assert first["indexSha256"] == second["indexSha256"]
    assert (tmp_path / "a.json").read_bytes() == (tmp_path / "b.json").read_bytes()

    # cache: a later build reads the cache and produces the same bytes
    third = docindex.build(
        str(tiny_pdf), out=str(tmp_path / "c.json"), cache_dir=str(cache_dir), use_cache=True
    )
    assert third["fromCache"] is True
    assert third["indexSha256"] == first["indexSha256"]
    assert (tmp_path / "c.json").read_bytes() == (tmp_path / "a.json").read_bytes()
    # producedAt is a reproducible-build stamp, never wall-clock time
    payload = json.loads((tmp_path / "a.json").read_text(encoding="utf-8"))
    assert payload["pdf"]["producedAt"] == "1970-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Bounded lookup / section contract
# ---------------------------------------------------------------------------
def test_lookup_is_bounded_never_returns_page_text(tiny_index: Path) -> None:
    index = docindex.load_index(str(tiny_index))
    page_chars = {page["page"]: page["charCount"] for page in index["pages"]}

    text_hits = docindex.lookup(str(tiny_index), text="78%", max_hits=10)
    assert text_hits["hitCount"] >= 1
    assert text_hits["hitCount"] <= 10
    for hit in text_hits["hits"]:
        assert len(hit["snippet"]) <= 300
        assert hit["evidenceId"].startswith("ev-")
        # a snippet is bounded by the page it points at, never a licence to read the paper
        assert len(hit["snippet"]) <= page_chars[hit["page"]]
    # A lookup never returns more than the whole document; on a real paper it returns a small
    # fraction because every hit is capped at 300 characters.
    assert text_hits["snippetCharsReturned"] <= sum(page_chars.values())
    assert text_hits["snippetCharsReturned"] <= text_hits["hitCount"] * 300

    label_hits = docindex.lookup(str(tiny_index), label="3a")
    assert label_hits["hitCount"] >= 1
    assert {hit["kind"] for hit in label_hits["hits"]} == {"compound"}
    assert all("evidenceId" in hit for hit in label_hits["hits"])

    scheme_hits = docindex.lookup(str(tiny_index), scheme="Scheme 1")
    assert [hit["label"] for hit in scheme_hits["hits"]] == ["Scheme 1"]
    assert scheme_hits["hits"][0]["snippet"].startswith("Scheme 1.")

    with pytest.raises(docindex.ChemDataError) as empty:
        docindex.lookup(str(tiny_index))
    assert empty.value.code == "missing_input"


def test_lookup_caps_text_hits(tiny_index: Path) -> None:
    response = docindex.lookup(str(tiny_index), text="yield", max_hits=10)
    assert response["hitCount"] <= 10
    assert response["snippetCharsReturned"] <= 10 * 300


def test_section_text_is_bounded(tiny_index: Path) -> None:
    bounded = docindex.section_text(str(tiny_index), page=1, max_chars=200)
    assert bounded["page"] == 1
    assert bounded["charCount"] <= 200
    assert len(bounded["text"]) <= 200
    assert isinstance(bounded["truncated"], bool)
    with pytest.raises(docindex.ChemDataError):
        docindex.section_text(str(tiny_index), page=99)


# ---------------------------------------------------------------------------
# Coverage manifest
# ---------------------------------------------------------------------------
def test_coverage_statuses(tiny_index: Path, tmp_path: Path) -> None:
    package = {
        "schemaVersion": "0.1.0",
        "paperId": "p_tiny",
        "runId": "run-tiny",
        "revision": 1,
        "experiments": [
            {
                "experimentId": "E-page3",
                "paperId": "p_tiny",
                "entryLabel": "1",
                "conditions": {},
                "status": "machine",
                "evidenceRefs": [],
                "flags": [],
                "revision": 1,
                "page": 3,
            }
        ],
        "outcomes": [],
        "evidence": [
            {
                "evidenceId": "ev-scheme1",
                "kind": "scheme",
                "anchor": {"page": 1},
                "quote": "Scheme 1. Synthesis of compound 3a.",
            }
        ],
        "coverage": [],
        "flags": [],
        "provenance": {},
    }
    package_path = tmp_path / "package.json"
    package_path.write_text(json.dumps(package), encoding="utf-8")

    manifest = docindex.coverage(str(tiny_index), package_path=str(package_path))
    by_id = {source["id"]: source for source in manifest["sources"]}
    assert by_id["scheme-1"]["status"] == "covered"
    assert by_id["scheme-1"]["extracted"] == 1
    assert by_id["figure-2"]["status"] == "partial"  # only a page-level experiment match
    assert by_id["table-1"]["status"] == "unprocessed"
    assert manifest["totals"]["sources"] == len(manifest["sources"])
    assert manifest["totals"]["covered"] >= 1
    assert all(source["candidateInstances"] is None for source in manifest["sources"])
    # the manifest must be JSON-serialisable and table-ready
    assert set(manifest["sources"][0]) >= {"id", "kind", "label", "page", "extracted", "status"}


# ---------------------------------------------------------------------------
# Registry conflict detection (no OPSIN / java in tests)
# ---------------------------------------------------------------------------
def _fake_index_for_registry() -> dict:
    return {
        "pdf": {"path": "paper.pdf", "sha256": "0" * 64},
        "figures": [
            {
                "id": "scheme-1",
                "kind": "scheme",
                "label": "Scheme 1",
                "page": 1,
                "caption": "Scheme 1. Scope of 3a and 3b",
                "context": "3a is reused in Scheme 1",
            },
            {
                "id": "scheme-2",
                "kind": "scheme",
                "label": "Scheme 2",
                "page": 2,
                "caption": "Scheme 2. Further reactions of 3a",
                "context": "",
            },
        ],
        "tables": [],
        "compounds": [
            {
                "label": "3a",
                "firstPage": 1,
                "pages": [1, 2],
                "occurrenceCount": 4,
                "confidence": "high",
                "nameHints": [
                    {"name": "benzaldehyde", "page": 1},
                    {"name": "4-methoxybenzaldehyde", "page": 2},
                ],
                "contextSnippets": [],
            }
        ],
    }


def _opsin_payload(smiles: str, formula: str) -> dict:
    return {
        "status": "ok",
        "smiles": smiles,
        "canonicalSmiles": smiles,
        "formula": formula,
        "inchiKey": None,
    }


def test_registry_structure_conflict_detection() -> None:
    index = _fake_index_for_registry()
    compound = index["compounds"][0]
    opsin_results = {
        "benzaldehyde": _opsin_payload("O=Cc1ccccc1", "C7H6O"),
        "4-methoxybenzaldehyde": _opsin_payload("COc1ccc(C=O)cc1", "C8H8O2"),
    }
    record, conflicts = registry._compound_record(
        index, compound, opsin_available=True, opsin_results=opsin_results
    )
    assert record["label"] == "3a"
    assert len(record["smilesCandidates"]) == 2
    kinds = {conflict["kind"] for conflict in conflicts}
    assert "structure_conflict" in kinds
    assert "reused_across_sources" in kinds
    reused = next(conflict for conflict in conflicts if conflict["kind"] == "reused_across_sources")
    assert len({source["id"] for source in reused["sources"]}) == 2


def test_registry_aliases_are_not_conflicts() -> None:
    index = _fake_index_for_registry()
    compound = index["compounds"][0]
    opsin_results = {
        "benzaldehyde": _opsin_payload("O=Cc1ccccc1", "C7H6O"),
        "4-methoxybenzaldehyde": _opsin_payload("O=Cc1ccccc1", "C7H6O"),
    }
    record, conflicts = registry._compound_record(
        index, compound, opsin_available=True, opsin_results=opsin_results
    )
    assert len(record["smilesCandidates"]) == 1
    assert record["aliases"] == ["4-methoxybenzaldehyde", "benzaldehyde"]
    assert not any(conflict["kind"] == "structure_conflict" for conflict in conflicts)


def test_registry_unverified_names_when_opsin_is_unavailable() -> None:
    index = _fake_index_for_registry()
    compound = index["compounds"][0]
    record, conflicts = registry._compound_record(
        index, compound, opsin_available=False, opsin_results={}
    )
    assert record["opsinStatus"] == "opsin_unavailable"
    kinds = {conflict["kind"] for conflict in conflicts}
    assert "name_conflict_unverified" in kinds


def test_registry_build_command_writes_json_without_opsin(tmp_path: Path) -> None:
    index_path = tmp_path / "index.json"
    payload = dict(_fake_index_for_registry())
    payload["schema"] = docindex.INDEX_SCHEMA
    payload["pages"] = [{"page": 1, "charCount": 10, "sectionHint": None, "textSha256": "x", "text": "3a"}]
    index_path.write_text(json.dumps(payload), encoding="utf-8")
    out = tmp_path / "compound_registry.json"
    result = registry.dispatch(
        [
            "build",
            "--index",
            str(index_path),
            "--out",
            str(out),
            "--no-opsin",
        ]
    )
    assert result[0] == "build"
    assert out.is_file()
    written = json.loads(out.read_text(encoding="utf-8"))
    assert written["schema"] == registry.COMPOUND_REGISTRY_SCHEMA
    assert written["opsin"]["requested"] is False
    assert written["opsin"]["available"] is False
    assert "disabled" in (written["opsin"]["error"] or "")
    assert written["totals"]["labels"] == 1
    assert written["producedAt"] == "1970-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Evidence semantic audit
# ---------------------------------------------------------------------------
def test_semantic_audit_is_mechanical_only(tiny_index: Path) -> None:
    response = evidence.dispatch(
        [
            "semantic-audit",
            "--index",
            str(tiny_index),
            "--page",
            "1",
            "--quote",
            "Compound 3a was obtained in 78% yield",
            "--reaction-id",
            "R1",
        ]
    )[1]
    assert response["pageMatch"] is True
    assert response["verbatim"] is True
    assert response["partial"] is False
    assert response["entailsClaim"] is None  # semantic entailment is never claimed
    assert response["claim"]["reactionId"] == "R1"
    labels = {entry["label"] for entry in response["nearbyCompoundLabels"]}
    assert "3a" in labels
    hints = response["semanticHints"]
    assert hints["hasYieldPatternInWindow"] is True
    assert "78%" in hints["yieldTokensInWindow"]
    assert hints["note"].startswith("mechanically observable")


def test_semantic_audit_reports_partial_and_wrong_page(tiny_index: Path) -> None:
    response = evidence.dispatch(
        [
            "semantic-audit",
            "--index",
            str(tiny_index),
            "--page",
            "2",
            "--quote",
            "Compound 3a was obtained in 78% yield",
        ]
    )[1]
    assert response["verbatim"] is False
    assert 1 in response["quoteFoundOnPages"]
    assert response["entailsClaim"] is None


# ---------------------------------------------------------------------------
# document.py wiring: the four index subcommands are registered and dispatch
# ---------------------------------------------------------------------------
def test_document_tool_exposes_index_subcommands() -> None:
    assert {
        "index-build",
        "index-lookup",
        "index-section",
        "index-coverage",
    } <= set(document.SUBCOMMANDS)
    assert {"index-build", "index-lookup", "index-section", "index-coverage"} <= set(
        document._HANDLERS
    )


def test_document_index_build_and_lookup_dispatch(tiny_pdf: Path, tmp_path: Path) -> None:
    index_path = tmp_path / "idx.json"
    command, data = document.dispatch(
        [
            "index-build",
            "--pdf",
            str(tiny_pdf),
            "--out",
            str(index_path),
            "--cache-dir",
            str(tmp_path / "cache"),
            "--no-cache",
        ]
    )
    assert command == "index-build"
    assert index_path.is_file()
    assert data["stats"]["pages"] == 3

    command, lookup = document.dispatch(
        ["index-lookup", "--index", str(index_path), "--label", "3a"]
    )
    assert command == "index-lookup"
    assert lookup["hitCount"] >= 1
    assert lookup["hits"][0]["kind"] == "compound"

    command, section = document.dispatch(
        ["index-section", "--index", str(index_path), "--page", "1", "--max-chars", "200"]
    )
    assert command == "index-section"
    assert section["charCount"] <= 200
