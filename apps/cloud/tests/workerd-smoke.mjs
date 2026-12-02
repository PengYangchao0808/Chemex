/**
 * Manual workerd smoke test — the real Worker + Durable Object SQLite + R2 under
 * `wrangler dev --local` (no Cloudflare account).
 *
 * Prereq (another terminal, from `apps/cloud`):
 *
 *   wrangler dev --local --ip 127.0.0.1 --port 8799 \
 *     --var ACCESS_JWKS_URL:http://127.0.0.1:8798/certs \
 *     --var CHEM_SERVICE_URL:http://127.0.0.1:8798
 *
 * Then: `node tests/workerd-smoke.mjs`
 *
 * It generates an RSA keypair, serves the JWKS and a chemistry stub on
 * 127.0.0.1:8798, signs an Access-shaped JWT, and walks publish -> commit ->
 * claim -> review -> patch -> media -> chem-proxy against the running Worker.
 * This is how the deploy-phase Access JWT is simulated without a Cloudflare team;
 * it is NOT a substitute for the real Access verification, which stays a
 * deployment acceptance item.
 */

import { createServer } from "node:http";
import { readFileSync } from "node:fs";
import { webcrypto as crypto } from "node:crypto";

const WORKER = "http://127.0.0.1:8799";
const STUB = "http://127.0.0.1:8798";
const TEAM_DOMAIN = "chemex.cloudflareaccess.com";
const AUDIENCE = "chemex-review";
const FIXTURES = new URL("../../../contracts/v2/fixtures/", import.meta.url);

const runtime = await import(new URL("../../../contracts/v2/runtime.mjs", import.meta.url));
const { canonicalJson, sha256Hex } = runtime;

let passed = 0;
const failures = [];

function check(name, condition, detail = "") {
  if (condition) {
    passed += 1;
    console.log(`ok ${passed} - ${name}`);
  } else {
    failures.push(name);
    console.log(`FAIL - ${name} ${detail}`);
  }
}

/* --------------------------- Access JWT material --------------------------- */

