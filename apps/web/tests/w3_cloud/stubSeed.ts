/**
 * Seed data for the contract-level cloud stub.
 *
 * W3-A has not landed `apps/cloud` yet (no Cloudflare account, no DO), so the
 * public backend used by the W3-B gates is a **stub that speaks the frozen
 * `/api/v2` wire from `contracts/v2/api.ts` + 搂3.3**. To avoid inventing review
 * content it is seeded from the same frozen fixtures the W1-B fake uses:
 * `p05` is the real migrated six-entry package; `p06` is a byte-cloned copy with
 * a different paper id so two reviewers can work on *different* papers.
 *
 * Loading the fixtures through `node:fs` (instead of `import ... .json`) keeps
 * this module usable from both vitest and the Playwright spec, which runs under
 * its own transpiler.
 */
import { existsSync, readFileSync } from 'node:fs'

import type { ReviewAck } from '../../../../contracts/v2/api'
import type {
  Claim, Counts, ISOTime, LiveEvent, Paper, Project, Reaction, ReactionFile, ReviewEvent,
} from '../../../../contracts/v2/model'

/** Repository root, derived from this file's URL (no `node:path` import needed). */
export function moduleDirectory(): string {
  const pathname = decodeURIComponent(new URL(import.meta.url).pathname)
  return pathname.replace(/^\/([A-Za-z]:)/, '$1').replace(/\/$/, '')
}

/**
 * Repository root, found by walking up from this module until the frozen contract
 * is visible. Walking up (instead of counting path segments) keeps the lookup
 * correct under vitest, Playwright and a plain Node run alike.
 */
export function repoRoot(): string {
  let directory = moduleDirectory()
  for (let hops = 0; hops < 8; hops += 1) {
    if (existsSync(`${directory}/contracts/v2/api.ts`)) return directory
    directory = directory.split('/').slice(0, -1).join('/')
  }
  throw new Error('could not locate the repository root from the w3_cloud stub')
}

function readFixture<T>(relative: string): T {
  return JSON.parse(readFileSync(`${repoRoot()}/${relative}`, 'utf8')) as T
}

export const DEMO_PROJECT_ID = 'proj_public_demo'
export const PAPER_A = 'p05'
export const PAPER_B = 'p06'
export const REVIEWER_A = 'cloud-reviewer-a'
export const REVIEWER_B = 'cloud-reviewer-b'

export const ACTORS: Record<string, string> = {
  [REVIEWER_A]: 'Reviewer A (cloud)',
  [REVIEWER_B]: 'Reviewer B (cloud)',
  'cloud-publisher': 'Publication bot',
}

export const CLAIM_TTL_SECONDS = 120
export const COLLAB_PUBLICATION_ID = 'pub_demo_20261201'
export const PATCH_SNAPSHOT_SHA = 'b'.repeat(64)

