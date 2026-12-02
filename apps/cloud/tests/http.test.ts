/**
 * Worker HTTP surface: authentication, role enforcement, the JSON-not-HTML
 * guarantee, media digest rejection, chemistry proxy failure mode, and the live
 * collaboration endpoints through the real state machine.
 */

import { describe, expect, it } from "vitest";
import { createApp } from "../src/app";
import { AccessVerifier, identityFromClaims, rolesFromClaims } from "../src/auth";
import { runtime } from "../src/contracts";
import {
  buildCommitRequest,
  createHarness,
  makePublishable,
  tokenAuthenticator,
  type TestHarness,
} from "./helpers/fakes";
import { flagCommand, p05, synthetic } from "./helpers/fixtures";

const BASE = "https://chemex.example/api/v2";

function appFor(harness: TestHarness, tokens?: Record<string, unknown>) {
  return createApp({
    env: harness.env,
    authenticate: tokenAuthenticator(tokens as never),
    now: harness.now,
  });
}

async function call(
  harness: TestHarness,
  path: string,
  init: RequestInit = {},
  token: string | null = "token-alice",
) {
  const headers = new Headers(init.headers ?? {});
  if (token !== null) headers.set("Cf-Access-Jwt-Assertion", token);
  return appFor(harness)(new Request(`${BASE}${path}`, { ...init, headers }));
}

function expectJson(response: Response): Promise<unknown> {
  const contentType = response.headers.get("content-type") ?? "";
  expect(contentType).toContain("application/json");
  return response.json();
}

/** Upload the fixture's content-addressed assets and commit the publication. */
async function publishFixture(
  harness: TestHarness,
  fixture = makePublishable({ paper: synthetic().paper, reactions: synthetic().reactions }),
  publicationId = "pub_test_01",
) {
  const app = appFor(harness);
  for (const media of fixture.media) {
    const response = await app(
      new Request(`${BASE}/publications/${publicationId}/assets/${media.sha256}`, {
        method: "POST",
        headers: { "Cf-Access-Jwt-Assertion": "token-alice", "content-type": media.contentType },
        body: media.bytes,
      }),
    );
    expect(response.status).toBe(200);
  }
  for (const page of fixture.pages) {
    const response = await app(
      new Request(`${BASE}/publications/${publicationId}/assets/${page.sha256}?media_id=${encodeURIComponent(page.media_id)}`, {
        method: "POST",
        headers: { "Cf-Access-Jwt-Assertion": "token-alice", "content-type": page.contentType },
        body: page.bytes,
      }),
    );
    expect(response.status).toBe(200);
  }
  const commit = await app(
    new Request(`${BASE}/publications/${publicationId}/commit`, {
      method: "POST",
      headers: { "Cf-Access-Jwt-Assertion": "token-alice", "content-type": "application/json" },
      body: JSON.stringify(buildCommitRequest(fixture, publicationId)),
    }),
  );
  expect(commit.status).toBe(200);
  return {
    fixture,
    publicationId,
    projectId: fixture.paper.project_id,
    paperId: fixture.paper.paper_id,
    reactionId: (fixture.reactions[0] as { reaction_id: string }).reaction_id,
  };
}

