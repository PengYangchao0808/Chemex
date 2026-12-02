/**
 * Typed facade over the frozen contract runtime (`contracts/v2/runtime.mjs`, W0-A).
 *
 * The runtime is plain ESM with JSDoc types and deliberately has no `.d.ts` (D4:
 * the contract is shared by Node, Python and the Worker). We import it once here
 * and declare the slice the cloud state machine uses, so the rest of the cloud
 * code has one narrow, typed seam instead of raw `any` every time a command or
 * event has to be validated.
 */

// @ts-ignore -- shared zero-dependency ESM contract module (W0-A); no declaration file by design.
import * as shared from "../../../contracts/v2/runtime.mjs";

import type {
  Claim,
  LiveEvent,
  Patch,
  Paper,
  Project,
  Proposal,
  Reaction,
  ReviewCommand,
  ReviewEvent,
  Session,
  Source,
  SourceCrop,
  Template,
} from "../../../contracts/v2/model";
import type { ApiErrorBody, Page, PublishCommitRequest, PublishCommitResult } from "../../../contracts/v2/api";

export type { Claim, LiveEvent, Patch, Paper, Project, Proposal, Reaction, ReviewCommand, ReviewEvent, Session, Source, SourceCrop, Template };
export type { ApiErrorBody, Page, PublishCommitRequest, PublishCommitResult };

/** Raised by every runtime validator; carries a stable `code` and JSON path. */
export interface ContractErrorLike extends Error {
  code: string;
  path: string;
}

interface SharedRuntime {
  SCHEMA_VERSION: string;
  ContractError: new (code: string, message: string, path?: string) => ContractErrorLike;
  canonicalJson(value: unknown): string;
  sha256Hex(data: string | Uint8Array): string;
  encodeReactionId(parts: { project_id: string; paper_id: string; run_id: string; experiment_id: string }): string;
  decodeReactionId(id: string): { project_id: string; paper_id: string; run_id: string; experiment_id: string };
  validateId(value: unknown, path?: string): string;
  validateSha256(value: unknown, path?: string): string;
  validateISOTime(value: unknown, path?: string): string;
  validateProject(value: unknown, path?: string): Project;
  validatePaper(value: unknown, path?: string): Paper;
  validateReaction(value: unknown, path?: string): Reaction;
  validateClaim(value: unknown, path?: string): Claim;
  validateReviewCommand(value: unknown, path?: string): ReviewCommand;
  validateReviewEvent(value: unknown, path?: string): ReviewEvent;
  validateLiveEvent(value: unknown, path?: string): LiveEvent;
  validatePatch(value: unknown, path?: string): Patch;
  validatePublishCommit(value: unknown, path?: string): PublishCommitRequest;
  validateSession(value: unknown, path?: string): Session;
  validateApiErrorBody(value: unknown, path?: string): ApiErrorBody;
  validatePage(value: unknown, itemValidator?: ((value: unknown, path?: string) => unknown) | null, path?: string): Page<unknown>;
  validateCounts(value: unknown, path?: string): unknown;
}

export const runtime = shared as unknown as SharedRuntime;

/** True when `error` is a `ContractError` from the shared runtime. */
export function isContractError(error: unknown): error is ContractErrorLike {
  return (
    typeof error === "object" &&
    error !== null &&
    "code" in error &&
    "path" in error &&
    typeof (error as ContractErrorLike).code === "string"
  );
}

/** SHA-256 of UTF-8 text or raw bytes (lowercase hex). */
export function sha256Hex(data: string | Uint8Array): string {
  return runtime.sha256Hex(data);
}

/** `sha256Hex(canonicalJson(value))` — the snapshot digest convention (JCS). */
export function digestJson(value: unknown): string {
  return runtime.sha256Hex(runtime.canonicalJson(value));
}

/** Structural equality on the frozen canonical form, not on property order. */
export function sameJson(a: unknown, b: unknown): boolean {
  return runtime.canonicalJson(a) === runtime.canonicalJson(b);
}
