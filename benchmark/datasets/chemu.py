"""Build the ChEMU patent-example benchmark line (ChemEx V0.1.1).

Input: the ChEMU ``test_data`` directory extracted from the locked ReactionSeek tag ``v1.0.1-nc``
(``<id>.txt`` raw patent paragraph + ``<id>.ann`` human annotation).  Output, under
``benchmark/fixtures/chemu``:

* ``source/<paperId>.txt``  verbatim copy of each selected paragraph (bytes identical);
* ``gold-seed.json``        one experiment per example label, schema mirrors the nitrone gold-seed that
                            ``benchmark/adapters/reviewpackage_to_gold.py`` already consumes;
* ``split.json``            frozen dev/release id split (seed 20261203);
* ``legend.json``           selection rule, parse rules, counts and the sha256 of every copied file;
* manifests                 ``benchmark/manifests/chemu-dev.json`` / ``chemu-release.json``.

The raw text and the gold annotations are patent-derived and stay local-only (see ``.gitignore``);
only the registry hashes may ship.

Run from the repo root::

    python benchmark/datasets/chemu.py \
        --source "E:/.../_data/ReactionSeek-v1.0.1-nc-extracted/examples/ChEMU/test_data" \
        --out benchmark/fixtures/chemu

The builder is deterministic and idempotent: two runs over the same source produce byte-identical
``gold-seed.json``, ``split.json`` and ``legend.json``.  ``generatedAt`` appears only in the registry,
never inside a hashed artefact.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

BUILDER_VERSION = "0.1.0"
DEFAULT_SEED = 20261203
SELECT_COUNT = 24
DEV_COUNT = 8  # ids 0-7 are dev; ids 8-23 are release

FIXTURE_REL = "benchmark/fixtures/chemu"
GOLD_REL = f"{FIXTURE_REL}/gold-seed.json"
SPLIT_REL = f"{FIXTURE_REL}/split.json"
LEGEND_REL = f"{FIXTURE_REL}/legend.json"
SOURCE_REL = f"{FIXTURE_REL}/source"
DEV_MANIFEST_REL = "benchmark/manifests/chemu-dev.json"
RELEASE_MANIFEST_REL = "benchmark/manifests/chemu-release.json"

#: All ChEMU NER+RE entity types in the corpus; counted so the limitation stays auditable.
ENTITY_TYPES = (
    "EXAMPLE_LABEL",
    "STARTING_MATERIAL",
    "REACTION_PRODUCT",
    "SOLVENT",
    "TEMPERATURE",
    "TIME",
    "YIELD_PERCENT",
    "YIELD_OTHER",
    "REAGENT_CATALYST",
    "OTHER_COMPOUND",
)

#: TaskSpec goal template (exact string used for every ChEMU task; ``{path}``/``{paperId}``/``{sourceId}``
#: are substituted).  It is written out in full because the headless agent must emit a package that
#: validates against contracts/review-package.schema.json without any further instruction.
GOAL_TEMPLATE = (
    "Extract the reported experiment(s) from the patent example text in {path}. "
    "Emit exactly ONE ReviewPackage/0.1.0 JSON object with schemaVersion '0.1.0', paperId '{paperId}', "
    "runId '{paperId}-r1', revision 1, provenance.modelId '<model>', "
    "provenance.skillVersion '<skill version or none>' and provenance.toolVersions [], "
    "provenance.generatedToolRefs [], provenance.createdAt as an ISO-8601 UTC timestamp. "
    "For each example label in the text: one experiments[] entry (experimentId 'exp_<label>', paperId, "
    "entryLabel '<label>', conditions (temperature: {{raw,value,operator,unit}} or null, time: "
    "{{raw,value,operator,unit}} or null, solvent: [{{name}}]), status 'machine', evidenceRefs [ids], "
    "flags [], revision 1). "
    "For each product: one outcomes[] entry (outcomeId, experimentId, role 'desired', status 'machine', "
    "product {{name: <verbatim product name or 'title compound'>}} with NO smiles, yield {{raw: <verbatim "
    "yield text>, measure: {{raw, value, operator, unit}}, basis 'unknown', scope 'single_step'}}, "
    "evidenceRefs [ids]). Evidence entries must be kind 'text' with anchor {{sourcePath: '{path}', entry: "
    "'<label>'}} and quote = an exact substring copied from the text. templates may be [] because no "
    "SMILES or structures are given; NEVER invent SMILES, structures, or numbers the text does not "
    "state. coverage[] must mark the text source 'processed' (sourceId matching the file id). flags may "
    "be []."
)


# ---------------------------------------------------------------------------
# Small IO helpers (no timestamps anywhere inside hashed content)
# ---------------------------------------------------------------------------
def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_json(path: Path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(document, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def rel(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT.resolve()).as_posix()
    except ValueError:  # e.g. a test run writing manifests into a temp directory
        return str(path)


# ---------------------------------------------------------------------------
# Reference normalisation: reuse the exact code the agent's normalize tool runs
# ---------------------------------------------------------------------------
def load_normalize():
    """Import ``skills/chemdata/scripts/normalize.py`` as the single source of parse truth."""
    scripts = REPO_ROOT / "skills" / "chemdata" / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import normalize  # noqa: PLC0415  (deliberate late import after sys.path update)

    return normalize


# ---------------------------------------------------------------------------
# Source parsing
# ---------------------------------------------------------------------------
def parse_annotations(ann_path: Path) -> list[dict]:
    """Parse a ChEMU ``.ann`` file.

    The on-disk row format is ``T<n>\\t<TYPE> <start> <end>\\t<text>`` (three tab-separated fields; the
    offsets share the second field), *not* five tab-separated fields.  Rows are returned sorted by
    character offset so "first annotated occurrence" is well defined.
    """
    rows: list[dict] = []
    for line in ann_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        fields = line.split("\t")
        if len(fields) != 3 or not fields[0].startswith("T"):
            raise ValueError(f"unexpected .ann row in {ann_path.name}: {line!r}")
        annotation_id, span, text = fields
        parts = span.split()
        if len(parts) != 3:
            raise ValueError(f"unexpected span field in {ann_path.name}: {span!r}")
        entity_type, start, end = parts[0], int(parts[1]), int(parts[2])
        if entity_type not in ENTITY_TYPES:
            raise ValueError(f"unexpected entity type {entity_type!r} in {ann_path.name}")
        rows.append(
            {"annotationId": annotation_id, "type": entity_type, "start": start, "end": end, "text": text}
        )
    return sorted(rows, key=lambda row: (row["start"], row["end"], row["annotationId"]))


def select_pairs(source_dir: Path, seed: int, count: int) -> tuple[list[dict], dict]:
    """Select the sorted-prefix pairs.  ``seed`` is declared for the frozen split, not to shuffle."""
    txt_ids = {path.stem for path in source_dir.glob("*.txt")}
    ann_ids = {path.stem for path in source_dir.glob("*.ann")}
    paired = sorted(txt_ids & ann_ids)
    if len(paired) < count:
        raise SystemExit(f"need {count} txt/ann pairs, found {len(paired)} in {source_dir}")
    selected = paired[:count]
    pairs = [
        {
            "sourceId": source_id,
            "paperId": f"chemu-{source_id}",
            "txt": source_dir / f"{source_id}.txt",
            "ann": source_dir / f"{source_id}.ann",
        }
        for source_id in selected
    ]
    stats = {
        "pairsAvailable": len(paired),
        "txtOnly": sorted(txt_ids - ann_ids),
        "annOnly": sorted(ann_ids - txt_ids),
        "seed": seed,
    }
    return pairs, stats


# ---------------------------------------------------------------------------
# Attribution of annotations to example labels
# ---------------------------------------------------------------------------
def is_step_label(text: str, preceding: str) -> bool:
    """A second EXAMPLE_LABEL such as ``1`` / ``A`` right after ``Step`` is a step marker, not an example."""
    token = text.strip()
    if not (len(token) == 1 and (token.isdigit() or token.isalpha())):
        return False
    return bool(re.search(r"[Ss]tep\s*$", preceding))


def build_experiment_groups(source_id: str, text: str, rows: list[dict]) -> tuple[list[dict], str]:
    """Return ``(groups, attribution)``.

    A group is ``{"entryLabel": str, "rows": [...]}``.  Rules (also written into legend.json):

    1. no EXAMPLE_LABEL  -> one experiment, ``entryLabel`` = source id, attribution ``no_label``;
    2. exactly one label -> one experiment, attribution ``label``;
    3. several labels and every extra label is a ``Step <letter/digit>`` marker -> one experiment with
       the first (document-level) label, attribution ``file_level``;
    4. otherwise one experiment per label and each non-label annotation belongs to the nearest
       preceding label (annotations before the first label belong to the first), attribution
       ``label_offset``.
    """
    labels = [row for row in rows if row["type"] == "EXAMPLE_LABEL"]
    others = [row for row in rows if row["type"] != "EXAMPLE_LABEL"]

    if not labels:
        return [{"entryLabel": source_id, "rows": list(others), "additionalExampleLabels": []}], "no_label"
    if len(labels) == 1:
        return [{"entryLabel": labels[0]["text"], "rows": list(rows), "additionalExampleLabels": []}], "label"

    step_like = all(is_step_label(row["text"], text[max(0, row["start"] - 24) : row["start"]]) for row in labels[1:])
    if step_like:
        return [
            {
                "entryLabel": labels[0]["text"],
                "rows": list(rows),
                "additionalExampleLabels": [row["text"] for row in labels[1:]],
            }
        ], "file_level"

    groups = [
        {"entryLabel": row["text"], "rows": [row], "additionalExampleLabels": []}
        for row in labels
    ]
    for row in others:
        target = 0
        for index, label in enumerate(labels):
            if label["start"] <= row["start"]:
                target = index
        groups[target]["rows"].append(row)
    return groups, "label_offset"


# ---------------------------------------------------------------------------
# Parsing rules (reference normalisation + explicit qualifier policy)
# ---------------------------------------------------------------------------
def _measure(raw: str, parsed: dict) -> dict:
    """Keep the contract ``measure`` keys in a stable order; never add a value the text did not state."""
    measure = parsed.get("measure") or {}
    out = {
        "raw": measure.get("raw", raw),
        "value": measure.get("value"),
        "operator": measure.get("operator"),
        "unit": measure.get("unit"),
    }
    if isinstance(measure.get("range"), dict):
        out["range"] = {"min": measure["range"].get("min"), "max": measure["range"].get("max")}
    return out


def build_temperature(norm, raw: str) -> dict:
    data = norm.parse_temperature(raw)
    measure = _measure(raw, data)
    warnings = data.get("warnings") or []
    if "convention_room_temperature_25c" in warnings:
        # Policy: "room temperature"/"RT" keeps the raw text but no numeric value is invented.
        measure["value"] = None
        measure["suppressedConvention"] = "CONVENTION_ROOM_TEMPERATURE_25C"
    return measure


def build_time(norm, raw: str) -> dict:
    data = norm.parse_time(raw, "h")
    return _measure(raw, data)


def build_yield(norm, percent_row: dict | None, other_row: dict | None) -> dict:
    if percent_row is not None:
        raw = percent_row["text"]
        data = norm.parse_yield(raw)
        measure = _measure(raw, data)
        operator = measure.get("operator")
        value = measure.get("value")
        scope_hint = data.get("scopeHint") or {}
        scope = scope_hint.get("scope") if scope_hint.get("scope") not in (None, "not_reported") else None
        if operator == "not_reported":
            qualifier = "not_reported"
        elif scope in ("sequence", "global"):
            qualifier = f"{scope}_total"
        elif operator in ("<", ">"):
            qualifier = "upper_bound" if operator == "<" else "lower_bound"
        elif value is None:
            qualifier = "missing"
        else:
            qualifier = "numeric"
        return {
            "raw": raw,
            "value": value,
            "operator": operator,
            "unit": measure.get("unit"),
            "scope": scope,
            "qualifier": qualifier,
        }
    if other_row is not None:
        raw = other_row["text"]
        amount = norm.parse_amount(raw)
        unit = (amount.get("measure") or {}).get("unit")
        return {
            "raw": raw,
            "value": None,
            "operator": "not_reported",
            "unit": unit,
            "scope": None,
            "qualifier": "missing",
        }
    return {
        "raw": "not reported",
        "value": None,
        "operator": "not_reported",
        "unit": None,
        "scope": None,
        "qualifier": "not_reported",
    }


def _span(row: dict) -> dict:
    return {"start": row["start"], "end": row["end"], "text": row["text"]}


def build_experiment(norm, source_id: str, text: str, group: dict, attribution: str, file_rows: list[dict]) -> dict:
    paper_id = f"chemu-{source_id}"
    rows = group["rows"]

    def first(entity_type: str):
        for row in rows:
            if row["type"] == entity_type:
                return row
        return None

    temperature_row = first("TEMPERATURE")
    time_row = first("TIME")
    solvent_rows = [row for row in rows if row["type"] == "SOLVENT"]
    percent_row = first("YIELD_PERCENT")
    other_row = first("YIELD_OTHER")
    product_rows = [row for row in rows if row["type"] == "REACTION_PRODUCT"]
    material_rows = [row for row in rows if row["type"] == "STARTING_MATERIAL"]
    label_row = next((row for row in rows if row["type"] == "EXAMPLE_LABEL"), None)

    annotation_counts = {entity: 0 for entity in ENTITY_TYPES}
    for row in rows:
        annotation_counts[row["type"]] += 1

    evidence_spans = {
        "entryLabel": _span(label_row) if label_row is not None else {"start": 0, "end": 0, "text": group["entryLabel"]},
        "temperature": _span(temperature_row) if temperature_row is not None else None,
        "time": _span(time_row) if time_row is not None else None,
        "solvent": [_span(row) for row in solvent_rows],
        "yield": _span(percent_row or other_row) if (percent_row or other_row) is not None else None,
        "products": [_span(row) for row in product_rows],
        "startingMaterials": [_span(row) for row in material_rows],
    }

    product_name = product_rows[0]["text"] if product_rows else None
    yield_block = build_yield(norm, percent_row, other_row)

    return {
        "paperId": paper_id,
        "entryLabel": group["entryLabel"],
        "status": "annotated_reference",
        "flags": [],
        "conditions": {
            "temperature": build_temperature(norm, temperature_row["text"]) if temperature_row else None,
            "time": build_time(norm, time_row["text"]) if time_row else None,
            "solvent": [{"name": row["text"]} for row in solvent_rows],
            "concentration": None,
        },
        "productRows": [{"productName": product_name, "yield": yield_block}],
        "productName": product_name,
        "productNames": [row["text"] for row in product_rows],
        "startingMaterialNames": [row["text"] for row in material_rows],
        "reagentCatalystNames": [row["text"] for row in rows if row["type"] == "REAGENT_CATALYST"],
        "otherCompoundNames": [row["text"] for row in rows if row["type"] == "OTHER_COMPOUND"],
        "attribution": attribution,
        "additionalExampleLabels": group.get("additionalExampleLabels") or [],
        "multiStepAnnotations": sum(1 for row in file_rows if row["type"] == "TEMPERATURE"),
        "annotationCounts": annotation_counts,
        "evidenceSpans": evidence_spans,
    }


# ---------------------------------------------------------------------------
# Corpus build
# ---------------------------------------------------------------------------
def build_corpus(source_dir: Path, out_dir: Path, seed: int, manifests_dir: Path | None = None) -> dict:
    norm = load_normalize()
    pairs, selection_stats = select_pairs(source_dir, seed, SELECT_COUNT)

    source_out = out_dir / "source"
    source_out.mkdir(parents=True, exist_ok=True)

    experiments: list[dict] = []
    corpus_sha: dict[str, str] = {}
    annotations_by_type = {entity: 0 for entity in ENTITY_TYPES}
    attribution_counts: dict[str, int] = {}
    dev_ids = [pair["paperId"] for pair in pairs[:DEV_COUNT]]
    release_ids = [pair["paperId"] for pair in pairs[DEV_COUNT:]]

    for pair in pairs:
        source_id = pair["sourceId"]
        paper_id = pair["paperId"]
        raw_bytes = pair["txt"].read_bytes()
        text = raw_bytes.decode("utf-8")
        target = source_out / f"{paper_id}.txt"
        target.write_bytes(raw_bytes)  # verbatim: bytes, not re-encoded text
        digest = sha256_file(target)
        if digest != hashlib.sha256(raw_bytes).hexdigest():
            raise SystemExit(f"corpus copy is not byte-identical for {paper_id}")
        corpus_sha[paper_id] = digest

        rows = parse_annotations(pair["ann"])
        for row in rows:
            annotations_by_type[row["type"]] += 1
            if text[row["start"] : row["end"]] != row["text"]:
                raise SystemExit(f"annotation offsets do not match source text in {paper_id}: {row['annotationId']}")

        groups, attribution = build_experiment_groups(source_id, text, rows)
        attribution_counts[attribution] = attribution_counts.get(attribution, 0) + 1
        for group in groups:
            experiments.append(build_experiment(norm, source_id, text, group, attribution, rows))

    gold = {
        "fixtureId": "chemu",
        "fixtureVersion": BUILDER_VERSION,
        "generatedBy": "benchmark/datasets/chemu.py",
        "status": "annotated_reference",
        "statusNote": (
            "Reference answers are the human ChEMU .ann annotations for the raw patent paragraph. No "
            "SMILES/structures exist in the corpus, so none are recorded. Gold is local-only and never "
            "redistributed."
        ),
        "referenceConfidence": "human_annotated",
        "sourceVerified": True,
        "splitSeed": seed,
        "source": {
            "corpus": "ReactionSeek v1.0.1-nc / examples/ChEMU/test_data",
            "pairsAvailable": selection_stats["pairsAvailable"],
            "pairsSelected": len(pairs),
            "selectionRule": "sorted source ids, first 24 txt/ann pairs (no shuffle)",
        },
        "attributionRule": (
            "one experiment per document-level example label; Step <letter|digit> labels are step "
            "markers of the same experiment (see legend parseRules.attribution)"
        ),
        "parseRules": build_parse_rules(),
        "counts": {
            "papers": len(pairs),
            "experiments": len(experiments),
            "devPapers": len(dev_ids),
            "releasePapers": len(release_ids),
            "annotationsByType": annotations_by_type,
            "attribution": dict(sorted(attribution_counts.items())),
        },
        "papers": len(pairs),
        "experiments": sorted(experiments, key=lambda exp: (exp["paperId"], exp["entryLabel"])),
    }

    split = {
        "fixtureId": "chemu",
        "splitVersion": BUILDER_VERSION,
        "seed": seed,
        "selectionRule": "sorted source ids, first 24 txt/ann pairs",
        "dev": {
            "ids": [pair["sourceId"] for pair in pairs[:DEV_COUNT]],
            "paperIds": dev_ids,
        },
        "release": {
            "ids": [pair["sourceId"] for pair in pairs[DEV_COUNT:]],
            "paperIds": release_ids,
        },
        "frozen": True,
        "note": "Frozen by the builder (benchmark/datasets/chemu.py). Never hand-edit; rebuild instead.",
    }

    counts = {
        "papersSelected": len(pairs),
        "devPapers": len(dev_ids),
        "releasePapers": len(release_ids),
        "experiments": len(experiments),
        "annotationsByType": annotations_by_type,
        "temperatureAnnotations": annotations_by_type["TEMPERATURE"],
        "yieldPercentExperiments": sum(
            1 for exp in experiments if exp["productRows"][0]["yield"]["qualifier"] == "numeric"
        ),
        "yieldOtherOnlyExperiments": sum(
            1 for exp in experiments if exp["productRows"][0]["yield"]["qualifier"] == "missing"
        ),
        "noYieldExperiments": sum(
            1 for exp in experiments if exp["productRows"][0]["yield"]["qualifier"] == "not_reported"
        ),
    }

    legend = {
        "fixtureId": "chemu",
        "fixtureVersion": BUILDER_VERSION,
        "builder": "benchmark/datasets/chemu.py",
        "builderCommand": "python benchmark/datasets/chemu.py --source <extracted test_data> --out benchmark/fixtures/chemu",
        "splitSeed": seed,
        "selection": {
            "pairsAvailable": selection_stats["pairsAvailable"],
            "pairsSelected": len(pairs),
            "rule": "sorted source ids (zero-padded), first 24; ids 0-7 -> dev, ids 8-23 -> release",
            "devIds": [pair["sourceId"] for pair in pairs[:DEV_COUNT]],
            "releaseIds": [pair["sourceId"] for pair in pairs[DEV_COUNT:]],
            "unpaired": {"txtOnly": selection_stats["txtOnly"], "annOnly": selection_stats["annOnly"]},
            "note": "The declared seed is recorded for the frozen split; selection itself is a sorted prefix.",
        },
        "counts": counts,
        "attribution": {
            "target": "file_level",
            "distribution": dict(sorted(attribution_counts.items())),
            "note": (
                "Every selected document is attributed file_level (one experiment per document): the 3 "
                "documents with a second EXAMPLE_LABEL use it as a 'Step <letter|digit>' marker, not as a "
                "separate example. See parseRules.attribution for the general rule."
            ),
        },
        "parseRules": build_parse_rules(),
        "annotationCounts": annotations_by_type,
        "corpusSha256": dict(sorted(corpus_sha.items())),
        "workspacePaths": {
            "source": f"{SOURCE_REL}/<paperId>.txt",
            "gold": GOLD_REL,
            "split": SPLIT_REL,
            "devManifest": DEV_MANIFEST_REL,
            "releaseManifest": RELEASE_MANIFEST_REL,
        },
        "notes": [
            "Raw patent paragraphs and the human .ann reference answers are local-only; only hashes ship.",
            "The .ann row format is '<id>\\t<TYPE> <start> <end>\\t<text>' (three tab fields).",
            "No SMILES or structures exist in ChEMU; none are fabricated.",
        ],
    }

    write_json(out_dir / "gold-seed.json", gold)
    write_json(out_dir / "split.json", split)
    write_json(out_dir / "legend.json", legend)

    manifest_paths = write_manifests(gold, split, corpus_sha, manifests_dir)

    gold_sha = sha256_file(out_dir / "gold-seed.json")
    return {
        "ok": True,
        "sourceDir": str(source_dir),
        "outDir": str(out_dir),
        "pairsSelected": len(pairs),
        "split": {"dev": len(dev_ids), "release": len(release_ids), "seed": seed},
        "experiments": len(experiments),
        "entities": annotations_by_type,
        "yields": {
            "percent": counts["yieldPercentExperiments"],
            "otherOnly": counts["yieldOtherOnlyExperiments"],
            "none": counts["noYieldExperiments"],
        },
        "goldSha256": gold_sha,
        "manifests": [rel(path) for path in manifest_paths],
    }


def build_parse_rules() -> dict:
    return {
        "exampleLabel": (
            "entryLabel = first EXAMPLE_LABEL annotation text in character order; if none, the zero-padded "
            "source id. A second label that is a 'Step <letter|digit>' marker belongs to the same experiment."
        ),
        "attribution": (
            "file_level: one experiment per document, every annotation attributed to it. If a document ever "
            "carried genuinely distinct example labels (not step markers), the builder emits one experiment per "
            "label and assigns each annotation to the nearest preceding label (label_offset). Files with no label "
            "yield one experiment with entryLabel = source id (no_label)."
        ),
        "temperature": (
            "first TEMPERATURE annotation in character order; raw verbatim; value/operator/unit from "
            "skills/chemdata/scripts/normalize.py parse_temperature. 'room temperature'/'RT' keeps raw but value "
            "is null (the 25 C convention value is suppressed, not invented)."
        ),
        "time": (
            "first TIME annotation; raw verbatim; parse_time(..., 'h') so 30 min -> 0.5 h and overnight -> 16 h "
            "with the normalize warnings dropped from the value. Unparsed text keeps raw only with null value."
        ),
        "solvent": "all SOLVENT annotations attributed to the experiment, names verbatim, no splitting of mixtures.",
        "yield": (
            "first YIELD_PERCENT -> {raw, value, operator, unit, scope, qualifier}; operator/unit/value from "
            "normalize.parse_yield, qualifier numeric unless the normalizer reports a not_reported/range/bound/"
            "step-scope annotation. If no YIELD_PERCENT, the first YIELD_OTHER keeps raw with value null, "
            "operator not_reported, unit parsed from the amount text when possible, qualifier missing. If neither "
            "exists, {raw: 'not reported', value: null, operator: 'not_reported', qualifier: 'not_reported'}."
        ),
        "productsAndMaterials": (
            "REACTION_PRODUCT / STARTING_MATERIAL / REAGENT_CATALYST / OTHER_COMPOUND names are recorded verbatim "
            "in productNames/startingMaterialNames/reagentCatalystNames/otherCompoundNames; never converted to SMILES."
        ),
        "multiStepAnnotations": (
            "count of TEMPERATURE annotations in the whole source file, recorded on every experiment so the "
            "one-experiment-per-label limitation stays auditable."
        ),
        "evidenceSpans": (
            "annotation character offsets into the copied .txt plus the annotation text; kept in the gold file only, "
            "never shown to the model."
        ),
        "concentration": "no concentration annotations exist in ChEMU; conditions.concentration is null.",
    }


# ---------------------------------------------------------------------------
# Manifests
# ---------------------------------------------------------------------------
def goal_for(path: str, paper_id: str) -> str:
    return GOAL_TEMPLATE.format(path=path, paperId=paper_id)


def build_manifest(gold: dict, split: dict, corpus_sha: dict[str, str], tier: str) -> dict:
    ids = split[tier]["paperIds"]
    tasks = []
    task_meta = {}
    for paper_id in ids:
        source_id = paper_id.removeprefix("chemu-")
        path = f"{SOURCE_REL}/{paper_id}.txt"
        task_id = f"task_chemu-{source_id}"
        experiments = [exp for exp in gold["experiments"] if exp["paperId"] == paper_id]
        first = experiments[0]
        tasks.append(
            {
                "schemaVersion": "0.1.0",
                "taskId": task_id,
                "kind": "extract_text",
                "goal": goal_for(path, paper_id),
                "paperId": paper_id,
                "inputs": [
                    {
                        "role": "text",
                        "path": path,
                        "sha256": corpus_sha[paper_id],
                        "note": "raw patent example paragraph, byte-identical copy of the ChEMU test_data file",
                    }
                ],
                "constraints": {
                    "budgetTokens": 200000,
                    "timeoutSeconds": 1800,
                    "requireEvidence": True,
                    "allowNetwork": False,
                    "workspaceRoot": ".",
                },
                "output": {"contract": "review-package/0.1.0"},
            }
        )
        task_meta[task_id] = {
            "paperId": paper_id,
            "entryLabel": first["entryLabel"],
            "goldRef": GOLD_REL,
            "sourceSha256": corpus_sha[paper_id],
            "annotationCounts": first["annotationCounts"],
            "experimentCount": len(experiments),
            "attribution": first["attribution"],
            "sourceAvailable": True,
            "split": tier,
        }

    return {
        "manifestId": f"chemdata-chemu.{tier}",
        "manifestVersion": BUILDER_VERSION,
        "generatedBy": "benchmark/datasets/chemu.py",
        "origin": "reactionseek-chemu-chemU",
        "tier": tier,
        "status": "declared",
        "seed": split["seed"],
        "splitRule": (
            "Release papers are never used to develop or debug extraction logic; they only measure "
            "generalisation. Only dev papers may be used to iterate on tools. The split is frozen in "
            "benchmark/fixtures/chemu/split.json and must not be hand-edited."
        ),
        "fixtureRef": FIXTURE_REL,
        "goldRef": GOLD_REL,
        "splitRef": SPLIT_REL,
        "taskCount": len(tasks),
        "experimentCount": sum(meta["experimentCount"] for meta in task_meta.values()),
        "sourceAvailableSummary": {
            "tasksWithSource": len(tasks),
            "tasksWithoutSource": 0,
            "meaning": "every ChEMU task ships a local raw .txt paragraph; no network or PDF download is needed",
        },
        "tasks": tasks,
        "taskMeta": task_meta,
        "notes": (
            "Raw text and gold annotations are local-only (gitignored); only this manifest and the registry "
            "hashes ship. Every tasks[] entry is a contract-valid TaskSpec; per-task annotation counts live in "
            "taskMeta so the model-facing spec does not leak the gold structure."
        ),
    }


def write_manifests(gold: dict, split: dict, corpus_sha: dict[str, str], manifest_dir: Path | None = None) -> list[Path]:
    manifest_dir = manifest_dir or (REPO_ROOT / "benchmark" / "manifests")
    written = []
    for tier in ("dev", "release"):
        path = manifest_dir / f"chemu-{tier}.json"
        write_json(path, build_manifest(gold, split, corpus_sha, tier))
        written.append(path)
    return written


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the ChEMU benchmark fixture line.")
    parser.add_argument("--source", required=True, help="extracted ChEMU test_data directory")
    parser.add_argument("--out", required=True, help="fixture output directory (benchmark/fixtures/chemu)")
    parser.add_argument(
        "--manifests",
        default=str(REPO_ROOT / "benchmark" / "manifests"),
        help="manifest output directory (default: benchmark/manifests)",
    )
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED, help=f"declared split seed (default {DEFAULT_SEED})")
    args = parser.parse_args(argv)

    source_dir = Path(args.source)
    if not source_dir.is_dir():
        parser.error(f"--source directory does not exist: {source_dir}")
    out_dir = Path(args.out)

    summary = build_corpus(source_dir, out_dir, args.seed, Path(args.manifests))
    print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
