/**
 * Gate: web clipboard text classification (W2-C).
 *
 * The two ambiguity cases are the acceptance criteria: a SMILES containing the
 * literal `V3000` must not become a Molfile, and a CDXML document that embeds a
 * complete Molfile must stay CDXML.
 */
import { describe, expect, it } from 'vitest'

import { classifyClipboardText, firstNonEmptyLine } from '../../src/clipboard/classify'

const V2000 = [
  'alanine',
  '  ChemEx',
  'comment',
  '  6  5  0  0  0  0  0  0  0  0999 V2000',
  '    1.5000    1.3000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0',
  'M  END',
].join('\n')

const V3000 = [
  'alanine',
  '  ChemEx',
  'comment',
  '  0  0  0  0  0  0  0  0  0  0999 V3000',
  'M  V30 BEGIN CTAB',
  'M  V30 COUNTS 6 5 0 0 0',
  'M  V30 END CTAB',
  'M  END',
].join('\n')

const CDXML = [
  '<?xml version="1.0" encoding="UTF-8"?>',
  '<CDXML BondLength="30.0">',
  '  <page id="1"/>',
  '</CDXML>',
].join('\n')

describe('classifyClipboardText', () => {
  it('detects a V2000 Molfile by its counts line', () => {
    const result = classifyClipboardText(V2000)
    expect(result.format).toBe('molfile')
    expect(result.evidence).toBe('counts_line_v2000')
  })

  it('detects a V3000 Molfile only with its M  V30 CTAB block', () => {
    expect(classifyClipboardText(V3000)).toMatchObject({
      format: 'molfile',
      evidence: 'counts_line_v3000_with_m_v30',
    })
    const broken = V3000.split('\n')
      .filter((line) => !line.startsWith('M  V30'))
      .join('\n')
    expect(broken).toContain('V3000')
    expect(classifyClipboardText(broken).format).not.toBe('molfile')
  })

  it('tolerates blank clipboard padding before the header', () => {
    expect(classifyClipboardText(`\n\n${V2000}`).format).toBe('molfile')
  })

  it('does not treat prose before a counts line as a Molfile', () => {
    const prose = ['Title', 'Summary', 'Body', 'More', 'Even more', '  6  5  0  0  0  0  0  0  0  0999 V2000'].join('\n')
    expect(classifyClipboardText(prose).format).not.toBe('molfile')
  })

  it('detects CDXML and gives it priority over an embedded Molfile', () => {
    const withEmbedded = CDXML.replace(
      '  <page id="1"/>',
      `  <text>${V3000.replace(/</g, '&lt;')}</text>`,
    )
    expect(classifyClipboardText(withEmbedded)).toMatchObject({
      format: 'cdxml',
      evidence: 'xml_cdxml_element',
    })
  })

  it('reports non-CDXML XML as a structured miss', () => {
    expect(classifyClipboardText('<root><item/></root>')).toMatchObject({
      format: null,
      evidence: 'xml_not_cdxml',
    })
  })

  it('classifies SMILES from the first non-empty line', () => {
    expect(classifyClipboardText('\nCCO\ncopied 2026-12-01').format).toBe('smiles')
    expect(classifyClipboardText('C[C@H](N)C(=O)O').format).toBe('smiles')
  })

  it('never turns a SMILES containing V3000 into a Molfile', () => {
    // `format` may be 'smiles' (SMILES-shaped) or null here; the server's RDKit
    // parse is the authority and rejects it with a structured invalid_payload.
    const result = classifyClipboardText('C1CC1V3000')
    expect(result.format).not.toBe('molfile')
    expect(result.evidence).not.toBe('counts_line_v3000_with_m_v30')
  })

  it('never treats a bare V3000 token as a Molfile', () => {
    expect(classifyClipboardText('V3000').format).not.toBe('molfile')
  })

  it('reports empty and unrecognised text with evidence', () => {
    expect(classifyClipboardText('   \n\t')).toMatchObject({ format: null, evidence: 'empty' })
    expect(classifyClipboardText('take two tablets daily')).toMatchObject({
      format: null,
      evidence: 'unrecognised',
    })
  })

  it('firstNonEmptyLine ignores padding lines', () => {
    expect(firstNonEmptyLine('\n  CCO  \nrest')).toBe('CCO')
    expect(firstNonEmptyLine(' \n ')).toBe('')
  })
})
