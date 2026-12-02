/**
 * Wire error shared by every ChemEx v0.2.0 adapter.
 *
 * The frozen protocol (§3.3) answers JSON failures with
 * `{ok:false,error:{code,message,current_version,claim_expires_at,conflict_event_ids}}`.
 * Reviewers must see *why* a decision did not land (version conflict, lost
 * lease, transport failure), so the code is preserved verbatim and never
 * collapsed into a generic message.
 */
import type { ApiErrorBody, ErrorCode } from '../../../../../contracts/v2/api'
import type { Id } from '../../../../../contracts/v2/model'

/** Error thrown by `LocalAdapter` and by the contract fake used in tests. */
import { t } from '../../i18n'

export class ChemexApiError extends Error {
  readonly code: ErrorCode | 'network_error' | 'malformed_response'
  readonly currentVersion: number | null
  readonly claimExpiresAt: string | null
  readonly conflictEventIds: Id[]

  constructor(
    code: ErrorCode | 'network_error' | 'malformed_response',
    message: string,
    options: Partial<Omit<ApiErrorBody, 'code' | 'message'>> = {},
  ) {
    super(message)
    this.name = 'ChemexApiError'
    this.code = code
    this.currentVersion = options.current_version ?? null
    this.claimExpiresAt = options.claim_expires_at ?? null
    this.conflictEventIds = options.conflict_event_ids ?? []
  }
}

/** True when `value` looks like an adapter failure (duck-typed across realms). */
export function isChemexApiError(value: unknown): value is ChemexApiError {
  if (value instanceof ChemexApiError) return true
  if (typeof value !== 'object' || value === null) return false
  const candidate = value as { name?: unknown; code?: unknown }
  return candidate.name === 'ChemexApiError' && typeof candidate.code === 'string'
}

/**
 * Human-readable, non-leaking explanation of a failed submit.
 * The reviewer needs the concrete reason: conflict keeps the draft, a lost
 * lease asks for a re-claim, transport failures allow a retry.
 */
export function describeApiFailure(error: unknown): string {
  if (!isChemexApiError(error)) {
    return error instanceof Error ? error.message : String(error)
  }
  switch (error.code) {
    case 'version_conflict':
      return t('Another reviewer committed first (server version {version}). Your draft is kept — compare, then re-apply.', {
        version: error.currentVersion ?? '?',
      })
    case 'claim_expired':
    case 'claim_required':
      return t('Your review lease was lost. The draft is kept; re-claim the paper to submit it.')
    case 'claim_held':
      return t('This paper is leased by another reviewer{until}. You can still browse.', {
        until: error.claimExpiresAt ? t(' until {time}', { time: error.claimExpiresAt }) : '',
      })
    case 'network_error':
      return t('Offline — the decision is queued locally ({message}). Refresh-safe draft kept.', { message: error.message })
    default:
      return error.message
  }
}
