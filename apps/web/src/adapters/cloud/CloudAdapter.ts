/**
 * `CloudAdapter` 閳?the same `DataAdapter` contract as `LocalAdapter`, over the
 * public `/api/v2` deployment (Worker + per-paper Durable Object, 鎼?.3).
 *
 * The point of this file is that **`shell/`, `deck/`, `catalog/` and `evidence/`
 * cannot tell which backend they are on**. Every 鎼?.3 path, query string, envelope
 * and error is delegated to `LocalAdapter`, which already implements the contract;
 * what the cloud adds is *state the local backend answers synchronously*:
 *
 *   1. `session().mode === 'cloud'` and public capabilities (`workspace_write`,
 *      `native_clipboard` off 閳?there is no workstation behind the browser);
 *   2. `importPackage` refuses V1 packages (`unsupported`): publishing owns writes
 *      into the public workspace, not the reviewer;
 *   3. leases (423), optimistic-concurrency conflicts (409), `/live` resume
 *      (exponential backoff + `after_seq` + `resync`) and chemistry-proxy outages
 *      are published on a side channel (`signals.ts`) for `collaboration/**`.
 *
 * No method here retries a write on its own: a retry must be an explicit user
 * decision, with the same `client_op_id` (or a rebased version) chosen by the UI.
 */
import type {
  ApiErrorBody, DataAdapter, Page, PageQuery, PaperQuery, ReactionQuery, ReviewAck,
} from '../../../../../contracts/v2/api'
import type {
  Claim, ClipboardPayload, Counts, ExportFormat, Id, LiveEvent, Mol, OcsrInput, Paper,
  Patch, PatchResult, Project, Proposal, Reaction, ReactionRef, Ref, RenderRequest,
  RenderResult, ReviewCommand, Session, StructureCandidate,
} from '../../../../../contracts/v2/model'
import { t } from '../../i18n'
import { ChemexApiError, isChemexApiError } from '../local/errors'
import type { HttpContext } from '../local/http'
import { LocalAdapter } from '../local/LocalAdapter'
import { ChemistryGate } from './chemistry'
import { fetchCollabSnapshot, type CollabSnapshot } from './collab'
import {
  DEFAULT_BACKOFF, LiveStream, liveSocketUrl, type LiveBackoff, type LiveSocketFactory, type LiveSocketLike,
} from './live'
import { createPatchDownload, type DownloadEnvironment, type PatchDownload } from './patch'
import {
  CloudSignalHub, type CloudSignal, type CloudState, type ConflictState, type LeaseState,
} from './signals'

export interface CloudAdapterOptions {
  /** Base path of the frozen API; same-origin by default. */
  baseUrl?: string
  fetchImpl?: typeof fetch
  webSocketFactory?: LiveSocketFactory
  /** Injectable clock for TTL tests. */
  now?: () => number
  backoff?: LiveBackoff
  downloadEnvironment?: DownloadEnvironment
}

const PUBLIC_CAPABILITIES = { workspace_write: false, native_clipboard: false } as const

/** Summarise the rejected command without keeping the review payload in memory. */
function conflictFrom(command: ReviewCommand, error: ChemexApiError, at: string): ConflictState {
  return {
    ref: { project_id: command.project_id, paper_id: command.paper_id, reaction_id: command.reaction_id },
    command: {
      client_op_id: command.client_op_id,
      claim_id: command.claim_id,
      expected_version: command.expected_version,
      operation: command.operation.kind,
    },
    server_version: error.currentVersion,
    occurred_at: at,
  }
}

export class CloudAdapter implements DataAdapter {
  private readonly transport: LocalAdapter
  private readonly hub: CloudSignalHub
  private readonly chemistry: ChemistryGate
  private readonly context: HttpContext
  private readonly factory: LiveSocketFactory
  private readonly backoff: LiveBackoff
  private readonly downloadEnvironment: DownloadEnvironment | undefined
  private readonly streams = new Set<LiveStream>()
  private conflict: ConflictState | null = null
  private sessionValue: Session | null = null

