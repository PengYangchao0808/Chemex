/**
 * Collaboration state for the public workbench.
 *
 * One hook owns everything the frozen `DataAdapter` cannot express: the lease
 * countdown, the live-stream status, the 409 the deck is holding a draft for, the
 * chemistry-proxy outage, and the project/paper aggregate (who is reviewing what).
 *
 * Two rules shape the implementation:
 *  - a `resync` or a `seq` gap **re-fetches the paper snapshot but never remounts
 *    the deck**: the current card, the unsubmitted draft and the zoom stay put;
 *    only an explicit "reload card" action bumps `deckEpoch`;
 *  - every failure is state, not a thrown dialog. A 423 becomes `held_by_other`
 *    (read-only browsing), a 409 becomes a comparison the reviewer must decide.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'

import type { Page as DataPage } from '../../../../contracts/v2/api'
import type { Counts, Project, Reaction, Session } from '../../../../contracts/v2/model'
import { useHashRoute, type Route } from '../shell/router'
import { t, useLang } from '../i18n'
import type { PatchDownload } from '../adapters/cloud/patch'
import { heldByOthers, type CollabSnapshot, type PaperLeaseView } from '../adapters/cloud/collab'
import type {
  ChemistryHealth, ConflictState, LeaseState, LiveStatus,
} from '../adapters/cloud/signals'
import type { CloudAdapter } from '../adapters/cloud/CloudAdapter'

export type SnapshotStatus = 'idle' | 'loading' | 'ready' | 'unavailable' | 'error'

export interface CollaborationModel {
  session: Session | null
  route: Route
  projectId: string
  paperId: string | null
  reactionId: string | null
  snapshot: CollabSnapshot | null
  snapshotStatus: SnapshotStatus
  snapshotError: string | null
  /** L1 only: project rows with counts, used when no project id is in the route. */
  projects: (Project & { counts: Counts })[]
  lease: LeaseState
  live: LiveStatus
  chemistry: ChemistryHealth
  conflict: ConflictState | null
  /** Current server image of the reaction the 409 belonged to. */
  conflictServer: Reaction | null
  /** Live events observed since the current card was opened. */
  newEvents: number
  notice: string | null
  /** Bumped only by an explicit user action; used as the workbench React key. */
  deckEpoch: number
  refreshSnapshot: () => void
  reloadCard: () => void
  /** Hide the 409 panel but keep the deck's draft untouched (explicit "keep"). */
  dismissConflict: () => void
  clearNotice: () => void
  requirePatch: () => Promise<PatchDownload>
}

const IDLE_LIVE: LiveStatus = {
  status: 'idle', after_seq: 0, attempt: 0, resyncs: 0, error: null,
}

const IDLE_LEASE: LeaseState = {
  status: 'idle', claim: null, ref: null, expires_at: null, ttl_seconds: 0,
  blocked_until: null, error: null,
}

const HEALTHY: ChemistryHealth = { status: 'ok', operation: null, message: null, at: null, retryable: false }

/** `held_by_me` for this actor, `held_by_other` otherwise; `unknown` without a session. */
export function paperLeaseView(
  snapshot: CollabSnapshot | null, paperId: string, actorId: string | null,
): PaperLeaseView | null {
  if (!snapshot) return null
  const paper = snapshot.papers.find((candidate) => candidate.paper_id === paperId)
  if (!paper) return null
  if (paper.state === 'unknown' && paper.holder && actorId) {
    return { ...paper, state: paper.holder.actor_id === actorId ? 'held_by_me' : 'held_by_other' }
  }
  return paper
}

