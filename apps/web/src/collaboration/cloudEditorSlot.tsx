/**
 * Ketcher plugged into the **public** deck, reusing W2-B's editor unchanged.
 *
 * The editor dialog (`StructureEditorDialog`) never writes: it asks its host for
 * `submitEdit`. Locally the deck's `dispatchCommand` owns that write channel; the
 * cloud deck does not have a structure-edit `DeckIntent` yet (Wave-2 exit item), so
 * this module supplies the channel with the *same* semantics the deck uses:
 *
 *   - the lease is the one `useClaim` already took through the same `CloudAdapter`;
 *   - `expected_version` is the version the dialog opened on;
 *   - one drawing retry reuses one `client_op_id` (stored per card/participant and
 *     cleared only on ACK), so a transport failure cannot double-post a structure.
 *
 * A rejected submit throws: `StructureEditorDialog` keeps the unsaved molfile and
 * offers Save again, which is exactly the "chemistry proxy down, draft kept, retry
 * the current operation" requirement (deliverable 7).
 */
import type { ReviewCommand } from '../../../../contracts/v2/model'
import type { CloudAdapter } from '../adapters/cloud/CloudAdapter'
import { ChemexApiError } from '../adapters/local/errors'
import type { EditorSlot, EditorSlotContext } from '../deck/editorSlot'
import { createStructureEditorSlot } from '../editor/editorSlot'
import type { StructureEditorSlotController } from '../editor/editorSlot'
import type { SubmitStructureEdit } from '../editor/types'
import { t } from '../i18n'

function randomOpId(): string {
  const cryptoImpl = globalThis.crypto
  if (cryptoImpl && typeof cryptoImpl.randomUUID === 'function') return cryptoImpl.randomUUID()
  return `op_${Date.now().toString(36)}_${Math.random().toString(36).slice(2, 10)}`
}

/** One `client_op_id` per (card, participant, base version) until it is ACKed. */
const pendingStructureOps = new Map<string, string>()

export interface CloudEditorOptions {
  /** Called after a structure edit is acknowledged, so the host can reload the card. */
  onCommitted?: () => void
}

export interface CloudEditorController extends StructureEditorSlotController {
  /** Cancel any kept structure-edit retry (e.g. the reviewer left the paper). */
  reset: () => void
}

export function createCloudEditorSlot(
  cloud: CloudAdapter,
  options: CloudEditorOptions = {},
): CloudEditorController {
  // The editor slot is a render function, so the current card context is captured
  // here for the `submitEdit` callback (which the dialog calls without it).
  const opened: { context: EditorSlotContext | null } = { context: null }

  const submitEdit: SubmitStructureEdit = async (submission) => {
    const context = opened.context
    if (!context) {
      throw new ChemexApiError('invalid_payload', t('The structure editor lost its card context; reopen it from the card.'))
    }
    const lease = cloud.lease()
    if (lease.status !== 'held' || !lease.claim) {
      throw new ChemexApiError('claim_required', t('No review lease on this paper — re-claim it before saving a structure.'))
    }
    const key = `${context.reactionId}|${submission.edit.participant_id}|${submission.expectedVersion}`
    const clientOpId = pendingStructureOps.get(key) ?? randomOpId()
    pendingStructureOps.set(key, clientOpId)
    const command: ReviewCommand = {
      project_id: context.projectId,
      paper_id: context.paperId,
      reaction_id: context.reactionId,
      client_op_id: clientOpId,
      claim_id: lease.claim.claim_id,
      expected_version: submission.expectedVersion,
      operation: { kind: 'edit', changes: [submission.edit], note: null },
    }
    await cloud.submit(command)
    pendingStructureOps.delete(key)
    options.onCommitted?.()
  }

  const controller = createStructureEditorSlot({
    adapter: cloud,
    submitEdit,
    draftStorage: typeof window === 'undefined' ? null : window.sessionStorage,
  })

  const editorSlot: EditorSlot = (context) => {
    opened.context = context
    const node = controller.editorSlot
    return typeof node === 'function' ? node(context) : node
  }

  return {
    ...controller,
    editorSlot,
    reset: () => pendingStructureOps.clear(),
  }
}
