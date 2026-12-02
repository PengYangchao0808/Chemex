#!/usr/bin/env node
/**
 * Stage the Ketcher static resources into `apps/web/public/ketcher/`.
 *
 * Why this script exists: the editor is lazy-loaded, but Indigo (the structure
 * engine behind Ketcher) ships as WebAssembly. The WASM must be served as a
 * static file instead of being inlined into the first-screen JavaScript bundle,
 * otherwise opening the workbench downloads ~20 MB of chemistry runtime before
 * the reviewer sees a single card.
 *
 * Only `ketcher-standalone/dist/binaryWasm` is staged: that build refers to the
 * `.wasm` file by URL, whereas the package root entry inlines Indigo as base64
 * (21 MB of JavaScript). `ketcher-react` contributes its stylesheet.
 *
 * The script is idempotent: a file whose sha256 already matches the staged copy
 * is left untouched, so running it twice is a no-op. It prints a manifest
 * (versions + sha256 + bytes) and writes the same manifest next to the assets
 * for audits. `--check` verifies without writing and exits non-zero when stale.
 *
 * Usage:
 *   node scripts/stage-ketcher.mjs            # stage (default)
 *   node scripts/stage-ketcher.mjs --check    # verify, no writes
 *   node scripts/stage-ketcher.mjs --json     # print the manifest as JSON
 */
import { createHash } from 'node:crypto'
import { mkdir, readFile, readdir, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const KETCHER_PACKAGES = ['ketcher-react', 'ketcher-core', 'ketcher-standalone']

/** Which files under each package's `dist` directory become public assets. */
const SOURCES = [
  {
    pkg: 'ketcher-standalone',
    dir: 'dist/binaryWasm',
    match: (name) => name.endsWith('.wasm') || /^indigoWorker-[0-9a-f]+\.js$/.test(name),
  },
  {
    pkg: 'ketcher-react',
    dir: 'dist',
    match: (name) => name === 'index.css',
  },
]

const sha256 = (buffer) => createHash('sha256').update(buffer).digest('hex')

/** Minimal package.json reader that never fails hard on a missing field. */
async function readPackageVersion(webRoot, name) {
  const file = path.join(webRoot, 'node_modules', name, 'package.json')
  const raw = await readFile(file, 'utf8')
  const parsed = JSON.parse(raw)
  return String(parsed.version)
}

async function listSourceFiles(webRoot) {
  const files = []
  for (const source of SOURCES) {
    const dir = path.join(webRoot, 'node_modules', source.pkg, source.dir)
    let entries
    try {
      entries = await readdir(dir, { withFileTypes: true })
    } catch (error) {
      throw new Error(
        `stage-ketcher: cannot read ${path.relative(webRoot, dir)} (${error.code ?? error}). ` +
        'Run `pnpm -C apps/web add ketcher-react@3.21.0 ketcher-core@3.21.0 ketcher-standalone@3.21.0 --ignore-scripts` first.',
      )
    }
    for (const entry of entries) {
      if (!entry.isFile() || !source.match(entry.name)) continue
      files.push({ pkg: source.pkg, from: path.join(dir, entry.name), name: entry.name })
    }
  }
  return files
}

/**
 * Stage (or, with `--check`, verify) the Ketcher assets.
 * @param {{ webRoot?: string; check?: boolean; write?: boolean }} [options]
 * @returns {Promise<{ ok: boolean; files: Array<{name: string; pkg: string; bytes: number; sha256: string; state: string}>; versions: Record<string,string>; target: string }>}
 */
export async function stageKetcher(options = {}) {
  const webRoot = options.webRoot ?? path.resolve(fileURLToPath(import.meta.url), '../..')
  const checking = options.check === true
  const targetDir = path.join(webRoot, 'public', 'ketcher')

  const versions = {}
  for (const name of KETCHER_PACKAGES) versions[name] = await readPackageVersion(webRoot, name)

  const sources = await listSourceFiles(webRoot)
  if (sources.length === 0) throw new Error('stage-ketcher: no Ketcher assets matched — package layout changed?')

  if (!checking) await mkdir(targetDir, { recursive: true })

  const files = []
  for (const source of sources) {
    const buffer = await readFile(source.from)
    const digest = sha256(buffer)
    const destination = path.join(targetDir, source.name)
    let state = checking ? 'missing' : 'copied'
    try {
      const existing = await readFile(destination)
      if (sha256(existing) === digest) state = 'unchanged'
    } catch {
      state = checking ? 'missing' : 'copied'
    }
    if (!checking && state === 'copied') await writeFile(destination, buffer)
    files.push({ name: source.name, pkg: source.pkg, bytes: buffer.byteLength, sha256: digest, state })
  }

  const manifest = {
    schema: 'chemex.ketcher-assets/1',
    generated_at: new Date().toISOString(),
    versions,
    variant: 'ketcher-standalone/dist/binaryWasm',
    files: files.map((file) => ({
      name: file.name,
      package: file.pkg,
      bytes: file.bytes,
      sha256: file.sha256,
    })),
    total_bytes: files.reduce((sum, file) => sum + file.bytes, 0),
  }

  let ok = true
  if (checking) {
    ok = files.every((file) => file.state === 'unchanged')
  } else {
    await writeFile(path.join(targetDir, 'manifest.json'), `${JSON.stringify(manifest, null, 2)}\n`, 'utf8')
  }
  files.sort((left, right) => left.name.localeCompare(right.name))
  return { ok, files, versions, target: targetDir }
}

function formatReport(result) {
  const lines = []
  lines.push(`ketcher assets -> ${result.target}`)
  lines.push(`  versions: ${KETCHER_PACKAGES.map((name) => `${name}@${result.versions[name]}`).join(', ')}`)
  for (const file of result.files) {
    lines.push(`  [${file.state}] ${file.name} ${(file.bytes / 1024).toFixed(1)} kB sha256=${file.sha256.slice(0, 16)}`)
  }
  const total = result.files.reduce((sum, file) => sum + file.bytes, 0)
  lines.push(`  ${result.files.length} files, ${(total / 1024 / 1024).toFixed(2)} MB`)
  return lines.join('\n')
}

const isMain = process.argv[1] !== undefined &&
  path.resolve(process.argv[1]) === path.resolve(fileURLToPath(import.meta.url))

if (isMain) {
  const check = process.argv.includes('--check')
  const json = process.argv.includes('--json')
  try {
    const result = await stageKetcher({ check })
    if (json) process.stdout.write(`${JSON.stringify({ ok: result.ok, versions: result.versions, files: result.files.map(({ state, ...rest }) => ({ ...rest, state })) }, null, 2)}\n`)
    else process.stdout.write(`${formatReport(result)}\n`)
    if (!result.ok) {
      process.stderr.write('stage-ketcher: staged assets are stale; run `node scripts/stage-ketcher.mjs`.\n')
      process.exit(1)
    }
  } catch (error) {
    process.stderr.write(`${error instanceof Error ? error.message : String(error)}\n`)
    process.exit(1)
  }
}
