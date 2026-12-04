"""Regression: the Skill states the contract rules the harness had to project.

These tests pin the *text* of the Skill to the observed failure classes. They exist because the
V0.1.1 loop is "error -> Skill/Tool revision -> regression test": if a future edit deletes the rule
that fixed a failure class, this test fails instead of the benchmark silently regressing.
"""

from __future__ import annotations

from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SKILL = REPO / "skills" / "chemdata" / "SKILL.md"
SKELETON = REPO / "skills" / "chemdata" / "references" / "package-skeleton.md"
CONTRACT_LESSON = REPO / "skills" / "chemdata" / "lessons" / "contract-shape.md"
LABEL_LESSON = REPO / "skills" / "chemdata" / "lessons" / "entry-labels.md"
VERSION = REPO / "skills" / "chemdata" / "VERSION"


def _read(path: Path) -> str:
    assert path.is_file(), f"missing skill document: {path}"
    return path.read_text(encoding="utf-8")


def test_skill_links_the_contract_reference_and_lessons():
    skill = _read(SKILL)
    assert "references/package-skeleton.md" in skill
    assert "lessons/contract-shape.md" in skill
    assert "lessons/entry-labels.md" in skill


def test_skeleton_states_every_projected_trap():
    text = _read(SKELETON)
    for token in ("evidenceId", "coverage[].kind", "operator", "sourceId", "spaces"):
        assert token in text, f"package-skeleton.md no longer states {token!r}"
    # The skeleton must be a *valid* shape, not prose: it carries the required top-level keys.
    for key in ("schemaVersion", "paperId", "runId", "revision", "templates", "experiments", "outcomes", "evidence", "coverage", "flags", "provenance"):
        assert f'"{key}"' in text, f"package-skeleton.md lost required key {key!r}"


def test_contract_lesson_records_the_measured_numbers():
    text = _read(CONTRACT_LESSON)
    assert "B00-chemu-dev" in text, "the lesson must cite the run that produced it"
    assert "6 of 8" in text or "6/8" in text, "the measured failure proportion must stay explicit"
    assert "HTTP 429" in text


def test_label_lesson_states_the_bare_label_rule():
    text = _read(LABEL_LESSON)
    assert "Example 194" in text and "`194`" in text.replace('"', "`")
    assert "entryLabel" in text


def test_skill_version_advanced_with_the_revision():
    """The version means 'instructions changed'; V0.1.1 added three documents, V0.1.5 added the
    corpus/reconstruction toolset and two measured-error gates, V0.1.6 converged the skill to five
    principles plus the deterministic document index, so it must be 0.1.6."""
    assert _read(VERSION).strip() == "0.1.6"


def test_harness_contract_skeleton_matches_the_skill_skeleton():
    """The prompt skeleton and the Skill skeleton must state the same traps, or arms diverge."""
    from benchmark.runners import CONTRACT_SKELETON

    for token in ("evidenceId", "operator", "main_text", "sourceId"):
        assert token in CONTRACT_SKELETON, f"CONTRACT_SKELETON no longer states {token!r}"
    assert "coverage" in CONTRACT_SKELETON
