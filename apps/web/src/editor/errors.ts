/**
 * Reviewer-facing errors for the structure editor.
 *
 * The dialog never shows a raw stack trace or an HTTP status: a reviewer needs
 * to know *what to do next* ("the structure service is not available in this
 * build; paste a molfile instead"), and the report has to be able to state which
 * path failed. Codes are stable so tests can assert on behaviour, not prose.
 */
export type EditorErrorCode =
  | 'not_v3000'
  | 'empty_structure'
  | 'parse_failed'
  | 'render_failed'
  | 'submit_failed'
  | 'ketcher_failed'
  | 'unsupported'
  | 'evidence_required'

export class EditorError extends Error {
  readonly code: EditorErrorCode

  constructor(code: EditorErrorCode, message: string, options?: { cause?: unknown }) {
    super(message, options)
    this.name = 'EditorError'
    this.code = code
  }
}

/** True for the "service endpoint is missing" case, which is not a user error. */
export function isUnsupportedEndpoint(error: unknown): boolean {
  if (error instanceof EditorError) return error.code === 'unsupported'
  const message = error instanceof Error ? error.message : String(error)
  return /not implemented|not_configured|unsupported|404/i.test(message)
}

/** Maps any thrown value to one sentence a reviewer can act on. */
export function describeEditorError(error: unknown, fallback: string): string {
  if (error instanceof EditorError) return error.message
  if (error instanceof Error && error.message.trim() !== '') return error.message
  return fallback
}
