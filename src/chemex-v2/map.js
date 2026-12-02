/**
 * ChemEx v2 DSH bridge — V2 record → V1 ReviewPackage field mapping.
 *
 * One rule dominates this module: **never invent a V1 field**. A value is only
 * written when the V2 record actually carries it (`Field.state === "reported"`,
 * a non-null structure, a real source label). Everything V2 knows but V1 cannot
 * express (molblock, selectivity detail, verbatim anchors, decisions) is handed
 * to `project.js` for the sidecar instead of being squeezed into a V1 slot.
 */

import { decodeReactionId } from '../../contracts/v2/runtime.mjs'
import { fail } from '../schema.js'
import { ID_PATTERN } from './paths.js'

/** Reaction status → V1 experiment status. Only `verified` becomes 「已审」. */
export const STATUS_TO_V1_EXPERIMENT = Object.freeze({
  pending: 'imported',
  verified: 'human_confirmed',
  flagged: 'needs_review',
  rejected: 'human_rejected',
})

/** Reaction status → V1 outcome status (V1 outcomes have no `imported`). */
export const STATUS_TO_V1_OUTCOME = Object.freeze({
  pending: 'machine',
  verified: 'human_confirmed',
  flagged: 'needs_review',
  rejected: 'human_rejected',
})

const COVERAGE_KIND = Object.freeze({ main: 'main_text', si: 'si', workbook: 'table', figure: 'figure', other: 'other' })
const ANCHOR_KIND = Object.freeze({ page: 'text', seed_row: 'table', unresolved: 'text' })

/** V1 experiment id for a V2 reaction: the archived legacy id, else the codec. */
export function legacyExperimentId(reaction) {
  const legacy = reaction?.legacy
  if (legacy && typeof legacy.experiment_id === 'string' && ID_PATTERN.test(legacy.experiment_id)) {
    return legacy.experiment_id
  }
  try {
    return decodeReactionId(reaction.reaction_id).experiment_id
  } catch (error) {
    throw fail('invalid_input', `reaction '${reaction?.reaction_id}' carries no legacy experiment id and its reaction_id is not canonical: ${error.message}`, {
      reactionId: reaction?.reaction_id ?? null,
    })
  }
}

/** V2 `Field` → value, only when the value was actually reported. */
export function reportedValue(field) {
  if (field === null || typeof field !== 'object') return undefined
  if (field.state !== 'reported') return undefined
  return field.value === null ? undefined : field.value
}

/** V2 `Qty` → V1 measure (V1 measure is the same shape, minus `origin`). */
export function mapMeasure(qty) {
  if (qty === null || typeof qty !== 'object') return undefined
  const measure = { raw: String(qty.raw) }
  if (qty.operator !== null && qty.operator !== undefined) measure.operator = qty.operator
  measure.value = qty.value ?? null
  measure.unit = qty.unit ?? null
  if (qty.range && typeof qty.range === 'object') measure.range = { min: qty.range.min, max: qty.range.max }
  return measure
}

function uniqueIds(ids) {
  return [...new Set((ids || []).filter(id => typeof id === 'string' && id !== ''))]
}

/** V2 Conditions → the V1 conditions object, key by key, only where reported. */
export function mapConditions(conditions = {}) {
  const out = {}
  for (const key of ['temperature', 'time', 'concentration', 'scale']) {
    const measure = mapMeasure(reportedValue(conditions[key]))
    if (measure) out[key] = measure
  }
  const atmosphere = reportedValue(conditions.atmosphere)
  if (typeof atmosphere === 'string' && atmosphere !== '') out.atmosphere = atmosphere

  const solvents = reportedValue(conditions.solvents)
  if (Array.isArray(solvents) && solvents.length > 0) {
    const mapped = solvents
      .filter(item => item && typeof item.name === 'string' && item.name !== '')
      .map(item => {
        const row = { name: item.name }
        if (typeof item.ratio === 'string' && item.ratio !== '') row.ratio = item.ratio
        const volume = mapMeasure(item.volume)
        if (volume) row.volume = volume
        return row
      })
    if (mapped.length > 0) out.solvent = mapped
  }

  const equivalents = reportedValue(conditions.equivalents)
  if (Array.isArray(equivalents) && equivalents.length > 0) {
    const mapped = equivalents
      .map(item => ({ species: item?.label || item?.participant_id || '', amount: mapMeasure(item?.amount) }))
      .filter(item => item.species !== '' && item.amount !== undefined)
    if (mapped.length > 0) out.equivalents = mapped
  }

  for (const [source, target] of [
    ['catalysts', 'catalyst'],
    ['additives', 'additive'],
  ]) {
    const values = reportedValue(conditions[source])
    if (Array.isArray(values)) {
      const mapped = values.filter(value => typeof value === 'string' && value !== '')
      if (mapped.length > 0) out[target] = mapped
    }
  }

  const other = reportedValue(conditions.other)
  if (Array.isArray(other) && other.length > 0) {
    const mapped = {}
    for (const item of other) {
      if (item && typeof item.name === 'string' && item.name !== '' && typeof item.reported_text === 'string') {
        mapped[item.name] = item.reported_text
      }
    }
    if (Object.keys(mapped).length > 0) out.other = mapped
  }
  return out
}

