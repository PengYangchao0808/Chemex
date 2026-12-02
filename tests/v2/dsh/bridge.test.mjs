/**
 * W1-C slice 1 — inbox delivery (src/chemex-v2/queue.js).
 *
 * The DSH Host must be able to hand the real p05 package to the local watcher
 * with a deterministic id, twice without duplicating anything, and never at all
 * when the package violates the frozen V1 contract.
 */

import test from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { REPO_ROOT, makeServices } from '../../helpers/fixtures.js'
import { enqueueReviewPackage, importIdFor, inboxDir, listInbox } from '../../../src/chemex-v2/queue.js'
import { sha256Bytes } from '../../../src/chemex-v2/paths.js'
import { buildSidecar, projectToLegacyPackage, writeProjection } from '../../../src/chemex-v2/project.js'
import { createToolDefinitions } from '../../../src/tools.js'

const PROJECT_ID = 'proj_public_demo'
const P05_PATH = join(REPO_ROOT, 'contracts', 'v2', 'fixtures', 'p05.baseline.review-package.json')

function workspace() {
  return mkdtempSync(join(tmpdir(), 'chemex-inbox-'))
}

function p05() {
  const bytes = readFileSync(P05_PATH)
  return { bytes, pkg: JSON.parse(bytes.toString('utf8')) }
}

/** Every regular file under `dir`, relative to it (dot files included). */
function walk(dir, prefix = '') {
  const out = []
  for (const name of readdirSync(dir)) {
    const path = join(dir, name)
    const rel = prefix ? `${prefix}/${name}` : name
    if (statSync(path).isDirectory()) out.push(...walk(path, rel))
    else out.push(rel)
  }
  return out
}

test('the real p05 package is delivered to the inbox under a deterministic import id', () => {
  const ws = workspace()
  const { bytes, pkg } = p05()
  const packageSha256 = sha256Bytes(bytes)

  const result = enqueueReviewPackage({ workspace: ws, packageJson: pkg, packageBytes: bytes, projectId: PROJECT_ID })

  assert.equal(result.state, 'enqueued')
  assert.equal(result.paper_id, 'p05')
  assert.equal(result.run_id, pkg.runId)
  assert.equal(result.package_sha256, packageSha256)

  // The id is derived, not random: an independent computation must agree.
  assert.equal(result.import_id, importIdFor({ projectId: PROJECT_ID, paperId: 'p05', runId: pkg.runId, packageSha256 }))
  assert.equal(result.import_id.length, 32)
  assert.match(result.import_id, /^[a-f0-9]{32}$/)

  const expectedPath = join(ws, 'projects', PROJECT_ID, 'papers', 'p05', 'inbox', `${result.import_id}.json`)
  assert.equal(result.path, expectedPath)
  assert.ok(existsSync(expectedPath))

  // The delivered bytes are the validated package bytes, byte for byte.
  const delivered = readFileSync(expectedPath)
  assert.equal(sha256Bytes(delivered), packageSha256)
  assert.deepEqual(delivered, bytes)

  // Nested project/paper directories are created on demand.
  assert.ok(existsSync(join(ws, 'projects', PROJECT_ID, 'papers', 'p05')))
})

test('re-delivering identical bytes is idempotent: zero new files', () => {
  const ws = workspace()
  const { bytes, pkg } = p05()

  const first = enqueueReviewPackage({ workspace: ws, packageJson: pkg, packageBytes: bytes, projectId: PROJECT_ID })
  const before = walk(ws)
  const second = enqueueReviewPackage({ workspace: ws, packageJson: pkg, packageBytes: bytes, projectId: PROJECT_ID })

  assert.equal(second.state, 'identical')
  assert.equal(second.import_id, first.import_id)
  assert.equal(second.path, first.path)
  assert.deepEqual(walk(ws), before, 'a replay must not add, remove or rename any inbox file')
  assert.equal(listInbox({ workspace: ws, projectId: PROJECT_ID, paperId: 'p05' }).length, 1)
})

test('the import id is scoped by project, so another project gets its own delivery', () => {
  const ws = workspace()
  const { bytes, pkg } = p05()
  const a = enqueueReviewPackage({ workspace: ws, packageJson: pkg, packageBytes: bytes, projectId: 'proj_a' })
  const b = enqueueReviewPackage({ workspace: ws, packageJson: pkg, packageBytes: bytes, projectId: 'proj_b' })
  assert.notEqual(a.import_id, b.import_id)
  assert.equal(a.state, 'enqueued')
  assert.equal(b.state, 'enqueued')
  assert.ok(existsSync(join(ws, 'projects', 'proj_a', 'papers', 'p05', 'inbox', `${a.import_id}.json`)))
  assert.ok(existsSync(join(ws, 'projects', 'proj_b', 'papers', 'p05', 'inbox', `${b.import_id}.json`)))
})

