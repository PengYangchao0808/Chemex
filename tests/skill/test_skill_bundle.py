"""Contract tests for the bundled `chemdata` skill (V0.1.0).

Run with the documented interpreter, from the repository root or anywhere:

    <python> -m pytest tests/skill/test_skill_bundle.py -q

The tests check the skill *bundle* rather than the chemistry: skill-format frontmatter, link
integrity, documented size budgets, the byte-identical contract copy, the demo ReviewPackage, and a
few anti-fabrication guarantees (no placeholders, no copied upstream identifiers, attribution-only
mentions of the unlicensed upstream). They deliberately do not test scripts/ behaviour; that belongs
to the script tests.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from pathlib import Path

import jsonschema
import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = REPO_ROOT / "skills" / "chemdata"
SKILL_MD = SKILL_DIR / "SKILL.md"
REFERENCES_DIR = SKILL_DIR / "references"
LESSONS_DIR = SKILL_DIR / "lessons"
SCHEMA_COPY = SKILL_DIR / "schemas" / "review-package.schema.json"
CONTRACT_SCHEMA = REPO_ROOT / "contracts" / "review-package.schema.json"
SCRIPTS_DIR = SKILL_DIR / "scripts"
SCRIPTS_README = SCRIPTS_DIR / "README.md"
VERSION_FILE = SKILL_DIR / "VERSION"
DEMO_PACKAGE = (
    REPO_ROOT / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"
)

TOOL_MODULES = ("chemistry", "document", "normalize", "ocsr", "render", "rgroup")
# V0.1.3 added the on-demand reference table rows and the tool-policy detail; V0.1.6 rewrote the
# skill around five principles (Discover/Retrieve/Resolve/Reconstruct/Verify) and the deterministic
# document index.  The always-loaded character budget (20000) is the hard cap that matters; the line
# budget is tightened from 200 to the V0.1.6 convergence target of 150 lines.
SKILL_MAX_LINES = 150
REFERENCE_LINES = (60, 140)
# V0.1.5 adds a measured-error lesson (corpus-extraction.md, ~110 lines) and appends an answer gate
# to visual-extraction.md; the per-file budget keeps guarding against unbounded growth while
# allowing the documented V0.1.5 additions (deviation recorded in the V0.1.5 audit).
LESSON_LINES = (40, 120)

# Identifiers that belong to the unlicensed upstream's private tooling. They must not appear as if
# they were this project's interface; ChemData's own CLIs use hyphenated subcommands of the six
# scripts. This is a spot-check, not a copy-detection system: the upstream text is not available here,
# so originality is additionally enforced by the attribution test below.
UPSTREAM_IDENTIFIER_DENYLIST = (
    "reverse_rgroup",
    "fill_rgroup",
    "reverse_assemble_reactants",
    "ocsr_detect",
    "render_reactions",
    "verify_smiles",
    "assemble_and_validate",
    "chem_mcp",
)

PLACEHOLDER_PATTERNS = (
    r"\bTODO\b",
    r"\bTBD\b",
    r"\bFIXME\b",
    r"\bXXX\b",
    r"\blorem ipsum\b",
    r"\bplaceholder\b",
    r"\bto be written\b",
    r"\bcoming soon\b",
)


def _read(path: Path) -> str:
    assert path.is_file(), f"missing required file: {path}"
    return path.read_text(encoding="utf-8")


def _skill_text() -> str:
    return _read(SKILL_MD)


def _frontmatter_and_body() -> tuple[dict, str]:
    text = _skill_text()
    match = re.match(r"^---\r?\n(.*?)\r?\n---\r?\n", text, re.DOTALL)
    assert match, "SKILL.md must start with YAML frontmatter delimited by --- lines"
    data = yaml.safe_load(match.group(1))
    assert isinstance(data, dict), "frontmatter must be a YAML mapping"
    return data, text[match.end() :]


def _markdown_files() -> list[Path]:
    files = [SKILL_MD]
    files += sorted(REFERENCES_DIR.glob("*.md"))
    files += sorted(LESSONS_DIR.glob("*.md"))
    return files


def _strip_code_fences(text: str) -> str:
    return re.sub(r"```.*?```", "", text, flags=re.DOTALL)


# ---------------------------------------------------------------------------
# Skill format
# ---------------------------------------------------------------------------
def test_frontmatter_parses_and_has_required_keys() -> None:
    data, body = _frontmatter_and_body()
    assert data["name"] == "chemdata", "skill name must be 'chemdata'"
    description = data.get("description")
    assert isinstance(description, str) and len(description) >= 200, (
        "description must state triggering conditions (and negative triggers) in prose"
    )
    assert "Do NOT use" in description, "description must carry explicit negative triggers"
    assert isinstance(data.get("version"), str) and data["version"], "frontmatter needs a version"
    assert body.strip(), "SKILL.md must carry an instruction body"


def test_frontmatter_version_matches_version_file() -> None:
    data, _ = _frontmatter_and_body()
    version = _read(VERSION_FILE).strip()
    # The skill bundle version is independent of the frozen ReviewPackage contract version (0.1.0):
    # V0.1.3 shipped skill 0.1.1; V0.1.5 shipped 0.1.3 (corpus tools + lessons); V0.1.6 ships 0.1.6
    # (skill convergence + deterministic cache) while the frozen ReviewPackage contract stays 0.1.0.
    assert version == "0.1.6"
    assert data["version"] == version, "frontmatter version and VERSION must agree"


def test_frontmatter_avoids_deprecated_invocation_keys() -> None:
    # The filesystem skill provider drops a whole skill when a legacy camelCase invocation key is
    # present; keeping this test prevents a silently invisible skill.
    data, _ = _frontmatter_and_body()
    for legacy in ("disableModelInvocation", "modelInvocable", "userInvocable"):
        assert legacy not in data, f"deprecated frontmatter key {legacy!r} would drop the skill"


# ---------------------------------------------------------------------------
# Size budgets
# ---------------------------------------------------------------------------
def test_skill_md_stays_small() -> None:
    lines = len(_skill_text().splitlines())
    assert lines <= SKILL_MAX_LINES, f"SKILL.md is {lines} lines; budget is {SKILL_MAX_LINES}"
    assert len(_skill_text()) <= 20000, "SKILL.md is always-loaded; keep it under 20k characters"


def test_reference_and_lesson_sizes() -> None:
    refs = sorted(REFERENCES_DIR.glob("*.md"))
    lessons = sorted(LESSONS_DIR.glob("*.md"))
    assert len(refs) >= 7, "the skill must ship at least the seven documented references"
    assert len(lessons) >= 3, "the skill must ship at least the three documented lessons"
    for path in refs:
        count = len(_read(path).splitlines())
        low, high = REFERENCE_LINES
        assert low <= count <= high, f"{path.name} is {count} lines; budget is {low}-{high}"
    for path in lessons:
        count = len(_read(path).splitlines())
        low, high = LESSON_LINES
        assert low <= count <= high, f"{path.name} is {count} lines; budget is {low}-{high}"


# ---------------------------------------------------------------------------
# Progressive disclosure and links
# ---------------------------------------------------------------------------
def test_every_reference_states_its_load_condition() -> None:
    for path in sorted(REFERENCES_DIR.glob("*.md")):
        head = "\n".join(_read(path).splitlines()[:8])
        assert "**Load when**" in head, f"{path.name} must open with a 'Load when' statement"
        assert "**Load when not**" in head, f"{path.name} must state when NOT to load it"


def test_links_resolve() -> None:
    # Prefixed resource paths (references/..., lessons/..., schemas/..., scripts/...) and bare
    # sibling `.md` names are the two link forms the skill uses. External URLs and repo-level docs
    # (docs/...) are not skill resources and are out of scope here.
    link_re = re.compile(
        r"(?:\[[^\]]*\]\(([^)\s]+)\)"
        r"|`((?:references|lessons|schemas|scripts)/[^`]+)`"
        r"|`([A-Za-z0-9][A-Za-z0-9_.-]*\.md)`"
        r"|`(SKILL\.md)`)"
    )
    checked = 0
    for path in _markdown_files():
        base = path.parent
        for match in link_re.finditer(_read(path)):
            target = next((group for group in match.groups() if group), "")
            if not target or target.startswith(("http://", "https://", "#", "mailto:", "docs/")):
                continue
            candidates = [base / target, SKILL_DIR / target, REFERENCES_DIR / target,
                          LESSONS_DIR / target]
            assert any(candidate.resolve().is_file() for candidate in candidates), (
                f"{path.name} links to missing skill resource {target!r}"
            )
            checked += 1
    assert checked >= 20, "expected the skill to cross-link its references and lessons"


def test_every_shipped_reference_and_lesson_is_referenced() -> None:
    text = _read(SKILL_MD)
    for path in sorted(list(REFERENCES_DIR.glob("*.md")) + list(LESSONS_DIR.glob("*.md"))):
        relative = path.relative_to(SKILL_DIR).as_posix()
        assert relative in text, f"SKILL.md never points at {relative}; it would never be loaded"


# ---------------------------------------------------------------------------
# Frozen contract copy
# ---------------------------------------------------------------------------
def test_schema_copy_is_byte_identical() -> None:
    assert SCHEMA_COPY.is_file(), "skills/chemdata/schemas/review-package.schema.json is missing"
    copy_bytes = SCHEMA_COPY.read_bytes()
    contract_bytes = CONTRACT_SCHEMA.read_bytes()
    assert hashlib.sha256(copy_bytes).hexdigest() == hashlib.sha256(contract_bytes).hexdigest()
    assert copy_bytes == contract_bytes, "the skill's schema copy must stay byte-identical"


def test_schema_copy_is_valid_json_with_frozen_id() -> None:
    schema = json.loads(SCHEMA_COPY.read_text(encoding="utf-8"))
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert schema["$id"] == "chemdata://schemas/review-package/0.1.0"
    jsonschema.Draft202012Validator.check_schema(schema)


def test_demo_package_validates() -> None:
    # Validate against both the frozen contract and the skill-side copy of it: the demo package the
    # skill ships must be a ReviewPackage/0.1.0 and must be the published six-entry subset.
    skill_schema = json.loads(SCHEMA_COPY.read_text(encoding="utf-8"))
    contract_schema = json.loads(CONTRACT_SCHEMA.read_text(encoding="utf-8"))
    package = json.loads(_read(DEMO_PACKAGE))
    jsonschema.Draft202012Validator(skill_schema).validate(package)
    jsonschema.Draft202012Validator(contract_schema).validate(package)
    assert package["schemaVersion"] == "0.1.0"
    assert package["paperId"] == "p05"
    assert (len(package["experiments"]), len(package["outcomes"]), len(package["evidence"])) == (
        6,
        6,
        6,
    )
    assert [experiment["entryLabel"] for experiment in package["experiments"]] == [
        str(number) for number in range(10, 16)
    ]
    evidence_ids = {record["evidenceId"] for record in package["evidence"]}
    assert evidence_ids == {f"ev_row{row}" for row in range(13, 19)}
    for experiment in package["experiments"]:
        assert set(experiment["evidenceRefs"]) <= evidence_ids
        assert experiment["status"] == "imported"
    for outcome in package["outcomes"]:
        assert set(outcome["evidenceRefs"]) <= evidence_ids
        assert outcome["status"] == "machine"
    # The public demo carries seed-row (workbook) anchors only: it never invents page-level evidence.
    for record in package["evidence"]:
        assert record["anchor"]["sheet"] == "Sheet1"
        assert record["anchor"].get("page") is None
    # The published demo package is a frozen V0.1.3 artefact: its provenance records the skill
    # version that produced it (0.1.3) and the package is outside this test's write scope, so the
    # check pins the recorded historical provenance instead of tracking the current VERSION file.
    # New packages must record the current VERSION (see test_frontmatter_version_matches_version_file).
    assert package["provenance"]["skillVersion"] == "0.1.3"


# ---------------------------------------------------------------------------
# Tool documentation consistency
# ---------------------------------------------------------------------------
def _module_subcommands(tool: str) -> set[str]:
    source = _read(SCRIPTS_DIR / f"{tool}.py")
    tree = ast.parse(source)
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(target, ast.Name) and target.id == "SUBCOMMANDS" for target in node.targets
        ):
            value = ast.literal_eval(node.value)
            return set(value)
    pytest.fail(f"scripts/{tool}.py has no SUBCOMMANDS tuple")


def test_documented_tools_exist_in_scripts() -> None:
    mentioned = set(re.findall(r"\b([a-z]+)\.py\b", _skill_text()))
    assert set(TOOL_MODULES) <= mentioned, "SKILL.md must document all six deterministic tools"
    for tool in mentioned:
        assert (SCRIPTS_DIR / f"{tool}.py").is_file(), f"SKILL.md names {tool}.py, which does not exist"


def test_documented_tool_names_exist_in_scripts_readme() -> None:
    assert SCRIPTS_README.is_file(), (
        "skills/chemdata/scripts/README.md is the CLI contract and must exist before this test can pass"
    )
    readme = _read(SCRIPTS_README)
    for tool in TOOL_MODULES:
        assert tool in readme, f"scripts/README.md does not document the {tool} tool"


def test_documented_subcommands_exist_in_scripts() -> None:
    bullet_re = re.compile(r"^- `([a-z]+)\.py` — (.+)$")
    documented = 0
    for line in _skill_text().splitlines():
        match = bullet_re.match(line.strip())
        if not match:
            continue
        tool, rest = match.group(1), match.group(2)
        available = _module_subcommands(tool)
        for token in re.findall(r"`([^`]+)`", rest):
            if token.startswith("-") or token.startswith("("):
                continue  # CLI flags such as --dry-run are not subcommands
            if token in available:
                documented += 1
                continue
            pytest.fail(f"SKILL.md lists subcommand {token!r} that {tool}.py does not provide")
    assert documented >= 20, "expected the tool-policy table to name the real subcommands"


def test_tool_usage_is_mandated() -> None:
    text = _skill_text()
    for required in ("normalize.py", "chemistry.py validate", "render.py", "rgroup.py"):
        assert required in text, f"SKILL.md must require {required}"
    assert "never" in text.lower()
    assert "schema-valid" in text, "output discipline must mention schema validity"


# ---------------------------------------------------------------------------
# Anti-fabrication / originality guards
# ---------------------------------------------------------------------------
def test_no_placeholder_text() -> None:
    for path in _markdown_files():
        text = _read(path)
        for pattern in PLACEHOLDER_PATTERNS:
            assert not re.search(pattern, text, flags=re.IGNORECASE), (
                f"{path.name} contains placeholder text matching {pattern!r}"
            )


def test_no_upstream_private_identifiers() -> None:
    for path in _markdown_files():
        text = _read(path)
        for identifier in UPSTREAM_IDENTIFIER_DENYLIST:
            assert identifier not in text, (
                f"{path.name} uses upstream-private identifier {identifier!r}; "
                "ChemData must expose its own tool interface"
            )


def test_upstream_mentions_are_attribution_only() -> None:
    # The upstream RxnMiner has no license: only the idea may be re-described in original words. Every
    # mention must therefore sit in an attribution statement, never in a quoted workflow or prompt.
    for path in _markdown_files():
        for number, line in enumerate(_read(path).splitlines(), start=1):
            if "RxnMiner" not in line:
                continue
            lowered = line.lower()
            assert ("described by rxnminer" in lowered) or ("license" in lowered), (
                f"{path.name}:{number} mentions RxnMiner outside an attribution statement: {line!r}"
            )


def test_no_copied_implementation_blocks() -> None:
    # Instruction files are prose plus CLI invocations. A copied function, import, or prompt would show
    # up as a code block containing implementation syntax.
    for path in _markdown_files():
        for block in re.findall(r"```(.*?)```", _read(path), flags=re.DOTALL):
            lowered = block.lower()
            for forbidden in ("def ", "import ", "class ", "return "):
                assert forbidden not in lowered, (
                    f"{path.name} contains an implementation code block ({forbidden.strip()!r}); "
                    "the bundle must not embed upstream code"
                )


def test_hard_stops_cover_required_escalations() -> None:
    text = _skill_text()
    for code in ("EXTRACTION_UNREADABLE", "SOURCE_CONFLICT", "STEREO_UNRESOLVED", "SCOPE_AMBIGUOUS",
                 "SOURCE_MISSING", "STRUCTURE_UNDERDETERMINED"):
        assert code in text, f"SKILL.md must define the {code} hard stop"
    assert "needs_review" in text


def test_degraded_environment_instructions_exist() -> None:
    text = _skill_text()
    for required in ("no internet", "no OCR", "provider_not_configured"):
        assert required in text, f"SKILL.md must document graceful degradation: missing {required!r}"


def test_evidence_rules_deny_invented_pages() -> None:
    text = _skill_text()
    assert "SEED_ROW_ANCHOR" in text
    assert "never invent a page" in text.lower()
    assert "not_reported" in text
