/**
 * ChemEx v0.2.0 — frozen file and wire model (TASKBOOK §3.2).
 *
 * Type-only declarations plus frozen enumeration arrays. There is deliberately no
 * runtime logic here: validators live in `./runtime.mjs`, endpoint payloads and error
 * codes in `./api.ts`.
 *
 * Constraints (D4):
 * - no `enum`, no parameter properties, no `namespace`, no decorators;
 * - every export is either a type alias or a plain `as const` array, so Node 24
 *   type stripping can import this file directly and Vite/esbuild can consume it.
 * - field names, optionality and nullability are byte-faithful to TASKBOOK §3.2.
 *   Every field is required unless the declared type includes `null`.
 */

export type Id = string;
export type Sha256 = string;
export type ISOTime = string;
export type BBox = [number, number, number, number];
export type Ref = { project_id: Id; paper_id: Id };
export type ReactionRef = Ref & { reaction_id: Id };

export type Status = "pending" | "verified" | "flagged" | "rejected";
export type Qty = {
  raw: string;
  operator: "=" | "<" | ">" | "<=" | ">=" | "~" | "range" | "not_reported" | null;
  value: number | null;
  range: { min: number; max: number } | null;
  unit: string | null;
};
export type Field<T> = {
  state: "reported" | "not_reported" | "unresolved";
  value: T | null;
  evidence_ids: Id[];
  origin: "experiment" | "template" | "human" | "unknown";
};
export type Counts = {
  papers: number;
  reactions: number;
  pending: number;
  verified: number;
  flagged: number;
  rejected: number;
};
export type Project = {
  schema_version: "2.0.0";
  project_id: Id;
  title: string;
  description: string;
  created_at: ISOTime;
};
export type Source = {
  source_id: Id;
  kind: "main" | "si" | "workbook" | "figure" | "other";
  label: string;
  sha256: Sha256 | null;
  media_id: Id | null;
  page_count: number | null;
};
export type Evidence = {
  evidence_id: Id;
  source_id: Id | null;
  anchor:
    | { kind: "page"; page: number; bbox: BBox | null }
    | { kind: "seed_row"; sheet: string; row: number; cell: string | null }
    | { kind: "unresolved"; source_label: string };
  quote: string | null;
  entry_label: string | null;
};
export type SourceCrop = {
  crop_id: Id;
  evidence_id: Id;
  source_id: Id;
  page: number;
  bbox: BBox;
  media_id: Id;
  sha256: Sha256;
  width_px: number;
  height_px: number;
};
export type Mol = {
  canonical_smiles: string | null;
  molblock_v3000: string | null;
  coordinate_origin: "none" | "document" | "chemdraw" | "ocsr" | "editor" | "generated";
  source_crop_id: Id | null;
  depiction: {
    basis: "native" | "template" | "generated";
    template_id: Id | null;
    template_revision: number | null;
    aligned_molblock_v3000: string | null;
    rotate_quarters: 0 | 1 | 2 | 3;
    flip_x: boolean;
    flip_y: boolean;
  };
};
export type Participant = {
  participant_id: Id;
  role: "substrate" | "reagent" | "catalyst" | "additive" | "product" | "byproduct" | "other";
  label: string | null;
  structure: Field<Mol>;
  equivalents: Field<Qty>;
};
export type Conditions = {
  temperature: Field<Qty>;
  time: Field<Qty>;
  concentration: Field<Qty>;
  atmosphere: Field<string>;
  scale: Field<Qty>;
  solvents: Field<{ name: string; ratio: string | null; volume: Qty | null }[]>;
  equivalents: Field<{ participant_id: Id | null; label: string; amount: Qty | null }[]>;
  catalysts: Field<string[]>;
  additives: Field<string[]>;
  other: Field<{ name: string; reported_text: string }[]>;
};
export type Outcome = {
  outcome_id: Id;
  product_id: Id | null;
  role: "desired" | "competing" | "side" | "unassigned";
  yield: Field<{ measure: Qty; basis: "isolated" | "nmr" | "crude" | "lcms" |
    "unknown" | "not_reported"; scope: "single_step" | "sequence" | "global" | "not_reported" }>;
  selectivity: Field<{ kind: "dr" | "ee" | "rr" | "er" | "other"; raw: string;
    ratio_parts: number[] | null; percent: number | null; assignment: string | null }[]>;
};
export type AutoFlag = {
  flag_id: Id;
  code: string;
  severity: "info" | "warning" | "error";
  message: string;
  field_path: string | null;
  evidence_ids: Id[];
  rule_version: string;
};
export type Check = {
  result: "unchecked" | "matched" | "not_reported" | "needs_fix";
  evidence_ids: Id[];
  reason: string | null;
};
export type Checks = {
  structures: Check; conditions: Check; outcomes: Check; provenance: Check;
};
export type Template = {
  template_id: Id;
  revision: number;
  scope_label: string;
  role: Participant["role"];
  source_reaction_id: Id;
  source_participant_id: Id;
  source_crop_id: Id;
  molblock_v3000: string;
  created_by: Id;
  created_at: ISOTime;
};
export type Paper = Ref & {
  schema_version: "2.0.0";
  title: string;
  doi: string | null;
  journal: string | null;
  year: number | null;
  corresponding_authors: string[];
  sources: Source[];
  templates: Template[];
};
export type Reaction = ReactionRef & {
  schema_version: "2.0.0";
  version: number;
  entry_label: string;
  scheme_label: string | null;
  template_ref: Id | null;
  legacy: {
    paper_id: Id; run_id: Id; experiment_id: Id; package_revision: number;
    baseline_sha256: Sha256;
  } | null;
  description: Field<string>;
  reactants: Participant[];
  reagents: Participant[];
  products: Participant[];
  conditions: Conditions;
  outcomes: Outcome[];
  evidence: Evidence[];
  source_crops: SourceCrop[];
  auto_flags: AutoFlag[];
  checks: Checks;
  status: Status;
  last_decision: {
    event_id: Id;
    actor_id: Id;
    at: ISOTime;
    tag: "structure" | "conditions" | "outcome" | "evidence" | "out_of_scope" | "other" | null;
    note: string | null;
  } | null;
  updated_at: ISOTime;
};
export type Proposal = {
  proposal_id: Id;
  baseline_sha256: Sha256;
  candidate: Reaction;
};
export type ReactionFile = Ref & {
  schema_version: "2.0.0";
  seq: number;
  reactions: Reaction[];
  proposals: Proposal[];
};

