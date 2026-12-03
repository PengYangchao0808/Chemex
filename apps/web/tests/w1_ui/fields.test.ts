import { describe, expect, it } from 'vitest'
import type { Qty } from '../../../../contracts/v2/model'
import { formatQuantity } from '../../src/evidence/FieldsPanel'

function qty(raw: string, unit: string | null): Qty {
  return { raw, unit, operator: '=', value: null, range: null }
}

describe('formatQuantity', () => {
  it('does not append a unit already present in the reported raw text', () => {
    expect(formatQuantity(qty('18 h', 'h'))).toBe('18 h')
    expect(formatQuantity(qty('0.0025M', 'mol/L'))).toBe('0.0025M')
  })

  it('adds a missing normalized unit and preserves a qualifier', () => {
    expect(formatQuantity(qty('18', 'h'))).toBe('18 h')
    expect(formatQuantity({ ...qty('10', '%'), operator: '<' })).toBe('< 10 %')
  })
})
