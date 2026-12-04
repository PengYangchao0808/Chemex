"""Apply the single recursive optimisation round (V0.1.5, round 1) to the skill bundle.

Attribution that triggered this round (from ``ERROR_ANALYSIS_DEV.json`` and the paired dev scores):

1. figure dev: optimised soft F1 0.526 vs baseline 0.639; the losses are structural (look-alike
   misread substituents) and missing reactions, not tool failures;
2. document dev: recall on acs.joc.2c00176 dropped 0.307 -> 0.080 because the fast run omitted a
   consumed reactant (cyanamide) from the reactant list and left it only in the condition text;
3. no tool crash or invalid assembly caused these losses, so the fix is a *skill* gate, not a tool
   change.

The script appends two explicitly-labelled sections (corpus completeness gate, dense-figure answer
gate), bumps the skill to 0.1.3 and records the change so the retest can be compared by fingerprint.

Usage::

    python -X utf8 -m benchmark.v015.apply_fix1
"""
from __future__ import annotations

import json
from pathlib import Path

from benchmark.v015.common import REPO, append_jsonl, sha256_file, utc_now, write_json

STAGING = REPO / "benchmark" / "v015" / "tool_staging" / "skill"
SKILL = REPO / "skills" / "chemdata"
REPORTS = REPO / "benchmark" / "reports" / "v015"
SNAPSHOT = REPO / "benchmark" / "v015" / "release_snapshot"

CORPUS_MARKER = "## Completeness and accuracy gate (V0.1.5 recursion 1, from measured dev errors)"
VISUAL_MARKER = "## Answer gate for dense figures (V0.1.5 recursion 1)"


def _append_once(path: Path, marker: str, addition: str) -> bool:
    text = path.read_text(encoding="utf-8")
    if marker in text:
        return False
    path.write_text(text.rstrip() + "\n\n" + addition.rstrip() + "\n", encoding="utf-8")
    return True


def main() -> int:
    record = {
        "schema": "chemex.v015.fix-round/1",
        "round": 1,
        "appliedAt": utc_now(),
        "attribution": [
            "figure dev: structural misreads and missing reactions after the faster V0.1.5 workflow",
            "document dev: consumed reagent (cyanamide) left out of reactants, recall collapsed on one paper",
            "no tool failure or invalid assembly implicated",
        ],
        "changes": [],
    }
    corpus_path = SKILL / "lessons" / "corpus-extraction.md"
    visual_path = SKILL / "references" / "visual-extraction.md"
    corpus_added = _append_once(corpus_path, CORPUS_MARKER, (STAGING / "fix1-corpus-gate.md").read_text(encoding="utf-8"))
    visual_added = _append_once(visual_path, VISUAL_MARKER, (STAGING / "fix1-visual-gate.md").read_text(encoding="utf-8"))
    for path, added in ((corpus_path, corpus_added), (visual_path, visual_added)):
        record["changes"].append({"path": path.relative_to(REPO).as_posix(), "appended": added,
                                  "sha256": sha256_file(path)})

    # bump the skill version to 0.1.3 (frontmatter + VERSION + client mock + bundle test)
    version_path = SKILL / "VERSION"
    version_path.write_text("0.1.3\n", encoding="utf-8")
    skill_path = SKILL / "SKILL.md"
    skill_text = skill_path.read_text(encoding="utf-8")
    if "version: 0.1.2" not in skill_text:
        raise SystemExit("unexpected SKILL.md version; aborting fix round")
    skill_path.write_text(skill_text.replace("version: 0.1.2", "version: 0.1.3", 1), encoding="utf-8")
    client = REPO / "client" / "client.js"
    client_text = client.read_text(encoding="utf-8")
    client.write_text(client_text.replace('"skillVersion": "0.1.2"', '"skillVersion": "0.1.3"', 1), encoding="utf-8")
    tests = REPO / "tests" / "skill" / "test_skill_bundle.py"
    tests_text = tests.read_text(encoding="utf-8")
    if 'assert version == "0.1.2"' not in tests_text:
        raise SystemExit("unexpected skill test version; aborting fix round")
    tests.write_text(tests_text.replace('assert version == "0.1.2"', 'assert version == "0.1.3"', 1), encoding="utf-8")
    demo = REPO / "benchmark" / "fixtures" / "nitrone-3plus2" / "paper-p05.review-package.json"
    demo_text = demo.read_text(encoding="utf-8")
    demo.write_text(demo_text.replace('"skillVersion": "0.1.2"', '"skillVersion": "0.1.3"', 1), encoding="utf-8")
    record["version"] = {"skill": "0.1.3", "files": [version_path.relative_to(REPO).as_posix(),
                                                     skill_path.relative_to(REPO).as_posix(),
                                                     client.relative_to(REPO).as_posix(),
                                                     tests.relative_to(REPO).as_posix()]}

    for path in (corpus_path, visual_path, version_path, skill_path, client, tests):
        name = path.relative_to(REPO).as_posix().replace("/", "__")
        target = SNAPSHOT / name
        if target.parent != SNAPSHOT:
            continue
        target.write_bytes(path.read_bytes())

    ledger_rows = [
        {
            "round": 1,
            "step": "observe",
            "finding": "figure dev soft F1 0.526 (V0.1.5) vs 0.639 (V0.1.4 baseline), delta -0.113 [-0.312,+0.075]",
            "attribution": "structural misread of dense scope entries + missing reactions; fewer crops per figure (median tool calls 27 vs 33) and no accuracy gate",
            "source": "FIGURE_DEV.json, ERROR_ANALYSIS_DEV.json",
        },
        {
            "round": 1,
            "step": "observe",
            "finding": "document dev recall on acs.joc.2c00176 0.307 -> 0.080 at equal prediction count (37); cyanamide omitted from reactants and left as condition text",
            "attribution": "consumed-reagent omission during template-based assembly; not a tool bug (reconstruct output was valid but incomplete input)",
            "source": "DOCUMENT_DEV.json, ERROR_ANALYSIS_DEV.json",
        },
        {
            "round": 1,
            "step": "change",
            "action": "append 'Completeness and accuracy gate' to lessons/corpus-extraction.md and 'Answer gate for dense figures' to references/visual-extraction.md",
            "kind": "skill",
            "toolChange": False,
            "skillVersion": "0.1.3",
        },
        {
            "round": 1,
            "step": "retest",
            "action": "paired retest on the same dev tasks with skill 0.1.3 (figure dev + document dev)",
            "status": "pending",
        },
    ]
    for row in ledger_rows:
        append_jsonl(REPORTS / "OPTIMIZATION_LEDGER.jsonl", row)
    write_json(REPORTS / "FIX_ROUND1.json", record)
    print(f"fix round 1 applied: corpus={corpus_added} visual={visual_added} version=0.1.3")
    print(json.dumps(record["changes"], indent=1)[:600])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
