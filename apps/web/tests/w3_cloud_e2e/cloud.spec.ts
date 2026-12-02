/**
 * W3-B e2e gate 鈥?two independent browser contexts against the public API.
 *
 * What only a real browser proves here:
 *  - two reviewers, in two contexts, work on **different papers** in parallel and
 *    both decisions land (identity and version are per paper);
 *  - the same paper is mutually exclusive: the second context gets 423 and stays
 *    *read-only but fully browsable* (card, evidence, no error dialog);
 *  - a hard reload keeps the reviewer identity and the committed version, and the
 *    live lease is recovered for the same subject;
 *  - the static first screen is HTML while `/api/v2` answers JSON on its own route.
 *
 * The backend is the contract-level stub from `tests/w3_cloud/stubServer.ts` served
 * over real HTTP: there is no Cloudflare account in this environment and W3-A's
 * Worker cannot be started here. `/live` is not upgraded by the stub; the harness
 * injects a dormant socket and the resume ladder is covered by
 * `tests/w3_cloud/live.test.ts`.
 */
import { expect, test, type Page } from '@playwright/test'
import react from '@vitejs/plugin-react'
import { createServer, type ViteDevServer } from 'vite'

import { startStubServer, type StubServer } from '../w3_cloud/stubServer'
import { PAPER_A, PAPER_B, resetStubStore } from '../w3_cloud/stubSeed'

function ancestorDirectory(hops: number): string {
  const pathname = decodeURIComponent(new URL(import.meta.url).pathname)
  const withoutDriveSlash = pathname.replace(/^\/([A-Za-z]:)/, '$1')
  const segments = withoutDriveSlash.split('/')
  return segments.slice(0, segments.length - 1 - hops).join('/')
}

const WEB_ROOT = ancestorDirectory(2)
const REPO_ROOT = ancestorDirectory(4)

const ENTRY_A = 'rx.proj_public_demo.p05.B02%2Dp05%2Dr1.exp_10'
const ENTRY_B = 'rx.proj_public_demo.p06.B02%2Dp05%2Dr1.exp_10'

let api: StubServer
let server: ViteDevServer
let origin: string

test.beforeAll(async () => {
  api = await startStubServer()
  server = await createServer({
    root: WEB_ROOT,
    configFile: false,
    logLevel: 'error',
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      port: 0,
      strictPort: false,
      fs: { allow: [REPO_ROOT] },
      // Same-origin like the real deployment: the harness calls `/api/v2` on its
      // own origin and Vite proxies it to the stub (no CORS, no mixed content).
      proxy: { '/api': { target: api.url, changeOrigin: true } },
    },
  })
  await server.listen()
  const address = server.httpServer?.address()
  if (!address || typeof address === 'string') throw new Error('vite dev server did not bind a port')
  origin = `http://127.0.0.1:${address.port}`
})

test.afterAll(async () => {
  await server?.close()
  await api?.close()
})

test.beforeEach(() => {
  resetStubStore(api.store)
})

function harnessUrl(actor: string, hash: string): string {
  // `/api/v2` is same-origin through the Vite proxy, exactly like production.
  const query = new URLSearchParams({ actor })
  return `${origin}/tests/w3_cloud_e2e/harness.html?${query.toString()}#${hash}`
}

function deckHash(paperId: string, entryId: string): string {
  return `/p/proj_public_demo/paper/${paperId}/r/${encodeURIComponent(entryId)}`
}

async function openDeck(page: Page, actor: string, paperId: string, entryId: string): Promise<void> {
  await page.setViewportSize({ width: 900, height: 900 })
  await page.goto(harnessUrl(actor, deckHash(paperId, entryId)))
  await expect(page.getByTestId('audit-deck')).toBeVisible()
  await expect(page.getByTestId('deck-entry')).toHaveText(/Entry/)
}

async function resolveAllChecks(page: Page): Promise<void> {
  for (const key of ['structures', 'conditions', 'outcomes', 'provenance']) {
    await page.getByTestId(`check-result-${key}`).selectOption('matched')
    await page.getByTestId(`check-evidence-${key}`).selectOption(['ev_row13'])
  }
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
}

