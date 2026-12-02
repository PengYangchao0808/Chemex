/**
 * ChemEx v0.2.0 — frozen contract runtime (TASKBOOK §3.2, decisions D4/D5).
 *
 * Zero-dependency ESM. This module is the single executable definition of the
 * frozen contract: ID codecs, RFC 8785 (JCS) canonical JSON, SHA-256 journal
 * chaining and every structural / state-machine validator.
 *
 * Conventions
 * - Every validator throws `ContractError` (with `code` and `path`) and returns
 *   its input unchanged when it accepts, so calls can be chained inline.
 * - Unknown keys are always rejected: the contract forbids additional fields.
 * - `path` is a JSON-pointer-ish locator such as `$.conditions.temperature.value`.
 * - Python parity lives in `jcs.py`; the JS/Python hash equality is asserted by
 *   the contract test suite against `fixtures/journal-chain.json`.
 */

import { createHash } from "node:crypto";

export const SCHEMA_VERSION = "2.0.0";

export class ContractError extends Error {
  /**
   * @param {string} code stable machine-readable code
   * @param {string} message human-readable explanation
   * @param {string} path locator of the offending value
   */
  constructor(code, message, path = "$") {
    super(`${code}: ${message} (at ${path})`);
    this.name = "ContractError";
    this.code = code;
    this.path = path;
  }
}

function fail(code, message, path = "$") {
  throw new ContractError(code, message, path);
}

/* -------------------------------------------------------------------------- */
/* Frozen enumerations (kept in sync with model.ts by wire.test.mjs)           */
/* -------------------------------------------------------------------------- */

export const CONTRACT_ENUMS = Object.freeze({
  status: Object.freeze(["pending", "verified", "flagged", "rejected"]),
  field_states: Object.freeze(["reported", "not_reported", "unresolved"]),
  field_origins: Object.freeze(["experiment", "template", "human", "unknown"]),
  qty_operators: Object.freeze(["=", "<", ">", "<=", ">=", "~", "range", "not_reported"]),
  source_kinds: Object.freeze(["main", "si", "workbook", "figure", "other"]),
  evidence_anchor_kinds: Object.freeze(["page", "seed_row", "unresolved"]),
  coordinate_origins: Object.freeze(["none", "document", "chemdraw", "ocsr", "editor", "generated"]),
  depiction_bases: Object.freeze(["native", "template", "generated"]),
  participant_roles: Object.freeze(["substrate", "reagent", "catalyst", "additive", "product", "byproduct", "other"]),
  outcome_roles: Object.freeze(["desired", "competing", "side", "unassigned"]),
  yield_bases: Object.freeze(["isolated", "nmr", "crude", "lcms", "unknown", "not_reported"]),
  yield_scopes: Object.freeze(["single_step", "sequence", "global", "not_reported"]),
  selectivity_kinds: Object.freeze(["dr", "ee", "rr", "er", "other"]),
  severities: Object.freeze(["info", "warning", "error"]),
  check_results: Object.freeze(["unchecked", "matched", "not_reported", "needs_fix"]),
  check_keys: Object.freeze(["structures", "conditions", "outcomes", "provenance"]),
  decision_tags: Object.freeze(["structure", "conditions", "outcome", "evidence", "out_of_scope", "other"]),
  edit_kinds: Object.freeze(["description", "conditions", "outcomes", "participants", "structure", "pose", "checks"]),
  operation_kinds: Object.freeze(["edit", "verify", "flag", "reject", "undo", "adopt_proposal", "set_template"]),
  journal_payload_kinds: Object.freeze(["ingest", "review", "apply_patch"]),
  live_event_kinds: Object.freeze(["ingested", "review_committed", "patch_applied", "resync"]),
  mol_providers: Object.freeze(["molscribe", "indigo", "rdkit"]),
  alignment_results: Object.freeze(["native", "aligned", "generated", "no_match", "ambiguous", "timed_out"]),
  clipboard_formats: Object.freeze(["cdx", "cdxml", "molfile", "smiles"]),
  export_formats: Object.freeze(["review-package", "experiments", "ml-dataset", "rph", "xlsx", "verified-sdf"]),
  session_modes: Object.freeze(["local", "cloud"]),
  capability_keys: Object.freeze(["workspace_write", "review", "native_clipboard", "ocsr", "export_patch", "publish"]),
  ocsr_input_kinds: Object.freeze(["image", "crop"]),
});

const STATUS = CONTRACT_ENUMS.status;
const FIELD_STATES = CONTRACT_ENUMS.field_states;
const FIELD_ORIGINS = CONTRACT_ENUMS.field_origins;
const QTY_OPERATORS = CONTRACT_ENUMS.qty_operators;
const SOURCE_KINDS = CONTRACT_ENUMS.source_kinds;
const COORDINATE_ORIGINS = CONTRACT_ENUMS.coordinate_origins;
const DEPICTION_BASES = CONTRACT_ENUMS.depiction_bases;
const PARTICIPANT_ROLES = CONTRACT_ENUMS.participant_roles;
const OUTCOME_ROLES = CONTRACT_ENUMS.outcome_roles;
const YIELD_BASES = CONTRACT_ENUMS.yield_bases;
const YIELD_SCOPES = CONTRACT_ENUMS.yield_scopes;
const SELECTIVITY_KINDS = CONTRACT_ENUMS.selectivity_kinds;
const SEVERITIES = CONTRACT_ENUMS.severities;
const CHECK_RESULTS = CONTRACT_ENUMS.check_results;
const CHECK_KEYS = CONTRACT_ENUMS.check_keys;
const DECISION_TAGS = CONTRACT_ENUMS.decision_tags;
const EDIT_KINDS = CONTRACT_ENUMS.edit_kinds;
const OPERATION_KINDS = CONTRACT_ENUMS.operation_kinds;
const MOL_PROVIDERS = CONTRACT_ENUMS.mol_providers;
const ALIGNMENT_RESULTS = CONTRACT_ENUMS.alignment_results;
const SESSION_MODES = CONTRACT_ENUMS.session_modes;
const CAPABILITY_KEYS = CONTRACT_ENUMS.capability_keys;

/* -------------------------------------------------------------------------- */
/* Generic helpers                                                            */
/* -------------------------------------------------------------------------- */

const hasOwn = (obj, key) => Object.prototype.hasOwnProperty.call(obj, key);

export function isPlainObject(value) {
  if (value === null || typeof value !== "object" || Array.isArray(value)) return false;
  const proto = Object.getPrototypeOf(value);
  return proto === Object.prototype || proto === null;
}

function expectObject(value, path, name) {
  if (!isPlainObject(value)) fail("invalid_type", `${name} must be a plain object`, path);
}

/**
 * Reject unknown keys and missing required keys.
 * @param {object} obj
 * @param {string} path
 * @param {readonly string[]} allowed
 * @param {readonly string[]} required
 * @param {string} name
 */
export function rejectUnknownKeys(obj, allowed, path = "$", required = allowed, name = "object") {
  expectObject(obj, path, name);
  for (const key of Object.keys(obj)) {
    if (!allowed.includes(key)) fail("unknown_key", `${name} must not carry the field "${key}"`, `${path}.${key}`);
  }
  for (const key of required) {
    if (!hasOwn(obj, key)) fail("missing_key", `${name} requires the field "${key}"`, `${path}.${key}`);
  }
  return obj;
}

function expectString(value, path, what) {
  if (typeof value !== "string") fail("invalid_type", `${what} must be a string`, path);
  return value;
}

function expectNonEmptyString(value, path, what) {
  expectString(value, path, what);
  if (value.length === 0) fail("invalid_value", `${what} must not be empty`, path);
  return value;
}

function expectBool(value, path, what) {
  if (typeof value !== "boolean") fail("invalid_type", `${what} must be a boolean`, path);
  return value;
}

function expectFiniteNumber(value, path, what) {
  if (typeof value !== "number" || !Number.isFinite(value)) {
    fail("invalid_number", `${what} must be a finite number`, path);
  }
  return value;
}

function expectInteger(value, path, what, min) {
  if (typeof value !== "number" || !Number.isInteger(value)) fail("invalid_number", `${what} must be an integer`, path);
  if (min !== undefined && value < min) fail("invalid_number", `${what} must be >= ${min}`, path);
  return value;
}

function expectEnum(value, allowed, path, what) {
  if (!allowed.includes(value)) {
    fail("invalid_enum", `${what} must be one of ${allowed.join("|")}, got ${JSON.stringify(value)}`, path);
  }
  return value;
}

function expectArray(value, path, what) {
  if (!Array.isArray(value)) fail("invalid_type", `${what} must be an array`, path);
  return value;
}

function expectNullable(value, path, checker, what) {
  if (value !== null) checker(value, path, what);
  return value;
}

/* -------------------------------------------------------------------------- */
/* Scalar validators                                                          */
/* -------------------------------------------------------------------------- */

const CONTROL_CHARS = /[\u0000-\u001f\u007f-\u009f]/;
const ISO_TIME = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,9})?Z$/;
const SHA256_HEX = /^[a-f0-9]{64}$/;

export function validateId(value, path = "$") {
  expectString(value, path, "id");
  if (value.length < 1 || value.length > 200) fail("invalid_id", "id length must be 1..200", path);
  if (value !== value.trim()) fail("invalid_id", "id must not have leading or trailing whitespace", path);
  if (CONTROL_CHARS.test(value)) fail("invalid_id", "id must not contain control characters", path);
  if (value.includes("/") || value.includes("\\")) fail("invalid_id", "id must not contain a path separator", path);
  return value;
}

export function validateSha256(value, path = "$") {
  expectString(value, path, "sha256");
  if (!SHA256_HEX.test(value)) fail("invalid_sha256", "expected 64 lowercase hex characters", path);
  return value;
}

export function validateISOTime(value, path = "$") {
  expectString(value, path, "timestamp");
  if (!ISO_TIME.test(value)) fail("invalid_time", "timestamp must be RFC 3339 UTC ending in Z", path);
  if (Number.isNaN(Date.parse(value))) fail("invalid_time", "timestamp is not a real instant", path);
  return value;
}

