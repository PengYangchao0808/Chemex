/**
 * Middle band of the deck card: the reaction scheme on **white**, plus the
 * in-card source switch (main / SI), zoom, and a context page.
 *
 * The figure comes from `adapter.render()` (`/chem/render`, RDKit server-side).
 * It is carried as a data-URI `<img>` so the SVG cannot script the workbench, and
 * it sits on an explicitly white surface: a scheme drawn on a dark UI chrome is
 * unreadable, and the migrated p05 entries have no scheme at all — which the card
 * says out loud instead of showing an empty box.
 */
import { useState } from 'react'
import type { DataAdapter } from '../../../../contracts/v2/api'
import type { Mol, Paper, Reaction, Source } from '../../../../contracts/v2/model'
import { pickStructure } from '../catalog/ReactionThumb'
import { DepictionPreview } from '../depiction/DepictionPreview'
import { svgDataUri } from '../evidence/svgData'
import { useAsyncData } from '../shell/useAsyncData'
import { t, useLang } from '../i18n'

const ZOOM_STEPS = [1, 1.5, 2, 3] as const

async function blobToDataUri(blob: Blob): Promise<string | null> {
  const type = blob.type
  if (type.includes('svg')) {
    const text = await blob.text()
    return svgDataUri(text)
  }
  if (typeof FileReader === 'undefined') return null
  return new Promise((resolve) => {
    const reader = new FileReader()
    reader.onload = () => resolve(typeof reader.result === 'string' ? reader.result : null)
    reader.onerror = () => resolve(null)
    reader.readAsDataURL(blob)
  })
}

function sourceLabel(source: Source): string {
  return source.kind === 'main' ? t('Main text') : source.kind === 'si' ? t('Supporting info') : t('workbook')
}