  constructor(options: CloudAdapterOptions = {}) {
    const fetchImpl = options.fetchImpl ?? (typeof fetch === 'function' ? fetch : null)
    if (!fetchImpl) throw new Error('CloudAdapter needs a fetch implementation')
    const baseUrl = options.baseUrl ?? '/api/v2'
    this.factory = options.webSocketFactory ?? ((url) => new WebSocket(url) as unknown as LiveSocketLike)
    this.hub = new CloudSignalHub(options.now ?? Date.now)
    this.chemistry = new ChemistryGate(this.hub)
    this.context = { baseUrl, fetchImpl }
    this.transport = new LocalAdapter({
      baseUrl, fetchImpl,
      webSocketFactory: (url) => this.factory(url) as unknown as WebSocket,
    })
    this.backoff = options.backoff ?? DEFAULT_BACKOFF
    this.downloadEnvironment = options.downloadEnvironment
  }

  /* ------------------------------- cloud state ------------------------------ */

  get baseUrl(): string {
    return this.context.baseUrl
  }

  /** Snapshot for the collaboration UI (lease, live, chemistry). */
  state(): CloudState {
    return this.hub.state()
  }

  lease(): LeaseState {
    return this.hub.state().lease
  }

  /** Subscribe to lease/live/chemistry changes and 409 occurrences. */
  onSignal(listener: (signal: CloudSignal) => void): () => void {
    return this.hub.on(listener)
  }

  /** Re-emit the lease so a 1 Hz countdown re-renders; expires a stale lease. */
  tick(): void {
    this.hub.tick()
  }

  /** The 409 the deck's draft is waiting on, if any. */
  currentConflict(): ConflictState | null {
    return this.conflict
  }

  clearConflict(): void {
    this.conflict = null
  }

  hasChemistryRetry(): boolean {
    return this.chemistry.hasRetry()
  }

  /** Replay the failed chemistry operation (render / OCSR / parse / native bridge). */
  async retryChemistry<T = unknown>(): Promise<T | null> {
    return (await this.chemistry.retry()) as T | null
  }

  /** Collaboration aggregate; `null` when the deployment does not serve it yet. */
  async collabSnapshot(projectId: Id): Promise<CollabSnapshot | null> {
    return fetchCollabSnapshot(this.context, projectId)
  }

  /* --------------------------------- session -------------------------------- */

  async session(): Promise<Session> {
    const raw = await this.transport.session()
    const session: Session = {
      ...raw,
      mode: 'cloud',
      capabilities: { ...raw.capabilities, ...PUBLIC_CAPABILITIES },
    }
    this.sessionValue = session
    return session
  }

  /** Cached session (read-only convenience for the editor's `actor_id`). */
  cachedSession(): Session | null {
    return this.sessionValue
  }

  /* -------------------------------- catalogues ------------------------------ */

  async listProjects(query: PageQuery): Promise<Page<Project & { counts: Counts }>> {
    return this.transport.listProjects(query)
  }

  async createProject(input: { project_id: Id; title: string; description: string }): Promise<Project> {
    // Public workspaces are filled by a publication, so the server answers
    // `unsupported`/`forbidden`; the adapter deliberately does not fake success.
    return this.transport.createProject(input)
  }

  async listPapers(projectId: Id, query: PaperQuery): Promise<Page<Paper & { counts: Counts }>> {
    return this.transport.listPapers(projectId, query)
  }

  async getPaper(ref: Ref): Promise<Paper> {
    return this.transport.getPaper(ref)
  }

  async listReactions(ref: Ref, query: ReactionQuery): Promise<Page<Reaction>> {
    return this.transport.listReactions(ref, query)
  }

