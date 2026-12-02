/**
 * Left-hand pane: the *server's* depiction of the mol currently in the card.
 *
 * The pair "server SVG | Ketcher canvas" is the whole point of the side-by-side
 * layout: a reviewer compares what the database stores against what they are
 * drawing, rather than trusting the editor to have loaded the right molecule.
 *
 * A failing depiction must never take the deck down with it (the gate says the
 * reviewer can keep browsing), so this pane renders its own error state with a
 * retry button and swallows nothing else.
 */
import { svgDataUri } from '../evidence/svgData'
import { t, useLang } from '../i18n'

export type PreviewStatus = 'idle' | 'loading' | 'ready' | 'error'

export interface StructurePreviewProps {
  status: PreviewStatus
  /** Raw SVG from `/api/v2/chem/render`. */
  svg: string | null
  smiles: string | null
  error: string | null
  onRetry: () => void
}

export function StructurePreview({ status, svg, smiles, error, onRetry }: StructurePreviewProps) {
  useLang() // re-render on language change
  return (
    <section className="editor-pane" data-testid="editor-preview" aria-label={t('Current structure in the database')}>
      <header className="editor-pane-head">
        <h4 className="editor-h4">{t('In the card')}</h4>
        <span className="editor-muted" data-testid="editor-preview-smiles">
          {smiles ?? t('no SMILES')}
        </span>
      </header>
      <div className="editor-preview-body" data-testid="editor-preview-body">
        {status === 'loading' ? <p className="editor-muted">{t('Rendering the stored structure…')}</p> : null}
        {status === 'error' ? (
          <div className="editor-error" role="alert" data-testid="editor-preview-error">
            <p>{error ?? t('The stored structure could not be rendered.')}</p>
            <button type="button" className="cx-btn" data-testid="editor-preview-retry" onClick={onRetry}>
              {t('Retry')}
            </button>
          </div>
        ) : null}
        {status === 'ready' && svg ? (
          <img
            className="editor-preview-img"
            data-testid="editor-preview-img"
            alt={t('Server depiction of the stored structure')}
            src={svgDataUri(svg)}
          />
        ) : null}
        {status === 'idle' ? (
          <p className="editor-muted" data-testid="editor-preview-idle">
            {t('No stored structure to compare against.')}
          </p>
        ) : null}
      </div>
    </section>
  )
}
