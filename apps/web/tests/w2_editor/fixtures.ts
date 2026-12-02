/**
 * Fixtures for the W2-B editor tests.
 *
 * The molblock pair below is a real V2000 ethanol molblock and the V3000 block a
 * converter produces for the same connection table. The fake `/chem/parse` in
 * these tests is *not* a chemistry engine: it returns the canonical SMILES that
 * both formats must agree on (`CCO`), which is what makes the round-trip
 * assertion meaningful as a contract test. The real Indigo conversion is checked
 * in the Chromium e2e spec.
 */
import type { Participant, Reaction, Mol, StructureCandidate } from '../../../../contracts/v2/model'

export const ETHANOL_V2000 = [
  'ethanol',
  '  ChemDraw 19.0',
  '',
  '  3  2  0  0  0  0  0  0  0  0999 V2000',
  '    0.0000    0.0000    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0',
  '    1.2990    0.7500    0.0000 C   0  0  0  0  0  0  0  0  0  0  0  0',
  '    2.5980    0.0000    0.0000 O   0  0  0  0  0  0  0  0  0  0  0  0',
  '  1  2  1  0',
  '  2  3  1  0',
  'M  END',
  '',
].join('\n')

export const ETHANOL_V3000 = [
  'ethanol',
  '  ChemEx  2D',
  '',
  '  0  0  0  0  0  0  0  0  0  0999 V3000',
  'M  V30 BEGIN CTAB',
  'M  V30 COUNTS 3 2 0 0 0',
  'M  V30 BEGIN ATOM',
  'M  V30 1 C 0 0 0 0',
  'M  V30 2 C 1.299 0.75 0 0',
  'M  V30 3 O 2.598 0 0 0',
  'M  V30 END ATOM',
  'M  V30 BEGIN BOND',
  'M  V30 1 1 1 2',
  'M  V30 2 1 2 3',
  'M  V30 END BOND',
  'M  V30 END CTAB',
  'M  END',
  '',
].join('\n')

export const ETHANOL_SMILES = 'CCO'

export function mol(overrides: Partial<Mol> = {}): Mol {
  return {
    canonical_smiles: ETHANOL_SMILES,
    molblock_v3000: ETHANOL_V3000,
    coordinate_origin: 'document',
    source_crop_id: null,
    depiction: {
      basis: 'native',
      template_id: null,
      template_revision: null,
      aligned_molblock_v3000: null,
      rotate_quarters: 0,
      flip_x: false,
      flip_y: false,
    },
    ...overrides,
  }
}

export function participant(overrides: Partial<Participant> = {}): Participant {
  return {
    participant_id: 'p-reactant-1',
    role: 'substrate',
    label: '1a',
    structure: {
      state: 'reported',
      value: mol(),
      evidence_ids: ['ev-1'],
      origin: 'experiment',
    },
    equivalents: {
      state: 'reported',
      value: { raw: '1.0', operator: '=', value: 1, range: null, unit: 'equiv' },
      evidence_ids: [],
      origin: 'experiment',
    },
    ...overrides,
  }
}

export function reaction(overrides: Partial<Reaction> = {}): Reaction {
  return {
    project_id: 'proj-1',
    paper_id: 'paper-1',
    reaction_id: 'rxn-1',
    schema_version: '2.0.0',
    version: 7,
    entry_label: '11',
    scheme_label: null,
    template_ref: null,
    legacy: null,
    description: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
    reactants: [participant()],
    reagents: [],
    products: [],
    conditions: {
      temperature: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      time: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      concentration: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      atmosphere: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      scale: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      solvents: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      equivalents: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      catalysts: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      additives: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
      other: { state: 'not_reported', value: null, evidence_ids: [], origin: 'unknown' },
    },
    outcomes: [],
    evidence: [],
    source_crops: [],
    auto_flags: [],
    checks: {
      structures: { result: 'unchecked', evidence_ids: [], reason: null },
      conditions: { result: 'unchecked', evidence_ids: [], reason: null },
      outcomes: { result: 'unchecked', evidence_ids: [], reason: null },
      provenance: { result: 'unchecked', evidence_ids: [], reason: null },
    },
    status: 'pending',
    last_decision: null,
    updated_at: '2026-12-01T00:00:00Z',
    ...overrides,
  }
}

export function candidate(overrides: Partial<StructureCandidate> = {}): StructureCandidate {
  return {
    structure: mol(),
    provider: 'indigo',
    input_sha256: 'a'.repeat(64),
    confidence: null,
    warnings: [],
    ...overrides,
  }
}
