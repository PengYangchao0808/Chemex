/**
 * Chemistry-proxy outage handling for the public deployment.
 *
 * On the public stack `/chem/render`, `/chem/ocsr` and `/chem/parse` are proxied
 * from the Worker to a Python service (§3.3). When that hop is down the reviewer
 * must keep their unsubmitted draft and get a *retry for the current operation*,
 * not a lost drawing. This gate wraps every chemistry call: on success it clears
 * the outage, on an outage it remembers the exact thunk so "retry" replays the
 * same request with the same arguments.
 */
import type { ErrorCode } from '../../../../../contracts/v2/api'
import { ChemexApiError } from '../local/errors'
import type { ChemistryHealth, CloudSignalHub } from './signals'

export const CHEMISTRY_OUTAGE_CODES: readonly (ErrorCode | 'network_error' | 'malformed_response')[] = [
  'provider_unavailable',
  'network_error',
  'malformed_response',
]

/** `true` when the failure means "the chemistry service is unreachable", not "bad input". */
export function isChemistryOutage(error: unknown): error is ChemexApiError {
  if (!(error instanceof ChemexApiError)) return false
  return CHEMISTRY_OUTAGE_CODES.includes(error.code)
}

export type ChemistryOperation = NonNullable<ChemistryHealth['operation']>

export class ChemistryGate {
  private readonly hub: CloudSignalHub
  private pendingRetry: { operation: ChemistryOperation; run: () => Promise<unknown> } | null = null

  constructor(hub: CloudSignalHub) {
    this.hub = hub
  }

  /** Wrap one chemistry call. Non-outage failures (invalid payload, 404) pass through. */
  async run<T>(operation: ChemistryOperation, run: () => Promise<T>): Promise<T> {
    try {
      const value = await run()
      this.pendingRetry = null
      this.hub.chemistryOk()
      return value
    } catch (error) {
      if (isChemistryOutage(error)) {
        this.pendingRetry = { operation, run: run as () => Promise<unknown> }
        this.hub.chemistryDown(operation, error.message, true)
      }
      throw error
    }
  }

  hasRetry(): boolean {
    return this.pendingRetry !== null
  }

  /**
   * Replay the failed chemistry call.
   *
   * Resolves with the retried value; rejects with the same failure (and keeps the
   * retry armed) so the UI can offer "retry" again. `null` means nothing to retry.
   */
  async retry(): Promise<unknown> {
    const pending = this.pendingRetry
    if (!pending) return null
    return this.run(pending.operation, pending.run)
  }

  /** Drop the retry target (e.g. the reviewer closed the editor). */
  clear(): void {
    this.pendingRetry = null
  }
}
