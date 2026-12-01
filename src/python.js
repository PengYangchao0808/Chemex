/**
 * Python spawn helper for the ChemData host tools.
 *
 * Every skill script under `skills/chemdata/scripts/*.py` prints exactly one
 * JSON envelope: `{"ok":true,"tool":..,"command":..,"data":{...}}` on stdout,
 * or `{"ok":false,...,"error":{"code","message","hint?"}}` on stderr with a
 * non-zero exit. This module runs one script, captures UTF-8 output, enforces
 * a timeout and abort signal, kills the process tree, and maps everything onto
 * the plugin's structured error envelope. It never throws into a tool result.
 */

import { spawn } from 'node:child_process'
import { existsSync } from 'node:fs'
import { isAbsolute, join } from 'node:path'
import { fail, errorEnvelope } from './schema.js'

/** Error codes owned by the host half (Python adds its own closed set). */
export const HOST_ERROR_CODES = Object.freeze([
  'python_unavailable',
  'script_missing',
  'timeout',
  'aborted',
  'spawn_failed',
  'output_invalid',
  'file_missing',
  'storage_unavailable',
  'skills_unavailable',
  'skill_bundle_missing',
  'connection_unavailable',
  'agent_cannot_confirm',
  'human_actor_required',
  'agent_forbidden_action',
  'human_only_action',
  'forbidden',
  'unauthorized',
  'path_outside_workspace',
  'seed_row_anchor_unflagged',
  'immutable_field',
  'source_not_attached',
  'revision_conflict',
  'revision_exists',
  'revision_gap',
  'event_exists',
  'immutable_baseline',
  'schema_invalid',
  'contract_missing',
  'id_duplicate',
  'id_reused',
  'reference_missing',
  'evidence_in_use',
  'missing_evidence',
  'invalid_input',
  'not_found',
  'not_approved',
  'xlsx_unavailable',
  'unsupported_format',
])

const DEFAULT_TIMEOUT_MS = 120_000
const STDOUT_LIMIT = 4 * 1024 * 1024
const STDERR_LIMIT = 64 * 1024

function tail(text, limit = 800) {
  const value = String(text || '').trim()
  return value.length <= limit ? value : `...${value.slice(-limit)}`
}

function tryParseEnvelope(text) {
  const trimmed = String(text || '').trim()
  if (!trimmed) return undefined
  try {
    const parsed = JSON.parse(trimmed)
    return parsed && typeof parsed === 'object' ? parsed : undefined
  } catch {
    return undefined
  }
}

/**
 * Create the Python gateway for one plugin activation.
 * @param {object} options
 * @param {object} options.config resolved plugin config
 * @param {string} options.scriptsDir absolute directory holding the `.py` scripts
 * @param {{warn: Function, debug?: Function}} [options.logger]
 */