const pair = await crypto.subtle.generateKey(
  { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
  true,
  ["sign", "verify"],
);
const publicJwk = await crypto.subtle.exportKey("jwk", pair.publicKey);
const jwks = { keys: [{ ...publicJwk, kid: "smoke-key", alg: "RS256", use: "sig" }] };

function b64url(input) {
  const bytes = typeof input === "string" ? new TextEncoder().encode(input) : input;
  return Buffer.from(bytes).toString("base64url");
}

async function accessToken(claims = {}) {
  const now = Math.floor(Date.now() / 1000);
  const payload = {
    sub: "user_smoke_publisher",
    email: "publisher@example.org",
    aud: [AUDIENCE],
    iss: `https://${TEAM_DOMAIN}`,
    iat: now - 10,
    exp: now + 3600,
    groups: ["chemex-publishers"],
    ...claims,
  };
  const header = b64url(JSON.stringify({ alg: "RS256", typ: "JWT", kid: "smoke-key" }));
  const body = b64url(JSON.stringify(payload));
  const signature = await crypto.subtle.sign(
    "RSASSA-PKCS1-v1_5",
    pair.privateKey,
    new TextEncoder().encode(`${header}.${body}`),
  );
  return `${header}.${body}.${b64url(new Uint8Array(signature))}`;
}

const token = await accessToken();

/* ------------------------------ stub backend ------------------------------ */

let stubClosed = false;
const server = createServer((request, response) => {
  const url = new URL(request.url, STUB);
  if (url.pathname === "/certs") {
    response.writeHead(200, { "content-type": "application/json" });
    response.end(JSON.stringify(jwks));
    return;
  }
  if (url.pathname.startsWith("/api/v2/chem/")) {
    request.resume();
    request.on("end", () => {
      response.writeHead(200, { "content-type": "application/json" });
      response.end(JSON.stringify({ ok: true, value: { stub: url.pathname } }));
    });
    return;
  }
  response.writeHead(404, { "content-type": "application/json" });
  response.end(JSON.stringify({ ok: false, error: { code: "not_found", message: "stub", current_version: null, claim_expires_at: null, conflict_event_ids: [] } }));
});
await new Promise((resolve) => server.listen(8798, "127.0.0.1", resolve));

/* ------------------------------- fixture ---------------------------------- */

const paper = JSON.parse(readFileSync(new URL("synthetic-main-si.paper.json", FIXTURES), "utf8"));
const reactionFile = JSON.parse(readFileSync(new URL("synthetic-main-si.reactions.json", FIXTURES), "utf8"));
const encoder = new TextEncoder();
const media = [];
const digestByMediaId = new Map();
const register = (mediaId, contentType) => {
  if (mediaId === null || digestByMediaId.has(mediaId)) return;
  const bytes = encoder.encode(`content:${mediaId}`);
  const sha256 = sha256Hex(bytes);
  digestByMediaId.set(mediaId, sha256);
  media.push({ media_id: mediaId, sha256, bytes, contentType });
};
for (const source of paper.sources) register(source.media_id, "application/pdf");
for (const reaction of reactionFile.reactions) for (const crop of reaction.source_crops) register(crop.media_id, "image/png");
for (const source of paper.sources) if (source.media_id !== null) source.sha256 = digestByMediaId.get(source.media_id);
for (const reaction of reactionFile.reactions) {
  for (const crop of reaction.source_crops) crop.sha256 = digestByMediaId.get(crop.media_id);
}
const pages = [];
const wantedPages = new Map();
const addPage = (sourceId, page) => {
  if (typeof sourceId === "string" && Number.isInteger(page) && page >= 1) wantedPages.set(`${sourceId}\u0000${page}`, { source_id: sourceId, page });
};
for (const reaction of reactionFile.reactions) {
  for (const crop of reaction.source_crops) addPage(crop.source_id, crop.page);
  for (const evidence of reaction.evidence) if (evidence.anchor?.kind === "page") addPage(evidence.source_id, evidence.anchor.page);
}
const sourceIds = new Set(paper.sources.map((source) => source.source_id));
for (const wanted of [...wantedPages.values()].filter((entry) => sourceIds.has(entry.source_id))) {
  const bytes = Uint8Array.from(Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=", "base64"));
  pages.push({ media_id: `page__${wanted.source_id}__${wanted.page}`, ...wanted, sha256: sha256Hex(bytes), bytes, contentType: "image/png" });
}
const snapshotSha256 = sha256Hex(canonicalJson(paper));
const project = {
  schema_version: "2.0.0",
  project_id: paper.project_id,
  title: "Workerd smoke publication",
  description: "Servers/smoke fixture",
  created_at: "2026-12-01T00:00:00Z",
};
const publicationId = "pub_workerd_smoke";
const commitBody = {
  publication_id: publicationId,
  project,
  papers: [
    {
      paper,
      reactions: reactionFile.reactions,
      seq: 4,
      paper_snapshot_sha256: snapshotSha256,
      media_ids: media.map((entry) => entry.media_id),
    },
  ],
};

async function api(path, init = {}, authed = true) {
  const headers = new Headers(init.headers ?? {});
  if (authed) headers.set("Cf-Access-Jwt-Assertion", token);
  const response = await fetch(`${WORKER}${path}`, { ...init, headers });
  const text = await response.text();
  let body = null;
  try {
    body = text === "" ? null : JSON.parse(text);
  } catch {
    body = text;
  }
  return { status: response.status, type: response.headers.get("content-type") ?? "", body };
}

/* --------------------------------- probes --------------------------------- */

const session = await api("/api/v2/session");
check("session is cloud with workspace_write=false", session.status === 200 && session.body?.value?.mode === "cloud" && session.body?.value?.capabilities?.workspace_write === false, JSON.stringify(session.body));

const root = await api("/", {}, false);
check("SPA root is HTML", root.status === 200 && root.type.includes("text/html"), `${root.status} ${root.type}`);

const unknown = await api("/api/v2/definitely-not-a-route");
check("unknown API route is JSON 404", unknown.status === 404 && unknown.type.includes("application/json"), `${unknown.status} ${unknown.type}`);

for (const entry of media) {
  const upload = await api(`/api/v2/publications/${publicationId}/assets/${entry.sha256}`, {
    method: "POST",
    headers: { "content-type": entry.contentType },
    body: entry.bytes,
  });
  check(`asset ${entry.media_id} uploaded`, upload.status === 200, `${upload.status} ${JSON.stringify(upload.body)}`);
}

for (const page of pages) {
  const upload = await api(`/api/v2/publications/${publicationId}/assets/${page.sha256}?media_id=${encodeURIComponent(page.media_id)}`, {
    method: "POST",
    headers: { "content-type": page.contentType },
    body: page.bytes,
  });
  check(`context page ${page.media_id} uploaded with mapping`, upload.status === 200, `${upload.status} ${JSON.stringify(upload.body)}`);
}

const badUpload = await api(`/api/v2/publications/${publicationId}/assets/${"0".repeat(64)}`, {
  method: "POST",
  headers: { "content-type": "text/plain" },
  body: "not the digest",
});
check("mismatched asset digest rejected", badUpload.status === 400 && badUpload.body?.error?.code === "invalid_payload", `${badUpload.status} ${JSON.stringify(badUpload.body)}`);

const commit = await api(`/api/v2/publications/${publicationId}/commit`, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify(commitBody),
});
check("publication commit accepted", commit.status === 200 && commit.body?.value?.publication_id === publicationId, `${commit.status} ${JSON.stringify(commit.body)}`);

const projects = await api("/api/v2/projects");
const listed = projects.body?.value?.items ?? [];
check("committed project is listed with DO counts", listed.length === 1 && listed[0]?.project_id === paper.project_id, JSON.stringify(projects.body));

const paperPath = `/api/v2/projects/${paper.project_id}/papers/${paper.paper_id}`;
const claim = await api(`${paperPath}/claim`, { method: "POST" });
const claimBody = claim.body?.value;
check("claim acquired in the Durable Object", claim.status === 200 && typeof claimBody?.claim_id === "string", `${claim.status} ${JSON.stringify(claim.body)}`);

const reactionId = reactionFile.reactions[0].reaction_id;
const checkPayload = { result: "not_reported", evidence_ids: [], reason: "workerd smoke" };
const reviewBody = {
  project_id: paper.project_id,
  paper_id: paper.paper_id,
  reaction_id: reactionId,
  client_op_id: "op_workerd_1",
  claim_id: claimBody?.claim_id,
  expected_version: 1,
  operation: {
    kind: "verify",
    checks: { structures: { ...checkPayload }, conditions: { ...checkPayload }, outcomes: { ...checkPayload }, provenance: { ...checkPayload } },
  },
};
const reviewPath = `${paperPath}/reactions/${encodeURIComponent(reactionId)}/review`;
const review = await api(reviewPath, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(reviewBody) });
check("review committed at seq 1", review.status === 200 && review.body?.value?.seq === 1, `${review.status} ${JSON.stringify(review.body)}`);

