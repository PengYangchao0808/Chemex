/**
 * Host Connection RPC surface for the Review Workbench.
 *
 * Channel `/chemdata`; every endpoint answers
 * `{ok:true, value}` or `{ok:false, error:{code,message,details}}` as the
 * Connection RPC contract requires. EVERY endpoint is owner-gated: an absent or
 * unrecognized peer is rejected with `unauthorized` (fail closed; this
 * profile's PrincipalMap declares only `owner`). `review/apply` is the human
 * review path. The agent tool `chemdata_review` reads and appends `note`
 * events only, so an agent can never edit or confirm extracted values.
 */

import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { readFile, unlink } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { errorEnvelope, fail } from './schema.js'

export const RPC_CHANNEL = '/chemdata'

export const RPC_ENDPOINTS = Object.freeze([
  'reviews/list',
  'review/get',
  'review/apply',
  'review/stats',
  'review/reopen',
  'render/template',
  'chem/validate',
  'document/text',
  'export',
])

function ok(value) {
  return { ok: true, value }
}

function failure(error) {
  const envelope = errorEnvelope(error)
  return { ok: false, error: { code: envelope.code, message: envelope.message, details: envelope.details || {} } }
}

function requirePayload(payload) {
  if (payload === null || payload === undefined) return {}
  if (typeof payload !== 'object' || Array.isArray(payload)) {
    throw fail('invalid_input', 'RPC payload must be a JSON object')
  }
  return payload
}

/**
 * Fail closed: this profile's PrincipalMap declares only the `owner` principal,
 * so a missing or unrecognized peer is not the profile owner and every
 * `/chemdata` endpoint rejects it with `unauthorized`. A denied gate must never
 * be representable as "no peer object ⇒ allowed".
 */
function assertOwner(peer) {
  const principal = peer && typeof peer === 'object' ? peer.principal : undefined
  if (!principal || principal.kind !== 'owner') {
    throw fail('unauthorized', 'the /chemdata channel requires the profile owner connection', {
      reason: peer === undefined || peer === null ? 'missing peer' : 'unrecognized principal',
    })
  }
}

async function renderSvg({ python, payload, signal }) {
  const smiles = payload.smiles
  const reactionSmiles = payload.reactionSmiles
  if (!smiles && !reactionSmiles) throw fail('invalid_input', 'render/template requires reactionSmiles or smiles')
  const out = join(tmpdir(), `chemdata-rpc-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}.svg`)
  const argv = [reactionSmiles ? 'reaction' : 'molecule']
  if (reactionSmiles) argv.push('--reaction-smiles', String(reactionSmiles))
  else argv.push('--smiles', String(smiles))
  argv.push('--out', out)
  if (payload.width) argv.push('--w', String(payload.width))
  if (payload.height) argv.push('--h', String(payload.height))
  const result = await python.run('render.py', argv, { signal })
  if (!result.ok) throw Object.assign(new Error(result.error.message), { code: result.error.code, details: result.error.details })
  let svg
  try {
    svg = (await readFile(out, 'utf8'))
  } finally {
    unlink(out).catch(() => {})
  }
  return {
    svg,
    kind: result.data.kind,
    width: result.data.width ?? null,
    height: result.data.height ?? null,
    sha256: createHash('sha256').update(svg, 'utf8').digest('hex'),
    warnings: result.data.warnings || [],
    sanitized: result.data.sanitized === true,
  }
}

async function validateStructure({ python, payload, signal }) {
  let smiles = payload.smiles
  if (!smiles && payload.molblock) {
    const converted = await python.run('chemistry.py', ['molblock-to-smiles', '--molblock', String(payload.molblock)], { signal })
    if (!converted.ok) throw Object.assign(new Error(converted.error.message), { code: converted.error.code, details: converted.error.details })
    smiles = converted.data.smiles || converted.data.canonicalSmiles
  }
  if (!smiles) throw fail('invalid_input', 'chem/validate requires smiles or molblock')
  const validation = await python.run('chemistry.py', ['validate', '--smiles', String(smiles)], { signal })
  if (!validation.ok) throw Object.assign(new Error(validation.error.message), { code: validation.error.code, details: validation.error.details })
  let stereo = null
  let molecularWeight = null
  if (validation.data.valid) {
    const canonical = await python.run('chemistry.py', ['canonicalize', '--smiles', String(smiles)], { signal })
    if (canonical.ok) {
      stereo = { present: canonical.data.stereoPresent === true, canonicalSmiles: canonical.data.canonicalSmiles }
      molecularWeight = canonical.data.molecularWeight ?? null
    }
  }
  return {
    valid: validation.data.valid === true,
    canonicalSmiles: validation.data.canonicalSmiles ?? null,
    formula: validation.data.formula ?? null,
    stereo,
    molecularWeight,
    problems: validation.data.problems || [],
    warnings: validation.data.warnings || [],
  }
}

/**
 * Page text for the evidence pane. The workbench asks with `{paperId, page}`;
 * stored packages carry no attached PDF, so that form answers
 * `source_not_attached` instead of inventing text. An explicit `{path, page}`
 * delegates to the bundled pypdf extractor and propagates its honest errors
 * (`file_missing`, `provider_not_configured`, …).
 */
