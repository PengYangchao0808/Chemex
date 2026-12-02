/**
 * Published baseline + read side of `PaperReviewObject`.
 *
 * The object is created empty; `seed()` installs the immutable publication
 * snapshot (called once by `POST /publications/{id}/commit`), and everything
 * afterwards is review state. Reads are wrapped in a transaction as well so a
 * multi-query snapshot (paper + reactions + seq) is internally consistent.
 */

import {
  digestJson,
  isContractError,
  runtime,
  type Claim,
  type LiveEvent,
  type Paper,
  type Patch,
  type Proposal,
  type Reaction,
  type ReviewEvent,
  type ReviewCommand,
} from "../contracts";
import { ApiError } from "../errors";
import { claimAcquire, claimPeek, claimRelease, claimRenew, CLAIM_TTL_SECONDS } from "./claims";
import { commitReviewCommand } from "./review-commands";
import {
  isoSeconds,
  loadPaperRow,
  loadReactionRow,
  reactionRows,
  requirePaperRow,
  type PaperRow,
  type ReactionRow,
  type Ref,
} from "./rows";
import { migrate, type StorageLike } from "./sql";

export interface ReviewStateOptions {
  clock?: () => Date;
  ttlSeconds?: number;
}

export interface SeedInput {
  publication_id: string;
  project_id: string;
  paper_id: string;
  snapshot_sha256: string;
  snapshot_seq: number;
  paper: Paper;
  reactions: Reaction[];
  proposals: Proposal[];
}

export interface SeedResult {
  seeded: boolean;
  seq: number;
  snapshot_sha256: string;
}

export interface Snapshot {
  publication_id: string;
  project_id: string;
  paper_id: string;
  snapshot_sha256: string;
  snapshot_seq: number;
  seq: number;
  paper: Paper;
  reactions: Reaction[];
  proposals: Proposal[];
}

export interface Counts {
  papers: number;
  reactions: number;
  pending: number;
  verified: number;
  flagged: number;
  rejected: number;
}

export interface Backlog {
  events: LiveEvent[];
  resync: boolean;
  seq: number;
}

export interface PaperCollaboration {
  paper_id: string;
  title: string;
  counts: Counts;
  claim: Claim | null;
  seq: number;
  reviewers: string[];
}

/** Re-throw a `ContractError` as the wire-level `invalid_payload`. */
export function asContractInvalid<T>(fn: () => T): T {
  try {
    return fn();
  } catch (error) {
    if (isContractError(error)) throw new ApiError("invalid_payload", error.message);
    throw error;
  }
}

export class ReviewState {
  private readonly storage: StorageLike;
  private readonly clock: () => Date;
  readonly ttlSeconds: number;
  readonly appliedMigrations: number[];

  constructor(storage: StorageLike, options: ReviewStateOptions = {}) {
    this.storage = storage;
    this.clock = options.clock ?? (() => new Date());
    this.ttlSeconds = options.ttlSeconds ?? CLAIM_TTL_SECONDS;
    this.appliedMigrations = migrate(storage, () => this.now());
  }

  now(): string {
    return isoSeconds(this.clock());
  }

  ref(): Ref {
    const row = requirePaperRow(this.storage.sql);
    return { publication_id: row.publication_id, project_id: row.project_id, paper_id: row.paper_id };
  }

  /* ------------------------------- baseline ------------------------------- */

