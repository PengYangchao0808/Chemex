/**
 * Paper-level review lease (§3.3 rule 1).
 *
 * The claim is taken once for the paper the deck is showing, renewed every 30 s
 * while the reviewer stays, and released when they leave. A lost lease flips the
 * deck into `lost`: browsing still works, submitting stops, and the draft is
 * kept for after a re-claim.
 */
import { useCallback, useEffect, useRef, useState } from 'react'
import type { DataAdapter } from '../../../../contracts/v2/api'
import type { Claim, Ref } from '../../../../contracts/v2/model'
import { describeApiFailure } from '../adapters/local/errors'

export type ClaimStatus = 'claiming' | 'held' | 'lost'

export interface ClaimState {
  status: ClaimStatus
  claim: Claim | null
  error: string | null
}

export const CLAIM_HEARTBEAT_MS = 30_000

export function useClaim(
  adapter: DataAdapter,
  ref: Ref,
  options: { heartbeatMs?: number } = {},
): ClaimState & { reclaim: () => void } {
  const heartbeatMs = options.heartbeatMs ?? CLAIM_HEARTBEAT_MS
  const [nonce, setNonce] = useState(0)
  const [state, setState] = useState<ClaimState>({ status: 'claiming', claim: null, error: null })
  const heldRef = useRef<Claim | null>(null)
  const { project_id: projectId, paper_id: paperId } = ref

  useEffect(() => {
    let cancelled = false
    heldRef.current = null
    setState({ status: 'claiming', claim: null, error: null })
    adapter.acquireClaim({ project_id: projectId, paper_id: paperId }).then(
      (claim) => {
        if (cancelled) {
          // The reviewer navigated away while the claim was in flight: release it.
          void adapter.releaseClaim(claim).catch(() => undefined)
          return
        }
        heldRef.current = claim
        setState({ status: 'held', claim, error: null })
      },
      (error: unknown) => {
        if (!cancelled) setState({ status: 'lost', claim: null, error: describeApiFailure(error) })
      },
    )
    return () => {
      cancelled = true
      const held = heldRef.current
      heldRef.current = null
      if (held) void adapter.releaseClaim(held).catch(() => undefined)
    }
  }, [adapter, projectId, paperId, nonce])

  useEffect(() => {
    if (state.status !== 'held') return
    const timer = setInterval(() => {
      const held = heldRef.current
      if (!held) return
      adapter.renewClaim(held).then(
        (renewed) => {
          heldRef.current = renewed
          setState((previous) => (
            previous.status === 'held' ? { status: 'held', claim: renewed, error: null } : previous
          ))
        },
        (error: unknown) => {
          heldRef.current = null
          setState({ status: 'lost', claim: null, error: describeApiFailure(error) })
        },
      )
    }, heartbeatMs)
    return () => clearInterval(timer)
  }, [adapter, state.status, heartbeatMs])

  const reclaim = useCallback(() => setNonce((value) => value + 1), [])
  return { ...state, reclaim }
}
