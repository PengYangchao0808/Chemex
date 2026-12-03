"""Prompt templates for the V0.1.4 reaction-level tasks.

The same prompt bytes are used in every arm; only the mounted skill/tools differ.  Prompts tell the
agent exactly which JSON keys are scored, forbid network use, and forbid reading anything outside
the task workspace.

Prompts are assembled by concatenation (never ``str.format``) because the JSON schema examples
contain braces.
"""
from __future__ import annotations

COMMON_RULES = """
Rules:
- Work only inside the current working directory. Do not read, list or search any path outside it.
- Do not use the network or web search. Everything you need is in this directory.
- The final answer must be exactly ONE JSON object inside a ```json fenced block and nothing else.
- Use valid RDKit-parsable SMILES. Use [*:1], [*:2] dummy atoms for R-groups / variable positions.
- Never invent structures, numbers or labels that are not visible in the image. If something is
  unreadable, leave the field null and say so in "notes".
- Tool budget: use at most 20 tool calls for the whole task. When you reach it, stop inspecting and
  answer with the best JSON you can produce from what you have seen.
""".strip()

T4_PROMPT = """
You are extracting a reaction-scheme diagram (chemistry figure) into machine-readable JSON.

The diagram is the file ./diagram.png in the current working directory. Read it with the read_image
tool. The figure may contain one or several reaction arrows, Markush/R-group structures, compound
number labels, reagents over arrows, and yields.

Return exactly this JSON shape:
{
  "diagramType": "single|multiple|graph|tree",
  "molecules": [
    {"bbox": [x, y, width, height], "smiles": "<SMILES>", "label": "<printed label or null>",
     "role": "reactant|product|condition|other"}
  ],
  "reactions": [
    {"reactants": [<indices into molecules>], "products": [<indices into molecules>],
     "conditions": ["<verbatim text printed at/above/below the arrow>"],
     "yield": "<verbatim yield text or null>"}
  ],
  "notes": "<max 2 sentences>"
}

Field rules:
- bbox: pixel coordinates measured from the top-left corner of the full image, [x, y, width, height].
  Include one molecules[] entry for EVERY distinct chemical structure drawing in the figure,
  including structures drawn as condition/reagent entries. Reading order is not required.
- role: "reactant" if the structure is on the left/entering side of an arrow, "product" if on the
  right/leaving side, "condition" if it is a reagent/catalyst/solvent drawn as a structure, else
  "other".
- reactions: one entry per reaction arrow. reactants/products are indices into the molecules array.
- diagramType: single = one reaction; multiple = several independent reactions; graph = a branched
  network of reactions; tree = a divergent/convergent multi-step scheme.
- conditions: copy the text verbatim (reagents, solvent, temperature, time). Put a percentage yield
  in "yield", not in conditions.
""".strip()

T5_PROMPT = """
You are extracting a complex reaction-scope / R-group figure (Markush table or scheme) into JSON.

The figure is the file ./figure.png in the current working directory. Read it with the read_image
tool. Such figures define one or more reaction templates with variable R-groups and then enumerate
concrete examples, often with conditions and yields.

Return exactly this JSON shape:
{
  "figureType": "markush_scope|condition_expansion|other",
  "reactionCount": <int: number of distinct reaction schemes/arrows>,
  "hasMarkush": true|false,
  "rGroups": [{"label": "R1", "definition": "<verbatim definition or SMILES>"}],
  "templates": [
    {"templateId": "<label or index>",
     "reactants": [{"identifier": "<printed number>", "smiles": "<SMILES>", "markush": true|false}],
     "products":   [{"identifier": "<printed number>", "smiles": "<SMILES>", "markush": true|false}],
     "conditions": [{"role": "solvent|reagent|catalyst|base|temperature|time|other", "text": "<verbatim>"}]}
  ],
  "examples": [
    {"instanceId": "<printed example id>", "templateId": "<template id>",
     "reactants": [{"identifier": "<printed number>", "smiles": "<SMILES>"}],
     "products":   [{"identifier": "<printed number>", "smiles": "<SMILES>"}],
     "conditions": [{"role": "...", "text": "<verbatim>"}],
     "yield": "<verbatim yield text or null>", "stereo": "<E/Z, R/S, wedge/hash note or null>"}
  ],
  "yields": ["<verbatim yield texts>"],
  "stereoDescriptors": ["<stereo descriptors printed in the figure>"],
  "notes": "<max 2 sentences>"
}

Field rules:
- Count a reaction scheme once per distinct arrow/transformation; repeated R-group variants of the
  same transformation are examples, not new reactions.
- Markush templates must keep the variable positions as [*:1]-style dummy atoms in SMILES.
- R-group definitions: copy the table text verbatim when there is a table.
- Copy conditions and yields verbatim; do not convert units or normalise.
- List every enumerated example you can read (instanceId as printed, e.g. "4a", "5b").
""".strip()

T3_STEREO_PROMPT = """
You are given one molecular structure image as ./molecule.png in the current working directory.

Return exactly this JSON object:
{"smiles": "<one SMILES string>", "stereo": "<R/S and E/Z descriptors you can see, or null>",
  "notes": "<max 1 sentence>"}

Read the image with read_image. Include stereochemistry (@/@@ and / \\) exactly as drawn when the
drawing shows wedges, hashes, or E/Z geometry. Do not guess stereochemistry that is not drawn.
""".strip()

TEXT_PROMPT = """
You are extracting one reported experiment from the plain-text source ./source.txt in the current
working directory.

Return exactly this JSON object:
{
  "experiments": [
    {"label": "<example label>",
     "temperature": {"raw": "<verbatim>", "value": <number or null>, "operator": "=|<|>|<=", "unit": "C|K|F|null"},
     "time": {"raw": "<verbatim>", "value": <number or null>, "operator": "=|<|>|<=", "unit": "h|min|null"},
     "solvent": ["<verbatim solvent>"],
     "product": "<verbatim product name>",
     "yield": {"raw": "<verbatim yield>", "value": <number or null>, "operator": "=|<|>|<=", "unit": "%|null"}
    }
  ],
  "notes": "<max 1 sentence>"
}

Copy raw text verbatim; never normalise in "raw", and never invent a number that is not written.
If a field is absent, use null (or [] for solvent).
""".strip()

for _name, _body in list(globals().items()):
    if _name.endswith("_PROMPT") and isinstance(_body, str):
        globals()[_name] = _body + "\n\n" + COMMON_RULES + "\n"