describe("authentication and session", () => {
  it("rejects an unauthenticated API call with a JSON 401", async () => {
    const harness = createHarness();
    const response = await call(harness, "/session", {}, null);
    expect(response.status).toBe(401);
    const body = (await expectJson(response)) as { ok: boolean; error: { code: string } };
    expect(body.ok).toBe(false);
    expect(body.error.code).toBe("invalid_payload");
  });

  it("returns a cloud session with workspace_write disabled", async () => {
    const harness = createHarness();
    const response = await call(harness, "/session");
    expect(response.status).toBe(200);
    const body = (await expectJson(response)) as { ok: boolean; value: Record<string, unknown> };
    expect(body.value.mode).toBe("cloud");
    expect(body.value.capabilities).toMatchObject({
      workspace_write: false,
      native_clipboard: false,
      review: true,
      publish: true,
      ocsr: true,
      export_patch: true,
    });
    expect(() => runtime.validateSession(body.value)).not.toThrow();

    const viewer = await call(harness, "/session", {}, "token-viewer");
    const viewerBody = (await expectJson(viewer)) as { value: { capabilities: Record<string, boolean> } };
    expect(viewerBody.value.capabilities.review).toBe(false);
    expect(viewerBody.value.capabilities.publish).toBe(false);
  });

  it("refuses a review write for a viewer with a JSON 403", async () => {
    const harness = createHarness();
    const published = await publishFixture(harness);
    const response = await call(
      harness,
      `/projects/${published.projectId}/papers/${published.paperId}/claim`,
      { method: "POST" },
      "token-viewer",
    );
    expect(response.status).toBe(403);
    const body = (await expectJson(response)) as { error: { code: string } };
    expect(body.error.code).toBe("invalid_payload");
  });
});

describe("routing never answers HTML", () => {
  it("falls back to the SPA only for non-API paths", async () => {
    const harness = createHarness();
    const response = await appFor(harness)(new Request("https://chemex.example/deep/link"));
    expect(response.headers.get("content-type")).toContain("text/html");
    expect(harness.assets.calls).toEqual(["/deep/link"]);
  });

  it("returns a JSON 404 for an unknown /api/v2 route", async () => {
    const harness = createHarness();
    const response = await call(harness, "/does-not-exist");
    expect(response.status).toBe(404);
    const body = (await expectJson(response)) as { error: { code: string } };
    expect(body.error.code).toBe("not_found");
    expect(harness.assets.calls).toEqual([]);
  });

  it("returns a JSON 404 for /api outside v2 and a JSON 405 for a wrong method", async () => {
    const harness = createHarness();
    const insideV2 = await call(harness, "/v1/projects");
    expect(insideV2.status).toBe(404);
    await expectJson(insideV2);

    const outside = await appFor(harness)(
      new Request("https://chemex.example/api/other", {
        headers: { "Cf-Access-Jwt-Assertion": "token-alice" },
      }),
    );
    expect(outside.status).toBe(404);
    await expectJson(outside);

    const wrongMethod = await call(harness, "/session", { method: "DELETE" });
    expect(wrongMethod.status).toBe(405);
    const body = (await expectJson(wrongMethod)) as { error: { code: string } };
    expect(body.error.code).toBe("invalid_payload");
  });

  it("keeps an internal handler failure JSON even when the error is unexpected", async () => {
    const harness = createHarness();
    const throwing = createApp({
      env: harness.env,
      authenticate: async () => {
        throw new TypeError("boom");
      },
    });
    const response = await throwing(
      new Request(`${BASE}/session`, { headers: { "Cf-Access-Jwt-Assertion": "token-alice" } }),
    );
    expect(response.status).toBe(500);
    const body = (await expectJson(response)) as { ok: boolean; error: { code: string } };
    expect(body.ok).toBe(false);
    expect(body.error.code).toBe("provider_unavailable");
  });
});

