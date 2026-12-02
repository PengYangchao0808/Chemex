import test from 'node:test'
import assert from 'node:assert/strict'
import { existsSync, mkdtempSync, readFileSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apply, Config, resolvePaths } from '../../src/index.js'
import { createMemoryDomain } from '../helpers/memory-domain.js'
import { REPO_ROOT } from '../helpers/fixtures.js'

// 11 V1 tools + 2 v2→v1 bridge tools added by W1-C (chemdata_project_export,
// chemdata_export_reviewed) = 13. See docs/chemex-v2/status/W1-C.md §4.
const EXPECTED_TOOLS = [
  'chemdata_chem',
  'chemdata_document',
  'chemdata_export',
  'chemdata_export_reviewed',
  'chemdata_feedback',
  'chemdata_import',
  'chemdata_normalize',
  'chemdata_ocsr',
  'chemdata_project_export',
  'chemdata_rgroup',
  'chemdata_render',
  'chemdata_review',
  'chemdata_task',
]

function makeCtx({ storage = true, connection = true, skills = true } = {}) {
  const registered = []
  const skillsRegistered = []
  const rpcChannels = []
  const temporaryDir = mkdtempSync(join(tmpdir(), 'chemdata-plugin-'))
  const warnings = []
  const services = {
    storage:
      storage && typeof storage === 'object'
        ? storage
        : {
            async open() {
              return createMemoryDomain()
            },
          },
    connection: {
      rpc: {
        handle(channel, handler) {
          rpcChannels.push({ channel, handler })
          return async () => {}
        },
      },
    },
    skills: {
      register(skill) {
        skillsRegistered.push(skill)
        return () => {}
      },
    },
  }
  const ctx = {
    logger: {
      warn(message) {
        warnings.push(String(message))
      },
      info() {},
      debug() {},
    },
    disposers: [],
    effect(fn) {
      const disposer = fn()
      ctx.disposers.push(disposer)
      return disposer
    },
    get(name) {
      if (name === 'storageDomain' && storage) return services.storage
      if (name === 'connection' && connection) return services.connection
      if (name === 'skills' && skills) return services.skills
      return undefined
    },
    tools: {
      register(definition) {
        registered.push(definition)
        return () => {}
      },
    },
  }
  return { ctx, registered, skillsRegistered, rpcChannels, warnings, temporaryDir }
}

const byName = registered => new Map(registered.map(definition => [definition.name, definition]))

/**
 * Facility mirroring the installed stack exactly:
 *  - domain-level `DomainError('already-open')` while the name is reserved,
 *  - json-backend plain Error (no `code`) while the Kv unit handle is live,
 *  - the name is freed only when `domain.close()` completes.
 */
function makeRealisticStorageFacility() {
  const reserved = new Set()
  const domains = new Map()
  let liveUnit = null
  let maxLive = 0
  let opens = 0
  return {
    state: { get maxLive() { return maxLive }, get opens() { return opens } },
    async open(spec) {
      if (reserved.has(spec.name)) {
        const error = new Error(`domain '${spec.name}' is already open`)
        error.name = 'DomainError'
        error.code = 'already-open'
        throw error
      }
      reserved.add(spec.name)
      try {
        if (liveUnit) throw new Error(`unit '${spec.name}' is already open; a unit has exactly one live handle`)
        liveUnit = { name: spec.name }
        const memory = createMemoryDomain(spec.name)
        const domain = {
          name: spec.name,
          table: tableName => memory.table(tableName),
          async close() {
            if (!domains.has(spec.name)) return
            domains.delete(spec.name)
            reserved.delete(spec.name)
            liveUnit = null
          },
        }
        domains.set(spec.name, domain)
        maxLive = Math.max(maxLive, liveUnit ? 1 : 0)
        opens += 1
        return domain
      } catch (error) {
        reserved.delete(spec.name)
        throw error
      }
    },
    get(name) {
      return domains.get(name)
    },
  }
}

