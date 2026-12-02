#!/usr/bin/env node
/**
 * Build the Chromium harness (`harness.html`) into `.e2e-dist/`.
 *
 * A production build — not a dev server — because Indigo is loaded through
 * `new Worker(new URL('indigoWorker-…js', import.meta.url))`: only a real bundle
 * rewrites that URL next to the emitted `.wasm` asset, which is exactly the
 * deployment shape the gate must cover.
 *
 * Run: node tests/w2_editor_e2e/build-e2e.mjs
 */
import { fileURLToPath } from 'node:url'
import path from 'node:path'
import react from '@vitejs/plugin-react'
import { build } from 'vite'

const here = fileURLToPath(new URL('.', import.meta.url))
export const e2eDist = path.join(here, '.e2e-dist')

export async function buildHarness() {
  await build({
    root: here,
    configFile: false,
    logLevel: 'warn',
    plugins: [react()],
    build: {
      outDir: e2eDist,
      emptyOutDir: true,
      sourcemap: false,
      rollupOptions: { input: path.join(here, 'harness.html') },
    },
  })
  return e2eDist
}

const isMain = process.argv[1] !== undefined && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  try {
    const out = await buildHarness()
    process.stdout.write(`harness built -> ${out}\n`)
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.stack ?? error.message : String(error)}\n`)
    process.exit(1)
  }
}
