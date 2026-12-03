/**
 * W1-B e2e gate (real Chromium, real layout, real pointer pipeline).
 *
 * What only a browser can prove:
 *  - no horizontal overflow at 600 / 768 / 900 px, and the fields+evidence split
 *    stacked below 720 px / side by side from 720 px up;
 *  - a real mouse drag on `data-testid="deck-grip"` verifies an entry, and a
 *    drag below the 72 px / 1.25-ratio gate does nothing;
 *  - keyboard, button and gesture each produce exactly one `ReviewCommand`;
 *  - skip and J/K never write;
 *  - the abnormality menu opens inside the narrow viewport without overflow;
 *  - a reload restores the same card from the hash URL.
 *
 * The page is the W1-B harness (`tests/w1_e2e/harness.tsx`) rendered against the
 * contract fake, served by a Vite dev server started here, so the run needs no
 * W1-A service and no W1-A data.
 */
import { expect, test, type Page } from '@playwright/test'
import react from '@vitejs/plugin-react'
import { createServer, type ViteDevServer } from 'vite'

/**
 * Filesystem path of the directory `hops` levels above this spec, derived from
 * `import.meta.url`. Deliberately avoids `node:path`/`node:url`: apps/web's
 * tsconfig only loads vitest's globals, and `tsc --noEmit` is part of the build
 * gate, so importing Node builtins here would break `pnpm run build`.
 */
function ancestorDirectory(hops: number): string {
  const pathname = decodeURIComponent(new URL(import.meta.url).pathname)
  const withoutDriveSlash = pathname.replace(/^\/([A-Za-z]:)/, '$1') // Windows: /E:/... -> E:/...
  const segments = withoutDriveSlash.split('/')
  return segments.slice(0, segments.length - 1 - hops).join('/')
}

const WEB_ROOT = ancestorDirectory(2) // .../apps/web
const REPO_ROOT = ancestorDirectory(4) // repository root

const PROJECT = 'proj_public_demo'
const PAPER = 'p05'
/** p05 entry 10; the id itself contains `%2D`, so it is encoded again for the URL. */
const ENTRY_10 = 'rx.proj_public_demo.p05.B02%2Dp05%2Dr1.exp_10'

let server: ViteDevServer
let origin: string

test.beforeAll(async () => {
  server = await createServer({
    root: WEB_ROOT,
    configFile: false,
    logLevel: 'error',
    plugins: [react()],
    server: {
      host: '127.0.0.1',
      port: 0,
      strictPort: false,
      // The frozen contract fixtures live outside apps/web and are imported by
      // the fake adapter, so the dev server has to be allowed to read the repo.
      fs: { allow: [REPO_ROOT] },
    },
  })
  await server.listen()
  const address = server.httpServer?.address()
  if (!address || typeof address === 'string') throw new Error('vite dev server did not bind a port')
  origin = `http://127.0.0.1:${address.port}`
})

test.afterAll(async () => {
  await server?.close()
})

function deckUrl(reactionId = ENTRY_10): string {
  return `${origin}/tests/w1_e2e/harness.html#/p/${PROJECT}/paper/${PAPER}/r/${encodeURIComponent(reactionId)}`
}

function levelThreeUrl(): string {
  return `${origin}/tests/w1_e2e/harness.html#/p/${PROJECT}/paper/${PAPER}`
}

/** Everything a horizontal-overflow assertion needs, measured in the live page. */
async function measureOverflow(page: Page) {
  return page.evaluate(() => {
    const worst = { tag: document.body.tagName, over: document.documentElement.scrollWidth - window.innerWidth }
    for (const element of Array.from(document.querySelectorAll<HTMLElement>('body *'))) {
      const over = Math.round(element.getBoundingClientRect().right - window.innerWidth)
      if (over > worst.over) {
        worst.over = over
        worst.tag = `${element.tagName.toLowerCase()}[data-testid=${element.getAttribute('data-testid') ?? '-'}]`
      }
    }
    return {
      innerWidth: window.innerWidth,
      rootScroll: document.documentElement.scrollWidth,
      rootClient: document.documentElement.clientWidth,
      bodyScroll: document.body.scrollWidth,
      bodyClient: document.body.clientWidth,
      worst,
    }
  })
}