export function DeckFigure({
  adapter, reaction, paper, onZoomChange, onPose, poseDisabled = false,
}: {
  adapter: DataAdapter
  reaction: Reaction
  paper: Paper | null
  onZoomChange: (zoomed: boolean) => void
  onPose: (participantId: string, depiction: Mol['depiction']) => void
  poseDisabled?: boolean
}) {
  useLang() // re-render on language change
  const sources = paper?.sources ?? []
  const [sourceId, setSourceId] = useState<string | null>(sources[0]?.source_id ?? null)
  const [zoomIndex, setZoomIndex] = useState(0)
  const [showContext, setShowContext] = useState(false)
  const [page, setPage] = useState(1)

  const zoom = ZOOM_STEPS[zoomIndex] ?? 1
  const activeSource = sources.find((source) => source.source_id === sourceId) ?? sources[0] ?? null
  const picked = pickStructure(reaction)

  const figure = useAsyncData(
    `figure:${reaction.reaction_id}:${reaction.version}:${picked?.smiles ?? 'none'}`,
    async () => {
      if (!picked) return null
      return adapter.render({
        project_id: reaction.project_id,
        paper_id: reaction.paper_id,
        structure: picked.participant.structure.value!,
        alignment: null,
        width: 640,
        height: 240,
      })
    },
  )

  const contextPage = useAsyncData(
    `context:${reaction.paper_id}:${sourceId ?? 'none'}:${page}:${showContext ? 'on' : 'off'}`,
    async () => {
      if (!showContext || !activeSource) return null
      const blob = await adapter.readPage(
        { project_id: reaction.project_id, paper_id: reaction.paper_id },
        activeSource.source_id,
        page,
      )
      return blobToDataUri(blob)
    },
  )

  const applyZoom = (next: number): void => {
    const clamped = Math.min(Math.max(next, 0), ZOOM_STEPS.length - 1)
    setZoomIndex(clamped)
    onZoomChange(clamped !== 0)
  }

  // The page this reaction's own evidence points at in `source` (else page 1).
  // Opening the context panel there is what a reviewer wants to see, and on the
  // public deployment it is exactly the page the publisher pre-rendered — page 1
  // may not have been published at all.
  const evidencePageFor = (source: Paper['sources'][number] | null | undefined): number => {
    if (!source) return 1
    const anchored = reaction.evidence.find(
      (item) => item.source_id === source.source_id && item.anchor?.kind === 'page' && item.anchor.page !== null,
    )
    return anchored?.anchor?.kind === 'page' ? anchored.anchor.page ?? 1 : 1
  }

  return (
    <section className="deck-figure" data-testid="deck-figure" aria-label={t('Reaction scheme')}>
      <div className="deck-figure-toolbar">
        <div className="deck-source-switch" role="group" aria-label={t('Source')}>
          {sources.length === 0 ? (
            <span className="cx-muted" data-testid="source-none">{t('No source file recorded')}</span>
          ) : (
            sources.map((source) => (
              <button
                key={source.source_id}
                type="button"
                className="cx-btn"
                data-testid={`source-${source.kind}`}
                aria-pressed={activeSource?.source_id === source.source_id}
                onClick={() => {
                  setSourceId(source.source_id)
                  setPage(evidencePageFor(source))
                }}
              >
                {sourceLabel(source)}
              </button>
            ))
          )}
        </div>
        <div className="deck-zoom" role="group" aria-label={t('Zoom')}>
          <button
            type="button" className="cx-btn" data-testid="zoom-out" aria-label={t('Zoom out')}
            onClick={() => applyZoom(zoomIndex - 1)} disabled={zoomIndex === 0}
          >
            −          </button>
          <span className="cx-muted" data-testid="zoom-level">{Math.round(zoom * 100)}%</span>
          <button
            type="button" className="cx-btn" data-testid="zoom-in" aria-label={t('Zoom in')}
            onClick={() => applyZoom(zoomIndex + 1)} disabled={zoomIndex === ZOOM_STEPS.length - 1}
          >
            +
          </button>
          <button
            type="button" className="cx-btn" data-testid="context-toggle"
            aria-pressed={showContext}
            onClick={() => {
              const next = !showContext
              if (next) setPage(evidencePageFor(activeSource))
              setShowContext(next)
            }}
            disabled={!activeSource}
          >
            {t('Context page')}
          </button>
        </div>
        <div className="deck-pose" role="group" aria-label={t('Depiction pose')}>
          <button
            type="button" className="cx-btn" data-testid="pose-rotate"
            disabled={!picked || poseDisabled}
            onClick={() => {
              if (!picked) return
              const current = picked.participant.structure.value!.depiction
              onPose(picked.participant.participant_id, {
                ...current, rotate_quarters: ((current.rotate_quarters + 1) % 4) as 0 | 1 | 2 | 3,
              })
            }}
          >{t('Rotate 90°')}</button>
          <button
            type="button" className="cx-btn" data-testid="pose-flip-x"
            disabled={!picked || poseDisabled}
            onClick={() => {
              if (!picked) return
              const current = picked.participant.structure.value!.depiction
              onPose(picked.participant.participant_id, { ...current, flip_x: !current.flip_x })
            }}
          >{t('Flip X')}</button>
        </div>
      </div>

      <div
        className="deck-figure-white"
        data-testid="deck-figure-white"
        // White surface is part of the contract: schemes are drawn for paper white.
        style={{ background: '#ffffff' }}
      >
        {picked === null ? (
          <p className="deck-figure-empty" data-testid="figure-unresolved">
            {t('No structure in the migrated entry — the source cell records SMILES text only.')}
          </p>
        ) : figure.status === 'error' ? (
          <p className="deck-figure-empty" data-testid="figure-error">
            {t('Depiction unavailable: {error}', { error: figure.error })}
          </p>
        ) : figure.status === 'loading' || !figure.data ? (
          <p className="deck-figure-empty" data-testid="figure-loading" aria-busy="true">{t('Rendering…')}</p>
        ) : (
          <div className="deck-figure-img" data-testid="figure-image" style={{ width: `${Math.round(zoom * 100)}%` }}>
            <DepictionPreview
              result={figure.data}
              fallback={{
                adapter,
                request: {
                  project_id: reaction.project_id, paper_id: reaction.paper_id,
                  structure: picked.participant.structure.value!, alignment: null, width: 640, height: 240,
                },
              }}
              width={640} height={240}
              alt={picked.smiles ? t('Reaction scheme, product {smiles}', { smiles: picked.smiles }) : t('Reaction scheme')}
            />
          </div>
        )}
      </div>

      {showContext ? (
        <div className="deck-context" data-testid="deck-context">
          <div className="deck-context-head">
            <span className="cx-muted" data-testid="context-label">
              {activeSource ? t('{source} · page {page}', { source: sourceLabel(activeSource), page }) : t('No source {page}', { page })}
            </span>
            <button
              type="button" className="cx-btn" data-testid="context-prev"
              onClick={() => setPage((value) => Math.max(1, value - 1))} disabled={page <= 1}
            >
              ‹ {t('prev')}
            </button>
            <button
              type="button" className="cx-btn" data-testid="context-next" onClick={() => setPage((value) => value + 1)}
            >
              {t('next')} ›            </button>
          </div>
          {contextPage.status === 'ready' && contextPage.data ? (
            <img className="deck-context-img" data-testid="context-image" alt={t('Context page {page}', { page })} src={contextPage.data} />
          ) : (
            <p className="cx-muted" data-testid="context-status">
              {contextPage.status === 'error' ? t('Page unavailable: {error}', { error: contextPage.error }) : t('Loading context page…')}
            </p>
          )}
        </div>
      ) : null}
    </section>
  )
}