  async getReaction(ref: ReactionRef): Promise<{ reaction: Reaction; proposals: Proposal[]; seq: number }> {
    return this.transport.getReaction(ref)
  }

  async importPackage(_projectId: Id, _file: Blob): Promise<{ import_id: Id; paper_id: Id; seq: number }> {
    throw new ChemexApiError(
      'unsupported',
      t('The public workspace does not accept V1 packages: import locally, then publish a release.'),
    )
  }

  async readMedia(ref: Ref, mediaId: Id): Promise<Blob> {
    return this.transport.readMedia(ref, mediaId)
  }

  async readPage(ref: Ref, sourceId: Id, page: number): Promise<Blob> {
    return this.transport.readPage(ref, sourceId, page)
  }

  /* ---------------------------------- lease --------------------------------- */

  async acquireClaim(ref: Ref): Promise<Claim> {
    try {
      const claim = await this.transport.acquireClaim(ref)
      this.hub.leaseHeld(claim)
      return claim
    } catch (error) {
      this.applyLeaseFailure(ref, error)
      throw error
    }
  }

  async renewClaim(claim: Claim): Promise<Claim> {
    try {
      const renewed = await this.transport.renewClaim(claim)
      this.hub.leaseHeld(renewed)
      return renewed
    } catch (error) {
      this.applyLeaseFailure({ project_id: claim.project_id, paper_id: claim.paper_id }, error)
      throw error
    }
  }

  async releaseClaim(claim: Claim): Promise<void> {
    await this.transport.releaseClaim(claim)
    // Only *our* lease on the *same paper* goes idle. The deck shares one lease
    // per paper and releases it a tick after the last card unmounts, so this
    // answer can arrive while the reviewer is already on another paper (whose
    // state may legitimately be `other`), and the same subject resumes the same
    // claim id, so a late response for an older acquisition must not clear a
    // newer, renewed lease either.
    const current = this.hub.state().lease
    const samePaper = current.ref !== null
      && current.ref.project_id === claim.project_id
      && current.ref.paper_id === claim.paper_id
    if (!samePaper) return
    const held = current.claim
    if (!held || (held.claim_id === claim.claim_id && held.expires_at === claim.expires_at)) this.hub.leaseIdle()
  }

  /**
   * Map a lease error onto the read-only collaboration state.
   *
   * A 423 (`claim_held`) is **not** an error for the reviewer: the card stays
   * browsable and the decision bar is disabled by the deck's own `claim` state.
   * Only a lease we believed we held (`claim_expired`) escalates to `lost`.
   */
  private applyLeaseFailure(ref: Ref, error: unknown): void {
    if (!isChemexApiError(error)) {
      this.hub.leaseLost(error instanceof Error ? error.message : String(error))
      return
    }
    if (error.code === 'claim_held') {
      this.hub.leaseOther(ref, error.claimExpiresAt, error.message)
      return
    }
    this.hub.leaseLost(error.message)
  }

  /* --------------------------------- writes --------------------------------- */

  async submit(command: ReviewCommand): Promise<ReviewAck> {
    try {
      const ack = await this.transport.submit(command)
      return ack
    } catch (error) {
      this.observeSubmitFailure(command, error)
      throw error
    }
  }

  /**
   * Record the failure that the deck must not auto-resolve: a 409 keeps the
   * draft and opens the explicit local/server comparison, a lost lease stops
   * submissions until the reviewer re-claims.
   */
  private observeSubmitFailure(command: ReviewCommand, error: unknown): void {
    if (!isChemexApiError(error)) return
    if (error.code === 'version_conflict') {
      this.conflict = conflictFrom(command, error, new Date().toISOString())
      this.hub.emitConflict(this.conflict)
      return
    }
    if (error.code === 'claim_expired' || error.code === 'claim_required') {
      this.hub.leaseLost(error.message)
      return
    }
    if (error.code === 'claim_held') {
      this.hub.leaseOther({ project_id: command.project_id, paper_id: command.paper_id }, error.claimExpiresAt, error.message)
    }
  }

