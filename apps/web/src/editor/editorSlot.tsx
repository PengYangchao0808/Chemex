/**
 * The W1-B ↔ W2-B seam, filled in.
 *
 * W1-B owns *when* the editor opens (`E`, the field button) and hands over an
 * `EditorSlotContext`; this module turns that into the real dialog. It also
 * exposes `loadCandidate`, the one entry point every structure producer uses
 * (pasted text, the Windows native bridge from W2-C, OCSR from W2-D), so none of
 * them needs to know how the dialog is mounted.
 *
 * Wiring the app (main.tsx) is outside this task's write scope: see the
 * integration request in `docs/chemex-v2/status/W2-B.md`.
 */
import { useEffect, useState, useSyncExternalStore } from 'react'
import type { DataAdapter } from '../../../../contracts/v2/api'
import type { ClipboardPayload, Participant, Reaction, StructureCandidate } from '../../../../contracts/v2/model'
import { usePasteStructure } from '../clipboard/usePasteStructure'
import type { EditorSlot, EditorSlotContext } from '../deck/editorSlot'
import { t, useLang } from '../i18n'
import { OcsrCandidatePanel, type OcsrFailure } from '../ocsr/OcsrCandidatePanel'
import './editor.css'
import {
  createCandidateStore, type CandidateStore, type CandidateTarget, type LoadedCandidate,
} from './loadCandidate'
import { StructureEditorDialog } from './StructureEditorDialog'
import type { CandidateSource, KetcherLoader, SubmitStructureEdit } from './types'

export interface StructureEditorSlotOptions {
  /** Only the two endpoints the dialog needs: `/chem/parse` and `/chem/render`. */
  adapter: Pick<DataAdapter, 'parseStructure' | 'render'> & Partial<Pick<DataAdapter, 'recognize'>>
  /** Legacy host override. Prefer the deck context's single write channel. */
  submitEdit?: SubmitStructureEdit
  loadKetcher?: KetcherLoader
  staticResourcesUrl?: string
  draftStorage?: Storage | null
}

export interface StructureEditorSlotController {
  /** Pass as `editorSlot` to `ChemexWorkbench` / `AuditDeck`. */
  editorSlot: EditorSlot
  /** Unified entry point for paste, native clipboard (W2-C) and OCSR (W2-D). */
  loadCandidate: (
    candidate: StructureCandidate,
    options?: { source?: CandidateSource; target?: CandidateTarget | null },
  ) => LoadedCandidate
  /** Escape hatch: the pending candidate, for host UI (badges, tests). */
  candidates: CandidateStore
}

const ALL_ROLES = ['reactants', 'reagents', 'products'] as const

/** Finds the focused participant across the three role buckets. */
export function findParticipant(reaction: Reaction | null, participantId: string | null): Participant | null {
  if (!reaction || participantId === null) return null
  for (const role of ALL_ROLES) {
    const found = reaction[role].find((candidate) => candidate.participant_id === participantId)
    if (found) return found
  }
  return null
}

function matchesTarget(candidate: LoadedCandidate, target: CandidateTarget): boolean {
  if (candidate.target === null) return true
  return candidate.target.projectId === target.projectId
    && candidate.target.paperId === target.paperId
    && candidate.target.reactionId === target.reactionId
    && candidate.target.participantId === target.participantId
}