const retry = await api(reviewPath, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(reviewBody) });
check("same client_op_id replays the same event", retry.body?.value?.event?.event_id === review.body?.value?.event?.event_id && retry.body?.value?.seq === 1, JSON.stringify(retry.body));

const papers = await api(`/api/v2/projects/${paper.project_id}/papers`);
const counts = papers.body?.value?.items?.[0]?.counts;
check("paper counts aggregate the DO projection", counts?.papers === 1 && counts?.verified === 1, JSON.stringify(counts));

const collaboration = await api(`/api/v2/projects/${paper.project_id}/collaboration`);
check("collaboration aggregates the real DO claim, counts and reviewer", collaboration.status === 200 && collaboration.body?.value?.papers?.[0]?.state === "held_by_me" && collaboration.body?.value?.project?.reviewers === 1 && collaboration.body?.value?.project?.verified === 1, JSON.stringify(collaboration.body));

const patch = await api(`${paperPath}/reactions/${encodeURIComponent(reactionId)}/patch`);
check("reaction-scoped route exports the paper patch", patch.status === 200 && patch.body?.value?.events?.length === 1 && patch.body?.value?.paper_snapshot_sha256 === snapshotSha256, `${patch.status} ${JSON.stringify(patch.body?.value?.patch_id)}`);
const paperPatch = await api(`${paperPath}/patch`);
check("paper-level patch route exports the same DO events", paperPatch.status === 200 && paperPatch.body?.value?.patch_id === patch.body?.value?.patch_id && paperPatch.body?.value?.events?.length === 1, `${paperPatch.status} ${JSON.stringify(paperPatch.body)}`);

