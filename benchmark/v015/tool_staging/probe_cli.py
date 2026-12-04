"""Lead-side CLI probe for the staged V0.1.5 tools (calls them exactly like the plugin will)."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE / "scripts"
PDF = HERE.parents[2] / "_data" / "v015" / "chemeagle" / "extracted" / "PDF_groundtruth" / "acs.joc.2c00176.pdf"


def run(*args: str) -> int:
    command = [sys.executable, "-X", "utf8", str(SCRIPTS / args[0]), *args[1:]]
    result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", cwd=str(SCRIPTS))
    payload = result.stdout.strip() or result.stderr.strip()
    print(f"$ {' '.join(args[:2])} -> rc={result.returncode}")
    print(payload[:600])
    print()
    return result.returncode


def main() -> int:
    template = json.dumps(
        {
            "reactants": ["*C(=O)NN=CC(F)(F)F", "N#CN"],
            "products": ["*C(=O)N1NC(C(F)(F)F)N=C1N"],
        }
    )
    cases = json.dumps(
        [
            {
                "id": "a",
                "template": json.loads(template),
                "substituents": {"1": "[*]c1ccccc1"},
            },
            {
                "id": "b",
                "template": json.loads(template),
                "substituents": {"1": "[*]Cc1ccccc1"},
            },
        ]
    )
    failures = 0
    failures += bool(run("reconstruct.py", "assemble", "--template", template,
                         "--substituents", '{"1":"[*]c1ccccc1"}'))
    failures += bool(run("reconstruct.py", "assemble-batch", "--cases", cases))
    failures += bool(run("reconstruct.py", "stats", "--template", template))
    failures += bool(run("name2structure.py", "resolve", "--name", "4-methoxybenzaldehyde"))
    failures += bool(run("name2structure.py", "compare", "--name", "benzoic acid", "--smiles", "O=C(O)c1ccccc1"))
    failures += bool(run("name2structure.py", "compare", "--name", "benzoic acid", "--smiles", "O=C(O)c1ccc(C)cc1"))
    failures += bool(run("evidence.py", "verify", "--pdf", str(PDF), "--page", "1", "--quote", "Supporting Information"))
    failures += bool(run("evidence.py", "verify", "--pdf", str(PDF), "--page", "1", "--quote", "this sentence is not in the paper at all"))
    print(f"probe failures: {failures}")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
