/**
 * Contract-level HTTP stub for the public `/api/v2` deployment.
 *
 * **Why a stub and not W3-A's Worker:** there is no Cloudflare account in this
 * environment (00-decisions D2), and W3-A lands in parallel. This server speaks
 * the frozen wire from `contracts/v2/api.ts` + §3.3 and enforces the real
 * concurrency protocol, so the W3-B gates prove UI behaviour against HTTP, not
 * against a mocked adapter. It is *not* the production backend: it has no DO, no
 * R2, no Access JWT, and `/live` is not upgraded (see `W3-B.md` §e2e status).
 *
 * It also serves the built first screen at `/` so the last W3-B acceptance
 * criterion can be checked literally: the static entry is HTML while every
 * `/api/v2` response is JSON (including 404s).
 */
import { createServer, type IncomingMessage, type Server, type ServerResponse } from 'node:http'
import { existsSync, readFileSync } from 'node:fs'

import { REVIEWER_A, createStubStore, repoRoot, type StubStore } from './stubSeed'
import {
  acquireClaimResponse, collaborationResponse, fail, notFound, paperResponse, papersResponse,
  patchResponse, projectsResponse, reactionResponse, reactionsResponse, releaseClaimResponse,
  renderResponse, renewClaimResponse, sessionResponse, structureCandidateResponse,
  submitReviewResponse, unsupported, type StubResponse,
} from './stubRoutes'

export interface StubServer {
  /** `http://127.0.0.1:<port>` — origin of the static first screen. */
  url: string
  /** `http://127.0.0.1:<port>/api/v2` — the base URL a `CloudAdapter` gets. */
  baseUrl: string
  store: StubStore
  close(): Promise<void>
}

/** The built shell when it exists, otherwise the Vite entry HTML. */
export function firstScreenHtml(): string {
  const dist = `${repoRoot()}/apps/web/dist/index.html`
  const source = `${repoRoot()}/apps/web/index.html`
  return readFileSync(existsSync(dist) ? dist : source, 'utf8')
}

function readBody(request: IncomingMessage): Promise<unknown> {
  return new Promise((resolve) => {
    const chunks: Buffer[] = []
    request.on('data', (chunk: Buffer) => chunks.push(chunk))
    request.on('end', () => {
      const text = Buffer.concat(chunks).toString('utf8')
      if (text.trim() === '') return resolve(null)
      try {
        resolve(JSON.parse(text))
      } catch {
        resolve(null)
      }
    })
    request.on('error', () => resolve(null))
  })
}

/** One tiny valid PNG; media/page reads only need real bytes, not a picture. */
const PNG_BYTES = Buffer.from(
  'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
  'base64',
)

