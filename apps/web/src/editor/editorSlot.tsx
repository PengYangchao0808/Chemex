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
import type { Participant, Reaction, StructureCandidate } from '../../../../contracts/v2/model'
import type { EditorSlot, EditorSlotContext } from '../deck/editorSlot'
import './editor.css'
import {
  createCandidateStore, type CandidateStore, type CandidateTarget, type LoadedCandidate,
} from './loadCandidate'
import { StructureEditorDialog } from './StructureEditorDialog'
import type { CandidateSource, KetcherLoader, SubmitStructureEdit } from './types'

export interface StructureEditorSlotOptions {
  /** Only the two endpoints the dialog needs: `/chem/parse` and `/chem/render`. */
  adapter: Pick<DataAdapter, 'parseStructure' | 'render'>
  /** W1-B's single write channel; the deck owns claim/version/client_op_id. */
  submitEdit: SubmitStructureEdit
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
  const { adapter, submitEdit } = options

  function StructureEditorHost({ context }: { context: EditorSlotContext }) {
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

    useEffect(() => {
      if (!owned) return
      const taken = candidates.take(target)
      if (taken) setHandedOver(taken)
    }, [owned, target.projectId, target.paperId, target.reactionId, target.participantId])

    if (!context.reaction) {
      return <p className="editor-muted">No entry loaded — close the editor and pick a card.</p>
    }

    return (
      <StructureEditorDialog
        reaction={context.reaction}
        participant={participant}
        onClose={context.close}
        parse={adapter.parseStructure}
        submitEdit={submitEdit}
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
