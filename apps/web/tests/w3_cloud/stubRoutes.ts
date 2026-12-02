/**
 * Route handlers for the contract-level cloud stub (see `stubServer.ts`).
 *
 * Every handler answers the *frozen* envelope from `contracts/v2/api.ts`:
 * success `{ok:true,value}`, failure `{ok:false,error:{code,message,
 * current_version,claim_expires_at,conflict_event_ids}}`, plus native HTTP for
 * media/`204` and an HTML first screen for `/`.
 *
 * The concurrency protocol is real, not simulated: claim mutex (§3.3 rule 1),
 * `client_op_id` idempotency and optimistic CAS in one step (rule 2), and the
 * compensating `undo` (rule 3). That is what lets the two-client tests prove the
 * UI behaviour instead of asserting a mocked one.
 */
import type { ApiErrorBody, ErrorCode, ReviewAck } from '../../../../contracts/v2/api'
import type {
  Claim, ISOTime, LiveEvent, Operation, Patch, Reaction, ReviewCommand,
  ReviewEvent, StructureCandidate,
} from '../../../../contracts/v2/model'
import {
  ACTORS, CLAIM_TTL_SECONDS, COLLAB_PUBLICATION_ID, DEMO_PROJECT_ID, PATCH_SNAPSHOT_SHA,
  claimModel, countsOf, currentClaims, isoIn, projectCounts, type StubStore,
} from './stubSeed'

export interface StubResponse {
  status: number
  body: unknown
  /** `html` is only used by `/`; everything under `/api/v2` is JSON. */
  as?: 'json' | 'html' | 'bytes' | 'void'
  contentType?: string
}

function ok<T>(value: T, status = 200): StubResponse {
  return { status, body: { ok: true, value } }
}

export function fail(
  status: number,
  code: ErrorCode,
  message: string,
  extra: Partial<Pick<ApiErrorBody, 'current_version' | 'claim_expires_at' | 'conflict_event_ids'>> = {},
): StubResponse {
  const error: ApiErrorBody = {
    code,
    message,
    current_version: extra.current_version ?? null,
    claim_expires_at: extra.claim_expires_at ?? null,
    conflict_event_ids: extra.conflict_event_ids ?? [],
  }
  return { status, body: { ok: false, error } }
}

export const notFound = (what: string): StubResponse =>
  fail(404, 'not_found', `${what} not found`)

const unsupported = (message: string): StubResponse => fail(501, 'unsupported', message)

function nowIso(): ISOTime {
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z')
}

function payloadHash(command: ReviewCommand): string {
  return JSON.stringify(command)
}

/**
 * Projection of one non-undo operation.
 *
 * The stub only needs the *status/version* projection to be faithful: the event
 * carries the full before/after images, which is what the UI compares on a 409.
 */
function applyOperation(reaction: Reaction, operation: Operation): Reaction {
  const next = structuredClone(reaction) as Reaction
  next.updated_at = nowIso()
  switch (operation.kind) {
    case 'verify':
      next.status = 'verified'
      return next
    case 'flag':
      next.status = 'flagged'
      return next
    case 'reject':
      next.status = 'rejected'
      return next
    case 'edit':
    case 'undo':
    case 'adopt_proposal':
    case 'set_template':
      // The projection is replaced by the event's `after`; nothing to infer here.
      return next
  }
}

function liveEvent(store: StubStore, paperId: string, kind: LiveEvent['kind'], reactionIds: string[], eventIds: string[]): LiveEvent {
  const seq = store.seq[paperId] ?? 0
  return {
    project_id: DEMO_PROJECT_ID,
    paper_id: paperId,
    seq,
    kind,
    reaction_ids: reactionIds,
    event_ids: eventIds,
  }
}


export interface RouteContext {
  store: StubStore
  method: string
  /** Path without the `/api/v2` prefix, e.g. `/projects/proj_public_demo/papers`. */
  segments: string[]
  /** Raw query string, including the leading `?` when present. */
  search: string
  actor: string
  requestBody: unknown
}

function currentClaim(store: StubStore, paperId: string, actor: string): { claim: StubClaimLike | null; valid: boolean; expired: boolean; holder: string } {
  const claim = store.claims[paperId]
  if (!claim) return { claim: null, valid: false, expired: false, holder: '' }
  const expired = Date.parse(claim.expires_at) <= Date.now()
  return { claim, valid: !expired && claim.actor_id === actor, expired, holder: claim.actor_id }
}

