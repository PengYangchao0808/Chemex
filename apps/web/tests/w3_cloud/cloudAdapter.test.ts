/**
 * W3-B unit gate 1 鈥?`CloudAdapter` implements the frozen `DataAdapter`.
 *
 * Everything here runs against the contract-level HTTP stub (`stubServer.ts`),
 * i.e. real requests, real envelopes, real 423/409 status codes. The parity case
 * records the wire calls of `CloudAdapter` and `LocalAdapter` for the same call
 * sequence and asserts they are byte-identical, so "same UI, two backends" is a
 * checked property instead of a claim.
 */
import { afterAll, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import type { DataAdapter } from '../../../../contracts/v2/api'
import type { Reaction, ReviewCommand } from '../../../../contracts/v2/model'
import { ChemexApiError, isChemexApiError } from '../../src/adapters/local/errors'
import { LocalAdapter } from '../../src/adapters/local/LocalAdapter'
import { CloudAdapter } from '../../src/adapters/cloud/CloudAdapter'
import type { LiveSocketLike } from '../../src/adapters/cloud/live'
import { startStubServer, type StubServer } from './stubServer'
import { PAPER_A, PAPER_B, REVIEWER_A, REVIEWER_B, resetStubStore } from './stubSeed'

let server: StubServer

beforeAll(async () => {
  server = await startStubServer()
})

afterAll(async () => {
  await server.close()
})

beforeEach(() => {
  resetStubStore(server.store)
})

function adapter(actor: string): CloudAdapter {
  const fetchImpl: typeof fetch = (input, init) => {
    const headers = new Headers(init?.headers)
    headers.set('x-chemex-actor', actor)
    return fetch(input as RequestInfo, { ...init, headers })
  }
  return new CloudAdapter({ baseUrl: server.baseUrl, fetchImpl })
}

class FakeSocket implements LiveSocketLike {
  readonly url: string
  listeners = new Map<string, Set<(event: unknown) => void>>()
  closed = false

  constructor(url: string) {
    this.url = url
  }

  addEventListener(type: 'message' | 'open' | 'close' | 'error', listener: (event: unknown) => void): void {
    const bucket = this.listeners.get(type) ?? new Set()
    bucket.add(listener)
    this.listeners.set(type, bucket)
  }

  removeEventListener(type: 'message' | 'open' | 'close' | 'error', listener: (event: unknown) => void): void {
    this.listeners.get(type)?.delete(listener)
  }

  close(): void {
    this.closed = true
  }

  emit(type: string, payload?: unknown): void {
    for (const listener of this.listeners.get(type) ?? []) listener(payload)
  }
}

async function firstReaction(cloud: CloudAdapter, paperId = PAPER_A): Promise<Reaction> {
  const page = await cloud.listReactions({ project_id: 'proj_public_demo', paper_id: paperId }, {
    cursor: null, limit: 20, status: null, abnormal_only: false, scope_label: null,
  })
  const reaction = page.items[0]
  if (!reaction) throw new Error('stub paper has no reactions')
  return reaction
}

function verifyCommand(reaction: Reaction, claimId: string, clientOpId: string): ReviewCommand {
  return {
    project_id: reaction.project_id,
    paper_id: reaction.paper_id,
    reaction_id: reaction.reaction_id,
    client_op_id: clientOpId,
    claim_id: claimId,
    expected_version: reaction.version,
    operation: { kind: 'verify', checks: reaction.checks },
  }
}

describe('CloudAdapter 路 contract surface', () => {
  it('reports cloud mode and forces the public capability set', async () => {
    const session = await adapter(REVIEWER_A).session()
    expect(session.mode).toBe('cloud')
    expect(session.capabilities.workspace_write).toBe(false)
    expect(session.capabilities.native_clipboard).toBe(false)
    expect(session.capabilities.review).toBe(true)
    expect(session.actor.actor_id).toBe(REVIEWER_A)
  })

  it('refuses V1 package imports locally instead of faking a cloud import', async () => {
    const cloud = adapter(REVIEWER_A)
    await expect(cloud.importPackage('proj_public_demo', new Blob(['{}']))).rejects.toMatchObject({
      code: 'unsupported',
    })
  })

  it('pins the same 搂3.3 paths as LocalAdapter for the whole read surface', async () => {
    const calls: { method: string; url: string }[] = []
    const recorder = (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      calls.push({ method: init?.method ?? 'GET', url: String(input) })
      return fetch(input, init)
    }
    const local = new LocalAdapter({ baseUrl: server.baseUrl, fetchImpl: recorder, webSocketFactory: () => new FakeSocket('local') as never })
    const cloud = new CloudAdapter({ baseUrl: server.baseUrl, fetchImpl: recorder, webSocketFactory: () => new FakeSocket('cloud') })
    const sequence: ((target: DataAdapter) => Promise<unknown>)[] = [
      (a) => a.listPapers('proj_public_demo', {
        cursor: null, limit: 10, query: '', year: null, journal: null, corresponding_author: null, status: null,
      }),
      (a) => a.getPaper({ project_id: 'proj_public_demo', paper_id: PAPER_A }),
      (a) => a.listReactions({ project_id: 'proj_public_demo', paper_id: PAPER_A }, {
        cursor: null, limit: 10, status: 'pending', abnormal_only: false, scope_label: null,
      }),
      (a) => a.getReaction({
        project_id: 'proj_public_demo', paper_id: PAPER_A, reaction_id: 'rx-does-not-exist',
      }).catch(() => undefined),
    ]
    for (const step of sequence) {
      await step(local)
      await step(cloud)
    }
    // Calls interleave local-first, so compare the even/odd halves.
    const localCalls = calls.filter((_, index) => index % 2 === 0)
    const cloudCalls = calls.filter((_, index) => index % 2 === 1)
    expect(localCalls).toEqual(cloudCalls)
    // Nested ids are encoded exactly once by both adapters.
    expect(localCalls[2]?.url).toContain('/projects/proj_public_demo/papers/p05/reactions')
    expect(localCalls[3]?.url).toContain('rx-does-not-exist')
  })

  it('builds the same `/live` socket URL as LocalAdapter', () => {
    const urls: string[] = []
    const factory = (url: string): LiveSocketLike => {
      urls.push(url)
      return new FakeSocket(url)
    }
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_A }
    const local = new LocalAdapter({ baseUrl: server.baseUrl, fetchImpl: fetch, webSocketFactory: factory as never })
    const cloud = new CloudAdapter({ baseUrl: server.baseUrl, fetchImpl: fetch, webSocketFactory: factory })
    const stopLocal = local.subscribe(ref, 7, () => undefined)
    const stopCloud = cloud.subscribe(ref, 7, () => undefined)
    expect(urls).toHaveLength(2)
    expect(urls[0]).toBe(urls[1])
    expect(urls[0]).toContain('/projects/proj_public_demo/papers/p05/live?after_seq=7')
    stopLocal()
    stopCloud()
  })

  it('reads media and context pages as bytes', async () => {
    const cloud = adapter(REVIEWER_A)
    const media = await cloud.readMedia({ project_id: 'proj_public_demo', paper_id: PAPER_A }, 'media_1')
    expect(media.size).toBeGreaterThan(0)
    const page = await cloud.readPage({ project_id: 'proj_public_demo', paper_id: PAPER_A }, 'src_workbook', 3)
    expect(page.size).toBeGreaterThan(0)
  })
})

