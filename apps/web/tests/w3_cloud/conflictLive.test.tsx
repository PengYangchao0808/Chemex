/**
 * W3-B unit gate 4 鈥?409 comparison and live resync without losing the card.
 *
 * The 409 case mounts the real deck, lets another commit move the server ahead,
 * then presses Verify: the deck keeps its draft and the collaboration layer opens
 * an explicit local/server comparison. Nothing is auto-overwritten 鈥?the number of
 * committed events is asserted before and after the conflict.
 *
 * The resync case proves 搂3.3 rule 5 where it is observable: the snapshot is
 * re-fetched, the zoom stays at 150 % and the unsubmitted draft is still in
 * storage, i.e. the card was **not** remounted by the live stream.
 */
import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest'

import type { ReviewCommand } from '../../../../contracts/v2/model'
import { CloudAdapter } from '../../src/adapters/cloud/CloudAdapter'
import { draftKey } from '../../src/deck/draft'
import { startStubServer, type StubServer } from './stubServer'
import { actorFetch, mountCloudWorkbench } from './cloudHarness'
import { PAPER_A, REVIEWER_A, resetStubStore } from './stubSeed'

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

/** Commit one verify as the same reviewer on the server, ahead of the open card. */
async function commitAhead(actor: string): Promise<void> {
  const cloud = new CloudAdapter({ baseUrl: server.baseUrl, fetchImpl: actorFetch(actor) })
  const ref = { project_id: 'proj_public_demo', paper_id: PAPER_A }
  const claim = await cloud.acquireClaim(ref)
  const detail = await cloud.getReaction({ ...ref, reaction_id: ENTRY })
  const command: ReviewCommand = {
    project_id: ref.project_id,
    paper_id: ref.paper_id,
    reaction_id: detail.reaction.reaction_id,
    client_op_id: 'ahead-op-1',
    claim_id: claim.claim_id,
    expected_version: detail.reaction.version,
    operation: { kind: 'verify', checks: detail.reaction.checks },
  }
  await cloud.submit(command)
}

async function openDeckAndConflict(): Promise<void> {
  mountCloudWorkbench(server, REVIEWER_A, deckHash())
  await screen.findByTestId('deck-entry')
  await waitFor(() => expect(screen.getByTestId('collab-lease')).toHaveAttribute('data-lease-status', 'held'))
  await commitAhead(REVIEWER_A)
  for (const key of ['structures', 'conditions', 'outcomes', 'provenance']) {
    await userEvent.selectOptions(screen.getByTestId(`check-result-${key}`), 'matched')
    await userEvent.selectOptions(screen.getByTestId(`check-evidence-${key}`), ['ev_row13'])
  }
  await userEvent.click(screen.getByTestId('deck-verify'))
  await screen.findByTestId('conflict-panel')
}

describe('409 路 explicit local/server comparison', () => {
  it('keeps the draft, shows both versions, and writes nothing', async () => {
    await openDeckAndConflict()
    const before = server.store.events.length
    expect(before).toBe(1)

    expect(screen.getByTestId('conflict-local').textContent).toContain('expected_version: 1')
    expect(screen.getByTestId('conflict-local').textContent).toContain('operation: verify')
    expect(screen.getByTestId('conflict-server').textContent).toContain('version: 2')
    // The server image is fetched after the 409; give that read a chance to land.
    await waitFor(() => expect(screen.getByTestId('conflict-server').textContent).toContain('verified'))

    // No overwrite happened behind the reviewer's back.
    expect(server.store.events.length).toBe(1)
    // The deck's own draft (with its client_op_id) is still in storage.
    expect(window.sessionStorage.getItem(draftKey(ENTRY))).not.toBeNull()

    await userEvent.click(screen.getByTestId('conflict-keep'))
    await waitFor(() => expect(screen.queryByTestId('conflict-panel')).toBeNull())
    expect(window.sessionStorage.getItem(draftKey(ENTRY))).not.toBeNull()
  })

  it('re-applies on the server version only after the reviewer asks', async () => {
    await openDeckAndConflict()
    await userEvent.click(screen.getByTestId('conflict-retry'))
    await waitFor(() => expect(server.store.events.length).toBe(2))
    await waitFor(() => expect(screen.queryByTestId('conflict-panel')).toBeNull())
    // A rebased re-apply is a new command against v2, so the entry is now v3.
    await waitFor(() => expect(screen.getByTestId('deck-version').textContent).toBe('v3'))
    // The kept draft is consumed by the successful re-apply.
    expect(window.sessionStorage.getItem(draftKey(ENTRY))).toBeNull()
  })

  it('discarding the local version clears the draft and reloads the server image', async () => {
    await openDeckAndConflict()
    await userEvent.click(screen.getByTestId('conflict-discard'))
    await waitFor(() => expect(screen.queryByTestId('conflict-panel')).toBeNull())
    expect(window.sessionStorage.getItem(draftKey(ENTRY))).toBeNull()
    await waitFor(() => expect(screen.getByTestId('deck-version').textContent).toBe('v2'))
  })
})

describe('live resync 路 snapshot refreshed, card/draft/zoom preserved', () => {
  it('refetches the aggregate but does not remount the deck', async () => {
    const mounted = mountCloudWorkbench(server, REVIEWER_A, deckHash())
    await screen.findByTestId('deck-entry')

    // A reviewer zoomed in and has an unsubmitted draft on this card.
    await userEvent.click(screen.getByTestId('zoom-in'))
    expect(screen.getByTestId('zoom-level').textContent).toBe('150%')
    const reactionId = ENTRY
    window.sessionStorage.setItem(draftKey(reactionId), JSON.stringify({
      reaction_id: reactionId,
      client_op_id: 'kept-op',
      expected_version: 1,
      intent: { kind: 'verify', checks: {} },
      created_at: new Date().toISOString(),
      last_error: 'version conflict',
    }))
    const entryBefore = screen.getByTestId('deck-entry').textContent
    const snapshotReadsBefore = server.store.log
      .filter((call) => call.path.includes('/collaboration')).length

    // The workbench may have re-subscribed while the early effects settled; push
    // the frame to every socket it opened so the assertion cannot race a stale one.
    for (const socket of mounted.hub.sockets) {
      socket.open()
      socket.message({
        project_id: 'proj_public_demo',
        paper_id: PAPER_A,
        seq: 4,
        kind: 'resync',
        reaction_ids: [],
        event_ids: [],
      })
    }

    const notice = await screen.findByTestId('collab-notice')
    expect(notice.textContent).toContain('Live resync')
    expect(screen.getByTestId('collab-live').getAttribute('data-live-status')).toBe('resyncing')

    // The paper snapshot was fetched again...
    await waitFor(() => {
      const reads = server.store.log.filter((call) => call.path.includes('/collaboration')).length
      expect(reads).toBeGreaterThan(snapshotReadsBefore)
    })
    // ...while the card, the draft and the zoom are untouched.
    expect(screen.getByTestId('deck-entry').textContent).toBe(entryBefore)
    expect(screen.getByTestId('zoom-level').textContent).toBe('150%')
    expect(window.sessionStorage.getItem(draftKey(reactionId))).not.toBeNull()

    // The explicit "reload this card" action is what remounts the deck.
    await userEvent.click(screen.getByTestId('collab-reload-card'))
    await waitFor(() => expect(screen.queryByTestId('collab-notice')).toBeNull())
    await waitFor(() => expect(screen.getByTestId('zoom-level').textContent).toBe('100%'))
    expect(window.sessionStorage.getItem(draftKey(reactionId))).not.toBeNull()
  })
})
