/**
 * W1-B contract-fake self-check.
 *
 * The fake is test infrastructure, so its own behaviour has to be pinned: if it
 * silently accepted stale versions or replayed a `client_op_id`, every deck
 * assertion built on top of it would be worthless.
 */
import { describe, expect, it } from 'vitest'
import type { PaperQuery, ReactionQuery } from '../../../../contracts/v2/api'
import type { ReviewCommand } from '../../../../contracts/v2/model'
import {
  DEMO_PROJECT_ID, SYNTHETIC_PROJECT_ID, FakeAdapter, createFakeState, restoreFakeState,
  serializeFakeState,
} from './fakeAdapter'

const PAPER_QUERY: PaperQuery = {
  cursor: null, limit: 50, query: '', year: null, journal: null,
  corresponding_author: null, status: null,
}
const REACTION_QUERY: ReactionQuery = {
  cursor: null, limit: 50, status: null, abnormal_only: false, scope_label: null,
}

function verifyCommand(adapter: FakeAdapter, reactionId: string, opId: string): ReviewCommand {
  const reaction = adapter.state.reactions[reactionId]!
  const claim = adapter.claim!
  return {
    project_id: reaction.project_id,
    paper_id: reaction.paper_id,
    reaction_id: reactionId,
    client_op_id: opId,
    claim_id: claim.claim_id,
    expected_version: reaction.version,
    operation: {
      kind: 'verify',
      checks: {
        structures: { result: 'matched', evidence_ids: [], reason: null },
        conditions: { result: 'matched', evidence_ids: [], reason: null },
        outcomes: { result: 'not_reported', evidence_ids: [], reason: 'n.r.' },
        provenance: { result: 'matched', evidence_ids: [], reason: null },
      },
    },
  }
}

