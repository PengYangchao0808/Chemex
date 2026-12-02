/**
 * Depiction preview for the review workbench (W2-A).
 *
 * The figure the service hands back (`RenderResult.svg`) is authoritative and is
 * drawn as a data-URI `<img>`: an image document cannot script the host page, so
 * sanitising markup is not what keeps the workbench safe — the transport is.
 *
 * Deliberately **no RDKit.js / Indigo WASM**: the local Python service already
 * renders native coordinates and template-aligned depictions with RDKit 2026.03,
 * and shipping a second chemistry engine into the browser would double the
 * coordinate authority. The browser path is therefore "show the server's SVG,
 * and re-ask the server once if it cannot be shown" — that re-ask is the
 * `/api/v2/chem/render` fallback below.
 */
import { useEffect, useRef, useState } from 'react'

import type { DataAdapter } from '../../../../contracts/v2/api'
import type { RenderRequest, RenderResult } from '../../../../contracts/v2/model'
import { svgDataUri } from '../evidence/svgData'
import { t, useLang } from '../i18n'

export interface DepictionPreviewProps {
  /** A result already fetched by the caller (catalogue, deck, editor…). */
  result: RenderResult | null
  /** Fallback: call `POST /api/v2/chem/render` once the inline result is unusable. */
  fallback?: {
    adapter: Pick<DataAdapter, 'render'>
    request: RenderRequest
  } | null
  width?: number
  height?: number
  alt?: string
  className?: string
}

type Status = 'loading' | 'ready' | 'error'

/** Server SVG is trusted only as an image document, and only if it looks like one. */
export function isUsableSvg(svg: unknown): svg is string {
  if (typeof svg !== 'string') return false
  const text = svg.trim()
  if (!text.startsWith('<svg') || !text.endsWith('</svg>')) return false
  const lowered = text.toLowerCase()
  return !['<script', '<foreignobject', '<iframe', 'javascript:'].some((needle) => lowered.includes(needle))
}

function reason(error: unknown): string {
  if (error instanceof Error) return error.message
  return String(error)
}

export function DepictionPreview({
  result,
  fallback = null,
  width = 320,
  height = 240,
  alt,
  className,
}: DepictionPreviewProps) {
  useLang() // re-render on language change
  const imageAlt = alt ?? t('structure depiction')
  const [status, setStatus] = useState<Status>('loading')
  const [resolved, setResolved] = useState<RenderResult | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [fallbackUsed, setFallbackUsed] = useState(false)
  const [serverAttempt, setServerAttempt] = useState(0)
  const fallbackRef = useRef(fallback)
  fallbackRef.current = fallback

  // One effect decides the provenance: inline result first, server fallback once.
  useEffect(() => {
    const current = fallbackRef.current
    const inline = serverAttempt === 0 && result !== null && isUsableSvg(result.svg)
    setError(null)
    if (inline && result) {
      setResolved(result)
      setFallbackUsed(false)
      setStatus('ready')
      return
    }
    setResolved(null)
    if (!current) {
      setStatus('error')
      setError(t('no depiction result and no render fallback was provided'))
      return
    }
    let cancelled = false
    setStatus('loading')
    current.adapter.render(current.request).then(
      (fresh) => {
        if (cancelled) return
        if (!isUsableSvg(fresh.svg)) {
          setStatus('error')
          setError(t('server render returned no usable SVG'))
          return
        }
        setResolved(fresh)
        setFallbackUsed(true)
        setStatus('ready')
      },
      (failure: unknown) => {
        if (cancelled) return
        setStatus('error')
        setError(t('server render failed: {reason}', { reason: reason(failure) }))
      },
    )
    return () => {
      cancelled = true
    }
  }, [result, serverAttempt])

  const handleImageError = () => {
    if (fallbackUsed || !fallbackRef.current) {
      setStatus('error')
      setError(t('depiction cannot be drawn in this browser'))
      return
    }
    setServerAttempt((value) => value + 1)
  }

  if (status === 'loading') {
    return <span className="cx-depiction cx-depiction-loading" data-testid="depiction-loading" aria-busy="true" />
  }
  if (status === 'error' || !resolved) {
    return (
      <span className={`cx-depiction cx-depiction-error${className ? ` ${className}` : ''}`} data-testid="depiction-error" role="alert">
        {error ?? t('depiction unavailable')}
      </span>
    )
  }
  return (
    <img
      className={`cx-depiction${className ? ` ${className}` : ''}`}
      data-testid="depiction-svg"
      data-fallback={fallbackUsed ? 'true' : 'false'}
      data-basis={resolved.depiction.basis}
      data-alignment={resolved.alignment}
      alt={imageAlt}
      width={width}
      height={height}
      src={svgDataUri(resolved.svg)}
      onError={handleImageError}
    />
  )
}
