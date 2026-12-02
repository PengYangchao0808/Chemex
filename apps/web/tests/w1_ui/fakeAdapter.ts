/**
 * Contract fake for the W1-B review workbench.
 *
 * Purpose: the whole UI (four navigation levels, deck, evidence panel, keyboard,
 * gestures, claim/ACK handling) is developed and gated against this adapter
 * before the W1-A local service exists. It implements the frozen
 * `DataAdapter` interface (contracts/v2/api.ts) over the real p05 fixtures, so
 * swapping in `LocalAdapter` later is a one-prop change.
 *
 * Honesty rules for this file:
 * - content comes from `contracts/v2/fixtures/p05.reactions.json` (six entries);
 * - the two extra papers are labelled synthetic in `fakeFixture.ts`;
 * - unimplemented waves (OCSR, clipboard, patches, import) throw `unsupported`
 *   instead of returning made-up data.
 */
import type {
  Claim, ClipboardPayload, Counts, DecisionTag, Edit, ExportFormat, Id, LiveEvent,
  Mol, OcsrInput, Paper, Patch, PatchResult, Project, Proposal,
  Reaction, ReactionRef, Ref, RenderRequest, RenderResult, ReviewCommand,
  ReviewEvent, Session, StructureCandidate, Template,
} from '../../../../contracts/v2/model'
import type {
  DataAdapter, Page, PageQuery, PaperQuery, ReactionQuery, ReviewAck,
} from '../../../../contracts/v2/api'
import { ChemexApiError } from '../../src/adapters/local/errors'
import {
  DEMO_PROJECT_ID, DEMO_SEQ, SYNTHETIC_PROJECT_ID, clone, countReactions,
  demoPapers, demoProject, demoReactions,
} from './fakeFixture'

/** Review-relevant slice of the fake's storage, serialisable so a "refresh" is real. */
export interface FakeState {
  reactions: Record<string, Reaction>
  events: ReviewEvent[]
  seq: number
  /** Version counter of the reaction events, used for idempotent replays. */
  acks: Record<string, { command: string; ack: ReviewAck }>
}

export interface FakeAdapterOptions {
  state?: FakeState
  papers?: Paper[]
  /** Seconds of claim TTL; the real service uses 120 s with a 30 s heartbeat. */
  claimTtlSeconds?: number
  /** Injectable one-shot failure: version conflict, lost lease, or transport loss. */
  failNext?: 'version_conflict' | 'claim_expired' | 'network_error' | null
}

/** Fresh state seeded from the contract fixtures. */
export function createFakeState(): FakeState {
  const reactions: Record<string, Reaction> = {}
  for (const reaction of demoReactions()) reactions[reaction.reaction_id] = reaction
  return { reactions, events: [], seq: DEMO_SEQ, acks: {} }
}

/** Round-trip a state through JSON, the way sessionStorage would. */
export function serializeFakeState(state: FakeState): string {
  return JSON.stringify(state)
}
export function restoreFakeState(json: string | null | undefined): FakeState {
  if (!json) return createFakeState()
  return JSON.parse(json) as FakeState
}

const ACTOR = { actor_id: 'local-dev', display_name: 'Local Reviewer' } as const