export function createPython({ config, scriptsDir, logger }) {
  const pythonPath = config.pythonPath
  const defaultTimeoutMs = Number.isFinite(config.timeoutMs) ? config.timeoutMs : DEFAULT_TIMEOUT_MS

  function status() {
    if (!pythonPath || typeof pythonPath !== 'string') {
      return {
        available: false,
        pythonPath: pythonPath || null,
        error: errorEnvelope(fail('python_unavailable', 'no Python interpreter configured (set config.pythonPath)', { pythonPath: pythonPath || null })),
      }
    }
    if (!existsSync(pythonPath)) {
      return {
        available: false,
        pythonPath,
        error: errorEnvelope(fail('python_unavailable', `Python interpreter not found at ${pythonPath}`, { pythonPath })),
      }
    }
    return { available: true, pythonPath, error: null }
  }

  function scriptPath(script) {
    return join(scriptsDir, script)
  }

  /**
   * Run one bundled script and return its `data` payload.
   * @param {string} script file name under `scriptsDir`
   * @param {string[]} argv script arguments (already ordered)
   * @param {{signal?: AbortSignal, timeoutMs?: number, cwd?: string}} [options]
   * @returns {Promise<{ok: true, data: object, envelope: object, ms: number, stderrTail: string} | {ok: false, error: {code: string, message: string, details: object}}>}
   */
  async function run(script, argv = [], options = {}) {
    const started = Date.now()
    const availability = status()
    if (!availability.available) return { ok: false, error: availability.error }

    const path = isAbsolute(script) ? script : scriptPath(script)
    if (!existsSync(path)) {
      return {
        ok: false,
        error: errorEnvelope(fail('script_missing', `bundled script not found: ${path}`, { script, path, scriptsDir })),
      }
    }
    if (!Array.isArray(argv) || argv.some(item => typeof item !== 'string')) {
      return {
        ok: false,
        error: errorEnvelope(fail('invalid_input', 'script arguments must be an array of strings', { script })),
      }
    }

    const timeoutMs = Number.isFinite(options.timeoutMs) ? options.timeoutMs : defaultTimeoutMs
    const args = [path, ...argv]
    const env = {
      ...process.env,
      PYTHONIOENCODING: 'utf-8',
      PYTHONUTF8: '1',
      PYTHONUNBUFFERED: '1',
    }

    return await new Promise(resolve => {
      let stdout = ''
      let stderr = ''
      let stdoutBytes = 0
      let stderrBytes = 0
      let settled = false
      let timedOut = false
      let aborted = false
      let child
      const cleanup = []
      const finish = value => {
        if (settled) return
        settled = true
        for (const dispose of cleanup) {
          try {
            dispose()
          } catch {
            // disposal is best effort
          }
        }
        resolve(value)
      }
      const killTree = () => {
        if (!child || child.killed || child.exitCode !== null || child.signalCode !== null) return
        try {
          if (process.platform === 'win32') {
            const killer = spawn('taskkill', ['/pid', String(child.pid), '/t', '/f'], {
              windowsHide: true,
              stdio: 'ignore',
            })
            killer.on('error', () => {
              try {
                child.kill('SIGKILL')
              } catch {
                // already gone
              }
            })
          } else {
            child.kill('SIGKILL')
          }
        } catch {
          // already gone
        }
      }

      try {
        child = spawn(pythonPath, args, {
          cwd: options.cwd || process.cwd(),
          env,
          windowsHide: true,
          stdio: ['ignore', 'pipe', 'pipe'],
        })
      } catch (error) {
        finish({
          ok: false,
          error: errorEnvelope(fail('spawn_failed', `failed to start ${pythonPath}: ${error.message}`, { pythonPath, script })),
        })
        return
      }

      const timer = setTimeout(() => {
        timedOut = true
        killTree()
        // The process tree kill is asynchronous; never let an uncooperative
        // child keep the tool call pending forever.
        setTimeout(() => {
          finish({
            ok: false,
            error: errorEnvelope(fail('timeout', `script ${script} exceeded ${timeoutMs} ms and was terminated`, {
              script,
              timeoutMs,
              stderrTail: tail(stderr),
            })),
          })
        }, 3000)
      }, timeoutMs)
      cleanup.push(() => clearTimeout(timer))

      const onAbort = () => {
        aborted = true
        killTree()
      }
      if (options.signal) {
        if (options.signal.aborted) onAbort()
        else {
          options.signal.addEventListener('abort', onAbort, { once: true })
          cleanup.push(() => options.signal.removeEventListener('abort', onAbort))
        }
      }

      child.stdout?.on('data', chunk => {
        stdoutBytes += chunk.length
        if (stdoutBytes <= STDOUT_LIMIT) stdout += chunk.toString('utf8')
      })
      child.stderr?.on('data', chunk => {
        stderrBytes += chunk.length
        if (stderrBytes <= STDERR_LIMIT) stderr += chunk.toString('utf8')
      })
      child.on('error', error => {
        finish({
          ok: false,
          error: errorEnvelope(
            fail('spawn_failed', `cannot run ${pythonPath}: ${error.message}`, { pythonPath, script, code: error.code }),
          ),
        })
      })
      child.on('close', (exitCode, signal) => {
        const ms = Date.now() - started
        if (timedOut) {
          finish({
            ok: false,
            error: errorEnvelope(fail('timeout', `script ${script} exceeded ${timeoutMs} ms and was terminated`, {
              script,
              timeoutMs,
              stderrTail: tail(stderr),
            })),
          })
          return
        }
        if (aborted) {
          finish({
            ok: false,
            error: errorEnvelope(fail('aborted', `script ${script} was cancelled`, { script })),
          })
          return
        }
        if (stdoutBytes > STDOUT_LIMIT) {
          finish({
            ok: false,
            error: errorEnvelope(fail('output_invalid', `script ${script} wrote more than ${STDOUT_LIMIT} bytes to stdout`, { script })),
          })
          return
        }
        const okEnvelope = tryParseEnvelope(stdout)
        const errorEnvelopeValue = tryParseEnvelope(stderr)
        if (okEnvelope && okEnvelope.ok === true && okEnvelope.data && typeof okEnvelope.data === 'object') {
          finish({ ok: true, data: okEnvelope.data, envelope: okEnvelope, ms, stderrTail: tail(stderr) })
          return
        }
        if (errorEnvelopeValue && errorEnvelopeValue.ok === false && errorEnvelopeValue.error) {
          const error = errorEnvelopeValue.error
          finish({
            ok: false,
            error: {
              code: typeof error.code === 'string' ? error.code : 'internal_error',
              message: typeof error.message === 'string' ? error.message : `script ${script} failed`,
              details: {
                tool: errorEnvelopeValue.tool,
                command: errorEnvelopeValue.command,
                ...(typeof error.hint === 'string' ? { hint: error.hint } : {}),
                exitCode,
                stderrTail: tail(stderr),
              },
            },
          })
          return
        }
        logger?.warn?.(`chemdata: ${script} produced no JSON envelope (exit ${exitCode ?? 'null'}, signal ${signal ?? 'none'})`)
        finish({
          ok: false,
          error: errorEnvelope(
            fail('output_invalid', `script ${script} did not print a valid ChemData JSON envelope (exit ${exitCode ?? 'null'})`, {
              script,
              exitCode,
              signal,
              stderrTail: tail(stderr),
              stdoutTail: tail(stdout),
            }),
          ),
        })
      })
    })
  }

  /** Pre-check a path argument so a missing file names the resolved path. */
  function requireFile(path, what) {
    if (typeof path !== 'string' || path.trim() === '') {
      return errorEnvelope(fail('invalid_input', `missing ${what} path`))
    }
    if (!existsSync(path)) {
      return errorEnvelope(fail('file_missing', `${what} not found: ${path}`, { path, what }))
    }
    return null
  }

  return { status, run, requireFile, scriptPath, scriptsDir, pythonPath }
}