export type Actor = { actor_id: Id; display_name: string };
export type Edit =
  | { kind: "description"; value: Field<string> }
  | { kind: "conditions"; value: Conditions }
  | { kind: "outcomes"; value: Outcome[] }
  | { kind: "participants"; reactants: Participant[]; reagents: Participant[]; products: Participant[] }
  | { kind: "structure"; participant_id: Id; value: Field<Mol> }
  | { kind: "pose"; participant_id: Id; value: Mol["depiction"] }
  | { kind: "checks"; value: Checks };

export type DecisionTag = NonNullable<NonNullable<Reaction["last_decision"]>["tag"]>;
export type Operation =
  | { kind: "edit"; changes: [Edit, ...Edit[]]; note: string | null }
  | { kind: "verify"; checks: Checks }
  | { kind: "flag"; tag: DecisionTag; note: string | null }
  | { kind: "reject"; tag: DecisionTag; note: string }
  | { kind: "undo"; target_event_id: Id }
  | { kind: "adopt_proposal"; proposal_id: Id }
  | { kind: "set_template"; participant_id: Id; crop_id: Id; scope_label: string };

export type Claim = Ref & {
  claim_id: Id; actor_id: Id; expires_at: ISOTime;
};
export type ReviewCommand = ReactionRef & {
  client_op_id: Id;
  claim_id: Id;
  expected_version: number;
  operation: Operation;
};
export type ReviewEvent = ReactionRef & {
  event_id: Id;
  client_op_id: Id;
  actor: Actor;
  created_at: ISOTime;
  base_version: number;
  next_version: number;
  baseline_sha256: Sha256 | null;
  operation: Operation;
  before: Reaction;
  after: Reaction;
  template_added: Template | null;
};
export type BaselineImport = {
  import_id: Id;
  package_sha256: Sha256;
  paper: Paper;
  candidates: Reaction[];
};
export type Patch = Ref & {
  schema_version: "2.0.0";
  patch_id: Id;
  publication_id: Id;
  paper_snapshot_sha256: Sha256;
  exported_at: ISOTime;
  events: ReviewEvent[];
};
export type PatchResult = {
  patch_id: Id;
  committed_event_ids: Id[];
  duplicate_event_ids: Id[];
  seq: number;
};
export type JournalPayload =
  | { kind: "ingest"; payload: BaselineImport }
  | { kind: "review"; payload: ReviewEvent }
  | { kind: "apply_patch"; patch_id: Id; events: ReviewEvent[] };

export type JournalLine = Ref & {
  schema_version: "2.0.0";
  seq: number;
  previous_sha256: Sha256 | null;
  line_sha256: Sha256;
  created_at: ISOTime;
  body: JournalPayload;
};
export type LiveEvent = Ref & {
  seq: number;
  kind: "ingested" | "review_committed" | "patch_applied" | "resync";
  reaction_ids: Id[];
  event_ids: Id[];
};
export type RenderRequest = Ref & {
  structure: Mol;
  alignment: { template_id: Id; template_revision: number } | null;
  width: number;
  height: number;
};
export type RenderResult = {
  svg: string;
  depiction: Mol["depiction"];
  alignment: "native" | "aligned" | "generated" | "no_match" | "ambiguous" | "timed_out";
  matched_atoms: [number, number][];
};
export type StructureCandidate = {
  structure: Mol;
  provider: "molscribe" | "indigo" | "rdkit";
  input_sha256: Sha256;
  confidence: number | null;
  warnings: string[];
};
export type OcsrInput =
  | { kind: "image"; file: Blob }
  | { kind: "crop"; paper: Ref; crop_id: Id; bbox_in_crop: BBox };
