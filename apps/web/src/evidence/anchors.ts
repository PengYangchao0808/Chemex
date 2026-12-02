/**
 * Evidence anchoring helpers: the three frozen anchor kinds.
 *
 * The workbench must never blur "we can show the exact cell" and "we know which
 * row it came from but have no page image" and "we could not resolve the anchor".
 * `anchorState` is that distinction, and the deck renders it verbatim.
 */
import type { Evidence, Field } from '../../../../contracts/v2/model'
import { t } from '../i18n'

export type AnchorState = 'page' | 'seed_row' | 'unresolved'

export function anchorState(evidence: Evidence): AnchorState {
  return evidence.anchor.kind
}

export function anchorLabel(evidence: Evidence): string {
  switch (evidence.anchor.kind) {
    case 'page':
      return t('page {page}', { page: evidence.anchor.page })
    case 'seed_row':
      return evidence.anchor.cell
        ? t('{sheet} row {row} · {cell}', { sheet: evidence.anchor.sheet, row: evidence.anchor.row, cell: evidence.anchor.cell })
        : t('{sheet} row {row}', { sheet: evidence.anchor.sheet, row: evidence.anchor.row })
    case 'unresolved':
      return t('unresolved · {label}', { label: evidence.anchor.source_label })
  }
}

export function anchorDetail(evidence: Evidence): string {
  switch (evidence.anchor.kind) {
    case 'page':
      return evidence.anchor.bbox
        ? `bbox [${evidence.anchor.bbox.join(', ')}]`
        : t('no bounding box recorded')
    case 'seed_row':
      return t('workbook cell anchor only — no page image exists')
    case 'unresolved':
      return t('no anchor could be resolved for this quote')
  }
}

export function hasQuote(evidence: Evidence): boolean {
  return typeof evidence.quote === 'string' && evidence.quote.length > 0
}

export function fieldStateLabel<T>(field: Field<T>): string {
  switch (field.state) {
    case 'reported':
      return t('reported')
    case 'not_reported':
      return t('not reported')
    case 'unresolved':
      return t('unresolved')
  }
}

export function fieldOriginLabel<T>(field: Field<T>): string {
  // The wire value is the English source text; show it in the UI language.
  return t(field.origin)
}
