"""ReviewPackage -> RxnMiner **V2 unified prediction format** (``rxnminer-v2-unified`` / 2.0).

The wire format is no longer a declared guess.  It is taken from the public RxnMiner V2
documentation (``RxnMiner-SCHEMA.md``: "what you produce"), which specifies that the *scored*
content is ``selected_examples[]`` -- one entry per **concrete reaction instance** -- each with

* ``instance_id`` and (concrete) ``reactants[]`` / ``products[]`` of molecule entries
  ``{identifier, "E-SMILES", _source}``;
* ``conditions`` as a **list of lists** (outer = reaction step, inner = ``{role, text}`` entries);
* ``metrics`` as ``[{for_product, content}]`` for yields/activities (verbatim text);
* ``_outcome.is_failed`` (present only for a failed step);
* optional ``reaction_templates[]`` (Markush, keeps ``*`` dummies), ``reaction_graph[]`` and
  ``is_multistep``, plus ``_extractor`` provenance.

Output shape (one document per *paper* unit; the review package carries no figure id)::

    {
      "format": "rxnminer-v2-unified",
      "formatVersion": "2.0",
      "verifiedAgainst": "RxnMiner SCHEMA.md (V2) public documentation; gated dataset + scorer not inspected",
      "adapterVersion": "0.2.0",
      "unitId": "p05:paper", "paperId": "p05", "runId": "...", "revision": 1,
      "selected_examples": [ ... one per concrete reaction instance ... ],
      "reaction_templates": [ ... templates that carry R-groups only ... ],
      "reaction_graph": [],
      "is_multistep": false,
      "_extractor": "chemdata-review-package/0.1.0",
      "structureCoverage": {"reactions": 14, "withReactionSmiles": 14,
                            "unrecoverable": 0, "unparseable": 0,
                            "unrecoverableReasons": {}},
      "provenance": {"modelId": ..., "skillVersion": ..., "createdAt": ...},
      "limitations": [ ... ],
      "reactions": [ ... ]   # backwards-compatible flat view (old declared-format callers)
    }

Design rules:

* **One instance per product.**  Review-package ``outcomes[]`` with ``role: "desired"`` are never
  collapsed: an experiment with several quantified products yields several ``selected_examples``
  entries ("多产物记录").  A missing product is *not* invented; the instance is omitted and counted
  in ``structureCoverage.unrecoverable`` together with the reason.
* **Never invent STRUCTURE.**  Source SMILES are canonicalised with RDKit (V2 ``E-SMILES`` contract)
  but no atom maps, no fragments and no Markush substitutions are generated.  ``*`` dummies stay only
  in ``reaction_templates``, never in ``selected_examples``.
* **Conditions are verbatim.**  Only the fields the package actually carries become entries
  (temperature, time, each solvent, catalyst, additive, atmosphere, concentration); raw text is not
  normalised.  The flat review package has no step segmentation, so the outer conditions list has one
  step.
* **Reaction graph.**  ``review-package/0.1.0`` has no step ordering (its ``section`` is a source
  locator), so ``reaction_graph`` is empty and ``is_multistep`` is false; never guessed.
* **Honest limitations.**  Reference answers for scoring still come from our local gold, the official
  gated scorer is not run here, and the RxnMiner licence forbids vendoring its code.
"""

from __future__ import annotations

import re

from .. import chem

OFFICIAL_FORMAT = "rxnminer-v2-unified"
FORMAT_VERSION = "2.0"
VERIFIED_AGAINST = (
    "RxnMiner SCHEMA.md (V2) public documentation; gated dataset + scorer not inspected"
)
ADAPTER_VERSION = "0.2.0"

SOURCE_TYPE = "chemdata_review_package"

