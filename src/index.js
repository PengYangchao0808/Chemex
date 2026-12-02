/**
 * dsh-plugin-chemdata — Host half.
 *
 * Registers, inside one Cordis plugin `apply`:
 *  - the `chemdata` Skill (src/skill.js),
 *  - all `chemdata_*` Host Tools (src/tools.js),
 *  - the review/storage services (src/store.js + src/review.js),
 *  - the feedback learning loop (src/feedback.js),
 *  - exports (src/export.js),
 *  - the Review Workbench Connection RPC channel (src/rpc.js).
 *
 * Degradation is loud but not fatal: a missing Python interpreter, a missing
 * skill bundle, or an unavailable storage/connection service is logged and the
 * affected tools answer with a precise structured error instead of crashing the
 * app. Tool registration itself needs only the `tools` service.
 */

import { tmpdir } from 'node:os'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'
import { createPython } from './python.js'
import { openStore } from './store.js'
import { createReview } from './review.js'
import { createFeedback } from './feedback.js'
import { createExporter } from './export.js'
import { createToolDefinitions } from './tools.js'
import { registerChemdataSkill } from './skill.js'
import { createRpcHandler, RPC_CHANNEL, registerRpc } from './rpc.js'

/** Services this plugin cannot work without; the rest are read optionally. */
export const inject = ['tools']

/** Package root (`.../dsh-plugin-chemdata/`). */
export const PACKAGE_DIR = fileURLToPath(new URL('..', import.meta.url))

export const DEFAULT_PYTHON_PATH = process.env.CHEMDATA_PYTHON || 'python'

const CONFIG_DEFAULTS = Object.freeze({
  pythonPath: DEFAULT_PYTHON_PATH,
  chemdataRoot: '',
  workspaceRoot: '',
  projectId: 'proj_public_demo',
  ocsrEndpointEnv: 'CHEMDATA_OCSR_ENDPOINT',
  ocsrApiKeyEnv: 'CHEMDATA_OCSR_KEY',
  maxConcurrency: 4,
  timeoutMs: 120_000,
  feedbackThreshold: 2,
})

const CONFIG_SPEC = Object.freeze({
  pythonPath: { type: 'string' },
  chemdataRoot: { type: 'string' },
  workspaceRoot: { type: 'string' },
  projectId: { type: 'string' },
  ocsrEndpointEnv: { type: 'string' },
  ocsrApiKeyEnv: { type: 'string' },
  maxConcurrency: { type: 'integer', minimum: 1 },
  timeoutMs: { type: 'integer', minimum: 1000 },
  feedbackThreshold: { type: 'integer', minimum: 1 },
})

/**
 * Dependency-free Standard Schema config declaration. Cordis validates plugin
 * config through `Config['~standard'].validate(raw)` (verified in the installed
 * `@deepseek-ai/cordis` fiber source), so no schemastery/zod import is needed.
 */
export const Config = Object.freeze({
  '~standard': {
    version: 1,
    vendor: 'dsh-plugin-chemdata',
    validate(value) {
      const issues = []
      const input = value === undefined || value === null ? {} : value
      if (typeof input !== 'object' || Array.isArray(input)) {
        return { issues: [{ message: 'plugin config must be an object', path: [] }] }
      }
      const resolved = { ...CONFIG_DEFAULTS }
      for (const [key, raw] of Object.entries(input)) {
        const spec = CONFIG_SPEC[key]
        if (!spec) {
          issues.push({ message: `unknown config key '${key}'`, path: [key] })
          continue
        }
        if (spec.type === 'integer') {
          if (!Number.isInteger(raw)) {
            issues.push({ message: `must be an integer`, path: [key] })
            continue
          }
          if (spec.minimum !== undefined && raw < spec.minimum) {
            issues.push({ message: `must be >= ${spec.minimum}`, path: [key] })
            continue
          }
          resolved[key] = raw
          continue
        }
        if (typeof raw !== 'string') {
          issues.push({ message: 'must be a string', path: [key] })
          continue
        }
        resolved[key] = raw
      }
      if (issues.length > 0) return { issues }
      return { value: resolved }
    },
  },
})

/** Resolve runtime paths from config (all POSIX-safe joins). */
export function resolvePaths(config) {
  const scriptsDir = config.chemdataRoot
    ? join(config.chemdataRoot, 'skills', 'chemdata', 'scripts')
    : join(PACKAGE_DIR, 'skills', 'chemdata', 'scripts')
  const workspaceRoot = config.workspaceRoot || join(tmpdir(), 'chemdata-workspace')
  const projectId = config.projectId || 'proj_public_demo'
  return { packageDir: PACKAGE_DIR, scriptsDir, workspaceRoot, projectId }
}

