#!/usr/bin/env node
/**
 * ChemEx v0.2.0 — deterministic builder for `contracts/v2/schemas/*.schema.json`
 * and `contracts/v2/schema-manifest.json`.
 *
 * Every schema is Draft 2020-12 with `additionalProperties: false` and every
 * contract field listed in `required` (the frozen types have no optional members;
 * nullable members use `type: [..., "null"]`). Shared shapes live in one `$defs`
 * table here and are emitted as a transitive closure per file, so the generated
 * files stay self-contained and cannot drift from each other.
 *
 * Run from the repository root:
 *   & $NODE contracts/v2/build-schemas.mjs
 */

import { mkdirSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

import { sha256Hex } from "./runtime.mjs";

const HERE = dirname(fileURLToPath(import.meta.url));
const SCHEMA_DIR = join(HERE, "schemas");

const DRAFT = "https://json-schema.org/draft/2020-12/schema";
const BASE_ID = "https://chemex.local/schemas/v2/";

const ref = (name) => ({ $ref: `#/$defs/${name}` });
const nullable = (schema) => ({ anyOf: [schema, { type: "null" }] });
const nullableRef = (name) => ({ anyOf: [{ $ref: `#/$defs/${name}` }, { type: "null" }] });

function objectSchema(properties, extra = {}) {
  return {
    type: "object",
    additionalProperties: false,
    required: Object.keys(properties),
    properties,
    ...extra,
  };
}

function arrayOf(schema) {
  return { type: "array", items: schema };
}

function field(valueSchema, requires) {
  return {
    schema: objectSchema(
      {
        state: { enum: ["reported", "not_reported", "unresolved"] },
        value: { anyOf: [valueSchema, { type: "null" }] },
        evidence_ids: arrayOf(ref("id")),
        origin: { enum: ["experiment", "template", "human", "unknown"] },
      },
      {
        allOf: [
          {
            if: { properties: { state: { const: "reported" } }, required: ["state"] },
            then: {
              properties: {
                value: valueSchema,
                evidence_ids: { minItems: 1 },
                origin: { enum: ["experiment", "template", "human"] },
              },
            },
          },
          {
            if: { properties: { state: { enum: ["not_reported", "unresolved"] } }, required: ["state"] },
            then: { properties: { value: { type: "null" } } },
          },
        ],
      },
    ),
    requires: ["id", ...requires],
  };
}

const DEFS = {
  id: {
    schema: {
      type: "string",
      minLength: 1,
      maxLength: 200,
      pattern: "^[^\\u0000-\\u001f\\u007f-\\u009f/\\\\]+$",
      not: { pattern: "^\\s|\\s$" },
    },
    requires: [],
  },
  sha256: { schema: { type: "string", pattern: "^[a-f0-9]{64}$" }, requires: [] },
  isoTime: {
    schema: { type: "string", pattern: "^\\d{4}-\\d{2}-\\d{2}T\\d{2}:\\d{2}:\\d{2}(\\.\\d{1,9})?Z$" },
    requires: [],
  },
  bbox: {
    schema: {
      type: "array",
      minItems: 4,
      maxItems: 4,
      items: { type: "number", minimum: 0, maximum: 1 },
      $comment: "runtime.mjs additionally enforces 0<=x0<x1<=1 and 0<=y0<y1<=1 (ordered corners, non-zero area)",
    },
    requires: [],
  },
  molblockV3000: {
    schema: { type: "string", minLength: 1, pattern: "V3000[\\s\\S]*M  END\\s*$" },
    requires: [],
  },
  qty: {
    schema: objectSchema(
      {
        raw: { type: "string" },
        operator: {
          anyOf: [{ enum: ["=", "<", ">", "<=", ">=", "~", "range", "not_reported"] }, { type: "null" }],
        },
        value: { type: ["number", "null"] },
        range: nullable(objectSchema({ min: { type: "number" }, max: { type: "number" } })),
        unit: { type: ["string", "null"] },
      },
      {
        allOf: [
          {
            if: { properties: { operator: { enum: ["=", "<", ">", "<=", ">=", "~"] } }, required: ["operator"] },
            then: { properties: { value: { type: "number" }, range: { type: "null" } } },
          },
          {
            if: { properties: { operator: { const: "range" } }, required: ["operator"] },
            then: { properties: { value: { type: "null" }, range: { type: "object" } } },
          },
          {
            if: { properties: { operator: { const: "not_reported" } }, required: ["operator"] },
            then: {
              properties: {
                value: { type: "null" },
                range: { type: "null" },
                unit: { type: "null" },
              },
            },
          },
          {
            if: { properties: { operator: { type: "null" } }, required: ["operator"] },
            then: { properties: { value: { type: "null" }, range: { type: "null" } } },
          },
        ],
      },
    ),
    requires: [],
  },
  depiction: {
    schema: objectSchema({
      basis: { enum: ["native", "template", "generated"] },
      template_id: nullable(ref("id")),
      template_revision: nullable({ type: "integer", minimum: 1 }),
      aligned_molblock_v3000: nullableRef("molblockV3000"),
      rotate_quarters: { type: "integer", minimum: 0, maximum: 3 },
      flip_x: { type: "boolean" },
      flip_y: { type: "boolean" },
    }),
    requires: ["id", "molblockV3000"],
  },
  mol: {
    schema: objectSchema(
      {
        canonical_smiles: nullable({ type: "string", minLength: 1 }),
        molblock_v3000: nullableRef("molblockV3000"),
        coordinate_origin: { enum: ["none", "document", "chemdraw", "ocsr", "editor", "generated"] },
        source_crop_id: nullable(ref("id")),
        depiction: ref("depiction"),
      },
      {
        not: {
          properties: { canonical_smiles: { type: "null" }, molblock_v3000: { type: "null" } },
          required: ["canonical_smiles", "molblock_v3000"],
        },
        $comment: "a Mol must carry canonical_smiles and/or molblock_v3000",
      },
    ),
    requires: ["id", "molblockV3000", "depiction"],
  },
  fieldQty: field(ref("qty"), ["qty"]),
  fieldString: field({ type: "string" }, []),
  fieldStringList: field(arrayOf({ type: "string" }), []),
  fieldMol: field(ref("mol"), ["mol"]),
  solvent: {
    schema: objectSchema({
      name: { type: "string", minLength: 1 },
      ratio: nullable({ type: "string" }),
      volume: nullableRef("qty"),
    }),
    requires: ["qty"],
  },
  equivalent: {
    schema: objectSchema({
      participant_id: nullable(ref("id")),
      label: { type: "string", minLength: 1 },
      amount: nullableRef("qty"),
    }),
    requires: ["id", "qty"],
  },
  otherEntry: {
    schema: objectSchema({
      name: { type: "string", minLength: 1 },
      reported_text: { type: "string" },
    }),
    requires: [],
  },
  fieldSolvents: field(arrayOf(ref("solvent")), ["solvent"]),
  fieldEquivalents: field(arrayOf(ref("equivalent")), ["equivalent"]),
  fieldOther: field(arrayOf(ref("otherEntry")), ["otherEntry"]),
  participant: {
    schema: objectSchema({
      participant_id: ref("id"),
      role: { enum: ["substrate", "reagent", "catalyst", "additive", "product", "byproduct", "other"] },
      label: nullable({ type: "string" }),
      structure: ref("fieldMol"),
      equivalents: ref("fieldQty"),
    }),
    requires: ["id", "fieldMol", "fieldQty"],
  },
  conditions: {
    schema: objectSchema({
      temperature: ref("fieldQty"),
      time: ref("fieldQty"),
      concentration: ref("fieldQty"),
      atmosphere: ref("fieldString"),
      scale: ref("fieldQty"),
      solvents: ref("fieldSolvents"),
      equivalents: ref("fieldEquivalents"),
      catalysts: ref("fieldStringList"),
      additives: ref("fieldStringList"),
      other: ref("fieldOther"),
    }),
    requires: ["fieldQty", "fieldString", "fieldSolvents", "fieldEquivalents", "fieldStringList", "fieldOther"],
  },
  yieldValue: {
    schema: objectSchema({
      measure: ref("qty"),
      basis: { enum: ["isolated", "nmr", "crude", "lcms", "unknown", "not_reported"] },
      scope: { enum: ["single_step", "sequence", "global", "not_reported"] },
    }),
    requires: ["qty"],
  },
  selectivityEntry: {
    schema: objectSchema({
      kind: { enum: ["dr", "ee", "rr", "er", "other"] },
      raw: { type: "string", minLength: 1 },
      ratio_parts: nullable({ type: "array", minItems: 2, items: { type: "number" } }),
      percent: nullable({ type: "number", minimum: 0, maximum: 100 }),
      assignment: nullable({ type: "string" }),
    }),
    requires: [],
  },
  fieldYield: field(ref("yieldValue"), ["yieldValue"]),
  fieldSelectivity: field(arrayOf(ref("selectivityEntry")), ["selectivityEntry"]),
  outcome: {
    schema: objectSchema({
      outcome_id: ref("id"),
      product_id: nullable(ref("id")),
      role: { enum: ["desired", "competing", "side", "unassigned"] },
      yield: ref("fieldYield"),
      selectivity: ref("fieldSelectivity"),
    }),
    requires: ["id", "fieldYield", "fieldSelectivity"],
  },
  autoFlag: {
    schema: objectSchema({
      flag_id: ref("id"),
      code: { type: "string", pattern: "^[A-Z][A-Z0-9_]*$" },
      severity: { enum: ["info", "warning", "error"] },
      message: { type: "string" },
      field_path: nullable({ type: "string" }),
      evidence_ids: arrayOf(ref("id")),
      rule_version: { type: "string", minLength: 1 },
    }),
    requires: ["id"],
  },
  check: {
    schema: objectSchema({
      result: { enum: ["unchecked", "matched", "not_reported", "needs_fix"] },
      evidence_ids: arrayOf(ref("id")),
      reason: nullable({ type: "string" }),
    }),
    requires: ["id"],
  },
  checks: {
    schema: objectSchema({
      structures: ref("check"),
      conditions: ref("check"),
      outcomes: ref("check"),
      provenance: ref("check"),
    }),
    requires: ["check"],
  },
  anchorPage: {
    schema: objectSchema({
      kind: { const: "page" },
      page: { type: "integer", minimum: 1 },
      bbox: nullableRef("bbox"),
    }),
    requires: ["bbox"],
  },
  anchorSeedRow: {
    schema: objectSchema({
      kind: { const: "seed_row" },
      sheet: { type: "string", minLength: 1 },
      row: { type: "integer", minimum: 1 },
      cell: nullable({ type: "string" }),
    }),
    requires: [],
  },
  anchorUnresolved: {
    schema: objectSchema({
      kind: { const: "unresolved" },
      source_label: { type: "string", minLength: 1 },
    }),
    requires: [],
  },
  evidence: {
    schema: objectSchema({
      evidence_id: ref("id"),
      source_id: nullable(ref("id")),
      anchor: {
        oneOf: [ref("anchorPage"), ref("anchorSeedRow"), ref("anchorUnresolved")],
      },
      quote: nullable({ type: "string" }),
      entry_label: nullable({ type: "string" }),
    }),
    requires: ["id", "anchorPage", "anchorSeedRow", "anchorUnresolved"],
  },
  sourceCrop: {
    schema: objectSchema({
      crop_id: ref("id"),
      evidence_id: ref("id"),
      source_id: ref("id"),
      page: { type: "integer", minimum: 1 },
      bbox: ref("bbox"),
      media_id: ref("id"),
      sha256: ref("sha256"),
      width_px: { type: "integer", minimum: 1 },
      height_px: { type: "integer", minimum: 1 },
    }),
    requires: ["id", "bbox", "sha256"],
  },
  source: {
    schema: objectSchema({
      source_id: ref("id"),
      kind: { enum: ["main", "si", "workbook", "figure", "other"] },
      label: { type: "string" },
      sha256: nullableRef("sha256"),
      media_id: nullable(ref("id")),
      page_count: nullable({ type: "integer", minimum: 1 }),
    }),
    requires: ["id", "sha256"],
  },
  template: {
    schema: objectSchema({
      template_id: ref("id"),
      revision: { type: "integer", minimum: 1 },
      scope_label: { type: "string", minLength: 1 },
      role: { enum: ["substrate", "reagent", "catalyst", "additive", "product", "byproduct", "other"] },
      source_reaction_id: ref("id"),
      source_participant_id: ref("id"),
      source_crop_id: ref("id"),
      molblock_v3000: ref("molblockV3000"),
      created_by: ref("id"),
      created_at: ref("isoTime"),
    }),
    requires: ["id", "molblockV3000", "isoTime"],
  },
  legacy: {
    schema: objectSchema({
      paper_id: ref("id"),
      run_id: ref("id"),
      experiment_id: ref("id"),
      package_revision: { type: "integer", minimum: 1 },
      baseline_sha256: ref("sha256"),
    }),
    requires: ["id", "sha256"],
  },
  lastDecision: {
    schema: objectSchema({
      event_id: ref("id"),
      actor_id: ref("id"),
      at: ref("isoTime"),
      tag: {
        anyOf: [
          { enum: ["structure", "conditions", "outcome", "evidence", "out_of_scope", "other"] },
          { type: "null" },
        ],
      },
      note: nullable({ type: "string" }),
    }),
    requires: ["id", "isoTime"],
  },
  reaction: {
    schema: objectSchema({
      project_id: ref("id"),
      paper_id: ref("id"),
      reaction_id: ref("id"),
      schema_version: { const: "2.0.0" },
      version: { type: "integer", minimum: 1 },
      entry_label: { type: "string" },
      scheme_label: nullable({ type: "string" }),
      template_ref: nullable(ref("id")),
      legacy: nullableRef("legacy"),
      description: ref("fieldString"),
      reactants: arrayOf(ref("participant")),
      reagents: arrayOf(ref("participant")),
      products: arrayOf(ref("participant")),
      conditions: ref("conditions"),
      outcomes: arrayOf(ref("outcome")),
      evidence: arrayOf(ref("evidence")),
      source_crops: arrayOf(ref("sourceCrop")),
      auto_flags: arrayOf(ref("autoFlag")),
      checks: ref("checks"),
      status: { enum: ["pending", "verified", "flagged", "rejected"] },
      last_decision: nullableRef("lastDecision"),
      updated_at: ref("isoTime"),
    }),
    requires: [
      "id", "legacy", "fieldString", "participant", "conditions", "outcome", "evidence",
      "sourceCrop", "autoFlag", "checks", "lastDecision", "isoTime",
    ],
  },
  project: {
    schema: objectSchema({
      schema_version: { const: "2.0.0" },
      project_id: ref("id"),
      title: { type: "string" },
      description: { type: "string" },
      created_at: ref("isoTime"),
    }),
    requires: ["id", "isoTime"],
  },
  paper: {
    schema: objectSchema({
      project_id: ref("id"),
      paper_id: ref("id"),
      schema_version: { const: "2.0.0" },
      title: { type: "string" },
      doi: nullable({ type: "string" }),
      journal: nullable({ type: "string" }),
      year: nullable({ type: "integer", minimum: 1 }),
      corresponding_authors: arrayOf({ type: "string" }),
      sources: arrayOf(ref("source")),
      templates: arrayOf(ref("template")),
    }),
    requires: ["id", "source", "template"],
  },
  actor: {
    schema: objectSchema({
      actor_id: ref("id"),
      display_name: { type: "string", minLength: 1 },
    }),
    requires: ["id"],
  },
  edit: {
    schema: {
      oneOf: [
        objectSchema({ kind: { const: "description" }, value: ref("fieldString") }),
        objectSchema({ kind: { const: "conditions" }, value: ref("conditions") }),
        objectSchema({ kind: { const: "outcomes" }, value: arrayOf(ref("outcome")) }),
        objectSchema({
          kind: { const: "participants" },
          reactants: arrayOf(ref("participant")),
          reagents: arrayOf(ref("participant")),
          products: arrayOf(ref("participant")),
        }),
        objectSchema({ kind: { const: "structure" }, participant_id: ref("id"), value: ref("fieldMol") }),
        objectSchema({ kind: { const: "pose" }, participant_id: ref("id"), value: ref("depiction") }),
        objectSchema({ kind: { const: "checks" }, value: ref("checks") }),
      ],
    },
    requires: ["fieldString", "conditions", "outcome", "participant", "fieldMol", "depiction", "checks"],
  },
  operation: {
    schema: {
      oneOf: [
        objectSchema(
          {
            kind: { const: "edit" },
            changes: { type: "array", minItems: 1, items: ref("edit") },
            note: nullable({ type: "string" }),
          },
        ),
        objectSchema({ kind: { const: "verify" }, checks: ref("checks") }),
        objectSchema({
          kind: { const: "flag" },
          tag: { enum: ["structure", "conditions", "outcome", "evidence", "out_of_scope", "other"] },
          note: nullable({ type: "string" }),
        }),
        objectSchema({
          kind: { const: "reject" },
          tag: { enum: ["structure", "conditions", "outcome", "evidence", "out_of_scope", "other"] },
          note: { type: "string", minLength: 1 },
        }),
        objectSchema({ kind: { const: "undo" }, target_event_id: ref("id") }),
        objectSchema({ kind: { const: "adopt_proposal" }, proposal_id: ref("id") }),
        objectSchema({
          kind: { const: "set_template" },
          participant_id: ref("id"),
          crop_id: ref("id"),
          scope_label: { type: "string", minLength: 1 },
        }),
      ],
    },
    requires: ["edit", "checks", "id"],
  },
  claim: {
    schema: objectSchema({
      project_id: ref("id"),
      paper_id: ref("id"),
      claim_id: ref("id"),
      actor_id: ref("id"),
      expires_at: ref("isoTime"),
    }),
    requires: ["id", "isoTime"],
  },
  reviewCommand: {
    schema: objectSchema({
      project_id: ref("id"),
      paper_id: ref("id"),
      reaction_id: ref("id"),
      client_op_id: ref("id"),
      claim_id: { type: "string", minLength: 1 },
      expected_version: { type: "integer", minimum: 1 },
      operation: ref("operation"),
    }),
    requires: ["id", "operation"],
  },
  reviewEvent: {
    schema: objectSchema(
      {
        project_id: ref("id"),
        paper_id: ref("id"),
        reaction_id: ref("id"),
        event_id: ref("id"),
        client_op_id: ref("id"),
        actor: ref("actor"),
        created_at: ref("isoTime"),
        base_version: { type: "integer", minimum: 1 },
        next_version: { type: "integer", minimum: 2 },
        baseline_sha256: nullableRef("sha256"),
        operation: ref("operation"),
        before: ref("reaction"),
        after: ref("reaction"),
        template_added: nullableRef("template"),
      },
      {
        $comment: "runtime.mjs additionally enforces next_version === base_version + 1, before.version === base_version, " +
          "after.version === next_version and the status implied by the operation kind",
      },
    ),
    requires: [
      "id", "actor", "isoTime", "sha256", "operation", "reaction", "template",
    ],
  },
  baselineImport: {
    schema: objectSchema({
      import_id: ref("id"),
      package_sha256: ref("sha256"),
      paper: ref("paper"),
      candidates: arrayOf(ref("reaction")),
    }),
    requires: ["id", "sha256", "paper", "reaction"],
  },
  patch: {
    schema: objectSchema({
      project_id: ref("id"),
      paper_id: ref("id"),
      schema_version: { const: "2.0.0" },
      patch_id: ref("id"),
      publication_id: ref("id"),
      paper_snapshot_sha256: ref("sha256"),
      exported_at: ref("isoTime"),
      events: { type: "array", minItems: 1, items: ref("reviewEvent") },
    }),
    requires: ["id", "sha256", "isoTime", "reviewEvent"],
  },
  journalPayload: {
    schema: {
      oneOf: [
        objectSchema({ kind: { const: "ingest" }, payload: ref("baselineImport") }),
        objectSchema({ kind: { const: "review" }, payload: ref("reviewEvent") }),
        objectSchema({
          kind: { const: "apply_patch" },
          patch_id: ref("id"),
          events: { type: "array", minItems: 1, items: ref("reviewEvent") },
        }),
      ],
    },
    requires: ["baselineImport", "reviewEvent", "id"],
  },
  journalLine: {
    schema: objectSchema({
      project_id: ref("id"),
      paper_id: ref("id"),
      schema_version: { const: "2.0.0" },
      seq: { type: "integer", minimum: 1 },
      previous_sha256: nullableRef("sha256"),
      line_sha256: ref("sha256"),
      created_at: ref("isoTime"),
      body: ref("journalPayload"),
    }),
    requires: ["id", "sha256", "isoTime", "journalPayload"],
  },
  page: {
    schema: objectSchema({
      items: { type: "array" },
      next_cursor: nullable({ type: "string" }),
    }),
    requires: [],
  },
  errorBody: {
    schema: objectSchema({
      code: {
        enum: [
          "version_conflict", "claim_held", "claim_expired", "claim_required", "not_found",
          "invalid_payload", "import_conflict", "patch_conflict", "unsupported", "provider_unavailable",
        ],
      },
      message: { type: "string" },
      current_version: nullable({ type: "integer", minimum: 1 }),
      claim_expires_at: nullableRef("isoTime"),
      conflict_event_ids: arrayOf(ref("id")),
    }),
    requires: ["id", "isoTime"],
  },
  apiError: {
    schema: objectSchema({
      ok: { const: false },
      error: ref("errorBody"),
    }),
    requires: ["errorBody"],
  },
  session: {
    schema: objectSchema({
      actor: ref("actor"),
      mode: { enum: ["local", "cloud"] },
      capabilities: objectSchema({
        workspace_write: { type: "boolean" },
        review: { type: "boolean" },
        native_clipboard: { type: "boolean" },
        ocsr: { type: "boolean" },
        export_patch: { type: "boolean" },
        publish: { type: "boolean" },
      }),
    }),
    requires: ["actor"],
  },
  importResult: {
    schema: objectSchema({
      import_id: ref("id"),
      paper_id: ref("id"),
      seq: { type: "integer", minimum: 1 },
    }),
    requires: ["id"],
  },
  apiImportResult: {
    schema: objectSchema({
      ok: { const: true },
      value: ref("importResult"),
    }),
    requires: ["importResult"],
  },
  renderRequest: {
    schema: objectSchema({
      project_id: ref("id"),
      paper_id: ref("id"),
      structure: ref("mol"),
      alignment: nullable(objectSchema({
        template_id: ref("id"),
        template_revision: { type: "integer", minimum: 1 },
      })),
      width: { type: "integer", minimum: 1 },
      height: { type: "integer", minimum: 1 },
    }),
    requires: ["id", "mol"],
  },
  renderResult: {
    schema: objectSchema({
      svg: { type: "string", minLength: 1 },
      depiction: ref("depiction"),
      alignment: { enum: ["native", "aligned", "generated", "no_match", "ambiguous", "timed_out"] },
      matched_atoms: arrayOf({ type: "array", minItems: 2, maxItems: 2, items: { type: "integer", minimum: 0 } }),
    }),
    requires: ["depiction"],
  },
  structureCandidate: {
    schema: objectSchema({
      structure: ref("mol"),
      provider: { enum: ["molscribe", "indigo", "rdkit"] },
      input_sha256: ref("sha256"),
      confidence: nullable({ type: "number", minimum: 0, maximum: 1 }),
      warnings: arrayOf({ type: "string" }),
    }),
    requires: ["mol", "sha256"],
  },
  publishCommitPaper: {
    schema: objectSchema({
      paper: ref("paper"),
      reactions: arrayOf(ref("reaction")),
      seq: { type: "integer", minimum: 1 },
      paper_snapshot_sha256: ref("sha256"),
      media_ids: arrayOf(ref("id")),
    }),
    requires: ["paper", "reaction", "sha256", "id"],
  },
  publishCommit: {
    schema: objectSchema({
      publication_id: ref("id"),
      project: ref("project"),
      papers: { type: "array", minItems: 1, items: ref("publishCommitPaper") },
    }),
    requires: ["id", "project", "publishCommitPaper"],
  },
  publishCommitResult: {
    schema: objectSchema({
      publication_id: ref("id"),
      committed_at: ref("isoTime"),
    }),
    requires: ["id", "isoTime"],
  },
};

/* -------------------------------------------------------------------------- */
/* Emission                                                                   */
/* -------------------------------------------------------------------------- */

const FILES = [
  {
    file: "schemas/model.reaction.schema.json",
    root: "reaction",
    title: "ChemEx v2 Reaction",
    description: "One experiment of one paper: participants, conditions, outcomes, evidence, review status.",
  },
  {
    file: "schemas/model.paper.schema.json",
    root: "paper",
    title: "ChemEx v2 Paper",
    description: "Paper metadata with its sources (main/SI/workbook) and user-created depiction templates.",
  },
  {
    file: "schemas/model.review-event.schema.json",
    root: "reviewEvent",
    title: "ChemEx v2 ReviewEvent",
    description: "One committed review decision: base/next version, operation, and the reaction before/after.",
  },
  {
    file: "schemas/model.patch.schema.json",
    root: "patch",
    title: "ChemEx v2 Patch",
    description: "Paper-level publication patch: exported event list bound to a published snapshot.",
  },
  {
    file: "schemas/model.journal-line.schema.json",
    root: "journalLine",
    title: "ChemEx v2 JournalLine",
    description: "One append-only journal line; line_sha256 chains to previous_sha256.",
  },
  {
    file: "schemas/api.session.schema.json",
    root: "session",
    title: "ChemEx v2 Session",
    description: "GET /api/v2/session: acting identity, mode and capability flags.",
  },
  {
    file: "schemas/api.page.schema.json",
    root: "page",
    title: "ChemEx v2 Page",
    description: "Cursor page envelope {items,next_cursor}; items are typed per endpoint.",
  },
  {
    file: "schemas/api.error.schema.json",
    root: "apiError",
    title: "ChemEx v2 error response",
    description: "{ok:false,error:{code,message,current_version,claim_expires_at,conflict_event_ids}}; irrelevant fields are null.",
  },
  {
    file: "schemas/api.review-command.schema.json",
    root: "reviewCommand",
    title: "ChemEx v2 ReviewCommand",
    description: "POST X/review request body: claim_id, expected_version, client_op_id and one frozen operation.",
  },
  {
    file: "schemas/api.import-result.schema.json",
    root: "apiImportResult",
    title: "ChemEx v2 import result",
    description: "POST P/imports success envelope {ok:true,value:{import_id,paper_id,seq}}.",
  },
  {
    file: "schemas/api.render-request.schema.json",
    root: "renderRequest",
    title: "ChemEx v2 render request",
    description: "POST /chem/render request body.",
  },
  {
    file: "schemas/api.render-result.schema.json",
    root: "renderResult",
    title: "ChemEx v2 render result",
    description: "POST /chem/render result: SVG, depiction and alignment outcome.",
  },
  {
    file: "schemas/api.structure-candidate.schema.json",
    root: "structureCandidate",
    title: "ChemEx v2 structure candidate",
    description: "OCSR / clipboard parse candidate with provider provenance and confidence.",
  },
  {
    file: "schemas/api.publish-commit.schema.json",
    root: "publishCommit",
    title: "ChemEx v2 publication commit",
    description: "POST /publications/{id}/commit request body; $defs.publishCommitResult is the response value.",
  },
];

function closure(names) {
  const seen = new Set();
  const visit = (name) => {
    if (seen.has(name)) return;
    const def = DEFS[name];
    if (!def) throw new Error(`unknown $defs entry ${name}`);
    seen.add(name);
    for (const dependency of def.requires) visit(dependency);
  };
  for (const name of names) visit(name);
  return [...seen].sort();
}

function emit() {
  mkdirSync(SCHEMA_DIR, { recursive: true });
  const manifest = [];
  for (const definition of FILES) {
    const rootDef = DEFS[definition.root];
    const rootSchema = JSON.parse(JSON.stringify(rootDef.schema));
    const defNames = closure(rootDef.requires).filter((name) => name !== definition.root);
    const schemaFile = {
      $schema: DRAFT,
      $id: `${BASE_ID}${definition.file.replace(/^schemas\//, "")}`,
      title: definition.title,
      description: definition.description,
      ...rootSchema,
    };
    if (defNames.length > 0) {
      schemaFile.$defs = {};
      for (const name of defNames) schemaFile.$defs[name] = JSON.parse(JSON.stringify(DEFS[name].schema));
    }
    if (definition.root === "publishCommit") {
      schemaFile.$defs = schemaFile.$defs ?? {};
      schemaFile.$defs.publishCommitResult = JSON.parse(JSON.stringify(DEFS.publishCommitResult.schema));
    }
    const text = `${JSON.stringify(schemaFile, null, 2)}\n`;
    const target = join(HERE, definition.file);
    mkdirSync(dirname(target), { recursive: true });
    writeFileSync(target, text, "utf8");
    manifest.push({ path: definition.file, sha256: sha256Hex(text) });
  }
  manifest.sort((left, right) => (left.path < right.path ? -1 : left.path > right.path ? 1 : 0));
  const manifestFile = { schema_version: "2.0.0", files: manifest };
  writeFileSync(join(HERE, "schema-manifest.json"), `${JSON.stringify(manifestFile, null, 2)}\n`, "utf8");
  for (const entry of manifest) console.log(`${entry.sha256}  ${entry.path}`);
}

emit();
