"""ReviewPackage -> RxnMiner/ChemRxn-Bench *official prediction format* (declared, not verified).

Why "declared": ChemRxn-Bench is gated (manual HuggingFace approval, CC BY-NC-SA-4.0) and its official
scorer ``scorer/score_reaction_strict.py`` ships **inside** the gated archive, so the exact wire format
cannot be inspected here.  This adapter therefore emits the shape described in the RxnMiner paper and
repo README (per-figure list of reaction SMILES with atom maps and stereo preserved) under an explicit
``format`` tag, and it never claims official compatibility.  When the licence is granted, only this
module needs to be adapted to the real field names.

Output (one file per *figure unit*)::

    {
      "format": "rxnminer-declared-1",
      "unitId": "p05:paper",
      "paperId": "p05",
      "runId": "...",
      "generatedBy": "chemdata-review-package/0.1.0",
      "structureCoverage": {"reactions": 14, "withReactionSmiles": 14, "unparseable": 0},
      "reactions": [
        {"entryLabel": "10", "reactionSmiles": "sub>>prod", "atomMapped": false,
         "stereoPreserved": true, "parseable": true, "invalidReason": null,
         "structureSource": "template.reactants+outcome.product", "yieldRaw": "n.r."}
      ],
      "limitations": [ ... ]
    }

No figure segmentation exists locally, so the scoring unit is the paper (``<paperId>:paper``); the real
benchmark is per-figure.  That gap is listed in ``limitations`` and in docs/BENCHMARK.md.
"""

from __future__ import annotations

import re

from .. import chem

OFFICIAL_FORMAT = "rxnminer-declared-1"
ADAPTER_VERSION = "0.1.0"

LIMITATIONS = [
    "scoring unit is the paper, not one reaction figure: review-package/0.1.0 carries no figure id",
    "no atom-mapped reaction SMILES unless the source SMILES already carried atom maps; the adapter "
    "never invents atom maps",
    "reagents/agents side is empty unless template.reactionSmiles provides one",
    "official ChemRxn-Bench field names are unverified (gated dataset); format tag is declared-only",
]


def _natural_key(label: str):
    if not isinstance(label, str):
        return (1, "")
    parts = re.split(r"(\d+)", label)
    return (0, tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != ""))


def _first_outcome_by_experiment(package: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for outcome in package.get("outcomes") or []:
        exp_id = outcome.get("experimentId")
        if exp_id and exp_id not in out:
            out[exp_id] = outcome
    return out


def _template_index(package: dict) -> dict[str, dict]:
    return {t.get("templateId"): t for t in package.get("templates") or [] if t.get("templateId")}


def _species_smiles(species_list) -> list[str]:
    out = []
    for species in species_list or []:
        smiles = (species or {}).get("smiles")
        if smiles:
            out.append(smiles)
    return out


def _product_of(outcome: dict) -> str | None:
    product = (outcome or {}).get("product") or {}
    return product.get("smiles") or None


def build_reaction(experiment: dict, outcome: dict, template: dict | None) -> tuple[str | None, str | None]:
    """Return (reaction_smiles, structure_source) for one experiment; None when unrecoverable."""
    template = template or {}
    product = _product_of(outcome)
    if not product:
        return None, None
    scaffold = template.get("reactionSmiles")
    if scaffold:
        split = chem.split_reaction(scaffold)
        if split is not None:
            reactants, agents, _products = split
            if reactants:
                return f"{reactants}>{agents}>{product}", "template.reactionSmiles+outcome.product"
    reactants = _species_smiles(template.get("reactants"))
    if reactants:
        smiles = chem.reaction_smiles_from_parts(reactants, [product])
        return smiles, "template.reactants+outcome.product"
    return None, None


def to_official(package: dict, unit_id: str | None = None) -> dict:
    """Convert one ReviewPackage into the declared official prediction format."""
    paper_id = package.get("paperId")
    templates = _template_index(package)
    outcomes = _first_outcome_by_experiment(package)
    experiments = sorted(
        package.get("experiments") or [],
        key=lambda e: (_natural_key(e.get("entryLabel")), e.get("experimentId") or ""),
    )
    reactions = []
    unparseable = 0
    with_smiles = 0
    for experiment in experiments:
        exp_id = experiment.get("experimentId")
        outcome = outcomes.get(exp_id) or {}
        reaction_smiles, source = build_reaction(experiment, outcome, templates.get(experiment.get("templateRef")))
        entry = {
            "entryLabel": experiment.get("entryLabel"),
            "reactionSmiles": reaction_smiles,
            "atomMapped": bool(reaction_smiles and chem.has_atom_maps(reaction_smiles)),
            "stereoPreserved": None,
            "parseable": False,
            "invalidReason": None,
            "structureSource": source,
            "yieldRaw": ((outcome.get("yield") or {}).get("raw")),
        }
        if reaction_smiles:
            strict_sig = chem.reaction_signature(reaction_smiles, "strict")
            if strict_sig is None:
                entry["invalidReason"] = "RDKit could not parse the reaction SMILES"
                unparseable += 1
            else:
                entry["parseable"] = True
                with_smiles += 1
                # True when stereo information survived canonicalisation, i.e. the isomeric and
                # connectivity signatures differ for at least one component.
                entry["stereoPreserved"] = strict_sig != chem.reaction_signature(reaction_smiles, "connectivity")
        else:
            entry["invalidReason"] = "no product SMILES on any outcome and no template reactants"
        reactions.append(entry)

    return {
        "format": OFFICIAL_FORMAT,
        "adapterVersion": ADAPTER_VERSION,
        "unitId": unit_id or f"{paper_id}:paper",
        "paperId": paper_id,
        "runId": package.get("runId"),
        "revision": package.get("revision"),
        "generatedBy": f"chemdata-review-package/{package.get('schemaVersion', '0.1.0')}",
        "structureCoverage": {
            "reactions": len(reactions),
            "withReactionSmiles": with_smiles,
            "unparseable": unparseable,
        },
        "reactions": reactions,
        "limitations": list(LIMITATIONS),
    }


def from_official(official: dict) -> dict:
    """Inverse projection used by tests: official prediction -> {unitId, reactions} light view."""
    return {
        "unitId": official.get("unitId"),
        "paperId": official.get("paperId"),
        "reactions": [
            {
                "entryLabel": r.get("entryLabel"),
                "reactionSmiles": r.get("reactionSmiles"),
                "yieldRaw": r.get("yieldRaw"),
            }
            for r in official.get("reactions") or []
        ],
    }


def predicted_reaction_smiles(official: dict) -> list[str]:
    """Flat, deterministically ordered list of *parseable* reaction SMILES (scoring input)."""
    return [
        r["reactionSmiles"]
        for r in official.get("reactions") or []
        if r.get("parseable") and r.get("reactionSmiles")
    ]
