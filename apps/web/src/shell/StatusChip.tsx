/**
 * Status + abnormality chips shared by the three catalogue levels and the deck.
 *
 * The four frozen statuses (`pending | verified | flagged | rejected`) are the
 * only vocabulary the wire has, so the UI never invents a fifth label.
 */
import type { Counts, Status } from '../../../../contracts/v2/model'
import { t, useLang } from '../i18n'

/** The frozen status values; the wire vocabulary, not UI text. */
export const STATUSES: Status[] = ['pending', 'verified', 'flagged', 'rejected']

/**
 * Display label of a status in the current language. English is the wire value
 * itself, so the frozen tests keep asserting on `pending`, `verified`, …
 */
export function statusLabel(status: Status): string {
  switch (status) {
    case 'pending':
      return t('pending')
    case 'verified':
      return t('verified')
    case 'flagged':
      return t('flagged')
    case 'rejected':
      return t('rejected')
  }
}

export function StatusChip({ status, testId }: { status: Status; testId?: string }) {
  useLang() // re-render on language change
  return (
    <span className={`cx-chip cx-chip-${status}`} data-status={status} data-testid={testId}>
      {statusLabel(status)}
    </span>
  )
}

/** `12 entries · 6 pending · 3 verified` … null counts stay silent. */
export function CountsLine({ counts, testId }: { counts: Counts; testId?: string }) {
  useLang() // re-render on language change
  const parts = [
    t('{n} entries', { n: counts.reactions }),
    counts.pending > 0 ? t('{n} pending', { n: counts.pending }) : null,
    counts.verified > 0 ? t('{n} verified', { n: counts.verified }) : null,
    counts.flagged > 0 ? t('{n} flagged', { n: counts.flagged }) : null,
    counts.rejected > 0 ? t('{n} rejected', { n: counts.rejected }) : null,
  ].filter((part): part is string => part !== null)
  return (
    <span className="cx-counts" data-testid={testId}>
      {parts.join(' · ')}
    </span>
  )
}

/** Abnormality = machine flags plus any check that demands a fix. */
export function abnormalCount(reaction: {
  auto_flags: { severity: string }[]
  checks: Record<string, { result: string }>
}): number {
  const failing = Object.values(reaction.checks).filter((check) => check.result === 'needs_fix').length
  return reaction.auto_flags.length + failing
}
