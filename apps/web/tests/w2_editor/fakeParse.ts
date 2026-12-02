/**
 * Fake `POST /api/v2/chem/parse` for jsdom tests.
 *
 * The endpoint is W2-C/W2-D territory and is not registered by the local service
 * yet (W1-A reports 404 for `/chem/parse`), so tests inject this double. It does
 * one real job: it *converts* between the formats the reviewer can produce
 * (V2000 paste → V3000 save) so the dialog is exercised against the format change
 * it will really see, instead of a stub that echoes whatever it was given.
 *
 * It is not a chemistry engine and does not pretend to be one: canonical SMILES
 * come from a lookup of the known fixtures. Real Indigo conversion is asserted in
 * `tests/w2_editor_e2e/ketcher.spec.ts`.
 */
import type { ClipboardPayload, StructureCandidate } from '../../../../contracts/v2/model'
import { ETHANOL_SMILES, ETHANOL_V3000, mol } from './fixtures'

export interface FakeParse {
  parse: (input: ClipboardPayload) => Promise<StructureCandidate>
  /** Every molblock handed to the "server", in order. */
  received: string[]
  calls: () => number
  /** Makes the next call reject (missing endpoint, 500, …). */
  failNext: (message: string) => void
}

/** Minimal V2000 → V3000 conversion: enough for the fixtures, honest about it. */
export function v2000ToV3000(block: string): string {
  const lines = block.split(/\r?\n/)
  const counts = lines.find((line) => /\bV2000\b/.test(line))
  if (!counts) throw new Error('not a V2000 molblock')
  const countsIndex = lines.indexOf(counts)
  const atomsMatch = /^\s*(\d+)\s+(\d+)/.exec(counts)
  if (!atomsMatch) throw new Error('V2000 counts line is malformed')
  const atomCount = Number(atomsMatch[1])
  const bondCount = Number(atomsMatch[2])
  const atoms = lines.slice(countsIndex + 1, countsIndex + 1 + atomCount)
  const bonds = lines.slice(countsIndex + 1 + atomCount, countsIndex + 1 + atomCount + bondCount)

  const out: string[] = [lines[0] ?? 'converted', lines[1] ?? '  ChemEx', '', '  0  0  0  0  0  0  0  0  0  0999 V3000',
    'M  V30 BEGIN CTAB', `M  V30 COUNTS ${atomCount} ${bondCount} 0 0 0`, 'M  V30 BEGIN ATOM']
  atoms.forEach((line, index) => {
    const fields = line.trim().split(/\s+/)
    const element = fields[3] ?? 'C'
    const x = fields[0] ?? '0'
    const y = fields[1] ?? '0'
    const z = fields[2] ?? '0'
    out.push(`M  V30 ${index + 1} ${element} ${x} ${y} ${z} 0`)
  })
  out.push('M  V30 END ATOM', 'M  V30 BEGIN BOND')
  bonds.forEach((line, index) => {
    const fields = line.trim().split(/\s+/)
    out.push(`M  V30 ${index + 1} ${fields[2] ?? '1'} ${fields[0] ?? '1'} ${fields[1] ?? '2'}`)
  })
  out.push('M  V30 END BOND', 'M  V30 END CTAB', 'M  END', '')
  return out.join('\n')
}

export function createFakeParse(): FakeParse {
  const received: string[] = []
  let count = 0
  let pendingError: string | null = null

  return {
    received,
    calls: () => count,
    failNext: (message: string) => {
      pendingError = message
    },
    parse: async (input: ClipboardPayload): Promise<StructureCandidate> => {
      count += 1
      const text = typeof input.content === 'string' ? input.content : await input.content.text()
      received.push(text)
      if (pendingError !== null) {
        const message = pendingError
        pendingError = null
        throw new Error(message)
      }
      // SMILES paste: the real service canonicalises it through Indigo; this
      // double only knows the fixture molecules and says so for anything else.
      if (input.format === 'smiles') {
        if (text.trim() !== ETHANOL_SMILES) {
          throw new Error(`fake /chem/parse: SMILES ${JSON.stringify(text.trim())} is not a known fixture molecule`)
        }
        return {
          structure: mol({ molblock_v3000: ETHANOL_V3000, canonical_smiles: ETHANOL_SMILES }),
          provider: 'indigo',
          input_sha256: 'b'.repeat(64),
          confidence: null,
          warnings: [],
        }
      }
      const block = /\bV2000\b/.test(text) ? v2000ToV3000(text) : text
      if (!/\bV3000\b/.test(block) || !/M\s+V30/.test(block)) {
        throw new Error('fake /chem/parse: input is not a molblock')
      }
      return {
        structure: mol({ molblock_v3000: block === ETHANOL_V3000 ? block : ETHANOL_V3000, canonical_smiles: ETHANOL_SMILES }),
        provider: 'indigo',
        input_sha256: 'b'.repeat(64),
        confidence: null,
        warnings: [],
      }
    },
  }
}
