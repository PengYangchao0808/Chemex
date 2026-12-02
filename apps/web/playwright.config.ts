import { defineConfig, devices } from '@playwright/test'

/**
 * Playwright e2e configuration for the ChemEx workbench.
 *
 * `vite preview` serves the production `dist/` build at
 * http://127.0.0.1:4173 (port fixed in vite.config.ts -> `preview`).
 * `pretest:e2e` builds `dist/` first, so `pnpm run test:e2e` is self-contained.
 *
 * The project uses the bundled Chromium channel (`channel: undefined`) because
 * no system Chrome is required: `pnpm run e2e:install` downloads the browser.
 * If the browser download is unavailable in an environment, the Wave gate falls
 * back to the Vitest suite (`pnpm run test`); that limitation is recorded in
 * docs/chemex-v2/status/W0-B.md instead of being silently skipped.
 */
const PREVIEW_PORT = 4173
const PREVIEW_URL = `http://127.0.0.1:${PREVIEW_PORT}`
const isCi = Boolean(process.env['CI'])

export default defineConfig({
  testDir: './tests',
  testMatch: ['**/*.spec.ts', '**/*.spec.tsx'],
  fullyParallel: true,
  forbidOnly: isCi,
  retries: isCi ? 2 : 0,
  workers: isCi ? 1 : undefined,
  reporter: isCi ? [['list'], ['html', { open: 'never', outputFolder: 'playwright-report' }]] : [['list']],
  timeout: 30_000,
  expect: { timeout: 5_000 },
  use: {
    baseURL: PREVIEW_URL,
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
    video: 'off',
  },
  projects: [
    {
      name: 'chromium',
      use: { ...devices['Desktop Chrome'], channel: undefined },
    },
  ],
  webServer: {
    // `--host 127.0.0.1` is required, not cosmetic: without it Vite preview
    // binds [::1] only on Windows and the URL probe below is refused.
    command: `vite preview --port ${PREVIEW_PORT} --strictPort --host 127.0.0.1`,
    url: PREVIEW_URL,
    reuseExistingServer: !isCi,
    timeout: 180_000,
    stdout: 'ignore',
    stderr: 'pipe',
  },
})