/**
 * Normalised PDF box `[x0,y0,x1,y1]`, top-left origin, page rotation applied,
 * every coordinate inside [0,1] and strictly inside on both axes (non-zero area).
 */
export function validateBBox(bbox, path = "$") {
  expectArray(bbox, path, "bbox");
  if (bbox.length !== 4) fail("invalid_bbox", "bbox must have exactly 4 numbers", path);
  bbox.forEach((value, index) => expectFiniteNumber(value, `${path}[${index}]`, "bbox coordinate"));
  const [x0, y0, x1, y1] = bbox;
  if (x0 < 0 || y0 < 0 || x1 > 1 || y1 > 1) {
    fail("invalid_bbox", "bbox coordinates must all lie inside [0,1]", path);
  }
  if (!(x0 < x1)) fail("invalid_bbox", "bbox must satisfy x0 < x1 (zero-width or inverted box)", path);
  if (!(y0 < y1)) fail("invalid_bbox", "bbox must satisfy y0 < y1 (zero-height or inverted box)", path);
  return bbox;
}

/** V3000 molfile sanity: the contract persists only V3000 blocks with an `M  END` terminator. */
export function validateMolblockV3000(block, path = "$") {
  expectString(block, path, "molblock_v3000");
  if (block.length === 0) fail("invalid_molblock", "molblock_v3000 must not be empty", path);
  if (!block.includes("V3000")) fail("invalid_molblock", "molblock must be a V3000 molfile", path);
  if (!/(^|\n)M {2}END\s*$/.test(block)) fail("invalid_molblock", "molblock must end with 'M  END'", path);
  return block;
}

/* -------------------------------------------------------------------------- */
/* Qty / Field state machines                                                 */
/* -------------------------------------------------------------------------- */

const QTY_KEYS = ["raw", "operator", "value", "range", "unit"];
const COMPARISON_OPERATORS = ["=", "<", ">", "<=", ">=", "~"];

export function validateQty(qty, path = "$") {
  rejectUnknownKeys(qty, QTY_KEYS, path, QTY_KEYS, "Qty");
  expectString(qty.raw, `${path}.raw`, "Qty.raw");
  expectNullable(qty.unit, `${path}.unit`, expectString, "Qty.unit");
  if (qty.operator !== null) expectEnum(qty.operator, QTY_OPERATORS, `${path}.operator`, "Qty.operator");
  expectNullable(qty.value, `${path}.value`, expectFiniteNumber, "Qty.value");

  const operator = qty.operator;
  if (COMPARISON_OPERATORS.includes(operator)) {
    if (qty.value === null) fail("invalid_qty", `operator "${operator}" requires a numeric value`, `${path}.value`);
    if (qty.range !== null) fail("invalid_qty", `operator "${operator}" must not carry a range`, `${path}.range`);
  } else if (operator === "range") {
    if (qty.value !== null) fail("invalid_qty", 'operator "range" must have value === null', `${path}.value`);
    rejectUnknownKeys(qty.range, ["min", "max"], `${path}.range`, ["min", "max"], "Qty.range");
    expectFiniteNumber(qty.range.min, `${path}.range.min`, "Qty.range.min");
    expectFiniteNumber(qty.range.max, `${path}.range.max`, "Qty.range.max");
    if (!(qty.range.min <= qty.range.max)) fail("invalid_qty", "range must satisfy min <= max", `${path}.range`);
  } else if (operator === "not_reported") {
    if (qty.value !== null || qty.range !== null || qty.unit !== null) {
      fail("invalid_qty", 'operator "not_reported" requires value, range and unit to be null', path);
    }
  } else {
    // operator === null: the reported text was not parsed at all.
    if (qty.value !== null) fail("invalid_qty", "unparsed Qty (operator null) must have value === null", `${path}.value`);
    if (qty.range !== null) fail("invalid_qty", "unparsed Qty (operator null) must have range === null", `${path}.range`);
  }
  return qty;
}

const FIELD_KEYS = ["state", "value", "evidence_ids", "origin"];

/**
 * `reported` needs a value, at least one evidence id and a real origin;
 * `not_reported` and `unresolved` must carry `value === null`.
 *
 * @param {{state: string, value: unknown, evidence_ids: string[], origin: string}} field
 * @param {null | ((value: unknown, path: string) => unknown)} valueValidator
 * @param {string} path
 */
export function validateField(field, valueValidator = null, path = "$") {
  rejectUnknownKeys(field, FIELD_KEYS, path, FIELD_KEYS, "Field");
  expectEnum(field.state, FIELD_STATES, `${path}.state`, "Field.state");
  expectEnum(field.origin, FIELD_ORIGINS, `${path}.origin`, "Field.origin");
  expectArray(field.evidence_ids, `${path}.evidence_ids`, "Field.evidence_ids");
  field.evidence_ids.forEach((id, index) => validateId(id, `${path}.evidence_ids[${index}]`));

  if (field.state === "reported") {
    if (field.value === null) fail("field_state_violation", "reported field requires a non-null value", `${path}.value`);
    if (field.evidence_ids.length === 0) {
      fail("field_state_violation", "reported field requires at least one evidence id", `${path}.evidence_ids`);
    }
    if (field.origin === "unknown") {
      fail("field_state_violation", "reported field requires origin experiment|template|human", `${path}.origin`);
    }
    if (valueValidator) valueValidator(field.value, `${path}.value`);
  } else if (field.value !== null) {
    fail("field_state_violation", `${field.state} field must have value === null`, `${path}.value`);
  }
  return field;
}

/* -------------------------------------------------------------------------- */
/* Molecule / participant / conditions                                        */
/* -------------------------------------------------------------------------- */

const DEPICTION_KEYS = [
  "basis", "template_id", "template_revision", "aligned_molblock_v3000",
  "rotate_quarters", "flip_x", "flip_y",
];

export function validateDepiction(depiction, path = "$") {
  rejectUnknownKeys(depiction, DEPICTION_KEYS, path, DEPICTION_KEYS, "Mol.depiction");
  expectEnum(depiction.basis, DEPICTION_BASES, `${path}.basis`, "depiction.basis");
  expectNullable(depiction.template_id, `${path}.template_id`, validateId, "template_id");
  expectNullable(depiction.template_revision, `${path}.template_revision`, (value, at) => expectInteger(value, at, "template_revision", 1), "template_revision");
  expectNullable(depiction.aligned_molblock_v3000, `${path}.aligned_molblock_v3000`, validateMolblockV3000, "aligned_molblock_v3000");
  expectInteger(depiction.rotate_quarters, `${path}.rotate_quarters`, "rotate_quarters", 0);
  if (depiction.rotate_quarters > 3) fail("invalid_number", "rotate_quarters must be 0..3", `${path}.rotate_quarters`);
  expectBool(depiction.flip_x, `${path}.flip_x`, "flip_x");
  expectBool(depiction.flip_y, `${path}.flip_y`, "flip_y");

  if (depiction.basis === "template") {
    if (depiction.template_id === null || depiction.template_revision === null) {
      fail("invalid_depiction", 'basis "template" requires template_id and template_revision', path);
    }
    if (depiction.aligned_molblock_v3000 === null) {
      fail("invalid_depiction", 'basis "template" requires aligned_molblock_v3000', `${path}.aligned_molblock_v3000`);
    }
  } else if (depiction.template_id !== null || depiction.template_revision !== null || depiction.aligned_molblock_v3000 !== null) {
    fail("invalid_depiction", `basis "${depiction.basis}" must not carry template fields`, path);
  }
  return depiction;
}

const MOL_KEYS = ["canonical_smiles", "molblock_v3000", "coordinate_origin", "source_crop_id", "depiction"];

export function validateMol(mol, path = "$") {
  rejectUnknownKeys(mol, MOL_KEYS, path, MOL_KEYS, "Mol");
  expectNullable(mol.canonical_smiles, `${path}.canonical_smiles`, expectNonEmptyString, "canonical_smiles");
  expectNullable(mol.molblock_v3000, `${path}.molblock_v3000`, validateMolblockV3000, "molblock_v3000");
  if (mol.canonical_smiles === null && mol.molblock_v3000 === null) {
    fail("invalid_mol", "Mol requires canonical_smiles or molblock_v3000", path);
  }
  expectEnum(mol.coordinate_origin, COORDINATE_ORIGINS, `${path}.coordinate_origin`, "Mol.coordinate_origin");
  expectNullable(mol.source_crop_id, `${path}.source_crop_id`, validateId, "source_crop_id");
  validateDepiction(mol.depiction, `${path}.depiction`);
  return mol;
}

export function validateParticipant(participant, path = "$") {
  const keys = ["participant_id", "role", "label", "structure", "equivalents"];
  rejectUnknownKeys(participant, keys, path, keys, "Participant");
  validateId(participant.participant_id, `${path}.participant_id`);
  expectEnum(participant.role, PARTICIPANT_ROLES, `${path}.role`, "Participant.role");
  expectNullable(participant.label, `${path}.label`, expectString, "Participant.label");
  validateField(participant.structure, validateMol, `${path}.structure`);
  validateField(participant.equivalents, validateQty, `${path}.equivalents`);
  return participant;
}

function validateSolventList(value, path) {
  expectArray(value, path, "solvents");
  value.forEach((solvent, index) => {
    const keys = ["name", "ratio", "volume"];
    rejectUnknownKeys(solvent, keys, `${path}[${index}]`, keys, "solvent");
    expectNonEmptyString(solvent.name, `${path}[${index}].name`, "solvent.name");
    expectNullable(solvent.ratio, `${path}[${index}].ratio`, expectString, "solvent.ratio");
    expectNullable(solvent.volume, `${path}[${index}].volume`, validateQty, "solvent.volume");
  });
}

