/**
 * W1-C slice 2 — V2 → V1 compatibility bridge (src/chemex-v2/{project,map,history}.js).
 *
 * Acceptance: the real p05 set projects six records back into a package that the
 * frozen V1 contract accepts, only `verified` reaches 「已审」 semantics, and all
 * v2-only content is preserved in the hash-listed sidecar.
 */

import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { REPO_ROOT, makeServices, makeEvent } from '../../helpers/fixtures.js'
import { loadContracts, validate } from '../../../src/schema.js'
import { sha256File, sha256Json } from '../../../src/chemex-v2/paths.js'
import { buildSidecar, projectToLegacyPackage, writeProjection } from '../../../src/chemex-v2/project.js'
import { exportReviewHistory } from '../../../src/chemex-v2/history.js'

const V2_FIXTURES = join(REPO_ROOT, 'contracts', 'v2', 'fixtures')
const readJson = name => JSON.parse(readFileSync(join(V2_FIXTURES, name), 'utf8'))

const p05Paper = readJson('p05.paper.json')
const p05Reactions = readJson('p05.reactions.json').reactions
const synPaper = readJson('synthetic-main-si.paper.json')
const synReactions = readJson('synthetic-main-si.reactions.json').reactions

function assertV1Valid(pkg) {
  const result = validate(loadContracts().reviewPackage, pkg)
  assert.equal(result.valid, true, `package must satisfy the frozen V1 contract: ${JSON.stringify(result.errors.slice(0, 3))}`)
}

test('p05: six v2 reactions project back into a contract-valid six-entry V1 package', () => {
  const pkg = projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1' })

  assertV1Valid(pkg)
  assert.equal(pkg.schemaVersion, '0.1.0')
  assert.equal(pkg.paperId, 'p05')
  assert.equal(pkg.runId, 'B02-p05-r1')
  assert.equal(pkg.revision, 1)

  assert.equal(pkg.experiments.length, 6)
  assert.deepEqual(pkg.experiments.map(item => item.experimentId), ['exp_10', 'exp_11', 'exp_12', 'exp_13', 'exp_14', 'exp_15'])
  assert.deepEqual(pkg.experiments.map(item => item.entryLabel), ['10', '11', '12', '13', '14', '15'])

  // `pending` in v2 is *not* verified: it maps to imported/machine, never human_*.
  assert.deepEqual(pkg.experiments.map(item => item.status), Array(6).fill('imported'))
  assert.equal(pkg.outcomes.length, 6)
  assert.deepEqual(pkg.outcomes.map(item => item.status), Array(6).fill('machine'))

  // No invented V1 fields: p05 has no templates, no resolved structures, no ids beyond legacy.
  assert.deepEqual(pkg.templates, [])
  for (const experiment of pkg.experiments) {
    assert.equal(experiment.templateRef, undefined)
    assert.equal(experiment.paperId, 'p05')
  }
  for (const outcome of pkg.outcomes) assert.equal(outcome.product, undefined, 'unresolved v2 structures must not become V1 structure fields')

  // Conditions come through as reported measures only (never re-qualified).
  const first = p05Reactions[0]
  const temperature = first.conditions.temperature.value
  assert.equal(pkg.experiments[0].conditions.temperature.raw, temperature.raw)
  assert.equal(pkg.experiments[0].conditions.temperature.value, temperature.value)
  assert.equal(pkg.experiments[0].conditions.temperature.operator, temperature.operator)
  assert.equal(pkg.experiments[0].conditions.solvent[0].name, '1,2-Dichlorobenzene')

  // The seed-row anchors keep their real locator and force the SEED_ROW_ANCHOR declaration.
  const evidence = pkg.evidence.find(item => item.evidenceId === 'ev_row13')
  assert.deepEqual(evidence.anchor, {
    sheet: 'Sheet1',
    row: 13,
    cell: 'B13',
    sourcePath: 'data/[3+2]dataset-20261130.xlsx',
    entry: '10',
  })
  assert.ok(pkg.flags.some(flag => flag.code === 'SEED_ROW_ANCHOR'))
  assert.ok(pkg.provenance.modelId.includes('projection'), 'provenance must name the projection bridge, not a fake extraction model')
})

test('p05: the projected package passes the V1 store invariants and reads back with zero verified', async () => {
  const { store, review } = makeServices()
  const pkg = projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1' })

  const stored = await store.putRevision(pkg, { actor: 'agent' })
  assert.equal(stored.revision, 1)

  const resolved = review.getPackage('p05', 'B02-p05-r1')
  assert.equal(resolved.package.experiments.length, 6)
  assert.equal(resolved.stats.total, 6)
  assert.equal(resolved.stats.verified, 0, 'an unverified v2 run must not report verified records')
})

test('p05: the sidecar carries the v2-only content verbatim', () => {
  const pkg = projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1' })
  const sidecar = buildSidecar({ paper: p05Paper, reactions: p05Reactions, legacyPackage: pkg })

  assert.equal(sidecar.keyedBy, 'experimentId')
  assert.deepEqual(Object.keys(sidecar.sidecar), ['exp_10', 'exp_11', 'exp_12', 'exp_13', 'exp_14', 'exp_15'])
  assert.equal(sidecar.entryCount, 6)
  assert.equal(sidecar.sha256, sha256Json(sidecar.sidecar))

  const entry = sidecar.sidecar.exp_10
  assert.equal(entry.reaction_id, p05Reactions[0].reaction_id)
  assert.deepEqual(entry.selectivity[0].field, p05Reactions[0].outcomes[0].selectivity)
  assert.deepEqual(entry.extra_evidence[0].anchor, p05Reactions[0].evidence[0].anchor)
  assert.equal(entry.extra_evidence[0].quote, p05Reactions[0].evidence[0].quote)
  assert.deepEqual(entry.molblock_v3000, [], 'p05 has no resolved structures, so the sidecar must not invent molblocks')
  assert.deepEqual(entry.events, [])
})

