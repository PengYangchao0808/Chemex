/**
 * Paste-a-structure hook for the editor (W2-C deliverable 3).
 *
 * Standard web clipboard only: read `ClipboardEvent.clipboardData` `text/plain`,
 * classify it (CDXML → Molfile → SMILES), and hand the recognised text to the
 * service's `parseStructure` (`POST /api/v2/chem/parse`). A paste the classifier
 * does not recognise is **not** intercepted, so normal text editing keeps working
 * and the reviewer never loses content to a rejected structure paste.
 *
 * Nothing here reads private ChemDraw clipboard formats: an ordinary Ctrl+C in
 * ChemDraw yields text (CDXML/Molfile/SMILES); the private CDX/MDLCT formats are
 * reachable only through the explicit native bridge buttons.
 */
import { useCallback, useState } from 'react'

import type {
  ClipboardPayload,
  StructureCandidate,
} from '../../../../contracts/v2/model'
import { t, useLang } from '../i18n'
import { classifyClipboardText, type TextClassification } from './classify'

export type PasteErrorCode = 'empty_clipboard' | 'parse_failed'

export interface PasteStructureError {
  code: PasteErrorCode
  message: string
  classification?: TextClassification
}

export interface PasteStructureOptions {
  /** The adapter call (`LocalAdapter.parseStructure`). */
  parse: (payload: ClipboardPayload) => Promise<StructureCandidate>
  /** Called with the parsed candidate; the editor decides how to load it. */
  onCandidate: (candidate: StructureCandidate, classification: TextClassification) => void
  /** Structured failure for the UI (toast); never a thrown DOM exception. */
  onError?: (error: PasteStructureError) => void
  /** Called when the paste was not structure text (the event is not consumed). */
  onUnrecognised?: (classification: TextClassification) => void
}

export interface PasteStructureApi {
  /** Attach to a container/element `onPaste`. Returns `true` when consumed. */
  onPaste: (event: ClipboardEvent) => Promise<boolean>
  /** True while a recognised paste is being parsed. */
  busy: boolean
  /** Last structured failure, or `null`. */
  lastError: PasteStructureError | null
}

/** Read the plain-text payload of a paste event. */
export function readClipboardEventText(event: ClipboardEvent): string {
  const data = event.clipboardData
  if (!data) return ''
  const text = data.getData('text/plain')
  return typeof text === 'string' ? text : ''
}

/** Build the contract payload for `parseStructure`. */
export function buildClipboardPayload(format: 'cdxml' | 'molfile' | 'smiles', text: string): ClipboardPayload {
  return { format, content: new Blob([text], { type: 'text/plain' }) }
}

export function usePasteStructure(options: PasteStructureOptions): PasteStructureApi {
  const [busy, setBusy] = useState(false)
  const [lastError, setLastError] = useState<PasteStructureError | null>(null)
  const { parse, onCandidate, onError, onUnrecognised } = options
  useLang() // re-render on language change

  const onPaste = useCallback(
    async (event: ClipboardEvent): Promise<boolean> => {
      const text = readClipboardEventText(event)
      if (text.trim() === '') {
        const empty: PasteStructureError = { code: 'empty_clipboard', message: t('paste event carries no text/plain data') }
        setLastError(empty)
        onError?.(empty)
        return false
      }

      const classification = classifyClipboardText(text)
      // `cdx` cannot arrive as text; treat it like any unrecognised paste.
      if (classification.format === null || classification.format === 'cdx') {
        onUnrecognised?.(classification)
        return false
      }

      // We are consuming the paste from here on.
      event.preventDefault()
      setBusy(true)
      setLastError(null)
      try {
        const candidate = await parse(buildClipboardPayload(classification.format, text))
        onCandidate(candidate, classification)
        return true
      } catch (error) {
        const failure: PasteStructureError = {
          code: 'parse_failed',
          message: error instanceof Error ? error.message : String(error),
          classification,
        }
        setLastError(failure)
        onError?.(failure)
        return true
      } finally {
        setBusy(false)
      }
    },
    [parse, onCandidate, onError, onUnrecognised],
  )

  return { onPaste, busy, lastError }
}