LIMITATIONS = [
    "scoring unit is the paper, not one reaction figure: review-package/0.1.0 carries no figure id",
    "no atom-mapped reaction SMILES unless the source SMILES already carried atom maps; the adapter "
    "never invents atom maps",
    "reference answers used by the local scorers still come from our candidate gold, not from the gated "
    "RxnMiner/ChemRxn-Bench dataset",
    "the official gated scorer is not run here; the independent protocol scorer is our own "
    "reimplementation of the published protocol (RxnMiner code cannot be vendored under its licence)",
    "reaction_graph is always empty: review-package/0.1.0 records no step ordering",
]


def _natural_key(label: str):
    if not isinstance(label, str):
        return (1, "")
    parts = re.split(r"(\d+)", label)
    return (0, tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in parts if p != ""))


def _outcomes_by_experiment(package: dict) -> dict[str, list[tuple[int, dict]]]:
    """``experimentId -> [(position in outcomes[], outcome), ...]`` preserving package order."""
    grouped: dict[str, list[tuple[int, dict]]] = {}
    for position, outcome in enumerate(package.get("outcomes") or []):
        exp_id = outcome.get("experimentId")
        if exp_id:
            grouped.setdefault(exp_id, []).append((position, outcome))
    return grouped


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


def _split_template(template: dict | None) -> tuple[list[str], list[str], list[str]]:
    """(reactant, agent, product) component SMILES from a template, without inventing anything."""
    template = template or {}
    scaffold = template.get("reactionSmiles")
    if scaffold:
        split = chem.split_reaction(scaffold)
        if split is not None:
            reactants, agents, products = split
            return (
                [s for s in reactants.split(".") if s],
                [s for s in agents.split(".") if s],
                [s for s in products.split(".") if s],
            )
    return _species_smiles(template.get("reactants")), [], _species_smiles(template.get("products"))


def build_reaction(experiment: dict, outcome: dict, template: dict | None) -> tuple[str | None, str | None]:
    """Backwards-compatible flat reaction builder (legacy ``reactions`` view).

    Returns ``(reaction_smiles, structure_source)`` for one experiment; ``None`` when unrecoverable.
    Kept byte-for-byte compatible with the previous declared-format adapter so existing callers/tests
    that read the flat view keep working; it does **not** canonicalise.
    """
    _ = experiment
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


def _measure_text(measure) -> str | None:
    if not isinstance(measure, dict):
        return None
    raw = measure.get("raw")
    if isinstance(raw, str) and raw.strip():
        return raw
    return None


def _condition_entries(conditions: dict | None) -> list[dict]:
    """Flatten the flat package condition block into one V2 step of ``{role, text}`` entries.

    Order is fixed (temperature, time, solvents, catalysts, additives, atmosphere, concentration) so
    the projection is deterministic.  Text is the package's raw text, never re-parsed or re-formatted.
    """
    conditions = conditions or {}
    entries: list[dict] = []
    for role, key in (("temperature", "temperature"), ("time", "time")):
        text = _measure_text(conditions.get(key))
        if text:
            entries.append({"role": role, "text": text})
    for solvent in conditions.get("solvent") or []:
        name = (solvent or {}).get("name")
        if isinstance(name, str) and name.strip():
            entries.append({"role": "solvent", "text": name.strip()})
    for role, key in (("catalyst", "catalyst"), ("additive", "additive")):
        for item in conditions.get(key) or []:
            text = item if isinstance(item, str) else (item or {}).get("name")
            if isinstance(text, str) and text.strip():
                entries.append({"role": role, "text": text.strip()})
    atmosphere = conditions.get("atmosphere")
    if isinstance(atmosphere, str) and atmosphere.strip():
        entries.append({"role": "atmosphere", "text": atmosphere.strip()})
    concentration = _measure_text(conditions.get("concentration"))
    if concentration:
        entries.append({"role": "concentration", "text": concentration})
    return entries


def _molecule(identifier: str, smiles: str, path: str) -> dict:
    return {
        "identifier": identifier,
        "E-SMILES": smiles,
        "_source": {"type": SOURCE_TYPE, "path": path},
    }


