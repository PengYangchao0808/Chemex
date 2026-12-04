/**
 * Host Tool registrations for ChemData.
 *
 * Every tool wraps either a bundled Python script (`skills/chemdata/scripts`)
 * or the local review store/export services and always returns a structured
 * JSON value: `{ok: true, ...data}` or `{ok: false, error: {code, message,
 * details}}`. Nothing throws raw exceptions into a tool result, and a missing
 * interpreter/script/file/timeout becomes a precise error code.
 *
 * The agent-facing tool `chemdata_review` is strictly read-only plus
 * `action:"note"`: every data-changing action (`edit`/`add`/`delete`/`confirm`/
 * `reject`/`defer`/`reopen`) is rejected with `human_only_action` naming the
 * Review Workbench, so an agent can never rewrite a reported literature value
 * or confirm its own extraction. Only the owner RPC channel may do those.
 */

import { createHash } from 'node:crypto'
import { existsSync } from 'node:fs'
import { mkdir, readFile, readdir, stat, unlink } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { basename, extname, join } from 'node:path'
import { assertValid, clone, errorEnvelope, fail, loadContracts } from './schema.js'
import { enqueueReviewPackage } from './chemex-v2/queue.js'
import { buildSidecar, projectToLegacyPackage, writeProjection } from './chemex-v2/project.js'
import { exportReviewedRun } from './chemex-v2/export.js'
import { DEFAULT_PROJECT_ID, readJsonFile, resolveExportDir } from './chemex-v2/paths.js'

const TOOL_TIMEOUT_MS = 120_000
const OUTPUT_SCHEMA = { type: 'object', additionalProperties: true }

function textRender(_args, value) {
  return [{ type: 'text', text: JSON.stringify(value) }]
}

function ok(data) {
  return { ok: true, ...data }
}

function bad(error) {
  return { ok: false, error: errorEnvelope(error) }
}

function fromPython(result) {
  if (result.ok) return ok(result.data)
  return { ok: false, error: result.error }
}

function requireStorage(store, storageState) {
  if (!store) {
    const openError = storageState?.openError ?? null
    return errorEnvelope(
      fail(
        'storage_unavailable',
        `the chemdata_review storage domain is not open${openError?.message ? `: ${openError.message}` : ''}`,
        {
          injection: 'storageDomain',
          domain: storageState?.domain ?? 'chemdata_review',
          openError,
          attempts: storageState?.attempts ?? [],
        },
      ),
    )
  }
  return null
}

async function tempPath(extension) {
  const dir = join(tmpdir(), `chemdata-${process.pid}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`)
  await mkdir(dir, { recursive: true })
  return join(dir, `out${extension}`)
}

async function readAndCleanup(path) {
  try {
    return await readFile(path)
  } finally {
    unlink(path).catch(() => {})
  }
}

function pushFlag(argv, flag, value) {
  if (value === undefined || value === null || value === '') return
  argv.push(flag, String(value))
}

function pushBool(argv, flag, value) {
  if (value === true) argv.push(flag)
}

const CHEM_COMMANDS = [
  'canonicalize',
  'validate',
  'formula',
  'mass',
  'inchi',
  'reaction-canonicalize',
  'reaction-check',
  'same-structure',
  'substructure',
  'mcs',
  'molblock-to-smiles',
  'smiles-to-molblock',
  'stereo-audit',
  'stereo-diff',
]

const NORMALIZE_COMMANDS = ['temperature', 'time', 'yield', 'pressure', 'concentration', 'equivalents', 'amount', 'scan-text', 'batch']
const RGROUP_COMMANDS = ['expand', 'reverse-assemble', 'reverse-rgroup', 'detect-dummies']
const RECONSTRUCT_COMMANDS = ['assemble', 'assemble-batch', 'check', 'derive', 'stats', 'bind', 'transfer', 'roundtrip', 'decompose']
const REGISTRY_COMMANDS = ['add-compound', 'lookup', 'add-reaction', 'conflicts', 'stats', 'export', 'build']
const NAME_COMMANDS = ['resolve', 'batch', 'compare']
const EVIDENCE_COMMANDS = ['verify', 'record', 'list', 'audit', 'semantic-audit']
const DOCUMENT_COMMANDS = ['pages', 'text', 'search', 'render-page', 'crop', 'sha256', 'inspect', 'index-build', 'index-lookup', 'index-section', 'index-coverage']
const OCSR_COMMANDS = ['detect', 'detect-batch', 'crop-region']
const REVIEW_COMMANDS = ['list', 'get', 'stats', 'apply', 'reopen']

function roleForPath(path) {
  const extension = extname(path).toLowerCase()
  if (extension === '.pdf') return 'pdf'
  if (extension === '.xlsx' || extension === '.xls' || extension === '.csv' || extension === '.tsv') return 'table'
  if (['.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg'].includes(extension)) return 'figure'
  if (extension === '.json') return 'manifest'
  return 'text'
}

