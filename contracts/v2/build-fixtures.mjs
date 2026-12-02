#!/usr/bin/env node
/**
 * ChemEx v0.2.0 — deterministic builder for `contracts/v2/fixtures/*`.
 *
 * Every golden fixture is generated from a declared source, never hand-typed:
 * - the six `p05` reactions are migrated from the frozen V1 package
 *   `benchmark/fixtures/nitrone-3plus2/paper-p05.review-package.json` (decision:
 *   keep ids, runId, entryLabel, qualified yields and seed-row anchors);
 * - the baseline copy `p05.baseline.review-package.json` is a byte-for-byte copy
 *   of that package (made with `copyFileSync`, verified by sha256);
 * - molblocks come from `fixtures/_molblocks.rdkit.json` (RDKit provenance);
 * - journal digests are computed with the same `runtime.mjs` the tests use.
 *
 * Run from the repository root:
 *   & $NODE contracts/v2/build-fixtures.mjs
 * The script is idempotent; it validates every fixture before writing it.
 */

import { copyFileSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import {
  canonicalJson,
  encodeReactionId,
  journalLineHash,
  sha256Hex,
  validateJournalChain,
  validatePaper,
  validatePatch,
  validatePatchSequence,
  validateReactionFile,
} from "./runtime.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const REPO = join(HERE, "..", "..");
const FIXTURES = join(HERE, "fixtures");
const V1_PACKAGE = join(REPO, "benchmark", "fixtures", "nitrone-3plus2", "paper-p05.review-package.json");

const MOLBLOCKS = JSON.parse(readFileSync(join(FIXTURES, "_molblocks.rdkit.json"), "utf8")).molecules;
const T0 = "2026-11-30T00:00:00Z";
const T1 = "2026-12-01T00:00:00Z";
const RULE_VERSION = "p05-migration/1.0.0";
const SYNTH_RULE_VERSION = "synthetic-fixture/1.0.0";

const written = [];

function writeJson(name, value) {
  const text = `${JSON.stringify(value, null, 2)}\n`;
  writeFileSync(join(FIXTURES, name), text, "utf8");
  written.push({ name, bytes: Buffer.byteLength(text), sha256: sha256Hex(text) });
  return { text, sha256: sha256Hex(text) };
}

function readJson(name) {
  return JSON.parse(readFileSync(join(FIXTURES, name), "utf8"));
}

const clone = (value) => structuredClone(value);

/* -------------------------------------------------------------------------- */
/* Qty / Field / Check helpers                                                */
/* -------------------------------------------------------------------------- */

function qty(measure) {
  return {
    raw: measure.raw,
    operator: measure.operator ?? null,
    value: measure.value ?? null,
    range: measure.range ?? null,
    unit: measure.unit ?? null,
  };
}

function reported(value, evidenceIds, origin = "experiment") {
  return { state: "reported", value, evidence_ids: evidenceIds, origin };
}

function absent(evidenceIds) {
  return { state: "not_reported", value: null, evidence_ids: evidenceIds, origin: "experiment" };
}

const unchecked = () => ({ result: "unchecked", evidence_ids: [], reason: null });
const matched = (reason, evidenceIds) => ({ result: "matched", evidence_ids: evidenceIds, reason });
const notReportedCheck = (reason, evidenceIds) => ({ result: "not_reported", evidence_ids: evidenceIds, reason });

const ALL_CHECKED = (reason, evidenceIds) => ({
  structures: matched(reason, evidenceIds),
  conditions: matched(reason, evidenceIds),
  outcomes: matched(reason, evidenceIds),
  provenance: matched(reason, evidenceIds),
});

/* -------------------------------------------------------------------------- */
/* p05 migration                                                              */
/* -------------------------------------------------------------------------- */

const P05 = { project: "proj_public_demo", paper: "p05" };

function p05EvidenceRecord(evidence, entryLabel) {
  return {
    evidence_id: evidence.evidenceId,
    source_id: "src_workbook",
    anchor: {
      kind: "seed_row",
      sheet: evidence.anchor.sheet,
      row: evidence.anchor.row,
      cell: `B${evidence.anchor.row}`,
    },
    quote: evidence.text,
    entry_label: evidence.anchor.entry ?? entryLabel,
  };
}

function p05AutoFlags(experiment, evidenceId, v1Flags) {
  const flags = [
    {
      flag_id: "flag_seed_row_anchor",
      code: "SEED_ROW_ANCHOR",
      severity: "warning",
      message:
        "Evidence is a seed-row anchor (Sheet1 row 13..18) into the source workbook, not a page-level quote: " +
        "no PDF/SI exists for p05 locally. Provenance evidence only.",
      field_path: "evidence",
      evidence_ids: [evidenceId],
      rule_version: RULE_VERSION,
    },
    {
      flag_id: "flag_missing_yield_basis",
      code: "MISSING_YIELD_BASIS",
      severity: "warning",
      message:
        "The workbook 产率 column states neither an isolated/NMR/crude/LC-MS basis nor a step scope; " +
        "basis and scope stay not_reported instead of being guessed.",
      field_path: "outcomes[0].yield",
      evidence_ids: [evidenceId],
      rule_version: RULE_VERSION,
    },
    {
      flag_id: "flag_roles_unassigned",
      code: "CATALYST_ADDITIVE_ROLE_UNASSIGNED",
      severity: "info",
      message:
        "conditions.equivalents keeps species/amount exactly as written in the 试剂/当量 column; " +
        "catalyst vs additive vs base roles are not assigned.",
      field_path: "conditions.equivalents",
      evidence_ids: [evidenceId],
      rule_version: RULE_VERSION,
    },
    {
      flag_id: "flag_template_not_migrated",
      code: "TEMPLATE_NOT_MIGRATED",
      severity: "info",
      message:
        "V1 template tpl_nitrone_3plus2 carries only a label, revision and notes, with no reaction molblock. " +
        "p05.paper.json therefore keeps templates: [] and this reaction keeps template_ref: null instead of " +
        "inventing a structure.",
      field_path: "template_ref",
      evidence_ids: [evidenceId],
      rule_version: RULE_VERSION,
    },
  ];
  for (const flagId of v1Flags ?? []) {
    if (flagId === "flag_yield_nr") {
      flags.push({
        flag_id: "flag_outcome_not_reported",
        code: "OUTCOME_NOT_REPORTED",
        severity: "warning",
        message:
          "Entry 10 records 'n.r.' in 产率. The verbatim raw text and operator are preserved; " +
          "no yield value is invented and n.r. is never turned into 0.",
        field_path: "outcomes[0].yield",
        evidence_ids: [evidenceId],
        rule_version: RULE_VERSION,
      });
    } else if (flagId === "flag_reagents_unparsed") {
      flags.push({
        flag_id: "flag_reagents_unparsed",
        code: "REAGENTS_UNPARSED",
        severity: "warning",
        message:
          "The reagent cell ('4 Å molecular sieves') does not fit an unambiguous per-species equivalent pattern, " +
          "so it is kept verbatim in conditions.other and no amount or role is guessed.",
        field_path: "conditions.other",
        evidence_ids: [evidenceId],
        rule_version: RULE_VERSION,
      });
    } else {
      throw new Error(`unmapped V1 experiment flag ${flagId} on ${experiment.experimentId}`);
    }
  }
  return flags;
}

function migrateP05() {
  const baselineBytes = readFileSync(V1_PACKAGE);
  const baselineSha256 = sha256Hex(baselineBytes);
  const pkg = JSON.parse(baselineBytes.toString("utf8"));
  const outcomesByExperiment = new Map(pkg.outcomes.map((outcome) => [outcome.experimentId, outcome]));
  const evidenceById = new Map(pkg.evidence.map((evidence) => [evidence.evidenceId, evidence]));

  const reactions = pkg.experiments.map((experiment) => {
    const evidenceId = experiment.evidenceRefs[0];
    const evidence = evidenceById.get(evidenceId);
    if (!evidence) throw new Error(`missing evidence ${evidenceId}`);
    const outcome = outcomesByExperiment.get(experiment.experimentId);
    if (!outcome) throw new Error(`missing outcome for ${experiment.experimentId}`);
    const conditions = experiment.conditions;
    const reactionId = encodeReactionId({
      project_id: P05.project,
      paper_id: P05.paper,
      run_id: pkg.runId,
      experiment_id: experiment.experimentId,
    });

    const conditionFields = {
      temperature: conditions.temperature ? reported(qty(conditions.temperature), [evidenceId]) : absent([evidenceId]),
      time: conditions.time ? reported(qty(conditions.time), [evidenceId]) : absent([evidenceId]),
      concentration: conditions.concentration ? reported(qty(conditions.concentration), [evidenceId]) : absent([evidenceId]),
      atmosphere: absent([evidenceId]),
      scale: absent([evidenceId]),
      solvents: Array.isArray(conditions.solvent) && conditions.solvent.length > 0
        ? reported(conditions.solvent.map((solvent) => ({
          name: solvent.name,
          ratio: solvent.ratio ?? null,
          volume: solvent.volume ? qty(solvent.volume) : null,
        })), [evidenceId])
        : absent([evidenceId]),
      equivalents: Array.isArray(conditions.equivalents) && conditions.equivalents.length > 0
        ? reported(conditions.equivalents.map((equivalent) => ({
          participant_id: null,
          label: equivalent.species,
          amount: equivalent.amount ? qty(equivalent.amount) : null,
        })), [evidenceId])
        : absent([evidenceId]),
      catalysts: absent([evidenceId]),
      additives: absent([evidenceId]),
      other: conditions.other
        ? reported(Object.entries(conditions.other).map(([name, reportedText]) => ({
          name,
          reported_text: reportedText,
        })), [evidenceId])
        : absent([evidenceId]),
    };

    const unresolvedStructure = {
      state: "unresolved",
      value: null,
      evidence_ids: [evidenceId],
      origin: "unknown",
    };

    return {
      project_id: P05.project,
      paper_id: P05.paper,
      reaction_id: reactionId,
      schema_version: "2.0.0",
      version: 1,
      entry_label: experiment.entryLabel,
      scheme_label: null,
      template_ref: null,
      legacy: {
        paper_id: experiment.paperId,
        run_id: pkg.runId,
        experiment_id: experiment.experimentId,
        package_revision: pkg.revision,
        baseline_sha256: baselineSha256,
      },
      description: reported(experiment.notes ?? "", [evidenceId]),
      reactants: [
        {
          participant_id: "pt_substrate",
          role: "substrate",
          label: null,
          structure: clone(unresolvedStructure),
          equivalents: absent([evidenceId]),
        },
      ],
      reagents: [],
      products: [
        {
          participant_id: "pt_product",
          role: "product",
          label: null,
          structure: clone(unresolvedStructure),
          equivalents: absent([evidenceId]),
        },
      ],
      conditions: conditionFields,
      outcomes: [
        {
          outcome_id: outcome.outcomeId,
          product_id: "pt_product",
          role: "desired",
          // The source cell was parsed into a Qty (for entry 10 that Qty has
          // operator "not_reported" and raw "n.r."), so the verbatim raw text and
          // comparison operator survive migration. `Field.state: "not_reported"`
          // is reserved for fields the source does not record at all.
          yield: reported({
            measure: qty(outcome.yield.measure),
            basis: outcome.yield.basis ?? "not_reported",
            scope: outcome.yield.scope ?? "not_reported",
          }, [evidenceId]),
          selectivity: absent([evidenceId]),
        },
      ],
      evidence: [p05EvidenceRecord(evidence, experiment.entryLabel)],
      source_crops: [],
      auto_flags: p05AutoFlags(experiment, evidenceId, experiment.flags),
      checks: {
        structures: unchecked(),
        conditions: unchecked(),
        outcomes: outcome.yield.measure.operator === "not_reported"
          ? notReportedCheck("source cell records 'n.r.'; absence is verified, no value invented", [evidenceId])
          : unchecked(),
        provenance: matched(
          "seed-row anchor and package sha256 match the archived V1 baseline",
          [evidenceId],
        ),
      },
      status: "pending",
      last_decision: null,
      updated_at: T0,
    };
  });

  const paper = {
    project_id: P05.project,
    paper_id: P05.paper,
    schema_version: "2.0.0",
    title: "Nitrone [3+2] cycloaddition condition screen — public six-entry demo subset",
    // A13 of the published package is literally "[doi withheld]": the withheld
    // DOI is not resurrected here.
    doi: null,
    journal: null,
    year: null,
    corresponding_authors: [],
    sources: [
      {
        source_id: "src_workbook",
        kind: "workbook",
        label: pkg.meta.sourceFiles[0].path,
        sha256: pkg.meta.sourceFiles[0].sha256,
        media_id: null,
        page_count: 1,
      },
    ],
    // The V1 template tpl_nitrone_3plus2 has no reaction structure, and a
    // Template without molblock_v3000 cannot be represented. No molblock is
    // invented, so the migrated paper has no templates.
    templates: [],
  };

  const reactionFile = {
    project_id: P05.project,
    paper_id: P05.paper,
    schema_version: "2.0.0",
    seq: 1,
    reactions,
    proposals: [],
  };

  return { baselineBytes, baselineSha256, pkg, paper, reactions, reactionFile };
}

/* -------------------------------------------------------------------------- */
/* Synthetic main/SI paper                                                    */
/* -------------------------------------------------------------------------- */

const SYN = {
  project: "proj_synthetic",
  paper: "paper_synthetic_main_si_01",
  run: "SYN-run-01",
  packageSha256: sha256Hex("synthetic-main-si v1 review package (fixture bytes)\n"),
};

const SYN_SOURCES = [
  {
    source_id: "src_main",
    kind: "main",
    label: "synthetic-main.pdf",
    sha256: sha256Hex("chemex-v2 synthetic main-text PDF bytes\n"),
    media_id: "med_main_pdf",
    page_count: 12,
  },
  {
    source_id: "src_si",
    kind: "si",
    label: "synthetic-si.pdf",
    sha256: sha256Hex("chemex-v2 synthetic SI PDF bytes\n"),
    media_id: "med_si_pdf",
    page_count: 7,
  },
];

// Page raster used to derive source-crop pixel sizes: A4 at 144 dpi.
const PAGE_WIDTH_PX = 1190;
const PAGE_HEIGHT_PX = 1684;
const CROP_BBOX = [0.1, 0.2, 0.6, 0.45];
const CROP_WIDTH_PX = Math.round((CROP_BBOX[2] - CROP_BBOX[0]) * PAGE_WIDTH_PX); // 595
const CROP_HEIGHT_PX = Math.round((CROP_BBOX[3] - CROP_BBOX[1]) * PAGE_HEIGHT_PX); // 421

function molFromBlock(key, coordinateOrigin, sourceCropId) {
  const molecule = MOLBLOCKS[key];
  return {
    canonical_smiles: molecule.canonical_smiles,
    molblock_v3000: molecule.molblock_v3000,
    coordinate_origin: coordinateOrigin,
    source_crop_id: sourceCropId,
    depiction: {
      basis: "native",
      template_id: null,
      template_revision: null,
      aligned_molblock_v3000: null,
      rotate_quarters: 0,
      flip_x: false,
      flip_y: false,
    },
  };
}

function syntheticReactions() {
  const reactionIdS01 = encodeReactionId({
    project_id: SYN.project,
    paper_id: SYN.paper,
    run_id: SYN.run,
    experiment_id: "exp_s01",
  });
  const reactionIdS02 = encodeReactionId({
    project_id: SYN.project,
    paper_id: SYN.paper,
    run_id: SYN.run,
    experiment_id: "exp_s02",
  });

  const template = {
    template_id: "tpl_syn_alanine",
    revision: 1,
    scope_label: "synthetic scheme 1",
    role: "substrate",
    source_reaction_id: reactionIdS01,
    source_participant_id: "pt_syn_s01_substrate",
    source_crop_id: "crop_syn_s01",
    molblock_v3000: MOLBLOCKS.alanine_s.molblock_v3000,
    created_by: "actor_human_01",
    created_at: T1,
  };

  const crop = {
    crop_id: "crop_syn_s01",
    evidence_id: "ev_syn_s01",
    source_id: "src_main",
    page: 3,
    bbox: CROP_BBOX,
    media_id: "med_crop_syn_s01",
    sha256: sha256Hex("synthetic crop S01 PNG bytes\n"),
    width_px: CROP_WIDTH_PX,
    height_px: CROP_HEIGHT_PX,
  };

  const baseS01 = {
    project_id: SYN.project,
    paper_id: SYN.paper,
    reaction_id: reactionIdS01,
    schema_version: "2.0.0",
    version: 1,
    entry_label: "1",
    scheme_label: "Scheme 1",
    template_ref: "tpl_syn_alanine",
    legacy: null,
    description: reported(
      "Synthetic fixture: esterification of L-alanine (not a real published experiment).",
      ["ev_syn_s01"],
    ),
    reactants: [
      {
        participant_id: "pt_syn_s01_substrate",
        role: "substrate",
        label: "L-alanine",
        structure: reported(molFromBlock("alanine_s", "generated", "crop_syn_s01"), ["ev_syn_s01"]),
        equivalents: reported(qty({ raw: "1.0 equiv", operator: "=", value: 1, unit: "equiv" }), ["ev_syn_s01"]),
      },
    ],
    reagents: [
      {
        participant_id: "pt_syn_s01_reagent",
        role: "reagent",
        label: "methanol",
        structure: {
          state: "unresolved",
          value: null,
          evidence_ids: ["ev_syn_s01"],
          origin: "unknown",
        },
        equivalents: reported(qty({ raw: "excess", operator: null }), ["ev_syn_s01"]),
      },
    ],
    products: [
      {
        participant_id: "pt_syn_s01_product",
        role: "product",
        label: "L-alanine methyl ester",
        structure: reported(molFromBlock("alanine_methyl_ester", "generated", null), ["ev_syn_s01"]),
        equivalents: absent(["ev_syn_s01"]),
      },
    ],
    conditions: {
      temperature: reported(qty({ raw: "25", operator: "=", value: 25, unit: "°C" }), ["ev_syn_s01"]),
      time: reported(qty({ raw: "12 h", operator: "=", value: 12, unit: "h" }), ["ev_syn_s01"]),
      concentration: reported(qty({ raw: "0.1M", operator: "=", value: 0.1, unit: "mol/L" }), ["ev_syn_s01"]),
      atmosphere: reported("N2", ["ev_syn_s01"]),
      scale: absent(["ev_syn_s01"]),
      solvents: reported([{ name: "MeOH", ratio: null, volume: null }], ["ev_syn_s01"]),
      equivalents: reported(
        [{ participant_id: "pt_syn_s01_substrate", label: "L-alanine", amount: qty({ raw: "1.0 equiv", operator: "=", value: 1, unit: "equiv" }) }],
        ["ev_syn_s01"],
      ),
      catalysts: reported(["H2SO4 (cat.)"], ["ev_syn_s01"]),
      additives: absent(["ev_syn_s01"]),
      other: reported([{ name: "fixture_note", reported_text: "synthetic row, not a real experiment" }], ["ev_syn_s01"]),
    },
    outcomes: [
      {
        outcome_id: "out_syn_s01",
        product_id: "pt_syn_s01_product",
        role: "desired",
        yield: reported(
          { measure: qty({ raw: "88%", operator: "=", value: 88, unit: "%" }), basis: "isolated", scope: "single_step" },
          ["ev_syn_s01"],
        ),
        selectivity: reported(
          [{ kind: "ee", raw: "≥99% ee", ratio_parts: null, percent: 99, assignment: "S" }],
          ["ev_syn_s01"],
        ),
      },
    ],
    evidence: [
      {
        evidence_id: "ev_syn_s01",
        source_id: "src_main",
        anchor: { kind: "page", page: 3, bbox: [0.1, 0.2, 0.9, 0.6] },
        quote: "Scheme 1 (synthetic fixture text): L-alanine + MeOH, H2SO4 cat., 25 °C, 12 h, 88%.",
        entry_label: "1",
      },
    ],
    source_crops: [crop],
    auto_flags: [
      {
        flag_id: "flag_syn_page_anchor",
        code: "PAGE_ANCHOR",
        severity: "info",
        message: "page-level anchor with a legal bbox; the crop below is the rendered evidence region",
        field_path: "evidence[0].anchor",
        evidence_ids: ["ev_syn_s01"],
        rule_version: SYNTH_RULE_VERSION,
      },
    ],
    checks: ALL_CHECKED("structure and yield checked against the synthetic scheme", ["ev_syn_s01"]),
    status: "verified",
    last_decision: {
      event_id: "evt_syn_0001",
      actor_id: "actor_human_01",
      at: T1,
      tag: "structure",
      note: "structure confirmed against the scheme crop",
    },
    updated_at: T1,
  };

  const baseS02 = {
    project_id: SYN.project,
    paper_id: SYN.paper,
    reaction_id: reactionIdS02,
    schema_version: "2.0.0",
    version: 1,
    entry_label: "S2",
    scheme_label: null,
    template_ref: null,
    legacy: null,
    description: reported("Synthetic fixture: SI table row without a recorded yield.", ["ev_syn_s02"]),
    reactants: [
      {
        participant_id: "pt_syn_s02_substrate",
        role: "substrate",
        label: "(R)-butan-2-ol",
        structure: reported(molFromBlock("butan2ol_r", "generated", null), ["ev_syn_s02"]),
        equivalents: absent(["ev_syn_s02"]),
      },
    ],
    reagents: [],
    products: [
      {
        participant_id: "pt_syn_s02_product",
        role: "product",
        label: "(E)-but-2-ene",
        structure: reported(molFromBlock("but2ene_e", "generated", null), ["ev_syn_s02"]),
        equivalents: absent(["ev_syn_s02"]),
      },
    ],
    conditions: {
      temperature: absent(["ev_syn_s02"]),
      time: absent(["ev_syn_s02"]),
      concentration: absent(["ev_syn_s02"]),
      atmosphere: absent(["ev_syn_s02"]),
      scale: absent(["ev_syn_s02"]),
      solvents: absent(["ev_syn_s02"]),
      equivalents: absent(["ev_syn_s02"]),
      catalysts: absent(["ev_syn_s02"]),
      additives: absent(["ev_syn_s02"]),
      other: absent(["ev_syn_s02"]),
    },
    outcomes: [
      {
        outcome_id: "out_syn_s02",
        product_id: "pt_syn_s02_product",
        role: "desired",
        // Explicitly not reported: the SI table has no yield column entry.
        yield: absent(["ev_syn_s02"]),
        selectivity: absent(["ev_syn_s02"]),
      },
    ],
    evidence: [
      {
        evidence_id: "ev_syn_s02",
        source_id: "src_si",
        anchor: { kind: "page", page: 5, bbox: null },
        quote: "SI p.5 (synthetic fixture): table row S2, no yield recorded.",
        entry_label: "S2",
      },
    ],
    source_crops: [],
    auto_flags: [
      {
        flag_id: "flag_syn_si_not_reported",
        code: "SI_FIELD_ABSENT",
        severity: "info",
        message: "the SI table does not record a yield for this row; the field stays not_reported",
        field_path: "outcomes[0].yield",
        evidence_ids: ["ev_syn_s02"],
        rule_version: SYNTH_RULE_VERSION,
      },
    ],
    checks: { structures: unchecked(), conditions: unchecked(), outcomes: unchecked(), provenance: unchecked() },
    status: "pending",
    last_decision: null,
    updated_at: T0,
  };

  const paper = {
    project_id: SYN.project,
    paper_id: SYN.paper,
    schema_version: "2.0.0",
    title: "Synthetic main-text + SI paper (contract fixture, not a real publication)",
    doi: null,
    journal: "ChemEx fixtures",
    year: 2026,
    corresponding_authors: ["Fixture Author"],
    sources: SYN_SOURCES,
    templates: [template],
  };

  const reactionFile = {
    project_id: SYN.project,
    paper_id: SYN.paper,
    schema_version: "2.0.0",
    seq: 2,
    reactions: [baseS01, baseS02],
    proposals: [],
  };

  return { paper, reactionFile, baseS01, baseS02, template };
}

/* -------------------------------------------------------------------------- */
/* Stereo fixture                                                             */
/* -------------------------------------------------------------------------- */

function stereoReactions() {
  const project = "proj_synthetic";
  const paper = "paper_stereo_demo";
  const run = "SYN-run-STEREO";
  const build = (experimentId, entryLabel, page, substrateKey, productKey, selectivity, yieldMeasure) => {
    const evidenceId = `ev_stereo_${entryLabel}`;
    const participantPrefix = `pt_stereo_${entryLabel}`;
    return {
      project_id: project,
      paper_id: paper,
      reaction_id: encodeReactionId({ project_id: project, paper_id: paper, run_id: run, experiment_id: experimentId }),
      schema_version: "2.0.0",
      version: 1,
      entry_label: entryLabel,
      scheme_label: null,
      template_ref: null,
      legacy: null,
      description: reported(
        `Synthetic stereo fixture ${entryLabel}: R/S and E/Z must survive the V3000 round-trip.`,
        [evidenceId],
      ),
      reactants: [
        {
          participant_id: `${participantPrefix}_substrate`,
          role: "substrate",
          label: MOLBLOCKS[substrateKey].canonical_smiles,
          structure: reported(molFromBlock(substrateKey, "generated", null), [evidenceId]),
          equivalents: reported(qty({ raw: "1.0 equiv", operator: "=", value: 1, unit: "equiv" }), [evidenceId]),
        },
      ],
      reagents: [],
      products: [
        {
          participant_id: `${participantPrefix}_product`,
          role: "product",
          label: MOLBLOCKS[productKey].canonical_smiles,
          structure: reported(molFromBlock(productKey, "generated", null), [evidenceId]),
          equivalents: absent([evidenceId]),
        },
      ],
      conditions: {
        temperature: reported(qty({ raw: "0", operator: "=", value: 0, unit: "°C" }), [evidenceId]),
        time: reported(qty({ raw: "1 h", operator: "=", value: 1, unit: "h" }), [evidenceId]),
        concentration: absent([evidenceId]),
        atmosphere: absent([evidenceId]),
        scale: absent([evidenceId]),
        solvents: reported([{ name: "THF", ratio: null, volume: null }], [evidenceId]),
        equivalents: absent([evidenceId]),
        catalysts: absent([evidenceId]),
        additives: absent([evidenceId]),
        other: absent([evidenceId]),
      },
      outcomes: [
        {
          outcome_id: `out_stereo_${entryLabel}`,
          product_id: `${participantPrefix}_product`,
          role: "desired",
          yield: reported({ measure: yieldMeasure, basis: "isolated", scope: "single_step" }, [evidenceId]),
          selectivity: reported(selectivity, [evidenceId]),
        },
      ],
      evidence: [
        {
          evidence_id: evidenceId,
          source_id: "src_stereo_main",
          anchor: { kind: "page", page, bbox: null },
          quote: `Synthetic stereo fixture ${entryLabel}: wedge/dash and E/Z labels transcribed from the scheme.`,
          entry_label: entryLabel,
        },
      ],
      source_crops: [],
      auto_flags: [],
      checks: { structures: unchecked(), conditions: unchecked(), outcomes: unchecked(), provenance: unchecked() },
      status: "pending",
      last_decision: null,
      updated_at: T0,
    };
  };

  return {
    project_id: project,
    paper_id: paper,
    schema_version: "2.0.0",
    seq: 1,
    reactions: [
      build(
        "exp_stereo_r_ez",
        "S1",
        2,
        "butan2ol_r",
        "but2ene_e",
        [{ kind: "er", raw: "96:4 er", ratio_parts: [96, 4], percent: null, assignment: "R" }],
        qty({ raw: "72%", operator: "=", value: 72, unit: "%" }),
      ),
      build(
        "exp_stereo_z_ee",
        "S2",
        3,
        "hex2ene_z",
        "alanine_s",
        [{ kind: "ee", raw: "92% ee", ratio_parts: null, percent: 92, assignment: "S" }],
        qty({ raw: "65%", operator: "=", value: 65, unit: "%" }),
      ),
    ],
    proposals: [],
  };
}

/* -------------------------------------------------------------------------- */
/* Quantified-yield fixture                                                   */
/* -------------------------------------------------------------------------- */

function quantifiedYieldReactions() {
  const project = "proj_synthetic";
  const paper = "paper_quant_yields";
  const run = "SYN-run-QUANT";
  const build = (experimentId, entryLabel, evidence, quote, yieldField, selectivity) => {
    const evidenceId = `ev_quant_${entryLabel}`;
    const participantPrefix = `pt_quant_${entryLabel}`;
    return {
      project_id: project,
      paper_id: paper,
      reaction_id: encodeReactionId({ project_id: project, paper_id: paper, run_id: run, experiment_id: experimentId }),
      schema_version: "2.0.0",
      version: 1,
      entry_label: entryLabel,
      scheme_label: null,
      template_ref: null,
      legacy: null,
      description: reported(`Qualified-yield golden sample ${entryLabel}.`, [evidenceId]),
      reactants: [
        {
          participant_id: `${participantPrefix}_substrate`,
          role: "substrate",
          label: "nitrone 3+2 substrate (structure not imported)",
          structure: { state: "unresolved", value: null, evidence_ids: [evidenceId], origin: "unknown" },
          equivalents: absent([evidenceId]),
        },
      ],
      reagents: [],
      products: [
        {
          participant_id: `${participantPrefix}_product`,
          role: "product",
          label: "isoxazolidine product (structure not imported)",
          structure: { state: "unresolved", value: null, evidence_ids: [evidenceId], origin: "unknown" },
          equivalents: absent([evidenceId]),
        },
      ],
      conditions: {
        temperature: absent([evidenceId]),
        time: absent([evidenceId]),
        concentration: absent([evidenceId]),
        atmosphere: absent([evidenceId]),
        scale: absent([evidenceId]),
        solvents: absent([evidenceId]),
        equivalents: absent([evidenceId]),
        catalysts: absent([evidenceId]),
        additives: absent([evidenceId]),
        other: absent([evidenceId]),
      },
      outcomes: [
        {
          outcome_id: `out_quant_${entryLabel}`,
          product_id: `${participantPrefix}_product`,
          role: "desired",
          yield: yieldField,
          selectivity,
        },
      ],
      evidence: [
        {
          evidence_id: evidenceId,
          source_id: evidence.source_id,
          anchor: evidence.anchor,
          quote,
          entry_label: entryLabel,
        },
      ],
      source_crops: [],
      auto_flags: [],
      checks: { structures: unchecked(), conditions: unchecked(), outcomes: unchecked(), provenance: unchecked() },
      status: "pending",
      last_decision: null,
      updated_at: T0,
    };
  };

  return {
    project_id: project,
    paper_id: paper,
    schema_version: "2.0.0",
    seq: 1,
    reactions: [
      // Real cell: the p05 source workbook, Sheet1!I11 (entry 8, outside the
      // published six-entry subset) literally reads "<10%".
      build(
        "exp_quant_lt10",
        "Q1",
        { source_id: "src_workbook", anchor: { kind: "seed_row", sheet: "Sheet1", row: 11, cell: "I11" } },
        'Sheet1!I11 = "<10%" (entry 8, outside the published six-entry subset): bounded yield, never 10.',
        reported(
          { measure: qty({ raw: "<10%", operator: "<", value: 10, unit: "%" }), basis: "nmr", scope: "single_step" },
          ["ev_quant_Q1"],
        ),
        absent(["ev_quant_Q1"]),
      ),
      // Synthetic: a yield with a dr qualifier in the same cell.
      build(
        "exp_quant_dr",
        "Q2",
        { source_id: "src_synthetic", anchor: { kind: "unresolved", source_label: "synthetic quantified-yield sample" } },
        '"42% (dr 3:1)" — synthetic sample: the number and the dr qualifier are kept separately.',
        reported(
          { measure: qty({ raw: "42% (dr 3:1)", operator: "=", value: 42, unit: "%" }), basis: "isolated", scope: "single_step" },
          ["ev_quant_Q2"],
        ),
        reported(
          [{ kind: "dr", raw: "3:1", ratio_parts: [3, 1], percent: null, assignment: null }],
          ["ev_quant_Q2"],
        ),
      ),
      // Real cell: Sheet1!J13 (entry 10) literally reads "n.r.".
      build(
        "exp_quant_nr",
        "Q3",
        { source_id: "src_workbook", anchor: { kind: "seed_row", sheet: "Sheet1", row: 13, cell: "J13" } },
        'Sheet1!J13 = "n.r." (entry 10): explicit non-report, raw text preserved and no value invented.',
        reported(
          {
            measure: qty({ raw: "n.r.", operator: "not_reported" }),
            basis: "not_reported",
            scope: "not_reported",
          },
          ["ev_quant_Q3"],
        ),
        absent(["ev_quant_Q3"]),
      ),
    ],
    proposals: [],
  };
}

/* -------------------------------------------------------------------------- */
/* p05 patch with a broken version chain                                      */
/* -------------------------------------------------------------------------- */

function p05Patch(p05, snapshotSha256) {
  const base = clone(p05.reactions[0]); // exp_10, version 1, pending
  const verified = clone(base);
  verified.version = 2;
  verified.status = "verified";
  verified.checks = ALL_CHECKED("verified from the seed row by the reviewer", ["ev_row13"]);
  verified.last_decision = {
    event_id: "evt_p05_0101",
    actor_id: "actor_human_01",
    at: T1,
    tag: "other",
    note: "verified against seed row 13",
  };
  verified.updated_at = T1;

  // Deliberate gap: this event starts from version 3 although the replay chain
  // after event 1 expects base_version 2.
  const verifiedV3 = clone(base);
  verifiedV3.version = 3;
  verifiedV3.status = "verified";
  verifiedV3.checks = ALL_CHECKED("verified from the seed row by the reviewer", ["ev_row13"]);
  verifiedV3.last_decision = clone(verified.last_decision);
  verifiedV3.updated_at = T1;

  const flaggedV4 = clone(verifiedV3);
  flaggedV4.version = 4;
  flaggedV4.status = "flagged";
  flaggedV4.last_decision = {
    event_id: "evt_p05_0102",
    actor_id: "actor_human_01",
    at: T1,
    tag: "outcome",
    note: "yield basis is not stated by the source",
  };

  const baseSha = p05.baselineSha256;
  const eventOne = {
    project_id: P05.project,
    paper_id: P05.paper,
    reaction_id: base.reaction_id,
    event_id: "evt_p05_0101",
    client_op_id: "op_p05_0101",
    actor: { actor_id: "actor_human_01", display_name: "Reviewer One" },
    created_at: T1,
    base_version: 1,
    next_version: 2,
    baseline_sha256: baseSha,
    operation: { kind: "verify", checks: clone(verified.checks) },
    before: base,
    after: verified,
    template_added: null,
  };

  const eventTwo = {
    project_id: P05.project,
    paper_id: P05.paper,
    reaction_id: base.reaction_id,
    event_id: "evt_p05_0102",
    client_op_id: "op_p05_0102",
    actor: { actor_id: "actor_human_02", display_name: "Reviewer Two" },
    created_at: T1,
    base_version: 3,
    next_version: 4,
    baseline_sha256: baseSha,
    operation: { kind: "flag", tag: "outcome", note: "yield basis is not stated by the source" },
    before: verifiedV3,
    after: flaggedV4,
    template_added: null,
  };

  const patch = {
    project_id: P05.project,
    paper_id: P05.paper,
    schema_version: "2.0.0",
    patch_id: "patch_p05_conflict_0001",
    publication_id: "pub_p05_0001",
    paper_snapshot_sha256: snapshotSha256,
    exported_at: T1,
    events: [eventOne, eventTwo],
  };

  return { patch, eventOne, eventTwo };
}

/* -------------------------------------------------------------------------- */
/* Journal chain (synthetic paper)                                            */
/* -------------------------------------------------------------------------- */

function journalChain(synthetic) {
  const { paper, baseS01, baseS02, template } = synthetic;
  const verifiedS01 = clone(baseS01);
  verifiedS01.version = 2;
  verifiedS01.status = "verified";
  verifiedS01.checks = ALL_CHECKED("structure and yield checked against the synthetic scheme", ["ev_syn_s01"]);
  verifiedS01.last_decision = {
    event_id: "evt_syn_0101",
    actor_id: "actor_human_01",
    at: T1,
    tag: "structure",
    note: "structure confirmed against the scheme crop",
  };
  verifiedS01.updated_at = T1;

  const flaggedS01 = clone(verifiedS01);
  flaggedS01.version = 3;
  flaggedS01.status = "flagged";
  flaggedS01.last_decision = {
    event_id: "evt_syn_0102",
    actor_id: "actor_human_02",
    at: T1,
    tag: "outcome",
    note: "yield basis is unstated in the synthetic SI",
  };

  const reviewEvent = {
    project_id: SYN.project,
    paper_id: SYN.paper,
    reaction_id: baseS01.reaction_id,
    event_id: "evt_syn_0101",
    client_op_id: "op_syn_0101",
    actor: { actor_id: "actor_human_01", display_name: "Reviewer One" },
    created_at: T1,
    base_version: 1,
    next_version: 2,
    baseline_sha256: SYN.packageSha256,
    operation: { kind: "verify", checks: clone(verifiedS01.checks) },
    before: baseS01,
    after: verifiedS01,
    template_added: template,
  };

  const patchEvent = {
    project_id: SYN.project,
    paper_id: SYN.paper,
    reaction_id: baseS01.reaction_id,
    event_id: "evt_syn_0102",
    client_op_id: "op_syn_0102",
    actor: { actor_id: "actor_human_02", display_name: "Reviewer Two" },
    created_at: T1,
    base_version: 2,
    next_version: 3,
    baseline_sha256: SYN.packageSha256,
    operation: { kind: "flag", tag: "outcome", note: "yield basis is unstated in the synthetic SI" },
    before: verifiedS01,
    after: flaggedS01,
    template_added: null,
  };

  const bodies = [
    {
      kind: "ingest",
      payload: {
        import_id: "import_syn_0001",
        package_sha256: SYN.packageSha256,
        paper,
        candidates: [baseS01],
      },
    },
    { kind: "review", payload: reviewEvent },
    { kind: "apply_patch", patch_id: "patch_syn_0001", events: [patchEvent] },
  ];

  let previous = null;
  const lines = bodies.map((body, index) => {
    const line = {
      project_id: SYN.project,
      paper_id: SYN.paper,
      schema_version: "2.0.0",
      seq: index + 1,
      previous_sha256: previous,
      line_sha256: "",
      created_at: index === 0 ? T0 : T1,
      body,
    };
    line.line_sha256 = journalLineHash(line);
    previous = line.line_sha256;
    return line;
  });

  const samples = [
    {
      name: "rfc8785-numbers",
      value: { numbers: [333333333.33333329, 1e30, 4.5, 2e-3, 1e-27] },
    },
    {
      name: "utf16-sorting-and-surrogate-pairs",
      value: { b: 1, A: 2, a: 3, "😀": 4, "～": 5, "中": 6 },
    },
    {
      name: "string-escaping",
      value: { text: "héllo 中文 😀 \"q\" \\ \u0001\u001f", control: "\b\t\n\f\r" },
    },
    {
      name: "nested-mixed",
      value: { z: [null, true, false, 0, -0, 1e-7, 1e21], nested: { y: [], x: {} } },
    },
  ].map(({ name, value }) => {
    const text = canonicalJson(value);
    return { name, value, canonical_text: text, canonical_sha256: sha256Hex(text) };
  });

  const expected = {
    schema_version: "2.0.0",
    journal: {
      line_sha256: lines.map((line) => line.line_sha256),
      body_sha256: lines.map((line) => sha256Hex(canonicalJson(line.body))),
      previous_sha256: lines.map((line) => line.previous_sha256),
      last_line_sha256: lines[lines.length - 1].line_sha256,
    },
    samples,
  };

  return { lines, expected };
}

/* -------------------------------------------------------------------------- */
/* Build                                                                      */
/* -------------------------------------------------------------------------- */

function main() {
  const p05 = migrateP05();

  // Byte-for-byte V1 baseline copy (the migration test compares the bytes).
  copyFileSync(V1_PACKAGE, join(FIXTURES, "p05.baseline.review-package.json"));
  const baselineCopyBytes = readFileSync(join(FIXTURES, "p05.baseline.review-package.json"));
  if (sha256Hex(baselineCopyBytes) !== p05.baselineSha256) {
    throw new Error("baseline copy is not byte-identical to the V1 package");
  }

  validatePaper(p05.paper);
  writeJson("p05.paper.json", p05.paper);
  validateReactionFile(p05.reactionFile);
  const p05ReactionsWritten = writeJson("p05.reactions.json", p05.reactionFile);

  const synthetic = syntheticReactions();
  validatePaper(synthetic.paper);
  writeJson("synthetic-main-si.paper.json", synthetic.paper);
  validateReactionFile(synthetic.reactionFile);
  writeJson("synthetic-main-si.reactions.json", synthetic.reactionFile);

  const stereo = stereoReactions();
  validateReactionFile(stereo);
  writeJson("stereo.reactions.json", stereo);

  const quantified = quantifiedYieldReactions();
  validateReactionFile(quantified);
  writeJson("quantified-yields.reactions.json", quantified);

  const { patch, eventOne } = p05Patch(p05, p05ReactionsWritten.sha256);
  validatePatch(patch); // each event is internally consistent
  let conflictDetected = false;
  try {
    validatePatchSequence(patch, 1);
  } catch (error) {
    if (error.code !== "patch_conflict") throw error;
    conflictDetected = true;
  }
  if (!conflictDetected) throw new Error("patch-conflict.json must be rejected by validatePatchSequence");
  validatePatchSequence({ ...patch, events: [eventOne] }, 1); // the prefix replayed from version 1 is legal
  writeJson("patch-conflict.json", patch);

  const journal = journalChain(synthetic);
  validateJournalChain(journal.lines);
  writeJson("journal-chain.json", journal.lines);
  writeJson("journal-chain.expected.json", journal.expected);

  // Print a deterministic summary (also used as build provenance in the report).
  for (const entry of written) {
    console.log(`${entry.sha256}  ${String(entry.bytes).padStart(7)} B  fixtures/${entry.name}`);
  }
  console.log(`p05 baseline sha256 (V1 package bytes): ${p05.baselineSha256}`);
  console.log(`journal last_line_sha256: ${journal.expected.journal.last_line_sha256}`);
  for (const sample of journal.expected.samples) {
    console.log(`sample ${sample.name}: ${sample.canonical_sha256}`);
  }
}

main();
