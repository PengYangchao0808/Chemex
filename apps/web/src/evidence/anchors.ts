/**
 * Evidence anchoring helpers: the three frozen anchor kinds.
 *
 * The workbench must never blur "we can show the exact cell" and "we know which
 * row it came from but have no page image" and "we could not resolve the anchor".
 * `anchorState` is that distinction, and the deck renders it verbatim.
 */
import type { Evidence, Field } from '../../../../contracts/v2/model'

export type AnchorState = 'page' | 'seed_row' | 'unresolved'

export function anchorState(evidence: Evidence): AnchorState {
  return evidence.anchor.kind
}

export function anchorLabel(evidence: Evidence): string {
  switch (evidence.anchor.kind) {
    case 'page':
      return `page ${evidence.anchor.page}`
    case 'seed_row':
      return `${evidence.anchor.sheet} row ${evidence.anchor.row}${evidence.anchor.cell ? ` · ${evidence.anchor.cell}` : ''}`
    case 'unresolved':
      return `unresolved · ${evidence.anchor.source_label}`
  }
}

export function anchorDetail(evidence: Evidence): string {
  switch (evidence.anchor.kind) {
    case 'page':
      return evidence.anchor.bbox
        ? `bbox [${evidence.anchor.bbox.join(', ')}]`
        : 'no bounding box recorded'
    case 'seed_row':
      return 'workbook cell anchor only — no page image exists'
    case 'unresolved':
      return 'no anchor could be resolved for this quote'
  }
}

export function hasQuote(evidence: Evidence): boolean {
  return typeof evidence.quote === 'string' && evidence.quote.length > 0
}

const FIELD_STATE_LABELS: Record<Field<unknown>['state'], string> = {
  reported: 'reported',
  not_reported: 'not reported',
  unresolved: 'unresolved',
}

export function fieldStateLabel<T>(field: Field<T>): string {
  return FIELD_STATE_LABELS[field.state]
}

export function fieldOriginLabel<T>(field: Field<T>): string {
  return field.origin
}
