/**
 * L1 — Project catalogue.
 *
 * One row per project with the frozen `Counts` so the reviewer can see where the
 * unpaid work sits before opening anything.
 */
import type { DataAdapter } from '../../../../contracts/v2/api'
import { t, useLang } from '../i18n'
import { CountsLine } from '../shell/StatusChip'
import { useAsyncData } from '../shell/useAsyncData'

export function ProjectCatalog({ adapter }: { adapter: DataAdapter }) {
  useLang() // re-render on language change
  const state = useAsyncData('projects', () => adapter.listProjects({ cursor: null, limit: 50 }))

  if (state.status === 'loading') {
    return <p className="cx-muted" data-testid="project-loading">{t('Loading projects…')}</p>
  }
  if (state.status === 'error') {
    return (
      <div className="cx-error" role="alert" data-testid="project-error">
        <p>{t('Could not read the project list: {error}', { error: state.error ?? '' })}</p>
        <button type="button" className="cx-btn" onClick={state.reload}>{t('Retry')}</button>
      </div>
    )
  }

  const projects = state.data?.items ?? []
  if (projects.length === 0) {
    return <p className="cx-muted" data-testid="project-empty">{t('No projects in this workspace yet.')}</p>
  }

  return (
    <section className="cx-panel" data-testid="project-catalog">
      <h2 className="cx-h2">{t('Projects')}</h2>
      <ul className="cx-list" data-testid="project-list">
        {projects.map((project) => (
          <li key={project.project_id} className="cx-list-item">
            <a className="cx-card-link" href={`#/p/${encodeURIComponent(project.project_id)}`} data-testid="project-item">
              <span className="cx-row-main">
                <span className="cx-title">{project.title}</span>
                <span className="cx-mono cx-subtle">{project.project_id}</span>
              </span>
              <span className="cx-row-meta">
                <span className="cx-muted">{t('{n} papers', { n: project.counts.papers })}</span>
                <CountsLine counts={project.counts} />
              </span>
            </a>
          </li>
        ))}
      </ul>
    </section>
  )
}