  /**
   * Install the published snapshot. Idempotent for the identical snapshot
   * (replaying the same commit is safe); a different snapshot for the same object
   * is refused because a publication is immutable.
   */
  seed(input: SeedInput): SeedResult {
    const paper = asContractInvalid(() => runtime.validatePaper(input.paper));
    const reactions = input.reactions.map((reaction) => asContractInvalid(() => runtime.validateReaction(reaction)));
    const proposals = input.proposals.map((proposal) => {
      const candidate = asContractInvalid(() => runtime.validateReaction(proposal.candidate));
      return { ...proposal, candidate };
    });
    const computed = digestJson(paper);
    if (computed !== input.snapshot_sha256) {
      throw new ApiError(
        "invalid_payload",
        `paper_snapshot_sha256 does not match sha256(canonicalJson(paper)): expected ${computed}`,
      );
    }
    if (paper.project_id !== input.project_id || paper.paper_id !== input.paper_id) {
      throw new ApiError("invalid_payload", "paper snapshot does not belong to this publication route");
    }
    for (const reaction of reactions) {
      if (reaction.project_id !== input.project_id || reaction.paper_id !== input.paper_id) {
        throw new ApiError("invalid_payload", "reaction does not belong to the published paper");
      }
    }
    return this.storage.transactionSync(() => {
      const existing = loadPaperRow(this.storage.sql);
      if (existing !== null) {
        if (existing.snapshot_sha256 === input.snapshot_sha256) {
          return { seeded: false, seq: existing.seq, snapshot_sha256: existing.snapshot_sha256 };
        }
        throw new ApiError("version_conflict", "this publication already has a different immutable snapshot");
      }
      this.storage.sql.exec(
        `INSERT INTO papers (publication_id, project_id, paper_id, snapshot_sha256, paper_json, seq, snapshot_seq, seeded_at)
         VALUES (?, ?, ?, ?, ?, 0, ?, ?)`,
        input.publication_id, input.project_id, input.paper_id,
        input.snapshot_sha256, JSON.stringify(paper), input.snapshot_seq, this.now(),
      );
      reactions.forEach((reaction, ordinal) => {
        this.storage.sql.exec(
          `INSERT INTO projection (publication_id, project_id, paper_id, reaction_id, reaction_json, version, status, ordinal, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)`,
          input.publication_id, input.project_id, input.paper_id, reaction.reaction_id,
          JSON.stringify(reaction), reaction.version, reaction.status, ordinal, reaction.updated_at,
        );
      });
      for (const proposal of proposals) {
        this.storage.sql.exec(
          `INSERT INTO proposals (publication_id, project_id, paper_id, proposal_id, proposal_json)
           VALUES (?, ?, ?, ?, ?)`,
          input.publication_id, input.project_id, input.paper_id, proposal.proposal_id, JSON.stringify(proposal),
        );
      }
      return { seeded: true, seq: 0, snapshot_sha256: input.snapshot_sha256 };
    });
  }

  /* --------------------------------- reads -------------------------------- */

