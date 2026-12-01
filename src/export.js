/**
 * Export formats for reviewed ChemData packages.
 *
 * Every export writes a `manifest.json` carrying paperId, runId, revision and
 * the sha256 of every produced file (contract invariant 6), so any exported row
 * resolves to exactly one reviewed version.
 *
 * The xlsx format runs `src/xlsx_export.py` through the host Python gateway. If
 * the interpreter or openpyxl is missing it writes the CSV fallbacks instead
 * and returns a structured `xlsx_unavailable` error; it never fabricates an
 * .xlsx file.
 */

import { createHash } from 'node:crypto'
import { mkdir, readFile, rename, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { dirname, isAbsolute, join, relative, resolve } from 'node:path'
import { assertValid, clone, fail, loadContracts } from './schema.js'

export const EXPORT_FORMATS = Object.freeze(['review-package', 'experiments', 'ml-dataset', 'rph', 'xlsx'])

const sha256 = buffer => createHash('sha256').update(buffer).digest('hex')

function cell(value) {
  if (value === null || value === undefined) return ''
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (typeof value === 'object') return JSON.stringify(value)
  return String(value)
}

/** RFC 4180 CSV row. */
function csvRow(values) {
  return values
    .map(value => {
      const text = cell(value)
      return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
    })
    .join(',')
}

function toCsv(header, rows) {
  return [csvRow(header), ...rows.map(row => csvRow(row.map((_, index) => (header[index] === undefined ? '' : row[index]))))].join('\r\n') + '\r\n'
}

function toJsonl(rows) {
  return rows.map(row => JSON.stringify(row)).join('\n') + (rows.length ? '\n' : '')
}

async function writeAtomic(path, content) {
  await mkdir(dirname(path), { recursive: true })
  const temp = `${path}.tmp-${process.pid}-${Date.now()}`
  await writeFile(temp, content)
  await rename(temp, path)
}

function measure(row) {
  if (!row || typeof row !== 'object') return { raw: null, value: null, operator: null, unit: null }
  return {
    raw: row.raw ?? null,
    value: row.value ?? null,
    operator: row.operator ?? null,
    unit: row.unit ?? null,
  }
}

function conditionsOf(experiment) {
  const conditions = experiment.conditions || {}
  return {
    temperature: measure(conditions.temperature),
    time: measure(conditions.time),
    solvent: clone(conditions.solvent || []),
    atmosphere: conditions.atmosphere ?? null,
    concentration: measure(conditions.concentration),
    equivalents: clone(conditions.equivalents || []),
    catalyst: clone(conditions.catalyst || []),
    additive: clone(conditions.additive || []),
    scale: measure(conditions.scale),
    other: clone(conditions.other || {}),
  }
}

/** One flat, typed row per outcome for ML training. */
function mlRows(pkg) {
  const outcomesByExperiment = new Map()
  for (const outcome of pkg.outcomes) {
    const list = outcomesByExperiment.get(outcome.experimentId) || []
    list.push(outcome)
    outcomesByExperiment.set(outcome.experimentId, list)
  }
  const header = [
    'paperId',
    'runId',
    'revision',
    'experimentId',
    'entryLabel',
    'templateId',
    'experimentStatus',
    'experimentRevision',
    'temperatureRaw',
    'temperatureValue',
    'temperatureOperator',
    'temperatureUnit',
    'timeRaw',
    'timeValue',
    'timeOperator',
    'timeUnit',
    'solvent',
    'concentrationRaw',
    'concentrationValue',
    'concentrationOperator',
    'concentrationUnit',
    'equivalents',
    'outcomeId',
    'outcomeRole',
    'outcomeStatus',
    'yieldRaw',
    'yieldValue',
    'yieldOperator',
    'yieldUnit',
    'yieldBasis',
    'yieldScope',
    'verified',
  ]
  const rows = []
  for (const experiment of pkg.experiments) {
    const conditions = experiment.conditions || {}
    const temperature = measure(conditions.temperature)
    const time = measure(conditions.time)
    const concentration = measure(conditions.concentration)
    const outcomes = outcomesByExperiment.get(experiment.experimentId) || [null]
    for (const outcome of outcomes) {
      const y = measure(outcome?.yield?.measure)
      rows.push({
        paperId: pkg.paperId,
        runId: pkg.runId,
        revision: pkg.revision,
        experimentId: experiment.experimentId,
        entryLabel: experiment.entryLabel,
        templateId: experiment.templateRef ?? null,
        experimentStatus: experiment.status,
        experimentRevision: experiment.revision,
        temperatureRaw: temperature.raw,
        temperatureValue: temperature.value,
        temperatureOperator: temperature.operator,
        temperatureUnit: temperature.unit,
        timeRaw: time.raw,
        timeValue: time.value,
        timeOperator: time.operator,
        timeUnit: time.unit,
        solvent: (conditions.solvent || []).map(item => item.name).filter(Boolean).join(' | '),
        concentrationRaw: concentration.raw,
        concentrationValue: concentration.value,
        concentrationOperator: concentration.operator,
        concentrationUnit: concentration.unit,
        equivalents: (conditions.equivalents || []).map(item => `${item.species}:${item.amount?.raw ?? ''}`).join(' | '),
        outcomeId: outcome?.outcomeId ?? null,
        outcomeRole: outcome?.role ?? null,
        outcomeStatus: outcome?.status ?? null,
        yieldRaw: y.raw,
        yieldValue: y.value,
        yieldOperator: y.operator,
        yieldUnit: y.unit,
        yieldBasis: outcome?.yield?.basis ?? null,
        yieldScope: outcome?.yield?.scope ?? null,
        verified: experiment.status === 'human_confirmed' && (outcome === null || outcome.status === 'human_confirmed'),
      })
    }
  }
  return { header, rows }
}

/** Experiment summary rows (one per experiment). */
function experimentRows(pkg) {
  const outcomesByExperiment = new Map()
  for (const outcome of pkg.outcomes) {
    const list = outcomesByExperiment.get(outcome.experimentId) || []
    list.push(outcome)
    outcomesByExperiment.set(outcome.experimentId, list)
  }
  const header = [
    'paperId',
    'runId',
    'revision',
    'experimentId',
    'entryLabel',
    'section',
    'templateId',
    'status',
    'experimentRevision',
    'outcomeIds',
    'yieldRaws',
    'evidenceRefs',
    'flags',
    'notes',
  ]
  const rows = pkg.experiments.map(experiment => {
    const outcomes = outcomesByExperiment.get(experiment.experimentId) || []
    return {
      paperId: pkg.paperId,
      runId: pkg.runId,
      revision: pkg.revision,
      experimentId: experiment.experimentId,
      entryLabel: experiment.entryLabel,
      section: experiment.section ?? null,
      templateId: experiment.templateRef ?? null,
      status: experiment.status,
      experimentRevision: experiment.revision,
      outcomeIds: outcomes.map(item => item.outcomeId).join(' '),
      yieldRaws: outcomes.map(item => item.yield?.raw ?? '').join(' | '),
      evidenceRefs: (experiment.evidenceRefs || []).join(' '),
      flags: (experiment.flags || []).join(' '),
      notes: experiment.notes ?? null,
    }
  })
  return { header, rows }
}

/** Paper-level RPH inputs: literature facts only, no mechanism fields. */
function rphRows(pkg) {
  const templateById = new Map(pkg.templates.map(template => [template.templateId, template]))
  const evidenceById = new Map(pkg.evidence.map(item => [item.evidenceId, item]))
  const outcomesByExperiment = new Map()
  for (const outcome of pkg.outcomes) {
    const list = outcomesByExperiment.get(outcome.experimentId) || []
    list.push(outcome)
    outcomesByExperiment.set(outcome.experimentId, list)
  }
  return pkg.experiments.map(experiment => {
    const template = experiment.templateRef ? templateById.get(experiment.templateRef) : undefined
    return {
      paperId: pkg.paperId,
      runId: pkg.runId,
      revision: pkg.revision,
      experimentId: experiment.experimentId,
      entryLabel: experiment.entryLabel,
      experimentStatus: experiment.status,
      template: template
        ? {
            templateId: template.templateId,
            label: template.label,
            revision: template.revision,
            reactionSmiles: template.reactionSmiles ?? null,
            reactants: (template.reactants || []).map(item => ({ name: item.name, smiles: item.smiles ?? null, role: item.role ?? null })),
            products: (template.products || []).map(item => ({ name: item.name, smiles: item.smiles ?? null, role: item.role ?? null })),
            sharedConditions: clone(template.sharedConditions || {}),
          }
        : null,
      conditions: conditionsOf(experiment),
      outcomes: (outcomesByExperiment.get(experiment.experimentId) || []).map(outcome => ({
        outcomeId: outcome.outcomeId,
        role: outcome.role,
        status: outcome.status,
        product: outcome.product ? clone(outcome.product) : null,
        yield: clone(outcome.yield || null),
      })),
      evidence: (experiment.evidenceRefs || []).map(ref => {
        const item = evidenceById.get(ref)
        return item ? { evidenceId: item.evidenceId, kind: item.kind, anchor: clone(item.anchor), quote: item.quote ?? null } : { evidenceId: ref }
      }),
    }
  })
}

/**
 * @param {{store: object, review: object, python: object, config: object, now?: () => string, logger?: object}} options
 */
export function createExporter({ store, review, python, config, now = () => new Date().toISOString(), logger }) {
  const xlsxScript = join(config.packageDir, 'src', 'xlsx_export.py')
  const exportsRoot = join(config.workspaceRoot, 'exports')

  /**
   * Resolve a requested export directory against `<workspaceRoot>/exports`.
   * Relative requests resolve under it; absolute requests must stay inside it.
   * Anything escaping (e.g. `../../etc`, an absolute temp dir) is rejected with
   * `path_outside_workspace`, so an RPC caller cannot write arbitrary paths.
   */
  function resolveOutDir(pkg, revision, outDir) {
    if (outDir === undefined || outDir === null || outDir === '') {
      return join(exportsRoot, pkg.paperId, pkg.runId, `r${revision}`)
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

  async function writeFiles(outDir, files) {
    const written = []
    for (const file of files) {
      await writeAtomic(join(outDir, file.name), file.content)
      const buffer = Buffer.isBuffer(file.content) ? file.content : Buffer.from(file.content, 'utf8')
      written.push({
        name: file.name,
        path: join(outDir, file.name),
        format: file.format,
        sha256: sha256(buffer),
        bytes: buffer.length,
        rows: file.rows ?? null,
      })
    }
    return written
  }

  function manifestFor(context, files) {
    return {
      paperId: context.paperId,
      runId: context.runId,
      revision: context.revision,
      generatedAt: context.generatedAt,
      generator: { name: 'dsh-plugin-chemdata', version: '0.1.0' },
      contract: 'review-package/0.1.0',
      files: files.map(file => ({
        name: file.name,
        path: file.path,
        sha256: file.sha256,
        bytes: file.bytes,
        format: file.format,
        rows: file.rows,
        paperId: context.paperId,
        runId: context.runId,
        revision: context.revision,
      })),
    }
  }

  async function recordJob(context, manifestPath, status, extra = {}) {
    const job = {
      id: `job_${context.generatedAt.replace(/[-:.]/g, '')}_${context.format}`,
      paperId: context.paperId,
      runId: context.runId,
      revision: context.revision,
      format: context.format,
      outDir: context.outDir,
      manifestPath,
      status,
      createdAt: context.generatedAt,
      ...extra,
    }
    try {
      await store.recordExportJob(job)
    } catch (error) {
      logger?.warn?.(`chemdata export: could not record export job: ${error.message}`)
    }
    return job
  }

  async function fallbackCsv({ outDir, pkg, base }) {
    const experiments = experimentRows(pkg)
    const dataset = mlRows(pkg)
    const files = [
      {
        name: `${base}.experiments.csv`,
        format: 'experiments',
        content: toCsv(experiments.header, experiments.rows.map(row => experiments.header.map(key => row[key]))),
        rows: experiments.rows.length,
      },
      {
        name: `${base}.ml-dataset.csv`,
        format: 'ml-dataset',
        content: toCsv(dataset.header, dataset.rows.map(row => dataset.header.map(key => row[key]))),
        rows: dataset.rows.length,
      },
    ]
    return await writeFiles(outDir, files)
  }

  async function exportXlsx({ outDir, pkg, base, generatedAt }) {
    const dataset = mlRows(pkg)
    const experiments = experimentRows(pkg)
    const inputPath = join(tmpdir(), `${base}-${process.pid}-${Date.now()}.xlsx-input.json`)
    const payload = {
      sheets: [
        {
          name: 'ml-dataset',
          rows: [dataset.header, ...dataset.rows.map(row => dataset.header.map(key => row[key]))],
        },
        {
          name: 'experiments',
          rows: [experiments.header, ...experiments.rows.map(row => experiments.header.map(key => row[key]))],
        },
      ],
      metadata: { paperId: pkg.paperId, runId: pkg.runId, revision: pkg.revision, generatedAt },
    }
    await writeAtomic(inputPath, `${JSON.stringify(payload)}\n`)
    const xlsxPath = join(outDir, `${base}.xlsx`)
    const result = await python.run(xlsxScript, ['--input', inputPath, '--out', xlsxPath], { timeoutMs: 60_000 })
    if (!result.ok) {
      const error = result.error
      return {
        ok: false,
        error: {
          code: 'xlsx_unavailable',
          message: `xlsx export unavailable: ${error.message}`,
          details: { pythonError: error, outDir },
        },
      }
    }
    return { ok: true, data: result.data, xlsxPath }
  }

  /**
   * Export one reviewed revision.
   * @param {{paperId: string, runId?: string, format: string, outDir?: string}} options
   */
  async function exportPackage({ paperId, format = 'review-package', runId, outDir } = {}) {
    if (!EXPORT_FORMATS.includes(format)) {
      throw fail('unsupported_format', `unknown export format '${format}'`, { format, supported: EXPORT_FORMATS })
    }
    const resolved = review.getPackage(paperId, runId)
    const pkg = resolved.package
    const revision = pkg.revision
    const generatedAt = now()
    const baseName = `${pkg.paperId}__${pkg.runId}__r${revision}`
    const targetDir = resolveOutDir(pkg, revision, outDir)
    await mkdir(targetDir, { recursive: true })

    const context = { paperId: pkg.paperId, runId: pkg.runId, revision, format, generatedAt, outDir: targetDir }
    let written = []
    let xlsxFailure

    switch (format) {
      case 'review-package': {
        assertValid(loadContracts().reviewPackage, pkg, 'export review-package')
        const content = `${JSON.stringify(pkg, null, 2)}\n`
        written = await writeFiles(targetDir, [
          { name: `${baseName}.review-package.json`, format, content, rows: pkg.experiments.length },
        ])
        break
      }
      case 'experiments': {
        const experiments = experimentRows(pkg)
        written = await writeFiles(targetDir, [
          {
            name: `${baseName}.experiments.jsonl`,
            format,
            content: toJsonl(experiments.rows),
            rows: experiments.rows.length,
          },
          {
            name: `${baseName}.experiments.csv`,
            format,
            content: toCsv(experiments.header, experiments.rows.map(row => experiments.header.map(key => row[key]))),
            rows: experiments.rows.length,
          },
        ])
        break
      }
      case 'ml-dataset': {
        const dataset = mlRows(pkg)
        written = await writeFiles(targetDir, [
          { name: `${baseName}.ml-dataset.jsonl`, format, content: toJsonl(dataset.rows), rows: dataset.rows.length },
          {
            name: `${baseName}.ml-dataset.csv`,
            format,
            content: toCsv(dataset.header, dataset.rows.map(row => dataset.header.map(key => row[key]))),
            rows: dataset.rows.length,
          },
        ])
        break
      }
      case 'rph': {
        const rows = rphRows(pkg)
        written = await writeFiles(targetDir, [{ name: `${baseName}.rph.jsonl`, format, content: toJsonl(rows), rows: rows.length }])
        break
      }
      case 'xlsx': {
        const attempt = await exportXlsx({ outDir: targetDir, pkg, base: baseName, generatedAt })
        if (attempt.ok) {
          written = await writeFiles(targetDir, [
            {
              name: `${baseName}.xlsx`,
              format,
              content: await readFile(attempt.xlsxPath),
              rows: pkg.experiments.length,
            },
          ])
        } else {
          xlsxFailure = attempt.error
          written = await fallbackCsv({ outDir: targetDir, pkg, base: baseName })
        }
        break
      }
      default:
        throw fail('unsupported_format', `unknown export format '${format}'`, { format })
    }

    const manifest = manifestFor(context, written)
    const manifestPath = join(targetDir, 'manifest.json')
    await writeAtomic(manifestPath, `${JSON.stringify(manifest, null, 2)}\n`)
    const status = xlsxFailure ? 'failed' : 'completed'
    const job = await recordJob(context, manifestPath, status, { error: xlsxFailure || null })

    if (xlsxFailure) {
      return {
        ok: false,
        error: { ...xlsxFailure, details: { ...xlsxFailure.details, outDir: targetDir, fallbackFiles: written.map(file => file.path), manifestPath } },
        manifestPath,
        manifest,
        files: written,
        job,
      }
    }
    return { ok: true, format, paperId: pkg.paperId, runId: pkg.runId, revision, outDir: targetDir, manifestPath, manifest, files: written, job }
  }

  return { exportPackage, formats: EXPORT_FORMATS }
}