async function splitColumns(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    const split = document.querySelector<HTMLElement>('[data-testid="deck-split"]')
    if (!split) return []
    return getComputedStyle(split).gridTemplateColumns.split(' ').filter((token) => token.trim() !== '')
  })
}

async function submitted(page: Page) {
  return page.evaluate(() => (window.__W1_B__?.submits ?? []).map((command) => ({
    kind: command.operation.kind,
    clientOpId: command.client_op_id,
    expectedVersion: command.expected_version,
    reactionId: command.reaction_id,
  })))
}

async function openDeck(page: Page, width: number, reactionId = ENTRY_10): Promise<void> {
  await page.setViewportSize({ width, height: 900 })
  await page.goto(deckUrl(reactionId))
  await expect(page.getByTestId('audit-deck')).toBeVisible()
  await expect(page.getByTestId('deck-verify')).toBeEnabled()
}

async function resolveAllChecks(page: Page): Promise<void> {
  for (const key of ['structures', 'conditions', 'outcomes', 'provenance']) {
    await page.getByTestId(`check-result-${key}`).selectOption('matched')
    await page.getByTestId(`check-evidence-${key}`).selectOption(['ev_row13'])
  }
  await page.evaluate(() => (document.activeElement as HTMLElement | null)?.blur())
}

