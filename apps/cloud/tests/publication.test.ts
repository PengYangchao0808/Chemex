/**
 * Publication protocol: content-addressed asset upload, snapshot/reference
 * validation, immutability, and the rule that an unfinished commit is invisible.
 */

import { describe, expect, it } from "vitest";
import { createApp } from "../src/app";
import { buildCommitRequest, createHarness, makePublishable, tokenAuthenticator, type TestHarness } from "./helpers/fakes";
import { digestJson } from "../src/contracts";
import { p05, synthetic } from "./helpers/fixtures";

const BASE = "https://chemex.example/api/v2";

function fixture() {
  return makePublishable({ paper: synthetic().paper, reactions: synthetic().reactions });
}

function app(harness: TestHarness) {
  return createApp({ env: harness.env, authenticate: tokenAuthenticator(), now: harness.now });
}

async function post(
  harness: TestHarness,
  path: string,
  body?: BodyInit,
  token = "token-alice",
  contentType = "application/json",
): Promise<Response> {
  return app(harness)(
    new Request(`${BASE}${path}`, {
      method: "POST",
      headers: { "Cf-Access-Jwt-Assertion": token, "content-type": contentType },
      body,
    }),
  );
}

async function uploadAssets(harness: TestHarness, data = fixture(), publicationId = "pub_test_01"): Promise<void> {
  for (const media of data.media) {
    const response = await post(
      harness,
      `/publications/${publicationId}/assets/${media.sha256}`,
      media.bytes,
      "token-alice",
      media.contentType,
    );
    expect(response.status).toBe(200);
  }
}

async function commit(harness: TestHarness, request: unknown, publicationId = "pub_test_01", token = "token-alice") {
  return post(harness, `/publications/${publicationId}/commit`, JSON.stringify(request), token);
}

async function listProjects(harness: TestHarness) {
  const response = await app(harness)(
    new Request(`${BASE}/projects`, { headers: { "Cf-Access-Jwt-Assertion": "token-alice" } }),
  );
  expect(response.status).toBe(200);
  const body = (await response.json()) as { value: { items: Array<{ project_id: string; counts: Record<string, number> }> } };
  return body.value.items;
}

describe("commit validation", () => {
  it("refuses a snapshot whose declared digest does not match its content", async () => {
    const harness = createHarness();
    const data = fixture();
    await uploadAssets(harness, data);
    const request = buildCommitRequest(data);
    request.papers[0]!.paper_snapshot_sha256 = "0".repeat(64);
    const response = await commit(harness, request);
    expect(response.status).toBe(400);
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("invalid_payload");
    expect(await listProjects(harness)).toEqual([]);
  });

  it("refuses a commit whose referenced asset was never uploaded", async () => {
    const harness = createHarness();
    const data = fixture();
    await uploadAssets(harness, data);
    const missing = data.media[1];
    if (missing === undefined) throw new Error("fixture needs at least two media entries");
    harness.media.objects.delete(`media/${missing.sha256}`);
    const response = await commit(harness, buildCommitRequest(data));
    expect(response.status).toBe(400);
    const body = (await response.json()) as { error: { message: string } };
    expect(body.error.message).toContain("has not been uploaded");
    expect(await listProjects(harness)).toEqual([]);
  });

  it("refuses inconsistent media declarations", async () => {
    const harness = createHarness();
    const data = fixture();
    await uploadAssets(harness, data);

    const duplicated = buildCommitRequest(data);
    duplicated.papers[0]!.media_ids = [...duplicated.papers[0]!.media_ids, data.media[0]!.media_id];
    expect((await commit(harness, duplicated)).status).toBe(400);

    const extra = buildCommitRequest(data);
    extra.papers[0]!.media_ids = [...extra.papers[0]!.media_ids, "med_not_referenced"];
    expect((await commit(harness, extra)).status).toBe(400);

    expect(await listProjects(harness)).toEqual([]);
  });

  it("requires the path publication id to match the body", async () => {
    const harness = createHarness();
    const data = fixture();
    await uploadAssets(harness, data);
    const response = await commit(harness, { ...buildCommitRequest(data), publication_id: "pub_other" });
    expect(response.status).toBe(400);
    expect(await listProjects(harness)).toEqual([]);
  });

  it("requires the publisher role for upload and commit", async () => {
    const harness = createHarness();
    const data = fixture();
    const denied = await post(
      harness,
      `/publications/pub_test_01/assets/${data.media[0]!.sha256}`,
      data.media[0]!.bytes,
      "token-bob",
      "image/png",
    );
    expect(denied.status).toBe(403);
    await uploadAssets(harness, data);
    const commitDenied = await commit(harness, buildCommitRequest(data), "pub_test_01", "token-bob");
    expect(commitDenied.status).toBe(403);
    expect(await listProjects(harness)).toEqual([]);
  });

  it("never lists a publication whose durable objects could not be seeded", async () => {
    const harness = createHarness({
      PAPER_DO: {
        idFromName: (name: string) => ({ toString: () => name }),
        get: () => ({
          fetch: async () => {
            throw new Error("durable object unavailable");
          },
        }),
      },
    });
    const data = fixture();
    // The failing namespace also breaks asset upload? No: assets only touch R2.
    await uploadAssets(harness, data);
    const response = await commit(harness, buildCommitRequest(data));
    expect(response.status).toBe(500);
    await response.json();
    expect([...harness.media.objects.keys()].some((key) => key.includes("manifest"))).toBe(false);
    expect(harness.media.objects.has("projects/proj_synthetic.json")).toBe(false);
  });
});

