/**
 * The seam W2-B plugs Ketcher into.
 *
 * W1-B owns *when* the focused-molecule editor opens (the `E` key, the field
 * button) and *which* participant is focused. W2-B owns what is inside it, so the
 * deck takes an `editorSlot` node or render function and never imports Ketcher.
 */
import type { Edit, Reaction } from '../../../../contracts/v2/model'

export type SubmitDeckEdit = (changes: [Edit, ...Edit[]], note?: string | null) => Promise<void>

export interface EditorSlotContext {
  projectId: string
  paperId: string
  reactionId: string
  participantId: string | null
  reaction: Reaction | null
  /** The deck's only mutation channel: claim + expected_version + ACK. */
  submitEdit: SubmitDeckEdit
  close: () => void
}

export type EditorSlot = React.ReactNode | ((context: EditorSlotContext) => React.ReactNode)
