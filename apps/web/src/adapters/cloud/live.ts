/**
 * `/live` WebSocket client with resume (搂3.3 rule 5).
 *
 * The frozen rule: compare `seq` on every frame, refetch the paper snapshot on a
 * gap or on an explicit `resync`, and reconnect with the last applied `seq` as
 * `after_seq`. This module owns exactly that state machine and nothing else; it
 * never touches React, and the socket factory is injectable so the reconnect
 * ladder is testable without a browser or a server.
 *
 * Nothing here retries a *write*. A dropped socket only ever causes a snapshot
 * refetch; the reviewer's unsubmitted draft is not this layer's business.
 */
import type { LiveEvent, Ref } from '../../../../../contracts/v2/model'
import { t } from '../../i18n'

/** The subset of `WebSocket` this client uses (satisfied by the browser and by fakes). */
export interface LiveSocketLike {
  addEventListener(type: 'message' | 'open' | 'close' | 'error', listener: (event: unknown) => void): void
  removeEventListener(type: 'message' | 'open' | 'close' | 'error', listener: (event: unknown) => void): void
  close(): void
}

export type LiveSocketFactory = (url: string) => LiveSocketLike

export interface LiveBackoff {
  /** First retry delay in ms (default 500). */
  initialMs: number
  /** Ceiling (default 30 000, i.e. a reviewer can leave the tab open all day). */
  maxMs: number
  /** Multiplier per failed attempt (default 2). */
  factor: number
}

export const DEFAULT_BACKOFF: LiveBackoff = { initialMs: 500, maxMs: 30_000, factor: 2 }

function segment(value: string): string {
  return encodeURIComponent(value)
}

/**
 * `/live` socket URL for a paper.
 *
 * The §3.3 path shape is the same one `LocalAdapter.subscribe` builds; it is
 * repeated here because the reconnect ladder needs to rebuild the URL for every
 * attempt with a fresh cursor. The contract test compares both adapters' socket
 * URLs so the two cannot drift apart silently.
 */