describe("immutable publication", () => {
  it("lists the project only after commit and replays a byte-identical commit", async () => {
    const harness = createHarness();
    const data = fixture();
    await uploadAssets(harness, data);
    expect(await listProjects(harness)).toEqual([]);

    const first = await commit(harness, buildCommitRequest(data));
    expect(first.status).toBe(200);
    const firstBody = (await first.json()) as { value: { publication_id: string; committed_at: string } };
    expect(firstBody.value.committed_at).toBe("2026-12-01T00:00:00Z");

    const listed = await listProjects(harness);
    expect(listed.map((project) => project.project_id)).toEqual(["proj_synthetic"]);

    harness.advance(3600);
    const replay = await commit(harness, buildCommitRequest(data));
    expect(replay.status).toBe(200);
    const replayBody = (await replay.json()) as { value: { committed_at: string } };
    expect(replayBody.value.committed_at).toBe(firstBody.value.committed_at);
  });

  it("refuses a second commit of the same publication with a different snapshot", async () => {
    const harness = createHarness();
    const data = fixture();
    await uploadAssets(harness, data);
    expect((await commit(harness, buildCommitRequest(data))).status).toBe(200);

    const changed = {
      ...data,
      paper: { ...data.paper, title: "changed after publication" },
      snapshotSha256: "",
    };
    changed.snapshotSha256 = digestJson(changed.paper);
    const response = await commit(harness, buildCommitRequest(changed));
    expect(response.status).toBe(409);
    const body = (await response.json()) as { error: { code: string } };
    expect(body.error.code).toBe("version_conflict");
    const listed = await listProjects(harness);
    expect(listed).toHaveLength(1);
  });

  it("publishes a paper without media (p05 has no media ids) and seeds the baseline", async () => {
    const harness = createHarness();
    const data = makePublishable({ paper: p05().paper, reactions: p05().reactions });
    expect(data.media).toEqual([]);
    const response = await commit(harness, buildCommitRequest(data, "pub_p05"), "pub_p05");
    expect(response.status).toBe(200);
    expect((await listProjects(harness)).map((project) => project.project_id)).toEqual(["proj_public_demo"]);

    const engine = harness.objects.engine("pub_p05|proj_public_demo|p05");
    const snapshot = engine.snapshot();
    expect(snapshot.reactions).toHaveLength(6);
    expect(snapshot.snapshot_seq).toBe(4);
    expect(snapshot.seq).toBe(0);
    expect(snapshot.snapshot_sha256).toBe(data.snapshotSha256);
  });

  it("aggregates Durable Object counts into the catalog", async () => {
    const harness = createHarness();
    const data = makePublishable({ paper: p05().paper, reactions: p05().reactions });
    await commit(harness, buildCommitRequest(data, "pub_p05"), "pub_p05");

    const engine = harness.objects.engine("pub_p05|proj_public_demo|p05");
    const ref = engine.snapshot().reactions[0]!.reaction_id;
    const claim = engine.acquireClaim("user_bob");
    engine.submitReview(
      {
        project_id: "proj_public_demo",
        paper_id: "p05",
        reaction_id: ref,
        client_op_id: "op_counts",
        claim_id: claim.claim_id,
        expected_version: 1,
        operation: { kind: "verify", checks: verificationChecks() },
      },
      { actor_id: "user_bob", display_name: "Bob Reviewer" },
    );

    const listed = await listProjects(harness);
    expect(listed[0]?.counts).toMatchObject({ papers: 1, reactions: 6, pending: 5, verified: 1 });

    const papers = await app(harness)(
      new Request(`${BASE}/projects/proj_public_demo/papers`, {
        headers: { "Cf-Access-Jwt-Assertion": "token-alice" },
      }),
    );
    const papersBody = (await papers.json()) as { value: { items: Array<{ counts: Record<string, number> }> } };
    expect(papersBody.value.items[0]?.counts).toMatchObject({ papers: 1, verified: 1, pending: 5 });

    const verifiedOnly = await app(harness)(
      new Request(`${BASE}/projects/proj_public_demo/papers?status=verified`, {
        headers: { "Cf-Access-Jwt-Assertion": "token-alice" },
      }),
    );
    const verifiedBody = (await verifiedOnly.json()) as { value: { items: unknown[] } };
    expect(verifiedBody.value.items).toHaveLength(1);
  });
});

function verificationChecks() {
  const check = { result: "not_reported", evidence_ids: [], reason: "fixture check" };
  return { structures: { ...check }, conditions: { ...check }, outcomes: { ...check }, provenance: { ...check } };
}
