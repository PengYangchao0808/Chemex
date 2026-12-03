/**
 * ChemexWorkbench — a full-width master/detail review shell.
 *
 * Projects, papers and reactions share one workspace: the left rail selects the
 * project and paper, while ReactionCatalog remains visible on the right. The
 * original hash routes are still the source of truth; the two parent routes
 * replace themselves with their first available child so bookmarks and browser
 * history keep working. A deck deep link renders only the deck, never the rail.
 */
import { useEffect, useState } from 'react'
import type { DataAdapter } from '../../../../contracts/v2/api'
import type { Counts, Paper } from '../../../../contracts/v2/model'
import { ReactionCatalog } from '../catalog/ReactionCatalog'
import { AuditDeck } from '../deck/AuditDeck'
import type { EditorSlot } from '../deck/editorSlot'
import { getLang, LANG_NAMES, setLang, t, useLang, type Lang } from '../i18n'
import { Breadcrumbs, type Crumb } from './Breadcrumbs'
import { currentRoute, navigate, routeKey, useHashRoute } from './router'
import { EMPTY_VIEW, recallView, type CatalogView } from './scrollMemory'
import { CountsLine } from './StatusChip'
import { useAsyncData } from './useAsyncData'
import './chemex.css'

/** Context handed to an injected molecule editor (W2-B Ketcher). */
export type { EditorSlotContext } from '../deck/editorSlot'

export interface ChemexWorkbenchProps {
  /** Injected data source: the contract fake in tests, `LocalAdapter` in prod. */
  adapter: DataAdapter
  /** Focused molecule editor, supplied by the host. */
  editorSlot?: EditorSlot
  /** Shown instead of a session line when the session cannot be read. */
  title?: string
}

const EMPTY_PAGE = { items: [], next_cursor: null }

function initialSidebarOpen(): boolean {
  return typeof window === 'undefined' || window.innerWidth >= 1024
}

