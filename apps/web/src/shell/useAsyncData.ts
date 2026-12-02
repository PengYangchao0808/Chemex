/**
 * Minimal async data binding for the catalogues.
 *
 * Deliberately dependency-free: the workbench injects its `DataAdapter`, so the
 * only thing a level needs is "load, show loading, show the failure verbatim,
 * allow a retry". Stale replies from an older key are dropped — that is the
 * "late response only touches its own id" rule applied to reads.
 */
import { useCallback, useEffect, useRef, useState } from 'react'

export type AsyncStatus = 'loading' | 'ready' | 'error'

export interface AsyncState<T> {
  status: AsyncStatus
  data: T | null
  error: string | null
  reload: () => void
}

export function useAsyncData<T>(key: string, loader: () => Promise<T>): AsyncState<T> {
  const loaderRef = useRef(loader)
  loaderRef.current = loader
  const [nonce, setNonce] = useState(0)
  const [state, setState] = useState<{ status: AsyncStatus; data: T | null; error: string | null }>({
    status: 'loading',
    data: null,
    error: null,
  })

  useEffect(() => {
    let cancelled = false
    setState({ status: 'loading', data: null, error: null })
    loaderRef.current().then(
      (data) => {
        if (!cancelled) setState({ status: 'ready', data, error: null })
      },
      (error: unknown) => {
        if (!cancelled) {
          setState({
            status: 'error',
            data: null,
            error: error instanceof Error ? error.message : String(error),
          })
        }
      },
    )
    return () => {
      cancelled = true
    }
  }, [key, nonce])

  const reload = useCallback(() => setNonce((value) => value + 1), [])
  return { ...state, reload }
}