function taskIdFor(label, nowMs) {
  const safe = String(label).replace(/[^A-Za-z0-9_.:-]/g, '-').replace(/^-+/, '') || 'folder'
  const day = new Date(nowMs).toISOString().slice(0, 10).replace(/-/g, '')
  return `task_${safe.slice(0, 80)}_${day}`
}

/**
 * Build every tool definition. The caller owns registration and disposal.
 * @param {object} services
 */
export function createToolDefinitions(services) {
  const { config, python, store, review, feedback, exporter, storageState, logger, paths, now = () => Date.now() } = services
  const workspaceRoot = paths?.workspaceRoot || config?.workspaceRoot || ''
  const projectId = config?.projectId || paths?.projectId || DEFAULT_PROJECT_ID
  const exporterConfig = { ...config, ...(paths ?? {}) }

  /**
   * Deliver the imported package bytes to the local watcher inbox. The import is
   * already stored at this point, so a delivery failure is reported as
   * `inboxError` instead of losing the stored revision.
   */
  async function deliverToInbox({ pkg, path }) {
    if (!workspaceRoot) {
      return { value: null, error: errorEnvelope(fail('invalid_input', 'the workspace root is not configured')) }
    }
    try {
      const packageBytes = await readFile(path)
      return {
        value: enqueueReviewPackage({ workspace: workspaceRoot, packageJson: pkg, packageBytes, projectId }),
        error: null,
      }
    } catch (error) {
      logger?.warn?.(`chemdata import: inbox delivery failed: ${error?.message || error}`)
      return { value: null, error: errorEnvelope(error, 'inbox_delivery_failed') }
    }
  }

  /** Tool body wrapper: turns any thrown error into the structured envelope. */
  const guard = handler => async (args, exec) => {
    try {
      return await handler(args, exec)
    } catch (error) {
      logger?.warn?.(`chemdata tool failure: ${error?.message || error}`)
      return bad(error)
    }
  }

  const tools = []

  tools.push({
    name: 'chemdata_chem',
    description: 'Validate, canonicalize or compare chemical structures with RDKit (SMILES/Molfile). stereo-audit lists potential/assigned/unassigned tetrahedral centres and double-bond stereo; stereo-diff compares two connectivity-identical structures on an atom mapping.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: CHEM_COMMANDS, description: 'Chemistry operation to run.' },
        smiles: { type: 'string', description: 'SMILES input.' },
        reactionSmiles: { type: 'string', description: 'Reaction SMILES (reactants>>products) for reaction commands.' },
        a: { type: 'string', description: 'First structure (same-structure / mcs).' },
        b: { type: 'string', description: 'Second structure (same-structure / mcs).' },
        pattern: { type: 'string', description: 'Substructure SMARTS/SMILES pattern.' },
        target: { type: 'string', description: 'Target SMILES for substructure search.' },
        molblock: { type: 'string', description: 'Molfile block input.' },
        file: { type: 'string', description: 'Path to a Molfile/SMILES file.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--smiles', args.smiles)
      pushFlag(argv, '--reaction-smiles', args.reactionSmiles)
      pushFlag(argv, '--a', args.a)
      pushFlag(argv, '--b', args.b)
      pushFlag(argv, '--pattern', args.pattern)
      pushFlag(argv, '--target', args.target)
      pushFlag(argv, '--molblock', args.molblock)
      pushFlag(argv, '--file', args.file)
      return fromPython(await python.run('chemistry.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_normalize',
    description: 'Parse reported measures without collapsing qualifiers, and enumerate every condition candidate in a text. Commands: temperature|time|yield|pressure|concentration|equivalents|amount normalize one reported string; scan-text returns every temperature/time/yield/... candidate with character offsets (no attribution); batch normalizes a scan-text candidate list in one call.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: NORMALIZE_COMMANDS, description: 'Measure kind, or scan-text / batch.' },
        text: { type: 'string', description: 'Verbatim text from the source, e.g. "<10%", "reflux", "10 h"; for scan-text the passage to scan; for batch a JSON candidate list or scan-text output.' },
        toUnit: { type: 'string', description: 'Optional target unit for time (h or min).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--to-unit', args.toUnit)
      if (typeof args.text === 'string' && args.text.length > 0) {
        argv.push('--', args.text)
      } else if (args.command !== 'scan-text' && args.command !== 'batch') {
        return bad(fail('invalid_input', `command '${args.command}' requires text`, { command: args.command }))
      }
      return fromPython(await python.run('normalize.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_rgroup',
    description: 'Expand, reverse-assemble or reverse-assign R-groups on Markush templates.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: RGROUP_COMMANDS, description: 'R-group operation.' },
        template: { type: 'string', description: 'Template SMILES with [*:1] style dummy atoms.' },
        rgroups: { type: 'string', description: 'JSON object mapping R labels to SMILES (expand).' },
        product: { type: 'string', description: 'Product SMILES.' },
        core: { type: 'string', description: 'Core fragment SMILES (reverse-assemble).' },
        reagent: { type: 'string', description: 'Reagent SMILES (reverse-assemble).' },
        smiles: { type: 'string', description: 'SMILES input (detect-dummies).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--template', args.template)
      pushFlag(argv, '--rgroups', args.rgroups)
      pushFlag(argv, '--product', args.product)
      pushFlag(argv, '--core', args.core)
      pushFlag(argv, '--reagent', args.reagent)
      pushFlag(argv, '--smiles', args.smiles)
      return fromPython(await python.run('rgroup.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_render',
    description: 'Render a molecule or reaction to a theme-neutral SVG string (currentColor strokes).',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        kind: { type: 'string', enum: ['molecule', 'reaction'], description: 'Render a molecule or a full reaction.' },
        smiles: { type: 'string', description: 'SMILES for kind=molecule.' },
        reactionSmiles: { type: 'string', description: 'Reaction SMILES for kind=reaction.' },
        width: { type: 'integer', minimum: 64, description: 'Canvas width in px.' },
        height: { type: 'integer', minimum: 64, description: 'Canvas height in px.' },
      },
      required: ['kind'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const out = await tempPath('.svg')
      const argv = [args.kind]
      if (args.kind === 'molecule') pushFlag(argv, '--smiles', args.smiles)
      else pushFlag(argv, '--reaction-smiles', args.reactionSmiles)
      pushFlag(argv, '--out', out)
      pushFlag(argv, '--w', args.width)
      pushFlag(argv, '--h', args.height)
      const result = await python.run('render.py', argv, { signal: exec?.signal })
      if (!result.ok) return { ok: false, error: result.error }
      let svg
      try {
        svg = (await readAndCleanup(out)).toString('utf8')
      } catch (error) {
        return bad(fail('output_invalid', `render produced no readable SVG: ${error.message}`, { path: out }))
      }
      return ok({
        kind: result.data.kind,
        svg,
        width: result.data.width ?? args.width ?? null,
        height: result.data.height ?? args.height ?? null,
        sha256: createHash('sha256').update(svg, 'utf8').digest('hex'),
        warnings: result.data.warnings || [],
        sanitized: result.data.sanitized === true,
      })
    }),
  })

  tools.push({
    name: 'chemdata_document',
    description: 'Inspect a local PDF or image: page list, page text, text search, sha256, metadata, page render or crop. There is no network and no PDF auto-discovery: pass an existing path.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: DOCUMENT_COMMANDS, description: 'Document operation.' },
        pdf: { type: 'string', description: 'Path to an existing PDF (all page/text/search/inspect commands).' },
        file: { type: 'string', description: 'Path to any file (sha256 command).' },
        page: { type: 'integer', minimum: 1, description: '1-based page number.' },
        query: { type: 'string', description: 'Text to search for.' },
        maxMatches: { type: 'integer', minimum: 1, description: 'Search result cap.' },
        out: { type: 'string', description: 'Output path (render-page/crop).' },
        dpi: { type: 'integer', minimum: 36, description: 'Render DPI for render-page.' },
        image: { type: 'string', description: 'Path to an image (crop).' },
        bbox: { type: 'string', description: 'Bounding box "x0,y0,x1,y1".' },
        password: { type: 'string', description: 'PDF password when the file is encrypted.' },
        index: { type: 'string', description: 'Path to a document_index.json (index-lookup / index-section / index-coverage).' },
        label: { type: 'string', description: 'Printed compound label to look up, e.g. 3a (index-lookup).' },
        kind: { type: 'string', description: 'Restrict index-lookup to scheme|figure|chart|table|procedure|compound|section|reference|text.' },
        scheme: { type: 'string', description: 'Source label to look up, e.g. "Scheme 1" (index-lookup).' },
        text: { type: 'string', description: 'Free-text query for index-lookup (bounded hits, not full text).' },
        maxHits: { type: 'integer', minimum: 1, description: 'index-lookup hit cap (default 10).' },
        snippetChars: { type: 'integer', minimum: 40, description: 'index-lookup snippet length cap (default 240, hard cap 300).' },
        maxChars: { type: 'integer', minimum: 200, description: 'index-section text budget in characters.' },
        package: { type: 'string', description: 'ReviewPackage/reaction-package JSON for index-coverage.' },
        cacheDir: { type: 'string', description: 'Override the document index cache root.' },
        noCache: { type: 'boolean', description: 'Force a fresh index build and bypass the cache.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const referenced = args.pdf || args.file || args.image || args.index
      if (referenced && !existsSync(referenced)) {
        return bad(fail('file_missing', `source file not found: ${referenced}`, { path: referenced, command: args.command }))
      }
      const argv = [args.command]
      pushFlag(argv, '--pdf', args.pdf)
      pushFlag(argv, '--file', args.file)
      pushFlag(argv, '--image', args.image)
      pushFlag(argv, '--page', args.page)
      pushFlag(argv, '--query', args.query)
      pushFlag(argv, '--max-matches', args.maxMatches)
      pushFlag(argv, '--out', args.out)
      pushFlag(argv, '--dpi', args.dpi)
      pushFlag(argv, '--bbox', args.bbox)
      pushFlag(argv, '--password', args.password)
      pushFlag(argv, '--index', args.index)
      pushFlag(argv, '--label', args.label)
      pushFlag(argv, '--kind', args.kind)
      pushFlag(argv, '--scheme', args.scheme)
      pushFlag(argv, '--text', args.text)
      pushFlag(argv, '--max-hits', args.maxHits)
      pushFlag(argv, '--snippet-chars', args.snippetChars)
      pushFlag(argv, '--max-chars', args.maxChars)
      pushFlag(argv, '--package', args.package)
      pushFlag(argv, '--cache-dir', args.cacheDir)
      pushBool(argv, '--no-cache', args.noCache)
      return fromPython(await python.run('document.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_ocsr',
    description: 'Detect chemical structure labels in images (OCSR). Requires a configured provider endpoint; without one the tool reports provider_not_configured instead of guessing.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: OCSR_COMMANDS, description: 'OCSR operation.' },
        image: { type: 'string', description: 'Path to an existing image.' },
        dir: { type: 'string', description: 'Directory of images (detect-batch).' },
        out: { type: 'string', description: 'Output path (crop-region).' },
        bbox: { type: 'string', description: 'Bounding box "x0,y0,x1,y1".' },
        provider: { type: 'string', description: 'Provider override.' },
        endpoint: { type: 'string', description: 'Endpoint override; defaults to the configured env var.' },
        apiKeyEnv: { type: 'string', description: 'Environment variable holding the API key.' },
        timeout: { type: 'integer', minimum: 1, description: 'Provider timeout in seconds.' },
        dryRun: { type: 'boolean', description: 'Check configuration only; never call the provider.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      if (args.image && !existsSync(args.image)) {
        return bad(fail('file_missing', `image not found: ${args.image}`, { path: args.image }))
      }
      if (args.dir && !existsSync(args.dir)) {
        return bad(fail('file_missing', `image directory not found: ${args.dir}`, { path: args.dir }))
      }
      const argv = [args.command]
      pushFlag(argv, '--image', args.image)
      pushFlag(argv, '--dir', args.dir)
      pushFlag(argv, '--out', args.out)
      pushFlag(argv, '--bbox', args.bbox)
      pushFlag(argv, '--provider', args.provider)
      pushFlag(argv, '--endpoint', args.endpoint ?? process.env[config.ocsrEndpointEnv])
      pushFlag(argv, '--api-key-env', args.apiKeyEnv ?? config.ocsrApiKeyEnv)
      pushFlag(argv, '--timeout', args.timeout)
      pushBool(argv, '--dry-run', args.dryRun)
      return fromPython(await python.run('ocsr.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_import',
    description: 'Parse a ReviewPackage JSON file, validate it against the frozen contract and import it as the immutable machine baseline.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        path: { type: 'string', description: 'Path to a ReviewPackage JSON file.' },
      },
      required: ['path'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const storageError = requireStorage(store, storageState)
      if (storageError) return { ok: false, error: storageError }
      if (!existsSync(args.path)) {
        return bad(fail('file_missing', `review package not found: ${args.path}`, { path: args.path }))
      }
      let pkg
      try {
        pkg = JSON.parse(await readFile(args.path, 'utf8'))
      } catch (error) {
        return bad(fail('invalid_input', `cannot parse ${args.path} as JSON: ${error.message}`, { path: args.path }))
      }
      assertValid(loadContracts().reviewPackage, pkg, 'review-package import')
      // Store first: `putRevision` enforces the remaining package invariants (id
      // uniqueness, reference resolution, seed-row declaration), so a package the
      // store rejects is never delivered to the local inbox either.
      const stored = await store.putRevision(pkg, { actor: 'agent' })
      const inbox = await deliverToInbox({ pkg, path: args.path })
      return ok({
        paperId: stored.paperId,
        runId: stored.runId,
        revision: stored.revision,
        experiments: stored.experiments.length,
        outcomes: stored.outcomes.length,
        evidence: stored.evidence.length,
        templates: stored.templates.length,
        importedFrom: args.path,
        inbox: inbox.value,
        inboxError: inbox.error,
      })
    }),
  })

  tools.push({
    name: 'chemdata_review',
    description:
      'Read stored review packages and statistics, or append an agent-side note. Data-changing review actions ' +
      '(edit/add/delete/confirm/reject/defer/reopen) are human-only and must go through the Review Workbench.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: REVIEW_COMMANDS, description: 'Review operation.' },
        paperId: { type: 'string', description: 'Paper slug such as p05.' },
        runId: { type: 'string', description: 'Run id; defaults to the most recently updated run for the paper.' },
        event: { type: 'object', additionalProperties: true, description: 'ReviewEvent to append for command=apply (actor is forced to "agent"; only action "note" is accepted).' },
        reason: { type: 'string', description: 'Reason text (reopen is human-only and refused for agents).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const storageError = requireStorage(store, storageState)
      if (storageError) return { ok: false, error: storageError }
      if (args.command === 'list') return ok({ papers: review.listPapers() })
      if (args.command === 'stats') return ok({ stats: review.getStats(args.paperId, args.runId) })
      if (args.command === 'get') {
        const result = review.getPackage(args.paperId, args.runId)
        return ok({
          paperId: result.paperId,
          runId: result.runId,
          revision: result.revision,
          package: result.package,
          baselineIntact: result.baselineIntact,
          revisions: result.revisions,
          stats: result.stats,
          events: result.events,
        })
      }
      const humanOnly = (action, details = {}) =>
        bad(
          fail(
            'human_only_action',
            `the agent tool cannot perform '${action}'; data-changing review actions happen only in the Review Workbench ` +
              '(the human RPC channel), which records actor "human" events. Agents may append action "note" only.',
            { action, humanPath: 'Review Workbench /chemdata review/apply', ...details },
          ),
        )
      if (args.command === 'reopen') return humanOnly('reopen', { command: 'reopen' })
      if (args.command === 'apply') {
        if (!args.event || typeof args.event !== 'object') {
          return bad(fail('invalid_input', 'command=apply requires an event object'))
        }
        const event = clone(args.event)
        if (event.actor === 'human') {
          return bad(fail('human_actor_required', 'an agent tool call cannot submit actor "human" events', { actor: event.actor }))
        }
        if (event.action !== 'note') {
          return humanOnly(event.action, { eventId: event.eventId })
        }
        event.actor = 'agent'
        event.paperId = event.paperId || args.paperId
        event.runId = event.runId || args.runId
        const result = await review.applyEvent(event, { source: 'agent' })
        return ok({ revision: result.revision, createdRevision: result.createdRevision, stats: result.stats, affected: result.affected })
      }
      return bad(fail('invalid_input', `unsupported review command '${args.command}'`))
    }),
  })

  tools.push({
    name: 'chemdata_export',
    description: 'Export a reviewed revision to validated JSON/JSONL/CSV/xlsx under the configured workspace with a sha256 manifest.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        format: { type: 'string', enum: ['review-package', 'experiments', 'ml-dataset', 'rph', 'xlsx'], description: 'Export format.' },
        paperId: { type: 'string', description: 'Paper slug such as p05.' },
        runId: { type: 'string', description: 'Run id; defaults to the latest run for the paper.' },
        outDir: { type: 'string', description: 'Output directory override.' },
      },
      required: ['format', 'paperId'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const storageError = requireStorage(store, storageState)
      if (storageError) return { ok: false, error: storageError }
      return await exporter.exportPackage({
        paperId: args.paperId,
        runId: args.runId,
        format: args.format,
        outDir: args.outDir,
      })
    }),
  })

  tools.push({
    name: 'chemdata_task',
    description: 'Build a contract-valid TaskSpec from an explicit TaskSpec argument or from a folder of source files (PDF, workbook, figure, text), with sha256 inputs.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        task: { type: 'object', additionalProperties: true, description: 'An existing TaskSpec to validate and return unchanged.' },
        folder: { type: 'string', description: 'Directory of source files to turn into a TaskSpec.' },
        kind: {
          type: 'string',
          enum: ['extract_paper', 'extract_batch', 'extract_figure', 'extract_text', 'reverify', 'feedback_regression'],
          description: 'Task kind for a generated TaskSpec.',
        },
        goal: { type: 'string', description: 'Human goal for a generated TaskSpec.' },
        paperId: { type: 'string', description: 'Paper slug for a generated TaskSpec.' },
        outputPath: { type: 'string', description: 'Where the agent should write the ReviewPackage.' },
        budgetTokens: { type: 'integer', minimum: 0, description: 'Token budget.' },
        timeoutSeconds: { type: 'integer', minimum: 1, description: 'Wall-clock budget.' },
        toolsAllowed: { type: 'array', items: { type: 'string' }, description: 'Allowed tool names.' },
        allowGeneratedTools: { type: 'boolean', description: 'Allow generated helper tools.' },
      },
      required: [],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const contracts = loadContracts()
      if (args.task) {
        assertValid(contracts.taskSpec, args.task, 'task-spec argument')
        return ok({ taskSpec: args.task, source: 'argument' })
      }
      if (!args.folder) {
        return bad(fail('invalid_input', 'provide either a task object or a folder of source files'))
      }
      if (!existsSync(args.folder)) {
        return bad(fail('file_missing', `source folder not found: ${args.folder}`, { path: args.folder }))
      }
      const info = await stat(args.folder)
      if (!info.isDirectory()) {
        return bad(fail('invalid_input', `${args.folder} is not a directory`, { path: args.folder }))
      }
      const entries = (await readdir(args.folder, { recursive: true, withFileTypes: true }))
        .filter(entry => entry.isFile())
        .map(entry => join(entry.parentPath ?? entry.path, entry.name))
        .sort((a, b) => a.localeCompare(b))
      if (entries.length === 0) {
        return bad(fail('invalid_input', `no source files found in ${args.folder}`, { path: args.folder }))
      }
      const inputs = []
      for (const path of entries) {
        const buffer = await readFile(path)
        inputs.push({
          role: roleForPath(path),
          path,
          sha256: createHash('sha256').update(buffer).digest('hex'),
        })
      }
      const label = args.paperId || basename(args.folder)
      const kind = args.kind || (inputs.some(item => item.role === 'pdf') ? 'extract_paper' : 'extract_batch')
      const taskSpec = {
        schemaVersion: '0.1.0',
        taskId: taskIdFor(label, now()),
        kind,
        goal: args.goal || `Extract literature chemistry data from the sources in ${args.folder} into one ReviewPackage.`,
        paperId: args.paperId,
        inputs,
        constraints: {
          ...(Number.isInteger(args.budgetTokens) ? { budgetTokens: args.budgetTokens } : {}),
          ...(Number.isInteger(args.timeoutSeconds) ? { timeoutSeconds: args.timeoutSeconds } : {}),
          ...(Array.isArray(args.toolsAllowed) ? { toolsAllowed: args.toolsAllowed } : {}),
          ...(args.allowGeneratedTools === undefined ? {} : { allowGeneratedTools: args.allowGeneratedTools }),
          requireEvidence: true,
          allowNetwork: false,
        },
        output: {
          contract: 'review-package/0.1.0',
          ...(args.outputPath ? { path: args.outputPath } : {}),
        },
      }
      assertValid(contracts.taskSpec, taskSpec, 'generated task-spec')
      return ok({ taskSpec, source: 'folder', files: entries.length })
    }),
  })

  // The learning loop is agent-readable but never auto-applies: proposal and
  // gating are exposed as a read/compute surface through the same review tool
  // family without adding a fourth contract.
  tools.push({
    name: 'chemdata_feedback',
    description: 'Classify review errors and propose deterministic improvement candidates. Candidates never modify skills/ or benchmark/; approval requires a passing regression run.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: ['classify', 'propose', 'list', 'training-set'], description: 'Feedback operation.' },
        paperId: { type: 'string', description: 'Limit to one paper.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const storageError = requireStorage(store, storageState)
      if (storageError) return { ok: false, error: storageError }
      if (args.command === 'classify') return ok({ classification: feedback.classify() })
      if (args.command === 'propose') return ok({ proposal: await feedback.proposeCandidates({ paperId: args.paperId }) })
      if (args.command === 'list') return ok({ candidates: await feedback.listCandidates() })
      if (args.command === 'training-set') {
        const set = feedback.exportTrainingSet({ paperId: args.paperId })
        return ok({ count: set.count, rows: set.rows, jsonl: set.jsonl })
      }
      return bad(fail('invalid_input', `unsupported feedback command '${args.command}'`))
    }),
  })

  // v2 → v1 compatibility bridge (W1-C): DSH keeps owning machine extraction,
  // humans keep reviewing in the Web app; these two tools only project and export.
  tools.push({
    name: 'chemdata_project_export',
    description:
      'Project ChemEx v2 Paper/Reaction JSON into a contract-valid V1 ReviewPackage plus a hash-listed sidecar, written under the workspace exports directory with a sha256 manifest.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        paperFile: { type: 'string', description: 'Path to a v2 Paper JSON file.' },
        reactionsFile: { type: 'string', description: 'Path to a v2 ReactionFile JSON file (its reactions array is projected).' },
        runId: { type: 'string', description: 'Run id to project; defaults to the legacy run id carried by the v2 records.' },
        baselineSha256: { type: 'string', description: 'Expected baseline package sha256; a mismatch is rejected rather than re-labelled.' },
        revision: { type: 'integer', minimum: 1, description: 'V1 package revision; defaults to the v2 legacy package revision (or 1).' },
        outDir: { type: 'string', description: 'Output directory; relative paths resolve under <workspace>/exports.' },
      },
      required: ['paperFile', 'reactionsFile'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async args => {
      if (!workspaceRoot) return bad(fail('invalid_input', 'the workspace root is not configured'))
      const paper = readJsonFile(args.paperFile, 'v2 paper')
      const reactionFile = readJsonFile(args.reactionsFile, 'v2 reactions')
      const reactions = Array.isArray(reactionFile) ? reactionFile : reactionFile.reactions
      const pkg = projectToLegacyPackage({
        paper,
        reactions,
        runId: args.runId,
        baselineSha256: args.baselineSha256,
        revision: args.revision,
      })
      const sidecar = buildSidecar({ paper, reactions, legacyPackage: pkg, baselineSha256: args.baselineSha256 ?? null })
      const outDir = resolveExportDir({ workspaceRoot, outDir: args.outDir, paperId: pkg.paperId, runId: pkg.runId })
      const written = writeProjection({ outDir, legacyPackage: pkg, sidecar })
      return ok({
        paperId: pkg.paperId,
        runId: pkg.runId,
        revision: pkg.revision,
        experiments: pkg.experiments.length,
        outcomes: pkg.outcomes.length,
        evidence: pkg.evidence.length,
        flags: pkg.flags.length,
        sidecar: { path: join(outDir, 'sidecar.json'), entries: sidecar.entryCount, sha256: sidecar.sha256, keyedBy: sidecar.keyedBy },
        outDir,
        manifestPath: written.manifestPath,
        manifest: written.manifest,
        files: written.files,
      })
    }),
  })

  tools.push({
    name: 'chemdata_export_reviewed',
    description:
      'Export a reviewed run through the existing V1 exporter, optionally filtered to a verified-only projection, and write a bridge manifest whose sha256 values are re-read from the exported files.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        paperId: { type: 'string', description: 'Paper slug such as p05.' },
        runId: { type: 'string', description: 'Run id; resolved through the store index and required (ambiguous run ids must name paperId).' },
        format: {
          type: 'string',
          enum: ['review-package', 'experiments', 'ml-dataset', 'rph', 'xlsx'],
          description: 'Export format (same formats as chemdata_export).',
        },
        outDir: { type: 'string', description: 'Output directory override (must stay under <workspace>/exports).' },
        verifiedOnly: { type: 'boolean', description: 'Project to human_confirmed records only before exporting (default false).' },
        sidecarFile: { type: 'string', description: 'Path to a sidecar JSON file to copy and hash next to the export.' },
      },
      required: ['runId'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async args => {
      const storageError = requireStorage(store, storageState)
      if (storageError) return { ok: false, error: storageError }
      const result = await exportReviewedRun({
        store,
        exporter,
        config: exporterConfig,
        python,
        paperId: args.paperId,
        runId: args.runId,
        outDir: args.outDir,
        verifiedOnly: args.verifiedOnly === true,
        format: args.format || 'review-package',
        sidecar: args.sidecarFile ? readJsonFile(args.sidecarFile, 'sidecar') : undefined,
      })
      if (result.ok !== true) {
        return { ok: false, error: result.xlsxError ?? errorEnvelope(fail('export_failed', 'the export did not complete')), result }
      }
      return ok(result)
    }),
  })

  // ---- V0.1.5 real-literature tools: corpus registry, name parsing, deterministic
  // reconstruction and evidence verification.  All four wrap bundled Python scripts and
  // return the standard envelope; none of them decides chemistry on its own.
  tools.push({
    name: 'chemdata_reconstruct',
    description:
      'Deterministic Markush/R-group reaction reconstruction: assemble concrete reactants/products from a template plus a substituent map (batch supported), check a hand-written assembly against the tool output, or reverse-derive substituents from a concrete reaction.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: RECONSTRUCT_COMMANDS, description: 'Reconstruction operation.' },
        template: { type: 'string', description: 'Template JSON: {"reactants":["SMILES"],"products":["SMILES"]} with [*:1]-style dummies.' },
        substituents: { type: 'string', description: 'JSON object mapping dummy labels to fragment SMILES, e.g. {"1":"[*]c1ccccc1","2":"H"}.' },
        cases: { type: 'string', description: 'JSON list for assemble-batch: [{"id","template","substituents"}].' },
        concrete: { type: 'string', description: 'Concrete reaction JSON (check / derive).' },
        rgroups: { type: 'string', description: 'JSON object mapping R labels to fragment SMILES (bind).' },
        sites: { type: 'string', description: 'JSON Attachment Graph or site-keyed group map (assemble-sites / bind).' },
        siteHint: { type: 'string', description: 'Optional Attachment-Graph site that resolves a bare-fragment ambiguity (bind).' },
        assignments: { type: 'string', description: 'JSON label/site assignments of the reactant side (transfer).' },
        reactantTemplate: { type: 'string', description: 'Reactant-side Markush template SMILES or template JSON (transfer).' },
        productTemplate: { type: 'string', description: 'Product-side Markush template SMILES or template JSON (transfer).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--template', args.template)
      pushFlag(argv, '--substituents', args.substituents)
      pushFlag(argv, '--cases', args.cases)
      pushFlag(argv, '--concrete', args.concrete)
      pushFlag(argv, '--rgroups', args.rgroups)
      pushFlag(argv, '--sites', args.sites)
      pushFlag(argv, '--site-hint', args.siteHint)
      pushFlag(argv, '--assignments', args.assignments)
      pushFlag(argv, '--reactant-template', args.reactantTemplate)
      pushFlag(argv, '--product-template', args.productTemplate)
      return fromPython(await python.run('reconstruct.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_registry',
    description:
      'Per-workspace chemical entity registry: record compounds and reactions while scanning a paper, look structures up by label or SMILES, and detect label/structure conflicts instead of silently re-reading them.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: REGISTRY_COMMANDS, description: 'Registry operation.' },
        path: { type: 'string', description: 'Registry JSON file in the workspace, e.g. registry.json.' },
        label: { type: 'string', description: 'Printed compound or example label, e.g. 3a.' },
        smiles: { type: 'string', description: 'Structure SMILES for add-compound / lookup.' },
        name: { type: 'string', description: 'Chemical name as printed.' },
        page: { type: 'integer', minimum: 1, description: '1-based source page.' },
        bbox: { type: 'string', description: 'Optional source bbox "x0,y0,x1,y1".' },
        source: { type: 'string', description: 'figure|scheme|text|name (where the structure was read).' },
        evidence: { type: 'string', description: 'Verbatim evidence text for this record.' },
        reactants: { type: 'string', description: 'JSON list for add-reaction, e.g. [{"smiles":"...","label":"1a"}].' },
        products: { type: 'string', description: 'JSON list for add-reaction.' },
        conditions: { type: 'string', description: 'JSON list of conditions for add-reaction.' },
        reactionId: { type: 'string', description: 'Optional explicit reaction id.' },
        index: { type: 'string', description: 'Path to a document_index.json (build).' },
        out: { type: 'string', description: 'Output path for the compound registry (build).' },
        maxNames: { type: 'integer', minimum: 1, description: 'Cap on name candidates per compound (build).' },
        noOpsin: { type: 'boolean', description: 'Skip OPSIN name resolution (build).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--path', args.path)
      pushFlag(argv, '--label', args.label)
      pushFlag(argv, '--smiles', args.smiles)
      pushFlag(argv, '--name', args.name)
      pushFlag(argv, '--page', args.page)
      pushFlag(argv, '--bbox', args.bbox)
      pushFlag(argv, '--source', args.source)
      pushFlag(argv, '--evidence', args.evidence)
      pushFlag(argv, '--reactants', args.reactants)
      pushFlag(argv, '--products', args.products)
      pushFlag(argv, '--conditions', args.conditions)
      pushFlag(argv, '--reaction-id', args.reactionId)
      pushFlag(argv, '--index', args.index)
      pushFlag(argv, '--out', args.out)
      pushFlag(argv, '--max-names', args.maxNames)
      pushBool(argv, '--no-opsin', args.noOpsin)
      return fromPython(await python.run('registry.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_name2structure',
    description:
      'Resolve an IUPAC/chemical name to a structure with the bundled OPSIN parser (batch supported) and compare it with a SMILES candidate, reporting connectivity and stereo differences separately.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: NAME_COMMANDS, description: 'Name resolution operation.' },
        name: { type: 'string', description: 'One chemical name (resolve / compare).' },
        names: { type: 'string', description: 'JSON list of names or [{"id","name"}] for batch.' },
        namesFile: { type: 'string', description: 'Path to a JSON names file for batch.' },
        smiles: { type: 'string', description: 'Candidate SMILES for compare.' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--name', args.name)
      pushFlag(argv, '--names', args.names)
      pushFlag(argv, '--names-file', args.namesFile)
      pushFlag(argv, '--smiles', args.smiles)
      return fromPython(await python.run('name2structure.py', argv, { signal: exec?.signal }))
    }),
  })

  tools.push({
    name: 'chemdata_evidence',
    description:
      'Verify that a quoted evidence fragment really occurs on a cited PDF page (text-layer substring, with a fuzzy ratio and best snippet when it does not), persist evidence records, and audit their support rate.',
    timeoutMs: TOOL_TIMEOUT_MS,
    parameters: {
      type: 'object',
      additionalProperties: false,
      properties: {
        command: { type: 'string', enum: EVIDENCE_COMMANDS, description: 'Evidence operation.' },
        pdf: { type: 'string', description: 'Path to the source PDF.' },
        page: { type: 'integer', minimum: 1, description: '1-based page number.' },
        quote: { type: 'string', description: 'Verbatim quoted text to verify.' },
        path: { type: 'string', description: 'Evidence JSON file in the workspace (record/list/audit).' },
        kind: { type: 'string', description: 'reaction|condition|structure|yield.' },
        id: { type: 'string', description: 'Optional record id the evidence supports.' },
        index: { type: 'string', description: 'Path to a document_index.json (semantic-audit).' },
        reactionId: { type: 'string', description: 'Optional reaction id the claim belongs to (semantic-audit).' },
      },
      required: ['command'],
    },
    output: { schema: OUTPUT_SCHEMA, render: textRender },
    execute: guard(async (args, exec) => {
      const argv = [args.command]
      pushFlag(argv, '--pdf', args.pdf)
      pushFlag(argv, '--page', args.page)
      pushFlag(argv, '--quote', args.quote)
      pushFlag(argv, '--path', args.path)
      pushFlag(argv, '--kind', args.kind)
      pushFlag(argv, '--id', args.id)
      pushFlag(argv, '--index', args.index)
      pushFlag(argv, '--reaction-id', args.reactionId)
      return fromPython(await python.run('evidence.py', argv, { signal: exec?.signal }))
    }),
  })

  return tools
}
