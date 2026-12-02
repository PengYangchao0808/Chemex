/**
 * `PaperReviewObject` state machine on real SQLite (`node:sqlite`).
 *
 * Covers the task-book gate: exclusive claim (423), TTL hand-over, stale version
 * (409 + current_version), same-client_op_id idempotency (same event_id), the
 * single-transaction boundary, WebSocket replay by `after_seq`, and patch export.
 */

import { beforeEach, describe, expect, it } from "vitest";
import { digestJson } from "../src/contracts";
import { ApiError } from "../src/errors";
import { ReviewState } from "../src/state/engine";
import { MemoryStorage } from "./helpers/sqlite";
import {
  REVIEWER,
  OTHER_REVIEWER,
  firstRef,
  flagCommand,
  p05,
  seedInput,
  verifyCommand,
  type PaperFixture,
} from "./helpers/fixtures";

const START = new Date("2026-12-01T00:00:00Z");

let clock: Date;
let storage: MemoryStorage;
let engine: ReviewState;
let fixtureData: PaperFixture;

function advance(seconds: number): void {
  clock = new Date(clock.getTime() + seconds * 1000);
}

beforeEach(() => {
  clock = new Date(START.getTime());
  storage = new MemoryStorage();
  engine = new ReviewState(storage, { clock: () => clock, ttlSeconds: 120 });
  fixtureData = p05();
  engine.seed(seedInput(fixtureData));
});

function claimFor(actor: { actor_id: string }): string {
  return engine.acquireClaim(actor.actor_id).claim_id;
}

function expectApiError(fn: () => unknown, code: string, status: number): ApiError {
  try {
    fn();
  } catch (error) {
    expect(error).toBeInstanceOf(ApiError);
    const apiError = error as ApiError;
    expect(apiError.code).toBe(code);
    expect(apiError.status).toBe(status);
    return apiError;
  }
  throw new Error(`expected ApiError ${code}, nothing was thrown`);
}

describe("published baseline", () => {
  it("seeds the six-entry snapshot and starts the cloud event cursor at 0", () => {
    const snapshot = engine.snapshot();
    expect(snapshot.reactions).toHaveLength(6);
    expect(snapshot.seq).toBe(0);
    expect(snapshot.snapshot_seq).toBe(4);
    expect(snapshot.snapshot_sha256).toBe(fixtureData.snapshotSha256);
    expect(engine.summary().reactions).toBe(6);
    expect(engine.summary().pending).toBe(6);
    expect(engine.appliedMigrations).toEqual([1]);
  });

  it("is idempotent for the identical snapshot and refuses a different one", () => {
    expect(engine.seed(seedInput(fixtureData)).seeded).toBe(false);
    const changed = { ...fixtureData.paper, title: "a different snapshot" };
    expectApiError(
      () =>
        engine.seed(
          seedInput({
            ...fixtureData,
            paper: changed,
            snapshotSha256: digestJson(changed),
          }),
        ),
      "version_conflict",
      409,
    );
  });
});

