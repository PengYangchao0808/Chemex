/** Start the real local workerd runtime, run the HTTP smoke probes, and clean up. */
import { spawn } from "node:child_process";
import { mkdtempSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const persist = mkdtempSync(join(tmpdir(), "chemex-workerd-"));
const wrangler = fileURLToPath(new URL("../node_modules/wrangler/bin/wrangler.js", import.meta.url));
const common = { cwd: root, stdio: "inherit", env: { ...process.env, WRANGLER_SEND_METRICS: "false" } };
const worker = spawn(process.execPath, [
  wrangler,
  "dev", "--local", "--ip", "127.0.0.1", "--port", "8799", "--persist-to", persist,
  "--var", "ACCESS_JWKS_URL:http://127.0.0.1:8798/certs",
  "--var", "CHEM_SERVICE_URL:http://127.0.0.1:8798",
], common);

const workerExit = new Promise((resolve) => {
  worker.once("exit", (code, signal) => resolve({ code, signal }));
});
const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
let failed = false;
try {
  let ready = false;
  for (let attempt = 0; attempt < 120; attempt += 1) {
    if (worker.exitCode !== null || worker.signalCode !== null) break;
    try {
      const response = await fetch("http://127.0.0.1:8799/");
      if (response.ok) {
        await response.arrayBuffer();
        ready = true;
        break;
      }
    } catch {
      // wrangler/workerd is still starting.
    }
    await sleep(250);
  }
  if (!ready) throw new Error("workerd did not become ready on 127.0.0.1:8799");
  const smoke = spawn(process.execPath, ["tests/workerd-smoke.mjs"], common);
  const result = await new Promise((resolve) => smoke.once("exit", (code, signal) => resolve({ code, signal })));
  failed = result.code !== 0 || result.signal !== null;
} catch (error) {
  failed = true;
  console.error(error);
} finally {
  if (worker.exitCode === null && worker.signalCode === null) worker.kill("SIGTERM");
  const timeout = setTimeout(() => {
    if (worker.exitCode === null && worker.signalCode === null) worker.kill("SIGKILL");
  }, 10_000);
  await workerExit;
  clearTimeout(timeout);
  rmSync(persist, { recursive: true, force: true, maxRetries: 20, retryDelay: 100 });
}
process.exitCode = failed ? 1 : 0;
