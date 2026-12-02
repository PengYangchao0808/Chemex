#!/usr/bin/env node
/**
 * Wave 2 gate: build the chunk-separation probe and report where Indigo ended up.
 *
 * The real app build (`pnpm -C apps/web run build`) cannot answer this question
 * until `main.tsx` passes an `editorSlot` — the editor is not in the app graph
 * yet (see the integration request in docs/chemex-v2/status/W2-B.md). This probe
 * builds the *same* dynamic-import thunk and classifies every emitted file, so
 * the gate can assert mechanically that:
 *
 *   - the entry chunk stays small and carries no Indigo/ketcher reference,
 *   - ketcher-react/core/standalone land in async chunks,
 *   - the WASM is an emitted asset, not inlined JavaScript.
 *
 * Run: node tests/w2_editor_e2e/build-probe.mjs [--json]
 */
import { readdir, readFile, stat, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import react from '@vitejs/plugin-react'
import { build } from 'vite'

const here = fileURLToPath(new URL('.', import.meta.url))
const outDir = path.join(here, '.probe-dist')

/** Entry chunk = referenced directly by probe.html; everything else is async. */
async function readHtmlEntry(dir) {
  const html = await readFile(path.join(dir, 'probe.html'), 'utf8')
  const matches = [...html.matchAll(/src="\.?\/?(assets\/[^"]+\.js)"/g)].map((match) => match[1])
  return new Set(matches)
}

const INDIGO_MARKERS = ['indigo-ketcher', 'Indigo', 'wasmBinary', 'getIndigoWorker']

export async function buildProbe({ json = false } = {}) {
  await build({
    root: here,
    configFile: false,
    logLevel: 'warn',
    plugins: [react()],
    build: {
      outDir,
      emptyOutDir: true,
      sourcemap: false,
      rollupOptions: { input: path.join(here, 'probe.html') },
    },
  })

  const entryNames = await readHtmlEntry(outDir)
  const assetsDir = path.join(outDir, 'assets')
  const names = await readdir(assetsDir)
  const rows = []
  for (const name of names) {
    const full = path.join(assetsDir, name)
    const info = await stat(full)
    const isEntry = entryNames.has(`assets/${name}`) || entryNames.has(name)
    let hits = 0
    if (name.endsWith('.js')) {
      const source = await readFile(full, 'utf8')
      hits = INDIGO_MARKERS.reduce((sum, marker) => sum + (source.split(marker).length - 1), 0)
    }
    rows.push({
      name,
      bytes: info.size,
      kind: name.endsWith('.wasm') ? 'wasm' : isEntry ? 'entry' : 'async',
      indigo_markers: hits,
    })
  }
  rows.sort((left, right) => left.kind.localeCompare(right.kind) || right.bytes - left.bytes)

  const entry = rows.filter((row) => row.kind === 'entry')
  const wasm = rows.filter((row) => row.kind === 'wasm')
  const report = {
    generated_at: new Date().toISOString(),
    out_dir: outDir,
    entry_chunks: entry,
    wasm_assets: wasm,
    async_chunks: rows.filter((row) => row.kind === 'async'),
    checks: {
      entry_has_no_indigo: entry.every((row) => row.indigo_markers === 0),
      entry_is_small: entry.every((row) => row.bytes < 400 * 1024),
      wasm_is_separate_asset: wasm.length > 0,
      async_chunk_carries_ketcher: rows.some((row) => row.kind === 'async' && row.bytes > 1024 * 1024),
      wasm_not_inlined: rows.filter((row) => row.kind === 'async').every((row) => row.bytes < 9 * 1024 * 1024),
    },
  }
  await writeFile(path.join(outDir, 'chunk-report.json'), `${JSON.stringify(report, null, 2)}\n`, 'utf8')

  if (json) {
    process.stdout.write(`${JSON.stringify(report, null, 2)}\n`)
  } else {
    const lines = ['[w2-editor] chunk report']
    for (const row of rows) {
      lines.push(`  ${row.kind.padEnd(5)} ${row.name.padEnd(44)} ${(row.bytes / 1024).toFixed(1).padStart(9)} kB  indigo_markers=${row.indigo_markers}`)
    }
    for (const [name, passed] of Object.entries(report.checks)) {
      lines.push(`  check ${passed ? 'PASS' : 'FAIL'} ${name}`)
    }
    process.stdout.write(`${lines.join('\n')}\n`)
  }
  return report
}

const isMain = process.argv[1] !== undefined && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)
if (isMain) {
  try {
    const report = await buildProbe({ json: process.argv.includes('--json') })
    if (!Object.values(report.checks).every(Boolean)) {
      process.stderr.write('build-probe: chunk separation checks failed\n')
      process.exit(1)
    }
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.stack ?? error.message : String(error)}\n`)
    process.exit(1)
  }
}
