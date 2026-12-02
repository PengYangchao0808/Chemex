/**
 * OCSR candidate panel (W2-D).
 *
 * The reviewer sees the source pixels and the candidate side by side, together
 * with the provenance that decides whether the candidate may be trusted:
 * provider, confidence and every warning the service returned.
 *
 * Two rules this component enforces:
 *
 *  1. A stub result is *not* a recognition result. The service marks it with the
 *     warning `stub_provider: no real model`; the panel turns that into a loud
 *     banner instead of a subtle bullet.
 *  2. The panel never fetches. Recognition belongs to the host (`LocalAdapter.
 *     recognize`), and handing the structure to Ketcher happens through the
 *     injected `loadCandidate`, so this component stays testable and cannot
 *     accidentally save anything.
 */
import type { StructureCandidate } from '../../../../contracts/v2/model'
import { t, useLang } from '../i18n'
import './ocsr.css'

/** Must match `apps/ocsr/provider.py::STUB_WARNING` (frozen string). */
export const STUB_WARNING = 'stub_provider: no real model'

export interface OcsrFailure {
  /** Stable service code, e.g. `invalid_payload` / `provider_unavailable`. */
  code: string
  message: string
}

export interface OcsrCandidatePanelProps {
  candidate: StructureCandidate | null
  /** Object URL / data URL of the pixels the service recognized. */
  imageSrc?: string | null
  imageAlt?: string
  /** Optional depiction rendered by the host; falls back to the V3000 block. */
  candidateSvg?: string | null
  failure?: OcsrFailure | null
  pending?: boolean
  /** Injected by the host: puts the candidate into the editor. Never a fetch. */
  loadCandidate: (molblockV3000: string) => void
  onBackToEditor?: () => void
  onRetry?: () => void
}

function formatConfidence(confidence: number | null): string {
  if (confidence === null) return t('not reported')
  return `${Math.round(confidence * 100)}%`
}

