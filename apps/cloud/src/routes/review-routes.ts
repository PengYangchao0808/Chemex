/**
 * Collaboration write routes: the three claim verbs, `POST X/review`, the WebSocket
 * upgrade and the paper patch export. Every mutation is forwarded to the paper's
 * Durable Object, which owns the transaction boundary.
 */

import { requireRole } from "../auth";
import { param, type RouteContext } from "../context";
import { ApiError } from "../errors";
import { acquireClaim, forwardWebSocket, releaseClaim, renewClaim, submitReview } from "../do-client";
import { readJsonBody, okEnvelope } from "../http";
import { readAcl, resolveProject } from "../publications";
import type { PaperRef } from "../do-client";

async function paperRef(context: RouteContext): Promise<PaperRef> {
  const projectId = param(context, "project_id");
  const paperId = param(context, "paper_id");
  const { index } = await resolveProject(context.deps.env.MEDIA, projectId);
  if (!index.papers.some((published) => published.paper_id === paperId)) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  const acl = await readAcl(context.deps.env.MEDIA, index.publication_id);
  requireRole(context.identity, "reviewer", acl);
  return { publication_id: index.publication_id, project_id: projectId, paper_id: paperId };
}

export async function claimCreateRoute(context: RouteContext): Promise<Response> {
  const ref = await paperRef(context);
  return okEnvelope(await acquireClaim(context.deps.env, ref, context.identity.actor_id));
}

export async function claimRenewRoute(context: RouteContext): Promise<Response> {
  const ref = await paperRef(context);
  return okEnvelope(await renewClaim(context.deps.env, ref, param(context, "claim_id"), context.identity.actor_id));
}

export async function claimReleaseRoute(context: RouteContext): Promise<Response> {
  const ref = await paperRef(context);
  // Optional compare-and-release: the caller's last known expiry. A refresh by
  // the same subject resumes the same claim id, so a stale "release on leave"
  // from the previous page must not drop the lease the new page renewed.
  const expiresAt = context.url.searchParams.get("expires_at");
  await releaseClaim(context.deps.env, ref, param(context, "claim_id"), context.identity.actor_id, expiresAt);
  return new Response(null, { status: 204 });
}

export async function reviewRoute(context: RouteContext): Promise<Response> {
  const ref = await paperRef(context);
  const body = (await readJsonBody(context.request, "ReviewCommand")) as Record<string, unknown>;
  // The path is authoritative; a command whose ids disagree with it is rejected.
  for (const key of ["project_id", "paper_id", "reaction_id"] as const) {
    if (body[key] !== undefined && body[key] !== context.params[key]) {
      throw new ApiError("invalid_payload", `ReviewCommand.${key} does not match the request path`);
    }
  }
  const command = {
    ...body,
    project_id: context.params.project_id,
    paper_id: context.params.paper_id,
    reaction_id: context.params.reaction_id,
  };
  const ack = await submitReview(
    context.deps.env,
    ref,
    { actor_id: context.identity.actor_id, display_name: context.identity.display_name },
    command,
  );
  return okEnvelope(ack);
}

/** `GET R/live?after_seq=n` — replay-then-stream over the Durable Object socket. */
export async function liveRoute(context: RouteContext): Promise<Response> {
  const upgrade = context.request.headers.get("Upgrade") ?? context.request.headers.get("upgrade");
  if (upgrade === null || upgrade.toLowerCase() !== "websocket") {
    throw new ApiError("invalid_payload", "GET live requires a WebSocket upgrade", { status: 426 });
  }
  const ref = await paperRef(context);
  return forwardWebSocket(context.deps.env, ref, context.request);
}
