/**
 * Real ChemEx v0.2.0 closure run — no HTTP stubs on the product path.
 *
 * What runs for real:
 *   - the local FastAPI service (`chemex_local serve`) on a fresh workspace,
 *     serving the production `apps/web/dist` and the real RDKit `/chem/*`;
 *   - the real Worker + SQLite Durable Object + R2 under `wrangler dev --local`,
 *     with its chemistry proxy pointed at the local service (not a stub);
 *   - real Chromium (Playwright) driving the production bundle in two
 *     reviewer contexts plus one local context;
 *   - the real publish CLI (`scripts/chemex-release/publish.py --endpoint`),
 *     the real HTTP and CLI patch-import paths, and the real exports.
 *
 * The only non-production piece is the JWKS/Access JWT issuer on 127.0.0.1:8798:
 * a Cloudflare team is not available offline, so Access-shaped RS256 tokens are
 * signed locally and the Worker verifies them through its real JWKS path.
 *
 * Usage (node on PATH, from the repository root):
 *   node scripts/chemex-e2e/real_closure.mjs
 */
import { spawn } from "node:child_process";
import { createHash, webcrypto as crypto } from "node:crypto";
import { existsSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createRequire } from "node:module";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const REPO = resolve(fileURLToPath(new URL("../..", import.meta.url)));
const requireWeb = createRequire(join(REPO, "apps", "web", "package.json"));
const requireCloud = createRequire(join(REPO, "apps", "cloud", "package.json"));
const { chromium, expect } = requireWeb("@playwright/test");
const PYTHON = process.env.CHEMEX_PYTHON
  ?? "C:\\Users\\彭扬超\\.dsh\\dsh-runtimes\\dsh-primary-runtime\\dependencies\\python\\python.exe";
const NODE = process.execPath;
const PY_HELPER = join(REPO, "scripts", "chemex-e2e", "closure_local.py");
const RELEASE_CLI = join(REPO, "scripts", "chemex-release", "publish.py");
const WRANGLER = join(REPO, "apps", "cloud", "node_modules", "wrangler", "bin", "wrangler.js");

const LOCAL = "http://127.0.0.1:8766";
const WORKER = "http://127.0.0.1:8799";
const JWKS = "http://127.0.0.1:8798";
const TEAM_DOMAIN = "chemex.cloudflareaccess.com";
const AUDIENCE = "chemex-review";
// The synthetic main/SI fixture (apps/local/tests/w3_roundtrip/fixtures.py) carries
// this project id inside its paper record; the Worker refuses a paper whose
// record disagrees with the publication project, so the closure reuses it.
const PROJECT = "proj_w3c_media";
const RUN_DIR = join(REPO, ".chemex-closure-run");
const WORKSPACE = join(RUN_DIR, "ws");
const EVIDENCE_DIR = join(REPO, "docs", "chemex-v2", "evidence");

const sha256 = (bytes) => createHash("sha256").update(bytes).digest("hex");
const sleep = (ms) => new Promise((done) => setTimeout(done, ms));
const step = (name, detail = "") => console.log(`[closure] ${name}${detail ? ` — ${detail}` : ""}`);

if (!existsSync(join(REPO, "apps", "web", "dist", "index.html"))) {
  throw new Error("apps/web/dist is missing; run `pnpm -C apps/web run build` first");
}
rmSync(RUN_DIR, { recursive: true, force: true });
mkdirSync(WORKSPACE, { recursive: true });

