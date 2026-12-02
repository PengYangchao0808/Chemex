/**
 * Chemistry proxy routes. Thin by design: the operation name is fixed by the
 * route, and `src/chem-proxy.ts` guarantees a JSON answer or `502
 * provider_unavailable`.
 */

import type { Handler } from "../context";
import { proxyChem, type ChemOperation } from "../chem-proxy";

export function chemRoute(operation: ChemOperation): Handler {
  return (context) =>
    proxyChem(
      context.deps.env,
      operation,
      context.request,
      context.deps.chemFetch === undefined ? {} : { fetchFn: context.deps.chemFetch },
    );
}