export type ClipboardFormat = "cdx" | "cdxml" | "molfile" | "smiles";
export type ClipboardPayload = {
  format: ClipboardFormat; content: Blob;
};
export type Session = {
  actor: Actor;
  mode: "local" | "cloud";
  capabilities: {
    workspace_write: boolean; review: boolean; native_clipboard: boolean;
    ocsr: boolean; export_patch: boolean; publish: boolean;
  };
};
export type ExportFormat = "review-package" | "experiments" | "ml-dataset" |
  "rph" | "xlsx" | "verified-sdf";

/* -------------------------------------------------------------------------- */
/* Frozen enumerations                                                        */
/*                                                                            */
/* The literal unions above are the normative declarations. These arrays are   */
/* the same members in canonical order, so runtime code and cross-language     */
/* tests can iterate them without re-declaring the vocabulary. `runtime.mjs`   */
/* keeps its own frozen copies and `wire.test.mjs` asserts both agree.         */
/* -------------------------------------------------------------------------- */

export const STATUS_VALUES = ["pending", "verified", "flagged", "rejected"] as const satisfies readonly Status[];
export const FIELD_STATES = ["reported", "not_reported", "unresolved"] as const satisfies readonly Field<string>["state"][];
export const FIELD_ORIGINS = ["experiment", "template", "human", "unknown"] as const satisfies readonly Field<string>["origin"][];
export const QTY_OPERATORS = ["=", "<", ">", "<=", ">=", "~", "range", "not_reported"] as const satisfies readonly NonNullable<Qty["operator"]>[];
export const SOURCE_KINDS = ["main", "si", "workbook", "figure", "other"] as const satisfies readonly Source["kind"][];
export const EVIDENCE_ANCHOR_KINDS = ["page", "seed_row", "unresolved"] as const;
export const COORDINATE_ORIGINS = ["none", "document", "chemdraw", "ocsr", "editor", "generated"] as const satisfies readonly Mol["coordinate_origin"][];
export const DEPICTION_BASES = ["native", "template", "generated"] as const satisfies readonly Mol["depiction"]["basis"][];
export const PARTICIPANT_ROLES = ["substrate", "reagent", "catalyst", "additive", "product", "byproduct", "other"] as const satisfies readonly Participant["role"][];
export const OUTCOME_ROLES = ["desired", "competing", "side", "unassigned"] as const satisfies readonly Outcome["role"][];
export const YIELD_BASES = ["isolated", "nmr", "crude", "lcms", "unknown", "not_reported"] as const satisfies readonly NonNullable<Outcome["yield"]["value"]>["basis"][];
export const YIELD_SCOPES = ["single_step", "sequence", "global", "not_reported"] as const satisfies readonly NonNullable<Outcome["yield"]["value"]>["scope"][];
export const SELECTIVITY_KINDS = ["dr", "ee", "rr", "er", "other"] as const satisfies readonly NonNullable<Outcome["selectivity"]["value"]>[number]["kind"][];
export const SEVERITIES = ["info", "warning", "error"] as const satisfies readonly AutoFlag["severity"][];
export const CHECK_RESULTS = ["unchecked", "matched", "not_reported", "needs_fix"] as const satisfies readonly Check["result"][];
export const CHECK_KEYS = ["structures", "conditions", "outcomes", "provenance"] as const;
export const DECISION_TAGS = ["structure", "conditions", "outcome", "evidence", "out_of_scope", "other"] as const satisfies readonly DecisionTag[];
export const EDIT_KINDS = ["description", "conditions", "outcomes", "participants", "structure", "pose", "checks"] as const satisfies readonly Edit["kind"][];
export const OPERATION_KINDS = ["edit", "verify", "flag", "reject", "undo", "adopt_proposal", "set_template"] as const satisfies readonly Operation["kind"][];
export const JOURNAL_PAYLOAD_KINDS = ["ingest", "review", "apply_patch"] as const satisfies readonly JournalPayload["kind"][];
export const LIVE_EVENT_KINDS = ["ingested", "review_committed", "patch_applied", "resync"] as const satisfies readonly LiveEvent["kind"][];
export const MOL_PROVIDERS = ["molscribe", "indigo", "rdkit"] as const satisfies readonly StructureCandidate["provider"][];
export const ALIGNMENT_RESULTS = ["native", "aligned", "generated", "no_match", "ambiguous", "timed_out"] as const satisfies readonly RenderResult["alignment"][];
export const CLIPBOARD_FORMATS = ["cdx", "cdxml", "molfile", "smiles"] as const satisfies readonly ClipboardFormat[];
export const EXPORT_FORMATS = ["review-package", "experiments", "ml-dataset", "rph", "xlsx", "verified-sdf"] as const satisfies readonly ExportFormat[];
export const SESSION_MODES = ["local", "cloud"] as const satisfies readonly Session["mode"][];
export const CAPABILITY_KEYS = ["workspace_write", "review", "native_clipboard", "ocsr", "export_patch", "publish"] as const satisfies readonly (keyof Session["capabilities"])[];
export const OCSR_INPUT_KINDS = ["image", "crop"] as const satisfies readonly OcsrInput["kind"][];
