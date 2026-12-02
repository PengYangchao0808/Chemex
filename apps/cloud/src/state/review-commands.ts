/**
 * `submitReview` — the one place a review command becomes a committed event.
 *
 * TASKBOOK §3.3 concurrency protocol 2, in order, inside a single
 * `transactionSync()`:
 *
 * 1. **idempotency first**: (actor, client_op_id) is looked up in `ops`. Same
 *    payload → the original `{event, seq}`; different payload → `409`;
 * 2. **claim**: the command's claim must be the effective lease of this actor;
 * 3. **CAS**: `expected_version` must equal the projection version, else `409`
 *    with `current_version` and nothing written;
 * 4. apply the operation, append the event, upsert the projection, allocate the
 *    paper-level `seq` and record the live event — still in the same transaction.
 *
 * A thrown `ApiError` aborts the transaction, so a losing racer never leaves a
 * half-applied claim/CAS/event behind.
 */

import {
  isContractError,
  runtime,
  sameJson,
  type Proposal,
  type Reaction,
  type ReviewCommand,
  type ReviewEvent,
  type Template,
} from "../contracts";
import { ApiError } from "../errors";
import { claimRequire, type ClaimClock } from "./claims";
import { applyOperation, applyUndo } from "./review-ops";
import { loadPaperRow, loadReactionRow, one } from "./rows";
import type { StorageLike } from "./sql";

export interface CommitInput {
  storage: StorageLike;
  clock: () => Date;
  ttlSeconds: number;
  command: ReviewCommand;
  actor: { actor_id: string; display_name: string };
  now: () => string;
}

export interface ReviewAck {
  event: ReviewEvent;
  seq: number;
  replayed: boolean;
}

function invalid(message: string): ApiError {
  return new ApiError("invalid_payload", message);
}

function loadProposal(sql: StorageLike["sql"], proposalId: string): Proposal | null {
  const row = one<{ proposal_json: string }>(sql, "SELECT proposal_json FROM proposals WHERE proposal_id = ?", proposalId);
  return row === null ? null : (JSON.parse(row.proposal_json) as Proposal);
}

