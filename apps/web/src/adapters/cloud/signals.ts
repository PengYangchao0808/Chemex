/**
 * Cloud-only side channel of `CloudAdapter`.
 *
 * `DataAdapter` (contracts/v2/api.ts) is deliberately unaware of leases, version
 * conflicts, live-stream health and chemistry-proxy outages: the local backend
 * answers those synchronously. On the public deployment they are *events*, and
 * the collaboration UI has to render them (read-only lease state, local/server
 * comparison, reconnect status, retry). This module is the single place those
 * events are typed and fanned out; it is not part of the frozen contract, so
 * nothing in `shell/`, `deck/` or `catalog/` imports it.
 */
import type { ErrorCode } from '../../../../../contracts/v2/api'
import type { Claim, Id, Ref } from '../../../../../contracts/v2/model'
import { t } from '../../i18n'

/** How many events a live stream applied before the last reconnect. */
export type LiveStatus = {
  status: 'idle' | 'connecting' | 'open' | 'reconnecting' | 'resyncing' | 'closed'
  /** Last `seq` this client applied; the resume cursor sent on reconnect. */
  after_seq: number
  attempt: number
  /** Number of `resync` frames the server demanded since mount. */
  resyncs: number
  /** Last socket/transport failure, verbatim (already human-readable). */
  error: string | null
}

/**
 * Lease state as the *cloud client* sees it.
 *
 * - `idle`: no paper of ours is leased.
 * - `held`: this client holds the paper (`claim` is valid until `expires_at`).
 * - `other`: another reviewer holds it (HTTP 423 `claim_held`). The deck stays
 *   fully browsable and read-only for decisions — this is not an error dialog.
 * - `lost`: our lease expired or was rejected while we thought we held it; the
 *   deck stops submitting and asks for a re-claim.
 */
export type LeaseState = {
  status: 'idle' | 'held' | 'other' | 'lost'
  claim: Claim | null
  ref: Ref | null
  /** Server clock instant the current lease expires (ISO 8601 UTC). */
  expires_at: string | null
  /** Seconds left, floored at 0. Updated by `tick`/`renew`/`acquire`. */
  ttl_seconds: number
  /** Set when `status === 'other'`: the lease that blocked us expired then. */
  blocked_until: string | null
  error: string | null
}

/** One 409 snapshot: the rejected command plus the server's current version. */
export type ConflictState = {
  /** Reaction the rejected command targeted. */
  ref: Ref & { reaction_id: Id }
  /** The exact command the deck tried to commit (draft preserved). */
  command: {
    client_op_id: Id
    claim_id: Id
    expected_version: number
    operation: string
  }
  /** Server version at the moment of the 409 (from the frozen error body). */
  server_version: number | null
  occurred_at: string
}

/** Chemistry-proxy health, shared by `/chem/render`, `/chem/ocsr`, `/chem/parse`. */
export type ChemistryHealth = {
  status: 'ok' | 'degraded' | 'down'
  /** Last failing operation; `null` while healthy. */
  operation: 'render' | 'ocsr' | 'parse' | 'native_read' | 'native_write' | null
  message: string | null
  at: string | null
  /** `true` once a retry closure is registered and can be replayed. */
  retryable: boolean
}

/** Everything the collaboration layer needs for one render, in one snapshot. */
export type CloudState = {
  lease: LeaseState
  live: LiveStatus
  chemistry: ChemistryHealth
}

export type CloudSignal =
  | { kind: 'state'; state: CloudState }
  | { kind: 'conflict'; conflict: ConflictState }
  | { kind: 'live_event'; ref: Ref; seq: number; event_kind: string }
  | { kind: 'resync'; ref: Ref }

const IDLE_LEASE: LeaseState = {
  status: 'idle', claim: null, ref: null, expires_at: null, ttl_seconds: 0,
  blocked_until: null, error: null,
}

const IDLE_LIVE: LiveStatus = {
  status: 'idle', after_seq: 0, attempt: 0, resyncs: 0, error: null,
}

const HEALTHY: ChemistryHealth = { status: 'ok', operation: null, message: null, at: null, retryable: false }

/** Frozen error codes that mean "the chemistry proxy is unreachable", not "bad input". */
export const CHEMISTRY_OUTAGE_CODES: readonly (ErrorCode | 'network_error')[] = [
  'provider_unavailable',
  'unsupported',
  'network_error',
]

function cloneLease(lease: LeaseState): LeaseState {
  return { ...lease, claim: lease.claim ? { ...lease.claim } : null, ref: lease.ref ? { ...lease.ref } : null }
}

