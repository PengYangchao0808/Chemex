/** Tabbed evidence, diagnostics and raw payload; only one dimension is visible at a time. */
import { useEffect, useState } from 'react'
import type { Reaction } from '../../../../contracts/v2/model'
import { anchorDetail, anchorLabel, anchorState, hasQuote } from './anchors'
import { t, useLang } from '../i18n'

function quoteEntries(quote: string): [string, string][] | null {
  try {
    const parsed: unknown = JSON.parse(quote)
    if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
      return Object.entries(parsed as Record<string, unknown>).map(([key, value]) => [key, typeof value === 'string' ? value : JSON.stringify(value)])
    }
  } catch { /* Verbatim prose is not JSON and is displayed as a quote. */ }
  return null
}

export function EvidencePanel({ reaction, focusEvidenceIds }: {
  reaction: Reaction
  focusEvidenceIds: string[]
}) {
  useLang()
  const [tab, setTab] = useState<'evidence' | 'flags' | 'raw'>('evidence')
  const focus = new Set(focusEvidenceIds)
  useEffect(() => {
    setTab('evidence')
    if (focusEvidenceIds.length === 0) return
    const timer = window.setTimeout(() => {
      document.querySelector(`[data-evidence-id="${CSS.escape(focusEvidenceIds[0]!)}"]`)?.scrollIntoView({ block: 'nearest' })
    }, 0)
    return () => window.clearTimeout(timer)
  }, [reaction.reaction_id, focusEvidenceIds.join('|')])
  const tabs = ['evidence', 'flags', 'raw'] as const
  return (
    <section id="audit-evidence-panel" className="deck-panel evidence-panel" data-testid="evidence-panel" aria-label={t('Evidence')}>
      <div className="evidence-tabs" role="tablist" aria-label={t('Evidence and diagnostics')} onKeyDown={(event) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return
        event.preventDefault()
        const current = tabs.indexOf(tab)
        const next = event.key === 'Home' ? 0 : event.key === 'End' ? tabs.length - 1 : (current + (event.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length
        setTab(tabs[next]!)
        document.getElementById(`evidence-tab-${tabs[next]}`)?.focus()
      }}>
        <button id="evidence-tab-evidence" type="button" role="tab" aria-controls="evidence-panel-content" aria-selected={tab === 'evidence'} tabIndex={tab === 'evidence' ? 0 : -1} data-testid="tab-evidence" onClick={() => setTab('evidence')}>{t('Evidence & crops')} <span className="ev-count" data-testid="evidence-count">{reaction.evidence.length}</span></button>
        <button id="evidence-tab-flags" type="button" role="tab" aria-controls="flags-panel-content" aria-selected={tab === 'flags'} tabIndex={tab === 'flags' ? 0 : -1} data-testid="tab-flags" onClick={() => setTab('flags')}>{t('Diagnostics')} <span className="ev-count ev-count-flag" data-testid="abnormal-count">{reaction.auto_flags.length}</span></button>
        <button id="evidence-tab-raw" type="button" role="tab" aria-controls="raw-panel-content" aria-selected={tab === 'raw'} tabIndex={tab === 'raw' ? 0 : -1} data-testid="tab-raw" onClick={() => setTab('raw')}>{t('Raw data')}</button>
      </div>

      {tab === 'evidence' ? <div id="evidence-panel-content" className="evidence-tab-body" role="tabpanel" aria-labelledby="evidence-tab-evidence">
        <ul className="evidence-list" data-testid="evidence-list">
          {reaction.evidence.map((evidence) => {
            const state = anchorState(evidence)
            const entries = evidence.quote ? quoteEntries(evidence.quote) : null
            return <li key={evidence.evidence_id} className={`evidence-row evidence-${state}${focus.has(evidence.evidence_id) ? ' evidence-focused' : ''}`}
              data-testid="evidence-item" data-evidence-state={state} data-evidence-id={evidence.evidence_id}>
              <span className="evidence-head"><span className="anchor-badge" data-testid="evidence-anchor">{state}</span>
                <span className="anchor-label" data-testid="evidence-anchor-label">{anchorLabel(evidence)}</span>
                {evidence.entry_label ? <span className="cx-muted">{t('entry {label}', { label: evidence.entry_label })}</span> : null}</span>
              <span className="cx-muted evidence-detail">{anchorDetail(evidence)}</span>
              {entries ? <dl className="evidence-kv">{entries.map(([key, value]) => <div key={key}><dt>{key}</dt><dd>{value}</dd></div>)}</dl>
                : hasQuote(evidence) ? <blockquote className="evidence-quote" data-testid="evidence-quote">{evidence.quote}</blockquote>
                  : <span className="cx-muted" data-testid="evidence-no-quote">{t('no verbatim quote recorded')}</span>}
            </li>
          })}
          {reaction.evidence.length === 0 ? <li className="cx-muted" data-testid="evidence-empty">{t('This entry has no evidence anchor.')}</li> : null}
        </ul>
        <h3 className="deck-h3">{t('Source crops')}</h3>
        {reaction.source_crops.length === 0 ? <p className="cx-muted" data-testid="crops-empty">{t('No crop recorded — the migrated baseline has workbook seed rows only.')}</p>
          : <ul className="crop-list" data-testid="crop-list">{reaction.source_crops.map((crop) => <li key={crop.crop_id} className="crop-row">
            <span className="cx-mono">{crop.crop_id}</span><span className="cx-muted">{t('page {page} · bbox [{bbox}]', { page: crop.page, bbox: crop.bbox.join(', ') })}</span></li>)}</ul>}
      </div> : null}

      {tab === 'flags' ? <div id="flags-panel-content" className="evidence-tab-body" role="tabpanel" aria-labelledby="evidence-tab-flags">
        {reaction.auto_flags.length === 0 ? <p className="cx-muted" data-testid="flags-empty">{t('No machine flag on this entry.')}</p>
          : <div className="flag-list" data-testid="flag-list">{reaction.auto_flags.map((flag) => <details key={flag.flag_id} className={`flag-row flag-${flag.severity}`} data-severity={flag.severity}>
            <summary><span>{t('Review recommended')}</span><span className="flag-code">{flag.code}</span></summary>
            <p className="flag-message">{flag.message}</p>{flag.field_path ? <span className="cx-mono cx-subtle">{flag.field_path}</span> : null}
          </details>)}</div>}
      </div> : null}

      {tab === 'raw' ? <div id="raw-panel-content" className="evidence-tab-body raw-panel" role="tabpanel" aria-labelledby="evidence-tab-raw">
        <button type="button" className="cx-btn raw-copy" onClick={() => { void navigator.clipboard?.writeText(JSON.stringify(reaction, null, 2)) }}>{t('Copy JSON')}</button>
        <pre className="raw-json">{JSON.stringify(reaction, null, 2)}</pre>
      </div> : null}
    </section>
  )
}
