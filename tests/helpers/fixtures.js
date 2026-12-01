/** Shared fixtures for the Node test suite (repo checkout, no DSH runtime). */

import { mkdtempSync, readFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { createMemoryDomain } from './memory-domain.js'
import { createStore } from '../../src/store.js'
import { createReview } from '../../src/review.js'
import { createFeedback } from '../../src/feedback.js'
import { createExporter } from '../../src/export.js'
import { createPython } from '../../src/python.js'

/** Repository root as a directory path. */
export const REPO_ROOT = fileURLToPath(new URL('../..', import.meta.url))

export function loadDemoPackage() {
  const path = join(REPO_ROOT, 'benchmark', 'fixtures', 'nitrone-3plus2', 'paper-p05.review-package.json')
  return JSON.parse(readFileSync(path, 'utf8'))
}

export function makeTempDir(prefix = 'chemdata-test-') {
  return mkdtempSync(join(tmpdir(), prefix))
}

/** A minimal imported machine baseline for a different paper. */
export function makeSmallPackage(overrides = {}) {
  return {
    schemaVersion: '0.1.0',
    paperId: 'p99',
    runId: 'B00-p99-r1',
    revision: 1,
    templates: [{ templateId: 'tpl_a', label: 'Template A', revision: 1 }],
    experiments: [
      {
        experimentId: 'exp_1',
        paperId: 'p99',
        templateRef: 'tpl_a',
        entryLabel: '1',
        conditions: { temperature: { raw: '60', value: 60, operator: '=', unit: '°C' } },
        status: 'machine',
        evidenceRefs: ['ev_1'],
        flags: [],
        revision: 1,
      },
    ],
    outcomes: [
      {
        outcomeId: 'out_1',
        experimentId: 'exp_1',
        role: 'desired',
        status: 'machine',
        yield: {
          raw: '41%',
          measure: { raw: '41%', value: 41, operator: '=', unit: '%' },
          basis: 'isolated',
          scope: 'single_step',
        },
        evidenceRefs: ['ev_1'],
      },
    ],
    evidence: [
      {
        evidenceId: 'ev_1',
        kind: 'table',
        anchor: { sourcePath: 'workbook.xlsx', sheet: 'Sheet1', row: 3, entry: '1' },
        text: 'row 3 dump',
      },
    ],
    coverage: [{ sourceId: 'src_1', kind: 'table', status: 'processed' }],
    // Page-less anchors are seed-row provenance and MUST be declared by a
    // package-level SEED_ROW_ANCHOR flag (contracts/README.md).
    flags: [
      {
        flagId: 'flag_seed_row',
        code: 'SEED_ROW_ANCHOR',
        severity: 'warning',
        message: 'Synthetic test evidence is a seed-row anchor (no paper PDF).',
        target: { kind: 'package' },
      },
    ],
    provenance: {
      modelId: 'test-model',
      skillVersion: '0.1.0',
      toolVersions: [{ name: 'chemdata_normalize', version: '0.1.0' }],
      generatedToolRefs: [],
      createdAt: '2026-11-30T00:00:00Z',
    },
    ...overrides,
  }
}

/** Build the services under test over an in-memory domain. */
export function makeServices({ workspaceRoot = makeTempDir(), packageDir = REPO_ROOT, seed } = {}) {
  const domain = createMemoryDomain()
  const store = createStore({ domain })
  const review = createReview({ store, now: () => '2026-11-30T00:00:00Z' })
  const config = {
    workspaceRoot,
    packageDir,
    pythonPath: 'python-missing-for-tests',
    timeoutMs: 5000,
    feedbackThreshold: 2,
    ocsrEndpointEnv: 'CHEMDATA_OCSR_ENDPOINT',
    ocsrApiKeyEnv: 'CHEMDATA_OCSR_KEY',
  }
  const python = createPython({ config, scriptsDir: join(REPO_ROOT, 'skills', 'chemdata', 'scripts') })
  const feedback = createFeedback({ store, config })
  const exporter = createExporter({ store, review, python, config })
  const services = { domain, store, review, feedback, exporter, python, config, workspaceRoot }
  if (seed) services.seeded = seed
  return services
}

/** A contract-valid human ReviewEvent template. */
export function makeEvent(overrides = {}) {
  const base = {
    schemaVersion: '0.1.0',
    eventId: `evt_${Math.random().toString(36).slice(2, 10)}`,
    paperId: 'p99',
    runId: 'B00-p99-r1',
    reviewRevision: 1,
    target: { kind: 'experiment', id: 'exp_1' },
    action: 'confirm',
    actor: 'human',
    actorId: 'chemist-1',
    elapsedMs: 30_000,
    createdAt: '2026-11-30T00:00:00Z',
  }
  return { ...base, ...overrides }
}