function route(store: StubStore, actor: string, method: string, rawSegments: string[], search: string, body: unknown): StubResponse {
  const segments = rawSegments.map((segment) => decodeURIComponent(segment))
  const [head, second, third, fourth] = segments

  if (head === 'session' && segments.length === 1) return sessionResponse(actor)
  if (head === 'projects' && segments.length === 1) {
    if (method === 'GET') return projectsResponse(store)
    return unsupported('Publishing creates public projects; reviewers cannot create them.')
  }
  if (head === 'chem') {
    if (second === 'render' && method === 'POST') return renderResponse(store, body)
    if (second === 'parse' && method === 'POST') return structureCandidateResponse(store)
    if (second === 'ocsr' && method === 'POST') return structureCandidateResponse(store)
    return notFound(`chem/${second ?? ''}`)
  }
  if (head === 'clipboard') {
    return unsupported('The public deployment has no native clipboard bridge.')
  }
  if (head !== 'projects' || second === undefined) return notFound(`/${segments.join('/')}`)

  const projectId = second
  if (projectId !== store.project.project_id) return notFound(`project ${projectId}`)
  if (third === 'collaboration' && method === 'GET') return collaborationResponse(store, actor)
  if (third !== 'papers') return notFound(`/${segments.join('/')}`)
  // `/projects/{id}/papers` is the L2 catalogue; anything deeper names one paper.
  if (segments.length === 3) return papersResponse(store, search)
  if (fourth === undefined) return notFound(`/${segments.join('/')}`)

  const paperId = fourth
  const paper = store.papers.find((candidate) => candidate.paper_id === paperId)
  if (!paper) return notFound(`paper ${paperId}`)

  const tail = segments.slice(4)
  if (tail.length === 0 && method === 'GET') return paperResponse(store, paperId)
  if (tail[0] === 'claim') {
    if (tail.length === 1 && method === 'POST') return acquireClaimResponse(store, paperId, actor)
    const claimId = tail[1]
    if (claimId === undefined) return notFound('claim')
    if (method === 'PATCH') return renewClaimResponse(store, paperId, claimId, actor)
    if (method === 'DELETE') {
      return releaseClaimResponse(store, paperId, claimId, actor, new URLSearchParams(search).get('expires_at'))
    }
    return notFound(`claim/${claimId}`)
  }
  if (tail[0] === 'reactions') {
    if (tail.length === 1 && method === 'GET') return reactionsResponse(store, paperId, search)
    const reactionId = tail[1]
    if (reactionId === undefined) return notFound('reactions')
    if (tail.length === 2 && method === 'GET') return reactionResponse(store, paperId, reactionId)
    if (tail[2] === 'review' && method === 'POST') return submitReviewResponse(store, paperId, reactionId, actor, body)
    return notFound(`reactions/${reactionId}`)
  }
  if (tail[0] === 'patch') {
    if (tail.length === 1 && method === 'GET') return patchResponse(store, paperId)
    if (tail[1] === 'import' && method === 'POST') {
      return unsupported('Patches are applied by the local workspace CLI, not the browser.')
    }
    return notFound('patch')
  }
  if (tail[0] === 'media' && tail[1] !== undefined && method === 'GET') {
    return { status: 200, body: PNG_BYTES, as: 'bytes', contentType: 'image/png' }
  }
  if (tail[0] === 'sources' && tail[2] === 'pages' && method === 'GET') {
    // The real release commit carries no pre-generated context pages yet, so the
    // cloud answers a structured 404 and the UI degrades to "page unavailable".
    if (!store.pagesAvailable) {
      return fail(404, 'not_found', 'this publication has no pre-generated context page')
    }
    return { status: 200, body: PNG_BYTES, as: 'bytes', contentType: 'image/png' }
  }
  if (tail[0] === 'exports' && method === 'GET') {
    return { status: 200, body: PNG_BYTES, as: 'bytes', contentType: 'application/zip' }
  }
  return notFound(`/${segments.join('/')}`)
}

function writeResponse(response: ServerResponse, result: StubResponse): void {
  response.statusCode = result.status
  if (result.as === 'void') {
    response.end()
    return
  }
  if (result.as === 'bytes') {
    response.setHeader('content-type', result.contentType ?? 'application/octet-stream')
    response.end(result.body as Buffer)
    return
  }
  if (result.as === 'html') {
    response.setHeader('content-type', 'text/html; charset=utf-8')
    response.end(String(result.body))
    return
  }
  response.setHeader('content-type', 'application/json; charset=utf-8')
  response.end(JSON.stringify(result.body))
}

export async function startStubServer(): Promise<StubServer> {
  const store = createStubStore()
  let html = ''
  const server: Server = createServer((request, response) => {
    void handle(request, response)
  })

  async function handle(request: IncomingMessage, response: ServerResponse): Promise<void> {
    const url = new URL(request.url ?? '/', 'http://127.0.0.1')
    const actor = String(request.headers['x-chemex-actor'] ?? REVIEWER_A)
    const method = request.method ?? 'GET'
    store.log.push({ method, path: `${url.pathname}${url.search}` })

    if (url.pathname === '/' || url.pathname === '/index.html') {
      if (html === '') html = firstScreenHtml()
      writeResponse(response, { status: 200, body: html, as: 'html' })
      return
    }
    if (!url.pathname.startsWith('/api/v2/')) {
      // Not a frozen endpoint and not the shell: JSON 404, never HTML.
      writeResponse(response, fail(404, 'not_found', `no route for ${url.pathname}`))
      return
    }
    const segments = url.pathname.slice('/api/v2/'.length).split('/').filter((part) => part !== '')
    const body = method === 'POST' || method === 'PATCH' ? await readBody(request) : null
    try {
      writeResponse(response, route(store, actor, method, segments, url.search, body))
    } catch (error) {
      writeResponse(response, fail(500, 'invalid_payload', error instanceof Error ? error.message : String(error)))
    }
  }

  // `/live` is intentionally not upgraded: the resume ladder is exercised as a
  // unit test with an injected socket factory, and the e2e run is REST-only.
  server.on('upgrade', (_request, socket) => {
    socket.end('HTTP/1.1 501 Not Implemented\r\n\r\n')
  })

  await new Promise<void>((resolve) => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  if (!address || typeof address === 'string') throw new Error('stub server did not bind a port')
  const url = `http://127.0.0.1:${address.port}`
  return {
    url,
    baseUrl: `${url}/api/v2`,
    store,
    close: () => new Promise<void>((resolve, reject) => {
      server.close((error) => (error ? reject(error) : resolve()))
    }),
  }
}