function sourceOf(paper, sourceId) {
  return (paper.sources || []).find(source => source.source_id === sourceId)
}

/** V2 evidence anchor → V1 anchor. Only locators the record actually has. */
export function mapEvidenceAnchor(evidence, paper) {
  const anchor = evidence?.anchor ?? {}
  if (anchor.kind === 'page') {
    const mapped = { page: anchor.page }
    if (Array.isArray(anchor.bbox)) mapped.bbox = anchor.bbox
    return mapped
  }
  if (anchor.kind === 'seed_row') {
    const mapped = { sheet: anchor.sheet }
    if (Number.isInteger(anchor.row) && anchor.row >= 1) mapped.row = anchor.row
    if (typeof anchor.cell === 'string' && anchor.cell !== '') mapped.cell = anchor.cell
    const source = sourceOf(paper, evidence.source_id)
    if (source && typeof source.label === 'string' && source.label !== '') mapped.sourcePath = source.label
    if (typeof evidence.entry_label === 'string' && evidence.entry_label !== '') mapped.entry = evidence.entry_label
    return mapped
  }
  // unresolved: the source label is the only locator v2 recorded; keep it visible.
  return { entry: String(anchor.source_label ?? evidence.evidence_id) }
}

/** V2 Evidence[] → V1 evidence[] (kind is derived from the anchor, never asserted). */
export function mapEvidence(reaction, paper) {
  return (reaction.evidence || []).map(evidence => {
    const row = {
      evidenceId: evidence.evidence_id,
      kind: ANCHOR_KIND[evidence.anchor?.kind] ?? 'text',
      anchor: mapEvidenceAnchor(evidence, paper),
    }
    if (typeof evidence.quote === 'string' && evidence.quote !== '') row.text = evidence.quote
    return row
  })
}

function productSpecies(outcome, reaction) {
  if (!outcome.product_id) return undefined
  const participant = (reaction.products || []).find(item => item.participant_id === outcome.product_id)
  if (!participant) return undefined
  const mol = reportedValue(participant.structure)
  if (!mol) return undefined
  const smiles = typeof mol.canonical_smiles === 'string' && mol.canonical_smiles !== '' ? mol.canonical_smiles : null
  if (smiles === null && !mol.molblock_v3000) return undefined
  const name = typeof participant.label === 'string' && participant.label !== '' ? participant.label : smiles ?? participant.participant_id
  return { name, smiles, role: 'product' }
}

/** V2 Outcome[] → V1 outcomes for one experiment. */
export function mapOutcomes(reaction, experimentId) {
  const status = STATUS_TO_V1_OUTCOME[reaction.status]
  if (!status) throw fail('invalid_input', `unknown v2 reaction status '${reaction.status}'`, { reactionId: reaction.reaction_id, status: reaction.status })
  return (reaction.outcomes || []).map(outcome => {
    const row = {
      outcomeId: outcome.outcome_id,
      experimentId,
      role: outcome.role,
      status,
      evidenceRefs: uniqueIds([...(outcome.yield?.evidence_ids ?? []), ...(outcome.selectivity?.evidence_ids ?? [])]),
    }
    const product = productSpecies(outcome, reaction)
    if (product) row.product = product
    const yieldValue = reportedValue(outcome.yield)
    if (yieldValue && yieldValue.measure) {
      row.yield = {
        raw: String(yieldValue.measure.raw),
        measure: mapMeasure(yieldValue.measure),
        basis: yieldValue.basis,
        scope: yieldValue.scope,
      }
    }
    return row
  })
}

/** V2 Reaction → V1 experiment. `templateRef` is only set when v2 really has one. */
export function mapExperiment(reaction, paper, { revision, flagIds }) {
  const experimentId = legacyExperimentId(reaction)
  const experiment = {
    experimentId,
    paperId: paper.paper_id,
    entryLabel: reaction.entry_label,
    conditions: mapConditions(reaction.conditions),
    status: STATUS_TO_V1_EXPERIMENT[reaction.status],
    evidenceRefs: uniqueIds((reaction.evidence || []).map(evidence => evidence.evidence_id)),
    flags: [...(flagIds || [])],
    revision,
  }
  const description = reportedValue(reaction.description)
  if (typeof description === 'string' && description !== '') experiment.notes = description
  if (reaction.template_ref) experiment.templateRef = reaction.template_ref
  return experiment
}

/** V2 Template[] → V1 templates (molblock has no V1 slot and goes to the sidecar). */
export function mapTemplates(paper) {
  return (paper.templates || []).map(template => ({
    templateId: template.template_id,
    label: template.scope_label,
    revision: template.revision,
  }))
}