describe("media assets", () => {
  it("rejects bytes whose sha256 does not match the URL", async () => {
    const harness = createHarness();
    const wrong = "0".repeat(64);
    const response = await call(harness, `/publications/pub_x/assets/${wrong}`, {
      method: "POST",
      headers: { "content-type": "application/pdf" },
      body: new TextEncoder().encode("not that digest"),
    });
    expect(response.status).toBe(400);
    const body = (await expectJson(response)) as { error: { code: string } };
    expect(body.error.code).toBe("invalid_payload");
    expect([...harness.media.objects.keys()]).toEqual([]);
  });

  it("stores matching bytes content-addressed and serves published media back", async () => {
    const harness = createHarness();
    const published = await publishFixture(harness);
    const first = published.fixture.media[0];
    if (first === undefined) throw new Error("fixture has no media");
    expect([...harness.media.objects.keys()]).toContain(`media/${first.sha256}`);

    const media = await call(
      harness,
      `/projects/${published.projectId}/papers/${published.paperId}/media/${first.media_id}`,
    );
    expect(media.status).toBe(200);
    expect(media.headers.get("content-type")).toBe(first.contentType);
    expect(new Uint8Array(await media.arrayBuffer())).toEqual(first.bytes);

    const unknown = await call(
      harness,
      `/projects/${published.projectId}/papers/${published.paperId}/media/med_not_published`,
    );
    expect(unknown.status).toBe(404);
    await expectJson(unknown);
  });

  it("serves mapped context pages by source/page without widening media_ids", async () => {
    const harness = createHarness();
    const published = await publishFixture(harness);
    const page = published.fixture.pages[0];
    if (page === undefined) throw new Error("fixture needs a context page");
    const response = await call(
      harness,
      `/projects/${published.projectId}/papers/${published.paperId}/sources/${page.source_id}/pages/${page.page}`,
    );
    expect(response.status).toBe(200);
    expect(response.headers.get("content-type")).toBe("image/png");
    expect(new Uint8Array(await response.arrayBuffer())).toEqual(page.bytes);

    // Context pages are a separate, validated map, not undeclared Source/Crop media.
    const direct = await call(
      harness,
      `/projects/${published.projectId}/papers/${published.paperId}/media/${page.media_id}`,
    );
    expect(direct.status).toBe(404);
    const missing = await call(
      harness,
      `/projects/${published.projectId}/papers/${published.paperId}/sources/${page.source_id}/pages/999`,
    );
    expect(missing.status).toBe(404);
  });
});

describe("chemistry proxy", () => {
  it("answers a structured 502 provider_unavailable when the tunnel backend is down", async () => {
    const harness = createHarness();
    const app = createApp({
      env: harness.env,
      authenticate: tokenAuthenticator(),
      chemFetch: async () => {
        throw new TypeError("connect ECONNREFUSED");
      },
    });
    const response = await app(
      new Request(`${BASE}/chem/render`, {
        method: "POST",
        headers: { "Cf-Access-Jwt-Assertion": "token-alice", "content-type": "application/json" },
        body: JSON.stringify({}),
      }),
    );
    expect(response.status).toBe(502);
    const body = (await expectJson(response)) as { ok: boolean; error: { code: string } };
    expect(body.ok).toBe(false);
    expect(body.error.code).toBe("provider_unavailable");
  });

  it("passes a successful JSON answer through and refuses an HTML answer", async () => {
    const harness = createHarness();
    const okApp = createApp({
      env: harness.env,
      authenticate: tokenAuthenticator(),
      chemFetch: async () =>
        new Response(JSON.stringify({ ok: true, value: { svg: "<svg/>" } }), {
          headers: { "content-type": "application/json" },
        }),
    });
    const passed = await okApp(
      new Request(`${BASE}/chem/render`, {
        method: "POST",
        headers: { "Cf-Access-Jwt-Assertion": "token-alice", "content-type": "application/json" },
        body: "{}",
      }),
    );
    expect(passed.status).toBe(200);
    await expectJson(passed);

    const htmlApp = createApp({
      env: harness.env,
      authenticate: tokenAuthenticator(),
      chemFetch: async () => new Response("<html>tunnel error</html>", { headers: { "content-type": "text/html" } }),
    });
    const refused = await htmlApp(
      new Request(`${BASE}/chem/ocsr`, {
        method: "POST",
        headers: { "Cf-Access-Jwt-Assertion": "token-alice", "content-type": "multipart/form-data" },
        body: "x",
      }),
    );
    expect(refused.status).toBe(502);
    await expectJson(refused);
  });
});

