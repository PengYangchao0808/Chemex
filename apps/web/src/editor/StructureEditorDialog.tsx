/**
 * W2-B · `StructureEditorDialog` — the Ketcher editor inside the audit deck.
 *
 * Layout is deliberately side by side: on the left the *server's* depiction of
 * the mol currently stored in the card, on the right the lazy Ketcher canvas, so
 * a reviewer compares "what the database has" with "what I am drawing" instead of
 * trusting the editor to have opened the right molecule.
 *
 * Boundaries this component must not cross:
 * - it never imports Ketcher directly (`loadKetcher` is injected, defaulting to
 *   the dynamic `import('./ketcherCanvas')`), so the heavy chunk stays off the
 *   first screen and jsdom can test the logic with a fake canvas;
 * - it never writes: `submitEdit` is W1-B's channel, and the deck keeps the
 *   claim, the `client_op_id` and the `expected_version`;
 * - it never lets the deck decide while it is open: `pushKeyboardScope` claims
 *   Escape in the capture phase, so half-drawn structures survive a stray key.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import type { ClipboardPayload, Mol, Participant, Reaction, StructureCandidate } from '../../../../contracts/v2/model'
import { t, useLang } from '../i18n'
import {
  clearEditorDraft, defaultEditorDraftStorage, loadEditorDraft, saveEditorDraft, type EditorDraft,
} from './draft'
import { describeEditorError, EditorError } from './errors'
import type { LoadedCandidate } from './loadCandidate'
import { pushKeyboardScope } from './keyboardScope'
import { StructurePreview, type PreviewStatus } from './PreviewPane'
import {
  assertSaveableMolfile, buildStructureEdit, describeStructure, participantSourceBlock, participantSmiles,
} from './structureEdit'
import type {
  KetcherLoader, ParseStructureFn, RenderStructureFn, SubmitStructureEdit,
} from './types'
import { useKetcherMount } from './useKetcherMount'

/** An empty V3000 document, used when a participant has no structure yet. */
export const EMPTY_V3000_MOLBLOCK = [
  'ChemEx structure editor',
  '  ChemEx  2D',
  '',
  '  0  0  0  0  0  0  0  0  0  0999 V3000',
  'M  V30 BEGIN CTAB',
  'M  V30 COUNTS 0 0 0 0 0',
  'M  V30 END CTAB',
  'M  END',
  '',
].join('\n')

export type KetcherLoaderDefault = () => Promise<KetcherLoader>

/** Vite emits the editor as its own async chunk; this thunk is the only bridge. */
const importKetcher: KetcherLoaderDefault = () =>
  import('./ketcherCanvas').then((module) => module.mountKetcher)

export interface StructureEditorDialogProps {
  reaction: Reaction
  participant: Participant | null
  /** Deck's close callback (`EditorSlotContext.close`). */
  onClose: () => void
  /** `adapter.parseStructure` — POST /api/v2/chem/parse, injected. */
  parse: ParseStructureFn
  /** W1-B's single submit channel; rejects keep the draft. */
  submitEdit: SubmitStructureEdit
  /** `adapter.render` wrapper for the left pane (optional: pane shows idle). */
  renderStructure?: RenderStructureFn
  loadKetcher?: KetcherLoader
  staticResourcesUrl?: string
  /** Candidate handed over by loadCandidate() (paste / native bridge / OCSR). */
  initialCandidate?: LoadedCandidate | null
  /** Called when the reviewer keeps a draft, so the host can show a badge. */
  draftStorage?: Storage | null
  actorId?: string
}


