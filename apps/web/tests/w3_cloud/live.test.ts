/**
 * W3-B unit gate 2 — `/live` resume (§3.3 rule 5).
 *
 * The socket is injected, so the reconnect ladder is exercised deterministically:
 * exponential backoff (500 → 1 s → 2 s … capped), `after_seq` resume from the
 * last applied frame, `resync` and `seq`-gap both asking for a snapshot *without*
 * touching any card state, and malformed frames never advancing the cursor.
 */
import { describe, expect, it } from 'vitest'

import type { LiveEvent, Ref } from '../../../../contracts/v2/model'
import { CloudAdapter } from '../../src/adapters/cloud/CloudAdapter'
import {
  DEFAULT_BACKOFF, LiveStream, backoffDelay, liveSocketUrl, parseLiveFrame,
  type LiveSocketLike,
} from '../../src/adapters/cloud/live'

const REF: Ref = { project_id: 'proj_public_demo', paper_id: 'p05' }

class FakeSocket implements LiveSocketLike {
  readonly url: string
  listeners = new Map<string, Set<(event: unknown) => void>>()
  closed = false

  constructor(url: string) {
    this.url = url
  }

  addEventListener(type: string, listener: (event: unknown) => void): void {
    const bucket = this.listeners.get(type) ?? new Set()
    bucket.add(listener)
    this.listeners.set(type, bucket)
  }

  removeEventListener(type: string, listener: (event: unknown) => void): void {
    this.listeners.get(type)?.delete(listener)
  }

  close(): void {
    this.closed = true
  }

  emit(type: string, payload?: unknown): void {
    for (const listener of this.listeners.get(type) ?? []) listener(payload)
  }

  message(event: LiveEvent): void {
    this.emit('message', { data: JSON.stringify(event) })
  }
}

function event(seq: number, kind: LiveEvent['kind'] = 'review_committed'): LiveEvent {
  return {
    project_id: REF.project_id,
    paper_id: REF.paper_id,
    seq,
    kind,
    reaction_ids: ['rx.one'],
    event_ids: [`ev.${seq}`],
  }
}

interface Rig {
  stream: LiveStream
  sockets: FakeSocket[]
  timers: { handler: () => void; delay: number }[]
  events: LiveEvent[]
  snapshots: { reason: 'resync' | 'gap'; expected: number; received: number | null }[]
  phases: string[]
  runNextTimer(): void
}

function rig(initialAfterSeq: number): Rig {
  const sockets: FakeSocket[] = []
  const timers: { handler: () => void; delay: number }[] = []
  const events: LiveEvent[] = []
  const snapshots: Rig['snapshots'] = []
  const phases: string[] = []
  const stream = new LiveStream({
    ref: REF,
    afterSeq: initialAfterSeq,
    url: (cursor) => liveSocketUrl('http://127.0.0.1:9/api/v2', REF, cursor, 'http://127.0.0.1:9'),
    factory: (url) => {
      const socket = new FakeSocket(url)
      sockets.push(socket)
      return socket
    },
    onEvent: (frame) => events.push(frame),
    onSnapshotNeeded: (reason, expected, received) => snapshots.push({ reason, expected, received }),
    onPhase: (phase) => phases.push(phase),
    setTimeoutImpl: (handler, delay) => {
      timers.push({ handler, delay })
      return timers.length
    },
    clearTimeoutImpl: () => undefined,
  })
  return {
    stream,
    sockets,
    timers,
    events,
    snapshots,
    phases,
    runNextTimer: () => {
      const next = timers.shift()
      if (!next) throw new Error('no scheduled reconnect')
      next.handler()
    },
  }
}

