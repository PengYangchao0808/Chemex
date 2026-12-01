import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { assertValid, contractsDir, loadContracts, validate } from '../../src/schema.js'
import { loadDemoPackage, makeSmallPackage, REPO_ROOT } from '../helpers/fixtures.js'

const contracts = loadContracts()

test('demo p05 review package validates against the frozen contract', () => {
  const result = validate(contracts.reviewPackage, loadDemoPackage())
  assert.equal(result.valid, true, JSON.stringify(result.errors))
})

test('a generated package validates and round-trips through JSON', () => {
  const pkg = makeSmallPackage()
  assert.equal(validate(contracts.reviewPackage, pkg).valid, true)
  assert.equal(validate(contracts.reviewPackage, JSON.parse(JSON.stringify(pkg))).valid, true)
})

test('missing required field is rejected with its path', () => {
  const pkg = makeSmallPackage()
  delete pkg.provenance
  const result = validate(contracts.reviewPackage, pkg)
  assert.equal(result.valid, false)
  assert.ok(result.errors.some(error => error.path === '/provenance' && /required/.test(error.message)))
})

test('additionalProperties:false rejects an unknown field', () => {
  const pkg = makeSmallPackage()
  pkg.experiments[0].unexpected = true
  const result = validate(contracts.reviewPackage, pkg)
  assert.equal(result.valid, false)
  assert.ok(result.errors.some(error => /additional property/.test(error.message)))
})

test('enum violations are rejected', () => {
  const pkg = makeSmallPackage()
  pkg.experiments[0].status = 'confirmed'
  const result = validate(contracts.reviewPackage, pkg)
  assert.equal(result.valid, false)
  assert.ok(result.errors.some(error => error.path.endsWith('/status') && /must be one of/.test(error.message)))
})

test('evidence anchor accepts a page-less structured locator (sheet) but not an empty anchor', () => {
  const pkg = makeSmallPackage()
  pkg.evidence[0].anchor = { sheet: 'Sheet1' }
  assert.equal(validate(contracts.reviewPackage, pkg).valid, true)

  const broken = makeSmallPackage()
  broken.evidence[0].anchor = { bbox: [0, 0, 1, 1] }
  const result = validate(contracts.reviewPackage, broken)
  assert.equal(result.valid, false)
  assert.ok(result.errors.some(error => /matches none/.test(error.message)))
})

test('date-time provenance format is enforced', () => {
  const pkg = makeSmallPackage()
  pkg.provenance.createdAt = '30/11/2026'
  const result = validate(contracts.reviewPackage, pkg)
  assert.equal(result.valid, false)
  assert.ok(result.errors.some(error => /RFC 3339/.test(error.message)))
})

test('review-event id pattern and actor enum are enforced', () => {
  const base = {
    schemaVersion: '0.1.0',
    eventId: 'evt_ok_1',
    paperId: 'p99',
    runId: 'B00-p99-r1',
    reviewRevision: 1,
    target: { kind: 'experiment', id: 'exp_1' },
    action: 'confirm',
    actor: 'human',
    createdAt: '2026-11-30T00:00:00Z',
  }
  assert.equal(validate(contracts.reviewEvent, base).valid, true)
  assert.equal(validate(contracts.reviewEvent, { ...base, eventId: 'bad-id' }).valid, false)
  assert.equal(validate(contracts.reviewEvent, { ...base, actor: 'robot' }).valid, false)
})

test('task-spec contract accepts a valid spec and rejects a bad output contract', () => {
  const spec = {
    schemaVersion: '0.1.0',
    taskId: 'task_p05_demo',
    kind: 'extract_paper',
    goal: 'Extract p05 entries into one ReviewPackage.',
    paperId: 'p05',
    inputs: [{ role: 'table', path: 'workbook.xlsx', sha256: 'a'.repeat(64) }],
    constraints: { requireEvidence: true, allowNetwork: false },
    output: { contract: 'review-package/0.1.0' },
  }
  assert.equal(validate(contracts.taskSpec, spec).valid, true)
  const broken = { ...spec, output: { contract: 'review-package/9.9.9' } }
  assert.equal(validate(contracts.taskSpec, broken).valid, false)
})

test('assertValid throws with a precise contract error', () => {
  assert.throws(() => assertValid(contracts.reviewPackage, { schemaVersion: '0.1.0' }, 'review-package'), /required field is missing/)
})

test('the frozen contracts ship beside the package entry (any checkout name)', () => {
  // Derive the expectation from package.json, not from the checkout directory
  // name, so a renamed clone or a tarball extraction still passes.
  const manifest = JSON.parse(readFileSync(join(REPO_ROOT, 'package.json'), 'utf8'))
  assert.equal(manifest.name, 'dsh-plugin-chemdata')
  assert.equal(manifest.exports['.'], './index.js')
  assert.equal(contractsDir.replace(/[\\/]+$/, ''), join(REPO_ROOT, 'contracts'))
  assert.ok(contracts.reviewPackage.$id.startsWith('chemdata://schemas/'))
})
