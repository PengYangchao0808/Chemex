/**
 * W1-B L1-L4 routing: URL addressability and refresh restore.
 *
 * The gate for this slice is that every level has a URL and that a hard refresh
 * (hash-only change, no history state) lands back on the same level — including
 * reaction ids that contain `%`, `.` and `-` once encoded.
 */
import { beforeEach, describe, expect, it } from 'vitest'
import { act, renderHook, waitFor } from '@testing-library/react'
import type { Route } from '../../src/shell/router'
import {
  currentRoute, navigate, parentRoute, parseRoute, routeKey, routeToPath, useHashRoute,
} from '../../src/shell/router'

const DECK: Route = {
  kind: 'deck',
  projectId: 'proj_public_demo',
  paperId: 'p05',
  reactionId: 'rx.proj_public_demo.p05.B02%2Dp05%2Dr1.exp_10',
}

beforeEach(() => {
  window.location.hash = ''
})

describe('W1-B router', () => {
  it('maps each level to its URL and back without loss', () => {
    const routes: Route[] = [
      { kind: 'projects' },
      { kind: 'papers', projectId: 'proj_public_demo' },
      { kind: 'reactions', projectId: 'proj_public_demo', paperId: 'p05' },
      DECK,
    ]
    expect(routes.map(routeToPath)).toEqual([
      '/',
      '/p/proj_public_demo',
      '/p/proj_public_demo/paper/p05',
      '/p/proj_public_demo/paper/p05/r/rx.proj_public_demo.p05.B02%252Dp05%252Dr1.exp_10',
    ])
    for (const route of routes) expect(parseRoute(`#${routeToPath(route)}`)).toEqual(route)
    expect(routeKey(DECK)).toBe(
      '/p/proj_public_demo/paper/p05/r/rx.proj_public_demo.p05.B02%2Dp05%2Dr1.exp_10',
    )
  })

  it('falls back to the project catalogue for unknown or partial hashes', () => {
    expect(parseRoute('')).toEqual({ kind: 'projects' })
    expect(parseRoute('#/')).toEqual({ kind: 'projects' })
    expect(parseRoute('#/nonsense/deep')).toEqual({ kind: 'projects' })
    expect(parseRoute('#/p/proj_public_demo/unknown/p05')).toEqual({
      kind: 'papers', projectId: 'proj_public_demo',
    })
    expect(parseRoute('#/p/proj_public_demo/paper/p05/r/%E0%A4%A')).toEqual({
      kind: 'reactions', projectId: 'proj_public_demo', paperId: 'p05',
    })
  })

  it('navigates by hash, survives "refresh" (re-read) and reacts to hashchange', async () => {
    const { result } = renderHook(() => useHashRoute())
    expect(result.current).toEqual({ kind: 'projects' })

    act(() => navigate(DECK))
    expect(window.location.hash).toBe(`#${routeToPath(DECK)}`)
    // The URL is authoritative and synchronous; the hook settles on hashchange.
    expect(currentRoute()).toEqual(DECK)
    await waitFor(() => expect(result.current).toEqual(DECK))

    // A refresh keeps only the URL: re-parsing it must restore the deck level.
    expect(currentRoute()).toEqual(DECK)

    act(() => {
      window.location.hash = '#/p/proj_public_demo/paper/p05'
    })
    await waitFor(() => expect(result.current).toEqual({
      kind: 'reactions', projectId: 'proj_public_demo', paperId: 'p05',
    }))
  })

  it('knows the parent of every level (breadcrumb / back target)', () => {
    expect(parentRoute({ kind: 'projects' })).toBeNull()
    expect(parentRoute({ kind: 'papers', projectId: 'p' })).toEqual({ kind: 'projects' })
    expect(parentRoute({ kind: 'reactions', projectId: 'p', paperId: 'q' })).toEqual({
      kind: 'papers', projectId: 'p',
    })
    expect(parentRoute(DECK)).toEqual({
      kind: 'reactions', projectId: 'proj_public_demo', paperId: 'p05',
    })
  })
})
