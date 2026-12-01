import test from 'node:test'
import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { existsSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { makeEvent, makeServices, makeSmallPackage } from '../helpers/fixtures.js'

async function seeded(services) {
  const pkg = makeSmallPackage()
  await services.store.putRevision(pkg, { actor: 'agent' })
  return services
}

const sha256 = path => createHash('sha256').update(readFileSync(path)).digest('hex')

test('review-package export validates, writes a manifest, and its sha256 matches the file', async () => {
  const services = await seeded(makeServices())
  const result = await services.exporter.exportPackage({ paperId: 'p99', format: 'review-package' })

  assert.equal(result.ok, true)
  assert.equal(result.revision, 1)
  const manifest = JSON.parse(readFileSync(result.manifestPath, 'utf8'))
  assert.equal(manifest.paperId, 'p99')
  assert.equal(manifest.runId, 'B00-p99-r1')
  assert.equal(manifest.revision, 1)
  assert.equal(manifest.files.length, 1)
  const entry = manifest.files[0]
  assert.equal(entry.paperId, 'p99')
  assert.equal(entry.revision, 1)
  assert.equal(entry.sha256, sha256(entry.path))
  const exported = JSON.parse(readFileSync(entry.path, 'utf8'))
  assert.equal(exported.experiments.length, 1)
})

test('experiments export round-trips as JSONL with provenance columns', async () => {
  const services = await seeded(makeServices())
  const result = await services.exporter.exportPackage({ paperId: 'p99', format: 'experiments' })
  const jsonlFile = result.files.find(file => file.name.endsWith('.experiments.jsonl'))
  const rows = readFileSync(jsonlFile.path, 'utf8').trim().split('\n').map(line => JSON.parse(line))
  assert.equal(rows.length, 1)
  assert.equal(rows[0].experimentId, 'exp_1')
  assert.equal(rows[0].paperId, 'p99')
  assert.equal(rows[0].runId, 'B00-p99-r1')
  assert.equal(rows[0].revision, 1)
  assert.equal(rows[0].yieldRaws, '41%')
  assert.equal(jsonlFile.rows, 1)
})

test('ml-dataset export has typed condition/yield columns and status columns', async () => {
  const services = await seeded(makeServices())
  const result = await services.exporter.exportPackage({ paperId: 'p99', format: 'ml-dataset' })
  const csvFile = result.files.find(file => file.name.endsWith('.ml-dataset.csv'))
  const lines = readFileSync(csvFile.path, 'utf8').trim().split('\r\n')
  const header = lines[0].split(',')
  for (const column of ['paperId', 'runId', 'revision', 'temperatureValue', 'yieldValue', 'yieldOperator', 'experimentStatus', 'outcomeStatus', 'verified']) {
    assert.ok(header.includes(column), `missing column ${column}`)
  }
  const row = lines[1].split(',')
  assert.equal(row[header.indexOf('paperId')], 'p99')
  assert.equal(row[header.indexOf('temperatureValue')], '60')
  assert.equal(row[header.indexOf('yieldOperator')], '=')
  assert.equal(row[header.indexOf('verified')], 'false')
})

test('rph export contains literature facts only (no mechanism fields)', async () => {
  const services = await seeded(makeServices())
  const result = await services.exporter.exportPackage({ paperId: 'p99', format: 'rph' })
  const file = result.files[0]
  const row = JSON.parse(readFileSync(file.path, 'utf8').trim())
  assert.equal(row.paperId, 'p99')
  assert.equal(row.conditions.temperature.value, 60)
  assert.equal(row.outcomes[0].yield.measure.value, 41)
  const serialized = JSON.stringify(row).toLowerCase()
  for (const forbidden of ['mechanism', 'activation', 'pathway', 'transitionstate']) {
    assert.equal(serialized.includes(forbidden), false, `unexpected field ${forbidden}`)
  }
})

test('xlsx failure falls back to CSV with a structured xlsx_unavailable error', async () => {
  const services = await seeded(makeServices())
  const result = await services.exporter.exportPackage({ paperId: 'p99', format: 'xlsx' })
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'xlsx_unavailable')
  assert.ok(result.files.length >= 2)
  assert.ok(result.files.every(file => file.name.endsWith('.csv')))
  const manifest = JSON.parse(readFileSync(result.manifestPath, 'utf8'))
  assert.equal(manifest.files.length, result.files.length)
  for (const entry of manifest.files) assert.equal(entry.sha256, sha256(entry.path))
})

test('exportPackage refuses an outDir outside the workspace exports root', async () => {
  const services = await seeded(makeServices())
  const outside = join(tmpdir(), `chemdata-escape-${process.pid}`)
  await assert.rejects(
    () => services.exporter.exportPackage({ paperId: 'p99', format: 'review-package', outDir: outside }),
    error => error.code === 'path_outside_workspace',
  )
  assert.equal(existsSync(outside), false)

  await assert.rejects(
    () => services.exporter.exportPackage({ paperId: 'p99', format: 'review-package', outDir: '../../escape' }),
    error => error.code === 'path_outside_workspace',
  )
})

test('exportPackage accepts a relative outDir under the workspace exports root', async () => {
  const services = await seeded(makeServices())
  const result = await services.exporter.exportPackage({ paperId: 'p99', format: 'review-package', outDir: 'manual-run' })
  assert.equal(result.outDir, join(services.workspaceRoot, 'exports', 'manual-run'))
  assert.ok(existsSync(result.manifestPath))
})

test('an unknown export format is rejected', async () => {
  const services = await seeded(makeServices())
  await assert.rejects(() => services.exporter.exportPackage({ paperId: 'p99', format: 'docx' }), error => error.code === 'unsupported_format')
})

test('export jobs are recorded on the store', async () => {
  const services = await seeded(makeServices())
  await services.exporter.exportPackage({ paperId: 'p99', format: 'review-package' })
  const jobs = services.store.listExportJobs()
  assert.equal(jobs.length, 1)
  assert.equal(jobs[0].paperId, 'p99')
  assert.equal(jobs[0].format, 'review-package')
  assert.equal(jobs[0].status, 'completed')
  assert.ok(existsSync(join(services.workspaceRoot, 'exports', 'p99', 'B00-p99-r1', 'r1', 'manifest.json')))
})