export function OcsrCandidatePanel({
  candidate,
  imageSrc = null,
  imageAlt,
  candidateSvg = null,
  failure = null,
  pending = false,
  loadCandidate,
  onBackToEditor,
  onRetry,
}: OcsrCandidatePanelProps) {
  useLang() // re-render on language change
  const alt = imageAlt ?? t('Source crop')
  if (pending) {
    return (
      <section className="ocsr-panel" data-testid="ocsr-panel" data-state="pending" aria-label="OCSR">
        <p className="ocsr-status" role="status" data-testid="ocsr-pending">
          {t('Recognizing structure…')}
        </p>
        {onBackToEditor ? (
          <div className="ocsr-actions">
            <button type="button" onClick={onBackToEditor} data-testid="ocsr-back">
              {t('Back to editor')}
            </button>
          </div>
        ) : null}
      </section>
    )
  }

  if (failure) {
    return (
      <section className="ocsr-panel" data-testid="ocsr-panel" data-state="error" role="alert" aria-label={t('OCSR error')}>
        <header className="ocsr-header">
          <h3 className="ocsr-title">{t('Recognition failed')}</h3>
          <code className="ocsr-code" data-testid="ocsr-error-code">
            {failure.code}
          </code>
        </header>
        <p className="ocsr-error-message" data-testid="ocsr-error-message">
          {failure.message}
        </p>
        <p className="ocsr-hint">
          {t('The reaction is unchanged. Adjust the selection or return to the editor — nothing was saved.')}
        </p>
        <div className="ocsr-actions">
          {onRetry ? (
            <button type="button" onClick={onRetry} data-testid="ocsr-retry">
              {t('Try again')}
            </button>
          ) : null}
          {onBackToEditor ? (
            <button type="button" className="ocsr-primary" onClick={onBackToEditor} data-testid="ocsr-back">
              {t('Back to editor')}
            </button>
          ) : null}
        </div>
      </section>
    )
  }

  if (!candidate) {
    return (
      <section className="ocsr-panel" data-testid="ocsr-panel" data-state="empty" aria-label="OCSR">
        <p className="ocsr-status" data-testid="ocsr-empty">
          {t('No candidate yet. Paste a screenshot or select a box on the crop.')}
        </p>
        {onBackToEditor ? (
          <div className="ocsr-actions">
            <button type="button" onClick={onBackToEditor} data-testid="ocsr-back">
              {t('Back to editor')}
            </button>
          </div>
        ) : null}
      </section>
    )
  }

  const isStub = candidate.warnings.some((warning) => warning.includes(STUB_WARNING))
  const molblock = candidate.structure.molblock_v3000

  return (
    <section className="ocsr-panel" data-testid="ocsr-panel" data-state="candidate" aria-label={t('OCSR candidate')}>
      {isStub ? (
        <p className="ocsr-stub-banner" role="alert" data-testid="ocsr-stub-warning">
          {t('STUB RESULT — no real model was run. This structure is a deterministic placeholder; do not treat it as a recognition result.')}
        </p>
      ) : null}

      <div className="ocsr-columns">
        <figure className="ocsr-figure" data-testid="ocsr-source">
          <figcaption>{t('Source image')}</figcaption>
          {imageSrc ? (
            <img className="ocsr-image" src={imageSrc} alt={alt} />
          ) : (
            <p className="ocsr-missing">{t('No image attached')}</p>
          )}
        </figure>
        <figure className="ocsr-figure" data-testid="ocsr-candidate">
          <figcaption>{t('Candidate')}</figcaption>
          {candidateSvg ? (
            <div
              className="ocsr-svg"
              data-testid="ocsr-candidate-svg"
              // The depiction is an SVG string produced by the host renderer (W2-A).
              dangerouslySetInnerHTML={{ __html: candidateSvg }}
            />
          ) : molblock ? (
            <pre className="ocsr-molblock" data-testid="ocsr-molblock">
              {molblock}
            </pre>
          ) : (
            <p className="ocsr-missing">{t('No structure returned')}</p>
          )}
        </figure>
      </div>

      <dl className="ocsr-meta">
        <div>
          <dt>{t('Provider')}</dt>
          <dd data-testid="ocsr-provider">{candidate.provider}</dd>
        </div>
        <div>
          <dt>{t('Confidence')}</dt>
          <dd data-testid="ocsr-confidence">{formatConfidence(candidate.confidence)}</dd>
        </div>
        <div>
          <dt>{t('Coordinates')}</dt>
          <dd data-testid="ocsr-coordinate-origin">{candidate.structure.coordinate_origin}</dd>
        </div>
        <div>
          <dt>{t('Input SHA-256')}</dt>
          <dd className="ocsr-digest" data-testid="ocsr-input-sha256">
            {candidate.input_sha256}
          </dd>
        </div>
      </dl>

      <div className="ocsr-warnings" data-testid="ocsr-warnings">
        <h4 className="ocsr-h4">{t('Warnings ({n})', { n: candidate.warnings.length })}</h4>
        {candidate.warnings.length > 0 ? (
          <ul>
            {candidate.warnings.map((warning, index) => (
              <li key={`${index}:${warning}`}>{warning}</li>
            ))}
          </ul>
        ) : (
          <p className="ocsr-missing">{t('None')}</p>
        )}
      </div>

      <div className="ocsr-actions">
        <button
          type="button"
          className="ocsr-primary"
          data-testid="ocsr-load"
          disabled={!molblock}
          onClick={() => {
            if (molblock) loadCandidate(molblock)
          }}
        >
          {t('Load into editor')}
        </button>
        {onBackToEditor ? (
          <button type="button" onClick={onBackToEditor} data-testid="ocsr-back">
            {t('Back to editor')}
          </button>
        ) : null}
      </div>
      <p className="ocsr-hint">
        {t('Loading only puts the candidate into the editor. Nothing is saved until a reviewer saves the structure, so the reaction version does not change.')}
      </p>
    </section>
  )
}