def _canonical_or_none(smiles: str | None) -> str | None:
    """RDKit-canonical isomeric SMILES, or ``None`` when the source string is not a molecule."""
    if not isinstance(smiles, str) or not smiles.strip():
        return None
    return chem.canonical(smiles.strip(), isomeric=True)


def _is_failed_outcome(outcome: dict, experiment: dict) -> bool:
    """Mirror ``reviewpackage_to_gold._is_failed`` for a single outcome/experiment."""
    if experiment.get("status") == "human_rejected" or outcome.get("status") == "human_rejected":
        return True
    for flag in experiment.get("flags") or []:
        text = flag if isinstance(flag, str) else str((flag or {}).get("code", ""))
        if any(token in text.upper() for token in ("NO_REACTION", "FAILED", "EXCLUDED")):
            return True
    yield_block = outcome.get("yield") or {}
    measure = yield_block.get("measure") or {}
    operator = measure.get("operator") or yield_block.get("operator")
    raw = yield_block.get("raw") or measure.get("raw")
    value = measure.get("value")
    if operator == "not_reported":
        return True
    if value is None and isinstance(raw, str) and re.match(r"^\s*(n\.r\.?|n\.d\.?|n\.p\.?|no reaction|failed|none)\s*$", raw, re.IGNORECASE):
        return True
    return False


def _build_instance(
    package: dict,
    experiment: dict,
    outcome: dict,
    template: dict | None,
    product_index: int,
    outcome_position: int,
    template_position: int | None,
) -> tuple[dict | None, str | None, bool]:
    """Build one V2 ``selected_examples`` entry.

    Returns ``(instance, unrecoverable_reason, unparseable)``; ``instance`` is ``None`` when a molecule
    is unavailable or invalid, in which case the caller counts it and never invents a structure.
    """
    template = template or {}
    entry_label = experiment.get("entryLabel")
    product_raw = _product_of(outcome)
    reactants_raw, agents_raw, _template_products = _split_template(template)

    if not product_raw:
        return None, "no product SMILES on the outcome", False
    if not reactants_raw:
        return None, "no reactant SMILES on the experiment template", False

    product = _canonical_or_none(product_raw)
    if product is None:
        return None, "product SMILES is not RDKit-parseable", True
    reactants = []
    for index, smiles in enumerate(reactants_raw):
        canonical = _canonical_or_none(smiles)
        if canonical is None:
            return None, f"reactant SMILES #{index} is not RDKit-parseable", True
        reactants.append(canonical)
    agents = []
    for smiles in agents_raw:
        canonical = _canonical_or_none(smiles)
        if canonical is not None:
            agents.append(canonical)

    product_identifier = "p0"
    template_path = (
        f"templates[{template_position}].reactants"
        if template_position is not None
        else "templates[].reactants"
    )
    instance = {
        "instance_id": f"{entry_label}_{product_index}",
        "label": entry_label,
        "reactants": [
            _molecule(f"r{index}", smiles, template_path)
            for index, smiles in enumerate(reactants)
        ],
        "products": [
            _molecule(product_identifier, product, f"outcomes[{outcome_position}].product")
        ],
        "conditions": [_condition_entries(experiment.get("conditions"))],
        "metrics": [],
        "_chemdata": {
            "paperId": package.get("paperId"),
            "entryLabel": entry_label,
            "experimentId": experiment.get("experimentId"),
            "outcomeId": outcome.get("outcomeId"),
            "templateId": template.get("templateId"),
            "productIndex": product_index,
        },
    }
    if agents:
        instance["_chemdata"]["agents"] = list(agents)
    yield_block = outcome.get("yield") or {}
    yield_text = yield_block.get("raw")
    if isinstance(yield_text, str) and yield_text.strip():
        instance["metrics"].append({"for_product": product_identifier, "content": yield_text})
    # One metric entry per extra product of the same outcome is never fabricated: `outcomes[]` is
    # one product per record, so each concrete product lives on its own instance above.
    if _is_failed_outcome(outcome, experiment):
        instance["_outcome"] = {"is_failed": True}
    return instance, None, False


