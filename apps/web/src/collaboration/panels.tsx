/**
 * Collaboration UI for the public deployment (W3-B deliverables 2-7).
 *
 * Everything here is *additive*: the four-level workbench, the deck card, the
 * evidence panel, Ketcher and OCSR are reused unchanged from W1-B/W2-B/W2-D. This
 * layer only renders state the local backend answers synchronously:
 *
 *   - L1 project progress / pending, L2 lease roster, L4 "you hold / other holds"
 *     with a live TTL countdown (423 is a read-only state, never a modal);
 *   - a 409 comparison of the kept local draft against the server image, where the
 *     reviewer explicitly keeps, discards or re-applies — nothing auto-overwrites;
 *   - the paper patch summary (events / publication / export time) + download for
 *     the local `apply-patch` hand-off;
 *   - a chemistry-proxy outage banner whose retry replays the failed operation and
 *     never touches the unsubmitted editor draft.
 */
import { useCallback, useState } from 'react'

import type { Operation, ReviewCommand } from '../../../../contracts/v2/model'
import type { CloudAdapter } from '../adapters/cloud/CloudAdapter'
import { describePatch, type PatchDownload } from '../adapters/cloud/patch'
import { describeProgress, type PaperLeaseView } from '../adapters/cloud/collab'
import { clearDraft, defaultDraftStorage, loadDraft, type DeckDraft, type DraftIntent } from '../deck/draft'
import { newClientOpId } from '../deck/commands'
import { t, useLang } from '../i18n'
import { describeLeaseView, type CollaborationModel } from './useCollaboration'

/** Draft intent -> wire operation, mirroring the deck's own mapping. */
export function operationFromDraft(intent: DraftIntent): Operation {
  switch (intent.kind) {
    case 'verify':
      return { kind: 'verify', checks: intent.checks }
    case 'flag':
      return { kind: 'flag', tag: intent.tag, note: intent.note }
    case 'reject':
      return { kind: 'reject', tag: intent.tag, note: intent.note }
    case 'undo':
      return { kind: 'undo', target_event_id: intent.target_event_id }
  }
}

function levelLabel(model: CollaborationModel): string {
  switch (model.route.kind) {
    case 'projects':
      return t('L1 · project')
    case 'papers':
      return t('L2 · papers')
    case 'reactions':
      return t('L3 · entries')
    case 'deck':
      return t('L4 · review')
  }
}

/**
 * Live-channel status as one phrase per state. Whole phrases are the keys so a
 * bare `open`/`closed` can never collide with another area's dictionary.
 */
const LIVE_STATUS_PHRASES = {
  idle: 'live: idle',
  connecting: 'live: connecting',
  open: 'live: open',
  reconnecting: 'live: reconnecting',
  resyncing: 'live: resyncing',
  closed: 'live: closed',
} as const

function PaperLeaseLine({ paper, actorId }: { paper: PaperLeaseView; actorId: string | null }) {
  const mine = paper.state === 'held_by_me'
    || (paper.holder !== null && actorId !== null && paper.holder.actor_id === actorId)
  const state = paper.state === 'free' ? 'free' : mine ? 'held_by_me' : 'held_by_other'
  return (
    <li className="cx-cloud-paper" data-testid={`collab-paper-${paper.paper_id}`} data-lease-state={state}>
      <span className="cx-mono">{paper.paper_id}</span>
      <span>{paper.holder?.display_name ?? (paper.state === 'free' ? t('free') : t('unknown'))}</span>
      <span className="cx-muted">{t('{n} pending', { n: paper.pending })}</span>
      <span className="cx-muted">{t('{verified}/{total} verified', { verified: paper.verified, total: paper.total })}</span>
    </li>
  )
}