const firstMedia = media[0];
const stored = await fetch(`${WORKER}${paperPath}/media/${firstMedia.media_id}`, { headers: { "Cf-Access-Jwt-Assertion": token } });
const storedBytes = new Uint8Array(await stored.arrayBuffer());
check("published media served byte-identically from R2", stored.status === 200 && Buffer.compare(Buffer.from(storedBytes), Buffer.from(firstMedia.bytes)) === 0 && (stored.headers.get("content-type") ?? "").includes(firstMedia.contentType), `${stored.status} ${stored.headers.get("content-type")}`);

const firstPage = pages[0];
const contextPage = await fetch(`${WORKER}${paperPath}/sources/${firstPage.source_id}/pages/${firstPage.page}`, { headers: { "Cf-Access-Jwt-Assertion": token } });
const contextBytes = new Uint8Array(await contextPage.arrayBuffer());
check("committed context page read by source/page from R2", contextPage.status === 200 && Buffer.compare(Buffer.from(contextBytes), Buffer.from(firstPage.bytes)) === 0 && contextPage.headers.get("content-type") === "image/png", `${contextPage.status} ${contextPage.headers.get("content-type")} actual=${contextBytes.length}/${sha256Hex(contextBytes)} expected=${firstPage.bytes.length}/${firstPage.sha256}`);

const chem = await api("/api/v2/chem/render", { method: "POST", headers: { "content-type": "application/json" }, body: "{}" });
check("chemistry proxy forwards to the tunnel backend", chem.status === 200 && chem.body?.value?.stub === "/api/v2/chem/render", `${chem.status} ${JSON.stringify(chem.body)}`);

const replayCommit = await api(`/api/v2/publications/${publicationId}/commit`, {
  method: "POST",
  headers: { "content-type": "application/json" },
  body: JSON.stringify(commitBody),
});
check("identical commit replays the original committed_at", replayCommit.status === 200 && replayCommit.body?.value?.committed_at === commit.body?.value?.committed_at, `${replayCommit.status} ${JSON.stringify(replayCommit.body)}`);

server.close();
await new Promise((resolve) => setTimeout(resolve, 100));
const chemDown = await api("/api/v2/chem/ocsr", { method: "POST", headers: { "content-type": "multipart/form-data; boundary=x" }, body: "--x--" });
check("chemistry proxy down is a JSON 502 provider_unavailable", chemDown.status === 502 && chemDown.body?.error?.code === "provider_unavailable" && chemDown.type.includes("application/json"), `${chemDown.status} ${JSON.stringify(chemDown.body)}`);

console.log(`\n${passed} checks passed, ${failures.length} failed`);
if (failures.length > 0) {
  console.log(`failed: ${failures.join(", ")}`);
  process.exitCode = 1;
}
