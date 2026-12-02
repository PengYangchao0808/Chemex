/**
 * HTTP plumbing for `LocalAdapter`.
 *
 * The wire envelope is fixed by §3.3: JSON success is `{ok:true,value}`, JSON
 * failure is `{ok:false,error:{code,message,current_version,claim_expires_at,
 * conflict_event_ids}}`, and media/download/`204` come back as raw HTTP. Mixing
 * the envelope with the payload is the classic bug here, so unwrapping happens in
 * exactly one place.
 */
import type { ApiFailure, ApiSuccess } from '../../../../../contracts/v2/api'
import { ChemexApiError } from './errors'

export interface HttpRequest {
  path: string
  method?: 'GET' | 'POST' | 'PATCH' | 'DELETE'
  /** JSON body; serialised with `JSON.stringify`. */
  body?: unknown
  /** Multipart body for imports and OCSR uploads. */
  form?: FormData
  signal?: AbortSignal
  /** Response handling: JSON envelope (default) or raw bytes (media). */
  expect?: 'json' | 'blob' | 'void'
}

export interface HttpContext {
  /** e.g. `/api/v2`. No trailing slash. */
  baseUrl: string
  fetchImpl: typeof fetch
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/** Build a readable message from a failure envelope, keeping the code intact. */
function failureFrom(body: unknown): ChemexApiError {
  const envelope = isRecord(body) ? (body as Partial<ApiFailure>) : {}
  const error = isRecord(envelope.error) ? envelope.error : null
  if (!error) {
    return new ChemexApiError('malformed_response', 'the service did not return the frozen error envelope')
  }
  const codes = error.code
  const message = typeof error.message === 'string' ? error.message : 'request failed'
  return new ChemexApiError(
    typeof codes === 'string' ? (codes as ChemexApiError['code']) : 'malformed_response',
    message,
    {
      current_version: typeof error.current_version === 'number' ? error.current_version : null,
      claim_expires_at: typeof error.claim_expires_at === 'string' ? error.claim_expires_at : null,
      conflict_event_ids: Array.isArray(error.conflict_event_ids) ? error.conflict_event_ids : [],
    },
  )
}

export function queryString(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams()
  for (const [key, value] of Object.entries(params)) {
    if (value === null || value === undefined || value === '') continue
    search.set(key, String(value))
  }
  const text = search.toString()
  return text === '' ? '' : `?${text}`
}

export async function request<T>(context: HttpContext, spec: HttpRequest): Promise<T> {
  const { baseUrl, fetchImpl } = context
  const init: RequestInit = { method: spec.method ?? 'GET' }
  if (spec.signal) init.signal = spec.signal
  if (spec.form) {
    init.body = spec.form
  } else if (spec.body !== undefined) {
    init.body = JSON.stringify(spec.body)
    init.headers = { 'content-type': 'application/json', accept: 'application/json' }
  } else {
    init.headers = { accept: 'application/json' }
  }

  let response: Response
  try {
    response = await fetchImpl(`${baseUrl}${spec.path}`, init)
  } catch (error) {
    // Transport-level failure: the reviewer keeps the draft and retries.
    throw new ChemexApiError('network_error', error instanceof Error ? error.message : String(error))
  }

  const expect = spec.expect ?? 'json'
  if (expect === 'blob') {
    if (!response.ok) throw failureFrom(await safeJson(response))
    return (await response.blob()) as unknown as T
  }
  if (expect === 'void' || response.status === 204) {
    if (!response.ok) throw failureFrom(await safeJson(response))
    return undefined as unknown as T
  }
  if (!response.ok) throw failureFrom(await safeJson(response))

  const body: unknown = await safeJson(response)
  if (!isRecord(body)) {
    throw new ChemexApiError('malformed_response', 'expected a JSON envelope')
  }
  const envelope = body as Partial<ApiSuccess<T>>
  if (envelope.ok === true) return envelope.value as T
  throw failureFrom(body)
}

async function safeJson(response: Response): Promise<unknown> {
  try {
    return await response.json()
  } catch {
    return null
  }
}
