/**
 * Hash routing for the four-level review navigation (TASKBOOK W1-B step 1).
 *
 * Hash routing is deliberate: the workbench is served both by a host mount
 * (`mountChemex`) and by the local FastAPI static handler, neither of which can
 * be assumed to rewrite `/p/...` to `index.html`. A hash URL survives a hard
 * refresh on every host, which is exactly what the deck must guarantee:
 *
 *   #/                                     ProjectCatalog  (L1)
 *   #/p/:project                           PaperCatalog    (L2)
 *   #/p/:project/paper/:paper              ReactionCatalog (L3)
 *   #/p/:project/paper/:paper/r/:reaction  AuditDeck       (L4)
 *
 * Every id is percent-encoded: reaction ids look like
 * `rx.proj.p05.B02%2Dp05%2Dr1.exp_10`, so the literal text contains `%` and `.`
 * and must not be confused with path separators.
 */
import { useEffect, useState } from 'react'

export type Route =
  | { kind: 'projects' }
  | { kind: 'papers'; projectId: string }
  | { kind: 'reactions'; projectId: string; paperId: string }
  | { kind: 'deck'; projectId: string; paperId: string; reactionId: string }

/** Stable identity of a route, used for caches, scroll memory and React keys. */
export function routeKey(route: Route): string {
  switch (route.kind) {
    case 'projects':
      return '/'
    case 'papers':
      return `/p/${route.projectId}`
    case 'reactions':
      return `/p/${route.projectId}/paper/${route.paperId}`
    case 'deck':
      return `/p/${route.projectId}/paper/${route.paperId}/r/${route.reactionId}`
  }
}

/** URL shape of a route (leading `/`, no leading `#`). */
export function routeToPath(route: Route): string {
  switch (route.kind) {
    case 'projects':
      return '/'
    case 'papers':
      return `/p/${encodeURIComponent(route.projectId)}`
    case 'reactions':
      return `/p/${encodeURIComponent(route.projectId)}/paper/${encodeURIComponent(route.paperId)}`
    case 'deck':
      return `/p/${encodeURIComponent(route.projectId)}/paper/${encodeURIComponent(route.paperId)}/r/${encodeURIComponent(route.reactionId)}`
  }
}

function decode(segment: string): string | null {
  try {
    const value = decodeURIComponent(segment)
    return value.length > 0 ? value : null
  } catch {
    return null
  }
}

/**
 * Parse a location hash (with or without the leading `#`, with or without the
 * leading `/`). Anything unrecognised falls back to the project catalogue
 * instead of throwing: a stale bookmark must not white-screen the workbench.
 */
export function parseRoute(hash: string): Route {
  const raw = hash.startsWith('#') ? hash.slice(1) : hash
  const path = raw.startsWith('/') ? raw.slice(1) : raw
  const segments = path.split('/').filter((segment) => segment.length > 0)
  if (segments.length === 0) return { kind: 'projects' }

  if (segments[0] !== 'p' || segments.length < 2) return { kind: 'projects' }
  const projectId = decode(segments[1]!)
  if (!projectId) return { kind: 'projects' }
  if (segments.length === 2) return { kind: 'papers', projectId }

  if (segments[2] !== 'paper' || segments.length < 4) return { kind: 'papers', projectId }
  const paperId = decode(segments[3]!)
  if (!paperId) return { kind: 'papers', projectId }
  if (segments.length === 4) return { kind: 'reactions', projectId, paperId }

  if (segments[4] !== 'r' || segments.length < 6) {
    return { kind: 'reactions', projectId, paperId }
  }
  const reactionId = decode(segments[5]!)
  if (!reactionId) return { kind: 'reactions', projectId, paperId }
  return { kind: 'deck', projectId, paperId, reactionId }
}

/** Current route of the ambient document. */
export function currentRoute(): Route {
  if (typeof window === 'undefined') return { kind: 'projects' }
  return parseRoute(window.location.hash)
}

/** Navigate by hash; `replace` keeps a decision-heavy deck out of history. */
export function navigate(route: Route, options: { replace?: boolean } = {}): void {
  if (typeof window === 'undefined') return
  const target = `#${routeToPath(route)}`
  if (window.location.hash === target) return
  if (options.replace) {
    window.history.replaceState(null, '', target)
    window.dispatchEvent(new HashChangeEvent('hashchange'))
    return
  }
  window.location.hash = target
}

/** React binding: the route, re-read on `hashchange` (so back/forward works). */
export function useHashRoute(): Route {
  const [route, setRoute] = useState<Route>(currentRoute)
  useEffect(() => {
    const onChange = (): void => setRoute(currentRoute())
    window.addEventListener('hashchange', onChange)
    return () => window.removeEventListener('hashchange', onChange)
  }, [])
  return route
}

/** `#/p/x/paper/y` -> the parent route used by breadcrumbs and the back button. */
export function parentRoute(route: Route): Route | null {
  switch (route.kind) {
    case 'projects':
      return null
    case 'papers':
      return { kind: 'projects' }
    case 'reactions':
      return { kind: 'papers', projectId: route.projectId }
    case 'deck':
      return { kind: 'reactions', projectId: route.projectId, paperId: route.paperId }
  }
}
