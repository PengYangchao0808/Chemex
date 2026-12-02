/**
 * Cloudflare Access identity for the public endpoint.
 *
 * A request is authenticated by the signed Access JWT, taken from
 * `Cf-Access-Jwt-Assertion` (set by the Access proxy) or the `CF_Authorization`
 * cookie. The signature is verified against the team's JWKS with WebCrypto, and
 * `aud` / `exp` / `nbf` / `iss` are all checked before an identity exists.
 *
 * Roles come from Access *groups* (`groups` and/or `custom.roles` claims; group
 * ids are mapped to the configured names via the env overrides). Per-publication
 * membership, when a publication ACL exists in R2, narrows those roles further.
 */

import { ApiError } from "./errors";

export type CloudRole = "reviewer" | "publisher";

export interface AccessClaims {
  sub: string;
  email?: string;
  aud: string | string[];
  iss: string;
  exp: number;
  nbf?: number;
  iat?: number;
  groups?: Array<string | { id?: string; name?: string }>;
  custom?: { roles?: string[] } & Record<string, unknown>;
}

export interface Identity {
  actor_id: string;
  display_name: string;
  email: string | null;
  roles: CloudRole[];
}

export const DEFAULT_PUBLISHER_GROUP = "chemex-publishers";
export const DEFAULT_REVIEWER_GROUP = "chemex-reviewers";

/** Clock skew allowance for `exp` / `nbf`, in seconds. */
const LEEWAY_SECONDS = 30;
const JWKS_TTL_MS = 5 * 60 * 1000;

export interface AccessOptions {
  teamDomain: string;
  audience: string;
  publisherGroup?: string;
  reviewerGroup?: string;
  /** Explicit JWKS endpoint override (custom Access host / local smoke test). */
  jwksUrl?: string;
  /** Injected for tests; defaults to the global fetch. */
  fetchFn?: typeof fetch;
  /** Injected for tests; milliseconds since the epoch. */
  now?: () => number;
}

interface Jwk {
  kid?: string;
  kty: string;
  n?: string;
  e?: string;
  alg?: string;
}

interface JwksCacheEntry {
  keys: Jwk[];
  fetchedAt: number;
}

export class AccessVerifier {
  private readonly options: AccessOptions;
  private jwksCache: JwksCacheEntry | null = null;
  private readonly fetchFn: typeof fetch;
  private readonly now: () => number;

  constructor(options: AccessOptions) {
    this.options = options;
    // Bind through a wrapper: workerd's global `fetch` throws "Illegal invocation"
    // when detached from its receiver.
    this.fetchFn = options.fetchFn ?? ((input, init) => fetch(input, init));
    this.now = options.now ?? (() => Date.now());
  }

  /** Verify `token` and return its claims, or throw `ApiError` 401. */
  async verify(token: string): Promise<AccessClaims> {
    const parts = token.split(".");
    if (parts.length !== 3) throw unauthorized("Access JWT is malformed");
    const [encodedHeader, encodedPayload, encodedSignature] = parts as [string, string, string];
    let header: { alg?: string; kid?: string };
    let payload: AccessClaims;
    try {
      header = JSON.parse(textDecoder.decode(base64UrlToBytes(encodedHeader))) as { alg?: string; kid?: string };
      payload = JSON.parse(textDecoder.decode(base64UrlToBytes(encodedPayload))) as AccessClaims;
    } catch {
      throw unauthorized("Access JWT is malformed");
    }
    if (header.alg !== "RS256") throw unauthorized(`unsupported Access JWT alg ${JSON.stringify(header.alg)}`);
    const signingInput = `${encodedHeader}.${encodedPayload}`;
    const signature = base64UrlToBytes(encodedSignature);
    const jwks = await this.jwks();
    const candidate = header.kid === undefined ? jwks.keys[0] : jwks.keys.find((key) => key.kid === header.kid);
    if (candidate === undefined) throw unauthorized("Access JWT key id is not in the team JWKS");
    const verified = await this.verifySignature(candidate, textEncoder.encode(signingInput), signature);
    if (!verified) throw unauthorized("Access JWT signature is invalid");
    this.checkClaims(payload);
    if (typeof payload.sub !== "string" || payload.sub.length === 0) {
      throw unauthorized("Access JWT has no subject");
    }
    return payload;
  }

  private checkClaims(claims: AccessClaims): void {
    const nowSeconds = Math.floor(this.now() / 1000);
    if (typeof claims.exp !== "number" || claims.exp + LEEWAY_SECONDS < nowSeconds) {
      throw unauthorized("Access JWT has expired");
    }
    if (typeof claims.nbf === "number" && claims.nbf > nowSeconds + LEEWAY_SECONDS) {
      throw unauthorized("Access JWT is not valid yet");
    }
    const expectedIssuer = `https://${this.options.teamDomain}`;
    if (claims.iss !== expectedIssuer) {
      throw unauthorized(`Access JWT issuer ${JSON.stringify(claims.iss)} is not ${expectedIssuer}`);
    }
    const audiences = Array.isArray(claims.aud) ? claims.aud : [claims.aud];
    if (!audiences.includes(this.options.audience)) {
      throw unauthorized("Access JWT audience does not match this application");
    }
  }

