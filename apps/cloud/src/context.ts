/**
 * Route plumbing types shared by `src/app.ts` and the route modules.
 */

import type { Identity } from "./auth";
import type { Env } from "./env";

export interface AppDeps {
  env: Env;
  /** Resolves the Access identity; the only injectable seam the tests replace. */
  authenticate: (request: Request) => Promise<Identity>;
  /** Injected for the chemistry proxy tests. */
  chemFetch?: typeof fetch;
  /** Injected commit timestamp (publication tests use a frozen clock). */
  now?: () => Date;
}

export interface RouteContext {
  request: Request;
  url: URL;
  params: Record<string, string>;
  identity: Identity;
  deps: AppDeps;
}

export type Handler = (context: RouteContext) => Promise<Response>;

export interface Route {
  method: "GET" | "POST" | "PATCH" | "DELETE";
  pattern: string;
  handler: Handler;
}

export function param(context: RouteContext, name: string): string {
  const value = context.params[name];
  if (value === undefined) throw new Error(`route parameter ${name} is missing`);
  return value;
}