test('verified v2 records map to human_confirmed and their molblocks/selectivity reach the sidecar', async () => {
  const pkg = projectToLegacyPackage({ paper: synPaper, reactions: synReactions, runId: 'SYN-run-01' })
  assertV1Valid(pkg)

  // No legacy tuple: ids are derived from the canonical reaction_id codec.
  assert.deepEqual(pkg.experiments.map(item => item.experimentId), ['exp_s01', 'exp_s02'])
  assert.deepEqual(pkg.experiments.map(item => item.status), ['human_confirmed', 'imported'])
  assert.equal(pkg.outcomes[0].status, 'human_confirmed')
  assert.equal(pkg.outcomes[1].status, 'machine')

  // The template exists in the v2 paper, so templateRef is real (not fabricated).
  assert.equal(pkg.templates.length, 1)
  assert.equal(pkg.experiments[0].templateRef, 'tpl_syn_alanine')

  // A resolved v2 structure is the only case that produces a V1 product species.
  const product = pkg.outcomes[0].product
  assert.equal(product.role, 'product')
  assert.equal(product.smiles, synReactions[0].products[0].structure.value.canonical_smiles)

  const sidecar = buildSidecar({ paper: synPaper, reactions: synReactions, legacyPackage: pkg })
  const entry = sidecar.sidecar.exp_s01
  assert.equal(entry.molblock_v3000.length, 2)
  assert.equal(entry.molblock_v3000[0].molblock_v3000, synReactions[0].reactants[0].structure.value.molblock_v3000)
  assert.equal(entry.molblock_v3000[0].role, 'substrate')
  assert.deepEqual(entry.selectivity[0].field, synReactions[0].outcomes[0].selectivity)
  assert.ok(sidecar.sidecar.tpl_syn_alanine, 'template molblocks have no V1 slot and must be addressable in the sidecar')
  assert.equal(sidecar.sidecar.tpl_syn_alanine.molblock_v3000[0].molblock_v3000, synPaper.templates[0].molblock_v3000)

  // Migration discipline: an *agent* write may never introduce a human confirmation
  // (V1 invariant 4), so replaying migrated human decisions needs the human path.
  const { store } = makeServices()
  await assert.rejects(store.putRevision(pkg, { actor: 'agent' }), error => error.code === 'agent_cannot_confirm')
  const stored = await store.putRevision(pkg, { actor: 'human' })
  assert.equal(stored.experiments[0].status, 'human_confirmed')
})

test('the projection refuses a mismatched baseline or run instead of silently re-labelling', () => {
  assert.throws(
    () => projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1', baselineSha256: 'f'.repeat(64) }),
    error => error.code === 'baseline_mismatch',
  )
  assert.throws(
    () => projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r2' }),
    error => error.code === 'invalid_input' && /does not match/.test(error.message),
  )
  const pkg = projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1' })
  const claimed = p05Reactions[0].legacy.baseline_sha256
  assert.equal(pkg.provenance.createdAt.endsWith('Z'), true)
  assert.equal(
    projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1', baselineSha256: claimed }).revision,
    1,
  )
})

test('writeProjection lists a sha256 per file that matches the bytes on disk', () => {
  const outDir = mkdtempSync(join(tmpdir(), 'chemex-projection-'))
  const pkg = projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1' })
  const sidecar = buildSidecar({ paper: p05Paper, reactions: p05Reactions, legacyPackage: pkg })

  const result = writeProjection({ outDir, legacyPackage: pkg, sidecar })

  assert.deepEqual(result.files.map(file => file.name), ['review-package.json', 'sidecar.json'])
  for (const file of result.files) {
    assert.equal(file.sha256, sha256File(join(outDir, file.name)), `manifest sha256 must match ${file.name}`)
  }
  assert.equal(result.manifest.sidecar.sha256, result.files[1].sha256)
  assert.equal(result.manifest.sidecar.entries, 6)
  assert.equal(result.manifest.projection.experiments, 6)
  assert.equal(JSON.parse(readFileSync(join(outDir, 'sidecar.json'), 'utf8')).exp_10.reaction_id, p05Reactions[0].reaction_id)
  assertV1Valid(JSON.parse(readFileSync(join(outDir, 'review-package.json'), 'utf8')))
})

test('exportReviewHistory exposes every revision and event of a run for the migrator', async () => {
  const { store } = makeServices()
  const pkg = projectToLegacyPackage({ paper: p05Paper, reactions: p05Reactions, runId: 'B02-p05-r1' })
  await store.putRevision(pkg, { actor: 'agent' })
  await store.appendEvent(
    makeEvent({
      paperId: 'p05',
      runId: 'B02-p05-r1',
      target: { kind: 'experiment', id: 'exp_10' },
    }),
  )

  const history = exportReviewHistory({ store, runId: 'B02-p05-r1' })
  assert.equal(history.contract, 'chemex-v2/review-history-migration/1.0.0')
  assert.equal(history.paper_id, 'p05')
  assert.equal(history.counts.revisions, 1)
  assert.equal(history.counts.events, 1)
  assert.equal(history.events[0].experiment_id, 'exp_10')
  assert.equal(history.events[0].operation_kind_hint, 'verify')
  assert.equal(history.events[0].actor.actor_id, 'chemist-1')
  assert.match(history.revisions[0].package_sha256, /^[a-f0-9]{64}$/)

  // A bare runId that matches nothing is a precise error, not an empty report.
  assert.throws(() => exportReviewHistory({ store, runId: 'no-such-run' }), error => error.code === 'run_not_found')
})
