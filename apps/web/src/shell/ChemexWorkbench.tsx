/**
 * ChemexWorkbench — the four-level review shell (TASKBOOK W1-B).
 *
 *   ProjectCatalog (L1) -> PaperCatalog (L2) -> ReactionCatalog (L3) -> AuditDeck (L4)
 *
 * The adapter is injected, so the exact same tree runs against the contract fake
 * (`tests/w1_ui/fakeAdapter.ts`) and against `LocalAdapter` over `/api/v2`.
 * `editorSlot` is the W2-B seam: W2-B passes the real Ketcher panel and this
 * shell only decides *when* it is open and which molecule it targets.
 */
import { useEffect, useState } from 'react'
import type { DataAdapter } from '../../../../contracts/v2/api'
import { PaperCatalog } from '../catalog/PaperCatalog'
import { ProjectCatalog } from '../catalog/ProjectCatalog'
import { ReactionCatalog } from '../catalog/ReactionCatalog'
import { AuditDeck } from '../deck/AuditDeck'
import type { EditorSlot } from '../deck/editorSlot'
import { getLang, LANG_NAMES, setLang, t, useLang, type Lang } from '../i18n'
import { Breadcrumbs, type Crumb } from './Breadcrumbs'
import { currentRoute, routeKey, useHashRoute } from './router'
import { EMPTY_VIEW, recallView, type CatalogView } from './scrollMemory'
import { useAsyncData } from './useAsyncData'
import './chemex.css'

/** Context handed to an injected molecule editor (W2-B Ketcher). */
export type { EditorSlotContext } from '../deck/editorSlot'

export interface ChemexWorkbenchProps {
  /** Injected data source: the contract fake in tests, `LocalAdapter` in prod. */
  adapter: DataAdapter
  /**
   * Focused molecule editor. Either a node (always rendered by the deck) or a
   * render function receiving the focused participant. W2-B supplies Ketcher.
   */
  editorSlot?: EditorSlot
  /** Shown instead of a session line when the session cannot be read. */
  title?: string
}

export function ChemexWorkbench({ adapter, editorSlot, title = 'ChemEx v0.2.0' }: ChemexWorkbenchProps) {
  useLang() // re-render on language change
  const route = useHashRoute()
  const session = useAsyncData('session', () => adapter.session())

  // Catalogue view options survive a trip into the deck (and back); each level
  // owns its own slice so L2 filters do not leak into L3.
  const projectId = route.kind === 'projects' ? '' : route.projectId
  const paperId = route.kind === 'reactions' || route.kind === 'deck' ? route.paperId : ''
  const paperViewKey = projectId ? `papers:${projectId}` : ''
  const reactionViewKey = projectId && paperId ? `reactions:${projectId}:${paperId}` : ''

  const [paperView, setPaperView] = useState<CatalogView>(() => recallView(paperViewKey))
  const [reactionView, setReactionView] = useState<CatalogView>(() => recallView(reactionViewKey))

  useEffect(() => {
    setPaperView(paperViewKey ? recallView(paperViewKey) : EMPTY_VIEW)
  }, [paperViewKey])
  useEffect(() => {
    setReactionView(reactionViewKey ? recallView(reactionViewKey) : EMPTY_VIEW)
  }, [reactionViewKey])

  const crumbs: Crumb[] = [{ label: t('Projects'), route: { kind: 'projects' } }]
  if (projectId) crumbs.push({ label: projectId, route: { kind: 'papers', projectId } })
  if (paperId) crumbs.push({ label: paperId, route: { kind: 'reactions', projectId, paperId } })
  if (route.kind === 'deck') {
    crumbs.push({ label: route.reactionId, route: null })
  }

  return (
    <div className="cx-app" data-testid="chemex-workbench" data-route={routeKey(route)} data-chemex-version="0.2.0">
      <header className="cx-header">
        <h1 className="cx-h1">{title}</h1>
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
          {t('Language')}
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
        <Breadcrumbs crumbs={crumbs} />
      </header>

      <main className="cx-main" data-testid="workbench-main">
        {route.kind === 'projects' ? <ProjectCatalog adapter={adapter} /> : null}
        {route.kind === 'papers' ? (
          <PaperCatalog
            adapter={adapter} projectId={route.projectId}
            view={paperView} onViewChange={setPaperView}
          />
        ) : null}
        {route.kind === 'reactions' ? (
          <ReactionCatalog
            adapter={adapter} projectId={route.projectId} paperId={route.paperId}
            view={reactionView} onViewChange={setReactionView}
          />
        ) : null}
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
        ) : null}
      </main>
    </div>
  )
}

/** The workbench mounts on the ambient route; exported for hosts that prefetch it. */
export function readRoute() {
  return currentRoute()
}