  snapshot(): Snapshot {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      return {
        publication_id: row.publication_id,
        project_id: row.project_id,
        paper_id: row.paper_id,
        snapshot_sha256: row.snapshot_sha256,
        snapshot_seq: row.snapshot_seq,
        seq: row.seq,
        paper: JSON.parse(row.paper_json) as Paper,
        reactions: reactionRows(this.storage.sql).map((reaction) => JSON.parse(reaction.reaction_json) as Reaction),
        proposals: this.storage.sql
          .exec<{ proposal_json: string }>("SELECT proposal_json FROM proposals ORDER BY proposal_id")
          .toArray()
          .map((proposal) => JSON.parse(proposal.proposal_json) as Proposal),
      };
    });
  }

  reactionDetail(reactionId: string): { reaction: Reaction; proposals: Proposal[]; seq: number } {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      const reaction = loadReactionRow(this.storage.sql, reactionId);
      if (reaction === null) {
        throw new ApiError("not_found", `reaction ${JSON.stringify(reactionId)} does not exist on this paper`);
      }
      return {
        reaction: JSON.parse(reaction.reaction_json) as Reaction,
        proposals: this.proposalsFor(reactionId),
        seq: row.seq,
      };
    });
  }

  private proposalsFor(reactionId: string): Proposal[] {
    return this.storage.sql
      .exec<{ proposal_json: string }>("SELECT proposal_json FROM proposals ORDER BY proposal_id")
      .toArray()
      .map((proposal) => JSON.parse(proposal.proposal_json) as Proposal)
      .filter((proposal) => proposal.candidate.reaction_id === reactionId);
  }

  summary(): Counts {
    return this.storage.transactionSync(() => {
      requirePaperRow(this.storage.sql);
      const counts: Counts = { papers: 1, reactions: 0, pending: 0, verified: 0, flagged: 0, rejected: 0 };
      for (const row of this.storage.sql.exec<{ status: string; n: number }>(
        "SELECT status, COUNT(*) AS n FROM projection GROUP BY status",
      ).toArray()) {
        counts.reactions += row.n;
        if (row.status === "pending" || row.status === "verified" || row.status === "flagged" || row.status === "rejected") {
          counts[row.status] += row.n;
        }
      }
      return counts;
    });
  }

  /** One transactional view for the project-level collaboration aggregate. */
  collaboration(): PaperCollaboration {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      const counts: Counts = { papers: 1, reactions: 0, pending: 0, verified: 0, flagged: 0, rejected: 0 };
      for (const status of this.storage.sql.exec<{ status: string; n: number }>(
        "SELECT status, COUNT(*) AS n FROM projection GROUP BY status",
      ).toArray()) {
        counts.reactions += status.n;
        if (status.status === "pending" || status.status === "verified" || status.status === "flagged" || status.status === "rejected") {
          counts[status.status] += status.n;
        }
      }
      const reviewers = new Set<string>();
      for (const event of this.eventRows()) {
        reviewers.add((JSON.parse(event.event_json) as ReviewEvent).actor.actor_id);
      }
      const paper = JSON.parse(row.paper_json) as Paper;
      return {
        paper_id: row.paper_id,
        title: paper.title ?? row.paper_id,
        counts,
        claim: claimPeek(this.storage.sql, row, this.claimSettings()),
        seq: row.seq,
        reviewers: [...reviewers].sort(),
      };
    });
  }

  /** Committed events above `afterSeq`, or a single `resync` request. */
  backlog(afterSeq: number): Backlog {
    if (!Number.isInteger(afterSeq) || afterSeq < 0) {
      throw new ApiError("invalid_payload", "after_seq must be an integer >= 0");
    }
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      if (afterSeq > row.seq) return { events: [], resync: true, seq: row.seq };
      const rows = this.storage.sql
        .exec<{ seq: number; kind: string; reaction_ids_json: string; event_ids_json: string }>(
          `SELECT seq, kind, reaction_ids_json, event_ids_json FROM live
            WHERE seq > ? ORDER BY seq`,
          afterSeq,
        )
        .toArray();
      const events: LiveEvent[] = [];
      let expected = afterSeq + 1;
      for (const live of rows) {
        if (live.seq !== expected) return { events: [], resync: true, seq: row.seq };
        events.push({
          project_id: row.project_id,
          paper_id: row.paper_id,
          seq: live.seq,
          kind: live.kind as LiveEvent["kind"],
          reaction_ids: JSON.parse(live.reaction_ids_json) as string[],
          event_ids: JSON.parse(live.event_ids_json) as string[],
        });
        expected += 1;
      }
      return { events, resync: false, seq: row.seq };
    });
  }

  /** Paper-level patch: every committed event, in commit order. */
  exportPatch(): Patch {
    return this.storage.transactionSync(() => {
      const row = requirePaperRow(this.storage.sql);
      const events = this.eventRows().map((event) => JSON.parse(event.event_json) as ReviewEvent);
      if (events.length === 0) {
        throw new ApiError("not_found", "no review events have been committed for this paper");
      }
      const patch: Patch = {
        project_id: row.project_id,
        paper_id: row.paper_id,
        schema_version: "2.0.0",
        patch_id: `pat_${runtime.sha256Hex(runtime.canonicalJson(events.map((event) => event.event_id))).slice(0, 20)}`,
        publication_id: row.publication_id,
        paper_snapshot_sha256: row.snapshot_sha256,
        exported_at: this.now(),
        events,
      };
      return asContractInvalid(() => runtime.validatePatch(patch));
    });
  }

  /** Raw event rows in seq order (also used by the WebSocket replay). */
  eventRows(): Array<{ seq: number; event_json: string }> {
    return this.storage.sql
      .exec<{ seq: number; event_json: string }>("SELECT seq, event_json FROM events ORDER BY seq")
      .toArray();
  }

  /* --------------------------------- claims ------------------------------- */

  acquireClaim(actorId: string): Claim {
    return this.storage.transactionSync(() => {
      const ref = this.ref();
      return claimAcquire(this.storage.sql, ref, actorId, this.claimSettings());
    });
  }

  renewClaim(claimId: string, actorId: string): Claim {
    return this.storage.transactionSync(() => {
      const ref = this.ref();
      return claimRenew(this.storage.sql, ref, claimId, actorId, this.claimSettings());
    });
  }

  releaseClaim(claimId: string, actorId: string, expectedExpiresAt?: string | null): void {
    this.storage.transactionSync(() => {
      const ref = this.ref();
      claimRelease(this.storage.sql, ref, claimId, actorId, this.claimSettings(), expectedExpiresAt);
    });
  }

  activeClaim(): Claim | null {
    return this.storage.transactionSync(() => {
      const ref = this.ref();
      return claimPeek(this.storage.sql, ref, this.claimSettings());
    });
  }

  private claimSettings(): { clock: () => Date; ttlSeconds: number } {
    return { clock: this.clock, ttlSeconds: this.ttlSeconds };
  }

  /* -------------------------------- review -------------------------------- */

  /** Claim + CAS + idempotency + event + projection + seq, in one transaction. */
  submitReview(rawCommand: unknown, actor: { actor_id: string; display_name: string }) {
    const command = asContractInvalid(() => runtime.validateReviewCommand(rawCommand)) as ReviewCommand;
    return commitReviewCommand({
      storage: this.storage,
      clock: this.clock,
      ttlSeconds: this.ttlSeconds,
      command,
      actor,
      now: this.now,
    });
  }

  /* ------------------------------- internals ------------------------------ */

  paperRow(): PaperRow {
    return requirePaperRow(this.storage.sql);
  }

  reactionRow(reactionId: string): ReactionRow | null {
    return loadReactionRow(this.storage.sql, reactionId);
  }

}
