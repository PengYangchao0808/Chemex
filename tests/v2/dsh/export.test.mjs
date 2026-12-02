/**
 * W1-C slice 3 — reviewed export (src/chemex-v2/export.js).
 *
 * Acceptance: the export goes through the existing V1 exporter, every sha256 in
 * the manifest matches the real file bytes, and `verifiedOnly` really removes
 * records that no human confirmed.
 */

import test from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { REPO_ROOT, makeServices } from '../../helpers/fixtures.js'
import { projectToLegacyPackage, buildSidecar } from '../../../src/chemex-v2/project.js'
import { exportReviewedRun, filterVerifiedPackage, verifyExportFiles } from '../../../src/chemex-v2/export.js'
import { sha256File } from '../../../src/chemex-v2/paths.js'

const V2_FIXTURES = join(REPO_ROOT, 'contracts', 'v2', 'fixtures')
const readJson = name => JSON.parse(readFileSync(join(V2_FIXTURES, name), 'utf8'))

const synPaper = readJson('synthetic-main-si.paper.json')
const synReactions = readJson('synthetic-main-si.reactions.json').reactions
const p05Paper = readJson('p05.paper.json')
const p05Reactions = readJson('p05.reactions.json').reactions

const RUN = 'SYN-run-01'

function synPackage() {
  return projectToLegacyPackage({ paper: synPaper, reactions: synReactions, runId: RUN })
}

function p05Package() {
  return projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1' })
}

/** Store a package and return the whole service set (temp workspace per call). */
async function seeded(pkg) {
  const services = makeServices()
  // The synthetic projection carries an already-decided record, so it is stored
  // through the human path (an agent write may not introduce a confirmation).
  await services.store.putRevision(pkg, { actor: 'human' })
  return services
}

function jsonl(path) {
  return readFileSync(path, 'utf8')
    .trim()
    .split('\n')
    .filter(Boolean)
    .map(line => JSON.parse(line))
}

test('a full run export matches every manifest digest against the real file bytes', async () => {
  const services = await seeded(synPackage())
  const result = await exportReviewedRun({
    store: services.store,
    exporter: services.exporter,
    config: services.config,
    runId: RUN,
    format: 'ml-dataset',
  })

  assert.equal(result.ok, true)
  assert.equal(result.verifiedOnly, false)
  assert.equal(result.projection, null)
  assert.equal(result.files.length, 2)
  for (const file of result.files) {
    assert.equal(file.sha256, sha256File(file.path), `manifest sha256 must equal the bytes of ${file.name}`)
    assert.ok(existsSync(file.path))
  }
  assert.equal(result.bridgeManifest.v1Manifest.sha256, sha256File(result.manifestPath))
  assert.equal(result.bridgeManifest.files.length, 2)

  // The bridge manifest on disk is the same document the tool reported.
  const onDisk = JSON.parse(readFileSync(result.bridgeManifestPath, 'utf8'))
  assert.deepEqual(onDisk.files.map(file => file.sha256), result.files.map(file => file.sha256))

  const rows = jsonl(result.files[0].path)
  assert.equal(rows.length, 2)
  assert.deepEqual(rows.map(row => row.experimentId), ['exp_s01', 'exp_s02'])
  assert.deepEqual(rows.map(row => row.verified), [true, false])
})

test('verifiedOnly drops every record a human did not confirm', async () => {
  const services = await seeded(synPackage())
  const full = await exportReviewedRun({
    store: services.store,
    exporter: services.exporter,
    config: services.config,
    runId: RUN,
    format: 'ml-dataset',
  })
  const filtered = await exportReviewedRun({
    store: services.store,
    exporter: services.exporter,
    config: services.config,
    runId: RUN,
    format: 'ml-dataset',
    verifiedOnly: true,
  })

  assert.equal(filtered.ok, true)
  assert.equal(filtered.verifiedOnly, true)
  assert.deepEqual(filtered.projection, {
    verifiedOnly: true,
    keptExperiments: 1,
    keptOutcomes: 1,
    droppedExperiments: 1,
    droppedOutcomes: 1,
    droppedEvidence: 1,
  })
  assert.notEqual(filtered.outDir, full.outDir, 'the verified projection must not overwrite the stored revision export')
  assert.ok(filtered.outDir.endsWith('r1-verified'))

  const rows = jsonl(filtered.files[0].path)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].experimentId, 'exp_s01')
  assert.equal(rows[0].verified, true)
  assert.equal(rows[0].outcomeStatus, 'human_confirmed')

  for (const file of filtered.files) assert.equal(file.sha256, sha256File(file.path))
  assert.equal(filtered.manifest.files[0].rows, 1)
})

