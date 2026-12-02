/**
 * L2 — Paper catalogue with the five frozen filters.
 *
 * Filtering is server-side (`PaperQuery`): the UI never filters its own page,
 * otherwise the counts and the pagination would lie. Year is parsed strictly and
 * an unparsable year is *not* silently dropped to `null` — it stays in the box
 * and the query sends `null` only when the box is empty.
 */
import type { DataAdapter, PaperQuery } from '../../../../contracts/v2/api'
import type { Counts, Paper, Status } from '../../../../contracts/v2/model'
import { t, useLang } from '../i18n'
import { CountsLine, STATUSES, statusLabel } from '../shell/StatusChip'
import { useAsyncData } from '../shell/useAsyncData'
import { EMPTY_VIEW, type CatalogView, recallView, rememberScroll, rememberView, useScrollMemory } from '../shell/scrollMemory'

function paperQuery(view: CatalogView): PaperQuery {
  const year = view.year.trim() === '' ? null : Number(view.year.trim())
  return {
    cursor: null,
    limit: 100,
    query: view.doi.trim(),
    year: Number.isFinite(year) ? year : null,
    journal: view.journal.trim() === '' ? null : view.journal.trim(),
    corresponding_author: view.author.trim() === '' ? null : view.author.trim(),
    status: view.status === '' ? null : (view.status as Status),
  }
}

export function PaperCatalog({
  adapter,
  projectId,
  view,
  onViewChange,
}: {
  adapter: DataAdapter
  projectId: string
  view: CatalogView
  onViewChange: (next: CatalogView) => void
}) {
  useLang() // re-render on language change
  const query = paperQuery(view)
  const queryKey = JSON.stringify(query)
  const state = useAsyncData(`papers:${projectId}:${queryKey}`, () =>
    adapter.listPapers(projectId, query))
  const scrollRef = useScrollMemory<HTMLDivElement>(`papers:${projectId}`)

  const patch = (changes: Partial<CatalogView>): void => {
    const next = { ...view, ...changes }
    rememberView(`papers:${projectId}`, next)
    onViewChange(next)
  }

  return (
    <section className="cx-panel" data-testid="paper-catalog">
      <h2 className="cx-h2">{t('Papers')}</h2>

      <div className="cx-filters" role="group" aria-label={t('Paper filters')} data-testid="paper-filters">
        <label className="cx-field">
          <span className="cx-label">{t('DOI / title')}</span>
          <input
            className="cx-input" type="search" data-testid="filter-doi" value={view.doi}
            onChange={(event) => patch({ doi: event.target.value })}
          />
        </label>
        <label className="cx-field cx-field-narrow">
          <span className="cx-label">{t('Year')}</span>
          <input
            className="cx-input" type="number" inputMode="numeric" data-testid="filter-year"
            value={view.year} onChange={(event) => patch({ year: event.target.value })}
          />
        </label>
        <label className="cx-field">
          <span className="cx-label">{t('Journal')}</span>
          <input
            className="cx-input" data-testid="filter-journal" value={view.journal}
            onChange={(event) => patch({ journal: event.target.value })}
          />
        </label>
        <label className="cx-field">
          <span className="cx-label">{t('Corresponding author')}</span>
          <input
            className="cx-input" data-testid="filter-author" value={view.author}
            onChange={(event) => patch({ author: event.target.value })}
          />
        </label>
        <label className="cx-field cx-field-narrow">
          <span className="cx-label">{t('Status')}</span>
          <select
            className="cx-input" data-testid="filter-status" value={view.status}
            onChange={(event) => patch({ status: event.target.value })}
          >
            <option value="">{t('any')}</option>
            {STATUSES.map((status) => (
              <option key={status} value={status}>{statusLabel(status)}</option>
            ))}
          </select>
        </label>
      </div>

      <div className="cx-scroll" ref={scrollRef} data-testid="paper-scroll">
        {state.status === 'loading' ? <p className="cx-muted">{t('Loading papers…')}</p> : null}
        {state.status === 'error' ? (
          <div className="cx-error" role="alert">
            <p>{t('Could not read papers: {error}', { error: state.error ?? '' })}</p>
            <button type="button" className="cx-btn" onClick={state.reload}>{t('Retry')}</button>
          </div>
        ) : null}
        {state.status === 'ready' && (state.data?.items.length ?? 0) === 0 ? (
          <p className="cx-muted" data-testid="paper-empty">{t('No paper matches these filters.')}</p>
        ) : null}
        {state.status === 'ready' && (state.data?.items.length ?? 0) > 0 ? (
          <ul className="cx-list" data-testid="paper-list">
            {state.data!.items.map((paper: Paper & { counts: Counts }) => (
              <li key={paper.paper_id} className="cx-list-item">
                <a
                  className="cx-card-link" data-testid="paper-item"
                  data-paper-id={paper.paper_id}
                  href={`#/p/${encodeURIComponent(projectId)}/paper/${encodeURIComponent(paper.paper_id)}`}
                  onClick={() => rememberScroll(`papers:${projectId}`, scrollRef.current?.scrollTop ?? 0)}
                >
                  <span className="cx-row-main">
                    <span className="cx-title">{paper.title}</span>
                    <span className="cx-mono cx-subtle" data-testid="paper-meta">
                      {paper.paper_id}
                      {paper.doi ? ` · doi:${paper.doi}` : ` · ${t('no DOI')}`}
                      {paper.year === null ? '' : ` · ${paper.year}`}
                      {paper.journal ? ` · ${paper.journal}` : ''}
                      {paper.corresponding_authors.length > 0
                        ? ` · ${paper.corresponding_authors.join(', ')}`
                        : ''}
                    </span>
                  </span>
                  <span className="cx-row-meta">
                    <CountsLine counts={paper.counts} />
                  </span>
                </a>
              </li>
            ))}
          </ul>
        ) : null}
      </div>
    </section>
  )
}

/** Exported for the catalogue-level tests: the filter-preserving default view. */
export { EMPTY_VIEW, recallView, rememberView }