function validateEquivalentList(value, path) {
  expectArray(value, path, "equivalents");
  value.forEach((equivalent, index) => {
    const keys = ["participant_id", "label", "amount"];
    rejectUnknownKeys(equivalent, keys, `${path}[${index}]`, keys, "equivalent");
    expectNullable(equivalent.participant_id, `${path}[${index}].participant_id`, validateId, "participant_id");
    expectNonEmptyString(equivalent.label, `${path}[${index}].label`, "equivalent.label");
    expectNullable(equivalent.amount, `${path}[${index}].amount`, validateQty, "equivalent.amount");
  });
}

function validateStringList(value, path) {
  expectArray(value, path, "string list");
  value.forEach((item, index) => expectString(item, `${path}[${index}]`, "list item"));
}

function validateOtherList(value, path) {
  expectArray(value, path, "conditions.other");
  value.forEach((item, index) => {
    const keys = ["name", "reported_text"];
    rejectUnknownKeys(item, keys, `${path}[${index}]`, keys, "conditions.other entry");
    expectNonEmptyString(item.name, `${path}[${index}].name`, "conditions.other name");
    expectString(item.reported_text, `${path}[${index}].reported_text`, "conditions.other reported_text");
  });
}

const CONDITION_FIELDS = [
  ["temperature", validateQty],
  ["time", validateQty],
  ["concentration", validateQty],
  ["atmosphere", (value, path) => expectString(value, path, "atmosphere")],
  ["scale", validateQty],
  ["solvents", validateSolventList],
  ["equivalents", validateEquivalentList],
  ["catalysts", validateStringList],
  ["additives", validateStringList],
  ["other", validateOtherList],
];

export function validateConditions(conditions, path = "$") {
  const keys = CONDITION_FIELDS.map(([key]) => key);
  rejectUnknownKeys(conditions, keys, path, keys, "Conditions");
  for (const [key, checker] of CONDITION_FIELDS) {
    validateField(conditions[key], checker, `${path}.${key}`);
  }
  return conditions;
}

/* -------------------------------------------------------------------------- */
/* Outcomes / flags / checks                                                  */
/* -------------------------------------------------------------------------- */

const YIELD_KEYS = ["measure", "basis", "scope"];

function validateYieldValue(value, path) {
  rejectUnknownKeys(value, YIELD_KEYS, path, YIELD_KEYS, "Outcome.yield value");
  validateQty(value.measure, `${path}.measure`);
  expectEnum(value.basis, YIELD_BASES, `${path}.basis`, "yield.basis");
  expectEnum(value.scope, YIELD_SCOPES, `${path}.scope`, "yield.scope");
}

function validateSelectivityValue(value, path) {
  expectArray(value, path, "Outcome.selectivity");
  value.forEach((entry, index) => {
    const keys = ["kind", "raw", "ratio_parts", "percent", "assignment"];
    rejectUnknownKeys(entry, keys, `${path}[${index}]`, keys, "selectivity entry");
    expectEnum(entry.kind, SELECTIVITY_KINDS, `${path}[${index}].kind`, "selectivity.kind");
    expectNonEmptyString(entry.raw, `${path}[${index}].raw`, "selectivity.raw");
    expectNullable(entry.ratio_parts, `${path}[${index}].ratio_parts`, (parts, at) => {
      expectArray(parts, at, "ratio_parts");
      if (parts.length < 2) fail("invalid_selectivity", "ratio_parts needs at least two numbers", at);
      parts.forEach((part, partIndex) => expectFiniteNumber(part, `${at}[${partIndex}]`, "ratio part"));
    }, "ratio_parts");
    expectNullable(entry.percent, `${path}[${index}].percent`, (percent, at) => {
      const number = expectFiniteNumber(percent, at, "selectivity.percent");
      if (number < 0 || number > 100) fail("invalid_selectivity", "selectivity.percent must be within 0..100", at);
    }, "percent");
    expectNullable(entry.assignment, `${path}[${index}].assignment`, expectString, "selectivity.assignment");
  });
}

export function validateOutcome(outcome, path = "$") {
  const keys = ["outcome_id", "product_id", "role", "yield", "selectivity"];
  rejectUnknownKeys(outcome, keys, path, keys, "Outcome");
  validateId(outcome.outcome_id, `${path}.outcome_id`);
  expectNullable(outcome.product_id, `${path}.product_id`, validateId, "Outcome.product_id");
  expectEnum(outcome.role, OUTCOME_ROLES, `${path}.role`, "Outcome.role");
  validateField(outcome.yield, validateYieldValue, `${path}.yield`);
  validateField(outcome.selectivity, validateSelectivityValue, `${path}.selectivity`);
  return outcome;
}

export function validateAutoFlag(flag, path = "$") {
  const keys = ["flag_id", "code", "severity", "message", "field_path", "evidence_ids", "rule_version"];
  rejectUnknownKeys(flag, keys, path, keys, "AutoFlag");
  validateId(flag.flag_id, `${path}.flag_id`);
  expectNonEmptyString(flag.code, `${path}.code`, "AutoFlag.code");
  if (!/^[A-Z][A-Z0-9_]*$/.test(flag.code)) fail("invalid_flag", "AutoFlag.code must be UPPER_SNAKE_CASE", `${path}.code`);
  expectEnum(flag.severity, SEVERITIES, `${path}.severity`, "AutoFlag.severity");
  expectString(flag.message, `${path}.message`, "AutoFlag.message");
  expectNullable(flag.field_path, `${path}.field_path`, expectString, "AutoFlag.field_path");
  expectArray(flag.evidence_ids, `${path}.evidence_ids`, "AutoFlag.evidence_ids");
  flag.evidence_ids.forEach((id, index) => validateId(id, `${path}.evidence_ids[${index}]`));
  expectNonEmptyString(flag.rule_version, `${path}.rule_version`, "AutoFlag.rule_version");
  return flag;
}

export function validateCheck(check, path = "$") {
  const keys = ["result", "evidence_ids", "reason"];
  rejectUnknownKeys(check, keys, path, keys, "Check");
  expectEnum(check.result, CHECK_RESULTS, `${path}.result`, "Check.result");
  expectArray(check.evidence_ids, `${path}.evidence_ids`, "Check.evidence_ids");
  check.evidence_ids.forEach((id, index) => validateId(id, `${path}.evidence_ids[${index}]`));
  expectNullable(check.reason, `${path}.reason`, expectString, "Check.reason");
  if (check.result !== "unchecked" && check.evidence_ids.length === 0 && check.reason === null) {
    fail("invalid_check", "an addressed Check needs evidence ids or an explicit reason", path);
  }
  return check;
}

export function validateChecks(checks, path = "$") {
  rejectUnknownKeys(checks, CHECK_KEYS, path, CHECK_KEYS, "Checks");
  for (const key of CHECK_KEYS) validateCheck(checks[key], `${path}.${key}`);
  return checks;
}

/* -------------------------------------------------------------------------- */
/* Evidence / sources / crops / templates                                     */
/* -------------------------------------------------------------------------- */

export function validateEvidence(evidence, path = "$") {
  const keys = ["evidence_id", "source_id", "anchor", "quote", "entry_label"];
  rejectUnknownKeys(evidence, keys, path, keys, "Evidence");
  validateId(evidence.evidence_id, `${path}.evidence_id`);
  expectNullable(evidence.source_id, `${path}.source_id`, validateId, "Evidence.source_id");
  const anchor = evidence.anchor;
  expectObject(anchor, `${path}.anchor`, "Evidence.anchor");
  const kind = anchor.kind;
  if (kind === "page") {
    const anchorKeys = ["kind", "page", "bbox"];
    rejectUnknownKeys(anchor, anchorKeys, `${path}.anchor`, anchorKeys, "page anchor");
    expectInteger(anchor.page, `${path}.anchor.page`, "anchor.page", 1);
    expectNullable(anchor.bbox, `${path}.anchor.bbox`, validateBBox, "anchor.bbox");
  } else if (kind === "seed_row") {
    const anchorKeys = ["kind", "sheet", "row", "cell"];
    rejectUnknownKeys(anchor, anchorKeys, `${path}.anchor`, anchorKeys, "seed_row anchor");
    expectNonEmptyString(anchor.sheet, `${path}.anchor.sheet`, "anchor.sheet");
    expectInteger(anchor.row, `${path}.anchor.row`, "anchor.row", 1);
    expectNullable(anchor.cell, `${path}.anchor.cell`, expectString, "anchor.cell");
  } else if (kind === "unresolved") {
    const anchorKeys = ["kind", "source_label"];
    rejectUnknownKeys(anchor, anchorKeys, `${path}.anchor`, anchorKeys, "unresolved anchor");
    expectNonEmptyString(anchor.source_label, `${path}.anchor.source_label`, "anchor.source_label");
  } else {
    fail("invalid_enum", `unknown evidence anchor kind ${JSON.stringify(kind)}`, `${path}.anchor.kind`);
  }
  expectNullable(evidence.quote, `${path}.quote`, expectString, "Evidence.quote");
  expectNullable(evidence.entry_label, `${path}.entry_label`, expectString, "Evidence.entry_label");
  return evidence;
}

export function validateSource(source, path = "$") {
  const keys = ["source_id", "kind", "label", "sha256", "media_id", "page_count"];
  rejectUnknownKeys(source, keys, path, keys, "Source");
  validateId(source.source_id, `${path}.source_id`);
  expectEnum(source.kind, SOURCE_KINDS, `${path}.kind`, "Source.kind");
  expectString(source.label, `${path}.label`, "Source.label");
  expectNullable(source.sha256, `${path}.sha256`, validateSha256, "Source.sha256");
  expectNullable(source.media_id, `${path}.media_id`, validateId, "Source.media_id");
  expectNullable(source.page_count, `${path}.page_count`, (value, at) => expectInteger(value, at, "page_count", 1), "Source.page_count");
  return source;
}