async function documentText({ python, payload, signal }) {
  const page = Number.isInteger(payload.page) && payload.page > 0 ? payload.page : 1
  if (!payload.path && payload.paperId) {
    throw fail(
      'source_not_attached',
      `no paper PDF is attached for '${payload.paperId}'; page text needs an attached PDF (pass {path, page})`,
      { paperId: payload.paperId, page },
    )
  }
  if (typeof payload.path !== 'string' || payload.path === '') {
    throw fail('invalid_input', 'document/text requires {path, page} (or paperId)')
  }
  if (!existsSync(payload.path)) {
    throw fail('file_missing', `PDF not found: ${payload.path}`, { path: payload.path, page })
  }
  const result = await python.run('document.py', ['text', '--pdf', payload.path, '--page', String(page)], { signal })
  if (!result.ok) throw Object.assign(new Error(result.error.message), { code: result.error.code, details: result.error.details })
  return {
    page: result.data.page ?? page,
    text: typeof result.data.text === 'string' ? result.data.text : '',
    provider: result.data.provider ?? null,
    isBlank: result.data.isBlank === true,
    charCount: result.data.charCount ?? null,
    warnings: result.data.warnings || [],
  }
}

/**
 * Build the channel handler.
 * @param {{review: object, python: object, exporter: object, logger?: object}} services
 */
export function createRpcHandler({ review, python, exporter, storageState, logger }) {
  const storageFailure = () =>
    failure(
      fail(
        'storage_unavailable',
        `the chemdata_review storage domain is not open${storageState?.openError?.message ? `: ${storageState.openError.message}` : ''}`,
        {
          injection: 'storageDomain',
          domain: storageState?.domain ?? 'chemdata_review',
          openError: storageState?.openError ?? null,
          attempts: storageState?.attempts ?? [],
        },
      ),
    )
  return async function handler(endpoint, payload, signal, peer) {
    try {
      assertOwner(peer)
      const body = requirePayload(payload)
      switch (endpoint) {
        case 'reviews/list':
        case 'review/get':
        case 'review/stats':
        case 'review/apply':
        case 'review/reopen':
          if (!review) return storageFailure()
          break
        case 'export':
          if (!exporter) return storageFailure()
          break
        default:
          break
      }
      switch (endpoint) {
        case 'reviews/list': {
          const papers = review.listPapers()
          // `papers` is the documented name; `rows` mirrors the DSH brief's
          // client example so either consumer spelling works.
          return ok({ papers, rows: papers })
        }
        case 'review/get': {
          const result = review.getPackage(body.paperId, body.runId)
          return ok({
            paperId: result.paperId,
            runId: result.runId,
            revision: result.revision,
            package: result.package,
            baseline: result.baseline,
            baselineIntact: result.baselineIntact,
            revisions: result.revisions,
            events: result.events,
            stats: result.stats,
          })
        }
        case 'review/apply': {
          // The workbench sends the ReviewEvent as the whole payload; also
          // accept the explicit `{event}` wrapper used by tooling/tests.
          const event = body.event ?? body
          if (!event || typeof event !== 'object' || !event.eventId) {
            throw fail('invalid_input', 'review/apply requires a ReviewEvent (or {event})')
          }
          const result = await review.applyEvent(event, { source: 'human' })
          return ok({
            accepted: true,
            revision: result.revision,
            // store.appendEvent can derive a new id for a reused local eventId,
            // so acknowledge the id actually stored, not the request id.
            eventId: result.event?.eventId ?? event.eventId,
            package: result.package,
            stats: result.stats,
            event: result.event,
            affected: result.affected,
          })
        }
        case 'review/stats': {
          const stats = review.getStats(body.paperId, body.runId)
          return ok({ ...stats, stats })
        }
        case 'review/reopen': {
          if (!body.paperId) throw fail('invalid_input', 'review/reopen requires paperId')
          const result = await review.reopen(body.paperId, body.reason, { runId: body.runId, actorId: body.actorId })
          return ok({ package: result.package, revision: result.revision, stats: result.stats, event: result.event })
        }
        case 'render/template':
          return ok(await renderSvg({ python, payload: body, signal }))
        case 'chem/validate':
          return ok(await validateStructure({ python, payload: body, signal }))
        case 'document/text':
          return ok(await documentText({ python, payload: body, signal }))
        case 'export': {
          if (!body.paperId) throw fail('invalid_input', 'export requires paperId')
          if (!body.format) throw fail('invalid_input', 'export requires format')
          return ok(
            await exporter.exportPackage({ paperId: body.paperId, runId: body.runId, format: body.format, outDir: body.outDir }),
          )
        }
        default:
          throw fail('not_found', `unknown chemdata RPC endpoint '${endpoint}'`, { endpoint })
      }
    } catch (error) {
      logger?.warn?.(`chemdata rpc ${endpoint}: ${error?.message || error}`)
      return failure(error)
    }
  }
}

/**
 * Register the handler on the host connection service.
 * @param {{ctx: object, handler: Function, logger?: object}} options
 * @returns {() => void} disposer (the RPC service returns an async disposer)
 */
export function registerRpc({ ctx, handler }) {
  const connection = typeof ctx.get === 'function' ? ctx.get('connection') : ctx.connection
  if (!connection || !connection.rpc || typeof connection.rpc.handle !== 'function') {
    throw fail('connection_unavailable', 'the host connection RPC service is not available', { injection: 'connection' })
  }
  return connection.rpc.handle(RPC_CHANNEL, handler)
}
