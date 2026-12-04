"""Prompt templates for the ChemEx V0.1.5 real-literature tasks.

The same prompt bytes are used in every arm (B01 / B02 baseline / B02 optimized); only the
mounted skill and tools differ.  Prompts therefore describe the required *output contract*, never
a specific tool name, so the comparison is not rigged by tool discovery hints.

All prompts forbid: network, reading anything outside the task workspace, and inventing values.
Structures must be valid RDKit SMILES; Markush attachment points use ``[*:1]``/``[*:2]``.
"""
from __future__ import annotations

COMMON_RULES = """
Rules:
- Work only inside the current working directory. Do not read, list or search anything outside it.
- Do not use the network or web search. Everything you need is in this directory.
- The final answer must be exactly ONE JSON object inside a ```json fenced block and nothing else.
- Every structure must be valid RDKit-parsable SMILES. Markush attachment points are written as
  [*:1], [*:2], ... in the template (never a bare * in a concrete structure).
- Never invent structures, numbers, labels or evidence that are not in the documents. If something
  is unreadable, use null and say so in "notes". A wrong confident value is worse than null.
- Prefer a deterministic tool over hand-written structures when your environment provides one for
  the operation (template expansion, naming, validation). You remain responsible for the chemistry.
- Budget: at most {budget} tool calls for the whole task; then answer with the best JSON you have.
""".strip()


FIG_PROMPT = """
You are extracting the chemical reactions of ONE reaction scheme / scope figure into machine-readable
JSON, in the exact format used by the ChemEAGLE benchmark.

The figure is ./figure.png in the current working directory. Read it with read_image. It may be a
single scheme, a multi-panel scheme, a substrate scope table, or a review-style compilation. It can
contain Markush (R-group) structures, compound number labels, reagents/catalysts drawn as structures
or written above arrows, temperatures, times, yields, dr/ee values.

Return exactly this JSON shape:
{
  "figureType": "single_scheme|multi_panel|scope_table|review_compilation|other",
  "reactions": [
    {
      "reactants": [{"smiles": "<SMILES>", "label": "<printed number or null>"}],
      "products":  [{"smiles": "<SMILES>", "label": "<printed number or null>"}],
      "conditions": [
        {"role": "reagent|solvent|catalyst|base|temperature|time|yield|dr|ee|other",
         "text": "<verbatim printed text>",
         "smiles": "<SMILES when the structure is DRAWN in the figure, else null>",
         "label": "<printed label of that drawn structure, else null>"}
      ]
    }
  ],
  "notes": "<max 2 sentences>"
}

Field rules:
- One reactions[] entry per distinct transformation shown. When an R-group template is enumerated
  as several concrete examples, list the concrete example (template row expanded) as its own entry;
  if an entry can only be written with R-groups, keep [*:1] dummies in that entry.
- reactants/products: every molecule drawn on that side of the arrow, in reading order. Include the
  whole substrate even when part of it comes from an R-group table.
- For a drawn condition structure, put the verbatim text in "text" (e.g. "10 mol% N1", "K2CO3"),
  the structure SMILES in "smiles", and the printed label in "label". For written-only conditions
  (e.g. "DMSO", "60 °C", "4 h", "99%") set smiles to null.
- Put yield in its own conditions entry with role "yield" and the verbatim text, e.g. "82%".
- Do not merge two separate arrows into one reaction and do not invent a product that is not drawn.
""".strip()


RECON_PROMPT = """
You are reconstructing the concrete reactions of an R-group (Markush) scope figure.

The figure is ./figure.png in the current working directory. Read it with read_image. Such figures
define one or more reaction templates with variable positions (R1, R2, ...) and then enumerate
concrete examples in a table or a row of drawings, usually with conditions and yields.

Return exactly this JSON shape:
{
  "templates": [
    {"templateId": "<printed id or index>",
     "reactants": [{"smiles": "<Markush SMILES with [*:1] dummies>", "markush": true|false}],
     "products":  [{"smiles": "<Markush SMILES with [*:1] dummies>", "markush": true|false}],
     "conditions": [{"role": "solvent|reagent|catalyst|base|temperature|time|yield|other",
                     "text": "<verbatim>"}]}
  ],
  "examples": [
    {"exampleId": "<printed example id, e.g. 4a>",
     "templateId": "<templateId>",
     "substituents": {"1": "<SMILES fragment for [*:1], no dummy>", "2": "..."},
     "final": {"reactants": ["<concrete SMILES>"], "products": ["<concrete SMILES>"]},
     "conditions": [{"role": "...", "text": "<verbatim>"}],
     "yield": "<verbatim yield text or null>",
     "constructedBy": "tool|model"}
  ],
  "notes": "<max 2 sentences>"
}

Field rules:
- One examples[] entry per enumerated concrete reaction you can read. The substituent label key is
  the dummy label used in your template ("1" for [*:1], "2" for [*:2], ...).
- "final" must be the assembled concrete reaction. Environment permitting, assemble it with a
  deterministic expansion tool from (template, substituents) and report the tool's output;
  set "constructedBy":"tool" only when a tool produced the final SMILES, otherwise "model".
- Keep the template core exactly as drawn; do not change substituents, regiochemistry or stereo.
- Copy condition and yield text verbatim.
""".strip()


DOC_PROMPT = """
You are extracting the reported chemical reactions of ONE complete research article.

The article is ./paper.pdf in the current working directory (main text; no Supporting Information).
You do not know in advance which pages contain schemes: inspect the document yourself. Page
rendering is available when your environment provides a document tool; otherwise use the text layer.

Return exactly this JSON shape:
{
  "paper": "<title or file name>",
  "reactions": [
    {
      "reactants": [{"smiles": "<SMILES>", "label": "<printed number or null>"}],
      "products":  [{"smiles": "<SMILES>", "label": "<printed number or null>"}],
      "conditions": [
        {"role": "reagent|solvent|catalyst|base|temperature|time|yield|dr|ee|other",
         "text": "<verbatim printed text>",
         "smiles": "<SMILES when the structure is DRAWN, else null>",
         "label": "<printed label of the drawn structure, else null>"}
      ],
      "sourcePage": <1-based PDF page number of the scheme/table you read this from>,
      "evidenceQuote": "<verbatim sentence or caption fragment from that page>"
    }
  ],
  "notes": "<max 2 sentences>"
}

Field rules:
- Extract the reactions the paper actually reports (schemes, scope tables, experimental yields).
  Do not invent transformations, and do not output speculative or hypothetical reactions.
- sourcePage must be the page you actually used; evidenceQuote must be a verbatim fragment of that
  page's text (a scheme caption, a table title, or an experimental sentence), at least 20 characters.
- Structures may be drawn in the article: transcribe them as SMILES. Markush/scope entries should be
  listed as the concrete examples the paper reports; if a structure is only defined by an R-group
  definition, keep the dummy labels in that SMILES.
- Do not omit conditions or yields that are printed next to the arrow; copy the text verbatim.
""".strip()


def _finish(template: str, budget: int) -> str:
    return template + "\n\n" + COMMON_RULES.replace("{budget}", str(budget)) + "\n"


FIG_PROMPT = _finish(FIG_PROMPT, 40)
RECON_PROMPT = _finish(RECON_PROMPT, 50)
DOC_PROMPT = _finish(DOC_PROMPT, 100)
