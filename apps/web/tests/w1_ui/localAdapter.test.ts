/**
 * W1-B LocalAdapter gate: `/api/v2` paths, envelope handling, claim lifecycle
 * calls, media bytes and the `/live` socket, all against a recording fetch.
 *
 * The service itself is W1-A's; this file only proves the client half of the
 * frozen protocol (§3.3) and that failures surface as `ChemexApiError` with the
 * code the deck needs in order to keep the draft.
 */
import { describe, expect, it, vi } from 'vitest'
import type { ReviewCommand } from '../../../../contracts/v2/model'
import { LocalAdapter } from '../../src/adapters/local/LocalAdapter'
import { ChemexApiError } from '../../src/adapters/local/errors'

interface Recorded {
  url: string
  init: RequestInit
}

function jsonResponse(body: unknown, status = 200): Response {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: () => Promise.resolve(body),
    blob: () => Promise.resolve(new Blob([JSON.stringify(body)])),
  } as unknown as Response
}

function recordingFetch(body: unknown = { ok: true, value: {} }): { fetchImpl: typeof fetch; calls: Recorded[] } {
  const calls: Recorded[] = []
  const fetchImpl = vi.fn((url: string | URL | Request, init?: RequestInit) => {
    calls.push({ url: String(url), init: init ?? {} })
    return Promise.resolve(jsonResponse(body))
  }) as unknown as typeof fetch
  return { fetchImpl, calls }
}

const REF = { project_id: 'proj_public_demo', paper_id: 'p05' }
const REACTION_ID = 'rx.proj_public_demo.p05.B02%2Dp05%2Dr1.exp_10'
const REACTION_REF = { ...REF, reaction_id: REACTION_ID }

const COMMAND: ReviewCommand = {
  ...REACTION_REF,
  client_op_id: 'op_test',
  claim_id: 'claim_1',
  expected_version: 1,
  operation: {
    kind: 'verify',
    checks: {
      structures: { result: 'matched', evidence_ids: [], reason: null },
      conditions: { result: 'matched', evidence_ids: [], reason: null },
      outcomes: { result: 'not_reported', evidence_ids: [], reason: 'n.r.' },
      provenance: { result: 'matched', evidence_ids: [], reason: null },
    },
  },
}