describe('CloudAdapter 路 lease (423 read-only)', () => {
  it('publishes held state with a TTL and lets another reviewer read it as read-only', async () => {
    const mine = adapter(REVIEWER_A)
    const theirs = adapter(REVIEWER_B)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_A }

    const held = await mine.acquireClaim(ref)
    expect(mine.lease()).toMatchObject({ status: 'held', expires_at: held.expires_at })
    expect(mine.lease().ttl_seconds).toBeGreaterThan(100)

    const blocked = await theirs.acquireClaim(ref).then(
      () => null,
      (error: unknown) => error,
    )
    expect(isChemexApiError(blocked)).toBe(true)
    expect((blocked as ChemexApiError).code).toBe('claim_held')
    // Not an error dialog: the collaboration state is the read-only "other" state.
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(theirs.lease()).toMatchObject({ status: 'other', blocked_until: held.expires_at })
    expect(theirs.lease().claim).toBeNull()
  })

  it('renews the lease and releases it on leave', async () => {
    const cloud = adapter(REVIEWER_A)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_B }
    const claim = await cloud.acquireClaim(ref)
    const renewed = await cloud.renewClaim(claim)
    expect(renewed.claim_id).toBe(claim.claim_id)
    expect(Date.parse(renewed.expires_at)).toBeGreaterThanOrEqual(Date.parse(claim.expires_at))
    await cloud.releaseClaim(renewed)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(cloud.lease().status).toBe('idle')
  })

  it('keeps the renewed lease when an older acquisition of the same claim id is released late', async () => {
    // The same subject resumes one claim id, so a deck remount / page refresh
    // produces a second acquisition of the *same* id. The previous owner's
    // "release on leave" answers after that and must not blank the live lease.
    const cloud = adapter(REVIEWER_A)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_B }
    const first = await cloud.acquireClaim(ref)
    const renewed = await cloud.renewClaim(first)
    await cloud.acquireClaim(ref) // the refreshed page / remounted deck
    await cloud.releaseClaim(first)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(cloud.lease().status).toBe('held')
    expect(cloud.lease().claim?.claim_id).toBe(first.claim_id)
    expect(Date.parse(cloud.lease().expires_at as string)).toBeGreaterThanOrEqual(Date.parse(renewed.expires_at))
  })

  it('releasing the previous paper never blanks the lease state of the paper now shown', async () => {
    const other = adapter(REVIEWER_B)
    await other.acquireClaim({ project_id: 'proj_public_demo', paper_id: PAPER_A }) // A is busy
    const cloud = adapter(REVIEWER_A)
    const leftBehind = await cloud.acquireClaim({ project_id: 'proj_public_demo', paper_id: PAPER_B })
    // The reviewer moves to paper A: 423, read-only.
    await cloud.acquireClaim({ project_id: 'proj_public_demo', paper_id: PAPER_A }).catch(() => undefined)
    expect(cloud.lease().status).toBe('other')
    // The deferred release of paper B answers afterwards.
    await cloud.releaseClaim(leftBehind)
    await new Promise((resolve) => setTimeout(resolve, 0))
    expect(cloud.lease().status).toBe('other')
    expect(cloud.lease().ref?.paper_id).toBe(PAPER_A)
  })

  it('marks a lease lost when the server no longer honours it', async () => {
    const cloud = adapter(REVIEWER_A)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_A }
    const claim = await cloud.acquireClaim(ref)
    server.store.claims[PAPER_A] = { ...server.store.claims[PAPER_A]!, claim_id: 'someone-else' }
    await expect(cloud.renewClaim(claim)).rejects.toMatchObject({ code: 'claim_expired' })
    expect(cloud.lease().status).toBe('lost')
  })
})