const SOURCE_FILE_KIND = Object.freeze({ si: 'si', workbook: 'table', figure: 'figure', other: 'other' })

function sourceFileKind(source) {
  if (SOURCE_FILE_KIND[source.kind]) return SOURCE_FILE_KIND[source.kind]
  if (source.kind === 'main') return /\.pdf$/i.test(String(source.label ?? '')) ? 'pdf' : 'text'
  return 'other'
}

/**
 * V2 auto-flags → V1 package flags. Identical flags repeated across reactions are
 * merged once (V1 ids are package-unique), and the flag's target becomes
 * `package` whenever more than one experiment carries it.
 */
export function mapFlags(reactions) {
  const grouped = new Map()
  for (const reaction of reactions) {
    const experimentId = legacyExperimentId(reaction)
    for (const flag of reaction.auto_flags || []) {
      if (!flag || typeof flag.code !== 'string' || !/^[A-Z][A-Z0-9_]*$/.test(flag.code)) continue
      const key = `${flag.code}\u0000${flag.severity}\u0000${flag.message}`
      if (!grouped.has(key)) grouped.set(key, { flag, experimentIds: new Set() })
      grouped.get(key).experimentIds.add(experimentId)
    }
  }
  const flags = []
  const flagsByExperiment = new Map()
  const used = new Set()
  for (const { flag, experimentIds } of grouped.values()) {
    let flagId = ID_PATTERN.test(flag.flag_id) ? flag.flag_id : `flag_${String(flag.code).toLowerCase()}`
    let attempt = 1
    while (used.has(flagId)) {
      attempt += 1
      flagId = `${flagId.replace(/_\d+$/, '')}_${attempt}`
    }
    used.add(flagId)
    const owners = [...experimentIds]
    flags.push({
      flagId,
      code: flag.code,
      severity: flag.severity,
      message: flag.message,
      target: owners.length === 1 ? { kind: 'experiment', id: owners[0] } : { kind: 'package' },
    })
    for (const experimentId of owners) {
      const list = flagsByExperiment.get(experimentId) ?? []
      list.push(flagId)
      flagsByExperiment.set(experimentId, list)
    }
  }
  return { flags, flagsByExperiment }
}

/**
 * The V1 contract requires a package-level `SEED_ROW_ANCHOR` flag for every
 * page-less anchor (contracts/README.md, store invariant 2). Add it when the
 * projected evidence needs it and v2 did not carry it — a contract obligation,
 * not a fabricated extraction result.
 */
export function ensureSeedRowFlag({ flags, evidence }) {
  const pageLess = evidence.some(item => !Number.isInteger(item?.anchor?.page))
  if (!pageLess) return flags
  if (flags.some(flag => flag.code === 'SEED_ROW_ANCHOR')) return flags
  const used = new Set(flags.map(flag => flag.flagId))
  let flagId = 'flag_seed_row_anchor_projected'
  let attempt = 1
  while (used.has(flagId)) {
    attempt += 1
    flagId = `flag_seed_row_anchor_projected_${attempt}`
  }
  return [
    ...flags,
    {
      flagId,
      code: 'SEED_ROW_ANCHOR',
      severity: 'warning',
      message: 'Page-less evidence anchors projected from ChemEx v2 seed_row/unresolved anchors; provenance evidence only.',
      target: { kind: 'package' },
    },
  ]
}

export function mapCoverage(paper) {
  return (paper.sources || []).map(source => ({
    sourceId: source.source_id,
    kind: COVERAGE_KIND[source.kind] ?? 'other',
    status: 'partial',
    note: 'Derived from the v2 Paper.sources list; v2 does not track per-source extraction status.',
  }))
}

export function mapMeta(paper) {
  const meta = {
    sourceFiles: (paper.sources || []).map(source => {
      const row = { path: source.label || source.source_id, kind: sourceFileKind(source) }
      if (typeof source.sha256 === 'string') row.sha256 = source.sha256
      return row
    }),
    notes:
      'Projected from ChemEx v2 Paper/Reaction records by the V1 compatibility bridge (dsh-plugin-chemdata 0.2.0). ' +
      'Content v1 cannot express (molblock, selectivity, verbatim v2 anchors, v2 review events) is in the sidecar.',
  }
  if (typeof paper.title === 'string' && paper.title !== '') meta.title = paper.title
  if (typeof paper.doi === 'string' && paper.doi !== '') meta.doi = paper.doi
  if (typeof paper.journal === 'string' && paper.journal !== '') meta.journal = paper.journal
  if (Number.isInteger(paper.year)) meta.year = paper.year
  return meta
}

export function mapProvenance({ generatedAt }) {
  return {
    modelId: 'chemex-v2-projection',
    skillVersion: '0.2.0',
    toolVersions: [{ name: 'chemdata_project_export', version: '0.2.0' }],
    generatedToolRefs: [],
    createdAt: generatedAt,
  }
}