describe("collaboration over HTTP", () => {
  it("exposes the live collaboration endpoints and their JSON failures", async () => {
    const harness = createHarness();
    const published = await publishFixture(harness);
    const claimPath = `/projects/${published.projectId}/papers/${published.paperId}/claim`;

    const aliceClaim = await call(harness, claimPath, { method: "POST" });
    expect(aliceClaim.status).toBe(200);
    const claim = ((await expectJson(aliceClaim)) as { value: { claim_id: string } }).value;

    const bobClaim = await call(harness, claimPath, { method: "POST" }, "token-bob");
    expect(bobClaim.status).toBe(423);
    const held = (await expectJson(bobClaim)) as { error: { code: string; claim_expires_at: string } };
    expect(held.error.code).toBe("claim_held");
    expect(held.error.claim_expires_at).toBe("2026-12-01T00:02:00Z");

    const ref = {
      project_id: published.projectId,
      paper_id: published.paperId,
      reaction_id: published.reactionId,
    };
    // A reaction id embeds percent-encoded components, so the path segment must be
    // encoded once (`encodeURIComponent`) to survive the router's single decode.
    const encodedReaction = encodeURIComponent(published.reactionId);
    const reviewPath = `/projects/${published.projectId}/papers/${published.paperId}/reactions/${encodedReaction}/review`;
    const ok = await call(harness, reviewPath, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(flagCommand(ref, claim.claim_id, 1, "op_http_1")),
    });
    expect(ok.status).toBe(200);
    const ack = (await expectJson(ok)) as { value: { event: { event_id: string }; seq: number } };
    expect(ack.value.seq).toBe(1);

    const retry = await call(harness, reviewPath, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(flagCommand(ref, claim.claim_id, 1, "op_http_1")),
    });
    const retryAck = (await expectJson(retry)) as { value: { event: { event_id: string }; seq: number } };
    expect(retryAck.value.event.event_id).toBe(ack.value.event.event_id);
    expect(retryAck.value.seq).toBe(1);

    const stale = await call(harness, reviewPath, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(flagCommand(ref, claim.claim_id, 1, "op_http_stale")),
    });
    expect(stale.status).toBe(409);
    const conflict = (await expectJson(stale)) as { error: { code: string; current_version: number } };
    expect(conflict.error.code).toBe("version_conflict");
    expect(conflict.error.current_version).toBe(2);

    const live = await call(harness, `/projects/${published.projectId}/papers/${published.paperId}/live`);
    expect(live.status).toBe(426);
    await expectJson(live);

    const release = await call(harness, `${claimPath}/${claim.claim_id}`, { method: "DELETE" });
    expect(release.status).toBe(204);
    const reacquired = await call(harness, claimPath, { method: "POST" }, "token-bob");
    expect(reacquired.status).toBe(200);
  });

  it("aggregates real claims, review actors, counts and paper patches", async () => {
    const harness = createHarness();
    const published = await publishFixture(harness);
    const paperPath = `/projects/${published.projectId}/papers/${published.paperId}`;
    const claimResponse = await call(harness, `${paperPath}/claim`, { method: "POST" });
    const claim = ((await expectJson(claimResponse)) as { value: { claim_id: string } }).value;

    const mine = await call(harness, `/projects/${published.projectId}/collaboration`);
    const mineBody = (await expectJson(mine)) as {
      value: { papers: Array<{ state: string; holder: { actor_id: string } | null }>; project: { reviewers: number } };
    };
    expect(mineBody.value.papers[0]).toMatchObject({ state: "held_by_me", holder: { actor_id: "user_alice" } });
    expect(mineBody.value.project.reviewers).toBe(0);

    const other = await call(harness, `/projects/${published.projectId}/collaboration`, {}, "token-bob");
    const otherBody = (await expectJson(other)) as { value: { papers: Array<{ state: string }> } };
    expect(otherBody.value.papers[0]?.state).toBe("held_by_other");

    const ref = { project_id: published.projectId, paper_id: published.paperId, reaction_id: published.reactionId };
    const review = await call(harness, `${paperPath}/reactions/${encodeURIComponent(published.reactionId)}/review`, {
      method: "POST",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(flagCommand(ref, claim.claim_id, 1, "op_collaboration")),
    });
    expect(review.status).toBe(200);
    const aggregate = await call(harness, `/projects/${published.projectId}/collaboration`, {}, "token-bob");
    const aggregateBody = (await expectJson(aggregate)) as {
      value: { project: { reviewers: number; flagged: number }; papers: Array<{ total: number }>; seq: number };
    };
    expect(aggregateBody.value.project).toMatchObject({ reviewers: 1, flagged: 1 });
    expect(aggregateBody.value.papers[0]?.total).toBe(published.fixture.reactions.length);
    expect(aggregateBody.value.seq).toBe(1);

    const patch = await call(harness, `${paperPath}/patch`);
    expect(patch.status).toBe(200);
    const patchBody = (await expectJson(patch)) as { value: { events: unknown[]; paper_snapshot_sha256: string } };
    expect(patchBody.value.events).toHaveLength(1);
    expect(patchBody.value.paper_snapshot_sha256).toBe(published.fixture.snapshotSha256);
  });

  it("rejects a malformed page cursor instead of silently showing page one", async () => {
    const harness = createHarness();
    await publishFixture(harness);
    const response = await call(harness, "/projects?cursor=not-a-cursor");
    expect(response.status).toBe(400);
    await expectJson(response);
  });

  it("lists only committed publications", async () => {
    const harness = createHarness();
    const before = await call(harness, "/projects");
    const beforeBody = (await expectJson(before)) as { value: { items: unknown[] } };
    expect(beforeBody.value.items).toEqual([]);

    const published = await publishFixture(harness);
    const after = await call(harness, "/projects");
    const afterBody = (await expectJson(after)) as { value: { items: Array<{ project_id: string; counts: { papers: number } }> } };
    expect(afterBody.value.items.map((item) => item.project_id)).toEqual([published.projectId]);
    expect(afterBody.value.items[0]?.counts.papers).toBe(1);

    const reactions = await call(
      harness,
      `/projects/${published.projectId}/papers/${published.paperId}/reactions`,
    );
    const reactionBody = (await expectJson(reactions)) as { value: { items: unknown[] } };
    expect(reactionBody.value.items).toHaveLength((synthetic().reactions as unknown[]).length);
  });

  it("reads the six-entry p05 baseline through the review endpoints", async () => {
    const harness = createHarness();
    const fixture = p05();
    const published = await publishFixture(
      harness,
      makePublishable({ paper: fixture.paper, reactions: fixture.reactions }),
      "pub_p05",
    );
    const papers = await call(harness, `/projects/${published.projectId}/papers`);
    const body = (await expectJson(papers)) as { value: { items: Array<{ counts: Record<string, number> }> } };
    expect(body.value.items[0]?.counts.pending).toBe(6);
  });
});

