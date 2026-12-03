/**
 * L4 — the audit deck.
 *
 * One card per entry: header (entry, status, abnormality count), white reaction
 * scheme, fields + evidence, and a decision bar that never disappears. All input
 * paths (keyboard, bar buttons, Motion swipe) call `dispatchCommand`, and
 * `dispatchCommand` is the only function that talks to the adapter.
 *
 * Write protocol (§3.3 rules 1-3):
 *  - one user action -> one `ReviewCommand` -> one `client_op_id`;
 *  - a retry reuses the same `client_op_id` so the service can dedupe;
 *  - nothing advances before the ACK; a failure keeps the draft and shows why;
 *  - a late ACK only updates the reaction it belongs to (we navigate on ACK, and
 *    every state write is keyed by this card's reaction id).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { DataAdapter, ReactionQuery } from '../../../../contracts/v2/api'
import type {
  Checks, DecisionTag, Edit, Operation, Reaction, ReviewCommand,
} from '../../../../contracts/v2/model'
import { describeApiFailure, isChemexApiError } from '../adapters/local/errors'
import { t, useLang } from '../i18n'
import { EvidencePanel } from '../evidence/EvidencePanel'
import { ReviewChecksPanel } from '../evidence/ReviewChecksPanel'
import { ConditionsEditor } from '../evidence/ConditionsEditor'
import { FieldsPanel } from '../evidence/FieldsPanel'
import { StatusChip, abnormalCount } from '../shell/StatusChip'
import { useAsyncData } from '../shell/useAsyncData'
import { DeckFigure } from './DeckFigure'
import { DecisionBar } from './DecisionBar'
import { FlagMenu, type FlagMenuChoice } from './FlagMenu'
import { SwipeCard } from './SwipeCard'
import { newClientOpId, validateVerifyChecks, type DeckIntent, type Overlay } from './commands'
import {
  clearDraft, defaultDraftStorage, loadDraft, saveDraft, type DeckDraft, type DraftIntent,
} from './draft'
import type { EditorSlot, EditorSlotContext } from './editorSlot'
import { useClaim } from './useClaim'
import { useDeckCommands } from './useDeckCommands'
import './deck.css'

export interface AuditDeckProps {
  adapter: DataAdapter
  projectId: string
  paperId: string
  reactionId: string
  editorSlot?: EditorSlot
  /** Route change out of the deck. Defaults to mutating `location.hash`. */
  onExit?: (targetPath: string) => void
  claimHeartbeatMs?: number
  /** Injectable storage for the refresh-safe draft (`sessionStorage` by default). */
  draftStorage?: Storage | null
  /** Actor id recorded in the verify reason; defaults to the local reviewer. */
  actorId?: string
}

type WriteIntent = Extract<DeckIntent, { kind: 'verify' | 'flag' | 'reject' | 'undo' | 'edit' }>
type EditDraftIntent = { kind: 'edit'; changes: [Edit, ...Edit[]]; note: string | null }
type PendingIntent = DraftIntent | EditDraftIntent
type WorkingDraft = Omit<DeckDraft, 'intent'> & { intent: PendingIntent }

const SIBLING_QUERY: ReactionQuery = {
  cursor: null, limit: 200, status: null, abnormal_only: false, scope_label: null,
}

function entryPath(projectId: string, paperId: string, reactionId: string): string {
  return `/p/${encodeURIComponent(projectId)}/paper/${encodeURIComponent(paperId)}/r/${encodeURIComponent(reactionId)}`
}

function toDraftIntent(intent: WriteIntent, checks: Checks): PendingIntent | null {
  switch (intent.kind) {
    case 'verify':
      return { kind: 'verify', checks }
    case 'flag':
      return { kind: 'flag', tag: intent.tag, note: null }
    case 'reject':
      return { kind: 'reject', tag: intent.tag, note: intent.note }
    case 'edit':
      return { kind: 'edit', changes: intent.changes, note: intent.note }
    case 'undo':
      return null // filled in by the caller, which knows the target event id
  }
}

function toOperation(intent: PendingIntent): Operation {
  switch (intent.kind) {
    case 'verify':
      return { kind: 'verify', checks: intent.checks }
    case 'flag':
      return { kind: 'flag', tag: intent.tag, note: intent.note }
    case 'reject':
      return { kind: 'reject', tag: intent.tag, note: intent.note }
    case 'edit':
      return { kind: 'edit', changes: intent.changes, note: intent.note }
    case 'undo':
      return { kind: 'undo', target_event_id: intent.target_event_id }
  }
}

