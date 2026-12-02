/**
 * One-click "copy structure as text" (W2-C deliverable 3).
 *
 * The browser path uses the **standard** clipboard channel only
 * (`navigator.clipboard.writeText`). It never relies on a private ChemDraw
 * format, never needs a host injection, and therefore also works in the public
 * deployment where no native bridge exists. The native Windows bridge in
 * `apps/local/chemex_local/clipboard/native.py` is a separate, explicit desktop
 * feature — the two paths share the contract `Mol`, not code.
 */
import type { Mol } from '../../../../contracts/v2/model'
import { t } from '../i18n'

export type TextCopyTarget = 'smiles' | 'molfile'

export type ClipboardTextErrorCode =
  | 'clipboard_unavailable'
  | 'structure_has_no_text'
  | 'write_failed'

export class ClipboardTextError extends Error {
  readonly code: ClipboardTextErrorCode

  constructor(code: ClipboardTextErrorCode, message: string) {
    super(message)
    this.name = 'ClipboardTextError'
    this.code = code
  }
}

export interface CopyStructureResult {
  text: string
  target: TextCopyTarget
  /** UTF-8 byte length of the copied text (useful for a toast/telemetry). */
  bytes: number
}

export interface CopyStructureOptions {
  /**
   * Test seam: inject a clipboard (e.g. `{ writeText: vi.fn() }`). Defaults to
   * `navigator.clipboard` when the environment has one.
   */
  clipboard?: Pick<Clipboard, 'writeText'> | null
}

/** The exact text that `copyStructureAsText` would put on the clipboard. */
export function buildCopyText(mol: Mol, target: TextCopyTarget): string {
  const text = target === 'smiles' ? mol.canonical_smiles : mol.molblock_v3000
  if (typeof text !== 'string' || text.trim() === '') {
    throw new ClipboardTextError(
      'structure_has_no_text',
      target === 'smiles'
        ? t('structure carries no canonical_smiles to copy')
        : t('structure carries no molblock_v3000 to copy'),
    )
  }
  return target === 'smiles' ? text.trim() : text
}

function resolveClipboard(options: CopyStructureOptions): Clipboard | null {
  if (options.clipboard !== undefined) return options.clipboard as Clipboard | null
  if (typeof navigator === 'undefined') return null
  return navigator.clipboard ?? null
}

/**
 * Copy the structure to the clipboard as SMILES or as a V3000 Molblock.
 *
 * Throws `ClipboardTextError` with a stable `code` instead of leaking a DOM
 * exception: `structure_has_no_text` (nothing to copy), `clipboard_unavailable`
 * (permission policy / non-secure context), `write_failed` (the write itself was
 * rejected).
 */
export async function copyStructureAsText(
  mol: Mol,
  target: TextCopyTarget,
  options: CopyStructureOptions = {},
): Promise<CopyStructureResult> {
  const text = buildCopyText(mol, target)
  const clipboard = resolveClipboard(options)
  if (!clipboard || typeof clipboard.writeText !== 'function') {
    throw new ClipboardTextError(
      'clipboard_unavailable',
      t('navigator.clipboard.writeText is unavailable (requires a secure context and clipboard permission)'),
    )
  }
  try {
    await clipboard.writeText(text)
  } catch (error) {
    throw new ClipboardTextError(
      'write_failed',
      t('clipboard write rejected: {reason}', { reason: error instanceof Error ? error.message : String(error) }),
    )
  }
  return { text, target, bytes: new TextEncoder().encode(text).length }
}