/* ------------------------------ Access JWT issuer ------------------------------ */
const pair = await crypto.subtle.generateKey(
  { name: "RSASSA-PKCS1-v1_5", modulusLength: 2048, publicExponent: new Uint8Array([1, 0, 1]), hash: "SHA-256" },
  true,
  ["sign", "verify"],
);
const publicJwk = await crypto.subtle.exportKey("jwk", pair.publicKey);
const jwks = { keys: [{ ...publicJwk, kid: "closure-key", alg: "RS256", use: "sig" }] };
const b64url = (input) => Buffer.from(typeof input === "string" ? new TextEncoder().encode(input) : input).toString("base64url");
async function tokenFor(sub, groups) {
  const now = Math.floor(Date.now() / 1000);
  const header = b64url(JSON.stringify({ alg: "RS256", typ: "JWT", kid: "closure-key" }));
  const body = b64url(JSON.stringify({
    sub, email: `${sub}@example.org`, aud: [AUDIENCE], iss: `https://${TEAM_DOMAIN}`,
    iat: now - 10, exp: now + 7200, groups,
  }));
  const signature = await crypto.subtle.sign("RSASSA-PKCS1-v1_5", pair.privateKey, new TextEncoder().encode(`${header}.${body}`));
  return `${header}.${body}.${b64url(new Uint8Array(signature))}`;
}
const TOKENS = {
  publisher: await tokenFor("closure_publisher", ["chemex-publishers"]),
  reviewer_a: await tokenFor("closure_reviewer_a", ["chemex-reviewers"]),
  reviewer_b: await tokenFor("closure_reviewer_b", ["chemex-reviewers"]),
};
const jwksServer = createServer((request, response) => {
  if (new URL(request.url, JWKS).pathname === "/certs") {
    response.writeHead(200, { "content-type": "application/json" });
    response.end(JSON.stringify(jwks));
    return;
  }
  response.writeHead(404, { "content-type": "application/json" });
  response.end(JSON.stringify({ ok: false, error: { code: "not_found", message: "closure JWKS only" } }));
});
await new Promise((done) => jwksServer.listen(8798, "127.0.0.1", done));

/* --------------------------------- processes --------------------------------- */
const children = [];
function start(name, command, args, options = {}) {
  const log = join(RUN_DIR, `${name}.log`);
  const child = spawn(command, args, {
    cwd: options.cwd ?? REPO,
    env: { ...process.env, WRANGLER_SEND_METRICS: "false", CHEMEX_NODE: NODE, PYTHONIOENCODING: "utf-8", ...(options.env ?? {}) },
    stdio: ["ignore", "pipe", "pipe"],
  });
  let buffer = "";
  child.stdout.on("data", (chunk) => { buffer += chunk; writeFileSync(log, buffer); });
  child.stderr.on("data", (chunk) => { buffer += chunk; writeFileSync(log, buffer); });
  children.push({ name, child });
  step(`started ${name} (pid ${child.pid})`);
  return child;
}
async function runPython(label, args) {
  const completed = await new Promise((done) => {
    const child = spawn(PYTHON, args, { cwd: REPO, env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONUTF8: "1" }, stdio: ["ignore", "pipe", "pipe"] });
    let out = "";
    let err = "";
    child.stdout.on("data", (chunk) => { out += chunk; });
    child.stderr.on("data", (chunk) => { err += chunk; });
    child.on("exit", (code) => done({ code, out, err }));
  });
  writeFileSync(join(RUN_DIR, `${label}.log`), completed.out + "\n--- stderr ---\n" + completed.err);
  return completed;
}
async function waitHttp(url, child, attempts = 240) {
  for (let index = 0; index < attempts; index += 1) {
    if (child && child.exitCode !== null) throw new Error(`${url}: process exited early (${child.exitCode})`);
    try {
      const response = await fetch(url);
      if (response.ok) { await response.arrayBuffer(); return; }
    } catch { /* not up yet */ }
    await sleep(250);
  }
  throw new Error(`${url} did not become ready`);
}

const evidence = { started_at: new Date().toISOString(), project_id: PROJECT, steps: [], checks: [] };
function check(name, condition, detail) {
  evidence.checks.push({ name, ok: Boolean(condition), ...(detail === undefined ? {} : { detail }) });
  if (!condition) throw new Error(`closure check failed: ${name}${detail ? ` — ${JSON.stringify(detail)}` : ""}`);
  step(`ok ${evidence.checks.length} - ${name}`);
}
const authed = (token) => ({ headers: { "Cf-Access-Jwt-Assertion": token, accept: "application/json" } });
async function apiJson(url, init) {
  const response = await fetch(url, init);
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = text; }
  return { status: response.status, type: response.headers.get("content-type") ?? "", body };
}