function sameDraftIntent(left: PendingIntent, right: PendingIntent): boolean {
  return JSON.stringify(left) === JSON.stringify(right)
}

export function AuditDeck({
  adapter, projectId, paperId, reactionId, editorSlot, onExit,
  claimHeartbeatMs, draftStorage,
}: AuditDeckProps) {
  useLang() // re-render on language change
  const ref = useMemo(() => ({ project_id: projectId, paper_id: paperId }), [projectId, paperId])
  const detail = useAsyncData(`deck:${reactionId}`, () =>
    adapter.getReaction({ ...ref, reaction_id: reactionId }))
  const paperState = useAsyncData(`deck-paper:${paperId}`, () => adapter.getPaper(ref))
  const siblings = useAsyncData(`deck-siblings:${paperId}`, () => adapter.listReactions(ref, SIBLING_QUERY))
  const claim = useClaim(adapter, ref, claimHeartbeatMs === undefined ? {} : { heartbeatMs: claimHeartbeatMs })
  const storage = useMemo(() => (
    draftStorage === undefined ? defaultDraftStorage() : draftStorage
  ), [draftStorage])

  const [optimistic, setOptimistic] = useState<Reaction | null>(null)
  const [overlay, setOverlay] = useState<Overlay>('none')
  const [zoomed, setZoomed] = useState(false)
  const [pending, setPending] = useState<{ intent: PendingIntent; clientOpId: string } | null>(null)
  const [draft, setDraft] = useState<DeckDraft | null>(() => loadDraft(storage, reactionId))
  const [error, setError] = useState<string | null>(null)
  const [notice, setNotice] = useState<string | null>(null)
  const [lastEventId, setLastEventId] = useState<string | null>(null)
  const [focusEvidenceIds, setFocusEvidenceIds] = useState<string[]>([])
  const [focusedParticipantId, setFocusedParticipantId] = useState<string | null>(null)
  const [reviewChecks, setReviewChecks] = useState<Checks | null>(null)
  const [mobilePanel, setMobilePanel] = useState<'fields' | 'evidence'>('fields')

  const reaction = optimistic ?? detail.data?.reaction ?? null
  const reactionRef = useRef<Reaction | null>(reaction)
  reactionRef.current = reaction
  useEffect(() => {
    if (reaction) setReviewChecks(reaction.checks)
  }, [reaction?.reaction_id, reaction?.version])
  const claimRef = useRef(claim.claim)
  claimRef.current = claim.claim
  const pendingRef = useRef(false)
  const exitRef = useRef(onExit)
  exitRef.current = onExit

  useEffect(() => {
    // A later card load (J/K) replaces the previous post-image.
    setOptimistic(null)
    setError(null)
    setNotice(null)
    setFocusEvidenceIds([])
    setDraft(loadDraft(storage, reactionId))
  }, [reactionId, storage])

  const leaveTo = useCallback((path: string) => {
    if (exitRef.current) exitRef.current(path)
    else if (typeof window !== 'undefined') window.location.hash = `#${path}`
  }, [])

  const entries = siblings.data?.items ?? []
  const advance = useCallback((direction: -1 | 1): void => {
    const list = entries
    const index = list.findIndex((entry) => entry.reaction_id === reactionId)
    const target = index === -1 ? undefined : list[direction > 0 ? index + 1 : index - 1]
    if (target) {
      leaveTo(entryPath(projectId, paperId, target.reaction_id))
      return
    }
    setNotice(direction > 0 ? t('Last entry in this paper.') : t('First entry in this paper.'))
  }, [entries, reactionId, projectId, paperId, leaveTo])

  const submitIntent = useCallback(async (intent: WriteIntent, retryDraft: DeckDraft | null = null): Promise<void> => {
    // One user action = one command: a second decision while an ACK is in flight
    // is ignored rather than queued, so the operator cannot double-submit.
    if (pendingRef.current) {
      if (intent.kind === 'edit') throw new Error(t('Another edit is awaiting ACK; retry after it finishes.'))
      return
    }
    const current = reactionRef.current
    const heldClaim = claimRef.current
    if (!current) {
      if (intent.kind === 'edit') throw new Error(t('The card is not loaded; reopen the editor.'))
      return
    }
    if (!heldClaim) {
      setError(t('No review lease — re-claim the paper before submitting.'))
      if (intent.kind === 'edit') throw new Error(t('No review lease — re-claim the paper before submitting.'))
      return
    }

    if (intent.kind === 'verify') {
      const invalid = validateVerifyChecks(
        reviewChecks ?? current.checks,
        new Set(current.evidence.map((item) => item.evidence_id)),
      )
      if (invalid) {
        setError(invalid)
        return
      }
    }

    const targetEventId = intent.kind === 'undo' ? lastEventId : null
    if (intent.kind === 'undo' && !targetEventId) {
      setError(t('Nothing to undo in this session.'))
      return
    }
    const built: PendingIntent | null = intent.kind === 'undo' && targetEventId
      ? { kind: 'undo', target_event_id: targetEventId }
      : toDraftIntent(intent, reviewChecks ?? current.checks)
    if (!built) return

    const reusable = retryDraft && sameDraftIntent(retryDraft.intent, built) ? retryDraft : null
    const record: WorkingDraft = {
      reaction_id: reactionId,
      client_op_id: reusable?.client_op_id ?? newClientOpId(),
      expected_version: reusable?.expected_version ?? current.version,
      intent: built,
      created_at: new Date().toISOString(),
      last_error: null,
    }
    // Persist before the request leaves: an offline submit must not lose the draft.
    if (record.intent.kind !== 'edit') {
      saveDraft(storage, record as DeckDraft)
      setDraft(record as DeckDraft)
    }
    setPending({ intent: built, clientOpId: record.client_op_id })
    pendingRef.current = true
    setError(null)

    const command: ReviewCommand = {
      project_id: projectId,
      paper_id: paperId,
      reaction_id: reactionId,
      client_op_id: record.client_op_id,
      claim_id: heldClaim.claim_id,
      expected_version: record.expected_version,
      operation: toOperation(built),
    }

    try {
      const ack = await adapter.submit(command)
      clearDraft(storage, reactionId)
      setDraft(null)
      setPending(null)
      pendingRef.current = false
      setOptimistic(ack.event.after)
      setError(null)
      if (built.kind === 'undo') {
        setLastEventId(null)
        setNotice(t('Undo committed — the previous decision is compensated.'))
        return
      }
      setLastEventId(ack.event.event_id)
      setNotice(t('{kind} committed at v{version}.', { kind: built.kind, version: ack.event.next_version }))
      if (built.kind === 'edit') {
        setOverlay('none')
        setReviewChecks(ack.event.after.checks)
        return
      }
      advance(1)
    } catch (caught) {
      const message = describeApiFailure(caught)
      const kept: WorkingDraft = { ...record, last_error: message }
      if (kept.intent.kind !== 'edit') {
        saveDraft(storage, kept as DeckDraft)
        setDraft(kept as DeckDraft)
      }
      setPending(null)
      pendingRef.current = false
      setError(message)
      if (isChemexApiError(caught) && (caught.code === 'claim_expired' || caught.code === 'claim_required')) {
        claim.reclaim()
      }
      if (built.kind === 'edit') throw caught
    }
  }, [adapter, advance, claim, lastEventId, paperId, projectId, reactionId, reviewChecks, storage])

  const dispatchCommand = useCallback((intent: DeckIntent): void => {
    switch (intent.kind) {
      case 'close-overlay':
        setOverlay('none')
        return
      case 'open-flag-menu':
        setOverlay('flag-menu')
        return
      case 'open-editor':
        setOverlay('editor')
        return
      case 'browse':
        advance(intent.direction)
        return
      case 'skip':
        // Browsing is not a decision: nothing is written, no draft is kept.
        advance(1)
        return
      case 'verify':
      case 'edit':
      case 'flag':
      case 'reject':
      case 'undo':
        void submitIntent(intent)
        return
    }
  }, [advance, submitIntent])

  const effectiveOverlay: Overlay = overlay !== 'none' ? overlay : zoomed ? 'zoom' : 'none'
  const { onSwipe, lastGesture } = useDeckCommands({
    enabled: Boolean(reaction) && detail.status === 'ready',
    overlay: effectiveOverlay,
    onIntent: dispatchCommand,
  })

  const chooseFlag = useCallback((choice: FlagMenuChoice): void => {
    setOverlay('none')
    void submitIntent(choice.kind === 'flag'
      ? { kind: 'flag', tag: choice.tag }
      : { kind: 'reject', tag: choice.tag, note: choice.note })
  }, [submitIntent])

  const openEditor = useCallback((participantId: string | null): void => {
    setFocusedParticipantId(participantId)
    setOverlay('editor')
  }, [])

  if (detail.status === 'error') {
    return (
      <section className="deck" data-testid="audit-deck">
        <div className="cx-error" role="alert" data-testid="deck-load-error">
          <p>{t('Could not open entry {id}: {error}', { id: reactionId, error: detail.error })}</p>
          <button type="button" className="cx-btn" onClick={detail.reload}>{t('Retry')}</button>
        </div>
      </section>
    )
  }
  if (!reaction) {
    return (
      <section className="deck" data-testid="audit-deck">
        <p className="cx-muted" data-testid="deck-loading">{t('Loading entry…')}</p>
      </section>
    )
  }

  const editorContext: EditorSlotContext = {
    projectId,
    paperId,
    reactionId,
    participantId: focusedParticipantId,
    reaction,
    submitEdit: (changes, note = null) => submitIntent({ kind: 'edit', changes, note }),
    close: () => setOverlay('none'),
  }
  const editorNode = typeof editorSlot === 'function' ? editorSlot(editorContext) : editorSlot

  return (
    <section className="deck" data-testid="audit-deck" data-overlay={effectiveOverlay} data-reaction-id={reactionId}>
      <header className="deck-head" data-testid="deck-head">
        <div className="deck-head-main">
          <button type="button" className="cx-btn cx-btn-quiet" data-testid="deck-back"
            onClick={() => leaveTo(`/p/${encodeURIComponent(projectId)}/paper/${encodeURIComponent(paperId)}`)}>← {t('Back to entries')}</button>
          <h2 className="deck-entry" data-testid="deck-entry">{t('Entry {label}', { label: reaction.entry_label })}</h2>
          <span className="deck-position">{Math.max(1, entries.findIndex((entry) => entry.reaction_id === reactionId) + 1)} / {entries.length || 1}</span>
          <button type="button" className="cx-btn cx-btn-icon" data-testid="deck-head-prev" aria-label={t('Previous entry (K)')} disabled={pending !== null} onClick={() => advance(-1)}>‹</button>
          <button type="button" className="cx-btn cx-btn-icon" data-testid="deck-head-next" aria-label={t('Next entry (J)')} disabled={pending !== null} onClick={() => advance(1)}>›</button>
        </div>
        <div className="deck-head-meta">
          <StatusChip status={reaction.status} testId="deck-status-head" />
          <span className="deck-abnormal" data-testid="deck-abnormal">{t('{n} abnormalities', { n: abnormalCount(reaction) })}</span>
          <span className="cx-muted" data-testid="deck-version">v{reaction.version}</span>
          <button type="button" className="cx-btn" data-testid="deck-head-edit" aria-label={t('Open the focused molecule editor (E)')}
            disabled={pending !== null || claim.status !== 'held'} onClick={() => openEditor(null)}>{t('Edit molecule (E)')}</button>
          <span className="cx-mono cx-subtle deck-id" data-testid="deck-reaction-id">{reaction.reaction_id}</span>
        </div>
      </header>

      {notice ? <p className="deck-notice" role="status" data-testid="deck-notice">{notice}</p> : null}
      {lastGesture ? <p className="cx-muted" data-testid="deck-last-gesture">{t('gesture: {gesture}', { gesture: lastGesture })}</p> : null}

      <div className="deck-mobile-tabs" role="tablist" aria-label={t('Audit panels')} onKeyDown={(event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
        event.preventDefault()
        const next = event.key === 'Home' ? 'fields' : event.key === 'End' ? 'evidence' : mobilePanel === 'fields' ? 'evidence' : 'fields'
        setMobilePanel(next)
        document.getElementById(`audit-tab-${next}`)?.focus()
      }}>
        <button id="audit-tab-fields" type="button" role="tab" aria-controls="audit-fields-panel" aria-selected={mobilePanel === 'fields'} tabIndex={mobilePanel === 'fields' ? 0 : -1} onClick={() => setMobilePanel('fields')}>{t('Fields & checks')}</button>
        <button id="audit-tab-evidence" type="button" role="tab" aria-controls="audit-evidence-panel" aria-selected={mobilePanel === 'evidence'} tabIndex={mobilePanel === 'evidence' ? 0 : -1} onClick={() => setMobilePanel('evidence')}>{t('Evidence & abnormalities')}</button>
      </div>
      <SwipeCard onSwipe={onSwipe} disabled={pending !== null}>
        <div className={`deck-split deck-mobile-${mobilePanel}`} data-testid="deck-split">
          <div id="audit-fields-panel" className="deck-column deck-fields-column" role="tabpanel" aria-labelledby="audit-tab-fields">
            <DeckFigure adapter={adapter} reaction={reaction} paper={paperState.data}
              onZoomChange={(next) => setZoomed(next)} poseDisabled={pending !== null || claim.status !== 'held'}
              onPose={(participantId, depiction) => void submitIntent({ kind: 'edit', changes: [{ kind: 'pose', participant_id: participantId, value: depiction }], note: null })} />
            <FieldsPanel reaction={reaction} onFocusEvidence={(ids) => { setFocusEvidenceIds(ids); setMobilePanel('evidence') }}
              onEditStructure={openEditor} onEditConditions={() => setOverlay('conditions')} />
            <section className="deck-panel desktop-checks">
              <ReviewChecksPanel reaction={reaction} checks={reviewChecks ?? reaction.checks} onChange={setReviewChecks}
                onSave={(checks) => void submitIntent({ kind: 'edit', changes: [{ kind: 'checks', value: checks }], note: null })}
                disabled={pending !== null || claim.status !== 'held'} />
            </section>
          </div>
          <EvidencePanel reaction={reaction} focusEvidenceIds={focusEvidenceIds} />
        </div>
      </SwipeCard>

      <DecisionBar
        status={reaction.status}
        version={reaction.version}
        entryLabel={reaction.entry_label}
        pending={pending !== null}
        canUndo={lastEventId !== null}
        draft={draft}
        error={error}
        claimLost={claim.status === 'lost'}
        claimReady={claim.status === 'held'}
        onIntent={dispatchCommand}
        onRetryDraft={() => {
          const kept = draft
          if (!kept) return
          const restored = kept.intent
          if (restored.kind === 'verify') void submitIntent({ kind: 'verify' }, kept)
          else if (restored.kind === 'flag') void submitIntent({ kind: 'flag', tag: restored.tag as DecisionTag }, kept)
          else if (restored.kind === 'reject') void submitIntent({ kind: 'reject', tag: restored.tag, note: restored.note }, kept)
          else void submitIntent({ kind: 'undo' }, kept)
        }}
        onDiscardDraft={() => {
          clearDraft(storage, reactionId)
          setDraft(null)
          setError(null)
        }}
        onReclaim={claim.reclaim}
        onSaveRevision={() => void submitIntent({ kind: 'edit', changes: [{ kind: 'checks', value: reviewChecks ?? reaction.checks }], note: null })}
      />

      {overlay === 'conditions' ? (
        <div className="deck-overlay" data-testid="conditions-overlay" role="presentation">
          <div className="deck-dialog" role="dialog" aria-modal="true" aria-label={t('Conditions editor')}>
            <ConditionsEditor
              value={reaction.conditions} pending={pending !== null}
              onCancel={() => setOverlay('none')}
              onSave={(value) => submitIntent({ kind: 'edit', changes: [{ kind: 'conditions', value }], note: null })}
            />
          </div>
        </div>
      ) : null}

      {overlay === 'flag-menu' ? (
        <FlagMenu
          entryLabel={reaction.entry_label}
          onChoose={chooseFlag}
          onClose={() => setOverlay('none')}
        />
      ) : null}

      {overlay === 'editor' && editorNode ? (
        <div className="deck-overlay" data-testid="editor-overlay" role="presentation">
          <div
            className="deck-dialog" role="dialog" aria-modal="true"
            aria-label={t('Focused molecule editor')} data-testid="editor-slot"
          >
            <header className="deck-dialog-head">
              <h3 className="deck-h3">{t('Focused molecule')}</h3>
              <span className="cx-muted">{t('Use the editor’s Close button so unsaved changes are checked.')}</span>
            </header>
            {editorNode}
          </div>
        </div>
      ) : null}
    </section>
  )
}
