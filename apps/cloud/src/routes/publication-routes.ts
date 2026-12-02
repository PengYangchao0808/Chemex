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
import { commitPublication, contextPageRef, stageContextPage } from "../publications";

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
  const mediaId = context.url.searchParams.get("media_id") ?? context.request.headers.get("x-chemex-media-id");
  const page = mediaId === null ? null : contextPageRef(mediaId);
  if (page !== null) {
    const signature = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];
    const bytes = new Uint8Array(body);
    if (!signature.every((byte, index) => bytes[index] === byte)) {
      throw new ApiError("invalid_payload", "a mapped context page must contain PNG bytes");
    }
  }
  const uploaded = await putMedia(context.deps.env.MEDIA, declared, body, contentType);
  if (page !== null) await stageContextPage(context.deps.env.MEDIA, publicationId, page, uploaded.sha256);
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
    context.deps.now === undefined ? {} : { now: context.deps.now },
  );
  // Keep the serializer honest: the result type is frozen in contracts/v2/api.ts.
  const checked = result as { publication_id: string; committed_at: string };
  runtime.validateISOTime(checked.committed_at, "$.committed_at");
  return okEnvelope(checked);
}