export function validateSourceCrop(crop, path = "$") {
  const keys = ["crop_id", "evidence_id", "source_id", "page", "bbox", "media_id", "sha256", "width_px", "height_px"];
  rejectUnknownKeys(crop, keys, path, keys, "SourceCrop");
  validateId(crop.crop_id, `${path}.crop_id`);
  validateId(crop.evidence_id, `${path}.evidence_id`);
  validateId(crop.source_id, `${path}.source_id`);
  expectInteger(crop.page, `${path}.page`, "SourceCrop.page", 1);
  validateBBox(crop.bbox, `${path}.bbox`);
  validateId(crop.media_id, `${path}.media_id`);
  validateSha256(crop.sha256, `${path}.sha256`);
  expectInteger(crop.width_px, `${path}.width_px`, "SourceCrop.width_px", 1);
  expectInteger(crop.height_px, `${path}.height_px`, "SourceCrop.height_px", 1);
  return crop;
}

export function validateTemplate(template, path = "$") {
  const keys = [
    "template_id", "revision", "scope_label", "role", "source_reaction_id",
    "source_participant_id", "source_crop_id", "molblock_v3000", "created_by", "created_at",
  ];
  rejectUnknownKeys(template, keys, path, keys, "Template");
  validateId(template.template_id, `${path}.template_id`);
  expectInteger(template.revision, `${path}.revision`, "Template.revision", 1);
  expectNonEmptyString(template.scope_label, `${path}.scope_label`, "Template.scope_label");
  expectEnum(template.role, PARTICIPANT_ROLES, `${path}.role`, "Template.role");
  validateId(template.source_reaction_id, `${path}.source_reaction_id`);
  validateId(template.source_participant_id, `${path}.source_participant_id`);
  validateId(template.source_crop_id, `${path}.source_crop_id`);
  validateMolblockV3000(template.molblock_v3000, `${path}.molblock_v3000`);
  validateId(template.created_by, `${path}.created_by`);
  validateISOTime(template.created_at, `${path}.created_at`);
  return template;
}

/* -------------------------------------------------------------------------- */
/* Reaction id codec (decision D5)                                            */
/* -------------------------------------------------------------------------- */

const RX_PREFIX = "rx";
const ID_SAFE_CHAR = /^[A-Za-z0-9_]$/;
const encoder = new TextEncoder();
const decoder = new TextDecoder("utf-8", { fatal: true });

function encodeComponent(value, path) {
  validateId(value, path);
  let out = "";
  for (const character of value) {
    if (ID_SAFE_CHAR.test(character)) {
      out += character;
      continue;
    }
    for (const byte of encoder.encode(character)) {
      out += `%${byte.toString(16).toUpperCase().padStart(2, "0")}`;
    }
  }
  return out;
}

function decodeComponent(value, path) {
  const bytes = [];
  for (let index = 0; index < value.length; index += 1) {
    const character = value[index];
    if (character === "%") {
      const hex = value.slice(index + 1, index + 3);
      if (!/^[0-9A-F]{2}$/.test(hex)) fail("invalid_reaction_id", "malformed percent escape", path);
      bytes.push(Number.parseInt(hex, 16));
      index += 2;
    } else if (/^[A-Za-z0-9_]$/.test(character)) {
      bytes.push(character.charCodeAt(0));
    } else {
      fail("invalid_reaction_id", `unexpected character ${JSON.stringify(character)} in reaction id`, path);
    }
  }
  let decoded;
  try {
    decoded = decoder.decode(Uint8Array.from(bytes));
  } catch {
    fail("invalid_reaction_id", "reaction id component is not valid UTF-8", path);
  }
  try {
    validateId(decoded, path);
  } catch (error) {
    fail("invalid_reaction_id", `reaction id component rejected: ${error.message}`, path);
  }
  return decoded;
}

/**
 * Deterministic, collision-free, reversible encoding of the reaction tuple.
 * Each component is percent-escaped over UTF-8 bytes except `[A-Za-z0-9_]`, and
 * the four components are joined with `.` (which is always escaped), so ids that
 * contain `-`, `:`, `.` or arbitrary Unicode can never collide.
 *
 * @param {{project_id: string, paper_id: string, run_id: string, experiment_id: string}} parts
 * @returns {string}
 */
export function encodeReactionId(parts) {
  const keys = ["project_id", "paper_id", "run_id", "experiment_id"];
  rejectUnknownKeys(parts, keys, "$", keys, "ReactionId parts");
  const encoded = keys.map((key) => encodeComponent(parts[key], `$.${key}`));
  return [RX_PREFIX, ...encoded].join(".");
}

/**
 * Inverse of `encodeReactionId`. Only the canonical encoding is accepted: a
 * non-canonical (or malformed) id is a contract error, not a silent fallback.
 *
 * @param {string} id
 * @returns {{project_id: string, paper_id: string, run_id: string, experiment_id: string}}
 */
export function decodeReactionId(id) {
  expectString(id, "$", "reaction_id");
  const segments = id.split(".");
  if (segments.length !== 5 || segments[0] !== RX_PREFIX) {
    fail("invalid_reaction_id", "reaction id must look like rx.<project>.<paper>.<run>.<experiment>", "$");
  }
  const [projectId, paperId, runId, experimentId] = segments.slice(1).map((segment, index) => {
    if (segment.length === 0) fail("invalid_reaction_id", "reaction id component must not be empty", `$.segment[${index}]`);
    return decodeComponent(segment, `$.segment[${index}]`);
  });
  const parts = { project_id: projectId, paper_id: paperId, run_id: runId, experiment_id: experimentId };
  if (encodeReactionId(parts) !== id) fail("invalid_reaction_id", "reaction id is not in canonical form", "$");
  return parts;
}

/** Validate the reaction id and that it encodes this reaction's ref / legacy tuple. */
export function validateReactionId(id, ref, path = "$") {
  validateId(id, path);
  const parts = decodeReactionId(id);
  if (ref) {
    if (parts.project_id !== ref.project_id) fail("reaction_id_mismatch", "reaction id project does not match the ref", path);
    if (parts.paper_id !== ref.paper_id) fail("reaction_id_mismatch", "reaction id paper does not match the ref", path);
    const legacy = ref.legacy;
    if (legacy) {
      if (parts.run_id !== legacy.run_id) fail("reaction_id_mismatch", "reaction id run does not match legacy.run_id", path);
      if (parts.experiment_id !== legacy.experiment_id) {
        fail("reaction_id_mismatch", "reaction id experiment does not match legacy.experiment_id", path);
      }
    }
  }
  return parts;
}

/* -------------------------------------------------------------------------- */
/* Canonical JSON (RFC 8785 / JCS)                                            */
/* -------------------------------------------------------------------------- */

function wellFormed(text) {
  if (typeof text.isWellFormed === "function") return text.isWellFormed();
  return !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(text);
}

function quoteJsonString(text) {
  let out = '"';
  for (const character of text) {
    const code = character.codePointAt(0);
    if (code === 0x22) out += '\\"';
    else if (code === 0x5c) out += "\\\\";
    else if (code === 0x08) out += "\\b";
    else if (code === 0x09) out += "\\t";
    else if (code === 0x0a) out += "\\n";
    else if (code === 0x0c) out += "\\f";
    else if (code === 0x0d) out += "\\r";
    else if (code < 0x20) out += `\\u${code.toString(16).padStart(4, "0")}`;
    else out += character;
  }
  return `${out}"`;
}

function writeCanonical(value, path) {
  if (value === null) return "null";
  const type = typeof value;
  if (type === "boolean") return value ? "true" : "false";
  if (type === "number") {
    if (!Number.isFinite(value)) fail("invalid_json_value", "NaN and Infinity are not JSON numbers", path);
    if (Object.is(value, -0)) return "0";
    return String(value);
  }
  if (type === "string") {
    if (!wellFormed(value)) fail("invalid_json_value", "string is not well-formed UTF-16", path);
    return quoteJsonString(value);
  }
  if (type === "undefined" || type === "function" || type === "symbol" || type === "bigint") {
    fail("invalid_json_value", `${type} is not a JSON value`, path);
  }
  if (Array.isArray(value)) {
    const items = value.map((item, index) => writeCanonical(item, `${path}[${index}]`));
    return `[${items.join(",")}]`;
  }
  if (isPlainObject(value)) {
    const keys = Object.keys(value);
    // Default Array#sort() compares UTF-16 code units, which is exactly JCS §3.2.3.
    keys.sort();
    const members = keys.map((key) => {
      if (!wellFormed(key)) fail("invalid_json_value", "object key is not well-formed UTF-16", path);
      const memberPath = `${path}.${key}`;
      if (value[key] === undefined) fail("invalid_json_value", "undefined is not a JSON value", memberPath);
      return `${quoteJsonString(key)}:${writeCanonical(value[key], memberPath)}`;
    });
    return `{${members.join(",")}}`;
  }
  fail("invalid_json_value", "only plain objects, arrays and JSON primitives can be canonicalised", path);
}

/**
 * RFC 8785 (JCS) canonical JSON.
 * - object keys sorted by UTF-16 code units;
 * - numbers use the ECMAScript `Number::toString` shortest round-trip form;
 * - strings escape only `"`, `\` and U+0000..U+001F; other code points, including
 *   surrogate pairs, are emitted verbatim as UTF-8.
 * @param {unknown} value
 * @returns {string}
 */
export function canonicalJson(value) {
  return writeCanonical(value, "$");
}

/**
 * @param {string | Uint8Array} data UTF-8 text or raw bytes
 * @returns {string} lowercase hex digest
 */
export function sha256Hex(data) {
  const hash = createHash("sha256");
  if (typeof data === "string") hash.update(data, "utf8");
  else if (data instanceof Uint8Array) hash.update(data);
  else fail("invalid_type", "sha256Hex expects a string or Uint8Array", "$");
  return hash.digest("hex");
}

/**
 * Journal line digest: `sha256(canonicalJson({...body, previous_sha256}))`
 * (decision D5). The digested object is exactly the journal body plus the
 * previous link, so `line_sha256` itself is never part of its own hash.
 * @param {{body: unknown, previous_sha256: string | null}} line
 * @returns {string}
 */
