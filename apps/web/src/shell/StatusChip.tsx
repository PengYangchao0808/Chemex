/**
 * Status + abnormality chips shared by the three catalogue levels and the deck.
 *
 * The four frozen statuses (`pending | verified | flagged | rejected`) are the
 * only vocabulary the wire has, so the UI never invents a fifth label.
 */
import type { Counts, Status } from '../../../../contracts/v2/model'

export const STATUS_LABELS: Record<Status, string> = {
  pending: 'pending',
  verified: 'verified',
  flagged: 'flagged',
  rejected: 'rejected',
}

export function StatusChip({ status, testId }: { status: Status; testId?: string }) {
  return (
    <span className={`cx-chip cx-chip-${status}`} data-status={status} data-testid={testId}>
      {STATUS_LABELS[status]}
    </span>
  )
}

/** `12 entries · 6 pending · 3 verified` … null counts stay silent. */
export function CountsLine({ counts, testId }: { counts: Counts; testId?: string }) {
  const parts = [
    `${counts.reactions} entries`,
    counts.pending > 0 ? `${counts.pending} pending` : null,
    counts.verified > 0 ? `${counts.verified} verified` : null,
    counts.flagged > 0 ? `${counts.flagged} flagged` : null,
    counts.rejected > 0 ? `${counts.rejected} rejected` : null,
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