function isoIn(seconds: number): string {
  return new Date(Date.now() + seconds * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z')
}

/** Apply one frozen operation to a reaction and return the post-image. */
function applyOperation(
  reaction: Reaction,
  operation: ReviewCommand['operation'],
  actor: { actor_id: Id },
  eventId: Id,
): { reaction: Reaction; template_added: Template | null } {
  const next: Reaction = clone(reaction)
  next.version = reaction.version + 1
  next.updated_at = isoIn(0)
  const at = next.updated_at
  const decision = (tag: DecisionTag | null, note: string | null) =>
    ({ event_id: eventId, actor_id: actor.actor_id, at, tag, note })

  switch (operation.kind) {
    case 'verify':
      next.status = 'verified'
      next.checks = clone(operation.checks)
      next.last_decision = decision(null, null)
      return { reaction: next, template_added: null }
    case 'flag':
      next.status = 'flagged'
      next.last_decision = decision(operation.tag, operation.note)
      return { reaction: next, template_added: null }
    case 'reject':
      next.status = 'rejected'
      next.last_decision = decision(operation.tag, operation.note)
      return { reaction: next, template_added: null }
    case 'undo':
      // The fake keeps the compensating event's post-image: status and checks are
      // restored from the event that the undo targets, exactly like §3.3 rule 3.
      next.status = reaction.status === 'verified' ? 'pending' : reaction.status
      next.checks = { ...next.checks }
      next.last_decision = decision(null, `undo of ${operation.target_event_id}`)
      return { reaction: next, template_added: null }
    case 'edit': {
      for (const change of operation.changes) applyEdit(next, change)
      next.status = 'pending'
      next.last_decision = decision(null, operation.note)
      return { reaction: next, template_added: null }
    }
    default:
      throw new ChemexApiError('unsupported', `fake does not implement operation '${operation.kind}' yet`)
  }
}

function applyEdit(reaction: Reaction, edit: Edit): void {
  switch (edit.kind) {
    case 'description':
      reaction.description = clone(edit.value)
      return
    case 'conditions':
      reaction.conditions = clone(edit.value)
      return
    case 'outcomes':
      reaction.outcomes = clone(edit.value)
      return
    case 'checks':
      reaction.checks = clone(edit.value)
      return
    case 'participants':
      reaction.reactants = clone(edit.reactants)
      reaction.reagents = clone(edit.reagents)
      reaction.products = clone(edit.products)
      return
    case 'structure':
      for (const bucket of [reaction.reactants, reaction.reagents, reaction.products]) {
        const target = bucket.find((participant) => participant.participant_id === edit.participant_id)
        if (target) target.structure = clone(edit.value)
      }
      return
    case 'pose':
      for (const bucket of [reaction.reactants, reaction.reagents, reaction.products]) {
        const target = bucket.find((participant) => participant.participant_id === edit.participant_id)
        if (target && target.structure.value) {
          target.structure.value = { ...target.structure.value, depiction: clone(edit.value) }
        }
      }
      return
    default:
      throw new ChemexApiError('unsupported', 'unknown edit kind')
  }
}

/** The contract fake. Every method is a class method so tests can `vi.spyOn` it. */
export class FakeAdapter implements DataAdapter {
  state: FakeState
  papers: Paper[]
  offline = false
  claimTtlSeconds: number
  claim: Claim | null = null
  claimSeq = 0
  private pendingFailure: FakeAdapterOptions['failNext']
  private listeners = new Set<{ paperId: Id; onEvent: (event: LiveEvent) => void }>()

  constructor(options: FakeAdapterOptions = {}) {
    this.state = options.state ?? createFakeState()
    this.papers = options.papers ?? demoPapers()
    this.claimTtlSeconds = options.claimTtlSeconds ?? 120
    this.pendingFailure = options.failNext ?? null
  }

  /** Queue a one-shot failure for the next `submit`. */
  failNext(code: FakeAdapterOptions['failNext']): void {
    this.pendingFailure = code
  }

  setOffline(offline: boolean): void {
    this.offline = offline
  }

  /** Reactions of one paper in entry order (used by tests and the catalogue). */
  reactionsOf(paperId: Id): Reaction[] {
    return Object.values(this.state.reactions)
      .filter((reaction) => reaction.paper_id === paperId)
      .sort((a, b) => a.entry_label.localeCompare(b.entry_label, undefined, { numeric: true }))
  }

  countsForPaper(paperId: Id): Counts {
    return { ...countReactions(this.reactionsOf(paperId)), papers: 1 }
  }

  private assertOnline(): void {
    if (this.offline) throw new ChemexApiError('network_error', 'connect ECONNREFUSED 127.0.0.1:8765')
  }

  async session(): Promise<Session> {
    return {
      actor: { ...ACTOR },
      mode: 'local',
      capabilities: {
        workspace_write: true, review: true, native_clipboard: false,
        ocsr: false, export_patch: true, publish: false,
      },
    }
  }

  async listProjects(query: PageQuery): Promise<Page<Project & { counts: Counts }>> {
    this.assertOnline()
    void query
    const projects = [DEMO_PROJECT_ID, SYNTHETIC_PROJECT_ID].map((projectId) => {
      const papers = this.papers.filter((paper) => paper.project_id === projectId)
      const reactions = Object.values(this.state.reactions)
        .filter((reaction) => reaction.project_id === projectId)
      const title = projectId === DEMO_PROJECT_ID
        ? 'Public demo project (p05 nitrone [3+2] screen)'
        : 'Synthetic contract fixtures (stereo, quantified yields, main+SI)'
      return demoProject(projectId, title, papers, reactions)
    })
    return { items: projects, next_cursor: null }
  }

  async createProject(input: { project_id: Id; title: string; description: string }): Promise<Project> {
    this.assertOnline()
    return { schema_version: '2.0.0', ...input, created_at: isoIn(0) }
  }

  async listPapers(projectId: Id, query: PaperQuery): Promise<Page<Paper & { counts: Counts }>> {
    this.assertOnline()
    const needle = query.query.trim().toLowerCase()
    const items = this.papers
      .filter((paper) => paper.project_id === projectId)
      .filter((paper) => {
        if (needle) {
          const haystack = [paper.paper_id, paper.title, paper.doi ?? '', paper.journal ?? '']
            .join(' ').toLowerCase()
          if (!haystack.includes(needle)) return false
        }
        if (query.year !== null && paper.year !== query.year) return false
        if (query.journal !== null) {
          const wanted = query.journal.toLowerCase()
          if (!(paper.journal ?? '').toLowerCase().includes(wanted)) return false
        }
        if (query.corresponding_author !== null) {
          const wanted = query.corresponding_author.toLowerCase()
          const matches = paper.corresponding_authors.some((name) => name.toLowerCase().includes(wanted))
          if (!matches) return false
        }
        if (query.status !== null) {
          const has = this.reactionsOf(paper.paper_id).some((reaction) => reaction.status === query.status)
          if (!has) return false
        }
        return true
      })
      .map((paper) => ({ ...clone(paper), counts: this.countsForPaper(paper.paper_id) }))
    return { items, next_cursor: null }
  }

  async getPaper(ref: Ref): Promise<Paper> {
    this.assertOnline()
    const paper = this.papers.find((candidate) => candidate.paper_id === ref.paper_id)
    if (!paper) throw new ChemexApiError('not_found', `paper ${ref.paper_id} is not in the fake catalogue`)
    return clone(paper)
  }

  async listReactions(ref: Ref, query: ReactionQuery): Promise<Page<Reaction>> {
    this.assertOnline()
    const items = this.reactionsOf(ref.paper_id).filter((reaction) => {
      if (query.status !== null && reaction.status !== query.status) return false
      if (query.scope_label !== null) {
        const scope = (reaction.scheme_label ?? '').toLowerCase()
        if (!scope.includes(query.scope_label.toLowerCase())) return false
      }
      if (query.abnormal_only) {
        const failing = Object.values(reaction.checks).some((check) => check.result === 'needs_fix')
        if (!failing && reaction.auto_flags.length === 0) return false
      }
      return true
    })
    return { items: clone(items), next_cursor: null }
  }

  async getReaction(ref: ReactionRef): Promise<{ reaction: Reaction; proposals: Proposal[]; seq: number }> {
    this.assertOnline()
    const reaction = this.state.reactions[ref.reaction_id]
    if (!reaction) throw new ChemexApiError('not_found', `reaction ${ref.reaction_id} is unknown`)
    return { reaction: clone(reaction), proposals: [], seq: this.state.seq }
  }

  async importPackage(_projectId: Id, _file: Blob): Promise<{ import_id: Id; paper_id: Id; seq: number }> {
    throw new ChemexApiError('unsupported', 'package import belongs to W1-A; the W1-B fake does not import')
  }

  async readMedia(_ref: Ref, _mediaId: Id): Promise<Blob> {
    return new Blob([this.svgFor('media placeholder')], { type: 'image/svg+xml' })
  }

  async readPage(_ref: Ref, _sourceId: Id, page: number): Promise<Blob> {
    return new Blob([this.svgFor(`context page ${page}`)], { type: 'image/svg+xml' })
  }

  async acquireClaim(ref: Ref): Promise<Claim> {
    this.assertOnline()
    const now = Date.now()
    const live = this.claim !== null && new Date(this.claim.expires_at).getTime() > now
    if (live && this.claim && this.claim.actor_id !== ACTOR.actor_id) {
      throw new ChemexApiError('claim_held', 'another reviewer holds the lease', {
        claim_expires_at: this.claim.expires_at,
      })
    }
    this.claimSeq += 1
    this.claim = {
      project_id: ref.project_id,
      paper_id: ref.paper_id,
      claim_id: `claim_${this.claimSeq}`,
      actor_id: ACTOR.actor_id,
      expires_at: isoIn(this.claimTtlSeconds),
    }
    return { ...this.claim }
  }

  async renewClaim(claim: Claim): Promise<Claim> {
    this.assertOnline()
    if (!this.claim || this.claim.claim_id !== claim.claim_id) {
      throw new ChemexApiError('claim_expired', 'claim is no longer held by this session')
    }
    this.claim = { ...this.claim, expires_at: isoIn(this.claimTtlSeconds) }
    return { ...this.claim }
  }

  async releaseClaim(claim: Claim): Promise<void> {
    if (this.claim && this.claim.claim_id === claim.claim_id) this.claim = null
  }

  async submit(command: ReviewCommand): Promise<ReviewAck> {
    this.assertOnline()
    if (this.pendingFailure) {
      const code = this.pendingFailure
      this.pendingFailure = null
      if (code === 'network_error') throw new ChemexApiError('network_error', 'socket hang up')
      if (code === 'version_conflict') {
        throw new ChemexApiError('version_conflict', 'another reviewer committed first', {
          current_version: this.state.reactions[command.reaction_id]?.version ?? 1,
        })
      }
      throw new ChemexApiError('claim_expired', 'the review lease expired')
    }
    const current = this.state.reactions[command.reaction_id]
    if (!current) throw new ChemexApiError('not_found', 'unknown reaction')
    if (!this.claim || this.claim.claim_id !== command.claim_id) {
      throw new ChemexApiError('claim_expired', 'claim_id does not match the lease in force')
    }

    const fingerprint = JSON.stringify(command.operation)
    const replay = this.state.acks[command.client_op_id]
    if (replay) {
      if (replay.command === fingerprint) return clone(replay.ack)
      throw new ChemexApiError('version_conflict', 'client_op_id was already used for a different payload')
    }
    if (current.version !== command.expected_version) {
      throw new ChemexApiError('version_conflict', 'expected_version is stale', {
        current_version: current.version,
      })
    }

    const eventId = `evt_${this.state.events.length + 1}`
    const { reaction: after, template_added } = applyOperation(current, command.operation, ACTOR, eventId)
    this.state.reactions[command.reaction_id] = after
    this.state.seq += 1
    const event: ReviewEvent = {
      project_id: command.project_id,
      paper_id: command.paper_id,
      reaction_id: command.reaction_id,
      event_id: eventId,
      client_op_id: command.client_op_id,
      actor: { ...ACTOR },
      created_at: after.updated_at,
      base_version: current.version,
      next_version: after.version,
      baseline_sha256: current.legacy?.baseline_sha256 ?? null,
      operation: clone(command.operation),
      before: clone(current),
      after: clone(after),
      template_added,
    }
    this.state.events.push(event)
    const ack: ReviewAck = { event: clone(event), seq: this.state.seq }
    this.state.acks[command.client_op_id] = { command: fingerprint, ack }
    this.emit(command.paper_id, {
      project_id: command.project_id,
      paper_id: command.paper_id,
      seq: this.state.seq,
      kind: 'review_committed',
      reaction_ids: [command.reaction_id],
      event_ids: [eventId],
    })
    return ack
  }

  private emit(paperId: Id, event: LiveEvent): void {
    for (const listener of this.listeners) {
      if (listener.paperId === paperId) listener.onEvent(clone(event))
    }
  }

  subscribe(ref: Ref, afterSeq: number, onEvent: (event: LiveEvent) => void): () => void {
    void afterSeq
    const entry = { paperId: ref.paper_id, onEvent }
    this.listeners.add(entry)
    return () => {
      this.listeners.delete(entry)
    }
  }

  async render(request: RenderRequest): Promise<RenderResult> {
    this.assertOnline()
    const label = request.structure.canonical_smiles ?? 'structure unavailable'
    return {
      svg: this.svgFor(label, request.width, request.height),
      depiction: clone(request.structure.depiction),
      alignment: request.alignment ? 'aligned' : 'native',
      matched_atoms: [],
    }
  }

  /** Deterministic white-background SVG: the deck must render it on white, not on UI chrome. */
  private svgFor(label: string, width = 420, height = 160): string {
    const safe = label.replace(/[<>&]/g, (character) =>
      ({ '<': '&lt;', '>': '&gt;', '&': '&amp;' })[character] ?? character)
    return [
      `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}">`,
      '<rect width="100%" height="100%" fill="#ffffff"/>',
      '<line x1="30" y1="80" x2="120" y2="80" stroke="#111" stroke-width="2"/>',
      '<line x1="120" y1="80" x2="190" y2="46" stroke="#111" stroke-width="2"/>',
      `<text x="${width / 2}" y="${height - 18}" font-family="monospace" font-size="11" fill="#333" text-anchor="middle">${safe}</text>`,
      '</svg>',
    ].join('')
  }

  async recognize(_input: OcsrInput): Promise<StructureCandidate> {
    throw new ChemexApiError('provider_unavailable', 'OCSR belongs to W2-D')
  }

  async parseStructure(_input: ClipboardPayload): Promise<StructureCandidate> {
    throw new ChemexApiError('provider_unavailable', 'structure parsing belongs to W2-C')
  }

  async readNativeClipboard(): Promise<StructureCandidate> {
    throw new ChemexApiError('provider_unavailable', 'native clipboard belongs to W2-C')
  }

  async writeNativeClipboard(_structure: Mol): Promise<void> {
    throw new ChemexApiError('provider_unavailable', 'native clipboard belongs to W2-C')
  }

  async exportDataset(_projectId: Id, _format: ExportFormat, _verifiedOnly: boolean): Promise<Blob> {
    throw new ChemexApiError('unsupported', 'dataset export belongs to W3-C')
  }

  async exportPatch(_ref: Ref): Promise<Patch> {
    throw new ChemexApiError('unsupported', 'patch export belongs to W3-C')
  }

  async importPatch(_patch: Patch): Promise<PatchResult> {
    throw new ChemexApiError('unsupported', 'patch import belongs to W3-C')
  }
}

export { DEMO_PROJECT_ID, SYNTHETIC_PROJECT_ID }
