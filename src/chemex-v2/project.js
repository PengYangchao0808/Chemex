/**
 * ChemEx v2 DSH bridge — V2 → V1 compatibility bridge.
 *
 * A v2 `Paper` + `Reaction[]` set is projected into one contract-valid V1
 * `ReviewPackage` per run, plus a hash-listed sidecar for everything V1 cannot
 * express (TASKBOOK 3.1 "V2 → V1"):
 *
 *   sidecar = { "<v1Id>": { molblock_v3000, selectivity, extra_evidence, events } }
 *
 * Hard rules enforced here: one run → one package; per-outcome status mapping so
 * only `verified` becomes `human_confirmed` (the V1 ML `verified` semantics); no
 * invented V1 fields; the produced package must pass
 * `contracts/review-package.schema.json` through the existing `src/schema.js`
 * validator before it is returned.
 */

import { statSync } from 'node:fs'
import { join } from 'node:path'
import { validatePaper, validateReaction } from '../../contracts/v2/runtime.mjs'
import { assertValid, fail, loadContracts } from '../schema.js'
import { BRIDGE_GENERATOR, nowIso, sha256File, sha256Json, writeJsonAtomic } from './paths.js'
import {
  ensureSeedRowFlag,
  legacyExperimentId,
  mapCoverage,
  mapEvidence,
  mapExperiment,
  mapFlags,
  mapMeta,
  mapOutcomes,
  mapProvenance,
  mapTemplates,
  reportedValue,
} from './map.js'

const V1_SCHEMA_VERSION = '0.1.0'

function assertV2(validator, value, label) {
  try {
    validator(value, '$')
  } catch (error) {
    throw fail('v2_invalid', `${label} is not a valid v2 record: ${error.message}`, {
      contractCode: error.code ?? null,
      path: error.path ?? null,
    })
  }
}

/** The baseline package digest a v2 record set claims to come from. */
export function resolveBaselineSha256(reactions, provided) {
  const claimed = [...new Set((reactions || []).map(reaction => reaction?.legacy?.baseline_sha256).filter(Boolean))]
  if (claimed.length > 1) {
    throw fail('baseline_conflict', 'v2 reactions in one run disagree about the baseline package sha256', { claimed })
  }
  if (provided !== undefined && provided !== null && provided !== '') {
    if (claimed.length === 1 && claimed[0] !== provided) {
      throw fail('baseline_mismatch', 'the provided baselineSha256 does not match the v2 legacy baseline digest', {
        provided,
        claimed: claimed[0],
      })
    }
    return provided
  }
  return claimed.length === 1 ? claimed[0] : null
}

function resolveRunId(reactions, runId) {
  const legacyRuns = [...new Set((reactions || []).map(reaction => reaction?.legacy?.run_id).filter(Boolean))]
  if (legacyRuns.length > 1) {
    throw fail('invalid_input', 'v2 reactions in this set belong to different runs', { legacyRuns })
  }
  const resolved = runId ?? legacyRuns[0]
  if (typeof resolved !== 'string' || resolved === '') {
    throw fail('invalid_input', 'runId is required (v2 reactions carry no legacy run id)')
  }
  if (legacyRuns.length === 1 && legacyRuns[0] !== resolved) {
    throw fail('invalid_input', `runId '${resolved}' does not match the v2 legacy run '${legacyRuns[0]}'`, {
      runId: resolved,
      legacyRunId: legacyRuns[0],
    })
  }
  return resolved
}

/**
 * Project a v2 run into a V1 ReviewPackage.
 *
 * @param {{paper: object, reactions: object[], runId: string,
 *          baselineSha256?: string, revision?: number, now?: () => string}} options
 * @returns {object} contract-valid V1 ReviewPackage
 */
