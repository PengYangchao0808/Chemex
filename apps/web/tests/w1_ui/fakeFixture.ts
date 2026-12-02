/**
 * Fixture loader for the W1-B contract fake.
 *
 * Content policy (this file must stay honest):
 * - `p05` (project `proj_public_demo`) is the real migrated six-entry package:
 *   seed-row evidence, `unresolved` structures, hashes intact.
 * - `proj_synthetic` papers come from the other three frozen reaction fixtures:
 *   `stereo` (page anchors + resolved molblocks), `quantified-yields`
 *   (seed-row and `unresolved` anchors) and `synthetic-main-si` (page anchors
 *   with a main and an SI source). They are synthetic *by name* in the contract;
 *   nothing here is edited, only re-typed.
 * - `p06` / `p07` carry **no reactions**: the frozen fixtures have no DOI, year,
 *   journal or corresponding author values, so L2 filtering needs at least two
 *   rows that differ. They are marked in `title` as synthetic filter fixtures.
 *
 * Only the reactions are loaded from disk; `Paper` metadata for the three
 * `proj_synthetic` papers is minimal (no DOI/journal/year in the fixtures) and
 * is therefore left null instead of being invented.
 */
import type {
  Counts, Paper, Project, Reaction, ReactionFile, Source,
} from '../../../../contracts/v2/model'
import rawPaper from '../../../../contracts/v2/fixtures/p05.paper.json'
import rawMainSi from '../../../../contracts/v2/fixtures/synthetic-main-si.reactions.json'
import rawP05 from '../../../../contracts/v2/fixtures/p05.reactions.json'
import rawQuantified from '../../../../contracts/v2/fixtures/quantified-yields.reactions.json'
import rawStereo from '../../../../contracts/v2/fixtures/stereo.reactions.json'

/** Project holding the migrated p05 demo paper. */
export const DEMO_PROJECT_ID = 'proj_public_demo'
/** Project holding the three synthetic-fixture papers. */
export const SYNTHETIC_PROJECT_ID = 'proj_synthetic'

export const P05_PAPER = rawPaper as unknown as Paper

const REACTION_FILES = [rawP05, rawStereo, rawQuantified, rawMainSi] as unknown as ReactionFile[]

/** Deep clone so a test can mutate its own store without touching the JSON import. */
export function clone<T>(value: T): T {
  return structuredClone(value)
}

function sourcesOf(file: ReactionFile, title: string): Source[] {
  const seen = new Map<string, Source>()
  for (const reaction of file.reactions) {
    for (const evidence of reaction.evidence) {
      if (!evidence.source_id || seen.has(evidence.source_id)) continue
      seen.set(evidence.source_id, {
        source_id: evidence.source_id,
        kind: evidence.anchor.kind === 'page' ? 'main' : 'workbook',
        label: `${title} · ${evidence.source_id}`,
        sha256: null,
        media_id: null,
        page_count: 20,
      })
    }
  }
  return [...seen.values()]
}

function fixturePaper(file: ReactionFile, paperId: string, title: string): Paper {
  return {
    project_id: file.project_id,
    paper_id: paperId,
    schema_version: '2.0.0',
    title,
    doi: null,
    journal: null,
    year: null,
    corresponding_authors: [],
    sources: sourcesOf(file, title),
    templates: [],
  }
}

function filterPaper(fields: Partial<Paper> & { paper_id: string }): Paper {
  return {
    ...clone(P05_PAPER),
    title: `Synthetic filter fixture ${fields.paper_id.toUpperCase()} (no chemical content)`,
    sources: [{
      source_id: 'src_main_synthetic',
      kind: 'main',
      label: `synthetic/${fields.paper_id}.pdf`,
      sha256: null,
      media_id: null,
      page_count: 12,
    }],
    templates: [],
    ...fields,
  }
}

/** Every paper the fake catalogue serves, with its `project_id` filled in. */
export function demoPapers(): Paper[] {
  const stereo = REACTION_FILES.find((file) => file.paper_id === 'paper_stereo_demo')!
  const quantified = REACTION_FILES.find((file) => file.paper_id === 'paper_quant_yields')!
  const mainSi = REACTION_FILES.find((file) => file.paper_id === 'paper_synthetic_main_si_01')!
  return [
    clone(P05_PAPER),
    filterPaper({
      paper_id: 'p06',
      doi: '10.1000/demo.0006',
      year: 2024,
      journal: 'Journal of Demonstrative Chemistry',
      corresponding_authors: ['Ada Lovelace'],
    }),
    filterPaper({
      paper_id: 'p07',
      doi: '10.1000/demo.0007',
      year: 2021,
      journal: 'Organic Demonstrations',
      corresponding_authors: ['Grace Hopper', 'Ada Lovelace'],
    }),
    fixturePaper(stereo, 'paper_stereo_demo', 'Contract fixture: stereo scheme (resolved molblocks)'),
    fixturePaper(quantified, 'paper_quant_yields', 'Contract fixture: quantified yields (seed rows)'),
    fixturePaper(mainSi, 'paper_synthetic_main_si_01', 'Contract fixture: main + SI page anchors'),
  ]
}

/** All six p05 entries plus the seven `proj_synthetic` entries. */
export function demoReactions(): Reaction[] {
  return REACTION_FILES.flatMap((file) => clone(file.reactions))
}

/** `seq` that the fake starts projecting from; every commit increments it. */
export const DEMO_SEQ = Math.max(...REACTION_FILES.map((file) => file.seq))

/** Deterministic counts for a set of reactions. */
export function countReactions(reactions: Reaction[]): Counts {
  const counts: Counts = {
    papers: 0,
    reactions: reactions.length,
    pending: 0,
    verified: 0,
    flagged: 0,
    rejected: 0,
  }
  for (const reaction of reactions) counts[reaction.status] += 1
  return counts
}

/** Project row returned by the fake catalogue. */
export function demoProject(
  projectId: string,
  title: string,
  papers: Paper[],
  reactions: Reaction[],
): Project & { counts: Counts } {
  return {
    schema_version: '2.0.0',
    project_id: projectId,
    title,
    description:
      projectId === DEMO_PROJECT_ID
        ? 'Contract-fixture project: the six migrated p05 entries plus two synthetic papers used only to exercise catalogue filters.'
        : 'Contract-fixture project: the stereo, quantified-yield and main/SI papers from contracts/v2/fixtures.',
    created_at: '2026-12-01T00:00:00Z',
    counts: { ...countReactions(reactions), papers: papers.length },
  }
}
