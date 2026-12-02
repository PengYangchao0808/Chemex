/**
 * Public read routes: session, catalog, reaction detail, media bytes and patch
 * export. Every one reads from the committed publication index and the Durable
 * Object; none can see an unfinished commit.
 */

import {
  exportPaperPatch,
  getCollaboration,
  getProject,
  getPublishedPaper,
  getPublishedReaction,
  listPapers,
  listProjects,
  listReactions,
} from "../catalog";
import { param, type RouteContext } from "../context";
import { ApiError } from "../errors";
import { okEnvelope } from "../http";
import { readMedia } from "../media";
import { resolveProject, type PublicationMediaEntry } from "../publications";
import type { Session } from "../contracts";

export async function sessionRoute(context: RouteContext): Promise<Response> {
  const { identity } = context;
  const review = identity.roles.includes("reviewer") || identity.roles.includes("publisher");
  const publish = identity.roles.includes("publisher");
  const session: Session = {
    actor: { actor_id: identity.actor_id, display_name: identity.display_name },
    mode: "cloud",
    capabilities: {
      workspace_write: false,
      review,
      native_clipboard: false,
      ocsr: true,
      export_patch: true,
      publish,
    },
  };
  return okEnvelope(session);
}

export async function projectsRoute(context: RouteContext): Promise<Response> {
  return okEnvelope(await listProjects(context.deps.env, context.url));
}

export async function projectRoute(context: RouteContext): Promise<Response> {
  return okEnvelope(await getProject(context.deps.env, param(context, "project_id")));
}

export async function collaborationRoute(context: RouteContext): Promise<Response> {
  return okEnvelope(await getCollaboration(
    context.deps.env,
    param(context, "project_id"),
    context.identity.actor_id,
    context.deps.now ?? (() => new Date()),
  ));
}

export async function papersRoute(context: RouteContext): Promise<Response> {
  return okEnvelope(await listPapers(context.deps.env, param(context, "project_id"), context.url));
}

export async function paperRoute(context: RouteContext): Promise<Response> {
  const { paper, counts } = await getPublishedPaper(
    context.deps.env,
    param(context, "project_id"),
    param(context, "paper_id"),
  );
  return okEnvelope({ ...paper, counts });
}

export async function reactionsRoute(context: RouteContext): Promise<Response> {
  return okEnvelope(
    await listReactions(context.deps.env, param(context, "project_id"), param(context, "paper_id"), context.url),
  );
}

export async function reactionRoute(context: RouteContext): Promise<Response> {
  const detail = await getPublishedReaction(
    context.deps.env,
    param(context, "project_id"),
    param(context, "paper_id"),
    param(context, "reaction_id"),
  );
  return okEnvelope(detail);
}

/** Published media bytes, resolved through `media_id -> sha256` in the manifest. */
export async function mediaRoute(context: RouteContext): Promise<Response> {
  const projectId = param(context, "project_id");
  const paperId = param(context, "paper_id");
  const mediaId = param(context, "media_id");
  const { manifest } = await resolveProject(context.deps.env.MEDIA, projectId);
  const published = manifest.papers.find((paper) => paper.paper_id === paperId);
  if (published === undefined) {
    throw new ApiError("not_found", `paper ${JSON.stringify(paperId)} is not part of this publication`);
  }
  const entry = published.media.find((media: PublicationMediaEntry) => media.media_id === mediaId);
  if (entry === undefined) {
    throw new ApiError("not_found", `media ${JSON.stringify(mediaId)} is not published for this paper`);
  }
  const blob = await readMedia(context.deps.env.MEDIA, entry.sha256);
  if (blob === null) {
    throw new ApiError("not_found", `published bytes for media ${JSON.stringify(mediaId)} are missing`);
  }
  return new Response(blob.bytes, {
    status: 200,
    headers: {
      "content-type": blob.contentType,
      "cache-control": "public, max-age=31536000, immutable",
      etag: `"sha256:${entry.sha256}"`,
    },
  });
}

/** Published context-page bytes, resolved by the source/page map frozen at commit. */
export async function sourcePageRoute(context: RouteContext): Promise<Response> {
  const projectId = param(context, "project_id");
  const paperId = param(context, "paper_id");
  const sourceId = param(context, "source_id");
  const page = Number(param(context, "page"));
  if (!Number.isSafeInteger(page) || page < 1) {
    throw new ApiError("invalid_payload", "context page number must be a positive integer");
  }
  const { manifest } = await resolveProject(context.deps.env.MEDIA, projectId);
  const published = manifest.papers.find((candidate) => candidate.paper_id === paperId);
  const entry = published?.pages?.find((candidate) => candidate.source_id === sourceId && candidate.page === page);
  if (entry === undefined) {
    throw new ApiError("not_found", `context page ${sourceId}#${page} is not published for this paper`);
  }
  const blob = await readMedia(context.deps.env.MEDIA, entry.sha256);
  if (blob === null) throw new ApiError("not_found", `published bytes for context page ${sourceId}#${page} are missing`);
  return new Response(blob.bytes, {
    status: 200,
    headers: {
      "content-type": entry.content_type,
      "cache-control": "public, max-age=31536000, immutable",
      etag: `"sha256:${entry.sha256}"`,
    },
  });
}

export async function patchRoute(context: RouteContext): Promise<Response> {
  const patch = await exportPaperPatch(
    context.deps.env,
    param(context, "project_id"),
    param(context, "paper_id"),
  );
  return okEnvelope(patch);
}

