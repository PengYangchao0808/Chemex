/**
 * Lifecycle for the lazily mounted Ketcher canvas.
 *
 * The editor is a 7 MB chunk plus a 12 MB WASM download, so it must mount only
 * while the dialog is open and must be *fully* torn down when it closes: a leaked
 * React root keeps Indigo's worker alive and the gate "20 open/close cycles leave
 * no listeners behind" fails. Mounting is therefore an effect keyed on the
 * starting block, with cancel-before-resolve guards on every async hop.
 */
import { useCallback, useEffect, useState } from 'react'
import { t, useLang } from '../i18n'
import { describeEditorError } from './errors'
import type { KetcherApi, KetcherHandle, KetcherLoader } from './types'

export type KetcherMountStatus = 'mounting' | 'ready' | 'error'

export interface KetcherMountState {
  status: KetcherMountStatus
  api: KetcherApi | null
  error: string | null
  /** Remounts from scratch after a load failure (the "Retry" button). */
  retry: () => void
}

export interface UseKetcherMountOptions {
  hostRef: React.RefObject<HTMLDivElement | null>
  /** Molblock the canvas starts from; `null` means "nothing to edit yet". */
  block: string | null
  /** `null` while the lazy chunk is still being resolved. */
  loadKetcher: KetcherLoader | null
  staticResourcesUrl: string
}

export function useKetcherMount(options: UseKetcherMountOptions): KetcherMountState {
  const { hostRef, block, loadKetcher, staticResourcesUrl } = options
  useLang() // re-render on language change
  const [attempt, setAttempt] = useState(0)
  const [status, setStatus] = useState<KetcherMountStatus>('mounting')
  const [api, setApi] = useState<KetcherApi | null>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    if (!loadKetcher) {
      setStatus('mounting')
      return
    }
    if (block === null) {
      setStatus('error')
      setApi(null)
      setError(t('This participant has no structure yet — paste a molfile or SMILES to start one.'))
      return
    }
    const host = hostRef.current
    if (!host) {
      setStatus('error')
      setError(t('The editor container is not mounted.'))
      return
    }

    let cancelled = false
    let handle: KetcherHandle | null = null
    setStatus('mounting')
    setApi(null)
    setError(null)

    const mount = async (): Promise<void> => {
      try {
        const mounted = await loadKetcher(host, {
          block,
          staticResourcesUrl,
          onReady: (instance) => {
            if (cancelled) return
            setApi(instance)
            setStatus('ready')
          },
          onError: (cause) => {
            if (cancelled) return
            setApi(null)
            setError(describeEditorError(cause, t('The structure editor failed to start.')))
            setStatus('error')
          },
        })
        handle = mounted
        if (cancelled) mounted.destroy()
      } catch (cause) {
        if (cancelled) return
        setApi(null)
        setError(describeEditorError(cause, t('The structure editor could not be loaded.')))
        setStatus('error')
      }
    }
    void mount()

    return () => {
      cancelled = true
      const owned = handle
      const mountedHost = host
      const teardown = (): void => {
        try {
          owned?.destroy()
        } catch {
          // Unmounting a half-initialised Ketcher root can throw; the host is
          // cleared below either way, so the dialog cannot keep a zombie canvas.
        }
        mountedHost.replaceChildren()
      }
      if (mountedHost.isConnected) {
        // The dialog stays mounted (block change / retry): the host is reused
        // right away, so the previous root must go *now* and synchronously.
        teardown()
        return
      }
      // The dialog itself is being unmounted. Its host is already detached, but
      // the parent tree is still in its commit: unmounting Ketcher's nested
      // React root inside it makes two roots mutate one subtree and surfaces as
      // "The node to be removed is not a child of this node". Tear it down right
      // after the commit instead.
      setTimeout(teardown, 0)
    }
  }, [hostRef, block, loadKetcher, staticResourcesUrl, attempt])

  const retry = useCallback(() => {
    setAttempt((value) => value + 1)
  }, [])

  return { status, api, error, retry }
}