test('verifiedOnly RPH rows keep the real downstream shape and exclude unconfirmed experiments', async () => {
  const services = await seeded(synPackage())
  const result = await exportReviewedRun({
    store: services.store,
    exporter: services.exporter,
    config: services.config,
    runId: RUN,
    format: 'rph',
    verifiedOnly: true,
  })

  const rows = jsonl(result.files[0].path)
  assert.equal(rows.length, 1)
  assert.equal(rows[0].experimentId, 'exp_s01')
  assert.equal(rows[0].experimentStatus, 'human_confirmed')
  assert.ok(Array.isArray(rows[0].outcomes))
  assert.ok(Array.isArray(rows[0].evidence))
  assert.equal(rows[0].conditions.temperature.raw, '25')
  assert.equal(rows[0].conditions.temperature.unit, '°C')
  assert.equal(rows.some(row => row.experimentId === 'exp_s02'), false)
})

test('verifiedOnly on a run with no confirmations exports an empty, honest dataset', async () => {
  const services = await seeded(p05Package())
  const result = await exportReviewedRun({
    store: services.store,
    exporter: services.exporter,
    config: services.config,
    paperId: 'p05',
    runId: 'B02-p05-r1',
    format: 'ml-dataset',
    verifiedOnly: true,
  })

  assert.equal(result.ok, true)
  assert.equal(result.projection.keptExperiments, 0)
  assert.equal(result.projection.droppedExperiments, 6)
  assert.equal(jsonl(result.files[0].path).length, 0)
  assert.equal(result.manifest.files[0].rows, 0)
  assert.ok(existsSync(result.manifestPath))
})

test('the sidecar is written next to the export and its digest is in the bridge manifest', async () => {
  const services = await seeded(synPackage())
  const pkg = synPackage()
  const sidecar = buildSidecar({ paper: synPaper, reactions: synReactions, legacyPackage: pkg })

  const result = await exportReviewedRun({
    store: services.store,
    exporter: services.exporter,
    config: services.config,
    runId: RUN,
    format: 'review-package',
    verifiedOnly: true,
    sidecar,
  })

  assert.equal(result.sidecar.name, 'sidecar.json')
  assert.equal(result.sidecar.entries, 2)
  assert.equal(result.sidecar.sha256, sha256File(join(result.outDir, 'sidecar.json')))
  assert.equal(result.bridgeManifest.sidecar.sha256, result.sidecar.sha256)
  const payload = JSON.parse(readFileSync(join(result.outDir, 'sidecar.json'), 'utf8'))
  assert.deepEqual(Object.keys(payload).sort(), ['exp_s01', 'tpl_syn_alanine'])
  assert.equal(payload.exp_s02, undefined, 'unconfirmed sidecar provenance must not be exported')

  // The exported V1 package itself is the verified projection (one experiment).
  const exported = JSON.parse(readFileSync(result.files[0].path, 'utf8'))
  assert.equal(exported.experiments.length, 1)
  assert.equal(exported.experiments[0].experimentId, 'exp_s01')
})

test('digest verification is real: a tampered export file fails the check', async () => {
  const services = await seeded(synPackage())
  const result = await exportReviewedRun({
    store: services.store,
    exporter: services.exporter,
    config: services.config,
    runId: RUN,
    format: 'ml-dataset',
  })

  const target = result.files.find(file => file.name.endsWith('.csv'))
  writeFileSync(target.path, '\ntampered\n', 'utf8')

  assert.throws(
    () => verifyExportFiles(result.manifest),
    error => error.code === 'checksum_mismatch' && error.details.name === target.name,
  )
})

test('a bad run id or unsupported format is a precise, structured error', async () => {
  const services = await seeded(synPackage())
  const base = { store: services.store, exporter: services.exporter, config: services.config }

  await assert.rejects(exportReviewedRun({ ...base, runId: 'no-such-run' }), error => error.code === 'run_not_found')
  await assert.rejects(exportReviewedRun({ ...base, runId: RUN, format: 'parquet' }), error => error.code === 'unsupported_format')
  await assert.rejects(
    exportReviewedRun({ ...base, runId: RUN, outDir: join(REPO_ROOT, 'benchmark', 'escaped-export') }),
    error => error.code === 'path_outside_workspace',
  )
})

test('filterVerifiedPackage keeps package-level declarations and drops unconfirmed records', () => {
  const pkg = p05Package()
  const filtered = filterVerifiedPackage(pkg)
  assert.equal(filtered.package.experiments.length, 0)
  assert.equal(filtered.package.outcomes.length, 0)
  assert.equal(filtered.package.evidence.length, 0)
  assert.ok(filtered.package.flags.some(flag => flag.code === 'SEED_ROW_ANCHOR'), 'package-level flags survive the filter')
  assert.equal(filtered.package.revision, pkg.revision)
  assert.equal(filtered.stats.droppedOutcomes, 6)
})
