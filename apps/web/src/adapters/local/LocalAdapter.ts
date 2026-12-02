/**
 * `LocalAdapter` — the real `DataAdapter` over the local service (`/api/v2`).
 *
 * Paths follow §3.3 exactly (`P = /projects/{project_id}`, `R = P/papers/{paper_id}`,
 * `X = R/reactions/{reaction_id}`). The claim lifecycle (120 s TTL, 30 s
 * heartbeat, release on leave) lives in `deck/useClaim.ts`; this adapter is the
 * transport and never retries a write on its own: a retry must reuse the same
 * `client_op_id`, which only the deck's draft knows about.
 */
import type {
  ApiErrorBody, DataAdapter, Page, PageQuery, PaperQuery, ReactionQuery, ReviewAck,
} from '../../../../../contracts/v2/api'
import type {
  Claim, ClipboardPayload, Claim as ClaimType, Counts, ExportFormat, Id, LiveEvent, Mol,
  OcsrInput, Paper, Patch, PatchResult, Project, Proposal, Reaction, ReactionRef, Ref,
  RenderRequest, RenderResult, ReviewCommand, Session, StructureCandidate,
} from '../../../../../contracts/v2/model'
import { queryString, request, type HttpContext } from './http'

export interface LocalAdapterOptions {
  /** Base path of the frozen API. Defaults to the same-origin `/api/v2`. */
  baseUrl?: string
  /** Injectable for tests; defaults to the global `fetch`. */
  fetchImpl?: typeof fetch
  /**
   * Injectable WebSocket factory for `/live`; defaults to `window.WebSocket`
   * resolved against the current origin (so the Vite proxy upgrades too).
   */
  webSocketFactory?: (url: string) => WebSocket
}

/** Percent-encode one path segment, including ids that contain `%` or `.`. */
function segment(value: string): string {
  return encodeURIComponent(value)
}

function paperPath(ref: Ref): string {
  return `/projects/${segment(ref.project_id)}/papers/${segment(ref.paper_id)}`
}

function reactionPath(ref: ReactionRef): string {
  return `${paperPath(ref)}/reactions/${segment(ref.reaction_id)}`
}

function websocketUrl(baseUrl: string, ref: Ref, afterSeq: number): string {
  const url = new URL(
    `${baseUrl}${paperPath(ref)}/live${queryString({ after_seq: afterSeq })}`,
    typeof window === 'undefined' ? 'http://127.0.0.1' : window.location.href,
  )
  url.protocol = url.protocol === 'https:' ? 'wss:' : 'ws:'
  return url.toString()
}

export class LocalAdapter implements DataAdapter {
  private readonly context: HttpContext
  private readonly webSocketFactory: (url: string) => WebSocket

  constructor(options: LocalAdapterOptions = {}) {
    const fetchImpl = options.fetchImpl ?? (typeof fetch === 'function' ? fetch : null)
    if (!fetchImpl) throw new Error('LocalAdapter needs a fetch implementation')
    this.context = { baseUrl: options.baseUrl ?? '/api/v2', fetchImpl }
    this.webSocketFactory = options.webSocketFactory ?? ((url) => new WebSocket(url))
  }

  /** Kept public so tests can assert the frozen base path. */
  get baseUrl(): string {
    return this.context.baseUrl
  }

  async session(): Promise<Session> {
    return request<Session>(this.context, { path: '/session' })
  }

  async listProjects(query: PageQuery): Promise<Page<Project & { counts: Counts }>> {
    return request(this.context, {
      path: `/projects${queryString({ cursor: query.cursor, limit: query.limit })}`,
    })
  }

  async createProject(input: { project_id: Id; title: string; description: string }): Promise<Project> {
    return request(this.context, { path: '/projects', method: 'POST', body: input })
  }

  async listPapers(projectId: Id, query: PaperQuery): Promise<Page<Paper & { counts: Counts }>> {
    const search = queryString({
      cursor: query.cursor, limit: query.limit, query: query.query, year: query.year,
      journal: query.journal, corresponding_author: query.corresponding_author, status: query.status,
    })
    return request(this.context, { path: `/projects/${segment(projectId)}/papers${search}` })
  }

  async getPaper(ref: Ref): Promise<Paper> {
    return request(this.context, { path: paperPath(ref) })
  }

  async listReactions(ref: Ref, query: ReactionQuery): Promise<Page<Reaction>> {
    const search = queryString({
      cursor: query.cursor, limit: query.limit, status: query.status,
      abnormal_only: query.abnormal_only,
      scope_label: query.scope_label,
    })
    return request(this.context, { path: `${paperPath(ref)}/reactions${search}` })
  }

  async getReaction(ref: ReactionRef): Promise<{ reaction: Reaction; proposals: Proposal[]; seq: number }> {
    return request(this.context, { path: reactionPath(ref) })
  }