export function journalLineHash(line) {
  expectObject(line, "$", "JournalLine");
  if (!hasOwn(line, "body")) fail("invalid_journal_line", "JournalLine requires the field \"body\"", "$.body");
  if (!hasOwn(line, "previous_sha256")) fail("invalid_journal_line", "JournalLine requires the field \"previous_sha256\"", "$.previous_sha256");
  if (!isPlainObject(line.body)) fail("invalid_journal_line", "JournalLine.body must be an object", "$.body");
  const payload = { ...line.body, previous_sha256: line.previous_sha256 };
  return sha256Hex(canonicalJson(payload));
}

/* -------------------------------------------------------------------------- */
/* Paper / Reaction / ReactionFile                                            */
/* -------------------------------------------------------------------------- */

export function validateCounts(counts, path = "$") {
  const keys = ["papers", "reactions", "pending", "verified", "flagged", "rejected"];
  rejectUnknownKeys(counts, keys, path, keys, "Counts");
  for (const key of keys) expectInteger(counts[key], `${path}.${key}`, `Counts.${key}`, 0);
  return counts;
}

export function validateProject(project, path = "$") {
  const keys = ["schema_version", "project_id", "title", "description", "created_at"];
  rejectUnknownKeys(project, keys, path, keys, "Project");
  if (project.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  validateId(project.project_id, `${path}.project_id`);
  expectString(project.title, `${path}.title`, "Project.title");
  expectString(project.description, `${path}.description`, "Project.description");
  validateISOTime(project.created_at, `${path}.created_at`);
  return project;
}

export function validatePaper(paper, path = "$") {
  const keys = [
    "project_id", "paper_id", "schema_version", "title", "doi", "journal", "year",
    "corresponding_authors", "sources", "templates",
  ];
  rejectUnknownKeys(paper, keys, path, keys, "Paper");
  validateId(paper.project_id, `${path}.project_id`);
  validateId(paper.paper_id, `${path}.paper_id`);
  if (paper.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  expectString(paper.title, `${path}.title`, "Paper.title");
  expectNullable(paper.doi, `${path}.doi`, expectString, "Paper.doi");
  expectNullable(paper.journal, `${path}.journal`, expectString, "Paper.journal");
  expectNullable(paper.year, `${path}.year`, (value, at) => expectInteger(value, at, "Paper.year", 1), "Paper.year");
  expectArray(paper.corresponding_authors, `${path}.corresponding_authors`, "Paper.corresponding_authors");
  paper.corresponding_authors.forEach((author, index) => expectString(author, `${path}.corresponding_authors[${index}]`, "author"));
  expectArray(paper.sources, `${path}.sources`, "Paper.sources");
  paper.sources.forEach((source, index) => validateSource(source, `${path}.sources[${index}]`));
  expectArray(paper.templates, `${path}.templates`, "Paper.templates");
  paper.templates.forEach((template, index) => validateTemplate(template, `${path}.templates[${index}]`));
  assertUnique(paper.sources.map((source) => source.source_id), "paper source_id", `${path}.sources`);
  assertUnique(paper.templates.map((template) => template.template_id), "paper template_id", `${path}.templates`);
  return paper;
}

function assertUnique(values, what, path) {
  const seen = new Set();
  for (const value of values) {
    if (seen.has(value)) fail("duplicate_id", `${what} "${value}" is not unique`, path);
    seen.add(value);
  }
}

function validateLegacy(legacy, path) {
  const keys = ["paper_id", "run_id", "experiment_id", "package_revision", "baseline_sha256"];
  rejectUnknownKeys(legacy, keys, path, keys, "Reaction.legacy");
  validateId(legacy.paper_id, `${path}.paper_id`);
  validateId(legacy.run_id, `${path}.run_id`);
  validateId(legacy.experiment_id, `${path}.experiment_id`);
  expectInteger(legacy.package_revision, `${path}.package_revision`, "legacy.package_revision", 1);
  validateSha256(legacy.baseline_sha256, `${path}.baseline_sha256`);
}

function validateLastDecision(decision, path) {
  const keys = ["event_id", "actor_id", "at", "tag", "note"];
  rejectUnknownKeys(decision, keys, path, keys, "Reaction.last_decision");
  validateId(decision.event_id, `${path}.event_id`);
  validateId(decision.actor_id, `${path}.actor_id`);
  validateISOTime(decision.at, `${path}.at`);
  expectNullable(decision.tag, `${path}.tag`, (value, at) => expectEnum(value, DECISION_TAGS, at, "last_decision.tag"), "tag");
  expectNullable(decision.note, `${path}.note`, expectString, "last_decision.note");
}

function collectFieldEvidenceIds(field, sink, path) {
  rejectUnknownKeys(field, FIELD_KEYS, path, FIELD_KEYS, "Field");
  for (const id of field.evidence_ids) sink.add(id);
}

function collectReactionEvidenceIds(reaction) {
  const sink = new Set();
  const walkParticipant = (participant, path) => {
    collectFieldEvidenceIds(participant.structure, sink, `${path}.structure`);
    collectFieldEvidenceIds(participant.equivalents, sink, `${path}.equivalents`);
  };
  collectFieldEvidenceIds(reaction.description, sink, "$.description");
  reaction.reactants.forEach((p, i) => walkParticipant(p, `$.reactants[${i}]`));
  reaction.reagents.forEach((p, i) => walkParticipant(p, `$.reagents[${i}]`));
  reaction.products.forEach((p, i) => walkParticipant(p, `$.products[${i}]`));
  for (const [key] of CONDITION_FIELDS) collectFieldEvidenceIds(reaction.conditions[key], sink, `$.conditions.${key}`);
  reaction.outcomes.forEach((outcome, index) => {
    collectFieldEvidenceIds(outcome.yield, sink, `$.outcomes[${index}].yield`);
    collectFieldEvidenceIds(outcome.selectivity, sink, `$.outcomes[${index}].selectivity`);
  });
  reaction.auto_flags.forEach((flag) => flag.evidence_ids.forEach((id) => sink.add(id)));
  for (const key of CHECK_KEYS) reaction.checks[key].evidence_ids.forEach((id) => sink.add(id));
  return sink;
}

export function validateReaction(reaction, path = "$") {
  const keys = [
    "project_id", "paper_id", "reaction_id", "schema_version", "version", "entry_label",
    "scheme_label", "template_ref", "legacy", "description", "reactants", "reagents",
    "products", "conditions", "outcomes", "evidence", "source_crops", "auto_flags",
    "checks", "status", "last_decision", "updated_at",
  ];
  rejectUnknownKeys(reaction, keys, path, keys, "Reaction");
  validateId(reaction.project_id, `${path}.project_id`);
  validateId(reaction.paper_id, `${path}.paper_id`);
  validateReactionId(reaction.reaction_id, reaction, `${path}.reaction_id`);
  if (reaction.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  expectInteger(reaction.version, `${path}.version`, "Reaction.version", 1);
  expectString(reaction.entry_label, `${path}.entry_label`, "Reaction.entry_label");
  expectNullable(reaction.scheme_label, `${path}.scheme_label`, expectString, "Reaction.scheme_label");
  expectNullable(reaction.template_ref, `${path}.template_ref`, validateId, "Reaction.template_ref");
  if (reaction.legacy !== null) validateLegacy(reaction.legacy, `${path}.legacy`);
  validateField(reaction.description, expectString, `${path}.description`);

  for (const listName of ["reactants", "reagents", "products"]) {
    expectArray(reaction[listName], `${path}.${listName}`, `Reaction.${listName}`);
    reaction[listName].forEach((participant, index) => validateParticipant(participant, `${path}.${listName}[${index}]`));
  }
  const participants = [...reaction.reactants, ...reaction.reagents, ...reaction.products];
  assertUnique(participants.map((participant) => participant.participant_id), "participant_id", `${path}`);

  validateConditions(reaction.conditions, `${path}.conditions`);

  expectArray(reaction.outcomes, `${path}.outcomes`, "Reaction.outcomes");
  reaction.outcomes.forEach((outcome, index) => validateOutcome(outcome, `${path}.outcomes[${index}]`));
  assertUnique(reaction.outcomes.map((outcome) => outcome.outcome_id), "outcome_id", `${path}.outcomes`);

  expectArray(reaction.evidence, `${path}.evidence`, "Reaction.evidence");
  reaction.evidence.forEach((evidence, index) => validateEvidence(evidence, `${path}.evidence[${index}]`));
  const evidenceIds = new Set(reaction.evidence.map((evidence) => evidence.evidence_id));
  assertUnique([...evidenceIds], "evidence_id", `${path}.evidence`);

  expectArray(reaction.source_crops, `${path}.source_crops`, "Reaction.source_crops");
  reaction.source_crops.forEach((crop, index) => {
    validateSourceCrop(crop, `${path}.source_crops[${index}]`);
    if (!evidenceIds.has(crop.evidence_id)) {
      fail("unknown_reference", `source crop ${crop.crop_id} references unknown evidence ${crop.evidence_id}`, `${path}.source_crops[${index}].evidence_id`);
    }
  });
  assertUnique(reaction.source_crops.map((crop) => crop.crop_id), "crop_id", `${path}.source_crops`);

  expectArray(reaction.auto_flags, `${path}.auto_flags`, "Reaction.auto_flags");
  reaction.auto_flags.forEach((flag, index) => validateAutoFlag(flag, `${path}.auto_flags[${index}]`));
  validateChecks(reaction.checks, `${path}.checks`);
  expectEnum(reaction.status, STATUS, `${path}.status`, "Reaction.status");
  if (reaction.last_decision !== null) validateLastDecision(reaction.last_decision, `${path}.last_decision`);
  validateISOTime(reaction.updated_at, `${path}.updated_at`);

  // Every evidence id referenced anywhere must resolve inside this reaction.
  const referenced = collectReactionEvidenceIds(reaction);
  for (const id of referenced) {
    if (!evidenceIds.has(id)) fail("unknown_reference", `referenced evidence ${id} is not present in reaction.evidence`, path);
  }

  // Outcomes may only point at their own products.
  const productIds = new Set(reaction.products.map((participant) => participant.participant_id));
  reaction.outcomes.forEach((outcome, index) => {
    if (outcome.product_id !== null && !productIds.has(outcome.product_id)) {
      fail("unknown_reference", `outcome ${outcome.outcome_id} references unknown product ${outcome.product_id}`, `${path}.outcomes[${index}].product_id`);
    }
  });
  return reaction;
}

export function validateProposal(proposal, path = "$") {
  const keys = ["proposal_id", "baseline_sha256", "candidate"];
  rejectUnknownKeys(proposal, keys, path, keys, "Proposal");
  validateId(proposal.proposal_id, `${path}.proposal_id`);
  validateSha256(proposal.baseline_sha256, `${path}.baseline_sha256`);
  validateReaction(proposal.candidate, `${path}.candidate`);
  return proposal;
}

export function validateReactionFile(file, path = "$") {
  const keys = ["project_id", "paper_id", "schema_version", "seq", "reactions", "proposals"];
  rejectUnknownKeys(file, keys, path, keys, "ReactionFile");
  validateId(file.project_id, `${path}.project_id`);
  validateId(file.paper_id, `${path}.paper_id`);
  if (file.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  expectInteger(file.seq, `${path}.seq`, "ReactionFile.seq", 1);
  expectArray(file.reactions, `${path}.reactions`, "ReactionFile.reactions");
  file.reactions.forEach((reaction, index) => {
    validateReaction(reaction, `${path}.reactions[${index}]`);
    if (reaction.project_id !== file.project_id || reaction.paper_id !== file.paper_id) {
      fail("unknown_reference", "reaction project/paper does not match its ReactionFile", `${path}.reactions[${index}]`);
    }
  });
  assertUnique(file.reactions.map((reaction) => reaction.reaction_id), "reaction_id", `${path}.reactions`);
  expectArray(file.proposals, `${path}.proposals`, "ReactionFile.proposals");
  file.proposals.forEach((proposal, index) => {
    validateProposal(proposal, `${path}.proposals[${index}]`);
    if (proposal.candidate.project_id !== file.project_id || proposal.candidate.paper_id !== file.paper_id) {
      fail("unknown_reference", "proposal candidate does not match its ReactionFile", `${path}.proposals[${index}]`);
    }
  });
  assertUnique(file.proposals.map((proposal) => proposal.proposal_id), "proposal_id", `${path}.proposals`);
  return file;
}

/* -------------------------------------------------------------------------- */
/* Review protocol                                                            */
/* -------------------------------------------------------------------------- */

export function validateActor(actor, path = "$") {
  const keys = ["actor_id", "display_name"];
  rejectUnknownKeys(actor, keys, path, keys, "Actor");
  validateId(actor.actor_id, `${path}.actor_id`);
  expectNonEmptyString(actor.display_name, `${path}.display_name`, "Actor.display_name");
  return actor;
}

export function validateEdit(edit, path = "$") {
  expectObject(edit, path, "Edit");
  const kind = edit.kind;
  if (!EDIT_KINDS.includes(kind)) fail("invalid_enum", `unknown Edit kind ${JSON.stringify(kind)}`, `${path}.kind`);
  switch (kind) {
    case "description":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "description edit");
      validateField(edit.value, expectString, `${path}.value`);
      break;
    case "conditions":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "conditions edit");
      validateConditions(edit.value, `${path}.value`);
      break;
    case "outcomes":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "outcomes edit");
      expectArray(edit.value, `${path}.value`, "outcomes edit value");
      edit.value.forEach((outcome, index) => validateOutcome(outcome, `${path}.value[${index}]`));
      break;
    case "participants":
      rejectUnknownKeys(edit, ["kind", "reactants", "reagents", "products"], path, ["kind", "reactants", "reagents", "products"], "participants edit");
      for (const key of ["reactants", "reagents", "products"]) {
        expectArray(edit[key], `${path}.${key}`, `participants edit ${key}`);
        edit[key].forEach((participant, index) => validateParticipant(participant, `${path}.${key}[${index}]`));
      }
      break;
    case "structure":
      rejectUnknownKeys(edit, ["kind", "participant_id", "value"], path, ["kind", "participant_id", "value"], "structure edit");
      validateId(edit.participant_id, `${path}.participant_id`);
      validateField(edit.value, validateMol, `${path}.value`);
      break;
    case "pose":
      rejectUnknownKeys(edit, ["kind", "participant_id", "value"], path, ["kind", "participant_id", "value"], "pose edit");
      validateId(edit.participant_id, `${path}.participant_id`);
      validateDepiction(edit.value, `${path}.value`);
      break;
    case "checks":
      rejectUnknownKeys(edit, ["kind", "value"], path, ["kind", "value"], "checks edit");
      validateChecks(edit.value, `${path}.value`);
      break;
    default:
      fail("invalid_enum", "unreachable", `${path}.kind`);
  }
  return edit;
}

export function validateOperation(operation, path = "$") {
  expectObject(operation, path, "Operation");
  const kind = operation.kind;
  if (!OPERATION_KINDS.includes(kind)) {
    fail("invalid_enum", `unknown Operation kind ${JSON.stringify(kind)}`, `${path}.kind`);
  }
  switch (kind) {
    case "edit": {
      rejectUnknownKeys(operation, ["kind", "changes", "note"], path, ["kind", "changes", "note"], "edit operation");
      expectArray(operation.changes, `${path}.changes`, "edit changes");
      if (operation.changes.length === 0) {
        fail("invalid_operation", "an edit operation needs at least one change", `${path}.changes`);
      }
      operation.changes.forEach((edit, index) => validateEdit(edit, `${path}.changes[${index}]`));
      expectNullable(operation.note, `${path}.note`, expectString, "edit note");
      break;
    }
    case "verify":
      rejectUnknownKeys(operation, ["kind", "checks"], path, ["kind", "checks"], "verify operation");
      validateChecks(operation.checks, `${path}.checks`);
      for (const key of CHECK_KEYS) {
        if (operation.checks[key].result === "unchecked") {
          fail("invalid_operation", `verify requires all four checks to be addressed (${key} is unchecked)`, `${path}.checks.${key}`);
        }
      }
      break;
    case "flag":
      rejectUnknownKeys(operation, ["kind", "tag", "note"], path, ["kind", "tag", "note"], "flag operation");
      expectEnum(operation.tag, DECISION_TAGS, `${path}.tag`, "flag tag");
      expectNullable(operation.note, `${path}.note`, expectString, "flag note");
      break;
    case "reject":
      rejectUnknownKeys(operation, ["kind", "tag", "note"], path, ["kind", "tag", "note"], "reject operation");
      expectEnum(operation.tag, DECISION_TAGS, `${path}.tag`, "reject tag");
      if (typeof operation.note !== "string" || operation.note.trim().length === 0) {
        fail("invalid_operation", "a reject operation requires a non-empty note", `${path}.note`);
      }
      break;
    case "undo":
      rejectUnknownKeys(operation, ["kind", "target_event_id"], path, ["kind", "target_event_id"], "undo operation");
      validateId(operation.target_event_id, `${path}.target_event_id`);
      break;
    case "adopt_proposal":
      rejectUnknownKeys(operation, ["kind", "proposal_id"], path, ["kind", "proposal_id"], "adopt_proposal operation");
      validateId(operation.proposal_id, `${path}.proposal_id`);
      break;
    case "set_template":
      rejectUnknownKeys(operation, ["kind", "participant_id", "crop_id", "scope_label"], path,
        ["kind", "participant_id", "crop_id", "scope_label"], "set_template operation");
      validateId(operation.participant_id, `${path}.participant_id`);
      validateId(operation.crop_id, `${path}.crop_id`);
      expectNonEmptyString(operation.scope_label, `${path}.scope_label`, "set_template.scope_label");
      break;
    default:
      fail("invalid_enum", "unreachable", `${path}.kind`);
  }
  return operation;
}

export function validateClaim(claim, path = "$") {
  const keys = ["project_id", "paper_id", "claim_id", "actor_id", "expires_at"];
  rejectUnknownKeys(claim, keys, path, keys, "Claim");
  validateId(claim.project_id, `${path}.project_id`);
  validateId(claim.paper_id, `${path}.paper_id`);
  validateId(claim.claim_id, `${path}.claim_id`);
  validateId(claim.actor_id, `${path}.actor_id`);
  validateISOTime(claim.expires_at, `${path}.expires_at`);
  return claim;
}

export function validateReviewCommand(command, path = "$") {
  const keys = [
    "project_id", "paper_id", "reaction_id", "client_op_id", "claim_id",
    "expected_version", "operation",
  ];
  rejectUnknownKeys(command, keys, path, keys, "ReviewCommand");
  validateId(command.project_id, `${path}.project_id`);
  validateId(command.paper_id, `${path}.paper_id`);
  validateReactionId(command.reaction_id, command, `${path}.reaction_id`);
  expectNonEmptyString(command.client_op_id, `${path}.client_op_id`, "ReviewCommand.client_op_id");
  validateId(command.client_op_id, `${path}.client_op_id`);
  if (typeof command.claim_id !== "string" || command.claim_id.length === 0) {
    fail("claim_required", "a ReviewCommand must carry a non-empty claim_id", `${path}.claim_id`);
  }
  validateId(command.claim_id, `${path}.claim_id`);
  expectInteger(command.expected_version, `${path}.expected_version`, "ReviewCommand.expected_version", 1);
  validateOperation(command.operation, `${path}.operation`);
  return command;
}

const EXPECTED_STATUS_BY_OPERATION = Object.freeze({ verify: "verified", flag: "flagged", reject: "rejected" });

export function validateReviewEvent(event, path = "$") {
  const keys = [
    "project_id", "paper_id", "reaction_id", "event_id", "client_op_id", "actor",
    "created_at", "base_version", "next_version", "baseline_sha256", "operation",
    "before", "after", "template_added",
  ];
  rejectUnknownKeys(event, keys, path, keys, "ReviewEvent");
  validateId(event.project_id, `${path}.project_id`);
  validateId(event.paper_id, `${path}.paper_id`);
  validateReactionId(event.reaction_id, event, `${path}.reaction_id`);
  validateId(event.event_id, `${path}.event_id`);
  expectNonEmptyString(event.client_op_id, `${path}.client_op_id`, "ReviewEvent.client_op_id");
  validateId(event.client_op_id, `${path}.client_op_id`);
  validateActor(event.actor, `${path}.actor`);
  validateISOTime(event.created_at, `${path}.created_at`);
  expectInteger(event.base_version, `${path}.base_version`, "ReviewEvent.base_version", 1);
  expectInteger(event.next_version, `${path}.next_version`, "ReviewEvent.next_version", 1);
  if (event.next_version !== event.base_version + 1) {
    fail("version_conflict", `next_version must be base_version + 1 (got ${event.base_version} -> ${event.next_version})`, `${path}.next_version`);
  }
  expectNullable(event.baseline_sha256, `${path}.baseline_sha256`, validateSha256, "ReviewEvent.baseline_sha256");
  validateOperation(event.operation, `${path}.operation`);
  validateReaction(event.before, `${path}.before`);
  validateReaction(event.after, `${path}.after`);
  expectNullable(event.template_added, `${path}.template_added`, validateTemplate, "ReviewEvent.template_added");

  for (const side of ["before", "after"]) {
    const reaction = event[side];
    if (reaction.reaction_id !== event.reaction_id) {
      fail("version_conflict", `${side}.reaction_id does not match the event`, `${path}.${side}.reaction_id`);
    }
    if (reaction.project_id !== event.project_id || reaction.paper_id !== event.paper_id) {
      fail("version_conflict", `${side} project/paper does not match the event`, `${path}.${side}`);
    }
  }
  if (event.before.version !== event.base_version) {
    fail("version_conflict", "before.version must equal base_version", `${path}.before.version`);
  }
  if (event.after.version !== event.next_version) {
    fail("version_conflict", "after.version must equal next_version", `${path}.after.version`);
  }
  const expectedStatus = EXPECTED_STATUS_BY_OPERATION[event.operation.kind];
  if (expectedStatus && event.after.status !== expectedStatus) {
    fail("invalid_event", `operation "${event.operation.kind}" must leave status "${expectedStatus}"`, `${path}.after.status`);
  }
  return event;
}

export function validateBaselineImport(record, path = "$") {
  const keys = ["import_id", "package_sha256", "paper", "candidates"];
  rejectUnknownKeys(record, keys, path, keys, "BaselineImport");
  validateId(record.import_id, `${path}.import_id`);
  validateSha256(record.package_sha256, `${path}.package_sha256`);
  validatePaper(record.paper, `${path}.paper`);
  expectArray(record.candidates, `${path}.candidates`, "BaselineImport.candidates");
  record.candidates.forEach((candidate, index) => {
    validateReaction(candidate, `${path}.candidates[${index}]`);
    if (candidate.project_id !== record.paper.project_id || candidate.paper_id !== record.paper.paper_id) {
      fail("unknown_reference", "candidate does not belong to the imported paper", `${path}.candidates[${index}]`);
    }
  });
  assertUnique(record.candidates.map((candidate) => candidate.reaction_id), "candidate reaction_id", `${path}.candidates`);
  return record;
}

export function validatePatch(patch, path = "$") {
  const keys = ["project_id", "paper_id", "schema_version", "patch_id", "publication_id",
    "paper_snapshot_sha256", "exported_at", "events"];
  rejectUnknownKeys(patch, keys, path, keys, "Patch");
  validateId(patch.project_id, `${path}.project_id`);
  validateId(patch.paper_id, `${path}.paper_id`);
  if (patch.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, `${path}.schema_version`);
  }
  validateId(patch.patch_id, `${path}.patch_id`);
  validateId(patch.publication_id, `${path}.publication_id`);
  validateSha256(patch.paper_snapshot_sha256, `${path}.paper_snapshot_sha256`);
  validateISOTime(patch.exported_at, `${path}.exported_at`);
  expectArray(patch.events, `${path}.events`, "Patch.events");
  if (patch.events.length === 0) fail("invalid_patch", "a Patch must carry at least one event", `${path}.events`);
  patch.events.forEach((event, index) => {
    validateReviewEvent(event, `${path}.events[${index}]`);
    if (event.project_id !== patch.project_id || event.paper_id !== patch.paper_id) {
      fail("version_conflict", "event project/paper does not match the patch", `${path}.events[${index}]`);
    }
  });
  assertUnique(patch.events.map((event) => event.event_id), "patch event_id", `${path}.events`);
  return patch;
}

