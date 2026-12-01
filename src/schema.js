/**
 * Dependency-free JSON Schema (draft 2020-12 subset) validator for the three
 * frozen ChemData contracts, plus the shared structured-error helpers.
 *
 * Supported keywords: $ref (# and #/$defs/<name>), type (string or array),
 * required, properties, additionalProperties (boolean or schema), items,
 * enum, const, anyOf, minimum, maximum, minItems, maxItems, minLength,
 * maxLength, pattern, format (date-time only).
 *
 * No ajv and no npm dependencies: the plugin ships as plain ESM.
 * The schemas are loaded from `contracts/` at the package root, never copied.
 */

import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { join } from 'node:path'

const CONTRACTS_DIR = fileURLToPath(new URL('../contracts/', import.meta.url))

/** A contract violation discovered while validating. */
export class ChemDataSchemaError extends Error {
  constructor(label, errors) {
    const lines = errors.slice(0, 8).map(e => `  - ${e.path || '/'}: ${e.message}`)
    const more = errors.length > 8 ? `\n  ... and ${errors.length - 8} more` : ''
    super(`${label} failed schema validation:\n${lines.join('\n')}${more}`)
    this.name = 'ChemDataSchemaError'
    this.code = 'schema_invalid'
    this.errors = errors
  }
}

/**
 * Build a structured, serializable error. Every module uses this envelope so a
 * tool result, an RPC failure, and a store rejection look the same to callers.
 * @param {string} code stable machine code
 * @param {string} message human-readable message
 * @param {object} [details] extra structured context
 * @returns {Error & {code: string, details: object}}
 */
export function fail(code, message, details = {}) {
  const error = new Error(message)
  error.name = 'ChemDataError'
  error.code = code
  error.details = details
  return error
}

/** Convert any thrown value into the structured error envelope. */
export function errorEnvelope(error, fallbackCode = 'internal_error') {
  if (error && typeof error === 'object' && typeof error.code === 'string') {
    return {
      code: error.code,
      message: error.message || String(error),
      details: error.details && typeof error.details === 'object' ? error.details : {},
    }
  }
  return {
    code: fallbackCode,
    message: error instanceof Error ? error.message : String(error),
    details: {},
  }
}

/** Structural deep clone; never returns a reference into the caller's object. */
export function clone(value) {
  if (value === null || typeof value !== 'object') return value
  if (typeof structuredClone === 'function') return structuredClone(value)
  return JSON.parse(JSON.stringify(value))
}

function typeOf(value) {
  if (value === null) return 'null'
  if (Array.isArray(value)) return 'array'
  return typeof value
}

function matchesType(value, type) {
  switch (type) {
    case 'object':
      return value !== null && typeof value === 'object' && !Array.isArray(value)
    case 'array':
      return Array.isArray(value)
    case 'string':
      return typeof value === 'string'
    case 'number':
      return typeof value === 'number' && Number.isFinite(value)
    case 'integer':
      return Number.isInteger(value)
    case 'boolean':
      return typeof value === 'boolean'
    case 'null':
      return value === null
    default:
      return true
  }
}

function resolveRef(ref, root) {
  if (ref === '#') return root
  if (!ref.startsWith('#/')) throw fail('schema_invalid', `unsupported $ref '${ref}'`)
  const parts = ref.slice(2).split('/').map(p => p.replace(/~1/g, '/').replace(/~0/g, '~'))
  let node = root
  for (const part of parts) {
    if (node === null || typeof node !== 'object' || !(part in node)) {
      throw fail('schema_invalid', `unresolvable $ref '${ref}'`)
    }
    node = node[part]
  }
  return node
}

const DATE_TIME_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})$/