test('Config applies defaults and rejects unknown keys', () => {
  const defaults = Config['~standard'].validate({})
  assert.equal(defaults.value.pythonPath, process.env.CHEMDATA_PYTHON || 'python')
  assert.equal(defaults.value.timeoutMs, 120_000)
  assert.equal(defaults.value.maxConcurrency, 4)
  assert.equal(defaults.value.ocsrEndpointEnv, 'CHEMDATA_OCSR_ENDPOINT')
  assert.equal(defaults.value.ocsrApiKeyEnv, 'CHEMDATA_OCSR_KEY')

  const unknown = Config['~standard'].validate({ nope: 1 })
  assert.ok(Array.isArray(unknown.issues))
  assert.equal(unknown.issues[0].path[0], 'nope')

  const badType = Config['~standard'].validate({ maxConcurrency: '4' })
  assert.ok(Array.isArray(badType.issues))
})

test('CHEMDATA_PYTHON overrides the default Python interpreter', async () => {
  const previous = process.env.CHEMDATA_PYTHON
  process.env.CHEMDATA_PYTHON = '/opt/chemdata/bin/python3'
  try {
    // Re-evaluate the module so the env-dependent default is computed again.
    const fresh = await import(`../../src/index.js?pythonEnv=${Date.now()}`)
    assert.equal(fresh.DEFAULT_PYTHON_PATH, '/opt/chemdata/bin/python3')
    assert.equal(fresh.Config['~standard'].validate({}).value.pythonPath, '/opt/chemdata/bin/python3')
  } finally {
    if (previous === undefined) delete process.env.CHEMDATA_PYTHON
    else process.env.CHEMDATA_PYTHON = previous
  }
})

test('resolvePaths keeps script resolution inside the package by default', () => {
  const paths = resolvePaths(Config['~standard'].validate({}).value)
  assert.equal(paths.packageDir, REPO_ROOT)
  assert.ok(paths.scriptsDir.endsWith(join('skills', 'chemdata', 'scripts')))
  assert.ok(paths.workspaceRoot.length > 0)
})

test('activation registers every tool, the skill, the RPC channel and opens storage', async () => {
  const { ctx, registered, skillsRegistered, rpcChannels } = makeCtx()
  const result = await apply(ctx, {})
  // Cordis inspects the resolved value of an async apply() as an effect disposer: anything
  // other than undefined/null/function fails activation with `TypeError: Invalid effect`.
  assert.equal(result, undefined, 'apply() must resolve to nothing')
  assert.deepEqual(registered.map(definition => definition.name).sort(), [...EXPECTED_TOOLS].sort())
  for (const definition of registered) {
    assert.equal(definition.parameters.type, 'object')
    assert.ok(definition.description.length > 10)
    assert.equal(typeof definition.execute, 'function')
    assert.equal(definition.output.schema.type, 'object')
    assert.equal(typeof definition.output.render, 'function')
  }
  const skillPath = join(REPO_ROOT, 'skills', 'chemdata', 'SKILL.md')
  if (existsSync(skillPath)) {
    assert.equal(skillsRegistered.length, 1)
    assert.equal(skillsRegistered[0].name, 'chemdata')
    assert.equal(skillsRegistered[0].source, 'bundled')
  } else {
    assert.ok(warnings.some(message => /SKILL\.md/.test(message)), 'missing skill must be reported precisely')
  }
  assert.deepEqual(rpcChannels.map(item => item.channel), ['/chemdata'])
})

test('activation survives a missing storage domain and tools answer storage_unavailable', async () => {
  const { ctx, registered } = makeCtx({ storage: false })
  const result = await apply(ctx, {})
  assert.equal(result, undefined)
  assert.equal(registered.length, EXPECTED_TOOLS.length)
  const definition = byName(registered).get('chemdata_review')
  const value = await definition.execute({ command: 'list' }, {})
  assert.equal(value.ok, false)
  assert.equal(value.error.code, 'storage_unavailable')
  assert.equal(value.error.details.openError.code, 'service_unavailable')
})