export function CollaborationBar({
  model, onDownloadPatch,
}: {
  model: CollaborationModel
  onDownloadPatch: (download: PatchDownload) => void
}) {
  useLang() // re-render on language change
  const actorId = model.session?.actor.actor_id ?? null
  const currentPaper = model.paperId && model.snapshot
    ? model.snapshot.papers.find((paper) => paper.paper_id === model.paperId) ?? null
    : null
  const leaseStatus = model.lease.status

  return (
    <section className="cx-cloud-bar" data-testid="collaboration-bar" data-level={model.route.kind}>
      <div className="cx-cloud-bar-line">
        <strong data-testid="collab-level">{levelLabel(model)}</strong>
        {model.route.kind === 'projects' && model.projects[0] ? (
          <span data-testid="collab-progress">
            {model.projects[0].project_id} ·{' '}
            {describeProgress({ ...model.projects[0].counts, project_id: model.projects[0].project_id, title: model.projects[0].title, reviewers: 0 })}
          </span>
        ) : null}
        {model.projectId !== '' && model.snapshotStatus === 'ready' && model.snapshot ? (
          <span data-testid="collab-progress">{describeProgress(model.snapshot.project)}</span>
        ) : null}
        {model.snapshotStatus === 'unavailable' ? (
          <span className="cx-warn" data-testid="collab-progress-unavailable">
            {t('collaboration aggregate unavailable — plain counts only')}
          </span>
        ) : null}
        {model.snapshotStatus === 'error' ? (
          <span className="cx-warn" data-testid="collab-progress-error">
            {t('collaboration aggregate failed: {error}', { error: model.snapshotError })}
            <button type="button" className="cx-btn" data-testid="collab-refresh" onClick={model.refreshSnapshot}>
              {t('Retry')}
            </button>
          </span>
        ) : null}
        <span className="cx-cloud-spacer" />
        <span className="cx-muted" data-testid="collab-live" data-live-status={model.live.status}>
          {t(LIVE_STATUS_PHRASES[model.live.status])}
          {model.live.attempt > 0 ? t(' (attempt {n})', { n: model.live.attempt }) : ''}
          {t(' · after_seq {n}', { n: model.live.after_seq })}
        </span>
      </div>

      {(model.route.kind === 'papers' || model.route.kind === 'reactions' || model.route.kind === 'deck')
        && model.snapshot ? (
          <ul className="cx-cloud-papers" data-testid="collab-leases" aria-label={t('Paper leases')}>
            {model.snapshot.papers.map((paper) => (
              <PaperLeaseLine key={paper.paper_id} paper={paper} actorId={actorId} />
            ))}
          </ul>
        ) : null}

      {model.route.kind === 'deck' ? (
        <div className="cx-cloud-lease" data-testid="collab-lease" data-lease-status={leaseStatus}>
          {leaseStatus === 'held' ? (
            <>
              <span className="cx-ok" data-testid="collab-lease-label">{t('you hold this paper')}</span>
              <span className="cx-mono" data-testid="collab-ttl">{t('TTL {n}s', { n: model.lease.ttl_seconds })}</span>
            </>
          ) : null}
          {leaseStatus === 'other' ? (
            <>
              <span className="cx-warn" data-testid="collab-lease-label">
                {t('other reviewer holds this paper — read-only（{name}）', {
                  name: currentPaper?.holder?.display_name ?? t('another reviewer'),
                })}
              </span>
              <span className="cx-muted">{t('browsing and evidence stay available; decisions are disabled')}</span>
            </>
          ) : null}
          {leaseStatus === 'lost' ? (
            <>
              <span className="cx-error" data-testid="collab-lease-label">
                {t('lease lost — submissions stopped, re-claim the paper')}
              </span>
              <span className="cx-muted">{model.lease.error}</span>
            </>
          ) : null}
          {leaseStatus === 'idle' ? (
            <span className="cx-muted" data-testid="collab-lease-label">
              {t('no lease yet · {lease}', { lease: describeLeaseView(currentPaper) })}
            </span>
          ) : null}
        </div>
      ) : null}

      {model.notice ? (
        <p className="cx-cloud-notice" role="status" data-testid="collab-notice">
          {model.notice}
          <button type="button" className="cx-btn" data-testid="collab-reload-card" onClick={model.reloadCard}>
            {t('Reload this card')}
          </button>
          <button type="button" className="cx-btn" data-testid="collab-dismiss-notice" onClick={model.clearNotice}>
            {t('Dismiss')}
          </button>
        </p>
      ) : null}

      {model.paperId && model.reactionId === null ? (
        <PatchRow model={model} onDownloadPatch={onDownloadPatch} />
      ) : null}
    </section>
  )
}

export function PatchRow({
  model, onDownloadPatch,
}: {
  model: CollaborationModel
  onDownloadPatch: (download: PatchDownload) => void
}) {
  useLang() // re-render on language change
  const [download, setDownload] = useState<PatchDownload | null>(null)
  const [error, setError] = useState<string | null>(null)
  const run = useCallback(() => {
    setError(null)
    model.requirePatch().then(
      (download) => {
        onDownloadPatch(download)
        setDownload(download)
      },
      (cause: unknown) => setError(cause instanceof Error ? cause.message : String(cause)),
    )
  }, [model, onDownloadPatch])

  return (
    <div className="cx-cloud-patch" data-testid="patch-panel">
      <button type="button" className="cx-btn" data-testid="patch-download" onClick={run}>
        {t('Paper patch…')}
      </button>
      {download ? (
        <span data-testid="patch-summary" data-events={download.summary.events}>
          {describePatch(download.summary)}
        </span>
      ) : null}
      {download ? (
        <button
          type="button" className="cx-btn" data-testid="patch-save"
          onClick={() => void download.download()}
        >
          {t('Save for local apply-patch')}
        </button>
      ) : null}
      {error ? <span className="cx-error" data-testid="patch-error">{error}</span> : null}
    </div>
  )
}

/**
 * Explicit 409 comparison: the deck kept its draft, and *the reviewer* decides.
 *
 * "Re-apply on the server version" mints a new `client_op_id` on purpose: it is a
 * new command against a new base version, not a replay of the rejected one.
 */