type StubClaimLike = { claim_id: string; actor_id: string; expires_at: ISOTime }

/* ------------------------------- session/catalogs -------------------------- */

export function sessionResponse(actor: string): StubResponse {
  return ok({
    actor: { actor_id: actor, display_name: ACTORS[actor] ?? actor },
    mode: 'cloud',
    capabilities: {
      workspace_write: false, review: true, native_clipboard: false,
      ocsr: true, export_patch: true, publish: false,
    },
  })
}

export function projectsResponse(store: StubStore): StubResponse {
  return ok({
    items: [{ ...store.project, counts: projectCounts(store) }],
    next_cursor: null,
  })
}

export function papersResponse(store: StubStore, search: string): StubResponse {
  const params = new URLSearchParams(search)
  const query = (params.get('query') ?? '').toLowerCase()
  const year = params.get('year')
  const journal = params.get('journal')
  const author = params.get('corresponding_author')
  const items = store.papers
    .filter((paper) => query === '' || `${paper.title} ${paper.doi ?? ''}`.toLowerCase().includes(query))
    .filter((paper) => year === null || String(paper.year) === year)
    .filter((paper) => journal === null || paper.journal === journal)
    .filter((paper) => author === null || paper.corresponding_authors.includes(author))
    .map((paper) => ({ ...paper, counts: countsOf(store, paper.paper_id) }))
  return ok({ items, next_cursor: null })
}

export function paperResponse(store: StubStore, paperId: string): StubResponse {
  const paper = store.papers.find((candidate) => candidate.paper_id === paperId)
  return paper ? ok(paper) : notFound(`paper ${paperId}`)
}

export function reactionsResponse(store: StubStore, paperId: string, search: string): StubResponse {
  const params = new URLSearchParams(search)
  const status = params.get('status')
  const abnormalOnly = params.get('abnormal_only') === 'true'
  const scope = params.get('scope_label')
  const items = (store.reactions[paperId] ?? [])
    .filter((reaction) => status === null || reaction.status === status)
    .filter((reaction) => !abnormalOnly || reaction.auto_flags.length > 0)
    .filter((reaction) => scope === null || reaction.scheme_label === scope)
  return ok({ items, next_cursor: null })
}

export function reactionResponse(store: StubStore, paperId: string, reactionId: string): StubResponse {
  const reaction = (store.reactions[paperId] ?? []).find((candidate) => candidate.reaction_id === reactionId)
  if (!reaction) return notFound(`reaction ${reactionId}`)
  return ok({ reaction, proposals: [], seq: store.seq[paperId] ?? 0 })
}

/* ----------------------------------- claims -------------------------------- */

/** A later expiry than `previous` (second-resolution wire timestamps), like both real servers. */
function laterExpiry(previous: string | undefined): string {
  const candidate = isoIn(CLAIM_TTL_SECONDS)
  if (previous === undefined || candidate > previous) return candidate
  return new Date(Date.parse(previous) + 1000).toISOString().replace(/\.\d{3}Z$/, 'Z')
}

export function acquireClaimResponse(store: StubStore, paperId: string, actor: string): StubResponse {
  store.claimAttempts += 1
  const existing = store.claims[paperId]
  const stillValid = existing !== undefined && Date.parse(existing.expires_at) > Date.now()
  if (stillValid && existing.actor_id !== actor) {
    // §3.3 rule 1: a live lease held by someone else is `423`, and the reviewer
    // keeps browsing. This is the read-only branch the UI has to render.
    return fail(423, 'claim_held', `This paper is leased by ${existing.actor_id} until ${existing.expires_at}.`, {
      claim_expires_at: existing.expires_at,
    })
  }
  const claim: Claim = claimModel(paperId, {
    claim_id: existing?.claim_id ?? `claim_${paperId}_${actor}`,
    actor_id: actor,
    expires_at: laterExpiry(existing?.expires_at),
  })
  store.claims[paperId] = { claim_id: claim.claim_id, actor_id: actor, expires_at: claim.expires_at }
  return ok(claim, 201)
}

