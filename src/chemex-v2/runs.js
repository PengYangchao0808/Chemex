/**
 * ChemEx v2 DSH bridge — run resolution shared by the history and export paths.
 *
 * A V1 run id alone is not unique across papers, so a bare `runId` is resolved
 * through the store index and any ambiguity is reported instead of guessed.
 */

import { fail } from '../schema.js'
import { safeSegment } from './paths.js'

/**
 * @param {{store: object, paperId?: string, runId: string}} options
 * @returns {{paperId: string, runId: string}}
 */
export function resolveRun({ store, paperId, runId } = {}) {
  if (!store) throw fail('storage_unavailable', 'the review store is not available')
  if (typeof runId !== 'string' || runId === '') throw fail('invalid_input', 'runId is required')

  if (paperId !== undefined && paperId !== null && paperId !== '') {
    const resolvedPaperId = safeSegment(paperId, 'paperId')
    if (store.listRevisions(resolvedPaperId, runId).length === 0) {
      throw fail('run_not_found', `no reviewed package for ${resolvedPaperId}/${runId}`, { paperId: resolvedPaperId, runId })
    }
    return { paperId: resolvedPaperId, runId }
  }

  const candidates = [...new Set(store.listIndex().filter(entry => entry.runId === runId).map(entry => entry.paperId))]
  if (candidates.length === 1) return { paperId: candidates[0], runId }
  if (candidates.length === 0) throw fail('run_not_found', `no stored package carries runId '${runId}'`, { runId })
  throw fail('ambiguous_run', `runId '${runId}' exists for ${candidates.length} papers; pass paperId`, { runId, candidates })
}

/** Latest stored package for one run, or a precise `package_not_found`. */
export function latestPackage({ store, paperId, runId }) {
  const resolved = resolveRun({ store, paperId, runId })
  const pkg = store.getLatest(resolved.paperId, resolved.runId)
  if (!pkg) throw fail('package_not_found', `no stored package for ${resolved.paperId}/${resolved.runId}`, resolved)
  return { ...resolved, package: pkg }
}