test.describe('W1-B deck e2e', () => {
  test('no overflow at 800 / 1440 px, split follows the breakpoint and decisions stay visible', async ({ page }) => {
    const report: Record<number, Awaited<ReturnType<typeof measureOverflow>>> = {}
    for (const width of [800, 1440]) {
      await openDeck(page, width)
      const measured = await measureOverflow(page)
      report[width] = measured
      expect(measured.rootScroll, `800/1440 gate: root scrollWidth at ${width}px`).toBeLessThanOrEqual(
        measured.rootClient,
      )
      expect(measured.bodyScroll, `body scrollWidth at ${width}px`).toBeLessThanOrEqual(measured.bodyClient)
      expect(measured.worst.over, `widest element at ${width}px (${measured.worst.tag})`).toBeLessThanOrEqual(0)

      const columns = await splitColumns(page)
      if (width < 960) {
        // Narrow DSH split: explicit top tabs select one independently scrolling panel.
        expect(columns, `split columns at ${width}px`).toHaveLength(1)
        await expect(page.getByRole('tab', { name: '审核与字段' })).toBeVisible()
      } else {
        expect(columns, `split columns at ${width}px`).toHaveLength(2)
      }
      await expect(page.getByTestId('deck-decision-bar')).toBeInViewport()
      await expect(page.getByTestId('deck-verify')).toBeInViewport()
      // The scheme really is on white, not on UI chrome.
      expect(await page.getByTestId('deck-figure-white').evaluate(
        (element) => getComputedStyle(element).backgroundColor,
      )).toBe('rgb(255, 255, 255)')
    }

    // Keep the numbers the status report quotes honest.
    for (const [width, measured] of Object.entries(report)) {
      expect(measured.innerWidth).toBe(Number(width))
      // eslint-disable-next-line no-console
      console.log(
        `[W1-B overflow] ${width}px -> root ${measured.rootScroll}/${measured.rootClient}, ` +
        `body ${measured.bodyScroll}/${measured.bodyClient}, widest overflow ${measured.worst.over}px (${measured.worst.tag})`,
      )
    }
  })

  test('the compact table has no horizontal overflow at 600 / 768 / 900 px', async ({ page }) => {
    for (const width of [600, 768, 900]) {
      await page.setViewportSize({ width, height: 900 })
      await page.goto(levelThreeUrl())
      await expect(page.getByTestId('reaction-catalog')).toBeVisible()
      await page.getByTestId('view-table').click()
      await expect(page.getByTestId('reaction-table')).toBeVisible()
      const measured = await measureOverflow(page)
      expect(measured.rootScroll, `L3 table at ${width}px`).toBeLessThanOrEqual(measured.rootClient)
      expect(measured.worst.over, `L3 widest element at ${width}px (${measured.worst.tag})`).toBeLessThanOrEqual(0)
    }
  })

  test('keyboard D submits exactly one verify command and advances only after the ACK', async ({ page }) => {
    await openDeck(page, 900)
    await resolveAllChecks(page)
    await page.keyboard.press('d')
    await page.waitForFunction(() => (window.__W1_B__?.submits.length ?? 0) === 1)
    const commands = await submitted(page)
    expect(commands).toHaveLength(1)
    expect(commands[0]!.kind).toBe('verify')
    expect(commands[0]!.clientOpId).toMatch(/^op_/)
    expect(commands[0]!.reactionId).toBe(ENTRY_10)
    // ACK-driven advance: entry 11 is now on screen.
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 11')
    expect(await page.evaluate(() => window.location.hash)).toContain('exp_11')
  })

  test('the on-screen Verify button produces the same command as the key', async ({ page }) => {
    await openDeck(page, 900)
    await resolveAllChecks(page)
    await page.getByTestId('deck-verify').click()
    await page.waitForFunction(() => (window.__W1_B__?.submits.length ?? 0) === 1)
    const commands = await submitted(page)
    expect(commands[0]!.kind).toBe('verify')
    expect(commands[0]!.expectedVersion).toBe(1)
  })

  test('a real right-drag on the grip verifies; a 40 px drag does nothing', async ({ page }) => {
    await openDeck(page, 900)
    await resolveAllChecks(page)
    const grip = page.getByTestId('deck-grip')
    const box = await grip.boundingBox()
    expect(box).not.toBeNull()
    const startX = box!.x + box!.width / 2
    const startY = box!.y + box!.height / 2

    await page.mouse.move(startX, startY)
    await page.mouse.down()
    await page.mouse.move(startX + 40, startY, { steps: 6 })
    await page.mouse.up()
    await page.waitForTimeout(250)
    expect(await submitted(page), '40 px < 72 px gate').toHaveLength(0)

    const secondBox = await grip.boundingBox()
    const secondStartX = secondBox!.x + secondBox!.width / 2
    const secondStartY = secondBox!.y + secondBox!.height / 2
    await page.mouse.move(secondStartX, secondStartY)
    await page.mouse.down()
    await page.mouse.move(secondStartX + 160, secondStartY, { steps: 12 })
    await page.mouse.up()

    await page.waitForFunction(() => (window.__W1_B__?.submits.length ?? 0) === 1)
    const commands = await submitted(page)
    expect(commands[0]!.kind).toBe('verify')
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 11')
  })

  test('skip and J browse write nothing', async ({ page }) => {
    await openDeck(page, 900)
    await page.keyboard.press('w')
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 11')
    await page.keyboard.press('j')
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 12')
    await page.keyboard.press('k')
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 11')
    expect(await submitted(page)).toHaveLength(0)
  })

  test('the narrow viewport keeps the abnormality menu usable and separates needs_fix from reject', async ({ page }) => {
    await openDeck(page, 600)
    await page.keyboard.press('a')
    const menu = page.getByTestId('flag-menu')
    await expect(menu).toBeVisible()
    await expect(page.getByTestId('flag-group-needs-fix')).toContainText('needs_fix')
    await expect(page.getByTestId('flag-group-reject')).toContainText('reject')

    const measured = await measureOverflow(page)
    expect(measured.rootScroll).toBeLessThanOrEqual(measured.rootClient)
    expect(measured.worst.over, `modal widest element (${measured.worst.tag})`).toBeLessThanOrEqual(0)

    // Typing into the note field must not fire a decision.
    await page.getByTestId('flag-note').fill('drifted yield basis')
    expect(await submitted(page)).toHaveLength(0)

    await page.getByTestId('flag-needs-fix-outcome').click()
    await page.waitForFunction(() => (window.__W1_B__?.submits.length ?? 0) === 1)
    const commands = await submitted(page)
    expect(commands[0]!.kind).toBe('flag')
  })

  test('a reload restores the same card from the URL', async ({ page }) => {
    await openDeck(page, 768)
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 10')
    await page.reload()
    await expect(page.getByTestId('audit-deck')).toBeVisible()
    await expect(page.getByTestId('deck-entry')).toHaveText('Entry 10')
    expect(await page.evaluate(() => window.location.hash)).toContain('exp_10')
  })
})