export function projectToLegacyPackage({ paper, reactions, runId, baselineSha256, revision, now = () => new Date().toISOString() }) {
  if (paper === null || typeof paper !== 'object') throw fail('invalid_input', 'paper must be a v2 Paper object')
  if (!Array.isArray(reactions) || reactions.length === 0) throw fail('invalid_input', 'reactions must be a non-empty v2 Reaction array')
  assertV2(validatePaper, paper, 'paper')
  for (const reaction of reactions) {
    assertV2(validateReaction, reaction, `reaction '${reaction?.reaction_id}'`)
    if (reaction.paper_id !== paper.paper_id) {
      throw fail('invalid_input', `reaction '${reaction.reaction_id}' belongs to paper '${reaction.paper_id}', not '${paper.paper_id}'`, {
        reactionId: reaction.reaction_id,
      })
    }
  }

  const resolvedRunId = resolveRunId(reactions, runId)
  const resolvedBaseline = resolveBaselineSha256(reactions, baselineSha256)
  const legacyRevisions = [...new Set(reactions.map(reaction => reaction?.legacy?.package_revision).filter(Number.isInteger))]
  if (legacyRevisions.length > 1) {
    throw fail('invalid_input', 'v2 reactions in this run disagree about the package revision', { legacyRevisions })
  }
  const resolvedRevision = revision ?? legacyRevisions[0] ?? 1
  if (!Number.isInteger(resolvedRevision) || resolvedRevision < 1) {
    throw fail('invalid_input', `revision must be a positive integer, got '${resolvedRevision}'`)
  }

  const generatedAt = nowIso(now)
  const templates = mapTemplates(paper)
  const templateIds = new Set(templates.map(template => template.templateId))
  for (const reaction of reactions) {
    if (reaction.template_ref && !templateIds.has(reaction.template_ref)) {
      throw fail('invalid_input', `reaction '${reaction.reaction_id}' references template '${reaction.template_ref}' that the v2 paper does not carry`, {
        reactionId: reaction.reaction_id,
        templateRef: reaction.template_ref,
      })
    }
  }

  const { flags: mappedFlags, flagsByExperiment } = mapFlags(reactions)
  const experiments = reactions.map(reaction =>
    mapExperiment(reaction, paper, { revision: resolvedRevision, flagIds: flagsByExperiment.get(legacyExperimentId(reaction)) }),
  )
  const outcomes = reactions.flatMap(reaction => mapOutcomes(reaction, legacyExperimentId(reaction)))

  const evidenceById = new Map()
  for (const reaction of reactions) {
    for (const item of mapEvidence(reaction, paper)) {
      const existing = evidenceById.get(item.evidenceId)
      if (existing && JSON.stringify(existing) !== JSON.stringify(item)) {
        throw fail('invalid_input', `evidence '${item.evidenceId}' appears twice in this run with different anchors`, { evidenceId: item.evidenceId })
      }
      evidenceById.set(item.evidenceId, item)
    }
  }
  const evidence = [...evidenceById.values()]
  const flags = ensureSeedRowFlag({ flags: mappedFlags, evidence })

  const pkg = {
    schemaVersion: V1_SCHEMA_VERSION,
    paperId: paper.paper_id,
    runId: resolvedRunId,
    revision: resolvedRevision,
    meta: mapMeta(paper),
    templates,
    experiments,
    outcomes,
    evidence,
    coverage: mapCoverage(paper),
    flags,
    provenance: mapProvenance({ generatedAt }),
  }

  assertValid(loadContracts().reviewPackage, pkg, 'review-package projection')
  return pkg
}

function molblockRows(reaction) {
  const rows = []
  for (const [collection, participants] of [
    ['reactants', reaction.reactants],
    ['reagents', reaction.reagents],
    ['products', reaction.products],
  ]) {
    for (const participant of participants || []) {
      const mol = reportedValue(participant.structure)
      if (!mol || !mol.molblock_v3000) continue
      rows.push({
        collection,
        participant_id: participant.participant_id,
        role: participant.role,
        label: participant.label,
        canonical_smiles: mol.canonical_smiles,
        molblock_v3000: mol.molblock_v3000,
        coordinate_origin: mol.coordinate_origin,
        source_crop_id: mol.source_crop_id,
        depiction: mol.depiction,
      })
    }
  }
  return rows
}

/**
 * Build the sidecar that carries the v2-only content of a projection.
 *
 * @param {{paper?: object, reactions: object[], legacyPackage?: object,
 *          events?: object[], generatedAt?: string}} options
 * @returns {{sidecar: object, sha256: string, bytes: Buffer, entryCount: number, keyedBy: string}}
 */