/**
 * Paper-level patch replay precondition: the first event must start from the
 * published snapshot version and every later event must continue the chain
 * exactly (`base_version === previous.next_version`). Anything else is a
 * version conflict and the whole import must be rejected with no partial commit.
 *
 * @param {object} patch
 * @param {number} snapshotVersion state version of the published paper snapshot
 */
export function validatePatchSequence(patch, snapshotVersion, path = "$") {
  validatePatch(patch, path);
  expectInteger(snapshotVersion, "$snapshotVersion", "snapshotVersion", 1);
  patch.events.forEach((event, index) => {
    const expectedBase = index === 0 ? snapshotVersion : patch.events[index - 1].next_version;
    if (event.base_version !== expectedBase) {
      fail("patch_conflict",
        `event ${event.event_id} has base_version ${event.base_version} but the replay chain expects ${expectedBase}`,
        `${path}.events[${index}].base_version`);
    }
  });
  return patch;
}

export function validatePatchResult(result, path = "$") {
  const keys = ["patch_id", "committed_event_ids", "duplicate_event_ids", "seq"];
  rejectUnknownKeys(result, keys, path, keys, "PatchResult");
  validateId(result.patch_id, `${path}.patch_id`);
  for (const key of ["committed_event_ids", "duplicate_event_ids"]) {
    expectArray(result[key], `${path}.${key}`, `PatchResult.${key}`);
    result[key].forEach((id, index) => validateId(id, `${path}.${key}[${index}]`));
  }
  expectInteger(result.seq, `${path}.seq`, "PatchResult.seq", 1);
  return result;
}

