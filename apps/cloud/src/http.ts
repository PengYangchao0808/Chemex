/**
 * HTTP plumbing shared by every `/api/v2` handler: the JSON envelope, cursor
 * paging, path matching and safe body parsing.
 *
 * Nothing here ever produces HTML. The Worker only reaches the SPA asset
 * fallback for non-`/api/` paths; an API failure is always this envelope with
 * `content-type: application/json`.
 */

import { ApiError, toApiError } from "./errors";

export const API_PREFIX = "/api/v2";
export const JSON_CONTENT_TYPE = "application/json; charset=utf-8";

const encoder = new TextEncoder();
const decoder = new TextDecoder();

export function jsonResponse(value: unknown, status = 200, headers: Record<string, string> = {}): Response {
  return new Response(JSON.stringify(value), {
    status,
    headers: { "content-type": JSON_CONTENT_TYPE, "cache-control": "no-store", ...headers },
  });
}

export function okEnvelope(value: unknown, status = 200): Response {
  return jsonResponse({ ok: true, value }, status);
}

export function failureResponse(error: unknown): Response {
  const apiError = toApiError(error);
  return jsonResponse(apiError.toEnvelope(), apiError.status);
}

/** Run a handler, converting every throw into the frozen JSON error envelope. */
export async function withJsonErrors(handler: () => Promise<Response> | Response): Promise<Response> {
  try {
    return await handler();
  } catch (error) {
    return failureResponse(error);
  }
}

/** Parse a JSON request body. An empty or malformed body is `invalid_payload`. */
export async function readJsonBody(request: Request, what = "request body"): Promise<unknown> {
  const text = await request.text();
  if (!text.trim()) throw new ApiError("invalid_payload", `${what} must be a JSON object`);
  try {
    return JSON.parse(text);
  } catch {
    throw new ApiError("invalid_payload", `${what} is not valid JSON`);
  }
}

/* --------------------------------- paging --------------------------------- */

export type PageQuery = { cursor: string | null; limit: number };

const DEFAULT_LIMIT = 50;
const MAX_LIMIT = 200;

export function readPageQuery(url: URL): PageQuery {
  const rawLimit = url.searchParams.get("limit");
  let limit = DEFAULT_LIMIT;
  if (rawLimit !== null) {
    const parsed = Number(rawLimit);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > MAX_LIMIT) {
      throw new ApiError("invalid_payload", `limit must be an integer within 1..${MAX_LIMIT}`);
    }
    limit = parsed;
  }
  const cursor = url.searchParams.get("cursor");
  return { cursor: cursor === null || cursor === "" ? null : cursor, limit };
}

/** Decode an opaque offset cursor; a malformed cursor is not silently page 1. */
export function decodeCursor(cursor: string | null): number {
  if (cursor === null) return 0;
  let parsed: unknown;
  try {
    parsed = JSON.parse(decoder.decode(base64UrlToBytes(cursor)));
  } catch {
    throw new ApiError("invalid_payload", "cursor is not a valid page cursor");
  }
  const offset = (parsed as { o?: unknown } | null)?.o;
  if (typeof offset !== "number" || !Number.isInteger(offset) || offset < 0) {
    throw new ApiError("invalid_payload", "cursor is not a valid page cursor");
  }
  return offset;
}

export function encodeCursor(offset: number): string {
  return bytesToBase64Url(encoder.encode(JSON.stringify({ o: offset })));
}

/** Slice one page out of an already-filtered list. */
export function paginate<T>(items: T[], query: PageQuery): { items: T[]; next_cursor: string | null } {
  const offset = decodeCursor(query.cursor);
  const slice = items.slice(offset, offset + query.limit);
  const next = offset + query.limit;
  return { items: slice, next_cursor: next < items.length ? encodeCursor(next) : null };
}

function bytesToBase64Url(bytes: Uint8Array): string {
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function base64UrlToBytes(cursor: string): Uint8Array {
  const normalized = cursor.replace(/-/g, "+").replace(/_/g, "/");
  const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}

/* --------------------------------- routing --------------------------------- */

export type RouteParams = Record<string, string>;

/**
 * Match `pattern` (`/api/v2/projects/:project_id/papers`) against a pathname.
 * Returns decoded parameters or `null`; segments never span a `/`.
 */
export function matchPath(pattern: string, pathname: string): RouteParams | null {
  const patternParts = pattern.split("/");
  const pathParts = pathname.split("/");
  if (patternParts.length !== pathParts.length) return null;
  const params: RouteParams = {};
  for (let index = 0; index < patternParts.length; index += 1) {
    const expected = patternParts[index] as string;
    const actual = pathParts[index] as string;
    if (expected.startsWith(":")) {
      if (actual === "") return null;
      let decoded: string;
      try {
        decoded = decodeURIComponent(actual);
      } catch {
        return null;
      }
      params[expected.slice(1)] = decoded;
      continue;
    }
    if (expected !== actual) return null;
  }
  return params;
}

