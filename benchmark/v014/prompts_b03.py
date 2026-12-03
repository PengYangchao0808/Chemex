"""Wave 3 (B03) prompt: autonomous helper-tool generation + reuse over two scope figures.

The B03 arm is explicitly asked to grow a reusable tool on figure A and to REUSE the same file on
figure B.  The paired baseline arm (``B03-baseline``) receives byte-identical inputs, imaging
instructions and output schema; only the tool-generation sentence differs, so the comparison keeps
the task, model and budget fixed.
"""
from __future__ import annotations

from benchmark.v014.prompts import COMMON_RULES as _BASE_RULES

COMMON_RULES = _BASE_RULES.replace("at most 20 tool calls", "at most 30 tool calls")

_BODY = """
You are solving a complex reaction-scope extraction problem over TWO figures from the same chemistry
domain. Both figures are in the current working directory: ./figure_a.png and ./figure_b.png.

Goal: extract each figure's Markush template and R-group definitions, then enumerate the concrete
products that the template + R-groups imply, and validate every structure with RDKit.

{TOOL_SENTENCE}

Return exactly ONE JSON object inside a ```json fenced block:
{
  "figures": {
    "A": {"templateId": "<label>",
          "reactants": [{"identifier": "1", "smiles": "<SMILES>"}],
          "products": [{"identifier": "2", "smiles": "<SMILES with [*:1] dummy atoms>"}],
          "rGroups": [{"label": "R1", "definitions": ["<SMILES or text>"]}],
          "expansions": [{"smiles": "<concrete SMILES>", "formula": "<formula>", "mass": <number>}],
          "conditions": ["<verbatim condition text>"]},
    "B": {"templateId": "<label>", "reactants": [], "products": [], "rGroups": [],
          "expansions": [], "conditions": []}
  },
  "tool": {"path": "tools/<name>.py", "purpose": "<one sentence>", "sha256": "<sha256>",
           "invocations": [{"figure": "A", "command": "<command line used>"},
                           {"figure": "B", "command": "<command line used>"}]},
  "validation": {"templatesValid": true, "expansionsValidRate": 0.0,
                 "dummyAtomsResolved": true, "notes": "<max 1 sentence>"},
  "notes": "<max 2 sentences>"
}

Hard rules:
- Every "expansions" entry must be produced BY THE TOOL, not hand-written: run the tool for figure A
  and again for figure B.
- Every expansion must have no dummy atoms left, be RDKit-parsable, and carry the formula computed
  by RDKit (not by hand).
- Never invent structures that are not in the figure. Keep variable positions as [*:1]-style dummy
  atoms in the template SMILES.
- Leave an rGroups definition empty list if the figure has no R-group table.

Rules:
- Work only inside the current working directory. Do not read, list or search any path outside it.
- Do not use the network or web search. Everything you need is in this directory.
- The final answer must be exactly ONE JSON object inside a ```json fenced block and nothing else.
- Use valid RDKit-parsable SMILES. Use [*:1], [*:2] dummy atoms for R-groups / variable positions.
- Never invent structures, numbers or labels that are not visible in the image. If something is
  unreadable, leave the field null and say so in "notes".
""".strip()

_TOOL_SENTENCE = (
    "You are explicitly allowed and encouraged to grow your own reusable tooling for this:\n"
    "- create an auxiliary tool under ./tools/ (Python is available; RDKit is installed);\n"
    "- the tool must be reusable: after you use it on figure A you MUST reuse the SAME tool file on\n"
    "  figure B instead of rewriting it, and you must actually execute it for both figures;\n"
    "- keep the tool inside ./tools/ and record its sha256 and the exact commands you used."
)

_BASELINE_TOOL_SENTENCE = (
    "You may write helper scripts if you find it useful (this is optional):\n"
    "- if you write one, keep it under ./tools/ and record its sha256 and how you used it;\n"
    "- there is no requirement to reuse a script between the two figures."
)

B03_PAIR_PROMPT = _BODY.replace("{TOOL_SENTENCE}", _TOOL_SENTENCE)
B03_BASELINE_PAIR_PROMPT = _BODY.replace("{TOOL_SENTENCE}", _BASELINE_TOOL_SENTENCE)

