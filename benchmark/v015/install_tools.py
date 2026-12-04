"""Install the V0.1.5 tool + skill bundle into the plugin working tree.

Run only after all V0.1.4-toolset baseline runs are finished: every running DSH task loads the
plugin from this working tree, so patching mid-run would mix toolset fingerprints.

The installer is intentionally strict: every string replacement must match exactly once, so a
drifted SKILL.md fails loudly instead of silently losing an instruction.

Usage::

    python -X utf8 -m benchmark.v015.install_tools
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

from benchmark.v015.common import REPO, sha256_file, utc_now, write_json

STAGING = REPO / "benchmark" / "v015" / "tool_staging"
SCRIPTS = REPO / "skills" / "chemdata" / "scripts"
SKILL = REPO / "skills" / "chemdata"

NEW_SCRIPTS = ("registry.py", "name2structure.py", "reconstruct.py", "evidence.py")

RECONSTRUCT_COMMANDS = "['assemble', 'assemble-batch', 'check', 'derive', 'stats']"
REGISTRY_COMMANDS = "['add-compound', 'lookup', 'add-reaction', 'conflicts', 'stats', 'export']"
NAME_COMMANDS = "['resolve', 'batch', 'compare']"
EVIDENCE_COMMANDS = "['verify', 'record', 'list', 'audit']"


def _replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise SystemExit(f"install aborted: {label}: expected exactly 1 match, found {count}")
    return text.replace(old, new)


def install_scripts(record: dict) -> None:
    for name in NEW_SCRIPTS:
        source = STAGING / "scripts" / name
        if not source.is_file():
            raise SystemExit(f"missing staged script: {source}")
        target = SCRIPTS / name
        shutil.copy2(source, target)
        record["installedScripts"].append(
            {"path": target.relative_to(REPO).as_posix(), "sha256": sha256_file(target),
             "bytes": target.stat().st_size}
        )
    print(f"installed {len(NEW_SCRIPTS)} scripts")


def install_tools_js(record: dict) -> None:
    path = REPO / "src" / "tools.js"
    text = path.read_text(encoding="utf-8")
    anchor = "const RGROUP_COMMANDS = ['expand', 'reverse-assemble', 'reverse-rgroup', 'detect-dummies']"
    text = _replace_once(
        text,
        anchor,
        anchor
        + f"\nconst RECONSTRUCT_COMMANDS = {RECONSTRUCT_COMMANDS}"
        + f"\nconst REGISTRY_COMMANDS = {REGISTRY_COMMANDS}"
        + f"\nconst NAME_COMMANDS = {NAME_COMMANDS}"
        + f"\nconst EVIDENCE_COMMANDS = {EVIDENCE_COMMANDS}",
        "command enums",
    )
    snippet = (STAGING / "tools_js_snippet.js").read_text(encoding="utf-8")
    text = _replace_once(text, "  return tools\n}\n", snippet + "  return tools\n}\n", "tools.push block")
    path.write_text(text, encoding="utf-8")
    record["toolFiles"].append({"path": "src/tools.js", "sha256": sha256_file(path)})
    print("patched src/tools.js with 4 tool registrations")


def install_skill(record: dict) -> None:
    lesson = STAGING / "skill" / "lessons" / "corpus-extraction.md"
    shutil.copy2(lesson, SKILL / "lessons" / "corpus-extraction.md")
    record["skillFiles"].append(
        {"path": "skills/chemdata/lessons/corpus-extraction.md", "sha256": sha256_file(SKILL / "lessons" / "corpus-extraction.md")}
    )

    assembly = (STAGING / "skill" / "rgroup-assembly-section.md").read_text(encoding="utf-8").rstrip() + "\n"
    rgroup_path = SKILL / "references" / "rgroup-reconstruction.md"
    rgroup_text = rgroup_path.read_text(encoding="utf-8").rstrip() + "\n\n" + assembly
    rgroup_path.write_text(rgroup_text, encoding="utf-8")
    record["skillFiles"].append({"path": "skills/chemdata/references/rgroup-reconstruction.md", "sha256": sha256_file(rgroup_path)})

    evidence_path = SKILL / "references" / "evidence-grounding.md"
    evidence_text = evidence_path.read_text(encoding="utf-8").rstrip() + "\n"
    evidence_text += (
        "\n## Mechanical quote verification (V0.1.5)\n\n"
        "For a document/corpus task, verify each page+quote pair with "
        "`evidence.py verify --pdf <paper.pdf> --page N --quote \"...\"` before emitting. "
        "`supported: false` means the quote is not on that page: replace it with the real sentence, "
        "or drop the reaction. A `partial` match (ratio >= 0.85) still needs a human-visible flag; "
        "never store a paraphrased quote as verbatim evidence.\n"
    )
    evidence_path.write_text(evidence_text, encoding="utf-8")
    record["skillFiles"].append({"path": "skills/chemdata/references/evidence-grounding.md", "sha256": sha256_file(evidence_path)})

    skill_path = SKILL / "SKILL.md"
    text = skill_path.read_text(encoding="utf-8")
    before_lines = len(text.splitlines())
    text = _replace_once(text, "version: 0.1.1", "version: 0.1.2", "frontmatter version")
    text = _replace_once(
        text,
        "   cannot be read without inventing atoms, stop and flag it.\n",
        "   cannot be read without inventing atoms, stop and flag it. When a compound is named but not\n"
        "   drawn, resolve the name with `name2structure.py` and keep the drawing when the two disagree.\n",
        "step 4 name cross-check",
    )
    text = _replace_once(
        text,
        "   acyclic single bonds and will return nothing for the [3+2] case. See `references/rgroup-reconstruction.md`.\n",
        "   acyclic single bonds and will return nothing for the [3+2] case. For a scope figure with many\n"
        "   enumerated examples, assemble every concrete structure in one `reconstruct.py assemble-batch`\n"
        "   call and use the tool output verbatim. See `references/rgroup-reconstruction.md`.\n",
        "step 7 batch assembly",
    )
    text = _replace_once(
        text,
        "   built per `references/evidence-grounding.md`. Apply the hard stops below.\n",
        "   built per `references/evidence-grounding.md`. For a corpus task, run `evidence.py verify` on each\n"
        "   cited page/quote before emitting; an unverifiable quote must be fixed or the reaction dropped.\n",
        "step 9 evidence verification",
    )
    text = _replace_once(
        text,
        "| Shared scaffold, R-group peel/fill, template assembly | `references/rgroup-reconstruction.md` |\n",
        "| Shared scaffold, R-group peel/fill, template assembly | `references/rgroup-reconstruction.md` |\n"
        "| Whole-paper corpus, dense scope figure, cross-page compound identity | `lessons/corpus-extraction.md` |\n",
        "reference table row",
    )
    text = _replace_once(
        text,
        "The six deterministic tools live in `scripts/` under this skill's base directory, and",
        "The ten deterministic tools live in `scripts/` under this skill's base directory, and",
        "tool count",
    )
    text = _replace_once(
        text,
        "- `rgroup.py` — `expand`, `reverse-rgroup`, `detect-dummies`, `reverse-assemble` (acyclic bonds only).\n",
        "- `rgroup.py` — `expand`, `reverse-rgroup`, `detect-dummies`, `reverse-assemble` (acyclic bonds only).\n"
        "- `reconstruct.py` — `assemble`, `assemble-batch`, `check`, `derive`, `stats`: template→concrete\n"
        "  assembly with explicit `\"H\"` positions and batch mode for scope figures.\n"
        "- `registry.py` — `add-compound`, `lookup`, `add-reaction`, `conflicts`, `stats`, `export`: the\n"
        "  per-paper compound registry (one structure per printed label, conflicts recorded).\n"
        "- `name2structure.py` — `resolve`, `batch`, `compare`: OPSIN name→structure plus a SMILES\n"
        "  cross-check; without Java it fails `provider_not_configured`.\n"
        "- `evidence.py` — `verify`, `record`, `list`, `audit`: page-text quote verification and an\n"
        "  evidence coverage audit.\n",
        "tool bullets",
    )
    text = _replace_once(
        text,
        "| Shared scaffold mis-assigned | one template with wrong substituent positions | peel with `reverse-rgroup`, check the substituted atom index | `lessons/stereochemistry.md` |\n",
        "| Shared scaffold mis-assigned | one template with wrong substituent positions | peel with `reverse-rgroup`, check the substituted atom index | `lessons/stereochemistry.md` |\n"
        "| Hand-written assembled structures drift | final SMILES differs from `reconstruct.py check` output | re-run `assemble-batch`, use the tool output | `lessons/corpus-extraction.md` |\n"
        "| Paraphrased/fabricated evidence quote | `evidence.py verify` returns `supported:false` | replace with the real sentence or drop the reaction | `lessons/corpus-extraction.md` |\n",
        "failure mode rows",
    )
    skill_path.write_text(text, encoding="utf-8")
    after_lines = len(text.splitlines())
    if after_lines > 200:
        raise SystemExit(f"install aborted: SKILL.md grew to {after_lines} lines (budget 200)")
    record["skillFiles"].append({"path": "skills/chemdata/SKILL.md", "sha256": sha256_file(skill_path)})
    print(f"patched SKILL.md ({before_lines} -> {after_lines} lines) and 3 references/lessons")


def bump_versions(record: dict) -> None:
    version_path = SKILL / "VERSION"
    version_path.write_text("0.1.2\n", encoding="utf-8")
    record["versionFiles"].append({"path": "skills/chemdata/VERSION", "value": "0.1.2"})

    client = REPO / "client" / "client.js"
    text = client.read_text(encoding="utf-8")
    text = _replace_once(text, '"skillVersion": "0.1.1"', '"skillVersion": "0.1.2"', "client skillVersion")
    client.write_text(text, encoding="utf-8")
    record["versionFiles"].append({"path": "client/client.js", "sha256": sha256_file(client)})

    tests = REPO / "tests" / "skill" / "test_skill_bundle.py"
    text = tests.read_text(encoding="utf-8")
    text = _replace_once(
        text,
        '    # V0.1.3 shipped skill 0.1.1 (new references + tool subcommands) while the contract stayed 0.1.0.\n    assert version == "0.1.1"',
        '    # V0.1.3 shipped skill 0.1.1; V0.1.5 ships 0.1.2 (corpus tools + lessons) while the\n'
        '    # frozen ReviewPackage contract stays 0.1.0.\n    assert version == "0.1.2"',
        "skill test version",
    )
    tests.write_text(text, encoding="utf-8")
    record["versionFiles"].append({"path": "tests/skill/test_skill_bundle.py", "sha256": sha256_file(tests)})
    print("bumped skill version to 0.1.2 (VERSION, SKILL.md, client mock, test)")


def main() -> int:
    record = {
        "schema": "chemex.v015.tool-install/1",
        "installedAt": utc_now(),
        "installedScripts": [],
        "toolFiles": [],
        "skillFiles": [],
        "versionFiles": [],
    }
    install_scripts(record)
    install_tools_js(record)
    install_skill(record)
    bump_versions(record)
    out = REPO / "benchmark" / "reports" / "v015" / "TOOL_INSTALL.json"
    write_json(out, record)
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