/**
 * Cordis plugin entry.
 * @param {object} ctx host context
 * @param {object} rawConfig validated row config
 */
export async function apply(ctx, rawConfig) {
  const result = Config['~standard'].validate(rawConfig)
  const config = result.value || { ...CONFIG_DEFAULTS }
  const warnings = []
  const warn = message => {
    warnings.push(message)
    ctx.logger?.warn?.(`chemdata: ${message}`)
  }
  const paths = resolvePaths(config)
  const python = createPython({ config, scriptsDir: paths.scriptsDir, logger: ctx.logger })

  const pythonState = python.status()
  if (!pythonState.available) warn(pythonState.error.message)

  // Storage: required for review/import/export, optional for the chemistry tools.
  let store = null
  let domain = null
  const storageState = { available: false, domain: 'chemdata_review', openError: null, attempts: 0 }
  const storageDomain = typeof ctx.get === 'function' ? ctx.get('storageDomain') : undefined
  if (!storageDomain) {
    storageState.openError = { name: null, code: 'service_unavailable', message: 'storageDomain service is not available' }
    warn('storageDomain service is unavailable; review/import/export tools will report storage_unavailable')
  } else {
    try {
      const opened = await openStore(storageDomain, { logger: ctx.logger })
      domain = opened.domain
      store = opened.store
      storageState.available = true
      storageState.attempts = opened.attempts?.length ?? 1
      if ((opened.attempts?.length ?? 0) > 0) {
        warn(`chemdata_review storage recovered after ${opened.attempts.length} failed open attempt(s): ${opened.attempts[0].openError.message}`)
      }
      // Await the close in the disposer: the domain name is only freed after
      // the close completes, so an un-awaited close would make the next
      // remove+install activation hit `already-open`.
      ctx.effect(() => async () => {
        await domain.close()
      })
    } catch (error) {
      storageState.openError = error?.details?.openError ?? {
        name: error?.name ?? null,
        code: error?.code ?? null,
        message: error?.message ?? String(error),
      }
      storageState.attempts = error?.details?.attempts ?? []
      warn(`could not open the chemdata_review storage domain: ${error?.message ?? error}`)
    }
  }

  const review = store ? createReview({ store, logger: ctx.logger }) : null
  const feedback = store
    ? createFeedback({ store, config: { ...config, workspaceRoot: paths.workspaceRoot }, logger: ctx.logger })
    : null
  const exporter = store
    ? createExporter({
        store,
        review,
        python,
        config: { ...config, ...paths },
        logger: ctx.logger,
      })
    : null

  // Host Tools: registered regardless of Python/storage state so every failure
  // is a visible structured tool result, not a missing capability.
  const definitions = createToolDefinitions({
    config,
    python,
    store,
    review,
    feedback,
    exporter,
    storageState,
    logger: ctx.logger,
    paths,
  })
  let registeredTools = 0
  for (const definition of definitions) {
    try {
      ctx.effect(() => ctx.tools.register(definition))
      registeredTools += 1
    } catch (error) {
      warn(`could not register tool ${definition.name}: ${error.message}`)
    }
  }

  // Skill bundle (owned by the skills agent; missing SKILL.md is reported precisely).
  try {
    const disposer = await registerChemdataSkill({ ctx })
    ctx.effect(() => disposer)
  } catch (error) {
    warn(`chemdata skill not registered: ${error.message}`)
  }

  // Review Workbench RPC channel: registered even when storage is unavailable,
  // so the client gets a structured `storage_unavailable` (with `openError`)
  // instead of an unknown channel, and the non-storage endpoints still work.
  try {
    const handler = createRpcHandler({ review, python, exporter, storageState, logger: ctx.logger })
    ctx.effect(() => registerRpc({ ctx, handler }))
  } catch (error) {
    warn(`chemdata RPC channel ${RPC_CHANNEL} not registered: ${error.message}`)
  }

  ctx.logger?.info?.(
    `chemdata active: ${registeredTools}/${definitions.length} tools, ` +
      `storage=${store ? 'open' : 'unavailable'}, python=${pythonState.available ? 'ready' : 'unavailable'}` +
      (warnings.length ? `, ${warnings.length} warning(s)` : ''),
  )
  // Cordis validates a plugin's resolved apply() value as an effect disposer: returning any
  // non-null, non-function value makes activation fail with `TypeError: Invalid effect`.
  // Diagnostics go to the logger only.
  return undefined
}

export default { inject, Config, apply }