test('a storage open failure is captured in tool and RPC details', async () => {
  const failing = {
    async open() {
      const error = new Error("domain 'chemdata_review': record 'pkg_x' in table 'review_packages' failed schema validation")
      error.name = 'DomainError'
      error.code = 'invalid-record'
      throw error
    },
    get() {
      return undefined
    },
  }
  const { ctx, registered, warnings, rpcChannels } = makeCtx({ storage: failing })
  await apply(ctx, {})

  const value = await byName(registered).get('chemdata_review').execute({ command: 'list' }, {})
  assert.equal(value.ok, false)
  assert.equal(value.error.code, 'storage_unavailable')
  assert.equal(value.error.details.openError.code, 'invalid-record')
  assert.equal(value.error.details.openError.name, 'DomainError')
  assert.equal(value.error.details.attempts.length, 2)
  assert.match(value.error.details.openError.message, /failed schema validation/)

  assert.equal(rpcChannels.length, 1, 'the RPC channel is registered even when storage is down')
  const rpcResult = await rpcChannels[0].handler('review/stats', { paperId: 'p05' }, undefined, { principal: { kind: 'owner' } })
  assert.equal(rpcResult.ok, false)
  assert.equal(rpcResult.error.code, 'storage_unavailable')
  assert.equal(rpcResult.error.details.openError.code, 'invalid-record')
  assert.ok(warnings.some(message => /could not open the chemdata_review storage domain/.test(message)))
})

test('a stale already-open domain is recovered during activation', async () => {
  let live = null
  let opens = 0
  const facility = {
    async open() {
      opens += 1
      if (opens === 1) {
        live = {
          async close() {
            live = null
          },
        }
        const error = new Error("domain 'chemdata_review' is already open")
        error.name = 'DomainError'
        error.code = 'already-open'
        throw error
      }
      live = {
        async close() {
          live = null
        },
      }
      return createMemoryDomain()
    },
    get() {
      return live ?? undefined
    },
  }
  const { ctx, registered, warnings } = makeCtx({ storage: facility })
  await apply(ctx, {})
  const value = await byName(registered).get('chemdata_review').execute({ command: 'list' }, {})
  assert.equal(value.ok, true)
  assert.deepEqual(value.papers, [])
  assert.ok(warnings.some(message => /storage recovered after 1 failed open attempt/.test(message)))
})

test('a missing Python interpreter produces python_unavailable, never a fake result', async () => {
  const { ctx, registered } = makeCtx()
  await apply(ctx, { pythonPath: join(REPO_ROOT, 'definitely-missing-python.exe') })
  const chemistry = byName(registered).get('chemdata_chem')
  const value = await chemistry.execute({ command: 'validate', smiles: 'CCO' }, {})
  assert.equal(value.ok, false)
  assert.equal(value.error.code, 'python_unavailable')

  const render = byName(registered).get('chemdata_render')
  const rendered = await render.execute({ kind: 'molecule', smiles: 'CCO' }, {})
  assert.equal(rendered.ok, false)
  assert.equal(rendered.error.code, 'python_unavailable')
})