describe("claims", () => {
  it("gives the paper to exactly one of two concurrent reviewers (423 for the other)", () => {
    const alice = engine.acquireClaim(REVIEWER.actor_id);
    expect(alice.actor_id).toBe(REVIEWER.actor_id);
    expect(alice.expires_at).toBe("2026-12-01T00:02:00Z");
    const error = expectApiError(() => engine.acquireClaim(OTHER_REVIEWER.actor_id), "claim_held", 423);
    expect(error.claimExpiresAt).toBe("2026-12-01T00:02:00Z");
    expect(error.toBody().claim_expires_at).toBe("2026-12-01T00:02:00Z");
  });

  it("resumes the same claim for the same subject", () => {
    const first = engine.acquireClaim(REVIEWER.actor_id);
    advance(30);
    const second = engine.acquireClaim(REVIEWER.actor_id);
    expect(second.claim_id).toBe(first.claim_id);
    expect(second.expires_at).toBe("2026-12-01T00:02:30Z");
  });

  it("lets the lease expire after the 120 s TTL and lets the other reviewer take over", () => {
    const first = engine.acquireClaim(REVIEWER.actor_id);
    advance(121);
    expect(engine.activeClaim()).toBeNull();
    expectApiError(() => engine.renewClaim(first.claim_id, REVIEWER.actor_id), "claim_expired", 409);
    const second = engine.acquireClaim(OTHER_REVIEWER.actor_id);
    expect(second.claim_id).not.toBe(first.claim_id);
    expect(second.actor_id).toBe(OTHER_REVIEWER.actor_id);
    expectApiError(() => engine.renewClaim(first.claim_id, REVIEWER.actor_id), "claim_held", 423);
  });

  it("renews only the active lease of the owning subject", () => {
    const claim = engine.acquireClaim(REVIEWER.actor_id);
    advance(60);
    const renewed = engine.renewClaim(claim.claim_id, REVIEWER.actor_id);
    expect(renewed.expires_at).toBe("2026-12-01T00:03:00Z");
    expectApiError(() => engine.renewClaim(claim.claim_id, OTHER_REVIEWER.actor_id), "claim_held", 423);
  });

  it("releases the lease and refuses release by a different subject", () => {
    const claim = engine.acquireClaim(REVIEWER.actor_id);
    expectApiError(() => engine.releaseClaim(claim.claim_id, OTHER_REVIEWER.actor_id), "claim_held", 423);
    engine.releaseClaim(claim.claim_id, REVIEWER.actor_id);
    expect(engine.activeClaim()).toBeNull();
    expect(engine.acquireClaim(OTHER_REVIEWER.actor_id).actor_id).toBe(OTHER_REVIEWER.actor_id);
  });

  it("ignores a stale release from a refreshed page and keeps the renewed lease", () => {
    const first = engine.acquireClaim(REVIEWER.actor_id);
    advance(30);
    // Same subject, same claim id, later expiry: this is the refreshed page.
    const resumed = engine.acquireClaim(REVIEWER.actor_id);
    expect(resumed.claim_id).toBe(first.claim_id);
    expect(resumed.expires_at).not.toBe(first.expires_at);
    engine.releaseClaim(first.claim_id, REVIEWER.actor_id, first.expires_at);
    expect(engine.activeClaim()?.claim_id).toBe(first.claim_id);
    expect(engine.activeClaim()?.expires_at).toBe(resumed.expires_at);
    // The current holder's release still works.
    engine.releaseClaim(resumed.claim_id, REVIEWER.actor_id, resumed.expires_at);
    expect(engine.activeClaim()).toBeNull();
  });
});

describe("review command CAS and idempotency", () => {
  it("rejects a stale expected_version with 409 + current_version and writes nothing", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    const error = expectApiError(
      () => engine.submitReview(flagCommand(ref, claim, 7, "op_stale"), REVIEWER),
      "version_conflict",
      409,
    );
    expect(error.currentVersion).toBe(1);
    expect(error.toBody().current_version).toBe(1);
    expect(storage.count("events")).toBe(0);
    expect(engine.reactionDetail(ref.reaction_id).reaction.version).toBe(1);
  });

  it("returns the original event for a replayed client_op_id and keeps one row", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    const command = flagCommand(ref, claim, 1, "op_once");
    const first = engine.submitReview(command, REVIEWER);
    expect(first.seq).toBe(1);
    const retry = engine.submitReview(command, REVIEWER);
    expect(retry.replayed).toBe(true);
    expect(retry.event.event_id).toBe(first.event.event_id);
    expect(retry.seq).toBe(1);
    expect(storage.count("events")).toBe(1);
    expect(storage.count("ops")).toBe(1);
  });

  it("rejects the same client_op_id with a different payload", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    engine.submitReview(flagCommand(ref, claim, 1, "op_twice", "structure"), REVIEWER);
    const error = expectApiError(
      () => engine.submitReview(flagCommand(ref, claim, 1, "op_twice", "conditions"), REVIEWER),
      "version_conflict",
      409,
    );
    expect(error.currentVersion).toBe(2);
  });

  it("requires the claim the command carries", () => {
    const ref = firstRef(fixtureData);
    expectApiError(
      () => engine.submitReview(flagCommand(ref, "clm_not_the_lease", 1, "op_noclaim"), REVIEWER),
      "claim_required",
      409,
    );
  });
});