export function createStructureEditorSlot(
  options: StructureEditorSlotOptions,
): StructureEditorSlotController {
  const candidates = createCandidateStore()
  const { adapter, submitEdit: hostSubmitEdit } = options

  function StructureEditorHost({ context }: { context: EditorSlotContext }) {
    useLang() // re-render on language change
    const participant = findParticipant(context.reaction, context.participantId)
    const target: CandidateTarget = {
      projectId: context.projectId,
      paperId: context.paperId,
      reactionId: context.reactionId,
      participantId: context.participantId,
    }
    const pending = useSyncExternalStore(candidates.subscribe, candidates.peek, candidates.peek)
    const owned = pending && matchesTarget(pending, target) ? pending : null
    const [handedOver, setHandedOver] = useState<LoadedCandidate | null>(() => owned)
    const [ocrCandidate, setOcrCandidate] = useState<StructureCandidate | null>(null)
    const [ocrPending, setOcrPending] = useState(false)
    const [ocrFailure, setOcrFailure] = useState<OcsrFailure | null>(null)
    // Never hand a detached method to the hook/children: both real adapters read
    // `this` (LocalAdapter's context, CloudAdapter's chemistry gate), so an
    // unbound `adapter.parseStructure` throws on the first real paste.
    const parseStructure = (input: ClipboardPayload) => adapter.parseStructure(input)
    const paste = usePasteStructure({
      parse: parseStructure,
      onCandidate: (parsed) => {
        const loaded = candidates.loadCandidate(parsed, 'paste', target)
        candidates.take(target)
        setHandedOver(loaded)
      },
      onError: (failure) => setOcrFailure({ code: failure.code, message: failure.message }),
    })

    useEffect(() => {
      if (!owned) return
      const taken = candidates.take(target)
      if (taken) setHandedOver(taken)
    }, [owned, target.projectId, target.paperId, target.reactionId, target.participantId])

    if (!context.reaction) {
      return <p className="editor-muted">{t('No entry loaded — close the editor and pick a card.')}</p>
    }

    const crops = context.reaction.source_crops
    return (
      <div
        className="editor-host" data-testid="editor-host" data-candidate-source={handedOver?.source ?? ''}
        onPaste={(event) => { void paste.onPaste(event as unknown as ClipboardEvent) }}
      >
        {paste.busy ? <p role="status" data-testid="editor-paste-busy">{t('Parsing pasted structure…')}</p> : null}
        {paste.lastError ? <p role="alert" data-testid="editor-paste-error">{paste.lastError.message}</p> : null}
        {adapter.recognize && crops.length > 0 ? (
          <section className="editor-ocsr" data-testid="editor-ocsr">
            <label htmlFor="editor-ocsr-crop">{t('Recognize a source crop')}</label>
            <select id="editor-ocsr-crop" data-testid="editor-ocsr-crop">
              {crops.map((crop) => <option value={crop.crop_id} key={crop.crop_id}>{crop.crop_id}</option>)}
            </select>
            <button
              type="button" className="cx-btn" data-testid="editor-ocsr-run" disabled={ocrPending}
              onClick={() => {
                const select = document.getElementById('editor-ocsr-crop') as HTMLSelectElement | null
                const crop = crops.find((item) => item.crop_id === select?.value) ?? crops[0]
                if (!crop || !adapter.recognize) return
                setOcrPending(true)
                setOcrFailure(null)
                void adapter.recognize({
                  kind: 'crop', paper: { project_id: target.projectId, paper_id: target.paperId },
                  crop_id: crop.crop_id, bbox_in_crop: crop.bbox,
                }).then(setOcrCandidate).catch((cause: unknown) => {
                  const error = cause as { code?: string; message?: string }
                  setOcrFailure({ code: error.code ?? 'provider_unavailable', message: error.message ?? String(cause) })
                }).finally(() => setOcrPending(false))
              }}
            >{t('Recognize')}</button>
            <OcsrCandidatePanel
              candidate={ocrCandidate} pending={ocrPending} failure={ocrFailure}
              loadCandidate={(block) => {
                if (!ocrCandidate) return
                candidates.loadCandidate({ ...ocrCandidate, structure: { ...ocrCandidate.structure, molblock_v3000: block } }, 'ocsr', target)
                const taken = candidates.take(target)
                if (taken) setHandedOver(taken)
                setOcrCandidate(null)
              }}
            />
          </section>
        ) : null}
        {/* No key on the dialog: a handed-over candidate is loaded into the live
            canvas through `initialCandidate`, so one open keeps one Indigo root. */}
        <StructureEditorDialog
          reaction={context.reaction}
          participant={participant}
          onClose={context.close}
          parse={parseStructure}
          submitEdit={async (submission) => {
            if (hostSubmitEdit) return hostSubmitEdit(submission)
            return context.submitEdit([submission.edit], null)
          }}
          renderStructure={(structure) => adapter.render({
            project_id: target.projectId,
            paper_id: target.paperId,
            structure,
            alignment: null,
            width: 420,
            height: 300,
          }).then((result) => result.svg)}
          loadKetcher={options.loadKetcher}
          staticResourcesUrl={options.staticResourcesUrl}
          initialCandidate={handedOver}
          draftStorage={options.draftStorage}
        />
      </div>
    )
  }

  const editorSlot: EditorSlot = (context: EditorSlotContext) => (
    <StructureEditorHost context={context} />
  )

  return {
    editorSlot,
    candidates,
    loadCandidate(candidate, loadOptions) {
      return candidates.loadCandidate(candidate, loadOptions?.source ?? 'paste', loadOptions?.target ?? null)
    },
  }
}