  async importPackage(projectId: Id, file: Blob): Promise<{ import_id: Id; paper_id: Id; seq: number }> {
    const form = new FormData()
    form.set('package', file, 'review-package.json')
    return request(this.context, {
      path: `/projects/${segment(projectId)}/imports`, method: 'POST', form,
    })
  }

  async readMedia(ref: Ref, mediaId: Id): Promise<Blob> {
    return request<Blob>(this.context, {
      path: `${paperPath(ref)}/media/${segment(mediaId)}`, expect: 'blob',
    })
  }

  async readPage(ref: Ref, sourceId: Id, page: number): Promise<Blob> {
    return request<Blob>(this.context, {
      path: `${paperPath(ref)}/sources/${segment(sourceId)}/pages/${page}`, expect: 'blob',
    })
  }

  async acquireClaim(ref: Ref): Promise<Claim> {
    return request<Claim>(this.context, { path: `${paperPath(ref)}/claim`, method: 'POST' })
  }

  async renewClaim(claim: ClaimType): Promise<Claim> {
    const ref = { project_id: claim.project_id, paper_id: claim.paper_id }
    return request<Claim>(this.context, {
      path: `${paperPath(ref)}/claim/${segment(claim.claim_id)}`, method: 'PATCH',
    })
  }

  async releaseClaim(claim: ClaimType): Promise<void> {
    const ref = { project_id: claim.project_id, paper_id: claim.paper_id }
    // Compare-and-release: a refresh by the same subject resumes the same claim
    // id, so this page's last known expiry tells the server whether the lease
    // it is releasing is still *its* lease or one a newer page already renewed.
    await request<void>(this.context, {
      path: `${paperPath(ref)}/claim/${segment(claim.claim_id)}${queryString({ expires_at: claim.expires_at })}`,
      method: 'DELETE', expect: 'void',
    })
  }

  async submit(command: ReviewCommand): Promise<ReviewAck> {
    return request<ReviewAck>(this.context, {
      path: `${reactionPath(command)}/review`, method: 'POST', body: command,
    })
  }

  /**
   * `/live` WebSocket. A `resync` event is forwarded as-is: the deck decides to
   * re-fetch, and the caller keeps the last applied `after_seq` for reconnects.
   */
  subscribe(ref: Ref, afterSeq: number, onEvent: (event: LiveEvent) => void): () => void {
    const socket = this.webSocketFactory(websocketUrl(this.context.baseUrl, ref, afterSeq))
    let closed = false
    const handleMessage = (event: MessageEvent): void => {
      try {
        const parsed: unknown = typeof event.data === 'string' ? JSON.parse(event.data) : null
        if (parsed && typeof parsed === 'object') onEvent(parsed as LiveEvent)
      } catch {
        // A malformed frame must not tear down the review session.
      }
    }
    socket.addEventListener('message', handleMessage)
    return () => {
      if (closed) return
      closed = true
      socket.removeEventListener('message', handleMessage)
      socket.close()
    }
  }

  async render(request_: RenderRequest): Promise<RenderResult> {
    return request<RenderResult>(this.context, { path: '/chem/render', method: 'POST', body: request_ })
  }

  async recognize(input: OcsrInput): Promise<StructureCandidate> {
    if (input.kind === 'image') {
      const form = new FormData()
      form.set('image', input.file, 'crop.png')
      return request(this.context, { path: '/chem/ocsr', method: 'POST', form })
    }
    return request(this.context, {
      path: '/chem/ocsr', method: 'POST',
      body: { paper: input.paper, crop_id: input.crop_id, bbox_in_crop: input.bbox_in_crop },
    })
  }

  async parseStructure(input: ClipboardPayload): Promise<StructureCandidate> {
    const form = new FormData()
    form.set('format', input.format)
    form.set('content', input.content, `structure.${input.format}`)
    return request(this.context, { path: '/chem/parse', method: 'POST', form })
  }

  async readNativeClipboard(): Promise<StructureCandidate> {
    return request(this.context, { path: '/clipboard/native/read', method: 'POST' })
  }

  async writeNativeClipboard(structure: Mol): Promise<void> {
    await request<void>(this.context, {
      path: '/clipboard/native/write', method: 'POST', body: { structure }, expect: 'void',
    })
  }

  async exportDataset(projectId: Id, format: ExportFormat, verifiedOnly: boolean): Promise<Blob> {
    return request<Blob>(this.context, {
      path: `/projects/${segment(projectId)}/exports/${segment(format)}${queryString({ verified_only: verifiedOnly })}`,
      expect: 'blob',
    })
  }

  async exportPatch(ref: Ref): Promise<Patch> {
    return request<Patch>(this.context, { path: `${paperPath(ref)}/patch` })
  }

  async importPatch(patch: Patch): Promise<PatchResult> {
    const ref = { project_id: patch.project_id, paper_id: patch.paper_id }
    return request<PatchResult>(this.context, {
      path: `${paperPath(ref)}/patch/import`, method: 'POST', body: patch,
    })
  }
}

/** Re-exported for callers that only need the error shape. */
export type { ApiErrorBody }
