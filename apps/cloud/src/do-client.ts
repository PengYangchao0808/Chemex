/**
 * Typed client for `PaperReviewObject`. Pure (no `cloudflare:` imports) so the
 * Worker, the vitest suite and any script use the same calls, and so the state
 * tests can pair the real engine with an inline Durable-Object namespace.
 */

import type { Claim, Patch, Reaction, ReviewEvent } from "./contracts";
import { objectName, type Env } from "./env";
import { ApiError } from "./errors";
import type { Counts, PaperCollaboration, Snapshot } from "./state/engine";

export const DO_ROUTES = {
  seed: "/internal/seed",
  claim: "/internal/claim",
  claimById: "/internal/claim/:claim_id",
  review: "/internal/review",
  snapshot: "/internal/snapshot",
  reaction: "/internal/reaction/:reaction_id",
  summary: "/internal/summary",
  collaboration: "/internal/collaboration",
  patch: "/internal/patch",
  events: "/internal/events",
  live: "/internal/live",
} as const;

export interface PaperRef {
  publication_id: string;
  project_id: string;
  paper_id: string;
}

export interface SeedPaperInput extends PaperRef {
  snapshot_sha256: string;
  snapshot_seq: number;
  paper: unknown;
  reactions: Reaction[];
  proposals: unknown[];
}

export function doStub(env: Env, ref: PaperRef) {
  return env.PAPER_DO.get(env.PAPER_DO.idFromName(objectName(ref.publication_id, ref.project_id, ref.paper_id)));
}

/** Rebuild a structured `ApiError` from a Durable Object error envelope. */
export async function apiErrorFromResponse(response: Response): Promise<ApiError> {
  let body: unknown = null;
  try {
    body = await response.json();
  } catch {
    body = null;
  }
  const envelope = body as
    | { ok?: boolean; error?: { code?: string; message?: string; current_version?: number | null; claim_expires_at?: string | null; conflict_event_ids?: string[] } }
    | null;
  const error = envelope?.error;
  if (error?.code !== undefined) {
    return new ApiError(error.code as ApiError["code"], error.message ?? "durable object error", {
      status: response.status,
      currentVersion: error.current_version ?? null,
      claimExpiresAt: error.claim_expires_at ?? null,
      conflictEventIds: error.conflict_event_ids ?? [],
    });
  }
  return new ApiError("provider_unavailable", `Durable Object returned HTTP ${response.status} without a JSON envelope`, {
    status: 502,
  });
}

export async function callJson<T>(
  env: Env,
  ref: PaperRef,
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const response = await doStub(env, ref).fetch(new Request(`https://paper-review-object${path}`, init));
  if (!response.ok) throw await apiErrorFromResponse(response);
  const body = (await response.json()) as { ok?: boolean; value?: T };
  if (body.ok !== true || body.value === undefined) {
    throw new ApiError("provider_unavailable", "Durable Object returned a malformed success envelope", { status: 502 });
  }
  return body.value;
}

export function jsonInit(method: string, payload: unknown): RequestInit {
  return {
    method,
    headers: { "content-type": "application/json" },
    body: JSON.stringify(payload),
  };
}

export function seedPaper(env: Env, ref: PaperRef, input: Omit<SeedPaperInput, keyof PaperRef>) {
  return callJson<{ seeded: boolean; seq: number; snapshot_sha256: string }>(
    env,
    ref,
    DO_ROUTES.seed,
    jsonInit("POST", { ...ref, ...input }),
  );
}

export function acquireClaim(env: Env, ref: PaperRef, actorId: string): Promise<Claim> {
  return callJson<Claim>(env, ref, DO_ROUTES.claim, jsonInit("POST", { actor_id: actorId }));
}

export function renewClaim(env: Env, ref: PaperRef, claimId: string, actorId: string): Promise<Claim> {
  return callJson<Claim>(env, ref, `/internal/claim/${encodeURIComponent(claimId)}`, jsonInit("PATCH", { actor_id: actorId }));
}

export async function releaseClaim(
  env: Env,
  ref: PaperRef,
  claimId: string,
  actorId: string,
  expectedExpiresAt: string | null = null,
): Promise<void> {
  const response = await doStub(env, ref).fetch(
    new Request(
      `https://paper-review-object/internal/claim/${encodeURIComponent(claimId)}`,
      jsonInit("DELETE", { actor_id: actorId, expires_at: expectedExpiresAt }),
    ),
  );
  if (!response.ok && response.status !== 204) throw await apiErrorFromResponse(response);
}

export function submitReview(
  env: Env,
  ref: PaperRef,
  actor: { actor_id: string; display_name: string },
  command: unknown,
): Promise<{ event: ReviewEvent; seq: number }> {
  return callJson<{ event: ReviewEvent; seq: number }>(env, ref, DO_ROUTES.review, jsonInit("POST", { actor, command }));
}

export function paperSnapshot(env: Env, ref: PaperRef): Promise<Snapshot> {
  return callJson<Snapshot>(env, ref, DO_ROUTES.snapshot);
}

export function reactionDetail(env: Env, ref: PaperRef, reactionId: string) {
  return callJson<{ reaction: Reaction; proposals: unknown[]; seq: number }>(
    env,
    ref,
    `/internal/reaction/${encodeURIComponent(reactionId)}`,
  );
}

export function paperSummary(env: Env, ref: PaperRef): Promise<Counts> {
  return callJson<Counts>(env, ref, DO_ROUTES.summary);
}

export function paperCollaboration(env: Env, ref: PaperRef): Promise<PaperCollaboration> {
  return callJson<PaperCollaboration>(env, ref, DO_ROUTES.collaboration);
}

export function exportPatch(env: Env, ref: PaperRef): Promise<Patch> {
  return callJson<Patch>(env, ref, DO_ROUTES.patch);
}

/** Forward a WebSocket upgrade to the paper object (replay happens on open). */
export function forwardWebSocket(env: Env, ref: PaperRef, request: Request): Promise<Response> {
  return doStub(env, ref).fetch(
    new Request(`https://paper-review-object${DO_ROUTES.live}${new URL(request.url).search}`, request),
  );
}