export function commitReviewCommand(input: CommitInput): ReviewAck {
  const { storage, command, actor } = input;
  const settings: ClaimClock = { clock: input.clock, ttlSeconds: input.ttlSeconds };

  return storage.transactionSync(() => {
    const sql = storage.sql;
    const paper = loadPaperRow(sql);
    if (paper === null) {
      throw new ApiError("not_found", "this paper has not been published to the cloud endpoint");
    }
    if (command.project_id !== paper.project_id || command.paper_id !== paper.paper_id) {
      throw invalid("ReviewCommand does not belong to this paper");
    }
    const ref = { publication_id: paper.publication_id, project_id: paper.project_id, paper_id: paper.paper_id };

    const currentRow = loadReactionRow(sql, command.reaction_id);
    if (currentRow === null) {
      throw new ApiError("not_found", `reaction ${JSON.stringify(command.reaction_id)} does not exist on this paper`);
    }
    const current = JSON.parse(currentRow.reaction_json) as Reaction;

    // -- 1. idempotency by (actor, client_op_id) --------------------------
    const committed = one<{ event_id: string; seq: number }>(
      sql,
      "SELECT event_id, seq FROM ops WHERE actor_id = ? AND client_op_id = ?",
      actor.actor_id, command.client_op_id,
    );
    if (committed !== null) {
      const row = one<{ event_json: string }>(sql, "SELECT event_json FROM events WHERE event_id = ?", committed.event_id);
      if (row !== null) {
        const prior = JSON.parse(row.event_json) as ReviewEvent;
        if (sameJson(prior.operation, command.operation) && prior.base_version === command.expected_version) {
          return { event: prior, seq: committed.seq, replayed: true };
        }
        throw new ApiError("version_conflict", "client_op_id was already used with a different payload", {
          currentVersion: current.version,
        });
      }
    }

    // -- 2. claim (server clock, server-side subject) ----------------------
    claimRequire(sql, ref, command.claim_id, actor.actor_id, settings);

    // -- 3. compare-and-set ------------------------------------------------
    if (command.expected_version !== current.version) {
      throw new ApiError(
        "version_conflict",
        `expected version ${command.expected_version} but the reaction is at ${current.version}`,
        { currentVersion: current.version },
      );
    }

    // -- 4. apply ----------------------------------------------------------
    const eventId = `evt_${crypto.randomUUID().replace(/-/g, "").slice(0, 20)}`;
    const at = input.now();
    const context = { actorId: actor.actor_id, eventId, at };
    let after: Reaction;
    let templateAdded: Template | null = null;
    const operation = command.operation;

    if (operation.kind === "undo") {
      const targetRow = one<{ event_json: string }>(
        sql, "SELECT event_json FROM events WHERE event_id = ?", operation.target_event_id,
      );
      if (targetRow === null) {
        throw new ApiError("not_found", `event ${JSON.stringify(operation.target_event_id)} does not exist`);
      }
      const target = JSON.parse(targetRow.event_json) as ReviewEvent;
      if (target.reaction_id !== command.reaction_id) {
        throw invalid("undo can only target a decision on the same reaction");
      }
      if (target.actor.actor_id !== actor.actor_id) {
        throw invalid("undo can only retract your own decision");
      }
      const latest = (current.last_decision ?? null)?.event_id ?? null;
      if (latest !== operation.target_event_id) {
        throw new ApiError("version_conflict", "only the latest decision of this reaction can be undone", {
          currentVersion: current.version,
        });
      }
      after = applyUndo(current, target, context);
    } else {
      const proposal = operation.kind === "adopt_proposal" ? loadProposal(sql, operation.proposal_id) : null;
      if (operation.kind === "adopt_proposal" && proposal === null) {
        throw new ApiError("not_found", `proposal ${JSON.stringify(operation.proposal_id)} does not exist`);
      }
      const applied = applyOperation(current, operation, { ...context, proposal });
      after = applied.after;
      templateAdded = applied.templateAdded;
    }

    const event: ReviewEvent = {
      project_id: paper.project_id,
      paper_id: paper.paper_id,
      reaction_id: command.reaction_id,
      event_id: eventId,
      client_op_id: command.client_op_id,
      actor: { actor_id: actor.actor_id, display_name: actor.display_name || actor.actor_id },
      created_at: at,
      base_version: current.version,
      next_version: after.version,
      baseline_sha256: current.legacy?.baseline_sha256 ?? null,
      operation,
      before: current,
      after,
      template_added: templateAdded,
    };
    try {
      runtime.validateReviewEvent(event);
    } catch (error) {
      if (isContractError(error)) throw invalid(error.message);
      throw error;
    }

    const seq = paper.seq + 1;
    sql.exec(
      `INSERT INTO events (publication_id, project_id, paper_id, seq, event_id, reaction_id, actor_id,
                           client_op_id, base_version, next_version, created_at, event_json)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`,
      ref.publication_id, ref.project_id, ref.paper_id, seq, eventId, command.reaction_id, actor.actor_id,
      command.client_op_id, event.base_version, event.next_version, at, JSON.stringify(event),
    );
    sql.exec(
      `INSERT INTO ops (publication_id, project_id, paper_id, actor_id, client_op_id, event_id, seq, created_at)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?)`,
      ref.publication_id, ref.project_id, ref.paper_id, actor.actor_id, command.client_op_id, eventId, seq, at,
    );
    sql.exec(
      `UPDATE projection SET reaction_json = ?, version = ?, status = ?, updated_at = ?
        WHERE reaction_id = ?`,
      JSON.stringify(after), after.version, after.status, after.updated_at, command.reaction_id,
    );
    sql.exec("UPDATE papers SET seq = ?", seq);
    sql.exec(
      `INSERT INTO live (publication_id, project_id, paper_id, seq, kind, reaction_ids_json, event_ids_json, created_at)
       VALUES (?, ?, ?, ?, 'review_committed', ?, ?, ?)`,
      ref.publication_id, ref.project_id, ref.paper_id, seq,
      JSON.stringify([command.reaction_id]), JSON.stringify([eventId]), at,
    );
    return { event, seq, replayed: false };
  });
}

export { loadReactionRow };
