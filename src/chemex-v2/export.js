/**
 * ChemEx v2 DSH bridge — reviewed export.
 *
 * Keeps D1: the V1 exporter (`src/export.js#createExporter`) stays the only
 * writer of the original export formats. This module adds two things on top:
 *
 *  1. an optional **verified-only projection** — the stored package is filtered to
 *     `human_confirmed` records *before* export, so 「已审」 keeps the V1 ML
 *     `verified` semantics;
 *  2. a **bridge manifest** (`reviewed-export.json`) whose sha256 values are
 *     re-read from the files on disk, for both the V1 manifest and the sidecar.
 */

import { statSync } from 'node:fs'
import { join } from 'node:path'
import { assertValid, fail, loadContracts } from '../schema.js'
import { createExporter, EXPORT_FORMATS } from '../export.js'
import { BRIDGE_GENERATOR, nowIso, sha256File, writeJsonAtomic } from './paths.js'
import { latestPackage } from './runs.js'

/** Recount of what a projection kept, for the manifest and the tool result. */
export function filterVerifiedPackage(pkg) {
  assertValid(loadContracts().reviewPackage, pkg, 'verified-only filter input')
  const experiments = (pkg.experiments || []).filter(item => item.status === 'human_confirmed')
  const experimentIds = new Set(experiments.map(item => item.experimentId))
  const outcomes = (pkg.outcomes || []).filter(item => item.status === 'human_confirmed' && experimentIds.has(item.experimentId))

  const evidenceIds = new Set()
  const flagIds = new Set()
  const templateIds = new Set()
  for (const experiment of experiments) {
    for (const id of experiment.evidenceRefs || []) evidenceIds.add(id)
    for (const id of experiment.flags || []) flagIds.add(id)
    if (experiment.templateRef) templateIds.add(experiment.templateRef)
  }
  for (const outcome of outcomes) {
    for (const id of outcome.evidenceRefs || []) evidenceIds.add(id)
  }

  const filtered = {
    ...pkg,
    experiments,
    outcomes,
    evidence: (pkg.evidence || []).filter(item => evidenceIds.has(item.evidenceId)),
    // Package-level flags stay: they declare contract-wide provenance such as
    // SEED_ROW_ANCHOR, which the written evidence may still require.
    flags: (pkg.flags || []).filter(flag => flagIds.has(flag.flagId) || flag.target?.kind === 'package'),
    templates: (pkg.templates || []).filter(item => templateIds.has(item.templateId)),
  }
  assertValid(loadContracts().reviewPackage, filtered, 'verified-only projection')

  return {
    package: filtered,
    stats: {
      verifiedOnly: true,
      keptExperiments: experiments.length,
      keptOutcomes: outcomes.length,
      droppedExperiments: (pkg.experiments || []).length - experiments.length,
      droppedOutcomes: (pkg.outcomes || []).length - outcomes.length,
      droppedEvidence: (pkg.evidence || []).length - filtered.evidence.length,
    },
  }
}

/**
 * Re-read every exported file and compare its bytes with the manifest digest.
 * A mismatch is a hard error, never a warning.
 */
export function verifyExportFiles(manifest) {
  if (manifest === null || typeof manifest !== 'object' || !Array.isArray(manifest.files)) {
    throw fail('invalid_input', 'manifest must be an object carrying a files array')
  }
  return manifest.files.map(file => {
    const onDisk = sha256File(file.path)
    if (onDisk !== file.sha256) {
      throw fail('checksum_mismatch', `exported file '${file.name}' does not match its manifest sha256`, {
        name: file.name,
        path: file.path,
        expected: file.sha256,
        actual: onDisk,
      })
    }
    return {
      name: file.name,
      path: file.path,
      sha256: onDisk,
      bytes: statSize(file.path),
      format: file.format ?? null,
      rows: file.rows ?? null,
      paperId: file.paperId ?? null,
      runId: file.runId ?? null,
      revision: file.revision ?? null,
    }
  })
}

function statSize(path) {
  return statSync(path).size
}

/**
 * Export one run through the existing exporter, optionally filtered to the
 * verified projection, and write a bridge manifest with on-disk digests.
 *
 * @param {{store: object, exporter: object, config?: object, python?: object,
 *          paperId?: string, runId: string, outDir?: string,
 *          verifiedOnly?: boolean, format?: string, sidecar?: object,
 *          now?: () => string}} options
 */
