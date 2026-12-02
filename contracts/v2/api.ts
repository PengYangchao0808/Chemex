/**
 * ChemEx v0.2.0 — frozen API surface (TASKBOOK §3.2 types + §3.3 wire protocol).
 *
 * Type-only declarations plus frozen constants: `SCHEMA_VERSION` and `ErrorCode`.
 * No runtime logic. The `./model` import is type-only, so Node 24 type stripping
 * and bundlers can consume this file without resolving `model.ts` at runtime.
 */

import type {
  Claim, ClipboardPayload, Counts, ExportFormat, Id, ISOTime, LiveEvent, Mol,
  OcsrInput, Patch, PatchResult, Paper, Project, Proposal, Reaction, ReactionRef, Ref,
  RenderRequest, RenderResult, ReviewCommand, ReviewEvent, Session, Status,
  StructureCandidate,
} from "./model";

export const SCHEMA_VERSION = "2.0.0" as const;

/**
 * Stable wire error codes (§3.3). `message` is human-readable and may change;
 * the code is the contract. Every error body carries all five fields, unused
 * ones set to `null` (`conflict_event_ids` defaults to `[]`).
 */
export const ErrorCode = {
  version_conflict: "version_conflict",
  claim_held: "claim_held",
  claim_expired: "claim_expired",
  claim_required: "claim_required",
  not_found: "not_found",
  invalid_payload: "invalid_payload",
  import_conflict: "import_conflict",
  patch_conflict: "patch_conflict",
  unsupported: "unsupported",
  provider_unavailable: "provider_unavailable",
} as const;

export type ErrorCode = (typeof ErrorCode)[keyof typeof ErrorCode];

export const ERROR_CODES = [
  "version_conflict",
  "claim_held",
  "claim_expired",
  "claim_required",
  "not_found",
  "invalid_payload",
  "import_conflict",
  "patch_conflict",
  "unsupported",
  "provider_unavailable",
] as const satisfies readonly ErrorCode[];

/* ---------------------------------- paging --------------------------------- */

export type Page<T> = { items: T[]; next_cursor: string | null };
export type PageQuery = { cursor: string | null; limit: number };
export type PaperQuery = PageQuery & {
  query: string; year: number | null; journal: string | null;
  corresponding_author: string | null; status: Status | null;
};
export type ReactionQuery = PageQuery & {
  status: Status | null; abnormal_only: boolean; scope_label: string | null;
};

/* ------------------------------ wire envelopes ----------------------------- */

/** Every JSON success response: `{ok:true,value}`. */
export type ApiSuccess<T> = { ok: true; value: T };
/** Every JSON error response: `{ok:false,error}`. */
export type ApiFailure = { ok: false; error: ApiErrorBody };
export type ApiResponse<T> = ApiSuccess<T> | ApiFailure;

/**
 * `current_version`, `claim_expires_at` and `conflict_event_ids` are always
 * present; fields irrelevant to the specific error are `null`. For conflicts
 * that identify specific events the list is non-empty, otherwise `[]`.
 */
export type ApiErrorBody = {
  code: ErrorCode;
  message: string;
  current_version: number | null;
  claim_expires_at: ISOTime | null;
  conflict_event_ids: Id[];
};

/* --------------------------- endpoint payloads ----------------------------- */

/** `POST P/imports` success value. */
export type ImportResult = { import_id: Id; paper_id: Id; seq: number };
/** `POST X/review` success value. */
export type ReviewAck = { event: ReviewEvent; seq: number };
/** `GET X` success value. */
export type ReactionDetail = { reaction: Reaction; proposals: Proposal[]; seq: number };
/** `POST /projects` request body (same shape as `createProject` input). */
export type CreateProjectInput = { project_id: Id; title: string; description: string };

/** One paper within a publication commit (§3.3 `POST /publications/{id}/commit`). */
export type PublishCommitPaper = {
  paper: Paper;
  reactions: Reaction[];
  seq: number;
  paper_snapshot_sha256: string;
  media_ids: Id[];
};
/** `POST /publications/{publication_id}/commit` request body. */
export type PublishCommitRequest = {
  publication_id: Id;
  project: Project;
  papers: PublishCommitPaper[];
};
/** `POST /publications/{publication_id}/commit` success value. */
export type PublishCommitResult = { publication_id: Id; committed_at: ISOTime };

/* --------------------------------- adapter --------------------------------- */

export interface DataAdapter {
  session(): Promise<Session>;
  listProjects(query: PageQuery): Promise<Page<Project & { counts: Counts }>>;
  createProject(input: { project_id: Id; title: string; description: string }): Promise<Project>;
  listPapers(projectId: Id, query: PaperQuery): Promise<Page<Paper & { counts: Counts }>>;
  getPaper(ref: Ref): Promise<Paper>;
  listReactions(ref: Ref, query: ReactionQuery): Promise<Page<Reaction>>;
  getReaction(ref: ReactionRef): Promise<{ reaction: Reaction; proposals: Proposal[]; seq: number }>;
  importPackage(projectId: Id, file: Blob): Promise<{ import_id: Id; paper_id: Id; seq: number }>;
  readMedia(ref: Ref, mediaId: Id): Promise<Blob>;
  readPage(ref: Ref, sourceId: Id, page: number): Promise<Blob>;
  acquireClaim(ref: Ref): Promise<Claim>;
  renewClaim(claim: Claim): Promise<Claim>;
  /**
   * Release the paper lease. The transport sends the page's last known
   * `expires_at` (`DELETE .../claim/{id}?expires_at=`): the same subject resumes
   * one claim id, so the server treats a stale "release on leave" as a no-op
   * instead of dropping a lease a refreshed page already renewed.
   */
  releaseClaim(claim: Claim): Promise<void>;
  submit(command: ReviewCommand): Promise<{ event: ReviewEvent; seq: number }>;
  subscribe(ref: Ref, afterSeq: number, onEvent: (event: LiveEvent) => void): () => void;
  render(request: RenderRequest): Promise<RenderResult>;
  recognize(input: OcsrInput): Promise<StructureCandidate>;
  parseStructure(input: ClipboardPayload): Promise<StructureCandidate>;
  readNativeClipboard(): Promise<StructureCandidate>;
  writeNativeClipboard(structure: Mol): Promise<void>;
  exportDataset(projectId: Id, format: ExportFormat, verifiedOnly: boolean): Promise<Blob>;
  exportPatch(ref: Ref): Promise<Patch>;
  importPatch(patch: Patch): Promise<PatchResult>;
}