  /* ---------------------------------- live ---------------------------------- */

  /**
   * `/live` WebSocket with resume. The adapter keeps the last applied `seq`, so a
   * reconnect asks for `after_seq=<applied>` and a `resync` frame becomes a
   * snapshot request for the caller 閳?never a reload of the card the reviewer is
   * looking at.
   */
  subscribe(
    ref: Ref,
    afterSeq: number,
    onEvent: (event: LiveEvent) => void,
    onSnapshotNeeded?: (reason: 'resync' | 'gap', expectedSeq: number, receivedSeq: number | null) => void,
  ): () => void {
    const stream = new LiveStream({
      ref,
      afterSeq,
      backoff: this.backoff,
      factory: this.factory,
      url: (cursor) => liveSocketUrl(this.context.baseUrl, ref, cursor),
      onEvent: (event) => {
        this.hub.emitLiveEvent(ref, event.seq, event.kind)
        onEvent(event)
      },
      onSnapshotNeeded: (reason, expectedSeq, receivedSeq) => {
        if (reason === 'resync') this.hub.emitResync(ref)
        onSnapshotNeeded?.(reason, expectedSeq, receivedSeq)
      },
      onPhase: (phase, detail) => {
        const status = phase === 'closed' ? 'closed' : phase
        this.hub.patchLive({ status, attempt: detail.attempt, after_seq: detail.afterSeq, error: detail.error })
      },
    })
    this.streams.add(stream)
    stream.start()
    return () => {
      this.streams.delete(stream)
      stream.stop()
    }
  }

  /** Close every `/live` socket (used by the collaboration provider on unmount). */
  closeStreams(): void {
    for (const stream of this.streams) stream.stop()
    this.streams.clear()
  }

  /* -------------------------------- chemistry ------------------------------- */

  async render(request: RenderRequest): Promise<RenderResult> {
    return this.chemistry.run('render', () => this.transport.render(request))
  }

  async recognize(input: OcsrInput): Promise<StructureCandidate> {
    return this.chemistry.run('ocsr', () => this.transport.recognize(input))
  }

  async parseStructure(input: ClipboardPayload): Promise<StructureCandidate> {
    return this.chemistry.run('parse', () => this.transport.parseStructure(input))
  }

  async readNativeClipboard(): Promise<StructureCandidate> {
    return this.chemistry.run('native_read', () => this.transport.readNativeClipboard())
  }

  async writeNativeClipboard(structure: Mol): Promise<void> {
    await this.chemistry.run('native_write', () => this.transport.writeNativeClipboard(structure))
  }

  /* -------------------------------- exports --------------------------------- */

  async exportDataset(projectId: Id, format: ExportFormat, verifiedOnly: boolean): Promise<Blob> {
    return this.transport.exportDataset(projectId, format, verifiedOnly)
  }

  async exportPatch(ref: Ref): Promise<Patch> {
    return this.transport.exportPatch(ref)
  }

  /** `exportPatch` + the summary/filename/download action the public UI shows. */
  async downloadPatch(ref: Ref): Promise<PatchDownload> {
    const patch = await this.exportPatch(ref)
    return this.downloadEnvironment
      ? createPatchDownload(patch, this.downloadEnvironment)
      : createPatchDownload(patch)
  }

  async importPatch(patch: Patch): Promise<PatchResult> {
    return this.transport.importPatch(patch)
  }

  /** Convenience for the conflict panel: the authoritative `ApiErrorBody` shape. */
  static describeError(error: unknown): Partial<ApiErrorBody> | null {
    if (!isChemexApiError(error)) return null
    return {
      code: error.code as ApiErrorBody['code'],
      message: error.message,
      current_version: error.currentVersion,
      claim_expires_at: error.claimExpiresAt,
      conflict_event_ids: error.conflictEventIds,
    }
  }
}