export function buildSidecar({ paper, reactions, legacyPackage, events = [], baselineSha256 = null, generatedAt } = {}) {
  if (!Array.isArray(reactions) || reactions.length === 0) throw fail('invalid_input', 'buildSidecar requires the projected reactions')
  const sidecar = {}
  for (const reaction of reactions) {
    const v1Id = legacyExperimentId(reaction)
    sidecar[v1Id] = {
      reaction_id: reaction.reaction_id,
      molblock_v3000: molblockRows(reaction),
      selectivity: (reaction.outcomes || []).map(outcome => ({
        outcome_id: outcome.outcome_id,
        field: outcome.selectivity,
      })),
      extra_evidence: (reaction.evidence || []).map(evidence => ({
        evidence_id: evidence.evidence_id,
        source_id: evidence.source_id,
        anchor: evidence.anchor,
        entry_label: evidence.entry_label,
        quote: evidence.quote,
      })),
      events: events.filter(event => (event.experiment_id ?? event.target?.id) === v1Id),
      last_decision: reaction.last_decision,
      checks: reaction.checks,
    }
  }

  // v2 template molblocks have no V1 template slot either; keep them addressable.
  for (const template of paper?.templates ?? []) {
    if (!template.molblock_v3000) continue
    sidecar[template.template_id] = {
      template_id: template.template_id,
      molblock_v3000: [
        {
          template_id: template.template_id,
          revision: template.revision,
          scope_label: template.scope_label,
          molblock_v3000: template.molblock_v3000,
          source_crop_id: template.source_crop_id,
        },
      ],
      selectivity: [],
      extra_evidence: [],
      events: [],
    }
  }

  const bytes = Buffer.from(`${JSON.stringify(sidecar, null, 2)}\n`, 'utf8')
  return {
    sidecar,
    sha256: sha256Json(sidecar),
    bytes,
    entryCount: Object.keys(sidecar).length,
    keyedBy: 'experimentId',
    baselineSha256,
    legacyPackage: legacyPackage
      ? { paperId: legacyPackage.paperId, runId: legacyPackage.runId, revision: legacyPackage.revision }
      : null,
  }
}

const PACKAGE_FILE = 'review-package.json'
const SIDECAR_FILE = 'sidecar.json'

/**
 * Write a projection (V1 package + sidecar) and a manifest listing the sha256 of
 * every file as it exists on disk — the digests are re-read from the files, not
 * taken from the in-memory values.
 *
 * @param {{outDir: string, legacyPackage: object, sidecar: object|{sidecar: object},
 *          generatedAt?: string}} options
 */
export function writeProjection({ outDir, legacyPackage, sidecar, generatedAt, now = () => new Date().toISOString() }) {
  if (typeof outDir !== 'string' || outDir === '') throw fail('invalid_input', 'outDir must be a non-empty directory path')
  if (legacyPackage === null || typeof legacyPackage !== 'object') throw fail('invalid_input', 'legacyPackage must be a V1 ReviewPackage')
  assertValid(loadContracts().reviewPackage, legacyPackage, 'review-package projection write')
  const payload = sidecar?.sidecar ?? sidecar
  if (payload === null || typeof payload !== 'object') throw fail('invalid_input', 'sidecar must be an object keyed by V1 id')

  const createdAt = generatedAt ?? nowIso(now)
  const packagePath = writeJsonAtomic(join(outDir, PACKAGE_FILE), legacyPackage)
  const sidecarPath = writeJsonAtomic(join(outDir, SIDECAR_FILE), payload)

  const files = [
    { name: PACKAGE_FILE, path: packagePath.path, format: 'review-package' },
    { name: SIDECAR_FILE, path: sidecarPath.path, format: 'sidecar' },
  ].map(file => ({ ...file, sha256: sha256File(file.path), bytes: statSync(file.path).size }))

  const manifest = {
    generator: BRIDGE_GENERATOR,
    contract: 'review-package/0.1.0',
    schemaVersion: V1_SCHEMA_VERSION,
    generatedAt: createdAt,
    paperId: legacyPackage.paperId,
    runId: legacyPackage.runId,
    revision: legacyPackage.revision,
    sidecar: {
      name: SIDECAR_FILE,
      keyedBy: 'experimentId',
      entries: Object.keys(payload).length,
      sha256: files.find(file => file.name === SIDECAR_FILE).sha256,
    },
    projection: {
      experiments: legacyPackage.experiments.length,
      outcomes: legacyPackage.outcomes.length,
      evidence: legacyPackage.evidence.length,
      templates: legacyPackage.templates.length,
      flags: legacyPackage.flags.length,
    },
    files,
  }
  const manifestPath = writeJsonAtomic(join(outDir, 'manifest.json'), manifest)
  return { outDir, manifestPath: manifestPath.path, manifest, files }
}
