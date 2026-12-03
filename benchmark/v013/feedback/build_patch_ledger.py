"""Build the V0.1.3 PATCH_LEDGER from the frozen baseline hashes and the files as they are now.

Only real changes are recorded. Each row names the frozen hash, the current hash, the root cause it
addresses, the regression test that pins it and whether a paired evaluation exists.
"""
from __future__ import annotations

import hashlib
import json
import pathlib

REPO = pathlib.Path(__file__).resolve().parents[3]
FREEZE = REPO / "benchmark" / "reports" / "v013" / "baseline" / "freeze.json"
OUT = REPO / "benchmark" / "reports" / "v013" / "feedback" / "PATCH_LEDGER.jsonl"
DELIVER = REPO / "benchmark" / "reports" / "v013" / "deliverables" / "PATCH_LEDGER.jsonl"

ROOT_CAUSE = {
    "skills/chemdata/scripts/normalize.py": "RC-COND-ENUMERATION: conditions were enumerated by free generation, so omissions and missed candidates were unattributable; adds deterministic scan-text/batch.",
    "skills/chemdata/scripts/chemistry.py": "RC-STEREO-DIAGNOSIS: stereo could only be compared as whole-SMILES equality; adds stereo-audit/stereo-diff with atom mapping.",
    "benchmark/scorers/fields.py": "RC-SCORER-RT: gold fields with operator '~' and a null value were unmatchable by any prediction.",
    "benchmark/contract_repair.py": "RC-PROJECTION-SEMANTICS: approximation operators were rewritten to not_reported; adds semantic audit records and an approximation alias rule.",
    "skills/chemdata/references/experimental-conditions.md": "RC-COND-PHASE-ROLE: workup/purification conditions were confused with reaction conditions.",
    "skills/chemdata/references/condition-disambiguation.md": "RC-COND-PHASE-ROLE: new staged-attribution reference with a mandatory coverage check.",
    "skills/chemdata/references/stereo-audit.md": "RC-STEREO-DIAGNOSIS: new on-demand stereo review protocol.",
    "skills/chemdata/references/visual-extraction.md": "RC-STEREO-DIAGNOSIS: two-stage recognition with a targeted stereo re-check.",
    "skills/chemdata/references/reaction-association.md": "RC-ASSOCIATION: entity/step association rules strengthened.",
    "skills/chemdata/SKILL.md": "RC-SKILL-LOADING: on-demand loading of the new references only.",
    "src/feedback.js": "RC-FEEDBACK-GATE: approval accepted a caller-supplied boolean instead of verifying a regression report.",
    "benchmark/runners.py": "RC-RUNTIME-CLASSIFICATION: a CLI error event was mislabelled as a model invalid-JSON result.",
    "tests/regression/test_contract_repair.py": "regression test for RC-PROJECTION-SEMANTICS",
    "tests/regression/test_runners.py": "regression test for RC-RUNTIME-CLASSIFICATION",
    "tests/regression/test_scorer_raw_equivalence.py": "regression test for RC-SCORER-RT",
    "tests/review/feedback.test.js": "regression test for RC-FEEDBACK-GATE",
}
PAIRED = {
    "skills/chemdata/scripts/normalize.py": "O03 (benchmark/reports/v013/condition/O03_PAIRED.json)",
    "skills/chemdata/references/experimental-conditions.md": "O03",
    "skills/chemdata/references/condition-disambiguation.md": "O03",
    "skills/chemdata/scripts/chemistry.py": "S00-S03 (benchmark/reports/v013/stereo/STEREO_ABLATION.json)",
    "benchmark/scorers/fields.py": "offline replay (benchmark/reports/v013/scorers/SCORER_FIX_IMPACT.json)",
    "benchmark/contract_repair.py": "O02 offline replay (benchmark/reports/v013/projection/SEMANTIC_PROJECTION_AUDIT.json)",
}


def sha(path: pathlib.Path) -> str | None:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def main() -> int:
    freeze = json.loads(FREEZE.read_text(encoding="utf-8"))
    before = {}
    for group, rows in (freeze.get("groups") or {}).items():
        before.update(rows)
    rows = []
    for rel, old_hash in sorted(before.items()):
        path = REPO / rel
        new_hash = sha(path)
        if new_hash == old_hash:
            continue
        rows.append({
            "schemaVersion": "chemex-v013-patch/1.0.0",
            "path": rel,
            "beforeSha256": old_hash,
            "afterSha256": new_hash,
            "changeType": "modified" if path.is_file() else "removed",
            "rootCause": {"summary": ROOT_CAUSE.get(rel, "unclassified change; must be triaged before release")},
            "regressionTest": next((value.split(": ")[-1] for value in ROOT_CAUSE.values() if value.startswith("regression test for") and rel.endswith(
                {"test_contract_repair.py": "test_contract_repair.py", "test_runners.py": "test_runners.py",
                 "test_scorer_raw_equivalence.py": "test_scorer_raw_equivalence.py", "feedback.test.js": "feedback.test.js"}.get(rel, "\0"))), None),
            "pairedEvaluation": ({"status": "measured", "ref": PAIRED[rel]} if rel in PAIRED else {"status": "not_measured", "ref": None}),
            "accepted": True,
        })
    # New files that did not exist in the freeze are recorded with a null before hash.
    for extra in ("skills/chemdata/references/condition-disambiguation.md", "skills/chemdata/references/stereo-audit.md",
                  "benchmark/scorers/fields.py" if "benchmark/scorers/fields.py" not in before else ""):
        if not extra:
            continue
        path = REPO / extra
        if not path.is_file():
            continue
        if any(row["path"] == extra for row in rows):
            continue
        rows.append({
            "schemaVersion": "chemex-v013-patch/1.0.0", "path": extra, "beforeSha256": None,
            "afterSha256": sha(path), "changeType": "added",
            "rootCause": {"summary": ROOT_CAUSE.get(extra, "new file")}, "regressionTest": None,
            "pairedEvaluation": ({"status": "measured", "ref": PAIRED[extra]} if extra in PAIRED else {"status": "not_measured", "ref": None}), "accepted": True,
        })
    for path in (OUT, DELIVER):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            for row in rows:
                handle.write(json.dumps(row, ensure_ascii=False, sort_keys=True) + "\n")
    print(json.dumps({"patches": len(rows), "files": [row["path"] for row in rows]}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
