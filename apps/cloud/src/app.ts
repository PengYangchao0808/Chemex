/**
 * The Worker's request handler: static SPA assets plus the `/api/v2` surface.
 *
 * Ordering is load-bearing (wrangler.jsonc `run_worker_first: ["/api/*"]`):
 * `/api/*` is handled here and can only ever answer JSON; everything else is
 * delegated to the static asset binding, including the SPA fallback. An unknown
 * API path is a JSON 404 — it must never fall through to `index.html`.
 */

import { accessToken, AccessVerifier, identityFromClaims, type Identity } from "./auth";
import type { AppDeps, Route, RouteContext } from "./context";
import type { Env } from "./env";
import { ApiError } from "./errors";
import { failureResponse, matchPath, withJsonErrors, API_PREFIX } from "./http";
import { chemRoute } from "./routes/chem-routes";
import {
  collaborationRoute,
  mediaRoute,
  paperRoute,
  papersRoute,
  patchRoute,
  projectRoute,
  projectsRoute,
  reactionRoute,
  reactionsRoute,
  sessionRoute,
  sourcePageRoute,
} from "./routes/catalog-routes";
import {
  claimCreateRoute,
  claimReleaseRoute,
  claimRenewRoute,
  liveRoute,
  reviewRoute,
} from "./routes/review-routes";
import { assetUploadRoute, commitRoute } from "./routes/publication-routes";

const P = API_PREFIX;

/** Route table. Patterns are matched by `matchPath`; `:name` captures a segment. */
export const ROUTES: readonly Route[] = [
  { method: "GET", pattern: `${P}/session`, handler: sessionRoute },
  { method: "GET", pattern: `${P}/projects`, handler: projectsRoute },
  { method: "GET", pattern: `${P}/projects/:project_id`, handler: projectRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/collaboration`, handler: collaborationRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers`, handler: papersRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id`, handler: paperRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/patch`, handler: patchRoute },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/reactions`, handler: reactionsRoute },
  {
    method: "GET",
    pattern: `${P}/projects/:project_id/papers/:paper_id/reactions/:reaction_id`,
    handler: reactionRoute,
  },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/media/:media_id`, handler: mediaRoute },
  {
    method: "GET",
    pattern: `${P}/projects/:project_id/papers/:paper_id/sources/:source_id/pages/:page`,
    handler: sourcePageRoute,
  },
  {
    method: "GET",
    pattern: `${P}/projects/:project_id/papers/:paper_id/reactions/:reaction_id/patch`,
    handler: patchRoute,
  },
  { method: "POST", pattern: `${P}/projects/:project_id/papers/:paper_id/claim`, handler: claimCreateRoute },
  {
    method: "PATCH",
    pattern: `${P}/projects/:project_id/papers/:paper_id/claim/:claim_id`,
    handler: claimRenewRoute,
  },
  {
    method: "DELETE",
    pattern: `${P}/projects/:project_id/papers/:paper_id/claim/:claim_id`,
    handler: claimReleaseRoute,
  },
  {
    method: "POST",
    pattern: `${P}/projects/:project_id/papers/:paper_id/reactions/:reaction_id/review`,
    handler: reviewRoute,
  },
  { method: "GET", pattern: `${P}/projects/:project_id/papers/:paper_id/live`, handler: liveRoute },
  { method: "POST", pattern: `${P}/publications/:publication_id/assets/:sha256`, handler: assetUploadRoute },
  { method: "POST", pattern: `${P}/publications/:publication_id/commit`, handler: commitRoute },
  { method: "POST", pattern: `${P}/chem/render`, handler: chemRoute("render") },
  { method: "POST", pattern: `${P}/chem/parse`, handler: chemRoute("parse") },
  { method: "POST", pattern: `${P}/chem/ocsr`, handler: chemRoute("ocsr") },
];

export type FetchHandler = (request: Request) => Promise<Response>;

const isApiPath = (pathname: string): boolean => pathname === "/api" || pathname.startsWith("/api/");

/**
 * Build the fetch handler. `deps` is the only injection point, which keeps the
 * whole router testable without workerd.
 */
export function createApp(deps: AppDeps): FetchHandler {
  return async function fetchHandler(request: Request): Promise<Response> {
    const url = new URL(request.url);
    if (!isApiPath(url.pathname)) {
      return deps.env.ASSETS.fetch(request);
    }
    return withJsonErrors(async () => {
      if (url.pathname !== P && !url.pathname.startsWith(`${P}/`)) {
        throw new ApiError("not_found", `no API route for ${url.pathname}`);
      }
      const identity = await deps.authenticate(request);
      return dispatch(deps, request, url, identity);
    }).then((response) => {
      // Hard guarantee: an `/api/*` answer is never HTML.
      const contentType = response.headers.get("content-type") ?? "";
      if (contentType.includes("text/html")) {
        return failureResponse(
          new ApiError("provider_unavailable", "API handler produced an HTML response; refusing to serve it", {
            status: 502,
          }),
        );
      }
      return response;
    });
  };
}

async function dispatch(
  deps: AppDeps,
  request: Request,
  url: URL,
  identity: Identity,
): Promise<Response> {
  let methodMismatch = false;
  for (const route of ROUTES) {
    const params = matchPath(route.pattern, url.pathname);
    if (params === null) continue;
    if (route.method !== request.method) {
      methodMismatch = true;
      continue;
    }
    const context: RouteContext = { request, url, params, identity, deps };
    return route.handler(context);
  }
  if (methodMismatch) {
    throw new ApiError("invalid_payload", `${request.method} is not allowed for ${url.pathname}`, { status: 405 });
  }
  throw new ApiError("not_found", `no API route for ${request.method} ${url.pathname}`);
}

/**
 * Production entry used by `src/worker.ts`. Access verification is created once and
 * reads the team's JWKS lazily (cached for five minutes).
 */
export function accessAuthenticator(env: Env) {
  const options = {
    teamDomain: env.ACCESS_TEAM_DOMAIN,
    audience: env.ACCESS_AUD,
    ...(env.CHEMEX_PUBLISHER_GROUP === undefined ? {} : { publisherGroup: env.CHEMEX_PUBLISHER_GROUP }),
    ...(env.CHEMEX_REVIEWER_GROUP === undefined ? {} : { reviewerGroup: env.CHEMEX_REVIEWER_GROUP }),
    ...(env.ACCESS_JWKS_URL === undefined ? {} : { jwksUrl: env.ACCESS_JWKS_URL }),
  };
  const verifier = new AccessVerifier(options);
  return async (request: Request): Promise<Identity> => {
    const token = accessToken(request);
    if (token === null) {
      throw new ApiError("invalid_payload", "an Access identity is required for /api/v2", { status: 401 });
    }
    return identityFromClaims(options, await verifier.verify(token));
  };
}
