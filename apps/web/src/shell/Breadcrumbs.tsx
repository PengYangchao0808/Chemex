/**
 * Breadcrumb trail for the four levels.
 *
 * Links are real anchors with hash hrefs: middle-click, "open in new tab" and a
 * hard refresh all keep working without any router middleware.
 */
import { t, useLang } from '../i18n'
import type { Route } from './router'
import { routeToPath } from './router'

export interface Crumb {
  label: string
  route: Route | null
}

export function Breadcrumbs({ crumbs, testId = 'cx-breadcrumbs' }: { crumbs: Crumb[]; testId?: string }) {
  useLang() // re-render on language change
  return (
    <nav className="cx-crumbs" data-testid={testId} aria-label={t('Breadcrumb')}>
      {crumbs.map((crumb, index) => {
        const last = index === crumbs.length - 1
        return (
          <span className="cx-crumb-slot" key={`${crumb.label}-${index}`}>
            {crumb.route && !last ? (
              <a className="cx-crumb-link" href={`#${routeToPath(crumb.route)}`}>
                {crumb.label}
              </a>
            ) : (
              <span className="cx-crumb-current" aria-current={last ? 'page' : undefined}>
                {crumb.label}
              </span>
            )}
            {last ? null : <span className="cx-crumb-sep" aria-hidden="true">/</span>}
          </span>
        )
      })}
    </nav>
  )
}