describe("state transitions and live cursor", () => {
  it("verify then undo restores the previous status and increments the version", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);

    const flag = engine.submitReview(flagCommand(ref, claim, 1, "op_flag"), REVIEWER);
    expect(flag.event.after.status).toBe("flagged");

    const verify = engine.submitReview(verifyCommand(ref, claim, 2, "op_verify"), REVIEWER);
    expect(verify.event.after.status).toBe("verified");
    expect(verify.event.after.version).toBe(3);
    expect(engine.summary().verified).toBe(1);

    const undo = engine.submitReview(
      {
        project_id: ref.project_id,
        paper_id: ref.paper_id,
        reaction_id: ref.reaction_id,
        client_op_id: "op_undo",
        claim_id: claim,
        expected_version: 3,
        operation: { kind: "undo", target_event_id: verify.event.event_id },
      },
      REVIEWER,
    );
    expect(undo.event.after.status).toBe("flagged");
    expect(undo.event.after.version).toBe(4);
    expect(undo.event.operation).toEqual({ kind: "undo", target_event_id: verify.event.event_id });
  });

  it("only the latest own decision can be undone", () => {
    const aliceClaim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    const flag = engine.submitReview(flagCommand(ref, aliceClaim, 1, "op_a_flag"), REVIEWER);
    engine.submitReview(verifyCommand(ref, aliceClaim, 2, "op_a_verify"), REVIEWER);
    expectApiError(
      () =>
        engine.submitReview(
          {
            project_id: ref.project_id,
            paper_id: ref.paper_id,
            reaction_id: ref.reaction_id,
            client_op_id: "op_a_undo_stale",
            claim_id: aliceClaim,
            expected_version: 3,
            operation: { kind: "undo", target_event_id: flag.event.event_id },
          },
          REVIEWER,
        ),
      "version_conflict",
      409,
    );
  });

  it("publishes a contiguous live event and replays it by after_seq", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    engine.submitReview(flagCommand(ref, claim, 1, "op_1"), REVIEWER);
    engine.submitReview(verifyCommand(ref, claim, 2, "op_2"), REVIEWER);
    engine.submitReview(flagCommand(ref, claim, 3, "op_3", "conditions"), REVIEWER);

    const all = engine.backlog(0);
    expect(all.resync).toBe(false);
    expect(all.seq).toBe(3);
    expect(all.events.map((event) => event.seq)).toEqual([1, 2, 3]);
    expect(all.events[1]?.kind).toBe("review_committed");
    expect(all.events[2]?.reaction_ids).toEqual([ref.reaction_id]);

    const caughtUp = engine.backlog(1);
    expect(caughtUp.events.map((event) => event.seq)).toEqual([2, 3]);

    expect(engine.backlog(99)).toEqual({ events: [], resync: true, seq: 3 });
    expectApiError(() => engine.backlog(-1), "invalid_payload", 400);
  });
});

describe("transaction boundary", () => {
  it("commits claim, CAS, event, projection and seq in exactly one transaction", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    const before = storage.transactions;
    engine.submitReview(flagCommand(ref, claim, 1, "op_tx"), REVIEWER);
    expect(storage.transactions - before).toBe(1);
    expect(storage.count("events")).toBe(1);
    expect(storage.count("ops")).toBe(1);
    expect(storage.count("live")).toBe(1);
    expect(engine.paperRow().seq).toBe(1);
    expect(engine.reactionDetail(ref.reaction_id).reaction.version).toBe(2);
  });

  it("rolls the whole command back when the CAS fails mid-transaction", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    expectApiError(
      () => engine.submitReview(flagCommand(ref, claim, 3, "op_rollback"), REVIEWER),
      "version_conflict",
      409,
    );
    expect(storage.count("events")).toBe(0);
    expect(storage.count("ops")).toBe(0);
    expect(engine.paperRow().seq).toBe(0);
    expect(engine.activeClaim()?.claim_id).toBe(claim);
  });
});

describe("patch export", () => {
  it("exports a deterministic patch over every committed event", () => {
    const claim = claimFor(REVIEWER);
    const ref = firstRef(fixtureData);
    engine.submitReview(flagCommand(ref, claim, 1, "op_p1"), REVIEWER);
    engine.submitReview(verifyCommand(ref, claim, 2, "op_p2"), REVIEWER);

    const patch = engine.exportPatch();
    expect(patch.publication_id).toBe("pub_test_01");
    expect(patch.paper_snapshot_sha256).toBe(fixtureData.snapshotSha256);
    expect(patch.events.map((event) => event.next_version)).toEqual([2, 3]);
    expect(engine.exportPatch().patch_id).toBe(patch.patch_id);
    expect(patch.patch_id.startsWith("pat_")).toBe(true);
  });

  it("refuses to export an empty patch", () => {
    expectApiError(() => engine.exportPatch(), "not_found", 404);
  });
});