export function StructureEditorDialog({
  reaction, participant, onClose, parse, submitEdit, renderStructure,
  loadKetcher, staticResourcesUrl = '/ketcher/', initialCandidate = null,
  draftStorage, actorId = 'local-dev',
}: StructureEditorDialogProps) {
  useLang() // re-render on language change
  const reactionId = reaction.reaction_id
  const participantId = participant?.participant_id ?? null
  // The version the reviewer was looking at when the dialog opened. The deck owns
  // the authoritative expected_version, but the dialog must notice by itself that
  // the card moved underneath it —and keep the draft when that happens.
  const [expectedVersion] = useState(reaction.version)
  const storage = useMemo(
    () => (draftStorage === undefined ? defaultEditorDraftStorage() : draftStorage),
    [draftStorage],
  )

  const baselineBlock = useMemo(() => participantSourceBlock(participant), [participant])
  const baselineSmiles = useMemo(() => participantSmiles(participant), [participant])
  const [draft, setDraft] = useState<EditorDraft | null>(
    () => loadEditorDraft(storage, reactionId, participantId),
  )
  const [startBlock, setStartBlock] = useState<string>(
    () => initialCandidate?.block || loadEditorDraft(storage, reactionId, participantId)?.block || baselineBlock || EMPTY_V3000_MOLBLOCK,
  )
  const [banner, setBanner] = useState<string | null>(() => {
    if (initialCandidate && initialCandidate.block) {
      return t('Loaded a candidate from the {source} flow —review it before saving.', { source: initialCandidate.source })
    }
    const restored = loadEditorDraft(storage, reactionId, participantId)
    return restored ? t('Draft restored from this session. It is not saved until you press “Save structure”') : null
  })

  const [saving, setSaving] = useState(false)
  // Evidence the edited structure cites. Defaults to what the participant already
  // cites; the reviewer can change it, and a reported field cannot be saved with
  // none (the contract rejects it, so the dialog says so before the request).
  const evidenceOptions = reaction.evidence.map((item) => item.evidence_id)
  const [evidenceIds, setEvidenceIds] = useState<string[]>(() => participant?.structure.evidence_ids ?? [])
  const [saveError, setSaveError] = useState<string | null>(null)
  const [savedCandidate, setSavedCandidate] = useState<StructureCandidate | null>(null)
  const [pendingBlock, setPendingBlock] = useState<string | null>(null)
  const [previewStatus, setPreviewStatus] = useState<PreviewStatus>(
    participant?.structure.value ? 'loading' : 'idle',
  )
  const [previewSvg, setPreviewSvg] = useState<string | null>(null)
  const [previewError, setPreviewError] = useState<string | null>(null)
  const [previewAttempt, setPreviewAttempt] = useState(0)

  const hostRef = useRef<HTMLDivElement | null>(null)
  const cleanCanvasBlock = useRef<string | null>(null)
  const [loader, setLoader] = useState<KetcherLoader | null>(() => loadKetcher ?? null)
  const [loaderError, setLoaderError] = useState<string | null>(null)
  const effectiveLoader = loadKetcher ?? loader
  const ketcher = useKetcherMount({
    hostRef, block: startBlock, loadKetcher: effectiveLoader, staticResourcesUrl,
  })

  useEffect(() => {
    if (!initialCandidate) return
    const block = initialCandidate.block || EMPTY_V3000_MOLBLOCK
    setBanner(t('Loaded a candidate from the {source} flow — review it before saving.', { source: initialCandidate.source }))
    if (ketcher.api && ketcher.status === 'ready' && startBlock !== null) {
      // The canvas is already up: load the candidate into it instead of
      // remounting Indigo (and instead of re-keying this dialog, which used to
      // unmount one Ketcher root while React was committing the next one).
      void ketcher.api.setMolecule(block).catch((cause: unknown) => {
        setSaveError(describeEditorError(cause, t('The pasted structure could not be loaded into the editor.')))
      })
      return
    }
    setStartBlock(block)
  }, [initialCandidate?.loadedAt])

  useEffect(() => {
    if (!ketcher.api || ketcher.status !== 'ready') return
    let cancelled = false
    cleanCanvasBlock.current = null
    void ketcher.api.getMolfile('v3000').then((block) => {
      if (cancelled) return
      // Indigo normalises molfiles on load. Capture that normalised clean image
      // instead of comparing its formatting with the server's original bytes.
      cleanCanvasBlock.current = initialCandidate || draft ? (baselineBlock ?? EMPTY_V3000_MOLBLOCK) : block
    }).catch(() => undefined)
    return () => { cancelled = true }
  }, [ketcher.api, ketcher.status, startBlock])

  // Resolve the lazy Ketcher chunk (or the injected fake) once per open.
  const resolveLoader = useCallback((): void => {
    if (effectiveLoader) return
    setLoaderError(null)
    void importKetcher()
      .then((resolved) => setLoader(() => resolved))
      .catch((cause: unknown) => {
        setLoaderError(describeEditorError(cause, t('The structure editor bundle could not be downloaded.')))
      })
  }, [effectiveLoader])

  useEffect(() => {
    resolveLoader()
  }, [resolveLoader])

  // Left pane: the server's depiction of the current mol. Independent of Ketcher
  // so a `/chem/render` failure can never block browsing or editing.
  useEffect(() => {
    const mol: Mol | null = participant?.structure.value ?? null
    if (!mol || !renderStructure) {
      setPreviewStatus('idle')
      return
    }
    let cancelled = false
    setPreviewStatus('loading')
    setPreviewError(null)
    void renderStructure(mol)
      .then((svg) => {
        if (cancelled) return
        setPreviewSvg(svg)
        setPreviewStatus('ready')
      })
      .catch((cause: unknown) => {
        if (cancelled) return
        setPreviewSvg(null)
        setPreviewError(describeEditorError(cause, t('The stored structure could not be rendered.')))
        setPreviewStatus('error')
      })
    return () => {
      cancelled = true
    }
  }, [participant, renderStructure, previewAttempt])

  const currentBlock = useCallback(async (): Promise<string | null> => {
    if (!ketcher.api) return null
    try {
      return await ketcher.api.getMolfile('v3000')
    } catch {
      return null
    }
  }, [ketcher.api])

  const keepDraft = useCallback((block: string): void => {
    const next: EditorDraft = {
      block,
      smiles: savedCandidate?.structure.canonical_smiles ?? baselineSmiles,
      participantId,
      expectedVersion,
      source: 'editor',
      savedAt: new Date().toISOString(),
    }
    saveEditorDraft(storage, reactionId, next)
    setDraft(next)
  }, [baselineSmiles, expectedVersion, participantId, reactionId, savedCandidate, storage])

  const finishClose = useCallback((): void => {
    setPendingBlock(null)
    onClose()
  }, [onClose])

  /** Escape / Close button: ask before throwing a drawing away. */
  const requestClose = useCallback(async (): Promise<void> => {
    const block = await currentBlock()
    const serverBlock = cleanCanvasBlock.current ?? baselineBlock ?? EMPTY_V3000_MOLBLOCK
    if (block === null || block === serverBlock) {
      finishClose()
      return
    }
    setPendingBlock(block)
  }, [baselineBlock, currentBlock, finishClose])

  // Modal keyboard ownership: Escape closes *this* dialog (or cancels the
  // discard prompt), never the deck behind it.
  useEffect(() => pushKeyboardScope({
    onEscape: () => {
      if (pendingBlock !== null) {
        setPendingBlock(null)
        return
      }
      void requestClose()
    },
  }), [pendingBlock, requestClose])

  const save = useCallback(async (): Promise<void> => {
    if (!ketcher.api) {
      setSaveError(t('The editor is still starting —try again in a moment.'))
      return
    }
    if (participantId === null) {
      setSaveError(t('No participant is focused, so there is nothing to attach this structure to.'))
      return
    }
    setSaving(true)
    setSaveError(null)
    let block: string | null = null
    try {
      block = await ketcher.api.getMolfile('v3000')
      assertSaveableMolfile(block)
      const payload: ClipboardPayload = {
        format: 'molfile',
        content: new Blob([block], { type: 'chemical/x-mdl-molfile' }),
      }
      const candidate = await parse(payload)
      setSavedCandidate(candidate)
      // Persist *before* the write: a rejected submit must not lose the drawing.
      keepDraft(block)
      await submitEdit({
        edit: buildStructureEdit({ participantId, candidate, evidenceIds }),
        candidate,
        sourceBlock: block,
        expectedVersion,
      })
      clearEditorDraft(storage, reactionId, participantId)
      setDraft(null)
      finishClose()
    } catch (cause) {
      if (block) keepDraft(block)
      const fallback = cause instanceof EditorError
        ? cause.message
        : t('The structure was not saved ({actor}). Your draft is kept; retry when the service is back.', { actor: actorId })
      setSaveError(describeEditorError(cause, fallback))
    } finally {
      setSaving(false)
    }
  }, [
    actorId, evidenceIds, expectedVersion, finishClose, keepDraft, ketcher.api, parse, participantId,
    reactionId, storage, submitEdit,
  ])

  const stale = reaction.version !== expectedVersion
  const editorReady = ketcher.status === 'ready' && ketcher.api !== null
  const ketcherError = loaderError ?? (ketcher.status === 'error' ? ketcher.error : null)

  return (
    <div className="editor-dialog" data-testid="structure-editor" data-ketcher-status={ketcher.status}>
      <div className="editor-toolbar">
        <span className="editor-muted" data-testid="editor-target">
          {participantId ? t('participant {id}', { id: participantId }) : t('no participant focused')}
        </span>
        <span className="editor-muted" data-testid="editor-version">{t('card v{version}', { version: reaction.version })}</span>
        <span className="editor-muted" data-testid="editor-draft-state">
          {draft ? t('draft kept') : t('no draft')}
        </span>
        <label className="editor-evidence" data-testid="editor-evidence-label">
          {` ${t('cites')} `}
          <select
            multiple
            data-testid="editor-evidence"
            value={evidenceIds}
            onChange={(event) => setEvidenceIds(Array.from(event.target.selectedOptions, (option) => option.value))}
          >
            {evidenceOptions.map((id) => <option value={id} key={id}>{id}</option>)}
          </select>
          {evidenceIds.length === 0 ? <span className="editor-banner editor-banner-warn">{t('no evidence cited — the save will be refused')}</span> : null}
        </label>
      </div>

      {banner ? (
        <p className="editor-banner" role="status" data-testid="editor-banner">{banner}</p>
      ) : null}
      {stale ? (
        <p className="editor-banner editor-banner-warn" role="alert" data-testid="editor-stale">
          {t('This card moved to v{version} while you were drawing. Your draft is kept — reload the server structure to compare, or save again to retry against the new version.', { version: reaction.version })}
        </p>
      ) : null}
      {savedCandidate ? (
        <p className="editor-muted" data-testid="editor-candidate">
          {t('parsed: {structure}', { structure: describeStructure(savedCandidate) })}
        </p>
      ) : null}

      <div className="editor-split">
        <StructurePreview
          status={previewStatus}
          svg={previewSvg}
          smiles={baselineSmiles}
          error={previewError}
          onRetry={() => setPreviewAttempt((value) => value + 1)}
        />
        <section className="editor-pane" data-testid="editor-canvas-pane" aria-label={t('Structure editor')}>
          <header className="editor-pane-head">
            <h4 className="editor-h4">{t('Editing')}</h4>
            <span className="editor-muted" data-testid="editor-ketcher-status">{ketcher.status}</span>
          </header>
          <div className="editor-canvas-body">
            {ketcherError ? (
              <div className="editor-error" role="alert" data-testid="editor-ketcher-error">
                <p>{ketcherError}</p>
                <button
                  type="button" className="cx-btn" data-testid="editor-ketcher-retry"
                  onClick={() => {
                    resolveLoader()
                    ketcher.retry()
                  }}
                >
                  {t('Retry')}
                </button>
              </div>
            ) : null}
            {ketcher.status === 'mounting' ? (
              <p className="editor-muted" data-testid="editor-loading">
                {t('Loading the structure editor (Indigo WASM)…')}
              </p>
            ) : null}
            <div className="editor-canvas-host" ref={hostRef} data-testid="ketcher-host" />
          </div>
        </section>
      </div>

      {saveError ? (
        <p className="editor-error" role="alert" data-testid="editor-save-error">{saveError}</p>
      ) : null}

      <footer className="editor-footer">
        <button
          type="button" className="cx-btn cx-btn-primary" data-testid="editor-save"
          disabled={saving || !editorReady} onClick={() => void save()}
        >
          {saving ? t('Saving…') : t('Save structure')}
        </button>
        <button
          type="button" className="cx-btn" data-testid="editor-close"
          onClick={() => void requestClose()}
        >
          {t('Close (Esc)')}
        </button>
      </footer>

      {pendingBlock !== null ? (
        <div className="editor-confirm" role="dialog" aria-modal="true" data-testid="editor-discard-prompt">
          <p>{t('You have unsaved changes to this structure.')}</p>
          <div className="editor-confirm-actions">
            <button
              type="button" className="cx-btn cx-btn-primary" data-testid="editor-keep-draft"
              onClick={() => {
                keepDraft(pendingBlock)
                finishClose()
              }}
            >
              {t('Keep draft')}
            </button>
            <button
              type="button" className="cx-btn" data-testid="editor-discard"
              onClick={() => {
                clearEditorDraft(storage, reactionId, participantId)
                setDraft(null)
                setStartBlock(baselineBlock ?? EMPTY_V3000_MOLBLOCK)
                finishClose()
              }}
            >
              {t('Discard')}
            </button>
          </div>
        </div>
      ) : null}
    </div>
  )
}