describe('live reconnect policy', () => {
  it('backs off exponentially and caps at 30 s', () => {
    expect(backoffDelay(1)).toBe(500)
    expect(backoffDelay(2)).toBe(1000)
    expect(backoffDelay(3)).toBe(2000)
    expect(backoffDelay(7)).toBe(32_000 > DEFAULT_BACKOFF.maxMs ? DEFAULT_BACKOFF.maxMs : 32_000)
    expect(backoffDelay(50)).toBe(30_000)
  })

  it('reconnects with the last applied seq and resets the ladder on open', () => {
    const r = rig(0)
    r.stream.start()
    expect(r.sockets).toHaveLength(1)
    expect(r.sockets[0]?.url).toContain('after_seq=0')

    r.sockets[0]!.emit('open')
    r.sockets[0]!.message(event(1))
    r.sockets[0]!.message(event(2))
    expect(r.stream.appliedSeq).toBe(2)

    r.sockets[0]!.emit('close', { reason: 'network blip' })
    expect(r.stream.currentPhase).toBe('reconnecting')
    expect(r.timers).toHaveLength(1)
    expect(r.timers[0]?.delay).toBe(500)

    r.runNextTimer()
    expect(r.sockets).toHaveLength(2)
    expect(r.sockets[1]?.url).toContain('after_seq=2')
    r.sockets[1]!.emit('open')
    expect(r.stream.currentPhase).toBe('open')
    expect(r.stream.currentAttempt).toBe(0)
    r.stream.stop()
  })

  it('doubles the delay for consecutive failures and stops after stop()', () => {
    const r = rig(0)
    r.stream.start()
    r.sockets[0]!.emit('close', { reason: 'down' })
    r.runNextTimer()
    r.sockets[1]!.emit('close', { reason: 'still down' })
    expect(r.timers[0]?.delay).toBe(1000)
    r.stream.stop()
    expect(r.stream.currentPhase).toBe('closed')
    expect(r.timers).toHaveLength(1)
  })

  it('asks for the snapshot on an explicit resync and on a seq gap, keeping the cursor', () => {
    const r = rig(0)
    r.stream.start()
    r.sockets[0]!.emit('open')
    r.sockets[0]!.message(event(5))
    expect(r.events.map((frame) => frame.seq)).toEqual([5])

    // A hole: frames 6..8 were missed while reconnecting.
    r.sockets[0]!.message(event(9))
    expect(r.snapshots).toEqual([{ reason: 'gap', expected: 6, received: 9 }])
    expect(r.stream.appliedSeq).toBe(9)

    r.sockets[0]!.message(event(10, 'resync'))
    expect(r.snapshots.at(-1)).toEqual({ reason: 'resync', expected: 10, received: 10 })
    expect(r.stream.currentPhase).toBe('resyncing')
    r.stream.stop()
  })

  it('ignores malformed frames without advancing the cursor', () => {
    const r = rig(3)
    r.stream.start()
    r.sockets[0]!.emit('open')
    expect(parseLiveFrame('not json')).toBeNull()
    expect(parseLiveFrame({ kind: 'review_committed' })).toBeNull()
    expect(parseLiveFrame({ seq: 4, kind: 'review_committed' })).not.toBeNull()
    r.sockets[0]!.emit('message', { data: 'not json' })
    r.sockets[0]!.emit('message', { data: JSON.stringify({ kind: 'no-seq' }) })
    expect(r.stream.appliedSeq).toBe(3)
    r.stream.stop()
  })
})

describe('CloudAdapter live wiring', () => {
  it('publishes live status + resync count through the signal hub', async () => {
    const sockets: FakeSocket[] = []
    const cloud = new CloudAdapter({
      baseUrl: 'http://127.0.0.1:9/api/v2',
      fetchImpl: fetch,
      webSocketFactory: (url) => {
        const socket = new FakeSocket(url)
        sockets.push(socket)
        return socket
      },
      backoff: { initialMs: 1, maxMs: 1, factor: 1 },
    })
    const received: LiveEvent[] = []
    const snapshots: string[] = []
    const stop = cloud.subscribe(REF, 0, (frame) => received.push(frame), (reason) => snapshots.push(reason))
    sockets[0]!.emit('open')
    expect(cloud.state().live.status).toBe('open')
    sockets[0]!.message(event(2))
    expect(cloud.state().live.after_seq).toBe(2)
    sockets[0]!.message(event(3, 'resync'))
    expect(snapshots).toEqual(['resync'])
    expect(cloud.state().live.resyncs).toBe(1)
    expect(received.map((frame) => frame.seq)).toEqual([2, 3])
    stop()
    await new Promise((resolve) => setTimeout(resolve, 5))
    expect(cloud.state().live.status).toBe('closed')
  })
})
