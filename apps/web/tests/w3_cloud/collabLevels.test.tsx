/**
 * W3-B unit gate 3 閳?collaboration levels, lease UX, patch hand-back, outage.
 *
 * The whole four-level workbench is mounted against the contract-level stub, so
 * these assertions exercise the *real* deck/card/evidence components from W1-B on
 * the cloud adapter: L1 progress, L2 lease roster, L4 "you hold" + TTL, the 423
 * read-only state (browsing and evidence still work, no modal), the patch summary
 * and the chemistry-proxy retry that must not lose the editor draft.
 */
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import type { RenderRequest } from '../../../../contracts/v2/model'
import { editorDraftKey, saveEditorDraft } from '../../src/editor/draft'
import { CloudAdapter } from '../../src/adapters/cloud/CloudAdapter'
import { startStubServer, type StubServer } from './stubServer'
import { actorFetch, mountCloudWorkbench } from './cloudHarness'
import { PAPER_A, REVIEWER_A, REVIEWER_B, resetStubStore } from './stubSeed'

let server: StubServer

beforeAll(async () => {
  server = await startStubServer()
})

afterAll(async () => {
  await server.close()
})

beforeEach(async () => {
  // The previous test's deck released its lease one macrotask after unmount
  // (useClaim defers the final release); flush it before resetting the store.
  await new Promise((resolve) => setTimeout(resolve, 0))
  resetStubStore(server.store)
  window.sessionStorage.clear()
})

afterEach(() => {
  window.location.hash = ''
})

const ENTRY = 'rx.proj_public_demo.p05.B02%2Dp05%2Dr1.exp_10'

function deckHash(): string {
  return `#/p/proj_public_demo/paper/${PAPER_A}/r/${encodeURIComponent(ENTRY)}`
}

function paperHash(): string {
  return `#/p/proj_public_demo/paper/${PAPER_A}`
}

async function holdPaper(actor: string): Promise<void> {
  const cloud = new CloudAdapter({ baseUrl: server.baseUrl, fetchImpl: actorFetch(actor) })
  await cloud.acquireClaim({ project_id: 'proj_public_demo', paper_id: PAPER_A })
}

describe('collaboration levels', () => {
  it('the root route opens the first paper and retains project progress', async () => {
    mountCloudWorkbench(server, REVIEWER_A, '#/')
    const progress = await screen.findByTestId('collab-progress')
    expect(progress.textContent).toContain('12 pending')
    expect(progress.textContent).toContain('0 verified')
    expect(progress.textContent).toContain('0 reviewers')
    await waitFor(() => expect(screen.getByTestId('collab-level').textContent).toContain('L2'))
  })

  it('L2 lists who holds each paper', async () => {
    await holdPaper(REVIEWER_B)
    mountCloudWorkbench(server, REVIEWER_A, paperHash())
    const leases = await screen.findByTestId('collab-leases')
    expect(leases.textContent).toContain('Reviewer B (cloud)')
    expect(screen.getByTestId(`collab-paper-${PAPER_A}`)).toHaveAttribute('data-lease-state', 'held_by_other')
  })

  it('L4 shows "you hold" with a TTL that counts down', async () => {
    let now = Date.now()
    mountCloudWorkbench(server, REVIEWER_A, deckHash(), { now: () => now })
    const lease = await screen.findByTestId('collab-lease')
    await waitFor(() => expect(lease).toHaveAttribute('data-lease-status', 'held'))
    expect(screen.getByTestId('collab-lease-label').textContent).toContain('you hold this paper')
    const first = Number(screen.getByTestId('collab-ttl').textContent?.replace(/\D/g, ''))
    expect(first).toBeGreaterThan(100)

    now += 5000
    await waitFor(() => {
      const current = Number(screen.getByTestId('collab-ttl').textContent?.replace(/\D/g, ''))
      expect(current).toBeLessThanOrEqual(first - 5)
    })
  })

  it('a 423 keeps the card browsable in read-only mode, without any modal', async () => {
    await holdPaper(REVIEWER_A)
    mountCloudWorkbench(server, REVIEWER_B, deckHash())

    // The deck is fully rendered: entry, fields and evidence are still readable.
    expect((await screen.findByTestId('deck-entry')).textContent).toContain('Entry')
    expect(screen.getByTestId('evidence-panel')).toBeInTheDocument()
    expect(screen.getByTestId('deck-split')).toBeInTheDocument()

    // Read-only: the decision bar is disabled and the collaboration bar says why.
    await waitFor(() => expect(screen.getByTestId('deck-verify')).toBeDisabled())
    await waitFor(() => expect(screen.getByTestId('collab-lease')).toHaveAttribute('data-lease-status', 'other'))
    expect(screen.getByTestId('collab-lease-label').textContent).toContain('read-only')
    // No error dialog was opened for a busy lease.
    expect(document.querySelector('[role="dialog"]')).toBeNull()
    expect(screen.getByTestId('deck-claim-lost')).toBeInTheDocument()
  })

  it('downloads a patch with its event count, publication and export time', async () => {
    mountCloudWorkbench(server, REVIEWER_A, paperHash())
    const button = await screen.findByTestId('patch-download')
    await userEvent.click(button)
    const summary = await screen.findByTestId('patch-summary')
    expect(summary.textContent).toContain('0 events')
    expect(summary.textContent).toContain('pub_demo_20261201')
    expect(summary.textContent).toMatch(/exported \d{4}-\d{2}-\d{2}/)
    expect(screen.getByTestId('patch-save')).toBeInTheDocument()
  })

  it('a chemistry outage keeps the editor draft and retries the operation', async () => {
    const reactionId = decodedEntry()
    saveEditorDraft(window.sessionStorage, reactionId, {
      block: 'M  V30 BEGIN CTAB\nM  V30 END CTAB',
      smiles: 'CCO',
      participantId: 'p1',
      expectedVersion: 1,
      source: 'editor',
      savedAt: new Date().toISOString(),
    })
    server.store.chemistry = 'down'

    const mounted = mountCloudWorkbench(server, REVIEWER_A, deckHash())
    // The p05 demo entries carry no drawable structure (W1-B 搂6), so the outage is
    // exercised through the same adapter gate the figure/editor use.
    await mounted.cloud.render(renderRequest()).catch(() => undefined)
    const outage = await screen.findByTestId('chemistry-outage')
    expect(outage.textContent).toContain('chemistry service unavailable')
    expect(window.sessionStorage.getItem(editorDraftKey(reactionId, 'p1'))).not.toBeNull()

    server.store.chemistry = 'up'
    await userEvent.click(screen.getByTestId('chemistry-retry-button'))
    await waitFor(() => expect(screen.queryByTestId('chemistry-outage')).toBeNull())
    // The retry replayed the render; the unsaved drawing is still there.
    expect(window.sessionStorage.getItem(editorDraftKey(reactionId, 'p1'))).not.toBeNull()
  })
})

/** Minimal `RenderRequest` for the outage path (the gate never reaches the wire). */
function renderRequest(): RenderRequest {
  return {
    project_id: 'proj_public_demo',
    paper_id: PAPER_A,
    structure: {
      molblock_v3000: null, molblock_v2000: null, smiles: 'CCO', canonical_smiles: 'CCO',
      inchi: null, formula: null, mass: null, coordinate_origin: 'none',
      depiction: { basis: 'generated' }, source_crop_id: null,
    },
    alignment: null,
    width: 320,
    height: 160,
  } as unknown as RenderRequest
}

/** Reaction id from the frozen fixture (decoded), used as the editor-draft key. */
function decodedEntry(): string {
  return decodeURIComponent(ENTRY)
}
