/**
 * Collaboration snapshot: who is reviewing what, and how far the project got.
 *
 * §3.3 fixes the wire for catalogue pages, claims and live events, but it does
 * not name an endpoint that answers "which paper is leased by whom, and how many
 * entries are waiting". W3-A's taskbook says the catalogue "reads published
 * metadata plus the DO's aggregate state", so the aggregate is expected to exist;
 * this module pins **one** concrete shape for it and degrades honestly when the
 * backend does not serve it yet:
 *
 *   GET /api/v2/projects/{project_id}/collaboration  ->  { ok, value: CollabSnapshot }
 *
 * A response that is missing, malformed or `unsupported` yields `null`, and the
 * UI falls back to the plain `DataAdapter` counts instead of inventing claim
 * holders. That fallback is visible in `W3-B.md` as the open W3-A alignment item.
 */
import type { Counts, Id, ISOTime } from '../../../../../contracts/v2/model'
import { t } from '../../i18n'
import { ChemexApiError } from '../local/errors'
import { request, type HttpContext } from '../local/http'

export interface ClaimHolder {
  actor_id: Id
  display_name: string
}

/** Who is reviewing one paper right now, and how much is left. */
export interface PaperLeaseView {
  paper_id: Id
  title: string
  /** `held_by_me` needs the caller's actor id (from `GET /session`). */
  state: 'free' | 'held_by_me' | 'held_by_other' | 'unknown'
  holder: ClaimHolder | null
  expires_at: ISOTime | null
  /** Entries still waiting for a first decision. */
  pending: number
  verified: number
  total: number
}

export interface ProjectProgress extends Counts {
  project_id: Id
  title: string
  /** Distinct reviewers who committed an event in this project. */
  reviewers: number
}

export interface CollabSnapshot {
  project: ProjectProgress
  papers: PaperLeaseView[]
  /** Paper-level sequence the snapshot was rendered at (resume cursor). */
  seq: number
  generated_at: ISOTime
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null
}

function num(value: unknown, fallback = 0): number {
  return typeof value === 'number' && Number.isFinite(value) ? value : fallback
}

function str(value: unknown, fallback = ''): string {
  return typeof value === 'string' ? value : fallback
}

function parseHolder(value: unknown): ClaimHolder | null {
  if (!isRecord(value)) return null
  const actorId = str(value['actor_id'])
  if (actorId === '') return null
  return { actor_id: actorId, display_name: str(value['display_name'], actorId) }
}

function parseLease(value: unknown): PaperLeaseView | null {
  if (!isRecord(value)) return null
  const paperId = str(value['paper_id'])
  if (paperId === '') return null
  const state = value['state']
  const allowed: PaperLeaseView['state'][] = ['free', 'held_by_me', 'held_by_other', 'unknown']
  return {
    paper_id: paperId,
    title: str(value['title'], paperId),
    state: allowed.includes(state as PaperLeaseView['state'])
      ? (state as PaperLeaseView['state'])
      : 'unknown',
    holder: parseHolder(value['holder']),
    expires_at: typeof value['expires_at'] === 'string' ? value['expires_at'] as string : null,
    pending: num(value['pending']),
    verified: num(value['verified']),
    total: num(value['total']),
  }
}

function parseCounts(value: Record<string, unknown>): Counts {
  return {
    papers: num(value['papers']),
    reactions: num(value['reactions']),
    pending: num(value['pending']),
    verified: num(value['verified']),
    flagged: num(value['flagged']),
    rejected: num(value['rejected']),
  }
}

/** Validate one `CollabSnapshot` payload; `null` means "backend does not serve it". */
export function parseCollabSnapshot(value: unknown): CollabSnapshot | null {
  if (!isRecord(value)) return null
  const project = value['project']
  if (!isRecord(project)) return null
  const papers = Array.isArray(value['papers']) ? value['papers'] : null
  if (!papers) return null
  const projectId = str(project['project_id'])
  if (projectId === '') return null
  return {
    project: {
      ...parseCounts(project),
      project_id: projectId,
      title: str(project['title'], projectId),
      reviewers: num(project['reviewers']),
    },
    papers: papers.map(parseLease).filter((lease): lease is PaperLeaseView => lease !== null),
    seq: num(value['seq']),
    generated_at: str(value['generated_at'], new Date(0).toISOString()),
  }
}

/**
 * Fetch the snapshot, or `null` when the deployment does not implement it yet.
 *
 * `not_found`/`unsupported`/`invalid_payload` are *absence of the extension*, not
 * a review failure: they must never block the catalogues.
 */
export async function fetchCollabSnapshot(
  context: HttpContext,
  projectId: Id,
): Promise<CollabSnapshot | null> {
  try {
    const raw = await request<unknown>(context, {
      path: `/projects/${encodeURIComponent(projectId)}/collaboration`,
    })
    return parseCollabSnapshot(raw)
  } catch (error) {
    if (error instanceof ChemexApiError
      && (error.code === 'not_found' || error.code === 'unsupported' || error.code === 'invalid_payload')) {
      return null
    }
    throw error
  }
}

/** Project-level progress without per-paper leases (used by L1). */
export function projectProgress(snapshot: CollabSnapshot): ProjectProgress {
  return snapshot.project
}

/** Papers another reviewer is holding, most urgent first. */
export function heldByOthers(snapshot: CollabSnapshot): PaperLeaseView[] {
  return snapshot.papers
    .filter((paper) => paper.state === 'held_by_other')
    .sort((left, right) => (left.expires_at ?? '').localeCompare(right.expires_at ?? ''))
}

/** `12 entries pending · 3 verified · 2 reviewers`. */
export function describeProgress(progress: ProjectProgress): string {
  const parts = [t('{n} pending', { n: progress.pending }), t('{n} verified', { n: progress.verified })]
  if (progress.flagged > 0) parts.push(t('{n} flagged', { n: progress.flagged }))
  if (progress.rejected > 0) parts.push(t('{n} rejected', { n: progress.rejected }))
  parts.push(progress.reviewers === 1
    ? t('{n} reviewer', { n: progress.reviewers })
    : t('{n} reviewers', { n: progress.reviewers }))
  return parts.join(' · ')
}