export async function exportReviewedRun({
  store,
  exporter,
  config,
  python,
  paperId,
  runId,
  outDir,
  verifiedOnly = false,
  format = 'review-package',
  sidecar,
  now = () => new Date().toISOString(),
} = {}) {
  if (!store) throw fail('storage_unavailable', 'the review store is not available')
  if (!exporter) throw fail('storage_unavailable', 'the exporter is not available')
  if (!EXPORT_FORMATS.includes(format)) {
    throw fail('unsupported_format', `unknown export format '${format}'`, { format, supported: EXPORT_FORMATS })
  }

  const latest = latestPackage({ store, paperId, runId })
  const stored = latest.package
  let projection = null
  let activeExporter = exporter
  let effectiveOutDir = outDir

  if (verifiedOnly) {
    projection = filterVerifiedPackage(stored)
    if (!config) throw fail('invalid_input', 'a verified-only export needs the workspace config to place the filtered package')
    if (format === 'xlsx' && !python) {
      throw fail('xlsx_unavailable', 'xlsx export needs the python runtime, which is not available', { format })
    }
    // The filtered package is not the stored revision, so it must never share the
    // stored revision's output directory (that would silently replace it).
    if (effectiveOutDir === undefined || effectiveOutDir === null || effectiveOutDir === '') {
      effectiveOutDir = join(config.workspaceRoot, 'exports', latest.paperId, latest.runId, `r${stored.revision}-verified`)
    }
    activeExporter = createExporter({
      store: { recordExportJob: async () => null },
      review: {
        getPackage: () => ({
          paperId: stored.paperId,
          runId: stored.runId,
          revision: stored.revision,
          package: projection.package,
        }),
      },
      python,
      config,
      now,
    })
  }

  const result = await activeExporter.exportPackage({ paperId: latest.paperId, runId: latest.runId, format, outDir: effectiveOutDir })
  const files = verifyExportFiles(result.manifest)
  const v1ManifestPath = result.manifestPath
  const outDirectory = result.outDir

  let sidecarInfo = null
  if (sidecar !== undefined && sidecar !== null) {
    let payload = sidecar.sidecar ?? sidecar
    if (typeof payload !== 'object' || Array.isArray(payload)) throw fail('invalid_input', 'sidecar must be an object keyed by V1 id')
    if (projection) {
      // The sidecar is provenance for the exported rows, not a second full
      // journal. Never leak unconfirmed experiments through this optional file.
      const retainedIds = new Set([
        ...projection.package.experiments.map(item => item.experimentId),
        ...projection.package.templates.map(item => item.templateId),
      ])
      payload = Object.fromEntries(Object.entries(payload).filter(([id]) => retainedIds.has(id)))
    }
    const path = join(outDirectory, 'sidecar.json')
    writeJsonAtomic(path, payload)
    sidecarInfo = {
      name: 'sidecar.json',
      path,
      sha256: sha256File(path),
      bytes: statSize(path),
      entries: Object.keys(payload).length,
      keyedBy: 'experimentId',
    }
  }

  const bridgeManifest = {
    generator: BRIDGE_GENERATOR,
    generatedAt: nowIso(now),
    paperId: latest.paperId,
    runId: latest.runId,
    sourceRevision: stored.revision,
    exportedRevision: result.revision ?? stored.revision,
    format,
    verifiedOnly: Boolean(verifiedOnly),
    projection: projection ? projection.stats : null,
    v1Manifest: { path: v1ManifestPath, sha256: sha256File(v1ManifestPath) },
    files,
    sidecar: sidecarInfo,
  }
  const bridgeManifestPath = writeJsonAtomic(join(outDirectory, 'reviewed-export.json'), bridgeManifest)

  return {
    ok: result.ok !== false,
    format,
    paperId: latest.paperId,
    runId: latest.runId,
    outDir: outDirectory,
    manifestPath: v1ManifestPath,
    manifest: result.manifest,
    bridgeManifestPath: bridgeManifestPath.path,
    bridgeManifest,
    files,
    sidecar: sidecarInfo,
    verifiedOnly: Boolean(verifiedOnly),
    projection: projection ? projection.stats : null,
    xlsxError: result.ok === false ? result.error : null,
  }
}
