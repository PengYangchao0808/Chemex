/**
 * The frozen review operations, ported 1:1 from the local service
 * (`apps/local/chemex_local/review/operations.py`) so the cloud Durable Object
 * commits exactly the same transitions as the local journal.
 *
 * These are the only mutations `/api/v2` accepts — there is no arbitrary JSON
 * write. Each function takes a committed `Reaction` and returns the next one, so
 * the live command path and any replay path share one implementation.
 */

import type { Proposal, Reaction, ReviewEvent, Template } from "../contracts";
import { ApiError } from "../errors";

export const CHECK_KEYS = ["structures", "conditions", "outcomes", "provenance"] as const;
export type CheckKey = (typeof CHECK_KEYS)[number];

/** `edit.kind` -> the check it invalidates (`null`: not a substantive change). */
const EDIT_CHECK_RESET: Record<string, CheckKey | null> = {
  description: null,
  conditions: "conditions",
  outcomes: "outcomes",
  participants: "structures",
  structure: "structures",
  pose: null,
  checks: null,
};

const EMPTY_CHECK = { result: "unchecked", evidence_ids: [], reason: null } as const;

interface Checks {
  structures: { result: string; evidence_ids: string[]; reason: string | null };
  conditions: { result: string; evidence_ids: string[]; reason: string | null };
  outcomes: { result: string; evidence_ids: string[]; reason: string | null };
  provenance: { result: string; evidence_ids: string[]; reason: string | null };
}

type Edit = Record<string, unknown> & { kind: string };
type Operation = Record<string, unknown> & { kind: string };

function invalid(message: string): ApiError {
  return new ApiError("invalid_payload", message);
}

function clone<T>(value: T): T {
  return structuredClone(value);
}

/** `verify` parity with the local service: every check resolved *and* justified. */
export function requireCompleteChecks(checks: unknown): Checks {
  if (typeof checks !== "object" || checks === null) throw invalid("checks must be an object");
  const candidate = checks as Record<string, { result?: unknown; evidence_ids?: unknown; reason?: unknown }>;
  for (const key of CHECK_KEYS) {
    const check = candidate[key];
    if (check === undefined || typeof check !== "object" || check === null) {
      throw invalid(`checks.${key} is required`);
    }
    if (check.result === "unchecked") {
      throw invalid(`verify requires checks.${key} to be resolved, not 'unchecked'`);
    }
    const evidence = Array.isArray(check.evidence_ids) ? check.evidence_ids : [];
    const reason = typeof check.reason === "string" ? check.reason.trim() : "";
    if (evidence.length === 0 && reason.length === 0) {
      throw invalid(`verify requires evidence or an explicit reason for checks.${key}`);
    }
  }
  return clone(checks) as Checks;
}

function findParticipant(reaction: Reaction, participantId: string): Record<string, unknown> {
  for (const group of ["reactants", "reagents", "products"] as const) {
    for (const participant of reaction[group] ?? []) {
      if ((participant as { participant_id?: string }).participant_id === participantId) {
        return participant as unknown as Record<string, unknown>;
      }
    }
  }
  throw invalid(`no participant ${JSON.stringify(participantId)} on this reaction`);
}

function applyEdit(after: Record<string, unknown>, change: Edit, reset: Set<CheckKey>): void {
  switch (change.kind) {
    case "description":
      after.description = clone(change.value);
      break;
    case "conditions":
      after.conditions = clone(change.value);
      break;
    case "outcomes":
      after.outcomes = clone(change.value);
      break;
    case "participants":
      for (const group of ["reactants", "reagents", "products"] as const) {
        after[group] = clone(change[group]);
      }
      break;
    case "structure": {
      const participant = findParticipant(after as unknown as Reaction, String(change.participant_id));
      participant.structure = clone(change.value);
      break;
    }
    case "pose": {
      const participant = findParticipant(after as unknown as Reaction, String(change.participant_id));
      const structure = (participant.structure ?? {}) as Record<string, unknown>;
      const mol = structure.value;
      if (typeof mol !== "object" || mol === null) {
        throw invalid("a pose edit needs a reported structure to derive from");
      }
      (mol as Record<string, unknown>).depiction = clone(change.value);
      structure.origin = "human";
      participant.structure = structure;
      break;
    }
    case "checks":
      after.checks = clone(change.value);
      break;
    default:
      throw invalid(`unknown edit kind ${JSON.stringify(change.kind)}`);
  }
  const checkKey = EDIT_CHECK_RESET[change.kind] ?? null;
  if (checkKey !== null) reset.add(checkKey);
}

function decision(
  eventId: string,
  actorId: string,
  at: string,
  tag: string | null,
  note: string | null | undefined,
): Record<string, unknown> {
  return { event_id: eventId, actor_id: actorId, at, tag, note: note ?? null };
}

export interface ApplyOperationContext {
  actorId: string;
  eventId: string;
  at: string;
  proposal: Proposal | null;
}

/**
 * Apply *operation* and return `(after, template_added)` — the exact pair the
 * local service writes into a `ReviewEvent`.
 */