describe('CloudAdapter 路 409 keeps the draft, never auto-overwrites', () => {
  it('records the conflict with the server version and writes nothing', async () => {
    const a = adapter(REVIEWER_A)
    const b = adapter(REVIEWER_B)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_A }
    const reaction = await firstReaction(a)
    // B reads the entry *before* A commits, so B's command carries v1 鈥?the
    // stale-version case 搂3.3 rule 2 turns into a 409.
    const stale = await firstReaction(b)
    expect(stale.version).toBe(1)

    const claimA = await a.acquireClaim(ref)
    const firstAck = await a.submit(verifyCommand(reaction, claimA.claim_id, 'op-a-1'))
    expect(firstAck.event.next_version).toBe(2)

    await a.releaseClaim(claimA)
    const claimB = await b.acquireClaim(ref)
    const before = server.store.events.length
    const failure = await b.submit(verifyCommand(stale, claimB.claim_id, 'op-b-1')).then(
      () => null,
      (error: unknown) => error,
    )
    expect((failure as ChemexApiError).code).toBe('version_conflict')
    expect((failure as ChemexApiError).currentVersion).toBe(2)

    const conflict = b.currentConflict()
    expect(conflict).not.toBeNull()
    expect(conflict?.server_version).toBe(2)
    expect(conflict?.command.expected_version).toBe(1)
    expect(conflict?.command.operation).toBe('verify')
    // Nothing was written behind the reviewer's back.
    expect(server.store.events.length).toBe(before)
    expect(await b.getReaction({
      project_id: 'proj_public_demo', paper_id: PAPER_A, reaction_id: reaction.reaction_id,
    }).then((detail) => detail.reaction.version)).toBe(2)
  })

  it('an idempotent replay of the same client_op_id returns the original ACK', async () => {
    const cloud = adapter(REVIEWER_A)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_B }
    const reaction = await firstReaction(cloud, PAPER_B)
    const claim = await cloud.acquireClaim(ref)
    const command = verifyCommand(reaction, claim.claim_id, 'op-replay')
    const first = await cloud.submit(command)
    const second = await cloud.submit(command)
    expect(second.event.event_id).toBe(first.event.event_id)
    expect(second.seq).toBe(first.seq)
  })
})

