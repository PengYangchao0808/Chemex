/**
 * Proxy for the Python chemistry capabilities (`render`, `parse`, `ocsr`) behind a
 * Cloudflare Tunnel.
 *
 * The browser never talks to the lab host directly: the Worker forwards the request
 * with an independent service credential and always answers JSON. A dead tunnel is
 * a structured `502 provider_unavailable` — never an HTML error page, because the
 * SPA fallback must not be able to answer an API call.
 */

import type { Env } from "./env";
import { ApiError } from "./errors";
import { JSON_CONTENT_TYPE } from "./http";

export const CHEM_OPERATIONS = ["render", "parse", "ocsr"] as const;
export type ChemOperation = (typeof CHEM_OPERATIONS)[number];

export interface ChemProxyOptions {
  fetchFn?: typeof fetch;
  timeoutMs?: number;
}

export async function proxyChem(
  env: Env,
  operation: ChemOperation,
  request: Request,
  options: ChemProxyOptions = {},
): Promise<Response> {
  const base = (env.CHEM_SERVICE_URL ?? "").replace(/\/+$/, "");
  if (base === "") {
    throw new ApiError("provider_unavailable", "CHEM_SERVICE_URL is not configured for this environment", {
      status: 502,
    });
  }
  // Bind through a wrapper: workerd's global `fetch` throws "Illegal invocation"
  // when detached from its receiver.
  const fetchFn = options.fetchFn ?? ((input, init) => fetch(input, init));
  const headers = new Headers();
  const contentType = request.headers.get("content-type");
  if (contentType !== null) headers.set("content-type", contentType);
  headers.set("accept", "application/json");
  headers.set("x-chemex-service", `cloud/${env.CHEMEX_ENV ?? "unknown"}`);
  if (env.CHEM_SERVICE_TOKEN !== undefined && env.CHEM_SERVICE_TOKEN !== "") {
    headers.set("authorization", `Bearer ${env.CHEM_SERVICE_TOKEN}`);
  }
  let body: ArrayBuffer | undefined;
  if (request.method !== "GET" && request.method !== "HEAD") body = await request.arrayBuffer();

  let upstream: Response;
  try {
    upstream = await fetchFn(`${base}/api/v2/chem/${operation}`, {
      method: "POST",
      headers,
      body: body ?? null,
      signal: AbortSignal.timeout(options.timeoutMs ?? 30_000),
    });
  } catch (error) {
    throw new ApiError(
      "provider_unavailable",
      `chemistry service is unreachable for /chem/${operation}: ${error instanceof Error ? error.message : String(error)}`,
      { status: 502 },
    );
  }

  const text = await upstream.text();
  let parsed: unknown;
  try {
    parsed = text.trim() === "" ? null : JSON.parse(text);
  } catch {
    throw new ApiError(
      "provider_unavailable",
      `chemistry service answered /chem/${operation} with a non-JSON body (HTTP ${upstream.status})`,
      { status: 502 },
    );
  }
  const failure = parsed as { ok?: boolean; error?: { code?: string; message?: string; current_version?: number | null; claim_expires_at?: string | null; conflict_event_ids?: string[] } } | null;
  if (upstream.ok && failure?.ok === true) {
    return new Response(text, {
      status: upstream.status,
      headers: { "content-type": JSON_CONTENT_TYPE, "cache-control": "no-store" },
    });
  }
  if (failure?.ok === false && failure.error?.code !== undefined) {
    // A structured contract failure from the Python service keeps its code and
    // status, so the client sees the same error it would see locally.
    throw new ApiError(failure.error.code as ApiError["code"], failure.error.message ?? "chemistry service failed", {
      status: upstream.status,
      currentVersion: failure.error.current_version ?? null,
      claimExpiresAt: failure.error.claim_expires_at ?? null,
      conflictEventIds: failure.error.conflict_event_ids ?? [],
    });
  }
  throw new ApiError(
    "provider_unavailable",
    `chemistry service failed /chem/${operation} with HTTP ${upstream.status}`,
    { status: 502 },
  );
}