export function useCollaboration(
  adapter: CloudAdapter,
  options: { tickMs?: number; pollMs?: number } = {},
): CollaborationModel {
  const route = useHashRoute()
  useLang() // re-render on language change
  const projectId = route.kind === 'projects' ? '' : route.projectId
  const paperId = route.kind === 'reactions' || route.kind === 'deck' ? route.paperId : null
  const reactionId = route.kind === 'deck' ? route.reactionId : null

  const [session, setSession] = useState<Session | null>(adapter.cachedSession())
  const [snapshot, setSnapshot] = useState<CollabSnapshot | null>(null)
  const [snapshotStatus, setSnapshotStatus] = useState<SnapshotStatus>('idle')
  const [snapshotError, setSnapshotError] = useState<string | null>(null)
  const [snapshotNonce, setSnapshotNonce] = useState(0)
  const [projects, setProjects] = useState<DataPage<Project & { counts: Counts }>['items']>([])
  const [lease, setLease] = useState<LeaseState>(IDLE_LEASE)
  const [live, setLive] = useState<LiveStatus>(IDLE_LIVE)
  const [chemistry, setChemistry] = useState<ChemistryHealth>(HEALTHY)
  const [conflict, setConflict] = useState<ConflictState | null>(adapter.currentConflict())
  const [conflictServer, setConflictServer] = useState<Reaction | null>(null)
  const [newEvents, setNewEvents] = useState(0)
  const [notice, setNotice] = useState<string | null>(null)
  const [deckEpoch, setDeckEpoch] = useState(0)
  const tickMs = options.tickMs ?? 1000
  const pollMs = options.pollMs ?? 15_000
  const liveRef = useRef<LiveStatus>(IDLE_LIVE)
  liveRef.current = live

  /* --------------------------------- session -------------------------------- */

  useEffect(() => {
    let cancelled = false
    adapter.session().then(
      (value) => {
        if (!cancelled) setSession(value)
      },
      () => undefined,
    )
    return () => {
      cancelled = true
    }
  }, [adapter])

  /* -------------------------------- signals --------------------------------- */

  useEffect(() => adapter.onSignal((signal) => {
    if (signal.kind === 'state') {
      setLease(signal.state.lease)
      setLive(signal.state.live)
      setChemistry(signal.state.chemistry)
      return
    }
    if (signal.kind === 'conflict') {
      setConflict(signal.conflict)
      return
    }
    if (signal.kind === 'resync') {
      // Refetch the paper snapshot, keep the card/draft/zoom (搂3.3 rule 5).
      setSnapshotNonce((value) => value + 1)
      setNotice(t('Live resync: the paper snapshot was refreshed. Your card, draft and zoom are untouched.'))
      return
    }
    if (signal.kind === 'live_event') {
      setNewEvents((value) => value + 1)
      setSnapshotNonce((value) => value + 1)
    }
  }), [adapter])

  /* ------------------------------ snapshot loads ---------------------------- */

  // L1 has no project in the route, so progress comes from the catalogue counts
  // (`GET /projects` already carries them) instead of a per-project aggregate.
  useEffect(() => {
    if (projectId !== '') return undefined
    let cancelled = false
    adapter.listProjects({ cursor: null, limit: 20 }).then(
      (page) => {
        if (!cancelled) setProjects(page.items)
      },
      () => undefined,
    )
    return () => {
      cancelled = true
    }
  }, [adapter, projectId, snapshotNonce])

  useEffect(() => {
    if (projectId === '') {
      setSnapshot(null)
      setSnapshotStatus('idle')
      setSnapshotError(null)
      return
    }
    let cancelled = false
    setSnapshotStatus((previous) => (previous === 'ready' ? previous : 'loading'))
    adapter.collabSnapshot(projectId).then(
      (value) => {
        if (cancelled) return
        if (value === null) {
          setSnapshot(null)
          setSnapshotStatus('unavailable')
          setSnapshotError(t('this deployment does not serve the collaboration aggregate (W3-A alignment pending)'))
          return
        }
        setSnapshot(value)
        setSnapshotStatus('ready')
        setSnapshotError(null)
      },
      (error: unknown) => {
        if (cancelled) return
        setSnapshotStatus('error')
        setSnapshotError(error instanceof Error ? error.message : String(error))
      },
    )
    return () => {
      cancelled = true
    }
  }, [adapter, projectId, snapshotNonce])

  /* --------------------------------- ticking -------------------------------- */

  useEffect(() => {
    const timer = setInterval(() => {
      adapter.tick()
      setLease(adapter.lease())
    }, tickMs)
    return () => clearInterval(timer)
  }, [adapter, tickMs])

  /* ------------------------------ live channel ------------------------------ */

  useEffect(() => {
    if (!paperId) return undefined
    const ref = { project_id: projectId, paper_id: paperId }
    return adapter.subscribe(
      ref,
      liveRef.current.after_seq,
      () => undefined,
      () => {
        setSnapshotNonce((value) => value + 1)
      },
    )
  }, [adapter, projectId, paperId])

  /* ------------------------- conflict server snapshot ----------------------- */

  useEffect(() => {
    if (!conflict) {
      setConflictServer(null)
      return
    }
    let cancelled = false
    adapter.getReaction(conflict.ref).then(
      (detail) => {
        if (!cancelled) setConflictServer(detail.reaction)
      },
      () => undefined,
    )
    return () => {
      cancelled = true
    }
  }, [adapter, conflict])

  /* -------------------------------- actions --------------------------------- */

  // `/live` is per paper, so a lease taken on a *different* paper produces no
  // frame here; a slow poll keeps the L2 roster and project progress honest.
  useEffect(() => {
    if (projectId === '') return undefined
    const timer = setInterval(() => setSnapshotNonce((value) => value + 1), pollMs)
    return () => clearInterval(timer)
  }, [projectId, pollMs])

  const refreshSnapshot = useCallback(() => setSnapshotNonce((value) => value + 1), [])
  const clearNotice = useCallback(() => setNotice(null), [])
  const dismissConflict = useCallback(() => {
    adapter.clearConflict()
    setConflict(null)
  }, [adapter])
  const reloadCard = useCallback(() => {
    adapter.clearConflict()
    setConflict(null)
    setNotice(null)
    setDeckEpoch((value) => value + 1)
  }, [adapter])
  const requirePatch = useCallback(
    () => adapter.downloadPatch({ project_id: projectId, paper_id: paperId ?? '' }),
    [adapter, projectId, paperId],
  )

  return useMemo(() => ({
    session,
    route,
    projectId,
    paperId,
    reactionId,
    snapshot,
    snapshotStatus,
    snapshotError,
    projects,
    lease,
    live,
    chemistry,
    conflict,
    conflictServer,
    newEvents,
    notice,
    deckEpoch,
    refreshSnapshot,
    reloadCard,
    dismissConflict,
    clearNotice,
    requirePatch,
  }), [
    session, route, projectId, paperId, reactionId, snapshot, snapshotStatus, snapshotError, projects,
    lease, live, chemistry, conflict, conflictServer, newEvents, notice, deckEpoch,
    refreshSnapshot, reloadCard, dismissConflict, clearNotice, requirePatch,
  ])
}

/** `3 papers waiting 路 held by Reviewer B until 12:01:30Z`. */
export function describeLeaseView(paper: PaperLeaseView | null): string {
  if (!paper) return t('no lease information')
  if (paper.state === 'held_by_me') {
    return t('you hold this paper until {time}', { time: paper.expires_at ?? '?' })
  }
  if (paper.state === 'held_by_other') {
    return t('{name} holds this paper until {time}', {
      name: paper.holder?.display_name ?? t('another reviewer'),
      time: paper.expires_at ?? '?',
    })
  }
  return t('free to review')
}

/** Papers another reviewer currently holds (L2 roster). */
export function otherHolders(snapshot: CollabSnapshot | null): PaperLeaseView[] {
  return snapshot ? heldByOthers(snapshot) : []
}
