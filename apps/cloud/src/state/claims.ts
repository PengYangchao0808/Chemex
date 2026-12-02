/**
 * One lease per paper, TTL 120 s (TASKBOOK §3.3 protocol 1), ported from
 * `apps/local/chemex_local/review/claims.py` so both endpoints answer with the
 * same codes and the same `claim_expires_at`.
 *
 * These are pure SQL functions, not a class with its own transactions: the review
 * command has to check the claim *inside* the same transaction as the CAS and the
 * event append, so the caller owns the transaction boundary.
 */

import type { Claim } from "../contracts";
import { ApiError } from "../errors";
import type { SqlStorage } from "./sql";
import { expiresAt, isExpired, one, type Ref } from "./rows";

export const CLAIM_TTL_SECONDS = 120;

interface ClaimRow {
  claim_id: string;
  actor_id: string;
  expires_at: string;
}

export interface ClaimClock {
  clock: () => Date;
  ttlSeconds?: number;
}

function ttl(settings: ClaimClock): number {
  return settings.ttlSeconds ?? CLAIM_TTL_SECONDS;
}

function toWire(ref: Ref, row: ClaimRow): Claim {
  return {
    project_id: ref.project_id,
    paper_id: ref.paper_id,
    claim_id: row.claim_id,
    actor_id: row.actor_id,
    expires_at: row.expires_at,
  };
}

function readClaimRow(sql: SqlStorage): ClaimRow | null {
  return one<ClaimRow>(sql, "SELECT claim_id, actor_id, expires_at FROM claims LIMIT 1");
}

function newClaimId(): string {
  return `clm_${crypto.randomUUID().replace(/-/g, "").slice(0, 20)}`;
}

/**
 * A later expiry for a resumed or renewed lease.
 *
 * Wire timestamps have second resolution, so a lease resumed within the same
 * second would carry an *identical* `expires_at`, and the compare-and-release in
 * `claimRelease` could not tell the previous page's stale release from the live
 * one. The expiry therefore strictly increases.
 */
function extendedExpiry(current: ClaimRow, settings: ClaimClock): string {
  const candidate = expiresAt(settings.clock, ttl(settings));
  if (candidate <= current.expires_at) {
    return expiresAt(() => new Date(Date.parse(current.expires_at) + 1000), 0);
  }
  return candidate;
}

function held(row: ClaimRow): ApiError {
  return new ApiError("claim_held", `paper is claimed by ${row.actor_id} until ${row.expires_at}`, {
    claimExpiresAt: row.expires_at,
  });
}

/** Create or resume the claim for *actorId*; the same subject keeps its claim id. */
export function claimAcquire(sql: SqlStorage, ref: Ref, actorId: string, settings: ClaimClock): Claim {
  if (!actorId) throw new ApiError("claim_required", "an actor identity is required to claim a paper");
  const current = readClaimRow(sql);
  if (current !== null && !isExpired(current.expires_at, settings.clock)) {
    if (current.actor_id !== actorId) throw held(current);
    const renewed = { ...current, expires_at: extendedExpiry(current, settings) };
    sql.exec("UPDATE claims SET expires_at = ?", renewed.expires_at);
    return toWire(ref, renewed);
  }
  const row: ClaimRow = {
    claim_id: newClaimId(),
    actor_id: actorId,
    expires_at: expiresAt(settings.clock, ttl(settings)),
  };
  sql.exec("DELETE FROM claims");
  sql.exec("INSERT INTO claims (publication_id, project_id, paper_id, claim_id, actor_id, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
    ref.publication_id, ref.project_id, ref.paper_id, row.claim_id, row.actor_id, row.expires_at);
  return toWire(ref, row);
}

/** Extend a claim; claim id and subject must both still be the active pair. */
export function claimRenew(sql: SqlStorage, ref: Ref, claimId: string, actorId: string, settings: ClaimClock): Claim {
  const current = readClaimRow(sql);
  if (current === null) {
    throw new ApiError("claim_expired", "no claim exists for this paper; acquire a new one");
  }
  if (isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    throw new ApiError("claim_expired", "the claim has expired; acquire a new one", {
      claimExpiresAt: current.expires_at,
    });
  }
  if (current.actor_id !== actorId) throw held(current);
  if (current.claim_id !== claimId) {
    throw new ApiError("claim_expired", "this claim id is no longer the active claim for the paper", {
      claimExpiresAt: current.expires_at,
    });
  }
  const renewed = { ...current, expires_at: extendedExpiry(current, settings) };
  sql.exec("UPDATE claims SET expires_at = ?", renewed.expires_at);
  return toWire(ref, renewed);
}

/**
 * Drop the claim. Releasing an already-gone claim is a no-op.
 *
 * `expectedExpiresAt` turns this into a compare-and-release: a refresh by the
 * same subject resumes the same claim id (`claimAcquire`), so the old page's
 * "release on leave" may arrive *after* the new page renewed the lease. When the
 * caller's last known expiry no longer matches, the lease belongs to a newer
 * page and is left alone.
 */
export function claimRelease(
  sql: SqlStorage,
  _ref: Ref,
  claimId: string,
  actorId: string,
  settings: ClaimClock,
  expectedExpiresAt?: string | null,
): void {
  const current = readClaimRow(sql);
  if (current === null || isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    return;
  }
  if (current.actor_id !== actorId) throw held(current);
  if (current.claim_id !== claimId) {
    throw new ApiError("claim_expired", "this claim id is no longer the active claim for the paper", {
      claimExpiresAt: current.expires_at,
    });
  }
  if (expectedExpiresAt !== undefined && expectedExpiresAt !== null && expectedExpiresAt !== current.expires_at) return;
  sql.exec("DELETE FROM claims");
}

/** Validate the claim a review command carries, or raise the wire error. */
export function claimRequire(sql: SqlStorage, ref: Ref, claimId: string, actorId: string, settings: ClaimClock): Claim {
  const current = readClaimRow(sql);
  if (current === null) {
    throw new ApiError("claim_required", "acquire a claim before submitting a review command");
  }
  if (isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    throw new ApiError("claim_expired", "the claim has expired; re-acquire before submitting", {
      claimExpiresAt: current.expires_at,
    });
  }
  if (current.actor_id !== actorId) throw held(current);
  if (current.claim_id !== claimId) {
    throw new ApiError("claim_expired", "the command was signed with a stale claim id", {
      claimExpiresAt: current.expires_at,
    });
  }
  return toWire(ref, current);
}

/** The effective claim for the paper, or `null` (expired claims are dropped). */
export function claimPeek(sql: SqlStorage, ref: Ref, settings: ClaimClock): Claim | null {
  const current = readClaimRow(sql);
  if (current === null) return null;
  if (isExpired(current.expires_at, settings.clock)) {
    sql.exec("DELETE FROM claims");
    return null;
  }
  return toWire(ref, current);
}