export function ConflictCompare({
  model, cloud, onResolved, storage,
}: {
  model: CollaborationModel
  cloud: CloudAdapter
  onResolved: () => void
  storage?: Storage | null
}) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  useLang() // re-render on language change
  const conflict = model.conflict
  const reactionId = conflict?.ref.reaction_id ?? ''
  const draftStorage = storage ?? defaultDraftStorage()
  const draft: DeckDraft | null = conflict ? loadDraft(draftStorage, reactionId) : null
  const serverVersion = conflict?.server_version ?? model.conflictServer?.version ?? null

  const keep = useCallback(() => {
    model.dismissConflict()
    onResolved()
  }, [model, onResolved])

  const discard = useCallback(() => {
    if (reactionId !== '') clearDraft(draftStorage, reactionId)
    model.reloadCard()
    onResolved()
  }, [model, onResolved, reactionId, draftStorage])

  const retry = useCallback(() => {
    if (!conflict || !draft || serverVersion === null) return
    setBusy(true)
    setError(null)
    const claim = cloud.lease().claim
    if (!claim) {
      setBusy(false)
      setError(t('No review lease — re-claim the paper, then compare again.'))
      return
    }
    const command: ReviewCommand = {
      project_id: conflict.ref.project_id,
      paper_id: conflict.ref.paper_id,
      reaction_id: conflict.ref.reaction_id,
      client_op_id: newClientOpId(),
      claim_id: claim.claim_id,
      expected_version: serverVersion,
      operation: operationFromDraft(draft.intent),
    }
    cloud.submit(command).then(
      () => {
        clearDraft(draftStorage, reactionId)
        setBusy(false)
        model.reloadCard()
        onResolved()
      },
      (cause: unknown) => {
        setBusy(false)
        setError(cause instanceof Error ? cause.message : String(cause))
      },
    )
  }, [cloud, conflict, draft, draftStorage, model, onResolved, reactionId, serverVersion])

  if (!conflict) return null

  return (
    <section
      className="cx-cloud-conflict" role="dialog" aria-modal="false"
      aria-label={t('Version conflict')} data-testid="conflict-panel"
      data-server-version={serverVersion ?? ''}
    >
      <header className="cx-cloud-conflict-head">
        <strong>{t('Version conflict · your draft was kept')}</strong>
        <span className="cx-muted">{t('nothing was overwritten')}</span>
      </header>
      <div className="cx-cloud-conflict-grid">
        <div data-testid="conflict-local">
          <h4>{t('Local version (unsubmitted draft)')}</h4>
          <ul>
            <li>{t('operation: {operation}', { operation: conflict.command.operation })}</li>
            <li>{t('expected_version: {version}', { version: conflict.command.expected_version })}</li>
            <li>client_op_id: <span className="cx-mono">{conflict.command.client_op_id}</span></li>
            <li>created_at: {draft?.created_at ?? conflict.occurred_at}</li>
          </ul>
        </div>
        <div data-testid="conflict-server">
          <h4>{t('Server version')}</h4>
          <ul>
            <li>{t('version: {version}', { version: serverVersion ?? '?' })}</li>
            <li>{t('status: {status}', { status: model.conflictServer?.status ?? t('loading…') })}</li>
            <li>
              {t('last_decision: {decision}', {
                decision: model.conflictServer?.last_decision
                  ? `${model.conflictServer.last_decision.actor_id} / ${model.conflictServer.last_decision.tag ?? 'n/a'}`
                  : t('none'),
              })}
            </li>
          </ul>
        </div>
      </div>
      <footer className="cx-cloud-conflict-actions">
        <button type="button" className="cx-btn" data-testid="conflict-keep" onClick={keep}>
          {t('Keep my draft (retry later)')}
        </button>
        <button type="button" className="cx-btn" data-testid="conflict-discard" onClick={discard}>
          {t('Discard local draft · reload server image')}
        </button>
        <button
          type="button" className="cx-btn cx-btn-primary" data-testid="conflict-retry"
          disabled={busy || draft === null || serverVersion === null}
          onClick={retry}
        >
          {t('Re-apply on v{version}', { version: serverVersion ?? '?' })}
        </button>
        {error ? <span className="cx-error" data-testid="conflict-error">{error}</span> : null}
      </footer>
    </section>
  )
}

export function ChemistryRetryBanner({ model, cloud }: { model: CollaborationModel; cloud: CloudAdapter }) {
  useLang() // re-render on language change
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  if (model.chemistry.status !== 'down') return null
  return (
    <div className="cx-cloud-outage" role="status" data-testid="chemistry-outage">
      <span>
        {t('chemistry service unavailable ({operation}) — your unsubmitted edit draft is kept.', {
          operation: model.chemistry.operation,
        })}
      </span>
      <button
        type="button" className="cx-btn" data-testid="chemistry-retry-button"
        disabled={busy || !model.chemistry.retryable}
        onClick={() => {
          setBusy(true)
          setError(null)
          cloud.retryChemistry().then(
            () => setBusy(false),
            (cause: unknown) => {
              setBusy(false)
              setError(cause instanceof Error ? cause.message : String(cause))
            },
          )
        }}
      >
        {t('Retry this operation')}
      </button>
      {error ? <span className="cx-error" data-testid="chemistry-retry-error">{error}</span> : null}
    </div>
  )
}
