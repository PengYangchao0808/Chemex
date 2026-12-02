/**
 * Transport-neutral handler for `PaperReviewObject`'s internal routes.
 *
 * Kept free of `cloudflare:` imports so the vitest harness can mount the real
 * handler on an in-memory Durable-Object stub. `src/paper-review-object.ts` adds
 * only the WebSocket upgrade and the error envelope on top.
 */

import { DO_ROUTES } from "./do-client";
import { ApiError } from "./errors";
import { matchPath, okEnvelope, readJsonBody } from "./http";
import type { ReviewState } from "./state/engine";

interface Actor {
  actor_id: string;
  display_name: string;
}

export interface HandleOptions {
  /** Called after a *new* event commits (WebSocket fan-out in the real object). */
  onCommit?: (seq: number, reactionId: string, eventId: string) => void;
}

export async function handleDoRequest(
  state: ReviewState,
  request: Request,
  options: HandleOptions = {},
): Promise<Response> {
  const url = new URL(request.url);
  const claimParams = matchPath(DO_ROUTES.claimById, url.pathname);
  const reactionParams = matchPath(DO_ROUTES.reaction, url.pathname);

  if (url.pathname === DO_ROUTES.seed && request.method === "POST") {
    return okEnvelope(state.seed((await readJsonBody(request)) as Parameters<ReviewState["seed"]>[0]));
  }
  if (url.pathname === DO_ROUTES.claim && request.method === "POST") {
    const body = (await readJsonBody(request)) as { actor_id: string };
    return okEnvelope(state.acquireClaim(body.actor_id));
  }
  if (claimParams !== null) {
    const claimId = claimParams.claim_id as string;
    if (request.method === "PATCH") {
      const body = (await readJsonBody(request)) as { actor_id: string };
      return okEnvelope(state.renewClaim(claimId, body.actor_id));
    }
    if (request.method === "DELETE") {
      const body = (await readJsonBody(request)) as { actor_id: string; expires_at?: string | null };
      state.releaseClaim(claimId, body.actor_id, body.expires_at ?? null);
      return new Response(null, { status: 204 });
    }
  }
  if (url.pathname === DO_ROUTES.review && request.method === "POST") {
    const body = (await readJsonBody(request)) as { actor: Actor; command: unknown };
    const ack = state.submitReview(body.command, body.actor);
    if (!ack.replayed) options.onCommit?.(ack.seq, ack.event.reaction_id, ack.event.event_id);
    return okEnvelope({ event: ack.event, seq: ack.seq });
  }
  if (url.pathname === DO_ROUTES.snapshot && request.method === "GET") {
    return okEnvelope(state.snapshot());
  }
  if (reactionParams !== null && request.method === "GET") {
    return okEnvelope(state.reactionDetail(reactionParams.reaction_id as string));
  }
  if (url.pathname === DO_ROUTES.summary && request.method === "GET") {
    return okEnvelope(state.summary());
  }
  if (url.pathname === DO_ROUTES.collaboration && request.method === "GET") {
    return okEnvelope(state.collaboration());
  }
  if (url.pathname === DO_ROUTES.patch && request.method === "GET") {
    return okEnvelope(state.exportPatch());
  }
  if (url.pathname === DO_ROUTES.events && request.method === "GET") {
    return okEnvelope(state.backlog(Number(url.searchParams.get("after_seq") ?? "0")));
  }
  throw new ApiError("not_found", `unknown Durable Object route ${request.method} ${url.pathname}`);
}
