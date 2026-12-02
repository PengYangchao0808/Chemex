/**
 * Clipboard text channel for the web workbench (W2-C).
 *
 * Everything here uses the standard browser clipboard APIs
 * (`ClipboardEvent.clipboardData`, `navigator.clipboard.writeText`). The private
 * ChemDraw formats (CDX/MDLCT) are handled exclusively by the explicit Windows
 * native bridge on the local service, not by the browser.
 */
export {
  classifyClipboardText,
  firstNonEmptyLine,
  type ClipboardTextFormat,
  type TextClassification,
  type TextClassificationEvidence,
} from './classify'
export {
  buildCopyText,
  ClipboardTextError,
  copyStructureAsText,
  type ClipboardTextErrorCode,
  type CopyStructureOptions,
  type CopyStructureResult,
  type TextCopyTarget,
} from './copyStructureAsText'
export {
  buildClipboardPayload,
  readClipboardEventText,
  usePasteStructure,
  type PasteErrorCode,
  type PasteStructureApi,
  type PasteStructureError,
  type PasteStructureOptions,
} from './usePasteStructure'