test('chemdata_import stores the demo package and chemdata_review reads it back', async () => {
  const { ctx, registered } = makeCtx()
  await apply(ctx, {})
  const tools = byName(registered)
  const fixture = join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json')

  const imported = await tools.get('chemdata_import').execute({ path: fixture }, {})
  assert.equal(imported.ok, true)
  assert.equal(imported.paperId, 'p05')
  assert.equal(imported.experiments, 6)
  assert.equal(imported.outcomes, 6)
  assert.equal(imported.evidence, 6)

  // W1-C: a validated import is also delivered to the local watcher inbox with a
  // deterministic import id. Replaying the same fixture is `identical`, so the
  // assertion accepts both states (the temp workspace survives between runs).
  assert.equal(imported.inboxError, null)
  assert.ok(['enqueued', 'identical'].includes(imported.inbox.state))
  assert.match(imported.inbox.path, /inbox[\\/][a-f0-9]{32}\.json$/)
  assert.equal(imported.inbox.import_id.length, 32)

  const list = await tools.get('chemdata_review').execute({ command: 'list' }, {})
  assert.equal(list.ok, true)
  assert.equal(list.papers.length, 1)
  assert.equal(list.papers[0].paperId, 'p05')
  assert.equal(list.papers[0].total, 6)
  assert.equal(list.papers[0].verified, 0)

  const stats = await tools.get('chemdata_review').execute({ command: 'stats', paperId: 'p05' }, {})
  assert.equal(stats.ok, true)
  assert.equal(stats.stats.total, 6)
  assert.equal(stats.stats.verifiedPerHour, null)

  const again = await tools.get('chemdata_import').execute({ path: fixture }, {})
  assert.equal(again.ok, false)
  assert.equal(again.error.code, 'immutable_baseline')
})

test('the agent review tool is read-only plus note: every data-changing action is human-only', async () => {
  const { ctx, registered } = makeCtx()
  await apply(ctx, {})
  const reviewTool = byName(registered).get('chemdata_review')
  const fixture = join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json')
  await byName(registered).get('chemdata_import').execute({ path: fixture }, {})

  const baseEvent = {
    schemaVersion: '0.1.0',
    eventId: 'evt_agent_1',
    paperId: 'p05',
    runId: 'B02-p05-r1',
    reviewRevision: 1,
    target: { kind: 'experiment', id: 'exp_10' },
    action: 'note',
    actor: 'agent',
    createdAt: '2026-11-30T00:00:00Z',
  }

  const humanAttempt = await reviewTool.execute({ command: 'apply', event: { ...baseEvent, actor: 'human', eventId: 'evt_agent_2' } }, {})
  assert.equal(humanAttempt.ok, false)
  assert.equal(humanAttempt.error.code, 'human_actor_required')

  // P1-A: no agent write path may touch stored data, not even "edit".
  const blocked = [
    { action: 'edit', after: { yield: { raw: '99%', measure: { raw: '99%', value: 99, operator: '=', unit: '%' } } } },
    { action: 'add', after: { kind: 'experiment', value: { experimentId: 'exp_x' } } },
    { action: 'delete', target: { kind: 'experiment', id: 'exp_10' } },
    { action: 'confirm' },
    { action: 'reject' },
    { action: 'defer' },
    { action: 'reopen', target: { kind: 'package', id: 'p05' } },
  ]
  for (const [index, probe] of blocked.entries()) {
    const result = await reviewTool.execute(
      { command: 'apply', event: { ...baseEvent, ...probe, eventId: `evt_agent_block_${index}` } },
      {},
    )
    assert.equal(result.ok, false, `agent ${probe.action} must not succeed`)
    assert.equal(result.error.code, 'human_only_action', `agent ${probe.action} code`)
    assert.match(result.error.message, /Review Workbench/)
  }

  const reopenAttempt = await reviewTool.execute({ command: 'reopen', paperId: 'p05', reason: 'test' }, {})
  assert.equal(reopenAttempt.ok, false)
  assert.equal(reopenAttempt.error.code, 'human_only_action')

  // The attempted yield rewrite never reached storage.
  const read = await reviewTool.execute({ command: 'get', paperId: 'p05' }, {})
  assert.equal(read.ok, true)
  assert.equal(read.package.experiments[0].status, 'imported')
  assert.equal(read.package.revision, 1)

  const noteAttempt = await reviewTool.execute({ command: 'apply', event: { ...baseEvent, eventId: 'evt_agent_4' } }, {})
  assert.equal(noteAttempt.ok, true)
  assert.equal(noteAttempt.createdRevision, null)
})

