/**
 * L3 — Reaction catalogue.
 *
 * Two presentations of the same filtered set:
 *  - `grid`: thumbnails, for scanning a scheme page quickly;
 *  - `table`: compact rows, for going through eighty entries.
 * Both keep the grouping (`scheme_label`, falling back to `ungrouped`) and both
 * remember the scroll offset per presentation, so L3 -> L4 -> back returns the
 * reviewer to the exact row they left.
 */
import type { DataAdapter, ReactionQuery } from '../../../../contracts/v2/api'
import type { Reaction, Status } from '../../../../contracts/v2/model'
import { StatusChip, abnormalCount } from '../shell/StatusChip'
import { useAsyncData } from '../shell/useAsyncData'
import type { CatalogView } from '../shell/scrollMemory'
import { rememberScroll, rememberView, useScrollMemory } from '../shell/scrollMemory'
import { ReactionThumb } from './ReactionThumb'

const STATUSES: Status[] = ['pending', 'verified', 'flagged', 'rejected']

function reactionQuery(view: CatalogView): ReactionQuery {
  return {
    cursor: null,
    limit: 200,
    status: view.status === '' ? null : (view.status as Status),
    abnormal_only: view.abnormalOnly,
    scope_label: null,
  }
}

export function groupReactions(reactions: Reaction[]): { group: string; items: Reaction[] }[] {
  const groups = new Map<string, Reaction[]>()
  for (const reaction of reactions) {
    const key = reaction.scheme_label ?? 'ungrouped'
    const bucket = groups.get(key)
    if (bucket) bucket.push(reaction)
    else groups.set(key, [reaction])
  }
  return [...groups.entries()].map(([group, items]) => ({ group, items }))
}

function entryHref(projectId: string, paperId: string, reactionId: string): string {
  return `#/p/${encodeURIComponent(projectId)}/paper/${encodeURIComponent(paperId)}/r/${encodeURIComponent(reactionId)}`
}

export function ReactionCatalog({
  adapter, projectId, paperId, view, onViewChange,
}: {
  adapter: DataAdapter
  projectId: string
  paperId: string
  view: CatalogView
  onViewChange: (next: CatalogView) => void
}) {
  const query = reactionQuery(view)
  const state = useAsyncData(`reactions:${projectId}:${paperId}:${JSON.stringify(query)}`, () =>
    adapter.listReactions({ project_id: projectId, paper_id: paperId }, query))
  const paperState = useAsyncData(`paper:${projectId}:${paperId}`, () =>
    adapter.getPaper({ project_id: projectId, paper_id: paperId }))
  const scrollKey = `reactions:${projectId}:${paperId}:${view.mode}`
  const scrollRef = useScrollMemory<HTMLDivElement>(scrollKey)

  const patch = (changes: Partial<CatalogView>): void => {
    const next = { ...view, ...changes }
    rememberView(`reactions:${projectId}:${paperId}`, next)
    onViewChange(next)
  }

  const reactions = state.data?.items ?? []
  const groups = groupReactions(reactions)
  const leavePosition = (): void => rememberScroll(scrollKey, scrollRef.current?.scrollTop ?? 0)

  return (
    <section className="cx-panel" data-testid="reaction-catalog">
      <header className="cx-section-head">
        <div>
          <h2 className="cx-h2">Entries</h2>
          <p className="cx-muted cx-mono" data-testid="reaction-paper-title">
            {paperState.data?.title ?? paperId}
          </p>
        </div>
        <div className="cx-toolbar" role="group" aria-label="Catalogue view">
          <button
            type="button" className="cx-btn" data-testid="view-grid" aria-pressed={view.mode === 'grid'}
            onClick={() => patch({ mode: 'grid' })}
          >
            Thumbnails
          </button>
          <button
            type="button" className="cx-btn" data-testid="view-table" aria-pressed={view.mode === 'table'}
            onClick={() => patch({ mode: 'table' })}
          >
            Compact table
          </button>
        </div>
      </header>

      <div className="cx-filters" role="group" aria-label="Entry filters" data-testid="reaction-filters">
        <label className="cx-field cx-field-narrow">
          <span className="cx-label">Status</span>
          <select
            className="cx-input" data-testid="filter-reaction-status" value={view.status}
            onChange={(event) => patch({ status: event.target.value })}
          >
            <option value="">any</option>
            {STATUSES.map((status) => <option key={status} value={status}>{status}</option>)}
          </select>
        </label>
        <label className="cx-check">
          <input
            type="checkbox" data-testid="filter-abnormal" checked={view.abnormalOnly}
            onChange={(event) => patch({ abnormalOnly: event.target.checked })}
          />
          <span>Abnormal only</span>
        </label>
        <span className="cx-muted" data-testid="reaction-count">{reactions.length} entries</span>
      </div>

      <div className="cx-scroll" ref={scrollRef} data-testid="reaction-scroll">
        {state.status === 'loading' ? <p className="cx-muted">Loading entries…</p> : null}
        {state.status === 'error' ? (
          <div className="cx-error" role="alert">
            <p>Could not read entries: {state.error}</p>
            <button type="button" className="cx-btn" onClick={state.reload}>Retry</button>
          </div>
        ) : null}
        {state.status === 'ready' && reactions.length === 0 ? (
          <p className="cx-muted" data-testid="reaction-empty">No entry matches these filters.</p>
        ) : null}

        {view.mode === 'grid'
          ? groups.map(({ group, items }) => (
            <div className="cx-group" key={group} data-testid="reaction-group">
              <h3 className="cx-h3">{group}</h3>
              <ul className="cx-grid">
                {items.map((reaction) => (
                  <li key={reaction.reaction_id}>
                    <a
                      className="cx-entry-card" data-testid="reaction-item" data-reaction-id={reaction.reaction_id}
                      href={entryHref(projectId, paperId, reaction.reaction_id)} onClick={leavePosition}
                    >
                      <ReactionThumb adapter={adapter} reaction={reaction} />
                      <span className="cx-entry-line">
                        <span className="cx-entry-label">{reaction.entry_label}</span>
                        <StatusChip status={reaction.status} testId="reaction-status" />
                        <span className="cx-muted">{abnormalCount(reaction)} flags</span>
                      </span>
                    </a>
                  </li>
                ))}
              </ul>
            </div>
          ))
          : (
            <table className="cx-table" data-testid="reaction-table">
              <thead>
                <tr>
                  <th scope="col">Entry</th>
                  <th scope="col">Status</th>
                  <th scope="col">Flags</th>
                  <th scope="col">Version</th>
                  <th scope="col">Updated</th>
                </tr>
              </thead>
              <tbody>
                {groups.map(({ group, items }) => [
                  <tr className="cx-group-row" key={`group-${group}`}>
                    <th scope="colgroup" colSpan={5}>{group}</th>
                  </tr>,
                  ...items.map((reaction) => (
                    <tr key={reaction.reaction_id} data-testid="reaction-row">
                      <td>
                        <a
                          href={entryHref(projectId, paperId, reaction.reaction_id)}
                          data-testid="reaction-row-link" onClick={leavePosition}
                        >
                          {reaction.entry_label}
                        </a>
                      </td>
                      <td><StatusChip status={reaction.status} /></td>
                      <td>{abnormalCount(reaction)}</td>
                      <td>{reaction.version}</td>
                      <td className="cx-mono cn-nowrap">{reaction.updated_at}</td>
                    </tr>
                  )),
                ])}
              </tbody>
            </table>
          )}
      </div>
    </section>
  )
}
