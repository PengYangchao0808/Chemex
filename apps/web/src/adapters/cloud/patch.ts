/**
 * Paper-level incremental patch handed back to the local workspace (§3.3 `GET R/patch`).
 *
 * The public side only *exports* the patch; applying it is the local CLI's job
 * (W3-C `apply-patch`). The UI therefore has to say three things before the file
 * leaves the browser: how many review events it carries, which publication it
 * belongs to, and when it was exported. A patch with a mismatched snapshot hash
 * is still downloadable — the UI names the hash so the local import can reject it
 * rather than the browser pretending it is compatible.
 */
import type { Id, ISOTime, Patch } from '../../../../../contracts/v2/model'
import { t } from '../../i18n'

export interface PatchSummary {
  patch_id: Id
  paper_id: Id
  /** Publication this patch is diffed against (`publication_id` in §3.2). */
  publication_id: Id
  /** Number of review events the local workspace has to replay. */
  events: number
  exported_at: ISOTime
  /** Snapshot the patch was computed from; the importer re-checks it. */
  paper_snapshot_sha256: string
}

/** Stable, sortable filename the reviewer hands to `chemex_local apply-patch`. */
export function patchFilename(patch: Patch): string {
  const exported = patch.exported_at.replace(/[:.]/g, '-')
  return `chemex.patch.${patch.paper_id}.${patch.publication_id}.${exported}.json`
}

export function summarizePatch(patch: Patch): PatchSummary {
  return {
    patch_id: patch.patch_id,
    paper_id: patch.paper_id,
    publication_id: patch.publication_id,
    events: Array.isArray(patch.events) ? patch.events.length : 0,
    exported_at: patch.exported_at,
    paper_snapshot_sha256: patch.paper_snapshot_sha256,
  }
}

/** Browser download seam; injectable so a test does not need an object URL. */
export interface DownloadEnvironment {
  createObjectURL(blob: Blob): string
  revokeObjectURL(url: string): void
  /** Returns the created anchor; `null` when no DOM is available (jsdom welding). */
  openAnchor(url: string, filename: string): void
}

function defaultEnvironment(): DownloadEnvironment {
  return {
    createObjectURL: (blob) => URL.createObjectURL(blob),
    revokeObjectURL: (url) => URL.revokeObjectURL(url),
    openAnchor: (url, filename) => {
      const anchor = document.createElement('a')
      anchor.href = url
      anchor.download = filename
      anchor.rel = 'noopener'
      document.body.appendChild(anchor)
      anchor.click()
      anchor.remove()
    },
  }
}

export interface PatchDownload {
  patch: Patch
  summary: PatchSummary
  filename: string
  /** The exact bytes written by `download()`. */
  blob: Blob
  /** Trigger the browser download; safe to call once per user action. */
  download(): Promise<void>
}

export function createPatchDownload(
  patch: Patch,
  environment: DownloadEnvironment = defaultEnvironment(),
): PatchDownload {
  const summary = summarizePatch(patch)
  const filename = patchFilename(patch)
  const blob = new Blob([JSON.stringify(patch)], { type: 'application/json' })
  return {
    patch,
    summary,
    filename,
    blob,
    async download(): Promise<void> {
      const url = environment.createObjectURL(blob)
      try {
        environment.openAnchor(url, filename)
      } finally {
        environment.revokeObjectURL(url)
      }
    },
  }
}

/** One-line headline for the collaboration panel ("3 events · pub_… · exported …"). */
export function describePatch(summary: PatchSummary): string {
  const exported = summary.exported_at.replace('T', ' ').replace(/\.\d{3}Z$/, 'Z')
  const events = summary.events === 1
    ? t('{n} event', { n: summary.events })
    : t('{n} events', { n: summary.events })
  return t('{events} · publication {id} · exported {at}', { events, id: summary.publication_id, at: exported })
}