test('chemdata_import rejects a page-less anchor without the SEED_ROW_ANCHOR flag', async () => {
  const { ctx, registered, temporaryDir } = makeCtx()
  await apply(ctx, {})
  const tools = byName(registered)
  const fixture = JSON.parse(readFileSync(join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json'), 'utf8'))
  fixture.flags = fixture.flags.filter(flag => flag.code !== 'SEED_ROW_ANCHOR')
  const path = join(temporaryDir, 'unflagged.review-package.json')
  writeFileSync(path, JSON.stringify(fixture, null, 2), 'utf8')

  const result = await tools.get('chemdata_import').execute({ path }, {})
  assert.equal(result.ok, false)
  assert.equal(result.error.code, 'seed_row_anchor_unflagged')
  assert.equal(result.error.details.requiredFlag, 'SEED_ROW_ANCHOR')
})

test('chemdata_import accepts the real p05 fixture (it declares SEED_ROW_ANCHOR)', async () => {
  const { ctx, registered } = makeCtx()
  await apply(ctx, {})
  const path = join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json')
  const result = await byName(registered).get('chemdata_import').execute({ path }, {})
  assert.equal(result.ok, true)
  assert.equal(result.experiments, 6)

  // The public demo carries exactly these package-level flags; SEED_ROW_ANCHOR is what makes the
  // page-less (seed-row) anchors importable at all.
  const flags = JSON.parse(readFileSync(path, 'utf8')).flags.map(flag => flag.code).sort()
  assert.deepEqual(flags, [
    'CATALYST_ADDITIVE_ROLE_UNASSIGNED',
    'CONDITION_HEATING_MODE',
    'MISSING_EVIDENCE',
    'MISSING_YIELD_BASIS',
    'OUTCOME_NOT_REPORTED',
    'REAGENTS_UNPARSED',
    'SEED_ROW_ANCHOR',
  ])
})

test('remove+install reload: awaited disposer frees the domain for a clean reopen', async () => {
  const facility = makeRealisticStorageFacility()
  const first = makeCtx({ storage: facility })
  await apply(first.ctx, {})
  const firstList = await byName(first.registered).get('chemdata_review').execute({ command: 'list' }, {})
  assert.equal(firstList.ok, true)

  // remove_bundle: Cordis runs the effects; ours awaits domain.close().
  for (const disposer of first.ctx.disposers) await disposer()

  const second = makeCtx({ storage: facility })
  await apply(second.ctx, {})
  const secondList = await byName(second.registered).get('chemdata_review').execute({ command: 'list' }, {})
  assert.equal(secondList.ok, true)
  assert.equal(facility.state.maxLive, 1)
  assert.equal(secondList.papers.length, 0, 'a clean reopen reads the same empty domain')
  assert.equal(
    second.warnings.some(message => /storage recovered/.test(message)),
    false,
    'a properly awaited close must not need recovery',
  )
})

test('install+install race: the second apply recovers instead of leaving two domains', async () => {
  const facility = makeRealisticStorageFacility()
  const first = makeCtx({ storage: facility })
  await apply(first.ctx, {})
  assert.equal(facility.state.opens, 1)

  // A second apply while the first domain is still live: the domain-level
  // already-open must be recovered by close()+reopen, never degrade.
  const second = makeCtx({ storage: facility })
  await apply(second.ctx, {})
  const list = await byName(second.registered).get('chemdata_review').execute({ command: 'list' }, {})
  assert.equal(list.ok, true)
  assert.equal(facility.state.maxLive, 1, 'only one live domain may exist')
  assert.ok(second.warnings.some(message => /storage recovered after 1 failed open attempt/.test(message)))
})

test('chemdata_task rejects a missing folder with a precise file_missing error', async () => {
  const { ctx, registered } = makeCtx()
  await apply(ctx, {})
  const taskTool = byName(registered).get('chemdata_task')
  const value = await taskTool.execute({ folder: join(REPO_ROOT, 'no-such-folder') }, {})
  assert.equal(value.ok, false)
  assert.equal(value.error.code, 'file_missing')
})
