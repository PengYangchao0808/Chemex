/**
 * Row helpers shared by the claim, baseline and review code.
 *
 * One Durable Object instance owns exactly one published paper, so the `papers`
 * table has at most one row and no query here needs a `WHERE` on the identity —
 * the object's identity is the isolation boundary.
 */

import { ApiError } from "../errors";
import type { SqlStorage } from "./sql";

export interface Ref {
  publication_id: string;
  project_id: string;
  paper_id: string;
}

export interface PaperRow extends Ref {
  snapshot_sha256: string;
  paper_json: string;
  seq: number;
  snapshot_seq: number;
  seeded_at: string;
}

export interface ReactionRow {
  reaction_id: string;
  reaction_json: string;
  version: number;
  status: string;
  ordinal: number;
  updated_at: string;
}

/** RFC 3339 UTC with second precision (D8: no sub-second timestamps on the wire). */
export function isoSeconds(date: Date): string {
  return date.toISOString().replace(/\.\d{3}Z$/, "Z");
}

export function nowIso(clock: () => Date): string {
  return isoSeconds(clock());
}

export function expiresAt(clock: () => Date, ttlSeconds: number): string {
  return isoSeconds(new Date(clock().getTime() + ttlSeconds * 1000));
}

export function isExpired(expiresAtIso: string, clock: () => Date): boolean {
  const parsed = Date.parse(expiresAtIso);
  if (Number.isNaN(parsed)) return true;
  return parsed <= clock().getTime();
}

export function one<T>(sql: SqlStorage, query: string, ...bindings: Array<string | number | null>): T | null {
  const rows = sql.exec<T>(query, ...bindings).toArray();
  return rows.length === 0 ? null : (rows[0] as T);
}

/** The published baseline for this object. A missing row means "not published". */
export function loadPaperRow(sql: SqlStorage): PaperRow | null {
  return one<PaperRow>(
    sql,
    "SELECT publication_id, project_id, paper_id, snapshot_sha256, paper_json, seq, snapshot_seq, seeded_at FROM papers LIMIT 1",
  );
}

export function requirePaperRow(sql: SqlStorage): PaperRow {
  const row = loadPaperRow(sql);
  if (row === null) {
    throw new ApiError("not_found", "this paper has not been published to the cloud endpoint");
  }
  return row;
}

export function loadReactionRow(sql: SqlStorage, reactionId: string): ReactionRow | null {
  return one<ReactionRow>(
    sql,
    `SELECT reaction_id, reaction_json, version, status, ordinal, updated_at
       FROM projection WHERE reaction_id = ?`,
    reactionId,
  );
}

export function reactionRows(sql: SqlStorage): ReactionRow[] {
  return sql
    .exec<ReactionRow>(
      `SELECT reaction_id, reaction_json, version, status, ordinal, updated_at
         FROM projection ORDER BY ordinal, reaction_id`,
    )
    .toArray();
}