test('a contract-invalid package is rejected before anything is written', () => {
  const ws = workspace()
  const { pkg } = p05()

  const broken = JSON.parse(JSON.stringify(pkg))
  delete broken.provenance
  assert.throws(
    () => enqueueReviewPackage({ workspace: ws, packageJson: broken, projectId: PROJECT_ID }),
    error => error.code === 'schema_invalid' && /provenance/.test(error.message),
  )

  const badStatus = JSON.parse(JSON.stringify(pkg))
  badStatus.experiments[0].status = 'approved'
  assert.throws(
    () => enqueueReviewPackage({ workspace: ws, packageJson: badStatus, projectId: PROJECT_ID }),
    error => error.code === 'schema_invalid' && /status/.test(error.message),
  )

  assert.equal(existsSync(join(ws, 'projects')), false, 'not even the project tree may be created for a rejected package')
})

test('delivery is atomic: no temp file survives, and a failed write leaves no debris', () => {
  const ws = workspace()
  const { bytes, pkg } = p05()
  const result = enqueueReviewPackage({ workspace: ws, packageJson: pkg, packageBytes: bytes, projectId: PROJECT_ID })

  const files = walk(ws)
  assert.deepEqual(files, [`papers/p05/inbox/${result.import_id}.json`].map(rel => `projects/${PROJECT_ID}/${rel}`))
  assert.equal(files.filter(name => name.includes('.tmp')).length, 0)

  // Force the atomic write to fail: the inbox path is occupied by a regular
  // file, so the directory cannot be created. No temp debris may survive.
  const blocked = workspace()
  mkdirSync(join(blocked, 'projects', PROJECT_ID, 'papers', 'p05'), { recursive: true })
  writeFileSync(inboxDir({ workspace: blocked, projectId: PROJECT_ID, paperId: 'p05' }), 'not a directory', 'utf8')
  assert.throws(
    () => enqueueReviewPackage({ workspace: blocked, packageJson: pkg, packageBytes: bytes, projectId: PROJECT_ID }),
    error => ['ENOTDIR', 'EEXIST', 'ENOENT'].includes(error.code),
  )
  assert.deepEqual(walk(blocked).filter(name => name.includes('.tmp')), [])
})

/* -------------------------------------------------------------------------- */
/* Slice 4 — the Host tools that use the bridge                                */
/* -------------------------------------------------------------------------- */

function hostTools() {
  const services = makeServices()
  const paths = {
    workspaceRoot: services.workspaceRoot,
    projectId: PROJECT_ID,
    packageDir: REPO_ROOT,
    scriptsDir: join(REPO_ROOT, 'skills', 'chemdata', 'scripts'),
  }
  const definitions = createToolDefinitions({
    config: services.config,
    python: services.python,
    store: services.store,
    review: services.review,
    feedback: services.feedback,
    exporter: services.exporter,
    storageState: { available: true, domain: 'chemdata_review', openError: null, attempts: 0 },
    paths,
    now: () => Date.now(),
  })
  return { ...services, paths, tools: new Map(definitions.map(definition => [definition.name, definition])) }
}

test('the Host tool set is the 11 V1 tools plus the two bridge tools', () => {
  const { tools } = hostTools()
  assert.equal(tools.size, 13)
  for (const name of ['chemdata_project_export', 'chemdata_export_reviewed']) assert.ok(tools.has(name), `${name} must be registered`)
})

test('chemdata_import delivers the real p05 package to the inbox, and a replay adds no file', async () => {
  const { tools, paths, store } = hostTools()
  const fixture = join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json')

  const first = await tools.get('chemdata_import').execute({ path: fixture }, {})
  assert.equal(first.ok, true)
  assert.equal(first.inboxError, null)
  assert.equal(first.inbox.state, 'enqueued')
  assert.equal(first.inbox.paper_id, 'p05')
  assert.ok(existsSync(first.inbox.path))
  assert.ok(first.inbox.path.startsWith(join(paths.workspaceRoot, 'projects', PROJECT_ID, 'papers', 'p05', 'inbox')))
  const inboxBefore = walk(join(paths.workspaceRoot, 'projects'))

  // The baseline is immutable, so the second import fails exactly as in V1 — and
  // it must not enqueue anything either.
  const second = await tools.get('chemdata_import').execute({ path: fixture }, {})
  assert.equal(second.ok, false)
  assert.equal(second.error.code, 'immutable_baseline')
  assert.deepEqual(walk(join(paths.workspaceRoot, 'projects')), inboxBefore)
  assert.equal(store.listRevisions('p05', first.runId).length, 1)
})