/* --------------------- Access JWT / JWKS verification --------------------- */

const TEAM = "chemex.cloudflareaccess.com";
const AUD = "chemex-review";

function b64url(input: string | Uint8Array): string {
  const bytes = typeof input === "string" ? new TextEncoder().encode(input) : input;
  let binary = "";
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

async function accessKeys() {
  const pair = (await crypto.subtle.generateKey(
    { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
    true,
    ["sign", "verify"],
  )) as CryptoKeyPair;
  const publicJwk = (await crypto.subtle.exportKey("jwk", pair.publicKey)) as JsonWebKey;
  return { pair, jwk: { ...publicJwk, kid: "test-key-1", alg: "RS256", use: "sig" } };
}

async function signAccessJwt(privateKey: CryptoKey, payload: Record<string, unknown>): Promise<string> {
  const header = b64url(JSON.stringify({ alg: "RS256", typ: "JWT", kid: "test-key-1" }));
  const body = b64url(JSON.stringify(payload));
  const signingInput = header + "." + body;
  const signature = await crypto.subtle.sign(
    "RSASSA-PKCS1-v1_5",
    privateKey,
    new TextEncoder().encode(signingInput),
  );
  return signingInput + "." + b64url(new Uint8Array(signature));
}

async function verifyWith(
  keys: { pair: CryptoKeyPair; jwk: JsonWebKey },
  token: string,
  nowSeconds = Math.floor(Date.now() / 1000),
) {
  const verifier = new AccessVerifier({
    teamDomain: TEAM,
    audience: AUD,
    fetchFn: (async () =>
      new Response(JSON.stringify({ keys: [keys.jwk] }), {
        headers: { "content-type": "application/json" },
      })) as typeof fetch,
    now: () => nowSeconds * 1000,
  });
  return verifier.verify(token);
}

function validClaims(overrides: Record<string, unknown> = {}) {
  const now = Math.floor(Date.now() / 1000);
  return {
    sub: "user_access_01",
    email: "reviewer@example.org",
    aud: [AUD],
    iss: "https://" + TEAM,
    iat: now - 10,
    exp: now + 600,
    groups: ["chemex-publishers"],
    ...overrides,
  };
}

describe("Access JWT verification (JWKS, aud/exp/iss)", () => {
  it("accepts a correctly signed token and derives publisher+reviewer roles", async () => {
    const keys = await accessKeys();
    const token = await signAccessJwt(keys.pair.privateKey, validClaims());
    const claims = await verifyWith(keys, token);
    expect(claims.sub).toBe("user_access_01");
    const options = { teamDomain: TEAM, audience: AUD };
    const identity = identityFromClaims(options, claims);
    expect(identity.actor_id).toBe("user_access_01");
    expect(identity.email).toBe("reviewer@example.org");
    expect(identity.roles).toEqual(["publisher", "reviewer"]);
    expect(rolesFromClaims(options, { ...claims, groups: ["chemex-reviewers"] })).toEqual(["reviewer"]);
    expect(rolesFromClaims(options, { ...claims, groups: [] })).toEqual([]);
  });

  it("rejects an expired token", async () => {
    const keys = await accessKeys();
    const now = Math.floor(Date.now() / 1000);
    const token = await signAccessJwt(keys.pair.privateKey, validClaims({ exp: now - 120 }));
    await expect(verifyWith(keys, token)).rejects.toThrow(/expired/);
  });

  it("rejects the wrong audience and the wrong issuer", async () => {
    const keys = await accessKeys();
    const wrongAudience = await signAccessJwt(keys.pair.privateKey, validClaims({ aud: ["another-app"] }));
    await expect(verifyWith(keys, wrongAudience)).rejects.toThrow(/audience/);
    const wrongIssuer = await signAccessJwt(keys.pair.privateKey, validClaims({ iss: "https://evil.example" }));
    await expect(verifyWith(keys, wrongIssuer)).rejects.toThrow(/issuer/);
  });

  it("rejects a tampered payload and a signature from another key", async () => {
    const keys = await accessKeys();
    const token = await signAccessJwt(keys.pair.privateKey, validClaims());
    const parts = token.split(".");
    const header = parts[0] as string;
    const signature = parts[2] as string;
    const tampered = header + "." + b64url(JSON.stringify(validClaims({ sub: "attacker" }))) + "." + signature;
    await expect(verifyWith(keys, tampered)).rejects.toThrow(/signature/);

    const other = await accessKeys();
    await expect(verifyWith(other, token)).rejects.toThrow(/signature/);
  });

  it("fails closed when the team JWKS cannot be fetched", async () => {
    const verifier = new AccessVerifier({
      teamDomain: TEAM,
      audience: AUD,
      fetchFn: (async () => {
        throw new TypeError("network down");
      }) as typeof fetch,
    });
    const keys = await accessKeys();
    const token = await signAccessJwt(keys.pair.privateKey, validClaims());
    await expect(verifier.verify(token)).rejects.toThrow(/unreachable/);
  });
});