def _reaction_templates(package: dict) -> list[dict]:
    """V2 ``reaction_templates`` for package templates that carry R-groups (Markush, keeps ``*``)."""
    templates = []
    for position, template in enumerate(package.get("templates") or []):
        rgroups = template.get("rgroups") or []
        if not rgroups:
            continue  # the flat package template is shared context, not a Markush enumeration
        reactants, _agents, products = _split_template(template)
        if not reactants and not products:
            continue
        templates.append(
            {
                "template_id": template.get("templateId"),
                "label": template.get("label"),
                "reactants": [
                    _molecule(f"r{index}", smiles, f"templates[{position}].reactants")
                    for index, smiles in enumerate(reactants)
                ],
                "products": [
                    _molecule(f"p{index}", smiles, f"templates[{position}].products")
                    for index, smiles in enumerate(products)
                ],
                "markush": [
                    {
                        "label": rgroup.get("label"),
                        "at_smiles": rgroup.get("atSmiles"),
                        "values": [
                            {
                                "name": (value or {}).get("name"),
                                "smiles": (value or {}).get("smiles"),
                            }
                            for value in rgroup.get("values") or []
                        ],
                    }
                    for rgroup in rgroups
                ],
                "_source": {"type": SOURCE_TYPE, "path": "templates[]"},
            }
        )
    return templates


def _compat_reactions(package: dict) -> list[dict]:
    """Flat, legacy-shaped view of the same projection (declared-format callers / tests only)."""
    templates = _template_index(package)
    by_experiment = _outcomes_by_experiment(package)
    experiments = sorted(
        package.get("experiments") or [],
        key=lambda e: (_natural_key(e.get("entryLabel")), e.get("experimentId") or ""),
    )
    reactions = []
    for experiment in experiments:
        exp_id = experiment.get("experimentId")
        outcomes = by_experiment.get(exp_id) or []
        outcome = outcomes[0][1] if outcomes else {}
        reaction_smiles, source = build_reaction(
            experiment, outcome, templates.get(experiment.get("templateRef"))
        )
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
            else:
                entry["parseable"] = True
                entry["stereoPreserved"] = strict_sig != chem.reaction_signature(
                    reaction_smiles, "connectivity"
                )
        else:
            entry["invalidReason"] = "no product SMILES on any outcome and no template reactants"
        reactions.append(entry)
    return reactions