export function liveSocketUrl(baseUrl: string, ref: Ref, afterSeq: number, origin?: string): string {
  const base = origin ?? (typeof window === 'undefined' ? 'http://127.0.0.1' : window.location.href)
  const url = new URL(
    `${baseUrl}/projects/${segment(ref.project_id)}/papers/${segment(ref.paper_id)}/live?after_seq=${afterSeq}`,
    base,
  )
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

/** Deterministic delay ladder: 500, 1000, 2000, 鈥?capped at `maxMs`, no jitter. */
export function backoffDelay(attempt: number, backoff: LiveBackoff = DEFAULT_BACKOFF): number {
  const exponent = Math.max(0, attempt - 1)
  return Math.min(backoff.maxMs, backoff.initialMs * backoff.factor ** exponent)
}

export type LivePhase = 'idle' | 'connecting' | 'open' | 'reconnecting' | 'resyncing' | 'closed'

export interface LiveStreamOptions {
  ref: Ref
  /** Initial resume cursor (usually 0, or the snapshot's `seq`). */
  afterSeq: number
  /** Build the socket URL for a given cursor; `baseUrl` handling stays in the adapter. */
  url: (afterSeq: number) => string
  factory: LiveSocketFactory
  onEvent: (event: LiveEvent) => void
  /** Called on `resync` frames and on detected `seq` gaps: refetch the snapshot. */
  onSnapshotNeeded: (reason: 'resync' | 'gap', expectedSeq: number, receivedSeq: number | null) => void
  onPhase: (phase: LivePhase, detail: { attempt: number; afterSeq: number; error: string | null }) => void
  backoff?: LiveBackoff
  /** Injectable timers so the reconnect ladder runs instantly under test. */
  setTimeoutImpl?: (handler: () => void, timeout: number) => unknown
  clearTimeoutImpl?: (handle: unknown) => void
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

/** Parse one frame into a `LiveEvent`, returning `null` for anything off-contract. */
export function parseLiveFrame(data: unknown): LiveEvent | null {
  let payload: unknown = data
  if (typeof data === 'string') {
    try {
      payload = JSON.parse(data)
    } catch {
      return null
    }
  }
  if (!isRecord(payload)) return null
  const seq = payload['seq']
  const kind = payload['kind']
  if (typeof seq !== 'number' || !Number.isInteger(seq) || seq < 0) return null
  if (typeof kind !== 'string') return null
  return payload as unknown as LiveEvent
}

export class LiveStream {
  private readonly options: LiveStreamOptions
  private readonly timers: { set: (h: () => void, ms: number) => unknown; clear: (h: unknown) => void }
  private stopped = false
  private attempt = 0
  private phase: LivePhase = 'idle'
  private lastSeq: number
  private reconnectHandle: unknown = null
  private detach: (() => void) | null = null

  constructor(options: LiveStreamOptions) {
    this.options = options
    this.lastSeq = options.afterSeq
    this.timers = {
      set: options.setTimeoutImpl ?? ((handler, ms) => setTimeout(handler, ms)),
      clear: options.clearTimeoutImpl ?? ((handle) => clearTimeout(handle as ReturnType<typeof setTimeout>)),
    }
  }

  /** Cursor the *next* reconnect will send as `after_seq`. */
  get appliedSeq(): number {
    return this.lastSeq
  }

  get currentAttempt(): number {
    return this.attempt
  }

  get currentPhase(): LivePhase {
    return this.phase
  }

  start(): void {
    if (this.stopped) return
    this.connect()
  }

  stop(): void {
    if (this.stopped) return
    this.stopped = true
    this.detachSocket()
    if (this.reconnectHandle !== null) {
      this.timers.clear(this.reconnectHandle)
      this.reconnectHandle = null
    }
    this.setPhase('closed', null)
  }

  private setPhase(phase: LivePhase, error: string | null): void {
    this.phase = phase
    this.options.onPhase(phase, { attempt: this.attempt, afterSeq: this.lastSeq, error })
  }

  private connect(): void {
    if (this.stopped) return
    this.setPhase(this.attempt === 0 ? 'connecting' : 'reconnecting', null)
    let socket: LiveSocketLike
    try {
      socket = this.options.factory(this.options.url(this.lastSeq))
    } catch (cause) {
      this.scheduleReconnect(cause instanceof Error ? cause.message : String(cause))
      return
    }
    let closedOnce = false

    const onOpen = (): void => {
      if (closedOnce) return
      this.attempt = 0
      this.setPhase('open', null)
    }
    const onMessage = (event: unknown): void => {
      const data = isRecord(event) && 'data' in event ? (event as { data: unknown }).data : event
      const parsed = parseLiveFrame(data)
      if (!parsed || typeof parsed.reaction_ids === 'undefined') {
        // A frame the contract cannot describe is ignored: it must not tear the
        // session down nor advance the resume cursor.
        return
      }
      this.handleEvent(parsed)
    }
    const onClose = (event: unknown): void => {
      if (closedOnce) return
      closedOnce = true
      const reason = isRecord(event) && typeof event['reason'] === 'string' && event['reason'] !== ''
        ? event['reason'] as string
        : t('the live connection closed')
      this.teardownSocket()
      if (this.stopped) return
      this.scheduleReconnect(reason)
    }
    const onError = (): void => {
      // `close` follows `error` for real sockets; fake sockets may only fire this.
      if (closedOnce || this.stopped) return
      closedOnce = true
      this.teardownSocket()
      this.scheduleReconnect(t('the live connection errored'))
    }

    socket.addEventListener('open', onOpen)
    socket.addEventListener('message', onMessage)
    socket.addEventListener('close', onClose)
    socket.addEventListener('error', onError)
    this.detach = () => {
      socket.removeEventListener('open', onOpen)
      socket.removeEventListener('message', onMessage)
      socket.removeEventListener('close', onClose)
      socket.removeEventListener('error', onError)
      socket.close()
    }
  }

  private handleEvent(event: LiveEvent): void {
    const seq = event.seq
    if (event.kind === 'resync') {
      this.lastSeq = Math.max(this.lastSeq, seq)
      this.setPhase('resyncing', null)
      this.options.onSnapshotNeeded('resync', this.lastSeq, seq)
      this.options.onEvent(event)
      return
    }
    const expected = this.lastSeq + 1
    if (seq > expected && this.lastSeq > 0) {
      // A hole means frames were missed while the socket was down: refetch the
      // snapshot and keep streaming; the server may resend nothing.
      this.lastSeq = Math.max(this.lastSeq, seq)
      this.setPhase('resyncing', null)
      this.options.onSnapshotNeeded('gap', expected, seq)
      this.options.onEvent(event)
      return
    }
    if (seq > this.lastSeq) this.lastSeq = seq
    this.options.onEvent(event)
  }

  private scheduleReconnect(error: string): void {
    if (this.stopped) return
    this.attempt += 1
    const delay = backoffDelay(this.attempt, this.options.backoff ?? DEFAULT_BACKOFF)
    this.setPhase('reconnecting', error)
    this.reconnectHandle = this.timers.set(() => {
      this.reconnectHandle = null
      this.connect()
    }, delay)
  }

  private teardownSocket(): void {
    if (this.detach) {
      this.detach()
      this.detach = null
    }
  }

  private detachSocket(): void {
    this.teardownSocket()
  }
}