export function renewClaimResponse(store: StubStore, paperId: string, claimId: string, actor: string): StubResponse {
  const existing = store.claims[paperId]
  if (!existing || existing.claim_id !== claimId) {
    return fail(410, 'claim_expired', 'The review lease no longer exists — re-claim the paper.', {})
  }
  if (existing.actor_id !== actor) {
    return fail(423, 'claim_held', 'The review lease moved to another reviewer.', {
      claim_expires_at: existing.expires_at,
    })
  }
  if (Date.parse(existing.expires_at) <= Date.now()) {
    delete store.claims[paperId]
    return fail(410, 'claim_expired', 'The review lease expired — re-claim the paper.', {})
  }
  const renewed: Claim = claimModel(paperId, {
    claim_id: existing.claim_id, actor_id: actor, expires_at: laterExpiry(existing.expires_at),
  })
  store.claims[paperId] = { claim_id: renewed.claim_id, actor_id: actor, expires_at: renewed.expires_at }
  return ok(renewed)
}

export function releaseClaimResponse(
  store: StubStore, paperId: string, claimId: string, actor: string, expectedExpiresAt: string | null = null,
): StubResponse {
  const existing = store.claims[paperId]
  if (!existing || existing.claim_id !== claimId || existing.actor_id !== actor) {
    return fail(410, 'claim_expired', 'The review lease was already released or reassigned.', {})
  }
  // Compare-and-release, like both real servers: the same subject resumes one
  // claim id, so a stale "release on leave" carrying an older expiry is a no-op.
  if (expectedExpiresAt !== null && expectedExpiresAt !== existing.expires_at) {
    return { status: 204, body: null, as: 'void' }
  }
  delete store.claims[paperId]
  return { status: 204, body: null, as: 'void' }
}

/* ---------------------------------- reviews -------------------------------- */

export function submitReviewResponse(
  store: StubStore, paperId: string, reactionId: string, actor: string, body: unknown,
): StubResponse {
  if (typeof body !== 'object' || body === null) return fail(400, 'invalid_payload', 'missing ReviewCommand')
  const command = body as ReviewCommand
  if (command.reaction_id !== reactionId) return fail(400, 'invalid_payload', 'reaction id mismatch')
  const lease = currentClaim(store, paperId, actor)
  if (!lease.claim) {
    return fail(409, 'claim_required', 'Take the paper lease before reviewing.', {})
  }
  if (lease.expired) {
    return fail(410, 'claim_expired', 'The review lease expired — re-claim the paper.', {})
  }
  if (lease.holder !== actor) {
    return fail(423, 'claim_held', 'Another reviewer holds this paper.', {})
  }
  if (lease.claim?.claim_id !== command.claim_id) {
    return fail(409, 'claim_expired', 'The submission carries a stale claim id.', {})
  }

  const replay = store.acks[command.client_op_id]
  if (replay) {
    if (replay.payload === payloadHash(command)) return ok(replay.ack)
    return fail(409, 'version_conflict', 'This client_op_id was already used with a different payload.', {
      current_version: reactionVersion(store, paperId, reactionId),
    })
  }

  const reactions = store.reactions[paperId] ?? []
  const reaction = reactions.find((candidate) => candidate.reaction_id === reactionId)
  if (!reaction) return notFound(`reaction ${reactionId}`)
  if (reaction.version !== command.expected_version) {
    return fail(409, 'version_conflict', `The entry moved to v${reaction.version}.`, {
      current_version: reaction.version,
    })
  }

  const before = structuredClone(reaction) as Reaction
  let after: Reaction
  if (command.operation.kind === 'undo') {
    // §3.3 rule 3: only the reviewer's own decision, and only while it is the
    // latest event of this reaction, may be compensated.
    const target = store.events.find(
      (event) => event.event_id === (command.operation as Extract<Operation, { kind: 'undo' }>).target_event_id,
    )
    const isLatest = target !== undefined
      && store.events.filter((event) => event.reaction_id === reactionId).at(-1)?.event_id === target.event_id
    if (!target || !isLatest || target.actor.actor_id !== actor) {
      return fail(409, 'invalid_payload', 'undo targets a decision that is not yours, or is no longer the latest.', {})
    }
    after = { ...(structuredClone(target.before) as Reaction), version: reaction.version + 1, updated_at: nowIso() }
  } else {
    after = applyOperation(reaction, command.operation)
    after.version = reaction.version + 1
  }

  const seq = (store.seq[paperId] ?? 0) + 1
  store.seq[paperId] = seq
  const event: ReviewEvent = {
    project_id: DEMO_PROJECT_ID,
    paper_id: paperId,
    reaction_id: reactionId,
    event_id: `ev.${paperId}.${seq}`,
    client_op_id: command.client_op_id,
    actor: { actor_id: actor, display_name: ACTORS[actor] ?? actor },
    created_at: nowIso(),
    base_version: reaction.version,
    next_version: after.version,
    baseline_sha256: null,
    operation: command.operation,
    before,
    after,
    template_added: null,
  }
  reactions[reactions.indexOf(reaction)] = after
  store.events.push(event)
  if (command.operation.kind !== 'undo') {
    after.last_decision = {
      event_id: event.event_id,
      actor_id: actor,
      at: event.created_at,
      tag: 'other',
      note: command.operation.kind === 'flag' || command.operation.kind === 'reject'
        ? command.operation.note
        : null,
    }
    event.after = after
  }
  const ack: ReviewAck = { event, seq }
  store.acks[command.client_op_id] = { payload: payloadHash(command), ack }
  store.lastLiveEvent = liveEvent(store, paperId, 'review_committed', [reactionId], [event.event_id])
  return ok(ack)
}