/* -------------------------------------------------------------------------- */
/* Journal                                                                    */
/* -------------------------------------------------------------------------- */

export function validateJournalPayload(body, path = "$") {
  expectObject(body, path, "JournalPayload");
  const kind = body.kind;
  if (kind === "ingest") {
    rejectUnknownKeys(body, ["kind", "payload"], path, ["kind", "payload"], "ingest payload");
    validateBaselineImport(body.payload, `${path}.payload`);
  } else if (kind === "review") {
    rejectUnknownKeys(body, ["kind", "payload"], path, ["kind", "payload"], "review payload");
    validateReviewEvent(body.payload, `${path}.payload`);
  } else if (kind === "apply_patch") {
    rejectUnknownKeys(body, ["kind", "patch_id", "events"], path, ["kind", "patch_id", "events"], "apply_patch payload");
    validateId(body.patch_id, `${path}.patch_id`);
    expectArray(body.events, `${path}.events`, "apply_patch events");
    if (body.events.length === 0) fail("invalid_journal_line", "apply_patch needs at least one event", `${path}.events`);
    body.events.forEach((event, index) => validateReviewEvent(event, `${path}.events[${index}]`));
  } else {
    fail("invalid_enum", `unknown JournalPayload kind ${JSON.stringify(kind)}`, `${path}.kind`);
  }
  return body;
}

/**
 * @param {object} line
 * @param {{verifyHash?: boolean}} [options]
 */
export function validateJournalLine(line, options = {}) {
  const { verifyHash = true } = options;
  const keys = ["project_id", "paper_id", "schema_version", "seq", "previous_sha256",
    "line_sha256", "created_at", "body"];
  rejectUnknownKeys(line, keys, "$", keys, "JournalLine");
  validateId(line.project_id, "$.project_id");
  validateId(line.paper_id, "$.paper_id");
  if (line.schema_version !== SCHEMA_VERSION) {
    fail("invalid_schema_version", `schema_version must be "${SCHEMA_VERSION}"`, "$.schema_version");
  }
  expectInteger(line.seq, "$.seq", "JournalLine.seq", 1);
  expectNullable(line.previous_sha256, "$.previous_sha256", validateSha256, "JournalLine.previous_sha256");
  validateSha256(line.line_sha256, "$.line_sha256");
  validateISOTime(line.created_at, "$.created_at");
  validateJournalPayload(line.body, "$.body");
  if (line.seq === 1 && line.previous_sha256 !== null) {
    fail("journal_chain_broken", "the first journal line must have previous_sha256 === null", "$.previous_sha256");
  }
  if (line.seq > 1 && line.previous_sha256 === null) {
    fail("journal_chain_broken", "only the first journal line may have previous_sha256 === null", "$.previous_sha256");
  }
  if (verifyHash) {
    const expected = journalLineHash(line);
    if (expected !== line.line_sha256) {
      fail("journal_hash_mismatch", `line_sha256 is ${line.line_sha256} but the canonical digest is ${expected}`, "$.line_sha256");
    }
  }
  return line;
}

/**
 * Validate a whole journal (or a contiguous suffix) and its hash chain.
 * @param {object[]} lines
 * @param {{verifyHash?: boolean}} [options]
 */
