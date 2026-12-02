/**
 * Publication routes: content-addressed asset upload and the immutable commit.
 *
 * `POST /publications/{id}/assets/{sha256}` accepts bytes only when they hash to
 * the sha256 in the URL. `POST /publications/{id}/commit` validates the snapshot
 * digests and all referenced assets, seeds the paper objects, then publishes the
 * manifest and finally the project pointer (so an unfinished commit is invisible).
 */

import { requireRole } from "../auth";
import { runtime } from "../contracts";
import { param, type RouteContext } from "../context";
import { ApiError } from "../errors";
import { okEnvelope, readJsonBody } from "../http";
import { putMedia } from "../media";
import { commitPublication } from "../publications";

export async function assetUploadRoute(context: RouteContext): Promise<Response> {
  requireRole(context.identity, "publisher");
  const publicationId = param(context, "publication_id");
  const declared = param(context, "sha256");
  if (!/^[0-9a-f]{64}$/.test(declared)) {
    throw new ApiError("invalid_payload", "asset path segment must be a lowercase hex sha256 digest");
  }
  const body = await context.request.arrayBuffer();
  if (body.byteLength === 0) {
    throw new ApiError("invalid_payload", "an asset upload must not be empty");
  }
  const contentType = context.request.headers.get("content-type") ?? "application/octet-stream";
  const uploaded = await putMedia(context.deps.env.MEDIA, declared, body, contentType);
  return okEnvelope({
    publication_id: publicationId,
    media_key: `media/${uploaded.sha256}`,
    sha256: uploaded.sha256,
    bytes: uploaded.bytes,
  });
}

export async function commitRoute(context: RouteContext): Promise<Response> {
  requireRole(context.identity, "publisher");
  const publicationId = param(context, "publication_id");
  const body = (await readJsonBody(context.request, "PublishCommitRequest")) as Record<string, unknown>;
  if (body.publication_id !== publicationId) {
    throw new ApiError("invalid_payload", "PublishCommitRequest.publication_id does not match the request path");
  }
  const result = await commitPublication(
    context.deps.env,
    body,
    { actor_id: context.identity.actor_id, email: context.identity.email },
    { now: context.deps.now },
  );
  // Keep the serializer honest: the result type is frozen in contracts/v2/api.ts.
  const checked = result as { publication_id: string; committed_at: string };
  runtime.validateISOTime(checked.committed_at, "$.committed_at");
  return okEnvelope(checked);
}