describe('W1-B contract fake', () => {
  it('serves the frozen fixtures: two projects, six papers, thirteen entries', async () => {
    const adapter = new FakeAdapter()
    const projects = await adapter.listProjects({ cursor: null, limit: 10 })
    expect(projects.items.map((project) => project.project_id)).toEqual([
      DEMO_PROJECT_ID, SYNTHETIC_PROJECT_ID,
    ])
    expect(projects.items[0]!.counts.reactions).toBe(6)
    expect(projects.items[0]!.counts.pending).toBe(6)
    expect(projects.items[1]!.counts.reactions).toBe(7)

    const papers = await adapter.listPapers(DEMO_PROJECT_ID, PAPER_QUERY)
    expect(papers.items.map((paper) => paper.paper_id)).toEqual(['p05', 'p06', 'p07'])
    expect(papers.items[0]!.counts.pending).toBe(6)
    expect(papers.items[1]!.counts.reactions).toBe(0)

    const reactions = await adapter.listReactions(
      { project_id: DEMO_PROJECT_ID, paper_id: 'p05' }, REACTION_QUERY,
    )
    expect(reactions.items.map((reaction) => reaction.entry_label)).toEqual([
      '10', '11', '12', '13', '14', '15',
    ])
  })

  it('filters papers by year, journal, DOI text and corresponding author', async () => {
    const adapter = new FakeAdapter()
    const byYear = await adapter.listPapers(DEMO_PROJECT_ID, { ...PAPER_QUERY, year: 2024 })
    expect(byYear.items.map((paper) => paper.paper_id)).toEqual(['p06'])

    const byJournal = await adapter.listPapers(DEMO_PROJECT_ID, {
      ...PAPER_QUERY, journal: 'organic demonstrations',
    })
    expect(byJournal.items.map((paper) => paper.paper_id)).toEqual(['p07'])

    const byDoi = await adapter.listPapers(DEMO_PROJECT_ID, { ...PAPER_QUERY, query: '10.1000/demo.0007' })
    expect(byDoi.items.map((paper) => paper.paper_id)).toEqual(['p07'])

    const byAuthor = await adapter.listPapers(DEMO_PROJECT_ID, {
      ...PAPER_QUERY, corresponding_author: 'lovelace',
    })
    expect(byAuthor.items.map((paper) => paper.paper_id)).toEqual(['p06', 'p07'])
  })

  it('filters reactions by status and by abnormalities', async () => {
    const adapter = new FakeAdapter()
    const ref = { project_id: DEMO_PROJECT_ID, paper_id: 'p05' }
    const abnormal = await adapter.listReactions(ref, { ...REACTION_QUERY, abnormal_only: true })
    expect(abnormal.items).toHaveLength(6)

    const verified = await adapter.listReactions(ref, { ...REACTION_QUERY, status: 'verified' })
    expect(verified.items).toHaveLength(0)

    await adapter.acquireClaim(ref)
    await adapter.submit(verifyCommand(adapter, adapter.reactionsOf('p05')[0]!.reaction_id, 'op-filter'))
    const afterVerify = await adapter.listReactions(ref, { ...REACTION_QUERY, status: 'verified' })
    expect(afterVerify.items).toHaveLength(1)
  })

  it('commits a verify once, bumps the version and replays the same client_op_id', async () => {
    const adapter = new FakeAdapter()
    await adapter.acquireClaim({ project_id: DEMO_PROJECT_ID, paper_id: 'p05' })
    const reactionId = adapter.reactionsOf('p05')[0]!.reaction_id

    const ack = await adapter.submit(verifyCommand(adapter, reactionId, 'op-1'))
    expect(ack.event.next_version).toBe(2)
    expect(adapter.state.reactions[reactionId]!.status).toBe('verified')

    const replay = await adapter.submit(verifyCommand(adapter, reactionId, 'op-1'))
    expect(replay.event.event_id).toBe(ack.event.event_id)
    expect(adapter.state.events).toHaveLength(1)
  })

  it('rejects a stale expected_version and a foreign claim instead of guessing', async () => {
    const adapter = new FakeAdapter()
    await adapter.acquireClaim({ project_id: DEMO_PROJECT_ID, paper_id: 'p05' })
    const reactionId = adapter.reactionsOf('p05')[0]!.reaction_id
    await adapter.submit(verifyCommand(adapter, reactionId, 'op-1'))

    const stale = verifyCommand(adapter, reactionId, 'op-2')
    stale.expected_version = 1
    await expect(adapter.submit(stale)).rejects.toMatchObject({
      code: 'version_conflict', currentVersion: 2,
    })

    const foreign = verifyCommand(adapter, reactionId, 'op-3')
    foreign.claim_id = 'claim_from_someone_else'
    await expect(adapter.submit(foreign)).rejects.toMatchObject({ code: 'claim_expired' })
  })

  it('keeps committed state across a serialise/restore cycle (the "refresh" contract)', async () => {
    const first = new FakeAdapter()
    await first.acquireClaim({ project_id: DEMO_PROJECT_ID, paper_id: 'p05' })
    const reactionId = first.reactionsOf('p05')[0]!.reaction_id
    await first.submit(verifyCommand(first, reactionId, 'op-refresh'))

    const restored = new FakeAdapter({ state: restoreFakeState(serializeFakeState(first.state)) })
    const detail = await restored.getReaction({
      project_id: DEMO_PROJECT_ID, paper_id: 'p05', reaction_id: reactionId,
    })
    expect(detail.reaction.status).toBe('verified')
    expect(restored.state.events).toHaveLength(1)
    expect(createFakeState().events).toHaveLength(0)
  })

  it('exposes all three evidence anchor kinds and refuses unimplemented waves', async () => {
    const adapter = new FakeAdapter()
    const kinds = new Set<string>()
    for (const paperId of ['p05', 'paper_quant_yields', 'paper_stereo_demo']) {
      for (const reaction of adapter.reactionsOf(paperId)) {
        for (const evidence of reaction.evidence) kinds.add(evidence.anchor.kind)
      }
    }
    expect([...kinds].sort()).toEqual(['page', 'seed_row', 'unresolved'])
    await expect(adapter.recognize({ kind: 'image', file: new Blob() })).rejects.toMatchObject({
      code: 'provider_unavailable',
    })
  })

  it('renders a white-background SVG for a resolved structure', async () => {
    const adapter = new FakeAdapter()
    const reaction = adapter.reactionsOf('paper_stereo_demo')[0]!
    const mol = reaction.products[0]!.structure.value!
    const rendered = await adapter.render({
      project_id: reaction.project_id, paper_id: reaction.paper_id, structure: mol,
      alignment: null, width: 320, height: 140,
    })
    expect(rendered.svg).toContain('fill="#ffffff"')
    expect(rendered.alignment).toBe('native')
    expect(rendered.depiction.basis).toBe(mol.depiction.basis)
  })
})
