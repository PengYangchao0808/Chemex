/**
 * Wave 2 gate: the first-screen bundle must not contain Ketcher or Indigo.
 *
 * The real app build cannot answer this until `main.tsx` wires an `editorSlot`
 * (integration request in docs/chemex-v2/status/W2-B.md), so this test builds the
 * probe entry — the same dynamic-import thunk the dialog uses — and inspects the
 * emitted files. It runs the probe itself when the report is missing, so
 * `pnpm run test -- tests/w2_editor` is self-contained.
 */
import { execFileSync } from 'node:child_process'
import { existsSync, readFileSync } from 'node:fs'
import path from 'node:path'
import { describe, expect, it } from 'vitest'

interface ChunkRow {
  name: string
  bytes: number
  kind: 'entry' | 'async' | 'wasm'
  indigo_markers: number
}

interface ChunkReport {
  entry_chunks: ChunkRow[]
  wasm_assets: ChunkRow[]
  async_chunks: ChunkRow[]
  checks: Record<string, boolean>
}

// `pnpm -C apps/web run test` starts Vitest with apps/web as the working
// directory, which is what the probe build needs as its root.
const webRoot = process.cwd()
const probeDir = path.join(webRoot, 'tests', 'w2_editor_e2e')
const reportPath = path.join(probeDir, '.probe-dist', 'chunk-report.json')

function readOrBuildReport(): ChunkReport {
  if (!existsSync(reportPath)) {
    execFileSync(process.execPath, [path.join(probeDir, 'build-probe.mjs')], {
      cwd: webRoot,
      stdio: 'inherit',
    })
  }
  if (!existsSync(reportPath)) throw new Error('build-probe did not produce .probe-dist/chunk-report.json')
  return JSON.parse(readFileSync(reportPath, 'utf8')) as ChunkReport
}

describe('ketcher chunk separation', () => {
  const report = readOrBuildReport()

  it('the entry chunk carries no Indigo reference and stays small', () => {
    expect(report.checks['entry_has_no_indigo']).toBe(true)
    expect(report.checks['entry_is_small']).toBe(true)
    expect(report.entry_chunks.length).toBeGreaterThan(0)
    for (const chunk of report.entry_chunks) {
      expect(chunk.indigo_markers).toBe(0)
      expect(chunk.bytes).toBeLessThan(400 * 1024)
    }
  })

  it('the Indigo WASM is an emitted asset, not inlined into JavaScript', () => {
    expect(report.checks['wasm_is_separate_asset']).toBe(true)
    expect(report.wasm_assets.length).toBeGreaterThan(0)
    const names = report.wasm_assets.map((asset) => asset.name)
    expect(names.some((name) => name.includes('indigo-ketcher'))).toBe(true)
    // The base64 `ketcher-standalone` entry would be one huge JS chunk; the
    // binaryWasm entry keeps the biggest async chunk well under it.
    expect(report.checks['wasm_not_inlined']).toBe(true)
  })

  it('ketcher-react / ketcher-core land in their own async chunks', () => {
    expect(report.checks['async_chunk_carries_ketcher']).toBe(true)
    const jsChunks = report.async_chunks.filter((chunk) => chunk.name.endsWith('.js'))
    expect(jsChunks.some((chunk) => chunk.indigo_markers > 0)).toBe(true)
  })
})
