/**
 * Client-side clipboard text classification (W2-C deliverable 3).
 *
 * Browser clipboards only hand the web app *text* (`text/plain`), and ChemDraw's
 * private formats (CDX / MDLCT) are not reachable from a normal paste event. So
 * the text channel supports CDXML, V2000/V3000 Molfile and SMILES, in that fixed
 * priority — the same priority as the Python classifier
 * (`chemex_local.clipboard.formats`), which stays the authority: the server
 * re-classifies and parses with RDKit/Indigo before anything is persisted.
 *
 * The result carries the evidence (`xml_cdxml_element`, `counts_line_v2000`, …) so
 * a miss is explainable in the UI instead of "paste did nothing".
 */
import type { ClipboardFormat } from '../../../../contracts/v2/model'
import { t } from '../i18n'

/** Formats that can travel over the standard text clipboard channel. */
export type ClipboardTextFormat = 'cdxml' | 'molfile' | 'smiles'

export type TextClassificationEvidence =
  | 'xml_cdxml_element'
  | 'counts_line_v2000'
  | 'counts_line_v3000_with_m_v30'
  | 'smiles_heuristic'
  | 'xml_not_cdxml'
  | 'empty'
  | 'unrecognised'

export interface TextClassification {
  /** The detected format, or `null` when the text is not a structure. */
  format: ClipboardFormat | null
  evidence: TextClassificationEvidence
  /** Short human-readable reason, suitable for a toast. */
  reason: string
}

const BOM = '\uFEFF'
const CDXML_ELEMENT = /<(?:[A-Za-z0-9_.-]+:)?CDXML[\s/>]/
const COUNTS_LINE = /^\s*\d+\s+\d+\b.*\bV(2000|3000)\s*$/
const V3000_CTAB = /^M\s+V30\b/
/**
 * Conservative SMILES shape: the atom/bond/ring vocabulary only. This admits
 * invalid SMILES (e.g. unmatched parentheses) on purpose — the server's RDKit
 * parse is the authority, and rejecting valid exotic SMILES in the browser would
 * be worse than a server-side `invalid_payload`.
 */
const SMILES_SHAPE = /^[A-Za-z0-9@+\-[\]()=#$%.:/\\*]+$/
const SMILES_HAS_ELEMENT = /[A-Z][a-z]?|\[[A-Za-z]/

export function classifyClipboardText(text: string): TextClassification {
  const stripped = text.replace(BOM, '').trim()
  if (stripped === '') {
    return { format: null, evidence: 'empty', reason: t('clipboard text is empty') }
  }

  // 1. CDXML first: a ChemDraw XML document may embed a Molfile-looking text
  //    object, exactly like the Python classifier.
  const cdxml = classifyCdxml(stripped)
  if (cdxml) return cdxml

  // 2. Molfile: the counts line must sit at header depth (blank padding allowed,
  //    prose before it disqualifies the text), and V3000 needs its CTAB block.
  const molfile = classifyMolfile(stripped)
  if (molfile) return molfile

  // 3. SMILES: first non-empty line, conservative shape check.
  const smiles = classifySmiles(stripped)
  if (smiles) return smiles

  return {
    format: null,
    evidence: 'unrecognised',
    reason: t('text is not CDXML, a V2000/V3000 Molfile or a SMILES string'),
  }
}

function classifyCdxml(text: string): TextClassification | null {
  if (!text.startsWith('<')) return null
  if (CDXML_ELEMENT.test(text)) {
    return { format: 'cdxml', evidence: 'xml_cdxml_element', reason: t('CDXML document element found') }
  }
  if (/^<[A-Za-z?!]/.test(text)) {
    return {
      format: null,
      evidence: 'xml_not_cdxml',
      reason: t('XML document, but its root is not CDXML'),
    }
  }
  return null
}

function classifyMolfile(text: string): TextClassification | null {
  const lines = text.split(/\r?\n/)
  for (let offset = 0; offset <= 3; offset += 1) {
    // Only blank clipboard padding may precede the header.
    let padded = true
    for (let index = 0; index < offset; index += 1) {
      if ((lines[index] ?? '').trim() !== '') {
        padded = false
        break
      }
    }
    if (!padded) continue
    const counts = lines[offset + 3]
    if (counts === undefined) break
    const match = COUNTS_LINE.exec(counts)
    if (!match) continue
    if (match[1] === '2000') {
      return { format: 'molfile', evidence: 'counts_line_v2000', reason: t('V2000 counts line') }
    }
    const body = lines.slice(offset).join('\n')
    if (body.split(/\r?\n/).some((line) => V3000_CTAB.test(line))) {
      return {
        format: 'molfile',
        evidence: 'counts_line_v3000_with_m_v30',
        reason: t('V3000 counts line with a M  V30 CTAB block'),
      }
    }
    // A V3000 counts line without its CTAB is broken, not a Molfile.
  }
  return null
}

function classifySmiles(text: string): TextClassification | null {
  const candidate = firstNonEmptyLine(text)
  if (!candidate || !SMILES_SHAPE.test(candidate) || !SMILES_HAS_ELEMENT.test(candidate)) return null
  return {
    format: 'smiles',
    evidence: 'smiles_heuristic',
    reason: t('SMILES-shaped text (server re-parses with RDKit)'),
  }
}

export function firstNonEmptyLine(text: string): string {
  for (const line of text.split(/\r?\n/)) {
    const candidate = line.trim()
    if (candidate !== '') return candidate
  }
  return ''
}