export function ChemexWorkbench({ adapter, editorSlot, title = 'ChemEx v0.2.0' }: ChemexWorkbenchProps) {
  useLang() // re-render on language change
  const route = useHashRoute()
  const session = useAsyncData('session', () => adapter.session())
  const [sidebarOpen, setSidebarOpen] = useState(initialSidebarOpen)

  const projects = useAsyncData(`workbench-projects:${route.kind === 'deck' ? 'inactive' : 'active'}`, () => (
    route.kind === 'deck'
      ? Promise.resolve(EMPTY_PAGE)
      : adapter.listProjects({ cursor: null, limit: 50 })
  ))
  const firstProjectId = projects.data?.items[0]?.project_id ?? ''
  const projectId = route.kind === 'projects' ? firstProjectId : route.projectId
  const papers = useAsyncData(`workbench-papers:${projectId || 'inactive'}`, () => (
    route.kind === 'deck' || !projectId
      ? Promise.resolve(EMPTY_PAGE)
      : adapter.listPapers(projectId, {
        cursor: null, limit: 100, query: '', year: null, journal: null,
        corresponding_author: null, status: null,
      })
  ))
  const firstPaper = papers.data?.items[0]
  // useAsyncData clears on effect; never pair a previous project's paper with
  // the newly selected project during that one render.
  const firstPaperId = firstPaper?.project_id === projectId ? firstPaper.paper_id : ''

  // Parent routes remain valid URLs, but canonicalise to their first child.
  // replace() avoids adding two invisible redirects to browser Back history.
  useEffect(() => {
    if (route.kind === 'projects' && firstProjectId) {
      navigate({ kind: 'papers', projectId: firstProjectId }, { replace: true })
    }
  }, [route.kind, firstProjectId])
  useEffect(() => {
    if (route.kind === 'papers' && papers.status === 'ready' && firstPaperId) {
      navigate({ kind: 'reactions', projectId: route.projectId, paperId: firstPaperId }, { replace: true })
    }
  }, [route.kind, route.kind === 'papers' ? route.projectId : '', papers.status, firstPaperId])

  // Crossing the drawer breakpoint must not leave the desktop rail collapsed.
  useEffect(() => {
    if (typeof window.matchMedia !== 'function') return
    const media = window.matchMedia('(max-width: 1023px)')
    const onChange = (event: MediaQueryListEvent): void => setSidebarOpen(!event.matches)
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [])

  const reactionViewKey = route.kind === 'reactions' ? `reactions:${route.projectId}:${route.paperId}` : ''
  const [reactionView, setReactionView] = useState<CatalogView>(() => recallView(reactionViewKey))
  useEffect(() => {
    setReactionView(reactionViewKey ? recallView(reactionViewKey) : EMPTY_VIEW)
  }, [reactionViewKey])

  const crumbs: Crumb[] = [{ label: t('Projects'), route: { kind: 'projects' } }]
  if (route.kind !== 'projects') crumbs.push({ label: route.projectId, route: { kind: 'papers', projectId: route.projectId } })
  if (route.kind === 'reactions' || route.kind === 'deck') {
    crumbs.push({ label: route.paperId, route: { kind: 'reactions', projectId: route.projectId, paperId: route.paperId } })
  }
  if (route.kind === 'deck') crumbs.push({ label: route.reactionId, route: null })

  const closeDrawer = (): void => {
    if (window.innerWidth < 1024) setSidebarOpen(false)
  }

  return (
    <div className="cx-app" data-testid="chemex-workbench" data-route={routeKey(route)} data-chemex-version="0.2.0">
      <header className="cx-header">
        {route.kind !== 'deck' ? (
          <button
            type="button" className="cx-btn cx-sidebar-toggle" data-testid="sidebar-toggle"
            aria-label={sidebarOpen ? t('Collapse sidebar') : t('Open sidebar')}
            aria-expanded={sidebarOpen} aria-controls="chemex-sidebar"
            onClick={() => setSidebarOpen((open) => !open)}
          >
            <span aria-hidden="true">☰</span>
          </button>
        ) : null}
        <h1 className="cx-h1">{title}</h1>
        <Breadcrumbs crumbs={crumbs} />
        <p className="cx-session" data-testid="workbench-session" data-session-status={session.status}>
          {session.status === 'loading' ? t('Session: connecting…') : null}
          {session.status === 'error' ? t('Session: offline ({error})', { error: session.error ?? '' }) : null}
          {session.status === 'ready' && session.data
            ? t('Session: {mode} · {name} ({id})', {
              mode: session.data.mode, name: session.data.actor.display_name, id: session.data.actor.actor_id,
            })
            : null}
        </p>
        <label className="cx-lang" data-testid="lang-switch-label">
          <span className="cx-lang-label">{t('Language')}</span>
          {' '}
          <select
            className="cx-lang-select"
            data-testid="lang-switch"
            value={getLang()}
            onChange={(event) => setLang(event.target.value as Lang)}
          >
            <option value="zh">{LANG_NAMES.zh}</option>
            <option value="en">{LANG_NAMES.en}</option>
          </select>
        </label>
      </header>

      <main
        className={route.kind === 'deck' ? 'cx-main cx-main-deck' : 'cx-main cx-main-workspace'}
        data-testid="workbench-main"
      >
        {route.kind === 'deck' ? (
          <AuditDeck
            key={routeKey(route)}
            adapter={adapter}
            projectId={route.projectId}
            paperId={route.paperId}
            reactionId={route.reactionId}
            editorSlot={editorSlot}
            onExit={(target) => {
              if (target) window.location.hash = `#${target}`
              else window.location.hash = `#/p/${encodeURIComponent(route.projectId)}/paper/${encodeURIComponent(route.paperId)}`
            }}
          />
        ) : (
          <div className="cx-workspace" data-sidebar-open={sidebarOpen}>
            <button
              type="button" className="cx-sidebar-backdrop" aria-label={t('Close sidebar')}
              onClick={() => setSidebarOpen(false)} tabIndex={sidebarOpen ? 0 : -1}
            />
            <aside className="cx-sidebar" id="chemex-sidebar" aria-label={t('Workspace navigation')}>
              <div className="cx-sidebar-inner">
                <div className="cx-project-picker" data-testid="project-catalog">
                  <label className="cx-label" htmlFor="chemex-project-select">{t('Project')}</label>
                  <select
                    id="chemex-project-select" className="cx-input cx-project-select"
                    data-testid="project-list" value={projectId}
                    disabled={projects.status !== 'ready' || projects.data?.items.length === 0}
                    onChange={(event) => {
                      navigate({ kind: 'papers', projectId: event.target.value })
                      closeDrawer()
                    }}
                  >
                    {projects.data?.items.map((project) => (
                      <option key={project.project_id} value={project.project_id} data-testid="project-item">
                        {project.title} · {t('{n} entries', { n: project.counts.reactions })}
                      </option>
                    ))}
                  </select>
                  {projects.status === 'loading' ? <p className="cx-muted" data-testid="project-loading">{t('Loading projects…')}</p> : null}
                  {projects.status === 'error' ? (
                    <div className="cx-sidebar-error" role="alert" data-testid="project-error">
                      <p>{t('Could not read the project list: {error}', { error: projects.error ?? '' })}</p>
                      <button type="button" className="cx-btn" onClick={projects.reload}>{t('Retry')}</button>
                    </div>
                  ) : null}
                  {projects.status === 'ready' && projects.data?.items.length === 0 ? (
                    <p className="cx-muted" data-testid="project-empty">{t('No projects in this workspace yet.')}</p>
                  ) : null}
                </div>

                <section className="cx-paper-nav" data-testid="paper-catalog" aria-label={t('Papers')}>
                  <div className="cx-sidebar-heading">
                    <h2 className="cx-h2">{t('Papers')}</h2>
                    <span className="cx-muted">{papers.data?.items.length ?? 0}</span>
                  </div>
                  <div className="cx-paper-scroll" data-testid="paper-scroll">
                    {papers.status === 'loading' ? <p className="cx-muted">{t('Loading papers…')}</p> : null}
                    {papers.status === 'error' ? (
                      <div className="cx-sidebar-error" role="alert">
                        <p>{t('Could not read papers: {error}', { error: papers.error ?? '' })}</p>
                        <button type="button" className="cx-btn" onClick={papers.reload}>{t('Retry')}</button>
                      </div>
                    ) : null}
                    {papers.status === 'ready' && papers.data?.items.length === 0 ? (
                      <p className="cx-muted" data-testid="paper-empty">{t('No paper matches these filters.')}</p>
                    ) : null}
                    <ul className="cx-paper-list" data-testid="paper-list">
                      {papers.data?.items.map((paper: Paper & { counts: Counts }) => {
                        const selected = route.kind === 'reactions' && route.paperId === paper.paper_id
                        const reviewed = paper.counts.verified + paper.counts.flagged + paper.counts.rejected
                        return (
                          <li key={paper.paper_id}>
                            <a
                              className="cx-paper-item" data-testid="paper-item"
                              data-paper-id={paper.paper_id} aria-current={selected ? 'page' : undefined}
                              href={`#/p/${encodeURIComponent(projectId)}/paper/${encodeURIComponent(paper.paper_id)}`}
                              onClick={closeDrawer}
                            >
                              <span className="cx-paper-title">{paper.title}</span>
                              <span className="cx-paper-meta" data-testid="paper-meta">
                                {paper.paper_id}{paper.year === null ? '' : ` · ${paper.year}`}
                              </span>
                              <progress
                                className="cx-paper-progress" max={Math.max(1, paper.counts.reactions)}
                                value={reviewed} aria-label={t('Review progress')}
                              />
                              <CountsLine counts={paper.counts} />
                            </a>
                          </li>
                        )
                      })}
                    </ul>
                  </div>
                </section>
              </div>
            </aside>

            <div className="cx-detail">
              {route.kind === 'reactions' ? (
                <ReactionCatalog
                  adapter={adapter} projectId={route.projectId} paperId={route.paperId}
                  view={reactionView} onViewChange={setReactionView}
                />
              ) : (
                <section className="cx-panel cx-route-pending" aria-live="polite">
                  <p className="cx-muted">
                    {projects.status === 'loading' || papers.status === 'loading'
                      ? t('Loading workspace…')
                      : t('Select a paper to review its entries.')}
                  </p>
                </section>
              )}
            </div>
          </div>
        )}
      </main>
    </div>
  )
}

/** The workbench mounts on the ambient route; exported for hosts that prefetch it. */
export function readRoute() {
  return currentRoute()
}
