/**
 * Paper-level review lease (§3.3 rule 1).
 *
 * The claim is taken once for the paper the deck is showing, renewed every 30 s
 * while the reviewer stays, and released when they leave. A lost lease flips the
 * deck into `lost`: browsing still works, submitting stops, and the draft is
 * kept for after a re-claim.
 *
 * The lease is **shared per (adapter, paper)** and reference-counted. The deck
 * remounts on every card change (`AuditDeck key={route}`), and each remount used
 * to release and re-acquire the same paper's lease. Because the same subject
 * resumes the same claim id, the previous mount's late "release on leave" could
 * land *after* the new mount's acquisition and delete the lease it was about to
 * use (the reviewer then saw the paper go read-only). One shared lease with a
 * deferred final release removes that race entirely; the server-side
 * compare-and-release (`?expires_at=`) covers the page-refresh case.
 */
import { useCallback, useEffect, useSyncExternalStore } from 'react'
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

export interface ClaimOptions {
  heartbeatMs?: number
  /** Test seam: overrides the deferred final release delay. */
  releaseGraceMs?: number
}

interface SharedLease {
  state: ClaimState
  users: number
  heartbeatMs: number
  releaseGraceMs: number
  timer: ReturnType<typeof setInterval> | null
  releaseTimer: ReturnType<typeof setTimeout> | null
  listeners: Set<() => void>
}

/** Live leases by adapter and paper, so remounts of one deck share one lease. */
const leases = new WeakMap<DataAdapter, Map<string, SharedLease>>()

function leaseKey(ref: Ref): string {
  return `${ref.project_id}\u0000${ref.paper_id}`
}

function sharedLease(adapter: DataAdapter, ref: Ref, options: ClaimOptions): SharedLease {
  let byPaper = leases.get(adapter)
  if (!byPaper) {
    byPaper = new Map()
    leases.set(adapter, byPaper)
  }
  const key = leaseKey(ref)
  const existing = byPaper.get(key)
  if (existing) return existing
  const created: SharedLease = {
    state: { status: 'claiming', claim: null, error: null },
    users: 0,
    heartbeatMs: options.heartbeatMs ?? CLAIM_HEARTBEAT_MS,
    releaseGraceMs: options.releaseGraceMs ?? 0,
    timer: null,
    releaseTimer: null,
    listeners: new Set(),
  }
  byPaper.set(key, created)
  void acquire(adapter, ref, created)
  return created
}

function emit(lease: SharedLease): void {
  for (const listener of [...lease.listeners]) listener()
}

function set(lease: SharedLease, state: ClaimState): void {
  lease.state = state
  emit(lease)
}

async function acquire(adapter: DataAdapter, ref: Ref, lease: SharedLease): Promise<void> {
  set(lease, { status: 'claiming', claim: null, error: null })
  try {
    const claim = await adapter.acquireClaim(ref)
    if (lease.users === 0) {
      // Nobody is showing this paper any more (the reviewer left while the
      // claim was in flight): hand it straight back.
      void adapter.releaseClaim(claim).catch(() => undefined)
      return
    }
    set(lease, { status: 'held', claim, error: null })
    lease.timer = setInterval(() => void renew(adapter, lease), lease.heartbeatMs)
  } catch (error) {
    if (lease.users > 0) set(lease, { status: 'lost', claim: null, error: describeApiFailure(error) })
  }
}

async function renew(adapter: DataAdapter, lease: SharedLease): Promise<void> {
  const claim = lease.state.claim
  if (lease.state.status !== 'held' || !claim) return
  try {
    const renewed = await adapter.renewClaim(claim)
    if (lease.state.status === 'held') set(lease, { status: 'held', claim: renewed, error: null })
  } catch (error) {
    if (lease.timer) clearInterval(lease.timer)
    lease.timer = null
    set(lease, { status: 'lost', claim: null, error: describeApiFailure(error) })
  }
}

function stopHeartbeat(lease: SharedLease): void {
  if (lease.timer) clearInterval(lease.timer)
  lease.timer = null
}

export function useClaim(
  adapter: DataAdapter,
  ref: Ref,
  options: ClaimOptions = {},
): ClaimState & { reclaim: () => void } {
  const lease = sharedLease(adapter, ref, options)

  useEffect(() => {
    lease.users += 1
    if (lease.releaseTimer) {
      // A new card of the same paper mounted before the deferred release fired:
      // the lease simply stays with the deck.
      clearTimeout(lease.releaseTimer)
      lease.releaseTimer = null
    }
    if (lease.state.status === 'lost' || lease.state.status === 'claiming') {
      // A mount onto a lost/never-acquired lease asks for it again; an
      // in-flight acquisition is already running and will settle it.
      if (lease.state.status === 'lost') void acquire(adapter, ref, lease)
    } else if (!lease.timer) {
      // The previous mount stopped the heartbeat on its way out; resume it.
      lease.timer = setInterval(() => void renew(adapter, lease), lease.heartbeatMs)
    }
    return () => {
      lease.users -= 1
      if (lease.users > 0) return
      stopHeartbeat(lease)
      const held = lease.state.claim
      lease.releaseTimer = setTimeout(() => {
        lease.releaseTimer = null
        if (lease.users > 0) return
        const byPaper = leases.get(adapter)
        byPaper?.delete(leaseKey(ref))
        if (held) void adapter.releaseClaim(held).catch(() => undefined)
      }, lease.releaseGraceMs)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps -- one subscription per (adapter, paper)
  }, [lease])

  const subscribe = useCallback((listener: () => void) => {
    lease.listeners.add(listener)
    return () => {
      lease.listeners.delete(listener)
    }
  }, [lease])
  const snapshot = useCallback(() => lease.state, [lease])
  const state = useSyncExternalStore(subscribe, snapshot, snapshot)

  const reclaim = useCallback(() => {
    stopHeartbeat(lease)
    void acquire(adapter, ref, lease)
  }, [adapter, ref, lease])

  return { ...state, reclaim }
}
