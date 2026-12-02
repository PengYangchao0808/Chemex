/**
 * ChemEx v2 DSH bridge — inbox delivery.
 *
 * The DSH Host side owns machine extraction: it validates the ReviewPackage with
 * the frozen V1 contract and then hands the exact file bytes to the local
 * service by atomically dropping them into
 * `<workspace>/projects/<project>/papers/<paper>/inbox/<import_id>.json`
 * (TASKBOOK 3.1). The local watcher picks final files only, and replaying the
 * same bytes is a no-op, so a crashed or repeated delivery never duplicates work.
 *
 * `import_id` is deterministic — `sha256(project|paper|run|package_sha256)`
 * truncated to 32 hex — so two hosts delivering the same package agree on the
 * name without coordinating.
 */

import { existsSync, readFileSync, readdirSync } from 'node:fs'
import { join } from 'node:path'
import { ChemDataSchemaError, fail, loadContracts, validate } from '../schema.js'
import { DEFAULT_PROJECT_ID, safeSegment, sha256Bytes, writeAtomicFile } from './paths.js'

const IMPORT_ID_HEX = 32

/** Deterministic inbox file id for one package delivery. */
export function importIdFor({ projectId, paperId, runId, packageSha256 }) {
  const seed = `${safeSegment(projectId, 'projectId')}|${safeSegment(paperId, 'paperId')}|${safeSegment(runId, 'runId')}|${packageSha256}`
  return sha256Bytes(Buffer.from(seed, 'utf8')).slice(0, IMPORT_ID_HEX)
}

/** Absolute inbox directory for one paper. */
export function inboxDir({ workspace, projectId = DEFAULT_PROJECT_ID, paperId }) {
  if (typeof workspace !== 'string' || workspace === '') {
    throw fail('invalid_input', 'workspace must be a non-empty directory path')
  }
  return join(workspace, 'projects', safeSegment(projectId, 'projectId'), 'papers', safeSegment(paperId, 'paperId'), 'inbox')
}

function bufferOf({ packageJson, packageBytes }) {
  if (packageBytes !== undefined && packageBytes !== null) {
    if (typeof packageBytes === 'string') return Buffer.from(packageBytes, 'utf8')
    if (Buffer.isBuffer(packageBytes)) return packageBytes
    if (packageBytes instanceof Uint8Array) return Buffer.from(packageBytes)
    throw fail('invalid_input', 'packageBytes must be a string, Buffer or Uint8Array')
  }
  if (packageJson === undefined || packageJson === null) {
    throw fail('invalid_input', 'enqueueReviewPackage requires packageJson or packageBytes')
  }
  // Deterministic fallback: the same package object always yields the same bytes,
  // so the derived import_id is stable across processes.
  return Buffer.from(`${JSON.stringify(packageJson, null, 2)}\n`, 'utf8')
}

function validatedPackage({ packageJson, bytes }) {
  let pkg = packageJson
  if (pkg === undefined || pkg === null) {
    try {
      pkg = JSON.parse(bytes.toString('utf8'))
    } catch (error) {
      throw fail('invalid_input', `package bytes are not valid JSON: ${error.message}`)
    }
  }
  const result = validate(loadContracts().reviewPackage, pkg)
  if (!result.valid) throw new ChemDataSchemaError('review-package inbox', result.errors)
  return pkg
}

/**
 * Validate a ReviewPackage and deliver it to the local inbox.
 *
 * Validation happens before any filesystem write: a package that violates the
 * frozen contract never reaches the watcher.
 *
 * @param {{workspace: string, packageJson?: object, packageBytes?: Buffer|Uint8Array|string,
 *          projectId?: string}} options
 * @returns {{import_id: string, paper_id: string, run_id: string, state: 'enqueued'|'identical',
 *            path: string, package_sha256: string, bytes: number}}
 */
export function enqueueReviewPackage({ workspace, packageJson, packageBytes, projectId = DEFAULT_PROJECT_ID } = {}) {
  const bytes = bufferOf({ packageJson, packageBytes })
  const pkg = validatedPackage({ packageJson, bytes })
  const packageSha256 = sha256Bytes(bytes)
  const paperId = safeSegment(pkg.paperId, 'paperId')
  const runId = safeSegment(pkg.runId, 'runId')
  const importId = importIdFor({ projectId, paperId, runId, packageSha256 })
  const directory = inboxDir({ workspace, projectId, paperId })
  const target = join(directory, `${importId}.json`)

  if (existsSync(target)) {
    const existingSha256 = sha256Bytes(readFileSync(target))
    if (existingSha256 === packageSha256) {
      return {
        import_id: importId,
        paper_id: paperId,
        run_id: runId,
        state: 'identical',
        path: target,
        package_sha256: packageSha256,
        bytes: bytes.length,
      }
    }
    throw fail('import_id_collision', `inbox file ${importId}.json exists with different bytes`, {
      path: target,
      import_id: importId,
      existingSha256,
      packageSha256,
    })
  }

  writeAtomicFile(target, bytes, { tmpName: `.${importId}.tmp` })
  return {
    import_id: importId,
    paper_id: paperId,
    run_id: runId,
    state: 'enqueued',
    path: target,
    package_sha256: packageSha256,
    bytes: bytes.length,
  }
}

/**
 * List delivered inbox files for one paper (inbox convention used by the
 * watcher; dot-prefixed temp files are ignored by design).
 */
export function listInbox({ workspace, projectId = DEFAULT_PROJECT_ID, paperId }) {
  const directory = inboxDir({ workspace, projectId, paperId })
  if (!existsSync(directory)) return []
  return readdirSync(directory)
    .filter(name => name.endsWith('.json') && !name.startsWith('.'))
    .sort()
    .map(name => {
      const path = join(directory, name)
      return { name, path, import_id: name.slice(0, -'.json'.length), sha256: sha256Bytes(readFileSync(path)) }
    })
}
