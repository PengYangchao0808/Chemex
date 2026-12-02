/**
 * Renderer harness for the cloud UI tests.
 *
 * `CloudAdapter` against the contract-level stub, plus an injected socket factory
 * so live frames can be pushed deterministically into a mounted workbench.
 */
import { render } from '@testing-library/react'
import type { ReactElement } from 'react'

import type { LiveSocketLike } from '../../src/adapters/cloud/live'
import { CloudAdapter } from '../../src/adapters/cloud/CloudAdapter'
import { CloudWorkbench } from '../../src/collaboration/CloudWorkbench'
import type { StubServer } from './stubServer'

export class FakeSocket implements LiveSocketLike {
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

  open(): void {
    this.emit('open')
  }

  message(frame: unknown): void {
    this.emit('message', { data: JSON.stringify(frame) })
  }

  drop(reason = 'socket closed'): void {
    this.emit('close', { reason })
  }
}

export interface SocketHub {
  sockets: FakeSocket[]
  factory: (url: string) => LiveSocketLike
  latest(): FakeSocket
}

export function socketHub(): SocketHub {
  const sockets: FakeSocket[] = []
  return {
    sockets,
    factory: (url) => {
      const socket = new FakeSocket(url)
      sockets.push(socket)
      return socket
    },
    latest() {
      const socket = sockets.at(-1)
      if (!socket) throw new Error('no live socket was opened')
      return socket
    },
  }
}

export function actorFetch(actor: string): typeof fetch {
  return (input, init) => {
    const headers = new Headers(init?.headers)
    headers.set('x-chemex-actor', actor)
    return fetch(input as RequestInfo, { ...init, headers })
  }
}

export interface MountedCloud {
  cloud: CloudAdapter
  hub: SocketHub
  opened: { url: string; filename: string }[]
}

export function mountCloudWorkbench(
  server: StubServer,
  actor: string,
  hash: string,
  options: { tickMs?: number; now?: () => number } = {},
): MountedCloud {
  window.location.hash = hash
  const hub = socketHub()
  const opened: { url: string; filename: string }[] = []
  const cloud = new CloudAdapter({
    baseUrl: server.baseUrl,
    fetchImpl: actorFetch(actor),
    webSocketFactory: hub.factory,
    now: options.now,
    backoff: { initialMs: 1, maxMs: 2, factor: 1 },
    downloadEnvironment: {
      createObjectURL: () => 'blob:stub',
      revokeObjectURL: () => undefined,
      openAnchor: (url, filename) => {
        opened.push({ url, filename })
      },
    },
  })
  const tree: ReactElement = (
    <CloudWorkbench adapter={cloud} tickMs={options.tickMs ?? 25} onPatchDownload={() => undefined} />
  )
  render(tree)
  return { cloud, hub, opened }
}