  private async verifySignature(key: Jwk, data: Uint8Array, signature: Uint8Array): Promise<boolean> {
    if (key.kty !== "RSA" || key.n === undefined || key.e === undefined) return false;
    const cryptoKey = await crypto.subtle.importKey(
      "jwk",
      { kty: "RSA", n: key.n, e: key.e, alg: "RS256", ext: true },
      { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
      false,
      ["verify"],
    );
    return crypto.subtle.verify("RSASSA-PKCS1-v1_5", cryptoKey, signature, data);
  }

  private async jwks(): Promise<JwksCacheEntry> {
    if (this.jwksCache !== null && this.now() - this.jwksCache.fetchedAt < JWKS_TTL_MS) {
      return this.jwksCache;
    }
    const url = this.options.jwksUrl ?? `https://${this.options.teamDomain}/cdn-cgi/access/certs`;
    let response: Response;
    try {
      response = await this.fetchFn(url);
    } catch (error) {
      throw new ApiError("provider_unavailable", `Access JWKS is unreachable: ${String(error)}`, { status: 502 });
    }
    if (!response.ok) {
      throw new ApiError("provider_unavailable", `Access JWKS returned HTTP ${response.status}`, { status: 502 });
    }
    const body = (await response.json()) as { keys?: Jwk[] };
    if (!Array.isArray(body.keys) || body.keys.length === 0) {
      throw new ApiError("provider_unavailable", "Access JWKS response has no keys", { status: 502 });
    }
    this.jwksCache = { keys: body.keys, fetchedAt: this.now() };
    return this.jwksCache;
  }
}

/** Roles granted by the Access group / custom role claims. */
export function rolesFromClaims(options: AccessOptions, claims: AccessClaims): CloudRole[] {
  const publisherGroup = options.publisherGroup ?? DEFAULT_PUBLISHER_GROUP;
  const reviewerGroup = options.reviewerGroup ?? DEFAULT_REVIEWER_GROUP;
  const names = new Set<string>();
  for (const entry of claims.groups ?? []) {
    if (typeof entry === "string") names.add(entry);
    else if (entry.name !== undefined) names.add(entry.name);
    else if (entry.id !== undefined) names.add(entry.id);
  }
  for (const role of claims.custom?.roles ?? []) names.add(role);
  const roles: CloudRole[] = [];
  if (names.has(publisherGroup)) roles.push("publisher");
  if (names.has(reviewerGroup) || names.has(publisherGroup)) roles.push("reviewer");
  return roles;
}

export function identityFromClaims(options: AccessOptions, claims: AccessClaims): Identity {
  return {
    actor_id: claims.sub,
    display_name: claims.email ?? claims.sub,
    email: claims.email ?? null,
    roles: rolesFromClaims(options, claims),
  };
}

export interface PublicationAcl {
  reviewers: string[];
  publishers: string[];
}

/** Require a role; a publication ACL (when present) narrows membership. */
export function requireRole(identity: Identity, role: CloudRole, acl: PublicationAcl | null = null): void {
  if (!identity.roles.includes(role)) {
    throw new ApiError("invalid_payload", `role ${role} is required for this operation`, { status: 403 });
  }
  if (acl === null) return;
  const members = role === "publisher" ? acl.publishers : acl.reviewers;
  if (members.length === 0) return; // No explicit membership recorded: the Access role decides.
  if (!members.includes(identity.actor_id) && !members.includes(identity.email ?? "")) {
    throw new ApiError("invalid_payload", `not a ${role} of this publication`, { status: 403 });
  }
}

export function accessToken(request: Request): string | null {
  const header = request.headers.get("Cf-Access-Jwt-Assertion");
  if (header !== null && header.trim() !== "") return header.trim();
  const cookie = request.headers.get("Cookie") ?? request.headers.get("cookie");
  if (cookie !== null) {
    for (const part of cookie.split(";")) {
      const [name, ...rest] = part.trim().split("=");
      if (name === "CF_Authorization" || name === "cf_authorization") {
        const value = rest.join("=").trim();
        if (value !== "") return value;
      }
    }
  }
  return null;
}

function unauthorized(message: string): ApiError {
  return new ApiError("invalid_payload", message, { status: 401 });
}

const textEncoder = new TextEncoder();
const textDecoder = new TextDecoder();

function base64UrlToBytes(value: string): Uint8Array {
  const normalized = value.replace(/-/g, "+").replace(/_/g, "/");
  const padded = normalized + "=".repeat((4 - (normalized.length % 4)) % 4);
  const binary = atob(padded);
  const bytes = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) bytes[index] = binary.charCodeAt(index);
  return bytes;
}