describe('CloudAdapter 路 patch hand-back and collaboration aggregate', () => {
  it('summarises the paper patch: N events, publication, export time', async () => {
    const cloud = adapter(REVIEWER_A)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_A }
    const reaction = await firstReaction(cloud)
    const claim = await cloud.acquireClaim(ref)
    await cloud.submit(verifyCommand(reaction, claim.claim_id, 'op-patch-1'))

    const downloaded = await cloud.downloadPatch(ref)
    expect(downloaded.summary.events).toBe(1)
    expect(downloaded.summary.publication_id).toBe('pub_demo_20261201')
    expect(downloaded.summary.exported_at).toMatch(/Z$/)
    expect(downloaded.filename).toBe(`chemex.patch.p05.pub_demo_20261201.${downloaded.patch.exported_at.replace(/[:.]/g, '-')}.json`)

    let opened: { url: string; filename: string } | null = null
    const env = {
      createObjectURL: () => 'blob:stub',
      revokeObjectURL: () => undefined,
      openAnchor: (url: string, filename: string) => {
        opened = { url, filename }
      },
    }
    const { createPatchDownload } = await import('../../src/adapters/cloud/patch')
    await createPatchDownload(downloaded.patch, env).download()
    expect(opened).not.toBeNull()
    expect(opened!.filename).toBe(downloaded.filename)
  })

  it('parses the collaboration aggregate and degrades to null when absent', async () => {
    const cloud = adapter(REVIEWER_A)
    const ref = { project_id: 'proj_public_demo', paper_id: PAPER_A }
    await cloud.acquireClaim(ref)
    const snapshot = await cloud.collabSnapshot('proj_public_demo')
    expect(snapshot).not.toBeNull()
    // Two seeded papers, six entries each: the project aggregate sums both.
    expect(snapshot?.project.pending).toBe(12)
    expect(snapshot?.papers.find((paper) => paper.paper_id === PAPER_A)?.state).toBe('held_by_me')

    server.store.collaboration = false
    expect(await cloud.collabSnapshot('proj_public_demo')).toBeNull()
  })
})

describe('CloudAdapter 路 chemistry proxy outage', () => {
  it('keeps the operation retryable and clears the outage on success', async () => {
    const cloud = adapter(REVIEWER_A)
    server.store.chemistry = 'down'
    const request = {
      project_id: 'proj_public_demo',
      paper_id: PAPER_A,
      structure: { molblock_v3000: null, molblock_v2000: null, smiles: 'CCO', canonical_smiles: 'CCO', inchi: null, formula: null, mass: null, coordinate_origin: 'none', depiction: { basis: 'generated' }, source_crop_id: null },
      alignment: null,
      width: 320,
      height: 160,
    } as unknown as Parameters<typeof cloud.render>[0]
    await expect(cloud.render(request)).rejects.toMatchObject({ code: 'provider_unavailable' })
    expect(cloud.state().chemistry.status).toBe('down')
    expect(cloud.hasChemistryRetry()).toBe(true)

    server.store.chemistry = 'up'
    const rendered = await cloud.retryChemistry<{ svg: string }>()
    expect(rendered?.svg).toContain('<svg')
    expect(cloud.state().chemistry.status).toBe('ok')
    expect(cloud.hasChemistryRetry()).toBe(false)
  })
})
