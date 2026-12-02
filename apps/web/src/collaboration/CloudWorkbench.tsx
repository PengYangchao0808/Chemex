/**
 * The public workbench: W1-B's four-level UI plus the collaboration layer.
 *
 * The deck itself is **not** re-implemented and not copied — this component mounts
 * `ChemexWorkbench` unchanged with a `CloudAdapter`, so the same card, evidence
 * panel, keyboard/gesture commands, Ketcher slot and OCSR entry run on the public
 * backend. Additions sit around it: the collaboration bar (progress / leases /
 * TTL), the explicit 409 comparison, the chemistry-outage retry and the patch
 * download.
 *
 * `deckEpoch` is the only thing that remounts the deck, and only an explicit user
 * action bumps it (reload this card / discard a conflicting draft). A live
 * `resync` refreshes the snapshot and never touches the card, the draft or the
 * zoom — that is the §3.3 rule 5 requirement implemented where it can be observed.
 */
import { useCallback, useMemo } from 'react'

import { ChemexWorkbench } from '../shell/ChemexWorkbench'
import { routeKey } from '../shell/router'
import type { EditorSlot } from '../deck/editorSlot'
import type { PatchDownload } from '../adapters/cloud/patch'
import type { CloudAdapter } from '../adapters/cloud/CloudAdapter'
import { createCloudEditorSlot } from './cloudEditorSlot'
import { ChemistryRetryBanner, CollaborationBar, ConflictCompare } from './panels'
import { useCollaboration } from './useCollaboration'
import './cloud.css'

export interface CloudWorkbenchProps {
  adapter: CloudAdapter
  /** Override the editor slot (the default is W2-B Ketcher over the cloud adapter). */
  editorSlot?: EditorSlot
  title?: string
  /** Countdown tick for the lease TTL; tests shorten it. */
  tickMs?: number
  /** Draft storage for the 409 comparison; defaults to `sessionStorage`. */
  storage?: Storage | null
  /** Observe the patch the reviewer asked to download (used by tests/hosts). */
  onPatchDownload?: (download: PatchDownload) => void
}

export function CloudWorkbench({
  adapter, editorSlot, title = 'ChemEx v0.2.0 · public review', tickMs, storage, onPatchDownload,
}: CloudWorkbenchProps) {
  const model = useCollaboration(adapter, tickMs === undefined ? {} : { tickMs })

  // One Ketcher slot per adapter: reopening the editor must not remount Ketcher,
  // and the W2-B draft storage keeps an unsaved drawing across a proxy outage.
  const cloudEditor = useMemo(
    () => (editorSlot ? null : createCloudEditorSlot(adapter, { onCommitted: () => model.reloadCard() })),
    [adapter, editorSlot, model.reloadCard],
  )
  const slot: EditorSlot | undefined = editorSlot ?? cloudEditor?.editorSlot

  const downloadPatch = useCallback(
    (download: PatchDownload) => onPatchDownload?.(download),
    [onPatchDownload],
  )

  return (
    <div
      className="cx-cloud" data-testid="cloud-workbench"
      data-cloud-route={routeKey(model.route)} data-cloud-lease={model.lease.status}
      data-cloud-live={model.live.status}
    >
      <CollaborationBar model={model} onDownloadPatch={downloadPatch} />
      <ConflictCompare
        model={model} cloud={adapter} storage={storage} onResolved={() => undefined}
      />
      <ChemistryRetryBanner model={model} cloud={adapter} />
      <ChemexWorkbench key={model.deckEpoch} adapter={adapter} editorSlot={slot} title={title} />
    </div>
  )
}
