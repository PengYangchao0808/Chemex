/**
 * Content-addressed media in R2.
 *
 * The object key *is* the digest: `media/<sha256>`. An upload is accepted only when
 * the bytes hash to the sha256 in the URL, so a publication manifest can never
 * reference bytes that were tampered with or truncated in flight.
 */

import { runtime } from "./contracts";
import { ApiError } from "./errors";
import type { R2BucketLike } from "./env";

export const MEDIA_PREFIX = "media/";

export function mediaKey(sha256: string): string {
  return `${MEDIA_PREFIX}${sha256}`;
}

export interface UploadedMedia {
  sha256: string;
  bytes: number;
}

/**
 * Verify the declared digest and store the bytes.
 * A mismatch is rejected before anything is written to R2.
 */
export async function putMedia(
  bucket: R2BucketLike,
  declaredSha256: string,
  body: ArrayBuffer,
  contentType: string,
): Promise<UploadedMedia> {
  const bytes = new Uint8Array(body);
  const actual = runtime.sha256Hex(bytes);
  if (actual !== declaredSha256) {
    throw new ApiError(
      "invalid_payload",
      `uploaded bytes hash to ${actual}, not the ${declaredSha256} in the URL; upload rejected`,
    );
  }
  await bucket.put(mediaKey(actual), body, {
    httpMetadata: { contentType: contentType === "" ? "application/octet-stream" : contentType },
    customMetadata: { sha256: actual },
  });
  return { sha256: actual, bytes: bytes.length };
}

export async function hasMedia(bucket: R2BucketLike, sha256: string): Promise<boolean> {
  return (await bucket.head(mediaKey(sha256))) !== null;
}

export async function readMedia(
  bucket: R2BucketLike,
  sha256: string,
): Promise<{ bytes: ArrayBuffer; contentType: string } | null> {
  const object = await bucket.get(mediaKey(sha256));
  if (object === null) return null;
  return {
    bytes: await object.arrayBuffer(),
    contentType: object.httpMetadata?.contentType ?? "application/octet-stream",
  };
}
