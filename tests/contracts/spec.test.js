import test from 'node:test'
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { join } from 'node:path'
import { createDomainSpec } from '../../src/store.js'
import { REPO_ROOT } from '../helpers/fixtures.js'

/**
 * Regression guard for a live-only failure: DSH re-loads persisted records at
 * `storageDomain.open(spec)` with `spec.tables[name].valueSchema.parse(value)`.
 * An earlier version put the validator directly on the table declaration
 * (`tables[name].parse`), which every unit test passed because the in-memory
 * domain ignored the spec — but the real Host threw
 * `DomainError('invalid-record', "Cannot read properties of undefined
 * (reading 'parse')")` and the whole review store degraded to
 * `storage_unavailable`. These assertions pin the shape DSH actually reads.
 */

const DOMAIN_NAME = /^[a-z][a-z0-9_]*$/

test('storage spec matches the shape the installed Host dereferences', () => {
  const spec = createDomainSpec()
  assert.equal(spec.name, 'chemdata_review')
  assert.match(spec.name, DOMAIN_NAME)
  assert.equal(spec.version, 1)
  assert.equal(spec.layout, 'per-record')
  assert.ok(spec.tables && typeof spec.tables === 'object')
  const names = Object.keys(spec.tables)
  assert.ok(names.length > 0)
  for (const name of names) {
    assert.match(name, DOMAIN_NAME, `table '${name}' must match the domain name grammar`)
    const table = spec.tables[name]
    assert.equal(
      typeof table.parse,
      'undefined',
      `table '${name}' must not expose a top-level parse(); DSH reads valueSchema.parse`,
    )
    assert.equal(
      typeof table.valueSchema?.parse,
      'function',
      `table '${name}' must declare valueSchema.parse`,
    )
  }
})

test('every table valueSchema accepts a real persisted record', () => {
  const spec = createDomainSpec()
  const pkg = JSON.parse(
    readFileSync(join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json'), 'utf8'),
  )
  // Open-time validation runs over every stored record of the table; the package
  // table holds whole ReviewPackages, the rest hold plain JSON objects.
  const samples = {
    review_packages: pkg,
    review_events: { eventId: 'evt_probe', action: 'note' },
    packages_index: { paperId: 'p05', latestRevision: 1 },
    feedback_candidates: { candidateId: 'cand_probe' },
    export_jobs: { id: 'job_probe' },
  }
  for (const [name, value] of Object.entries(samples)) {
    const schema = spec.tables[name]?.valueSchema
    assert.ok(schema, `missing table '${name}'`)
    assert.doesNotThrow(() => schema.parse(value), `table '${name}' rejected a valid persisted record`)
  }
})

test('each table valueSchema rejects non-object records (fail-closed)', () => {
  const spec = createDomainSpec()
  for (const [name, table] of Object.entries(spec.tables)) {
    for (const bad of [null, 42, 'text', []]) {
      assert.throws(() => table.valueSchema.parse(bad), undefined, `table '${name}' accepted ${JSON.stringify(bad)}`)
    }
  }
})