export function validateJournalChain(lines, options = {}) {
  expectArray(lines, "$", "journal chain");
  if (lines.length === 0) fail("journal_chain_broken", "journal chain must not be empty", "$");
  let previous = null;
  lines.forEach((line, index) => {
    validateJournalLine(line, options);
    if (index === 0) {
      if (line.seq === 1 && line.previous_sha256 !== null) {
        fail("journal_chain_broken", "first line of the chain must have previous_sha256 === null", `$[0].previous_sha256`);
      }
      if (line.seq !== 1 && line.previous_sha256 === null) {
        fail("journal_chain_broken", "a suffix chain after seq 1 must carry a previous hash", `$[${index}].previous_sha256`);
      }
    } else {
      if (line.seq !== lines[index - 1].seq + 1) {
        fail("journal_chain_broken", "journal seq must increase by exactly one", `$[${index}].seq`);
      }
      if (line.previous_sha256 !== previous.line_sha256) {
        fail("journal_chain_broken",
          `previous_sha256 ${JSON.stringify(line.previous_sha256)} does not match the previous line_sha256 ${previous.line_sha256}`,
          `$[${index}].previous_sha256`);
      }
      if (line.project_id !== previous.project_id || line.paper_id !== previous.paper_id) {
        fail("journal_chain_broken", "one journal chain must stay inside a single paper", `$[${index}]`);
      }
    }
    previous = line;
  });
  return lines;
}

/* -------------------------------------------------------------------------- */
/* Live events and capability payloads                                        */
/* -------------------------------------------------------------------------- */

export function validateLiveEvent(event, path = "$") {
  const keys = ["project_id", "paper_id", "seq", "kind", "reaction_ids", "event_ids"];
  rejectUnknownKeys(event, keys, path, keys, "LiveEvent");
  validateId(event.project_id, `${path}.project_id`);
  validateId(event.paper_id, `${path}.paper_id`);
  expectInteger(event.seq, `${path}.seq`, "LiveEvent.seq", 1);
  expectEnum(event.kind, CONTRACT_ENUMS.live_event_kinds, `${path}.kind`, "LiveEvent.kind");
  for (const key of ["reaction_ids", "event_ids"]) {
    expectArray(event[key], `${path}.${key}`, `LiveEvent.${key}`);
    event[key].forEach((id, index) => validateId(id, `${path}.${key}[${index}]`));
  }
  return event;
}

export function validateRenderRequest(request, path = "$") {
  const keys = ["project_id", "paper_id", "structure", "alignment", "width", "height"];
  rejectUnknownKeys(request, keys, path, keys, "RenderRequest");
  validateId(request.project_id, `${path}.project_id`);
  validateId(request.paper_id, `${path}.paper_id`);
  validateMol(request.structure, `${path}.structure`);
  if (request.alignment !== null) {
    const alignmentKeys = ["template_id", "template_revision"];
    rejectUnknownKeys(request.alignment, alignmentKeys, `${path}.alignment`, alignmentKeys, "RenderRequest.alignment");
    validateId(request.alignment.template_id, `${path}.alignment.template_id`);
    expectInteger(request.alignment.template_revision, `${path}.alignment.template_revision`, "template_revision", 1);
  }
  expectInteger(request.width, `${path}.width`, "RenderRequest.width", 1);
  expectInteger(request.height, `${path}.height`, "RenderRequest.height", 1);
  return request;
}

export function validateRenderResult(result, path = "$") {
  const keys = ["svg", "depiction", "alignment", "matched_atoms"];
  rejectUnknownKeys(result, keys, path, keys, "RenderResult");
  expectNonEmptyString(result.svg, `${path}.svg`, "RenderResult.svg");
  validateDepiction(result.depiction, `${path}.depiction`);
  expectEnum(result.alignment, ALIGNMENT_RESULTS, `${path}.alignment`, "RenderResult.alignment");
  expectArray(result.matched_atoms, `${path}.matched_atoms`, "RenderResult.matched_atoms");
  result.matched_atoms.forEach((pair, index) => {
    if (!Array.isArray(pair) || pair.length !== 2) {
      fail("invalid_type", "matched_atoms entries must be [number, number] pairs", `${path}.matched_atoms[${index}]`);
    }
    pair.forEach((atom, atomIndex) => expectInteger(atom, `${path}.matched_atoms[${index}][${atomIndex}]`, "atom index", 0));
  });
  return result;
}

export function validateStructureCandidate(candidate, path = "$") {
  const keys = ["structure", "provider", "input_sha256", "confidence", "warnings"];
  rejectUnknownKeys(candidate, keys, path, keys, "StructureCandidate");
  validateMol(candidate.structure, `${path}.structure`);
  expectEnum(candidate.provider, MOL_PROVIDERS, `${path}.provider`, "StructureCandidate.provider");
  validateSha256(candidate.input_sha256, `${path}.input_sha256`);
  expectNullable(candidate.confidence, `${path}.confidence`, (value, at) => {
    const number = expectFiniteNumber(value, at, "StructureCandidate.confidence");
    if (number < 0 || number > 1) fail("invalid_number", "confidence must be within 0..1", at);
  }, "confidence");
  expectArray(candidate.warnings, `${path}.warnings`, "StructureCandidate.warnings");
  candidate.warnings.forEach((warning, index) => expectString(warning, `${path}.warnings[${index}]`, "warning"));
  return candidate;
}

export function validateSession(session, path = "$") {
  const keys = ["actor", "mode", "capabilities"];
  rejectUnknownKeys(session, keys, path, keys, "Session");
  validateActor(session.actor, `${path}.actor`);
  expectEnum(session.mode, SESSION_MODES, `${path}.mode`, "Session.mode");
  rejectUnknownKeys(session.capabilities, CAPABILITY_KEYS, `${path}.capabilities`, CAPABILITY_KEYS, "Session.capabilities");
  for (const key of CAPABILITY_KEYS) {
    expectBool(session.capabilities[key], `${path}.capabilities.${key}`, `capability ${key}`);
  }
  return session;
}

/* -------------------------------------------------------------------------- */
/* Wire envelopes                                                             */
/* -------------------------------------------------------------------------- */

const ERROR_KEYS = ["code", "message", "current_version", "claim_expires_at", "conflict_event_ids"];

export function validateApiErrorBody(body, path = "$") {
  rejectUnknownKeys(body, ERROR_KEYS, path, ERROR_KEYS, "ApiErrorBody");
  expectEnum(body.code, Object.keys(ERROR_CODE_SET), `${path}.code`, "ApiErrorBody.code");
  expectString(body.message, `${path}.message`, "ApiErrorBody.message");
  expectNullable(body.current_version, `${path}.current_version`, (value, at) => expectInteger(value, at, "current_version", 1), "current_version");
  expectNullable(body.claim_expires_at, `${path}.claim_expires_at`, validateISOTime, "claim_expires_at");
  expectArray(body.conflict_event_ids, `${path}.conflict_event_ids`, "ApiErrorBody.conflict_event_ids");
  body.conflict_event_ids.forEach((id, index) => validateId(id, `${path}.conflict_event_ids[${index}]`));
  return body;
}

const ERROR_CODE_SET = Object.freeze({
  version_conflict: true,
  claim_held: true,
  claim_expired: true,
  claim_required: true,
  not_found: true,
  invalid_payload: true,
  import_conflict: true,
  patch_conflict: true,
  unsupported: true,
  provider_unavailable: true,
});

export const API_ERROR_CODES = Object.freeze(Object.keys(ERROR_CODE_SET));

export function validateApiFailure(failure, path = "$") {
  rejectUnknownKeys(failure, ["ok", "error"], path, ["ok", "error"], "ApiFailure");
  if (failure.ok !== false) fail("invalid_response", 'ApiFailure.ok must be false', `${path}.ok`);
  validateApiErrorBody(failure.error, `${path}.error`);
  return failure;
}

export function validatePage(page, itemValidator = null, path = "$") {
  rejectUnknownKeys(page, ["items", "next_cursor"], path, ["items", "next_cursor"], "Page");
  expectArray(page.items, `${path}.items`, "Page.items");
  if (itemValidator) page.items.forEach((item, index) => itemValidator(item, `${path}.items[${index}]`));
  expectNullable(page.next_cursor, `${path}.next_cursor`, expectString, "Page.next_cursor");
  return page;
}

export function validateImportResult(result, path = "$") {
  const keys = ["import_id", "paper_id", "seq"];
  rejectUnknownKeys(result, keys, path, keys, "ImportResult");
  validateId(result.import_id, `${path}.import_id`);
  validateId(result.paper_id, `${path}.paper_id`);
  expectInteger(result.seq, `${path}.seq`, "ImportResult.seq", 1);
  return result;
}

export function validatePublishCommitPaper(paper, path = "$") {
  const keys = ["paper", "reactions", "seq", "paper_snapshot_sha256", "media_ids"];
  rejectUnknownKeys(paper, keys, path, keys, "PublishCommitPaper");
  validatePaper(paper.paper, `${path}.paper`);
  expectArray(paper.reactions, `${path}.reactions`, "PublishCommitPaper.reactions");
  paper.reactions.forEach((reaction, index) => validateReaction(reaction, `${path}.reactions[${index}]`));
  expectInteger(paper.seq, `${path}.seq`, "PublishCommitPaper.seq", 1);
  validateSha256(paper.paper_snapshot_sha256, `${path}.paper_snapshot_sha256`);
  expectArray(paper.media_ids, `${path}.media_ids`, "PublishCommitPaper.media_ids");
  paper.media_ids.forEach((id, index) => validateId(id, `${path}.media_ids[${index}]`));
  return paper;
}

export function validatePublishCommit(request, path = "$") {
  const keys = ["publication_id", "project", "papers"];
  rejectUnknownKeys(request, keys, path, keys, "PublishCommitRequest");
  validateId(request.publication_id, `${path}.publication_id`);
  validateProject(request.project, `${path}.project`);
  expectArray(request.papers, `${path}.papers`, "PublishCommitRequest.papers");
  request.papers.forEach((paper, index) => {
    validatePublishCommitPaper(paper, `${path}.papers[${index}]`);
    if (paper.paper.project_id !== request.project.project_id) {
      fail("unknown_reference", "published paper does not belong to the project", `${path}.papers[${index}].paper.project_id`);
    }
  });
  return request;
}