test.describe('W3-B cloud e2e', () => {
  test('two contexts review different papers in parallel', async ({ browser }) => {
    const contextA = await browser.newContext()
    const contextB = await browser.newContext()
    const pageA = await contextA.newPage()
    const pageB = await contextB.newPage()

    await openDeck(pageA, 'cloud-reviewer-a', PAPER_A, ENTRY_A)
    await openDeck(pageB, 'cloud-reviewer-b', PAPER_B, ENTRY_B)

    // Both hold their own paper.
    await expect(pageA.getByTestId('collab-lease')).toHaveAttribute('data-lease-status', 'held')
    await expect(pageB.getByTestId('collab-lease')).toHaveAttribute('data-lease-status', 'held')
    await expect(pageA.getByTestId('collab-ttl')).toContainText('TTL')

    await resolveAllChecks(pageA)
    await resolveAllChecks(pageB)
    await pageA.keyboard.press('d')
    await pageB.keyboard.press('d')
    // The deck advances only after the ACK: entry 11 is on screen in both contexts.
    await expect(pageA.getByTestId('deck-entry')).toHaveText('Entry 11')
    await expect(pageB.getByTestId('deck-entry')).toHaveText('Entry 11')

    const events = api.store.events
    expect(events).toHaveLength(2)
    expect(events.map((event) => event.paper_id).sort()).toEqual([PAPER_A, PAPER_B])
    expect(events.map((event) => event.actor.actor_id).sort()).toEqual(['cloud-reviewer-a', 'cloud-reviewer-b'])
    expect(events.every((event) => event.next_version === 2)).toBe(true)

    await contextA.close()
    await contextB.close()
  })

  test('the same paper is mutually exclusive: the second context is read-only, not blocked', async ({ browser }) => {
    const contextA = await browser.newContext()
    const contextB = await browser.newContext()
    const pageA = await contextA.newPage()
    const pageB = await contextB.newPage()

    await openDeck(pageA, 'cloud-reviewer-a', PAPER_A, ENTRY_A)
    await expect(pageA.getByTestId('collab-lease')).toHaveAttribute('data-lease-status', 'held')

    await openDeck(pageB, 'cloud-reviewer-b', PAPER_A, ENTRY_A)
    // Read-only: decisions disabled, but the card and its evidence are readable.
    await expect(pageB.getByTestId('collab-lease')).toHaveAttribute('data-lease-status', 'other')
    await expect(pageB.getByTestId('collab-lease-label')).toContainText('read-only')
    await expect(pageB.getByTestId('deck-verify')).toBeDisabled()
    await expect(pageB.getByTestId('evidence-panel')).toBeVisible()
    await expect(pageB.getByTestId('deck-split')).toBeVisible()
    expect(await pageB.locator('[role="dialog"]').count()).toBe(0)

    // A can still decide; B never wrote anything.
    await resolveAllChecks(pageA)
    await pageA.keyboard.press('d')
    await expect(pageA.getByTestId('deck-entry')).toHaveText('Entry 11')
    expect(api.store.events.filter((event) => event.actor.actor_id === 'cloud-reviewer-b')).toHaveLength(0)

    await contextA.close()
    await contextB.close()
  })

  test('a reload keeps the reviewer identity, the version and the recovered lease', async ({ page }) => {
    await openDeck(page, 'cloud-reviewer-a', PAPER_A, ENTRY_A)
    await resolveAllChecks(page)
    await page.keyboard.press('d')
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 11')

    // Back to the entry we just decided, then a hard reload.
    await page.goto(harnessUrl('cloud-reviewer-a', deckHash(PAPER_A, ENTRY_A)))
    await expect(page.getByTestId('deck-version')).toHaveText('v2')

    await page.reload()
    await expect(page.getByTestId('workbench-session')).toContainText('cloud')
    await expect(page.getByTestId('workbench-session')).toContainText('cloud-reviewer-a')
    await expect(page.getByTestId('deck-version')).toHaveText('v2')
    // The same subject re-acquires its lease instead of getting a 423.
    await expect(page.getByTestId('collab-lease')).toHaveAttribute('data-lease-status', 'held')
  })

  test('the static shell and the API answer independently', async ({ request }) => {
    const shell = await request.get(`${api.url}/`)
    expect(shell.status()).toBe(200)
    expect(shell.headers()['content-type']).toContain('text/html')
    expect(await shell.text()).toContain('<div id="root">')

    const session = await request.get(`${api.baseUrl}/session`, {
      headers: { 'x-chemex-actor': 'cloud-reviewer-a' },
    })
    expect(session.status()).toBe(200)
    expect(session.headers()['content-type']).toContain('application/json')
    const body = await session.json() as { ok: boolean; value: { mode: string } }
    expect(body.ok).toBe(true)
    expect(body.value.mode).toBe('cloud')
  })
})
