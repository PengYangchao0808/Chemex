/**
 * Cloudflare Worker entry point (wrangler.jsonc `main`).
 *
 * - `/api/*` is answered by `createApp` and can only ever return JSON;
 * - everything else (including deep links) is served from the static asset binding
 *   with `not_found_handling: "single-page-application"`;
 * - `PaperReviewObject` is exported so the Durable Object namespace can bind to it.
 */

import { accessAuthenticator, createApp, type FetchHandler } from "./app";
import type { Env } from "./env";

export { PaperReviewObject } from "./paper-review-object";

export default {
  fetch(request: Request, env: Env): Promise<Response> {
    const handler: FetchHandler = createApp({
      env,
      authenticate: accessAuthenticator(env),
    });
    return handler(request);
  },
};
