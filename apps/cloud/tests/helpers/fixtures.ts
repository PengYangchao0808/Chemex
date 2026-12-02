/**
 * Frozen contract fixtures (W0-A) reused as cloud test data, plus the handler
 * input builders both the state tests and the HTTP tests share.
 */

import { readFileSync } from "node:fs";
import type { Paper, Proposal, Reaction } from "../../src/contracts";
import { digestJson } from "../../src/contracts";
import type { SeedInput } from "../../src/state/engine";

const FIXTURE_ROOT = new URL("../../../../contracts/v2/fixtures/", import.meta.url);

export function fixture<T>(name: string): T {
  return JSON.parse(readFileSync(new URL(name, FIXTURE_ROOT), "utf8")) as T;
}

export interface PaperFixture {
  paper: Paper;
  reactions: Reaction[];
  proposals: Proposal[];
  snapshotSha256: string;
}

function load(paperFile: string, reactionsFile: string): PaperFixture {
  const paper = fixture<Paper>(paperFile);
  const file = fixture<{ reactions: Reaction[]; proposals: Proposal[] }>(reactionsFile);
  return {
    paper,
    reactions: file.reactions,
    proposals: file.proposals,
    snapshotSha256: digestJson(paper),
  };
}

/** The real p05 six-entry demo subset. */
export function p05(): PaperFixture {
  return load("p05.paper.json", "p05.reactions.json");
}

/** Synthetic main+SI paper with real media ids and a crop, used for publishing. */
export function synthetic(): PaperFixture {
  return load("synthetic-main-si.paper.json", "synthetic-main-si.reactions.json");
}

export function seedInput(
  fixtureData: PaperFixture,
  overrides: Partial<SeedInput> = {},
): SeedInput {
  return {
    publication_id: "pub_test_01",
    project_id: fixtureData.paper.project_id,
    paper_id: fixtureData.paper.paper_id,
    snapshot_sha256: fixtureData.snapshotSha256,
    snapshot_seq: 4,
    paper: fixtureData.paper,
    reactions: fixtureData.reactions,
    proposals: fixtureData.proposals,
    ...overrides,
  };
}

export const REVIEWER = { actor_id: "user_alice", display_name: "Alice Reviewer" };
export const OTHER_REVIEWER = { actor_id: "user_bob", display_name: "Bob Reviewer" };

export function flagCommand(
  ref: { project_id: string; paper_id: string; reaction_id: string },
  claimId: string,
  expectedVersion: number,
  clientOpId: string,
  tag = "structure",
) {
  return {
    project_id: ref.project_id,
    paper_id: ref.paper_id,
    reaction_id: ref.reaction_id,
    client_op_id: clientOpId,
    claim_id: claimId,
    expected_version: expectedVersion,
    operation: { kind: "flag", tag, note: null },
  };
}

export function verifyCommand(
  ref: { project_id: string; paper_id: string; reaction_id: string },
  claimId: string,
  expectedVersion: number,
  clientOpId: string,
) {
  const check = { result: "not_reported", evidence_ids: [], reason: "checked by fixture reviewer" };
  const checks = {
    structures: { ...check },
    conditions: { ...check },
    outcomes: { ...check },
    provenance: { ...check },
  };
  return {
    project_id: ref.project_id,
    paper_id: ref.paper_id,
    reaction_id: ref.reaction_id,
    client_op_id: clientOpId,
    claim_id: claimId,
    expected_version: expectedVersion,
    operation: { kind: "verify", checks },
  };
}

/** The `{project, paper, reaction}` ref of the first seeded reaction. */
export function firstRef(fixtureData: PaperFixture) {
  const reaction = fixtureData.reactions[0] as Reaction;
  return {
    project_id: reaction.project_id,
    paper_id: reaction.paper_id,
    reaction_id: reaction.reaction_id,
  };
}