function check(schema, value, path, errors, root) {
  if (schema === true || schema === undefined) return
  if (schema === false) {
    errors.push({ path, message: 'value is not allowed here' })
    return
  }
  if (schema === null || typeof schema !== 'object') return

  if (typeof schema.$ref === 'string') {
    check(resolveRef(schema.$ref, root), value, path, errors, root)
    return
  }

  if (Array.isArray(schema.anyOf)) {
    const failed = []
    let matched = false
    for (const option of schema.anyOf) {
      const local = []
      check(option, value, path, local, root)
      if (local.length === 0) {
        matched = true
        break
      }
      failed.push(...local)
    }
    if (!matched) {
      errors.push({ path, message: 'value matches none of the allowed shapes' })
      // Keep the sub-errors as context on the same path.
      for (const item of failed.slice(0, 3)) errors.push({ path: item.path, message: item.message })
      return
    }
  }

  if (Object.prototype.hasOwnProperty.call(schema, 'const') && value !== schema.const) {
    errors.push({ path, message: `must equal ${JSON.stringify(schema.const)}` })
    return
  }

  if (Array.isArray(schema.enum) && !schema.enum.some(item => JSON.stringify(item) === JSON.stringify(value))) {
    errors.push({ path, message: `must be one of ${schema.enum.map(v => JSON.stringify(v)).join(', ')}` })
    return
  }

  if (schema.type !== undefined) {
    const types = Array.isArray(schema.type) ? schema.type : [schema.type]
    if (!types.some(type => matchesType(value, type))) {
      errors.push({ path, message: `must be ${types.join(' or ')}, got ${typeOf(value)}` })
      return
    }
  }

  if (typeof value === 'string') {
    if (typeof schema.minLength === 'number' && value.length < schema.minLength) {
      errors.push({ path, message: `length must be >= ${schema.minLength}` })
    }
    if (typeof schema.maxLength === 'number' && value.length > schema.maxLength) {
      errors.push({ path, message: `length must be <= ${schema.maxLength}` })
    }
    if (typeof schema.pattern === 'string') {
      let re
      try {
        re = new RegExp(schema.pattern)
      } catch {
        throw fail('schema_invalid', `invalid pattern ${schema.pattern}`)
      }
      if (!re.test(value)) errors.push({ path, message: `must match ${schema.pattern}` })
    }
    if (schema.format === 'date-time') {
      if (!DATE_TIME_RE.test(value) || Number.isNaN(Date.parse(value))) {
        errors.push({ path, message: 'must be an RFC 3339 date-time' })
      }
    }
  }

  if (typeof value === 'number') {
    if (typeof schema.minimum === 'number' && value < schema.minimum) {
      errors.push({ path, message: `must be >= ${schema.minimum}` })
    }
    if (typeof schema.maximum === 'number' && value > schema.maximum) {
      errors.push({ path, message: `must be <= ${schema.maximum}` })
    }
  }

  if (Array.isArray(value)) {
    if (typeof schema.minItems === 'number' && value.length < schema.minItems) {
      errors.push({ path, message: `must have at least ${schema.minItems} item(s)` })
    }
    if (typeof schema.maxItems === 'number' && value.length > schema.maxItems) {
      errors.push({ path, message: `must have at most ${schema.maxItems} item(s)` })
    }
    if (schema.items !== undefined) {
      value.forEach((item, index) => check(schema.items, item, `${path}/${index}`, errors, root))
    }
  }

  if (value !== null && typeof value === 'object' && !Array.isArray(value)) {
    for (const name of schema.required || []) {
      if (!Object.prototype.hasOwnProperty.call(value, name)) {
        errors.push({ path: `${path}/${name}`, message: 'required field is missing' })
      }
    }
    const properties = schema.properties || {}
    for (const [name, item] of Object.entries(value)) {
      if (Object.prototype.hasOwnProperty.call(properties, name)) {
        check(properties[name], item, `${path}/${name}`, errors, root)
      } else if (schema.additionalProperties === false) {
        errors.push({ path: `${path}/${name}`, message: 'additional property is not allowed' })
      } else if (schema.additionalProperties && typeof schema.additionalProperties === 'object') {
        check(schema.additionalProperties, item, `${path}/${name}`, errors, root)
      }
    }
  }
}

/**
 * Validate a value against a JSON Schema subset.
 * @param {object} schema JSON schema
 * @param {unknown} value candidate
 * @returns {{valid: boolean, errors: Array<{path: string, message: string}>}}
 */
export function validate(schema, value) {
  const errors = []
  check(schema, value, '', errors, schema)
  return { valid: errors.length === 0, errors }
}

/** Validate and throw `schema_invalid` with the precise error list. */
export function assertValid(schema, value, label) {
  const result = validate(schema, value)
  if (!result.valid) throw new ChemDataSchemaError(label, result.errors)
  return value
}

let cachedContracts

/**
 * Load the frozen contract schemas from `<package>/contracts/`.
 * Never copies them: `contracts/README.md` is the single source of truth.
 * @returns {{taskSpec: object, reviewPackage: object, reviewEvent: object}}
 */
export function loadContracts() {
  if (cachedContracts) return cachedContracts
  const read = name => {
    const path = join(CONTRACTS_DIR, name)
    try {
      return JSON.parse(readFileSync(path, 'utf8'))
    } catch (error) {
      throw fail('contract_missing', `cannot load frozen contract ${name} at ${path}: ${error.message}`, { path, contract: name })
    }
  }
  cachedContracts = {
    taskSpec: read('task-spec.schema.json'),
    reviewPackage: read('review-package.schema.json'),
    reviewEvent: read('review-event.schema.json'),
  }
  return cachedContracts
}

/** Directory holding the frozen contracts (for diagnostics/tests). */
export const contractsDir = CONTRACTS_DIR
