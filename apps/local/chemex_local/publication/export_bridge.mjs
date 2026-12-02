/**
 * W3-C export bridge: V2 snapshot -> W1-C V2→V1 projection -> V1 exporter.
 *
 * Invoked by `chemex_local.publication.export` with one JSON request file:
 *
 *   { format, workspaceRoot, outDir, packageDir, generatedAt, runId, revision,
 *     baselineSha256, paper, reactions }
 *
 * The exporter (src/export.js) owns the output file names, the row shaping and
 * `manifest.json`; this bridge only hands it the projected V1 ReviewPackage, so
 * the Python side never re-implements the V1 export contract.
 *
 * Prints exactly one JSON object on stdout: {ok:true, ...} or {ok:false, error}.
 * A non-zero exit always carries a JSON error too.
 */
import { readFileSync } from 'node:fs'
import { projectToLegacyPackage } from '../../../../src/chemex-v2/project.js'
import { createExporter } from '../../../../src/export.js'
import { createPython } from '../../../../src/python.js'

function serialise(error) {
  return {
    ok: false,
    error: {
      code: error?.code ?? 'export_failed',
      message: error?.message ?? String(error),
      details: error?.details ?? null,
    },
  }
}

async function main() {
  const request = JSON.parse(readFileSync(process.argv[2], 'utf8'))
  const legacyPackage = projectToLegacyPackage({
    paper: request.paper,
    reactions: request.reactions,
    runId: request.runId,
    baselineSha256: request.baselineSha256 ?? undefined,
    revision: request.revision,
    now: () => request.generatedAt,
  })
  const exporter = createExporter({
    store: { recordExportJob: async () => null },
    review: {
      getPackage: () => ({
        paperId: legacyPackage.paperId,
        runId: legacyPackage.runId,
        revision: legacyPackage.revision,
        package: legacyPackage,
      }),
    },
    python: createPython({
      config: { pythonPath: request.pythonExecutable },
      scriptsDir: request.packageDir,
      logger: { warn: () => {} },
    }),
    config: { packageDir: request.packageDir, workspaceRoot: request.workspaceRoot },
    now: () => request.generatedAt,
    logger: { warn: () => {} },
  })
  const result = await exporter.exportPackage({
    paperId: legacyPackage.paperId,
    runId: legacyPackage.runId,
    format: request.format,
    outDir: request.outDir,
  })
  if (!result.ok) return { ok: false, error: result.error }
  return {
    ok: true,
    format: request.format,
    paperId: legacyPackage.paperId,
    runId: legacyPackage.runId,
    revision: legacyPackage.revision,
    experiments: legacyPackage.experiments.length,
    outcomes: legacyPackage.outcomes.length,
    files: result.files,
    manifestPath: result.manifestPath,
    manifest: result.manifest,
  }
}

try {
  const payload = await main()
  process.stdout.write(`${JSON.stringify(payload)}\n`)
} catch (error) {
  process.stdout.write(`${JSON.stringify(serialise(error))}\n`)
  process.exitCode = 1
}
