/**
 * Minimal structural types for the bindings the Worker uses.
 *
 * They are intentionally *not* imported from `@cloudflare/workers-types`: the same
 * modules are imported by the vitest suite under plain Node, which cannot resolve
 * `cloudflare:` specifiers. `src/worker.ts` is the only file that touches the real
 * workerd bindings, and it passes them in structurally.
 */

export interface DurableObjectIdLike {
  toString(): string;
}

export interface DurableObjectStubLike {
  fetch(request: Request): Promise<Response>;
}

export interface DurableObjectNamespaceLike {
  idFromName(name: string): DurableObjectIdLike;
  get(id: DurableObjectIdLike): DurableObjectStubLike;
}

export interface R2ObjectBodyLike {
  arrayBuffer(): Promise<ArrayBuffer>;
  text(): Promise<string>;
  httpMetadata?: { contentType?: string };
}

export interface R2BucketLike {
  put(key: string, value: ArrayBuffer | Uint8Array | string, options?: Record<string, unknown>): Promise<unknown>;
  get(key: string): Promise<R2ObjectBodyLike | null>;
  head(key: string): Promise<{ key: string } | null>;
  delete(key: string): Promise<void>;
  list(options?: { prefix?: string; cursor?: string; limit?: number }): Promise<{
    objects: Array<{ key: string }>;
    truncated: boolean;
    cursor?: string;
  }>;
}

export interface AssetsFetcherLike {
  fetch(request: Request): Promise<Response>;
}

export interface Env {
  ASSETS: AssetsFetcherLike;
  PAPER_DO: DurableObjectNamespaceLike;
  MEDIA: R2BucketLike;
  /** Python chemistry capabilities behind a Cloudflare Tunnel. */
  CHEM_SERVICE_URL: string;
  /** Independent service credential sent to the tunnel backend (never committed). */
  CHEM_SERVICE_TOKEN?: string;
  /** Access application audience tag. */
  ACCESS_AUD: string;
  /** e.g. `chemex.cloudflareaccess.com`. */
  ACCESS_TEAM_DOMAIN: string;
  /**
   * Optional explicit JWKS URL. Defaults to
   * `https://$ACCESS_TEAM_DOMAIN/cdn-cgi/access/certs`. Deployments that front
   * Access with a custom host (and the local workerd smoke test) set it.
   */
  ACCESS_JWKS_URL?: string;
  CHEMEX_ENV?: string;
  /** Access group names that grant the cloud roles (see `src/auth.ts`). */
  CHEMEX_PUBLISHER_GROUP?: string;
  CHEMEX_REVIEWER_GROUP?: string;
}

/** Deterministic Durable Object name: one instance per published paper. */
export function objectName(publicationId: string, projectId: string, paperId: string): string {
  return `${publicationId}|${projectId}|${paperId}`;
}
