/**
 * ChemEx v2 DSH bridge — shared filesystem, id and hashing helpers.
 *
 * Every value that becomes a path segment is validated against the frozen V1 id
 * grammar first, so a `paper_id` such as `../../etc` can never escape the
 * workspace. Writes are atomic (temp file + rename, see D8) and every digest
 * uses the team-wide JCS/SHA-256 pair from `contracts/v2/runtime.mjs` (D5).
 */

import { createHash } from 'node:crypto'
import { mkdirSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { fail } from '../schema.js'
import { canonicalJson, sha256Hex as contractSha256Hex } from '../../contracts/v2/runtime.mjs'

/** Default project bucket used by the Host tools when the caller names none. */
export const DEFAULT_PROJECT_ID = 'proj_public_demo'

/** Generator identity recorded in every bridge manifest. */
export const BRIDGE_GENERATOR = Object.freeze({ name: 'chemex-v2-bridge', version: '0.2.0' })

/** Id grammar shared by `contracts/review-package.schema.json` and v2 ids. */
export const ID_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_.:-]*$/

export function sha256Bytes(bytes) {
  return createHash('sha256').update(bytes).digest('hex')
}

export function sha256File(path) {
  return sha256Bytes(readFileSync(path))
}

/** JCS-canonical digest of a JSON value — the team-wide convention (D5). */
export function sha256Json(value) {
  return contractSha256Hex(canonicalJson(value))
}

function toBuffer(bytes, label) {
  if (typeof bytes === 'string') return Buffer.from(bytes, 'utf8')
  if (Buffer.isBuffer(bytes)) return bytes
  if (bytes instanceof Uint8Array) return Buffer.from(bytes)
  throw fail('invalid_input', `${label} must be a string, Buffer or Uint8Array`, { type: typeof bytes })
}

/**
 * Validate one id before it is used as a path segment or file name.
 * `..`, `/`, `\` and empty values are all rejected by the grammar.
 */
export function safeSegment(value, label) {
  if (typeof value !== 'string' || value === '') {
    throw fail('invalid_input', `${label} must be a non-empty string`, { label, value })
  }
  if (!ID_PATTERN.test(value)) {
    throw fail('invalid_input', `${label} '${value}' is not a valid id (${ID_PATTERN.source})`, { label, value })
  }
  return value
}

/** RFC 3339 UTC timestamp, second precision (D8). */
export function nowIso(now) {
  const value = typeof now === 'function' ? now() : new Date().toISOString()
  return new Date(value).toISOString().replace(/\.\d{3}Z$/, 'Z')
}

/**
 * Write `bytes` to `path` atomically: parent directories, temp file, rename.
 * @returns {{path: string, sha256: string, bytes: number}}
 */
export function writeAtomicFile(path, bytes, options = {}) {
  const buffer = toBuffer(bytes, 'file content')
  mkdirSync(dirname(path), { recursive: true })
  const temporary = options.tmpName
    ? join(dirname(path), options.tmpName)
    : `${path}.${process.pid}.${Date.now()}.tmp`
  try {
    writeFileSync(temporary, buffer, { flag: 'w' })
    renameSync(temporary, path)
  } catch (error) {
    rmSync(temporary, { force: true })
    throw error
  }
  return { path, sha256: sha256Bytes(buffer), bytes: buffer.length }
}

/** Atomic JSON write (UTF-8, no BOM, trailing newline). */
export function writeJsonAtomic(path, value, options = {}) {
  return writeAtomicFile(path, `${JSON.stringify(value, null, 2)}\n`, options)
}

/** Read and parse a JSON file with a precise structured error. */
export function readJsonFile(path, label) {
  let text
  try {
    text = readFileSync(path, 'utf8')
  } catch (error) {
    throw fail('file_missing', `${label} not found: ${path}`, { path, cause: error.message })
  }
  try {
    return JSON.parse(text)
  } catch (error) {
    throw fail('invalid_input', `cannot parse ${label} at ${path} as JSON: ${error.message}`, { path })
  }
}

/**
 * Resolve an export directory. Relative requests land under
 * `<workspaceRoot>/exports`; absolute requests must stay inside it, so a caller
 * cannot write outside the workspace (same discipline as `src/export.js`).
 */
export function resolveExportDir({ workspaceRoot, outDir, paperId, runId, subdir = 'v2' }) {
  const exportsRoot = join(workspaceRoot, 'exports')
  if (outDir === undefined || outDir === null || outDir === '') {
    return join(exportsRoot, subdir, safeSegment(paperId, 'paperId'), safeSegment(runId, 'runId'))
  }
  if (typeof outDir !== 'string') throw fail('invalid_input', 'outDir must be a string path')
  const candidate = isAbsolute(outDir) ? resolve(outDir) : resolve(exportsRoot, outDir)
  const rel = relative(exportsRoot, candidate)
  if (rel !== '' && (rel.startsWith('..') || isAbsolute(rel))) {
    throw fail('path_outside_workspace', `export directory '${outDir}' must stay under ${exportsRoot}`, {
      requested: outDir,
      resolved: candidate,
      exportsRoot,
    })
  }
  return candidate
}