let browser = null;
let exitCode = 1;
try {
  /* 1. local workspace: synthetic main/SI paper + the public p05 baseline */
  const ingest = await runPython("01-ingest", [PY_HELPER, "ingest", "--workspace", WORKSPACE, "--project", PROJECT]);
  check("local workspace ingested", ingest.code === 0, ingest.err.slice(-400));
  const ingestResult = JSON.parse(ingest.out);
  const SYN_PAPER = ingestResult.synthetic_paper;
  const P05_PAPER = ingestResult.p05.paper_id;
  const SYN_S01 = `rx.${PROJECT}.${SYN_PAPER}.SYN%2Drun%2D01.exp_s01`;
  const SYN_S02 = `rx.${PROJECT}.${SYN_PAPER}.SYN%2Drun%2D01.exp_s02`;
  const P05_EXP10 = `rx.${PROJECT}.${P05_PAPER}.B02%2Dp05%2Dr1.exp_10`;
  evidence.paper_ids = { synthetic: SYN_PAPER, p05: P05_PAPER };

  /* 2. the real local service (production dist + RDKit chemistry) */
  const local = start("local-service", PYTHON, ["-m", "chemex_local", "serve", "--workspace", WORKSPACE, "--host", "127.0.0.1", "--port", "8766", "--log-level", "warning"]);
  await waitHttp(`${LOCAL}/api/v2/health`, local);
  const localSession = await apiJson(`${LOCAL}/api/v2/session`);
  check("local service session is local mode", localSession.body?.value?.mode === "local", localSession.body);
  const localIndex = await (await fetch(`${LOCAL}/`)).text();
  check("local service serves the production SPA", localIndex.includes('<div id="root">') && localIndex.includes("/assets/index-"));

  /* 3. the real Worker (Durable Object + R2) with the chemistry proxy → local service */
  const persist = join(tmpdir(), `chemex-closure-${Date.now()}`);
  mkdirSync(persist, { recursive: true });
  const worker = start("workerd", NODE, [
    WRANGLER, "dev", "--local", "--ip", "127.0.0.1", "--port", "8799", "--persist-to", persist,
    "--var", `ACCESS_JWKS_URL:${JWKS}/certs`, "--var", `CHEM_SERVICE_URL:${LOCAL}`,
  ], { cwd: join(REPO, "apps", "cloud") });  await waitHttp(`${WORKER}/`, worker);
  const cloudSession = await apiJson(`${WORKER}/api/v2/session`, authed(TOKENS.reviewer_a));
  check("worker session is cloud mode with workspace_write=false", cloudSession.body?.value?.mode === "cloud" && cloudSession.body?.value?.capabilities?.workspace_write === false);
  const anonymous = await apiJson(`${WORKER}/api/v2/projects`);
  check("worker refuses an anonymous API call with JSON 401", anonymous.status === 401 && anonymous.type.includes("application/json"));
  const chemProbe = await apiJson(`${WORKER}/api/v2/chem/parse`, {
    method: "POST", headers: { "Cf-Access-Jwt-Assertion": TOKENS.reviewer_a },
    body: (() => { const form = new FormData(); form.set("format", "smiles"); form.set("content", new Blob(["CCO"], { type: "text/plain" })); return form; })(),
  });
  check("worker chemistry proxy reaches the real RDKit service", chemProbe.body?.value?.structure?.canonical_smiles === "CCO", chemProbe.body);

  /* 4. publish through the real CLI against the real Worker */
  const publish = await runPython("02-publish", [RELEASE_CLI, "publish", "--workspace", WORKSPACE, "--project", PROJECT,
    "--endpoint", `${WORKER}/api/v2`, "--token", TOKENS.publisher, "--out", join(RUN_DIR, "publish-result.json")]);
  check("publish CLI exited 0 against the real Worker", publish.code === 0, publish.err.slice(-600) || publish.out.slice(-600));
  const publishResult = JSON.parse(publish.out);
  evidence.publication = {
    publication_id: publishResult.publication_id, commit_sha256: publishResult.commit_sha256,
    snapshot_sha256: publishResult.snapshot_sha256, asset_count: publishResult.asset_count, warnings: publishResult.warnings,
  };
  check("publication committed with uploaded assets", publishResult.committed === true && publishResult.asset_count >= 3, publishResult);

  const paperBase = `${WORKER}/api/v2/projects/${PROJECT}/papers`;
  const listed = await apiJson(`${WORKER}/api/v2/projects`, authed(TOKENS.reviewer_a));
  check("both papers are listed with baseline counts", listed.body?.value?.items?.[0]?.counts?.papers === 2, listed.body?.value?.items?.[0]?.counts);
  const contextPage = await fetch(`${paperBase}/${SYN_PAPER}/sources/src_main/pages/3`, authed(TOKENS.reviewer_a));
  const contextBytes = new Uint8Array(await contextPage.arrayBuffer());
  const localPage = await fetch(`${LOCAL}/api/v2/projects/${PROJECT}/papers/${SYN_PAPER}/sources/src_main/pages/3`);
  check("context page is served from R2 by source/page", contextPage.status === 200 && (contextPage.headers.get("content-type") ?? "").includes("image/png") && contextBytes.length > 500);
  check("published context page bytes equal the local render", sha256(contextBytes) === sha256(new Uint8Array(await localPage.arrayBuffer())), { sha256: sha256(contextBytes) });
  evidence.context_page = { sha256: sha256(contextBytes), bytes: contextBytes.length };

  /* 5. two reviewers in real Chromium against the production bundle */
  browser = await chromium.launch();
  const contextA = await browser.newContext({ viewport: { width: 1100, height: 1000 } });
  const contextB = await browser.newContext({ viewport: { width: 900, height: 1000 } });
  const contextLocal = await browser.newContext({ viewport: { width: 800, height: 1000 } });
  for (const [context, token] of [[contextA, TOKENS.reviewer_a], [contextB, TOKENS.reviewer_b]]) {
    await context.addCookies([{ name: "CF_Authorization", value: token, url: WORKER }]);
    await context.setExtraHTTPHeaders({ "Cf-Access-Jwt-Assertion": token });
  }
  const pageA = await contextA.newPage();
  const pageB = await contextB.newPage();
  const pageL = await contextLocal.newPage();
  const pageErrors = [];
  const pageTag = new Map([[pageA, "A"], [pageB, "B"], [pageL, "L"]]);
  for (const page of [pageA, pageB, pageL]) page.on("pageerror", (error) => pageErrors.push(`${pageTag.get(page)}: ${String(error)}\n${String(error?.stack ?? "").split("\n").slice(0, 6).join("\n")}`));
  // Keep every /review answer so a refused write says why in the evidence file.
  evidence.review_responses = [];
  for (const page of [pageA, pageB, pageL]) {
    page.on("response", async (response) => {
      if (!/\/review$/.test(response.url())) return;
      evidence.review_responses.push({ status: response.status(), body: (await response.text()).slice(0, 2000) });
    });
  }

  const deckHash = (paperId, reactionId) => `#/p/${PROJECT}/paper/${paperId}/r/${encodeURIComponent(reactionId)}`;
  async function resolveChecks(page, evidenceId) {
    for (const key of ["structures", "conditions", "outcomes", "provenance"]) {
      await page.getByTestId(`check-result-${key}`).selectOption("matched");
      await page.getByTestId(`check-evidence-${key}`).selectOption([evidenceId]);
    }
    await page.evaluate(() => document.activeElement?.blur?.());
  }
  // Wait for the paste to land and fail with the real editor state if it does not.
  async function bannerShows(page) {
    const banner = page.getByTestId("editor-banner");
    const error = page.getByTestId("editor-paste-error");
    await expect.poll(async () => (await banner.count()) > 0 && /paste/.test((await banner.textContent()) ?? "")
      || (await error.count()) > 0, { timeout: 30_000 }).toBeTruthy();
    if ((await error.count()) > 0) {
      throw new Error(`paste failed in the editor: ${await error.textContent()} (dialog open: ${await page.getByTestId("structure-editor").count()})`);
    }
  }
  async function pasteSmiles(page, smiles) {
    const delivered = await page.evaluate((text) => {
      const host = document.querySelector('[data-testid="editor-host"]');
      if (!host) return { host: false };
      const data = new DataTransfer();
      data.setData("text/plain", text);
      const event = new ClipboardEvent("paste", { bubbles: true, cancelable: true });
      // Chromium does not reliably honour ClipboardEventInit.clipboardData.
      Object.defineProperty(event, "clipboardData", { value: data });
      host.dispatchEvent(event);
      return { host: true, defaultPrevented: event.defaultPrevented };
    }, smiles);
    if (!delivered.host) throw new Error("editor-host is not in the DOM when pasting");
  }

  // Reviewer A: claim, edit a structure (real Indigo paste → cloud chemistry proxy
  // → RDKit), save, then resolve the four checks and verify. The edit comes first
  // because a substantive edit resets a prior verification (by design).
  await pageA.goto(`${WORKER}/${deckHash(SYN_PAPER, SYN_S01)}`);
  await expect(pageA.getByTestId("audit-deck")).toBeVisible();
  await expect(pageA.getByTestId("chemex-root")).toHaveAttribute("data-chemex-mode", "cloud");
  await expect(pageA.getByTestId("collab-lease")).toHaveAttribute("data-lease-status", "held", { timeout: 20_000 });
  check("reviewer A holds the synthetic paper lease in the real Durable Object", true);
  // This fixture's seed already carries four `matched` checks with evidence, so a
  // bare 'd' is a legitimate verify here; the unchecked-baseline refusal is
  // asserted on p05 (reviewer B) below.
  await pageA.getByTestId("field-structure-edit").click();
  await expect(pageA.getByTestId("editor-ketcher-status")).toHaveText("ready", { timeout: 120_000 });
  await pasteSmiles(pageA, "CCO");
  await bannerShows(pageA);
  await pageA.getByTestId("editor-save").click();
  await expect(pageA.getByTestId("editor-slot")).toHaveCount(0, { timeout: 30_000 });
  await expect(pageA.getByTestId("deck-version")).toHaveText("v2", { timeout: 15_000 });
  check("reviewer A's structure edit is ACKed at v2 via the cloud chemistry proxy", true);
  await resolveChecks(pageA, "ev_syn_s01");
  await pageA.getByTestId("deck-verify").click();
  // The deck advances only after the ACK: the next card (s02, v1) is on screen.
  await expect(pageA.getByTestId("deck-reaction-id")).toHaveText(SYN_S02, { timeout: 15_000 });
  check("reviewer A's explicit checks verify through claim/CAS and the deck advances on the ACK", true);
  await pageA.goto(`${WORKER}/${deckHash(SYN_PAPER, SYN_S01)}`);
  await expect(pageA.getByTestId("collab-lease")).toHaveAttribute("data-lease-status", "held", { timeout: 20_000 });
  await expect(pageA.getByTestId("deck-version")).toHaveText("v3", { timeout: 20_000 });
  const edited = await apiJson(`${paperBase}/${SYN_PAPER}/reactions/${encodeURIComponent(SYN_S01)}`, authed(TOKENS.reviewer_a));
  const editedSmiles = edited.body?.value?.reaction?.products?.[0]?.structure?.value?.canonical_smiles;
  check("the edited structure survives a hard reload on the Worker", editedSmiles === "CCO", { smiles: editedSmiles });
  const contextResponses = [];
  pageA.on("response", (response) => { if (/\/sources\/[^/]+\/pages\/\d+/.test(response.url())) contextResponses.push(response); });
  await pageA.getByTestId("context-toggle").click();
  await expect.poll(() => contextResponses.length, { timeout: 20_000 }).toBeGreaterThan(0);
  const contextResponse = contextResponses.at(-1);
  const contextDetail = { url: contextResponse.url(), status: contextResponse.status(), type: await contextResponse.headerValue("content-type") };
  check("the deck's context-page panel loads the published page in the browser", contextDetail.status === 200 && (contextDetail.type ?? "").includes("image/png"), contextDetail);

  // Reviewer B: a different paper in parallel, then the same paper read-only.
  await pageB.goto(`${WORKER}/${deckHash(P05_PAPER, P05_EXP10)}`);
  await expect(pageB.getByTestId("collab-lease")).toHaveAttribute("data-lease-status", "held", { timeout: 20_000 });
  await expect(pageA.getByTestId("collab-lease")).toHaveAttribute("data-lease-status", "held");
  check("two reviewers hold different papers at the same time", true);
  await pageB.keyboard.press("d");
  await expect(pageB.getByTestId("deck-error")).toContainText("Choose a result", { timeout: 15_000 });
  check("bare 'd' on an unchecked p05 baseline is refused and the card stays at v1", await pageB.getByTestId("deck-version").textContent() === "v1");
  await resolveChecks(pageB, "ev_row13");
  await pageB.keyboard.press("d");
  const verifiedP05 = await expect.poll(async () => (await apiJson(`${paperBase}/${P05_PAPER}/reactions/${encodeURIComponent(P05_EXP10)}`, authed(TOKENS.reviewer_b))).body?.value?.reaction?.version, { timeout: 15_000 }).toBe(2);
  check("reviewer B verifies a p05 entry at v2 in parallel (read back from the Durable Object)", true);
  await pageB.goto(`${WORKER}/${deckHash(SYN_PAPER, SYN_S01)}`);
  await expect(pageB.getByTestId("collab-lease")).toHaveAttribute("data-lease-status", "other", { timeout: 20_000 });
  await expect(pageB.getByTestId("deck-verify")).toBeDisabled();
  check("reviewer B is read-only on the paper reviewer A holds (423 lease)", true);

  const collab = await apiJson(`${WORKER}/api/v2/projects/${PROJECT}/collaboration`, authed(TOKENS.reviewer_b));
  const collabPapers = collab.body?.value?.papers ?? [];
  check("collaboration aggregate reports real leases and reviewers", collab.status === 200
    && collabPapers.find((paper) => paper.paper_id === SYN_PAPER)?.state === "held_by_other"
    // B left p05 for the synthetic paper: its lease was released on leave.
    && collabPapers.find((paper) => paper.paper_id === P05_PAPER)?.state === "free"
    && collab.body.value.project.reviewers === 2, collab.body?.value);

  // Local mode through the same production bundle served by the local service.
  await pageL.goto(`${LOCAL}/${deckHash(SYN_PAPER, SYN_S02)}`);
  await expect(pageL.getByTestId("audit-deck")).toBeVisible();
  await expect(pageL.getByTestId("chemex-root")).toHaveAttribute("data-chemex-mode", "local");
  await pageL.getByTestId("field-structure-edit").click();
  await expect(pageL.getByTestId("editor-ketcher-status")).toHaveText("ready", { timeout: 120_000 });
  await pasteSmiles(pageL, "CCO");
  await bannerShows(pageL);
  await pageL.getByTestId("editor-save").click();
  await expect(pageL.getByTestId("deck-version")).toHaveText("v2", { timeout: 15_000 });
  await pageL.reload();
  await expect(pageL.getByTestId("deck-version")).toHaveText("v2", { timeout: 20_000 });
  check("the local production page edits a structure, gets the ACK and keeps it after reload", true);
  check("no uncaught browser errors in the three contexts", pageErrors.length === 0, pageErrors);

  /* 6. paper-level patches from the Worker, then back into the local workspace */
  const patchSyn = await apiJson(`${paperBase}/${SYN_PAPER}/patch`, authed(TOKENS.reviewer_a));
  const patchP05 = await apiJson(`${paperBase}/${P05_PAPER}/patch`, authed(TOKENS.reviewer_b));
  check("paper-level patch routes export the Durable Object events", patchSyn.status === 200 && patchP05.status === 200
    && patchSyn.body.value.events.length === 2 && patchP05.body.value.events.length === 1, { syn: patchSyn.body, p05: patchP05.body });
  writeFileSync(join(RUN_DIR, "synthetic.patch.json"), JSON.stringify(patchSyn.body.value, null, 2));
  writeFileSync(join(RUN_DIR, "p05.patch.json"), JSON.stringify(patchP05.body.value, null, 2));
  evidence.patches = {
    synthetic: { patch_id: patchSyn.body.value.patch_id, paper_snapshot_sha256: patchSyn.body.value.paper_snapshot_sha256, sha256: sha256(readFileSync(join(RUN_DIR, "synthetic.patch.json"))),
      events: patchSyn.body.value.events.map((event) => ({ event_id: event.event_id, kind: event.operation.kind, next_version: event.next_version, actor: event.actor.actor_id })) },
    p05: { patch_id: patchP05.body.value.patch_id, paper_snapshot_sha256: patchP05.body.value.paper_snapshot_sha256, sha256: sha256(readFileSync(join(RUN_DIR, "p05.patch.json"))),
      events: patchP05.body.value.events.map((event) => ({ event_id: event.event_id, kind: event.operation.kind, next_version: event.next_version, actor: event.actor.actor_id })) },
  };
  const localImport = `${LOCAL}/api/v2/projects/${PROJECT}/papers`;
  const snapshot = async () => JSON.parse((await runPython("snapshot", [PY_HELPER, "snapshot", "--workspace", WORKSPACE, "--project", PROJECT])).out);
  const journalOf = (snap, paperId) => snap.papers.find((paper) => paper.paper_id === paperId).journal_sha256;

  const before = await snapshot();
  const preview = await apiJson(`${localImport}/${SYN_PAPER}/patch/import?dry_run=true`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(patchSyn.body.value) });
  const afterPreview = await snapshot();
  check("HTTP dry-run previews both events and writes nothing", preview.status === 200 && preview.body.value.would_commit.length === 2 && preview.body.value.conflicts.length === 0
    && journalOf(before, SYN_PAPER) === journalOf(afterPreview, SYN_PAPER), preview.body?.value ?? preview.body);

  const tampered = JSON.parse(JSON.stringify(patchSyn.body.value));
  tampered.events[1].before.version = 99;
  const conflict = await apiJson(`${localImport}/${SYN_PAPER}/patch/import`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(tampered) });
  const afterConflict = await snapshot();
  check("a tampered `before` is rejected with 409 and leaves the journal byte-identical", conflict.status === 409 && conflict.body.error.code === "patch_conflict"
    && journalOf(afterPreview, SYN_PAPER) === journalOf(afterConflict, SYN_PAPER), conflict.body?.error?.code);
  writeFileSync(join(RUN_DIR, "synthetic.tampered.patch.json"), JSON.stringify(tampered, null, 2));
  const cliConflict = await runPython("03-cli-conflict", ["-m", "chemex_local", "apply-patch", "--workspace", WORKSPACE, "--patch", join(RUN_DIR, "synthetic.tampered.patch.json")]);
  check("the CLI rejects the same tampered patch with exit 1 and no journal change", cliConflict.code === 1 && journalOf(afterConflict, SYN_PAPER) === journalOf(await snapshot(), SYN_PAPER), cliConflict.out.slice(0, 300));

  const applied = await apiJson(`${localImport}/${SYN_PAPER}/patch/import`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(patchSyn.body.value) });
  const afterApply = await snapshot();
  check("HTTP import commits both cloud events as one paper-level journal line", applied.status === 200 && applied.body.value.committed_count === 2
    && afterApply.papers.find((paper) => paper.paper_id === SYN_PAPER).apply_patch_lines === 1, applied.body?.value);
  const replay = await apiJson(`${localImport}/${SYN_PAPER}/patch/import`, { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify(patchSyn.body.value) });
  check("replaying the same patch over HTTP adds nothing", replay.body.value.committed_count === 0 && replay.body.value.duplicate_count === 2
    && journalOf(afterApply, SYN_PAPER) === journalOf(await snapshot(), SYN_PAPER), replay.body?.value);

  const cliApply = await runPython("04-cli-apply", ["-m", "chemex_local", "apply-patch", "--workspace", WORKSPACE, "--patch", join(RUN_DIR, "p05.patch.json")]);
  const afterCli = await snapshot();
  check("CLI apply-patch commits the p05 cloud event", cliApply.code === 0 && JSON.parse(cliApply.out).value.committed_count === 1
    && afterCli.papers.find((paper) => paper.paper_id === P05_PAPER).apply_patch_lines === 1, cliApply.out.slice(0, 300));
  const cliReplay = await runPython("05-cli-replay", ["-m", "chemex_local", "apply-patch", "--workspace", WORKSPACE, "--patch", join(RUN_DIR, "p05.patch.json")]);
  check("replaying over the CLI adds nothing", cliReplay.code === 0 && JSON.parse(cliReplay.out).value.duplicate_count === 1
    && journalOf(afterCli, P05_PAPER) === journalOf(await snapshot(), P05_PAPER), cliReplay.out.slice(0, 300));
  evidence.local_after = (await snapshot()).papers.map((paper) => ({
    paper_id: paper.paper_id, journal_lines: paper.journal_lines, journal_sha256: paper.journal_sha256, events: paper.events,
  }));

  /* 7. downstream exports read back as a consumer */
  const zipDir = join(RUN_DIR, "exports");
  mkdirSync(zipDir, { recursive: true });
  for (const format of ["rph", "ml-dataset", "verified-sdf"]) {
    const response = await fetch(`${LOCAL}/api/v2/projects/${PROJECT}/exports/${format}?verified_only=true`);
    const exportBody = response.status === 200 ? Buffer.from(await response.arrayBuffer()) : Buffer.from(await response.text());
    check(`HTTP export ${format} answers a ZIP`, response.status === 200 && (response.headers.get("content-type") ?? "").includes("application/zip"),
      response.status === 200 ? undefined : { status: response.status, body: exportBody.toString("utf-8").slice(0, 1500) });
    writeFileSync(join(zipDir, `${format}.zip`), exportBody);
  }
  const verified = JSON.parse((await runPython("06-verify-exports", [PY_HELPER, "verify-exports", "--zip-dir", zipDir])).out);
  evidence.exports = verified.exports;
  check("every exported file matches its manifest sha256; no journal or proposals leak", verified.ok === true, verified.exports.map((item) => ({ zip: item.zip, mismatches: item.manifest_digest_mismatches, rows: item.rows })));
  const rphRows = verified.exports.find((item) => item.zip === "rph.zip");
  const mlRows = verified.exports.find((item) => item.zip === "ml-dataset.zip");
  check("RPH and ML carry the same reviewed experiments from both papers (synthetic s01 + p05 exp_10)",
    rphRows.rows === mlRows.rows && rphRows.rows === 2 && mlRows.papers.length === 2 && mlRows.csv_rows === mlRows.rows
    && mlRows.experiment_ids.length === 2, { rph: rphRows.experiment_ids, ml: mlRows.experiment_ids, csv: mlRows.csv_rows });
  const sdf = verified.exports.find((item) => item.zip === "verified-sdf.zip");
  check("verified SDF carries the edited synthetic structure with its reaction id", sdf.contains_review_log === false && (sdf.sdf_records ?? 0) >= 1 && (sdf.sdf_reaction_props ?? []).includes(SYN_S01), { records: sdf.sdf_records, reactions: sdf.sdf_reaction_props });
  const cliExport = await runPython("07-cli-export", ["-m", "chemex_local", "export", "--workspace", WORKSPACE, "--project", PROJECT, "--format", "rph", "--out", join(RUN_DIR, "cli-rph.zip")]);
  check("CLI export of the same format succeeds", cliExport.code === 0 && JSON.parse(cliExport.out).ok === true, cliExport.out.slice(0, 200) + cliExport.err.slice(-200));
  evidence.cli_export_sha256 = sha256(readFileSync(join(RUN_DIR, "cli-rph.zip")));

  exitCode = 0;
} catch (error) {
  evidence.failure = String(error?.stack ?? error);
  console.error(`[closure] FAILED: ${error?.message ?? error}`);
} finally {
  await browser?.close().catch(() => undefined);
  for (const { child } of children.reverse()) {
    if (child.exitCode === null && child.signalCode === null) child.kill("SIGTERM");
  }
  await new Promise((done) => jwksServer.close(done));
  await sleep(500);
  evidence.finished_at = new Date().toISOString();
  evidence.passed = evidence.checks.filter((item) => item.ok).length;
  mkdirSync(EVIDENCE_DIR, { recursive: true });
  writeFileSync(join(EVIDENCE_DIR, "real-closure.json"), JSON.stringify(evidence, null, 2) + "\n");
  console.log(`[closure] ${evidence.passed} checks passed; evidence -> docs/chemex-v2/evidence/real-closure.json`);
  process.exitCode = exitCode;
}
