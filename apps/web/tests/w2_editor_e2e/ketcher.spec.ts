/**
 * W2-B Chromium gate: the real deck + the real Indigo WASM editor.
 *
 * The harness (`harness.tsx`) is a production build of the actual `AuditDeck` with
 * the actual `createStructureEditorSlot`, served from `.e2e-dist/` by a throwaway
 * static server, so what is exercised here is the emitted chunk graph (worker +
 * `.wasm` asset), not a dev-server convenience path.
 *
 * Covered:
 *  1. first screen downloads no Ketcher/WASM; opening the editor does;
 *  2. Indigo really initialises in headless Chromium;
 *  3. V2000 → V3000 round-trip keeps the canonical SMILES;
 *  4. drawing shortcuts and Ctrl+Z never write a decision;
 *  5. Escape asks before discarding, and 20 open/close cycles leave no scope.
 */
import { execFileSync } from 'node:child_process'
import { existsSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { createServer, type Server } from 'node:http'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { expect, test } from '@playwright/test'
import { ETHANOL_V2000, ETHANOL_V3000 } from '../w2_editor/fixtures'

const here = fileURLToPath(new URL('.', import.meta.url))
const distDir = path.join(here, '.e2e-dist')

const MIME: Record<string, string> = {
  '.html': 'text/html; charset=utf-8',
  '.js': 'text/javascript; charset=utf-8',
  '.css': 'text/css; charset=utf-8',
  '.wasm': 'application/wasm',
  '.json': 'application/json; charset=utf-8',
  '.svg': 'image/svg+xml',
  '.map': 'application/json; charset=utf-8',
}

let server: Server
let baseUrl = ''

function ensureBuilt(): void {
  if (existsSync(path.join(distDir, 'harness.html'))) return
  execFileSync(process.execPath, [path.join(here, 'build-e2e.mjs')], { stdio: 'inherit' })
}

async function serve(requestPath: string, response: import('node:http').ServerResponse): Promise<void> {
  const clean = decodeURIComponent(requestPath.split('?')[0] ?? '/')
  const relative = clean === '/' || clean === '' ? 'harness.html' : clean.replace(/^\/+/, '')
  const resolved = path.resolve(distDir, relative)
  if (!resolved.startsWith(path.resolve(distDir))) {
    response.writeHead(403).end('forbidden')
    return
  }
  try {
    const body = await readFile(resolved)
    response.writeHead(200, { 'content-type': MIME[path.extname(resolved)] ?? 'application/octet-stream' })
    response.end(body)
  } catch {
    response.writeHead(404, { 'content-type': 'text/plain' }).end('not found')
  }
}

test.beforeAll(async () => {
  ensureBuilt()
  server = createServer((request, response) => {
    void serve(request.url ?? '/', response)
  })
  await new Promise<void>((resolve) => {
    server.listen(0, '127.0.0.1', () => resolve())
  })
  const address = server.address()
  if (address === null || typeof address === 'string') throw new Error('e2e server did not bind a port')
  baseUrl = `http://127.0.0.1:${address.port}`
})

test.afterAll(async () => {
  await new Promise<void>((resolve, reject) => {
    server.close((error) => (error ? reject(error) : resolve()))
  })
})

async function openEditor(page: import('@playwright/test').Page): Promise<void> {
  await page.goto(`${baseUrl}/harness.html`)
  await expect(page.getByTestId('deck-entry')).toBeVisible()
  await page.keyboard.press('e')
  await expect(page.getByTestId('structure-editor')).toBeVisible()
}

test('first screen ships no Ketcher, and opening the editor downloads it', async ({ page }) => {
  const requested: string[] = []
  page.on('request', (request) => {
    const url = request.url()
    if (/ketcher|indigo|\.wasm/i.test(url)) requested.push(url)
  })

  await page.goto(`${baseUrl}/harness.html`)
  await expect(page.getByTestId('deck-entry')).toBeVisible()
  expect(requested.filter((url) => url.endsWith('.wasm'))).toHaveLength(0)
  expect(requested.filter((url) => /ketcherCanvas/.test(url))).toHaveLength(0)

  await page.keyboard.press('e')
  await expect(page.getByTestId('editor-ketcher-status')).toHaveText('ready', { timeout: 90_000 })
  expect(requested.some((url) => url.includes('ketcherCanvas'))).toBe(true)
  expect(requested.some((url) => url.endsWith('.wasm'))).toBe(true)
  // Indigo renders into the host: the editor root is a sized SVG/DOM tree rather
  // than an empty container.
  const hostBox = await page.locator('[data-testid="ketcher-host"]').boundingBox()
  expect(hostBox?.width ?? 0).toBeGreaterThan(200)
  expect(hostBox?.height ?? 0).toBeGreaterThan(200)
  expect(await page.locator('[data-testid="ketcher-host"] svg').count()).toBeGreaterThan(0)
})

test('Indigo round-trips a V2000 molblock to V3000 without changing the SMILES', async ({ page }) => {
  await openEditor(page)
  await expect(page.getByTestId('editor-ketcher-status')).toHaveText('ready', { timeout: 90_000 })

  const result = await page.evaluate(async (v2000: string) => {
    const api = window.__chemexHarness?.ketcherApi
    if (!api) throw new Error('the harness did not expose the Ketcher API')
    await api.setMolecule(v2000)
    const before = await api.getSmiles()
    const v3000 = await api.getMolfile('v3000')
    await api.setMolecule(v3000)
    const after = await api.getSmiles()
    return { before, after, v3000 }
  }, ETHANOL_V2000)

  expect(result.v3000).toContain('V3000')
  expect(result.v3000).toContain('M  V30 BEGIN CTAB')
  expect(result.before).toBeTruthy()
  expect(result.after).toBe(result.before)
})

test('drawing shortcuts and Ctrl+Z never write a decision', async ({ page }) => {
  await openEditor(page)
  await expect(page.getByTestId('editor-ketcher-status')).toHaveText('ready', { timeout: 90_000 })
  const entryBefore = await page.getByTestId('deck-entry').textContent()

  await page.locator('[data-testid="ketcher-host"]').click()
  for (const key of ['v', 'b', 'r', 'c', 'd', 'a', 'w', 'j', 'k']) {
    await page.keyboard.press(key)
  }
  await page.keyboard.press('Control+z')

  const probe = await page.evaluate(() => ({
    submits: window.__chemexHarness?.submits ?? -1,
    entry: document.querySelector('[data-testid="deck-entry"]')?.textContent ?? null,
    scopes: window.__chemexHarness?.keyboardScopes() ?? -1,
  }))
  expect(probe.submits).toBe(0)
  expect(probe.entry).toBe(entryBefore)
  expect(probe.scopes).toBe(1)
  await expect(page.getByTestId('structure-editor')).toBeVisible()
})

test('Escape asks before discarding and closes without writing', async ({ page }) => {
  await openEditor(page)
  await expect(page.getByTestId('editor-ketcher-status')).toHaveText('ready', { timeout: 90_000 })
  // Draw one atom so the canvas differs from the stored structure.
  await page.evaluate(async (v2000: string) => {
    await window.__chemexHarness?.ketcherApi?.setMolecule(v2000)
  }, ETHANOL_V3000)

  await page.keyboard.press('Escape')
  await expect(page.getByTestId('editor-discard-prompt')).toBeVisible()
  const submitsBeforeDiscard = await page.evaluate(() => window.__chemexHarness?.submits ?? -1)
  expect(submitsBeforeDiscard).toBe(0)

  await page.getByTestId('editor-discard').click()
  await expect(page.getByTestId('editor-slot')).toHaveCount(0)
  const probe = await page.evaluate(() => ({
    submits: window.__chemexHarness?.submits ?? -1,
    scopes: window.__chemexHarness?.keyboardScopes() ?? -1,
  }))
  expect(probe.submits).toBe(0)
  expect(probe.scopes).toBe(0)
})

test('20 open/close cycles leave no keyboard scope behind', async ({ page }) => {
  test.setTimeout(240_000)
  await page.goto(`${baseUrl}/harness.html`)
  await expect(page.getByTestId('deck-entry')).toBeVisible()

  for (let index = 0; index < 20; index += 1) {
    await page.keyboard.press('e')
    await expect(page.getByTestId('structure-editor')).toBeVisible()
    await expect(page.getByTestId('editor-ketcher-status')).toHaveText('ready', { timeout: 90_000 })
    expect(await page.evaluate(() => window.__chemexHarness?.keyboardScopes() ?? -1)).toBe(1)
    await page.keyboard.press('Escape')
    // Escape either closes straight away (nothing drawn) or asks first; both are
    // correct, so wait for whichever happens instead of racing the state update.
    const prompt = page.getByTestId('editor-discard-prompt')
    await Promise.race([
      prompt.waitFor({ state: 'visible', timeout: 5_000 }).catch(() => undefined),
      page.getByTestId('editor-slot').waitFor({ state: 'detached', timeout: 5_000 }).catch(() => undefined),
    ])
    if (await prompt.count()) {
      await page.getByTestId('editor-discard').click()
    }
    await expect(page.getByTestId('editor-slot')).toHaveCount(0, { timeout: 10_000 })
    const scopes = await page.evaluate(() => window.__chemexHarness?.keyboardScopes() ?? -1)
    expect(scopes).toBe(0)
  }

  const leftovers = await page.evaluate(() => ({
    canvases: document.querySelectorAll('[data-testid="ketcher-host"] svg').length,
    submits: window.__chemexHarness?.submits ?? -1,
  }))
  expect(leftovers.canvases).toBe(0)
  expect(leftovers.submits).toBe(0)
})

test('structure save uses the deck ACK and survives a hard refresh', async ({ page }) => {
  await page.goto(`${baseUrl}/harness.html`)
  await expect(page.getByTestId('deck-verify')).toBeEnabled()
  await page.getByTestId('field-structure-edit').click()
  await expect(page.getByTestId('editor-ketcher-status')).toHaveText('ready', { timeout: 90_000 })
  await page.evaluate(async (v3000: string) => {
    await window.__chemexHarness?.ketcherApi?.setMolecule(v3000)
  }, ETHANOL_V3000)
  await page.getByTestId('editor-save').click()
  await expect(page.getByTestId('editor-slot')).toHaveCount(0)
  await expect(page.getByTestId('deck-notice')).toContainText('edit committed at v2')
  const command = await page.evaluate(() => window.__chemexHarness?.lastSubmission as {
    operation?: { kind?: string }
    expected_version?: number
  })
  expect(command.operation?.kind).toBe('edit')
  expect(command.expected_version).toBe(1)
  await expect(page.getByTestId('deck-version')).toHaveText('v2')

  await page.reload()
  await expect(page.getByTestId('deck-version')).toHaveText('v2')
  const persisted = await page.evaluate(() => {
    const reaction = window.__chemexHarness?.adapter.reactionsOf('p05')[0]
    const participant = reaction?.products[0] ?? reaction?.reactants[0]
    return participant?.structure.value?.canonical_smiles
  })
  expect(persisted).toBe('CCO')
})
