/**
 * W3-B unit gate 5 — the last acceptance criterion, checked literally.
 *
 * "静态首屏与 API 各自独立返回预期内容（API 返回 JSON 不是 HTML）":
 *  - `GET /` is the built shell (`text/html`, contains the `#root` mount point);
 *  - `GET /api/v2/session` is JSON with the frozen envelope;
 *  - an unknown `/api/v2/...` path is a **JSON** 404, never the SPA fallback;
 *  - a published context page that the release did not pre-generate answers 404,
 *    and the deck degrades to "Page unavailable" instead of failing the card.
 *
 * Also pins the W3-A id agreement: a `reaction_id` that already contains `%2D`
 * must be percent-encoded exactly once in the path (`%252D` on the wire), so the
 * server sees the same id in the path and the body.
 */
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import { CloudAdapter } from '../../src/adapters/cloud/CloudAdapter'
import { LocalAdapter } from '../../src/adapters/local/LocalAdapter'
import { firstScreenHtml, startStubServer, type StubServer } from './stubServer'
import { actorFetch, mountCloudWorkbench } from './cloudHarness'
import { PAPER_A, REVIEWER_A, resetStubStore } from './stubSeed'

let server: StubServer

beforeAll(async () => {
  server = await startStubServer()
})

afterAll(async () => {
  await server.close()
})

beforeEach(async () => {
  // The previous test's deck released its lease one macrotask after unmount
  // (useClaim defers the final release); flush it before resetting the store.
  await new Promise((resolve) => setTimeout(resolve, 0))
  resetStubStore(server.store)
  window.sessionStorage.clear()
})

afterEach(() => {
  window.location.hash = ''
})

const REACTION_ID = 'rx.proj_public_demo.p05.B02%2Dp05%2Dr1.exp_10'

describe('static first screen vs. JSON API', () => {
  it('serves the shell as HTML and the API as JSON on its own routes', async () => {
    const html = firstScreenHtml()
    expect(html).toContain('<div id="root">')

    const shell = await fetch(`${server.url}/`)
    expect(shell.status).toBe(200)
    expect(shell.headers.get('content-type')).toContain('text/html')
    expect(await shell.text()).toContain('<div id="root">')

    const session = await fetch(`${server.baseUrl}/session`, { headers: { 'x-chemex-actor': REVIEWER_A } })
    expect(session.status).toBe(200)
    expect(session.headers.get('content-type')).toContain('application/json')
    const body = await session.json() as { ok: boolean; value: { mode: string } }
    expect(body.ok).toBe(true)
    expect(body.value.mode).toBe('cloud')
  })

  it('answers an unknown API path with JSON, never the SPA HTML', async () => {
    const missing = await fetch(`${server.baseUrl}/does-not-exist`)
    expect(missing.status).toBe(404)
    expect(missing.headers.get('content-type')).toContain('application/json')
    const text = await missing.text()
    expect(text).not.toContain('<div id="root">')
    const body = JSON.parse(text) as { ok: boolean; error: { code: string } }
    expect(body.ok).toBe(false)
    expect(body.error.code).toBe('not_found')
  })
})

describe('reaction_id path encoding (W3-A agreement)', () => {
  it('encodes the %2D-containing id exactly once and the server resolves it', async () => {
    const urls: string[] = []
    const recorder: typeof fetch = (input, init) => {
      urls.push(String(input))
      return actorFetch(REVIEWER_A)(input, init)
    }
    const cloud = new CloudAdapter({ baseUrl: server.baseUrl, fetchImpl: recorder })
    const detail = await cloud.getReaction({
      project_id: 'proj_public_demo', paper_id: PAPER_A, reaction_id: REACTION_ID,
    })
    expect(detail.reaction.reaction_id).toBe(REACTION_ID)

    const expectedSegment = encodeURIComponent(REACTION_ID)
    expect(urls[0]).toContain(`/reactions/${expectedSegment}`)
    expect(expectedSegment).toContain('%252D')
    // Twice-encoded would reach the server as a literal `%252D` and 404.
    expect(urls[0]).not.toContain(encodeURIComponent(expectedSegment))

    // LocalAdapter builds the identical URL: one encoder, one contract.
    const localUrls: string[] = []
    const local = new LocalAdapter({
      baseUrl: server.baseUrl,
      fetchImpl: (input, init) => {
        localUrls.push(String(input))
        return actorFetch(REVIEWER_A)(input, init)
      },
    })
    await local.getReaction({ project_id: 'proj_public_demo', paper_id: PAPER_A, reaction_id: REACTION_ID })
    expect(localUrls[0]).toBe(urls[0])
  })
})

describe('published context pages', () => {
  it('degrades a missing pre-generated page to "Page unavailable"', async () => {
    server.store.pagesAvailable = false
    window.location.hash = `#/p/proj_public_demo/paper/${PAPER_A}/r/${encodeURIComponent(REACTION_ID)}`
    mountCloudWorkbench(server, REVIEWER_A, window.location.hash)
    await screen.findByTestId('deck-entry')

    await userEvent.click(screen.getByTestId('context-toggle'))
    await waitFor(() => {
      expect(screen.getByTestId('context-status').textContent).toContain('Page unavailable')
    })
    // The card itself is unaffected: fields and evidence are still on screen.
    expect(screen.getByTestId('evidence-panel')).toBeInTheDocument()
  })
})