describe('W1-B LocalAdapter', () => {
  it('unwraps the {ok:true,value} envelope and defaults to the same-origin API path', async () => {
    const session = {
      actor: { actor_id: 'local-dev', display_name: 'Local Reviewer' },
      mode: 'local',
      capabilities: {
        workspace_write: true, review: true, native_clipboard: false,
        ocsr: false, export_patch: true, publish: false,
      },
    }
    const { fetchImpl, calls } = recordingFetch({ ok: true, value: session })
    const adapter = new LocalAdapter({ fetchImpl })
    expect(adapter.baseUrl).toBe('/api/v2')
    expect(await adapter.session()).toEqual(session)
    expect(calls[0]!.url).toBe('/api/v2/session')
  })

  it('builds the frozen query for paper and reaction filtering', async () => {
    const { fetchImpl, calls } = recordingFetch({ ok: true, value: { items: [], next_cursor: null } })
    const adapter = new LocalAdapter({ fetchImpl })

    await adapter.listPapers('proj_public_demo', {
      cursor: null, limit: 50, query: '10.1000', year: 2024, journal: 'Org',
      corresponding_author: 'Lovelace', status: 'pending',
    })
    expect(calls[0]!.url).toBe(
      '/api/v2/projects/proj_public_demo/papers?limit=50&query=10.1000&year=2024&journal=Org&corresponding_author=Lovelace&status=pending',
    )

    await adapter.listReactions(REF, {
      cursor: null, limit: 100, status: 'flagged', abnormal_only: true, scope_label: null,
    })
    expect(calls[1]!.url).toBe(
      '/api/v2/projects/proj_public_demo/papers/p05/reactions?limit=100&status=flagged&abnormal_only=true',
    )
  })

  it('percent-encodes reaction ids that already contain percent signs', async () => {
    const { fetchImpl, calls } = recordingFetch({ ok: true, value: { reaction: {}, proposals: [], seq: 1 } })
    const adapter = new LocalAdapter({ fetchImpl })
    await adapter.getReaction(REACTION_REF)
    expect(calls[0]!.url).toBe(
      `/api/v2/projects/proj_public_demo/papers/p05/reactions/${encodeURIComponent(REACTION_ID)}`,
    )
  })

  it('uses POST/PATCH/DELETE on the claim endpoints and treats 204 as void', async () => {
    const calls: Recorded[] = []
    const fetchImpl = vi.fn((url: string | URL | Request, init?: RequestInit) => {
      calls.push({ url: String(url), init: init ?? {} })
      if (init?.method === 'DELETE') {
        return Promise.resolve({
          ok: true, status: 204,
          json: () => Promise.reject(new Error('no body')),
          blob: () => Promise.resolve(new Blob()),
        } as unknown as Response)
      }
      return Promise.resolve(jsonResponse({
        ok: true,
        value: { ...REF, claim_id: 'claim_1', actor_id: 'local-dev', expires_at: '2026-12-01T00:02:00Z' },
      }))
    }) as unknown as typeof fetch

    const adapter = new LocalAdapter({ fetchImpl })
    const claim = await adapter.acquireClaim(REF)
    expect(calls[0]!.init.method).toBe('POST')
    expect(calls[0]!.url).toBe('/api/v2/projects/proj_public_demo/papers/p05/claim')

    await adapter.renewClaim(claim)
    expect(calls[1]!.init.method).toBe('PATCH')
    expect(calls[1]!.url).toBe('/api/v2/projects/proj_public_demo/papers/p05/claim/claim_1')

    await expect(adapter.releaseClaim(claim)).resolves.toBeUndefined()
    expect(calls[2]!.init.method).toBe('DELETE')
    // Compare-and-release: the page's last known expiry travels with the DELETE.
    expect(calls[2]!.url).toBe(
      '/api/v2/projects/proj_public_demo/papers/p05/claim/claim_1?expires_at=2026-12-01T00%3A02%3A00Z',
    )
  })

  it('posts the ReviewCommand verbatim and returns {event,seq}', async () => {
    const ack = { event: { event_id: 'evt_1' }, seq: 9 }
    const { fetchImpl, calls } = recordingFetch({ ok: true, value: ack })
    const adapter = new LocalAdapter({ fetchImpl })
    expect(await adapter.submit(COMMAND)).toEqual(ack)
    expect(calls[0]!.url).toBe(
      `/api/v2/projects/proj_public_demo/papers/p05/reactions/${encodeURIComponent(REACTION_ID)}/review`,
    )
    expect(calls[0]!.init.method).toBe('POST')
    expect(JSON.parse(String(calls[0]!.init.body))).toEqual(COMMAND)
  })

  it('turns the frozen failure envelope into a typed ChemexApiError', async () => {
    const failure = {
      ok: false,
      error: {
        code: 'version_conflict',
        message: 'expected_version is stale',
        current_version: 4,
        claim_expires_at: null,
        conflict_event_ids: [],
      },
    }
    const { fetchImpl } = recordingFetch(failure)
    const adapter = new LocalAdapter({ fetchImpl })
    await expect(adapter.submit(COMMAND)).rejects.toBeInstanceOf(ChemexApiError)
    await expect(adapter.submit(COMMAND)).rejects.toMatchObject({
      code: 'version_conflict', currentVersion: 4, conflictEventIds: [],
    })
  })

  it('reports transport failures as network_error so the draft survives', async () => {
    const fetchImpl = vi.fn(() => Promise.reject(new Error('connect ECONNREFUSED 127.0.0.1:8765')))
    const adapter = new LocalAdapter({ fetchImpl: fetchImpl as unknown as typeof fetch })
    await expect(adapter.session()).rejects.toMatchObject({ code: 'network_error' })
  })

  it('reads media and context pages as raw bytes, and renders through /chem/render', async () => {
    const calls: Recorded[] = []
    const fetchImpl = vi.fn((url: string | URL | Request, init?: RequestInit) => {
      calls.push({ url: String(url), init: init ?? {} })
      if (String(url).includes('/chem/render')) {
        return Promise.resolve(jsonResponse({
          ok: true,
          value: { svg: '<svg/>', depiction: {}, alignment: 'native', matched_atoms: [] },
        }))
      }
      return Promise.resolve({
        ok: true, status: 200,
        blob: () => Promise.resolve(new Blob(['<svg/>'], { type: 'image/png' })),
        json: () => Promise.reject(new Error('binary')),
      } as unknown as Response)
    }) as unknown as typeof fetch

    const adapter = new LocalAdapter({ fetchImpl })
    const media = await adapter.readMedia(REF, 'media_1')
    expect(media).toBeInstanceOf(Blob)
    expect(calls[0]!.url).toBe('/api/v2/projects/proj_public_demo/papers/p05/media/media_1')

    const page = await adapter.readPage(REF, 'src_main', 3)
    expect(page).toBeInstanceOf(Blob)
    expect(calls[1]!.url).toBe('/api/v2/projects/proj_public_demo/papers/p05/sources/src_main/pages/3')

    const rendered = await adapter.render({
      ...REF,
      structure: {
        canonical_smiles: 'CCO', molblock_v3000: null, coordinate_origin: 'none',
        source_crop_id: null,
        depiction: {
          basis: 'native', template_id: null, template_revision: null,
          aligned_molblock_v3000: null, rotate_quarters: 0, flip_x: false, flip_y: false,
        },
      },
      alignment: null, width: 320, height: 140,
    })
    expect(rendered.svg).toBe('<svg/>')
    expect(calls[2]!.url).toBe('/api/v2/chem/render')
  })

  it('subscribes to /live through the injected socket factory and closes on unsubscribe', async () => {
    const instances: { url: string; closed: boolean; emit: (data: string) => void; listeners: ((event: MessageEvent) => void)[] }[] = []
    const webSocketFactory = (url: string) => {
      const instance = {
        url, closed: false,
        listeners: [] as ((event: MessageEvent) => void)[],
        emit(data: string) { for (const listener of instance.listeners) listener({ data } as MessageEvent) },
        addEventListener(_type: string, listener: (event: MessageEvent) => void) { instance.listeners.push(listener) },
        removeEventListener(_type: string, listener: (event: MessageEvent) => void) {
          instance.listeners = instance.listeners.filter((entry) => entry !== listener)
        },
        close() { instance.closed = true },
      }
      instances.push(instance)
      return instance as unknown as WebSocket
    }
    const adapter = new LocalAdapter({ fetchImpl: recordingFetch().fetchImpl, webSocketFactory })
    const seen: unknown[] = []
    const unsubscribe = adapter.subscribe(REF, 7, (event) => seen.push(event))

    expect(instances[0]!.url).toContain('/api/v2/projects/proj_public_demo/papers/p05/live?after_seq=7')
    expect(instances[0]!.url.startsWith('ws')).toBe(true)
    instances[0]!.emit(JSON.stringify({ ...REF, seq: 8, kind: 'review_committed', reaction_ids: [], event_ids: [] }))
    instances[0]!.emit('not json')
    expect(seen).toHaveLength(1)
    unsubscribe()
    expect(instances[0]!.closed).toBe(true)
  })

  it('exports a dataset as a download blob and refuses to invent an import path', async () => {
    const calls: Recorded[] = []
    const fetchImpl = vi.fn((url: string | URL | Request, init?: RequestInit) => {
      calls.push({ url: String(url), init: init ?? {} })
      return Promise.resolve({
        ok: true, status: 200,
        blob: () => Promise.resolve(new Blob(['zip'])),
        json: () => Promise.reject(new Error('binary')),
      } as unknown as Response)
    }) as unknown as typeof fetch
    const adapter = new LocalAdapter({ fetchImpl })
    await expect(adapter.exportDataset('proj_public_demo', 'review-package', true)).resolves.toBeInstanceOf(Blob)
    expect(calls[0]!.url).toBe('/api/v2/projects/proj_public_demo/exports/review-package?verified_only=true')
  })
})