export function applyOperation(
  reaction: Reaction,
  operation: Operation,
  context: ApplyOperationContext,
): { after: Reaction; templateAdded: Template | null } {
  const kind = operation.kind;
  if (kind === "undo") throw invalid("undo is handled by the command layer");

  const after = clone(reaction) as unknown as Record<string, unknown>;
  let templateAdded: Template | null = null;

  if (kind === "edit") {
    const reset = new Set<CheckKey>();
    const changes = (operation.changes ?? []) as Edit[];
    for (const change of changes) applyEdit(after, change, reset);
    const checks = (after.checks ?? {}) as Record<string, unknown>;
    for (const key of reset) checks[key] = clone(EMPTY_CHECK);
    after.checks = checks;
    if (reset.size > 0 && after.status === "verified") {
      // A substantive change invalidates the verification.
      after.status = "pending";
    }
    after.last_decision = decision(context.eventId, context.actorId, context.at, null, operation.note as string | null);
  } else if (kind === "verify") {
    after.checks = requireCompleteChecks(operation.checks);
    after.status = "verified";
    after.last_decision = decision(context.eventId, context.actorId, context.at, null, null);
  } else if (kind === "flag" || kind === "reject") {
    after.status = kind === "flag" ? "flagged" : "rejected";
    after.last_decision = decision(
      context.eventId,
      context.actorId,
      context.at,
      String(operation.tag),
      operation.note as string | null,
    );
  } else if (kind === "adopt_proposal") {
    if (context.proposal === null) {
      throw new ApiError("not_found", `proposal ${JSON.stringify(operation.proposal_id)} does not exist`);
    }
    const candidate = clone(context.proposal.candidate) as unknown as Record<string, unknown>;
    // Keep identity/version of the live row; the candidate supplies content.
    candidate.reaction_id = reaction.reaction_id;
    candidate.project_id = reaction.project_id;
    candidate.paper_id = reaction.paper_id;
    candidate.legacy = clone(reaction.legacy);
    candidate.checks = Object.fromEntries(CHECK_KEYS.map((key) => [key, clone(EMPTY_CHECK)]));
    candidate.status = "pending";
    candidate.last_decision = decision(context.eventId, context.actorId, context.at, null, null);
    after.reaction_id = candidate.reaction_id;
    for (const key of [
      "entry_label", "scheme_label", "template_ref", "description", "reactants", "reagents", "products",
      "conditions", "outcomes", "evidence", "source_crops", "auto_flags", "checks", "status", "legacy",
      "last_decision",
    ]) {
      after[key] = candidate[key];
    }
  } else if (kind === "set_template") {
    const participant = findParticipant(after as unknown as Reaction, String(operation.participant_id));
    const structure = (participant.structure ?? {}) as Record<string, unknown>;
    const mol = structure.value as Record<string, unknown> | null | undefined;
    const molblock = mol?.molblock_v3000;
    if (typeof molblock !== "string" || molblock.length === 0) {
      throw invalid("set_template needs a participant with a saved molblock");
    }
    const crops = new Set(
      ((after.source_crops ?? []) as Array<{ crop_id?: string }>).map((crop) => crop.crop_id),
    );
    if (!crops.has(String(operation.crop_id))) {
      throw invalid(
        `crop ${JSON.stringify(operation.crop_id)} is not attached to this reaction; ` +
          "a template may only reference a checked crop of the same paper",
      );
    }
    templateAdded = {
      template_id: `tpl_${crypto.randomUUID().replace(/-/g, "").slice(0, 16)}`,
      revision: 1,
      scope_label: String(operation.scope_label),
      role: participant.role as Template["role"],
      source_reaction_id: reaction.reaction_id,
      source_participant_id: String(operation.participant_id),
      source_crop_id: String(operation.crop_id),
      molblock_v3000: molblock,
      created_by: context.actorId,
      created_at: context.at,
    };
    after.template_ref = templateAdded.template_id;
    after.last_decision = decision(context.eventId, context.actorId, context.at, null, null);
  } else {
    throw invalid(`unknown operation kind ${JSON.stringify(kind)}`);
  }

  after.version = reaction.version + 1;
  after.updated_at = context.at;
  return { after: after as unknown as Reaction, templateAdded };
}

/**
 * Compensation event: restore the status and checks the undone decision saw.
 * Only the decision is compensated; content edits that arrived afterwards stay
 * (TASKBOOK §3.3 protocol 3).
 */
export function applyUndo(
  reaction: Reaction,
  targetEvent: ReviewEvent,
  context: { actorId: string; eventId: string; at: string },
): Reaction {
  const before = targetEvent.before as unknown as Record<string, unknown>;
  const after = clone(reaction) as unknown as Record<string, unknown>;
  after.status = before.status ?? "pending";
  after.checks = clone(before.checks ?? {});
  after.last_decision = before.last_decision ? clone(before.last_decision) : null;
  after.version = reaction.version + 1;
  after.updated_at = context.at;
  return after as unknown as Reaction;
}