def to_official(package: dict, unit_id: str | None = None) -> dict:
    """Convert one ReviewPackage into the RxnMiner V2 unified prediction document."""
    paper_id = package.get("paperId")
    templates = _template_index(package)
    template_positions = {
        template.get("templateId"): position
        for position, template in enumerate(package.get("templates") or [])
        if template.get("templateId")
    }
    by_experiment = _outcomes_by_experiment(package)
    experiments = sorted(
        package.get("experiments") or [],
        key=lambda e: (_natural_key(e.get("entryLabel")), e.get("experimentId") or ""),
    )
    selected_examples: list[dict] = []
    unrecoverable = 0
    unparseable = 0
    reasons: dict[str, int] = {}

    def _count_reason(reason: str) -> None:
        reasons[reason] = reasons.get(reason, 0) + 1

    for experiment in experiments:
        exp_id = experiment.get("experimentId")
        desired = [
            (position, o)
            for position, o in by_experiment.get(exp_id) or []
            if (o.get("role") or "desired") == "desired"
        ]
        if not desired:
            # An experiment with no desired outcome is still a concrete reaction slot that could not
            # be projected; it is counted (never silently dropped) so coverage stays honest.
            unrecoverable += 1
            _count_reason("experiment has no desired outcome")
            continue
        template = templates.get(experiment.get("templateRef"))
        template_position = template_positions.get(experiment.get("templateRef"))
        for product_index, (position, outcome) in enumerate(desired, start=1):
            instance, reason, bad_structure = _build_instance(
                package, experiment, outcome, template, product_index, position, template_position
            )
            if instance is None:
                unrecoverable += 1
                unparseable += int(bad_structure)
                _count_reason(reason or "structure unavailable")
                continue
            selected_examples.append(instance)

    provenance = package.get("provenance") or {}
    schema_version = package.get("schemaVersion") or "0.1.0"
    return {
        "format": OFFICIAL_FORMAT,
        "formatVersion": FORMAT_VERSION,
        "verifiedAgainst": VERIFIED_AGAINST,
        "adapterVersion": ADAPTER_VERSION,
        "unitId": unit_id or f"{paper_id}:paper",
        "paperId": paper_id,
        "runId": package.get("runId"),
        "revision": package.get("revision"),
        "generatedBy": f"chemdata-review-package/{schema_version}",
        "_extractor": f"chemdata-review-package/{schema_version}",
        "selected_examples": selected_examples,
        "reaction_templates": _reaction_templates(package),
        "reaction_graph": [],
        "is_multistep": False,
        "structureCoverage": {
            "reactions": len(selected_examples) + unrecoverable,
            "withReactionSmiles": len(selected_examples),
            "unrecoverable": unrecoverable,
            "unparseable": unparseable,
            "unrecoverableReasons": dict(sorted(reasons.items())),
        },
        "provenance": {
            "modelId": provenance.get("modelId"),
            "skillVersion": provenance.get("skillVersion"),
            "createdAt": provenance.get("createdAt"),
        },
        "limitations": list(LIMITATIONS),
        # Backwards-compatible flat view for the declared-format callers that have not migrated yet.
        "reactions": _compat_reactions(package),
    }


def _instance_reaction_smiles(instance: dict) -> str | None:
    """``reactants>>products`` built only from the instance's own E-SMILES (no agents side)."""
    reactants = [m.get("E-SMILES") for m in instance.get("reactants") or [] if (m or {}).get("E-SMILES")]
    products = [m.get("E-SMILES") for m in instance.get("products") or [] if (m or {}).get("E-SMILES")]
    if not reactants or not products:
        return None
    return f"{'.'.join(reactants)}>>{'.'.join(products)}"


def from_official(official: dict) -> dict:
    """Inverse projection used by tests: V2 prediction -> ``{unitId, reactions}`` light view."""
    reactions = []
    for instance in official.get("selected_examples") or []:
        provenance = instance.get("_chemdata") or {}
        yield_text = None
        for metric in instance.get("metrics") or []:
            if metric.get("content"):
                yield_text = metric.get("content")
                break
        reactions.append(
            {
                "entryLabel": instance.get("label") or provenance.get("entryLabel"),
                "reactionSmiles": _instance_reaction_smiles(instance),
                "yieldRaw": yield_text,
            }
        )
    return {
        "unitId": official.get("unitId"),
        "paperId": official.get("paperId"),
        "reactions": reactions,
    }


def predicted_reaction_smiles(official: dict) -> list[str]:
    """Flat, deterministically ordered list of *parseable* reaction SMILES (scoring input)."""
    out = []
    for instance in official.get("selected_examples") or []:
        smiles = _instance_reaction_smiles(instance)
        if smiles and chem.reaction_signature(smiles, "strict") is not None:
            out.append(smiles)
    return out


def prediction_records(official: dict) -> list[dict]:
    """Per-figure protocol records (``{reactants, products}``) for the independent V2 scorer."""
    records = []
    for instance in official.get("selected_examples") or []:
        reactants = [
            m.get("E-SMILES") for m in instance.get("reactants") or [] if (m or {}).get("E-SMILES")
        ]
        products = [
            m.get("E-SMILES") for m in instance.get("products") or [] if (m or {}).get("E-SMILES")
        ]
        record = {
            "instanceId": instance.get("instance_id"),
            "reactants": reactants,
            "products": products,
        }
        if isinstance(instance.get("_outcome"), dict):
            record["_outcome"] = instance["_outcome"]
        records.append(record)
    return records