function reactionVersion(store: StubStore, paperId: string, reactionId: string): number {
  const reaction = (store.reactions[paperId] ?? []).find((candidate) => candidate.reaction_id === reactionId)
  return reaction ? reaction.version : 0
}

/* ---------------------------------- patch ---------------------------------- */

export function patchResponse(store: StubStore, paperId: string): StubResponse {
  const events = store.events.filter((event) => event.paper_id === paperId)
  const patch: Patch = {
    project_id: DEMO_PROJECT_ID,
    paper_id: paperId,
    schema_version: '2.0.0',
    patch_id: `patch_${COLLAB_PUBLICATION_ID}_${paperId}`,
    publication_id: COLLAB_PUBLICATION_ID,
    paper_snapshot_sha256: PATCH_SNAPSHOT_SHA,
    exported_at: nowIso(),
    events,
  }
  return ok(patch)
}

/* -------------------------------- chemistry -------------------------------- */

export function renderResponse(store: StubStore, body: unknown): StubResponse {
  if (store.chemistry === 'down') {
    return fail(503, 'provider_unavailable', 'The chemistry service is unreachable (stub outage).')
  }
  const request = (typeof body === 'object' && body !== null ? body : {}) as { width?: number; height?: number }
  const width = typeof request.width === 'number' ? request.width : 320
  const height = typeof request.height === 'number' ? request.height : 160
  return ok({
    svg: `<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="${height}" viewBox="0 0 ${width} ${height}"><rect width="100%" height="100%" fill="#ffffff"/><text x="12" y="32" font-family="sans-serif" font-size="14">stub depiction</text></svg>`,
    depiction: { basis: 'generated' },
    alignment: 'generated',
    matched_atoms: [],
  })
}

export function structureCandidateResponse(store: StubStore): StubResponse {
  if (store.chemistry === 'down') {
    return fail(503, 'provider_unavailable', 'The chemistry service is unreachable (stub outage).')
  }
  const candidate: StructureCandidate = {
    structure: {
      molblock_v3000: null,
      molblock_v2000: null,
      smiles: 'CCO',
      canonical_smiles: 'CCO',
      inchi: null,
      formula: null,
      mass: null,
      coordinate_origin: 'none',
      depiction: { basis: 'generated' },
      source_crop_id: null,
      stereo: { defined: false, descriptors: [] },
      isotopes: [],
      enhanced_stereo: [],
    },
    provider: 'indigo',
    input_sha256: 'c'.repeat(64),
    confidence: null,
    warnings: [],
  } as unknown as StructureCandidate
  return ok(candidate)
}

export function collaborationResponse(store: StubStore, actor: string): StubResponse {
  if (!store.collaboration) {
    return fail(404, 'not_found', 'This deployment does not expose the collaboration aggregate.')
  }
  const leases = currentClaims(store)
  const total = projectCounts(store)
  const papers = store.papers.map((paper) => {
    const counts = countsOf(store, paper.paper_id)
    const lease = leases[paper.paper_id]
    const state = !lease ? 'free' : lease.claim.actor_id === actor ? 'held_by_me' : 'held_by_other'
    return {
      paper_id: paper.paper_id,
      title: paper.title,
      state,
      holder: lease ? { actor_id: lease.claim.actor_id, display_name: lease.display_name } : null,
      expires_at: lease ? lease.claim.expires_at : null,
      pending: counts.pending,
      verified: counts.verified,
      total: counts.reactions,
    }
  })
  const reviewers = new Set(store.events.map((event) => event.actor.actor_id)).size
  return ok({
    project: { ...total, project_id: DEMO_PROJECT_ID, title: store.project.title, reviewers },
    papers,
    seq: Math.max(...Object.values(store.seq)),
    generated_at: nowIso(),
  })
}

export { unsupported }