export function isoIn(seconds: number, from = Date.now()): ISOTime {
  return new Date(from + seconds * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z')
}

/** Byte-identical clone with a different paper id (reaction ids follow the paper). */
export function clonePaperReactions(file: ReactionFile, paperId: string): Reaction[] {
  return file.reactions.map((reaction) => {
    const clone = structuredClone(reaction) as Reaction
    clone.paper_id = paperId
    clone.reaction_id = clone.reaction_id.replace(`.${file.paper_id}.`, `.${paperId}.`)
    return clone
  })
}

export interface StubClaim {
  claim_id: string
  actor_id: string
  expires_at: ISOTime
}

export interface StubStore {
  project: Project
  papers: Paper[]
  /** paper_id -> reactions (each paper has its own version counters). */
  reactions: Record<string, Reaction[]>
  claims: Record<string, StubClaim>
  events: ReviewEvent[]
  /** paper_id -> paper-level `seq`. */
  seq: Record<string, number>
  /** client_op_id -> payload hash + ACK (idempotent replay, 搂3.3 rule 2). */
  acks: Record<string, { payload: string; ack: ReviewAck }>
  /** `/chem/*` availability, flipped by the outage tests. */
  chemistry: 'up' | 'down'
  /** Serve `GET P/collaboration`; flip off to prove the honest fallback. */
  collaboration: boolean
  /** Context pages: the real cloud release has no pre-generated pages (404). */
  pagesAvailable: boolean
  /** Every request the stub answered, for the adapter parity assertions. */
  log: { method: string; path: string }[]
  /** Claim acquisition attempts per paper, for the mutual-exclusion assertions. */
  claimAttempts: number
  /** Most recent `/live` frame the stub would push (REST-only; see `stubServer.ts`). */
  lastLiveEvent: LiveEvent | null
}

export function createStubStore(): StubStore {
  const project: Project = {
    schema_version: '2.0.0',
    project_id: DEMO_PROJECT_ID,
    title: 'Public [3+2] release',
    description: 'Published review set used by the cloud UI gates.',
    created_at: '2026-11-30T00:00:00Z',
  }
  const basePaper = readFixture<Paper>('contracts/v2/fixtures/p05.paper.json')
  const baseReactions = readFixture<ReactionFile>('contracts/v2/fixtures/p05.reactions.json')

  const paperA = structuredClone(basePaper)
  const paperB = structuredClone(basePaper)
  paperB.paper_id = PAPER_B
  paperB.title = 'Public [3+2] release 鈥?second paper'
  paperB.doi = null

  const reactionsA = structuredClone(baseReactions.reactions) as Reaction[]
  const reactionsB = clonePaperReactions(baseReactions, PAPER_B)

  const store: StubStore = {
    project,
    papers: [paperA, paperB],
    reactions: { [PAPER_A]: reactionsA, [PAPER_B]: reactionsB },
    claims: {},
    events: [],
    seq: { [PAPER_A]: 0, [PAPER_B]: 0 },
    acks: {},
    chemistry: 'up',
    collaboration: true,
    pagesAvailable: true,
    log: [],
    claimAttempts: 0,
    lastLiveEvent: null,
  }
  store.seq[PAPER_A] = baseReactions.seq
  store.seq[PAPER_B] = baseReactions.seq
  return store
}

/** Restore a store to the pristine seeded state (one fresh fixture load per test). */
export function resetStubStore(store: StubStore): void {
  const fresh = createStubStore()
  store.project = fresh.project
  store.papers = fresh.papers
  store.reactions = fresh.reactions
  store.claims = {}
  store.events = []
  store.seq = fresh.seq
  store.acks = {}
  store.chemistry = 'up'
  store.collaboration = true
  store.pagesAvailable = true
  store.log = []
  store.claimAttempts = 0
  store.lastLiveEvent = null
}

/** Counts for one paper, mirroring the local service's projection shape. */
export function countsOf(store: StubStore, paperId: string): Counts {
  const reactions = store.reactions[paperId] ?? []
  const count = (status: Reaction['status']) => reactions.filter((r) => r.status === status).length
  return {
    papers: store.papers.filter((paper) => paper.paper_id === paperId).length,
    reactions: reactions.length,
    pending: count('pending'),
    verified: count('verified'),
    flagged: count('flagged'),
    rejected: count('rejected'),
  }
}

export function projectCounts(store: StubStore): Counts {
  const papers = store.papers.length
  const all = store.papers.flatMap((paper) => store.reactions[paper.paper_id] ?? [])
  const count = (status: Reaction['status']) => all.filter((reaction) => reaction.status === status).length
  return {
    papers,
    reactions: all.length,
    pending: count('pending'),
    verified: count('verified'),
    flagged: count('flagged'),
    rejected: count('rejected'),
  }
}

/** All claims, keyed by paper id, with the public display names resolved. */
export function currentClaims(store: StubStore): Record<string, { claim: StubClaim; display_name: string }> {
  const result: Record<string, { claim: StubClaim; display_name: string }> = {}
  for (const [paperId, claim] of Object.entries(store.claims)) {
    if (Date.parse(claim.expires_at) <= Date.now()) continue
    result[paperId] = { claim, display_name: ACTORS[claim.actor_id] ?? claim.actor_id }
  }
  return result
}

/** A claim object as the frozen model expects it. */
export function claimModel(paperId: string, claim: StubClaim): Claim {
  return {
    project_id: DEMO_PROJECT_ID,
    paper_id: paperId,
    claim_id: claim.claim_id,
    actor_id: claim.actor_id,
    expires_at: claim.expires_at,
  }
}