test('chemdata_import never delivers a package the store rejects', async () => {
  const { tools, paths } = hostTools()
  const fixture = JSON.parse(readFileSync(join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json'), 'utf8'))
  fixture.flags = fixture.flags.filter(flag => flag.code !== 'SEED_ROW_ANCHOR')
  const path = join(mkdtempSync(join(tmpdir(), 'chemex-unflagged-')), 'unflagged.json')
  writeFileSync(path, JSON.stringify(fixture, null, 2), 'utf8')

  const result = await tools.get('chemdata_import').execute({ path }, {})
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'seed_row_anchor_unflagged')
  assert.equal(existsSync(join(paths.workspaceRoot, 'projects')), false, 'a rejected package must never reach the inbox')
})

test('chemdata_project_export writes a contract-valid package, sidecar and matching manifest', async () => {
  const { tools, paths } = hostTools()
  const result = await tools.get('chemdata_project_export').execute(
    {
      paperFile: join(REPO_ROOT, 'contracts', 'v2', 'fixtures', 'p05.paper.json'),
      reactionsFile: join(REPO_ROOT, 'contracts', 'v2', 'fixtures', 'p05.reactions.json'),
      outDir: 'bridge/p05',
    },
    {},
  )

  assert.equal(result.ok, true)
  assert.equal(result.paperId, 'p05')
  assert.equal(result.runId, 'B02-p05-r1')
  assert.equal(result.experiments, 6)
  assert.equal(result.sidecar.entries, 6)
  assert.equal(result.outDir, join(paths.workspaceRoot, 'exports', 'bridge', 'p05'))
  for (const file of result.files) assert.equal(file.sha256, sha256Bytes(readFileSync(join(result.outDir, file.name))))
  const manifest = JSON.parse(readFileSync(result.manifestPath, 'utf8'))
  assert.equal(manifest.sidecar.entries, 6)
  assert.equal(manifest.projection.outcomes, 6)
})

test('project → import → export_reviewed round-trips through the existing V1 exporter', async () => {
  const { tools, paths } = hostTools()
  const paper = JSON.parse(readFileSync(join(REPO_ROOT, 'contracts', 'v2', 'fixtures', 'p05.paper.json'), 'utf8'))
  const reactions = JSON.parse(readFileSync(join(REPO_ROOT, 'contracts', 'v2', 'fixtures', 'p05.reactions.json'), 'utf8')).reactions

  // Write the projection, then import it through the normal Host tool.
  const pkg = projectToLegacyPackage({ paper, reactions, runId: 'B02-p05-r1' })
  const outDir = join(paths.workspaceRoot, 'staging')
  const written = writeProjection({ outDir, legacyPackage: pkg, sidecar: buildSidecar({ paper, reactions, legacyPackage: pkg }) })
  const imported = await tools.get('chemdata_import').execute({ path: join(written.outDir, 'review-package.json') }, {})
  assert.equal(imported.ok, true)
  assert.equal(imported.inbox.state, 'enqueued')

  const exported = await tools.get('chemdata_export_reviewed').execute({ runId: 'B02-p05-r1', format: 'ml-dataset' }, {})
  assert.equal(exported.ok, true)
  assert.equal(exported.verifiedOnly, false)
  for (const file of exported.files) assert.equal(file.sha256, sha256Bytes(readFileSync(join(exported.outDir, file.name))))
  assert.equal(exported.manifest.files[0].rows, 6)

  const verifiedOnly = await tools.get('chemdata_export_reviewed').execute(
    { runId: 'B02-p05-r1', format: 'ml-dataset', verifiedOnly: true },
    {},
  )
  assert.equal(verifiedOnly.ok, true)
  assert.equal(verifiedOnly.projection.keptExperiments, 0)
  assert.equal(verifiedOnly.manifest.files[0].rows, 0)
  assert.ok(existsSync(verifiedOnly.bridgeManifestPath))
})