/**
 * Internal mutable state + subscription fan-out.
 *
 * Deliberately tiny and dependency-free: `CloudAdapter` owns one instance, the
 * React hook in `collaboration/` reads snapshots and re-renders on each signal.
 */
export class CloudSignalHub {
  private lease: LeaseState = cloneLease(IDLE_LEASE)
  private live: LiveStatus = { ...IDLE_LIVE }
  private chemistry: ChemistryHealth = { ...HEALTHY }
  private listeners = new Set<(signal: CloudSignal) => void>()
  private now: () => number

  constructor(now: () => number = Date.now) {
    this.now = now
  }

  on(listener: (signal: CloudSignal) => void): () => void {
    this.listeners.add(listener)
    return () => {
      this.listeners.delete(listener)
    }
  }

  state(): CloudState {
    const lease = cloneLease(this.lease)
    // TTL is derived on read so a 1 Hz tick needs no writes of its own.
    lease.ttl_seconds = this.remainingSeconds(lease.expires_at)
    return { lease, live: { ...this.live }, chemistry: { ...this.chemistry } }
  }

  remainingSeconds(expiresAt: string | null): number {
    if (!expiresAt) return 0
    const at = Date.parse(expiresAt)
    if (Number.isNaN(at)) return 0
    return Math.max(0, Math.ceil((at - this.now()) / 1000))
  }

  private emit(signal: CloudSignal): void {
    for (const listener of this.listeners) {
      try {
        listener(signal)
      } catch {
        // A broken subscriber must not stop the other publishers.
      }
    }
  }

  private emitState(): void {
    this.emit({ kind: 'state', state: this.state() })
  }

  /* -------------------------------- lease -------------------------------- */

  setLease(lease: LeaseState): void {
    this.lease = cloneLease(lease)
    this.emitState()
  }

  leaseHeld(claim: Claim): void {
    this.setLease({
      status: 'held',
      claim,
      ref: { project_id: claim.project_id, paper_id: claim.paper_id },
      expires_at: claim.expires_at,
      ttl_seconds: this.remainingSeconds(claim.expires_at),
      blocked_until: null,
      error: null,
    })
  }

  leaseOther(ref: Ref, blockedUntil: string | null, message: string | null): void {
    this.setLease({
      status: 'other',
      claim: null,
      ref: { ...ref },
      expires_at: null,
      ttl_seconds: 0,
      blocked_until: blockedUntil,
      error: message,
    })
  }

  leaseLost(message: string | null): void {
    const previous = this.lease
    this.setLease({
      ...previous,
      status: 'lost',
      claim: null,
      ttl_seconds: 0,
      error: message,
    })
  }

  leaseIdle(): void {
    this.setLease(IDLE_LEASE)
  }

  /** Re-emit the current lease so a 1 Hz countdown re-renders. */
  tick(): void {
    if (this.lease.status !== 'held' && this.lease.status !== 'other') return
    if (this.lease.status === 'held' && this.remainingSeconds(this.lease.expires_at) <= 0) {
      this.leaseLost(t('The review lease expired locally — re-claim the paper to submit.'))
      return
    }
    this.emitState()
  }

  /* --------------------------------- live -------------------------------- */

  patchLive(patch: Partial<LiveStatus>): void {
    this.live = { ...this.live, ...patch }
    this.emitState()
  }

  liveSnapshot(): LiveStatus {
    return { ...this.live }
  }

  emitLiveEvent(ref: Ref, seq: number, eventKind: string): void {
    if (seq > this.live.after_seq) this.live = { ...this.live, after_seq: seq }
    this.emit({ kind: 'live_event', ref: { ...ref }, seq, event_kind: eventKind })
    this.emitState()
  }

  emitResync(ref: Ref): void {
    this.live = { ...this.live, resyncs: this.live.resyncs + 1 }
    this.emit({ kind: 'resync', ref: { ...ref } })
    this.emitState()
  }

  /* ------------------------------- chemistry ----------------------------- */

  chemistryDown(operation: ChemistryHealth['operation'], message: string, retryable: boolean): void {
    this.chemistry = {
      status: 'down',
      operation,
      message,
      at: new Date(this.now()).toISOString(),
      retryable,
    }
    this.emitState()
  }

  chemistryOk(): void {
    if (this.chemistry.status === 'ok') return
    this.chemistry = { ...HEALTHY }
    this.emitState()
  }

  chemistrySnapshot(): ChemistryHealth {
    return { ...this.chemistry }
  }

  /* ------------------------------- conflict ------------------------------ */

  emitConflict(conflict: ConflictState): void {
    this.emit({ kind: 'conflict', conflict })
  }
}
