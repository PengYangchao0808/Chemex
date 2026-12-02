/**
 * Return-position memory for the catalogue levels (TASKBOOK W1-B step 1).
 *
 * Going L3 -> L4 -> back must put the reviewer where they were: same scroll
 * offset, same filtered set, same grid/table choice. The route hash carries the
 * location; this module carries the *position* and the *view options*.
 *
 * Memory is in-process (a Map), which is what "browser back" needs. It is not
 * persisted across a hard refresh on purpose: after F5 the URL still restores
 * the level, but a restored scroll offset for a page that has not re-rendered
 * yet would land the reviewer in the wrong place.
 */
import { useEffect, useRef } from 'react'

const offsets = new Map<string, number>()

export function rememberScroll(key: string, offset: number): void {
  if (!Number.isFinite(offset) || offset < 0) return
  offsets.set(key, offset)
}

export function recallScroll(key: string): number {
  return offsets.get(key) ?? 0
}

export function forgetScroll(key: string): void {
  offsets.delete(key)
}

export function resetScrollMemory(): void {
  offsets.clear()
}

/**
 * Bind a scroll container to its remembered offset.
 * The offset is written on every scroll event and once more on unmount, so a
 * click that navigates away immediately still records the true position.
 */
export function useScrollMemory<T extends HTMLElement>(key: string) {
  const ref = useRef<T | null>(null)

  useEffect(() => {
    const element = ref.current
    if (!element) return
    const remembered = recallScroll(key)
    if (remembered > 0 && typeof element.scrollTop === 'number') {
      element.scrollTop = remembered
    }
    const onScroll = (): void => rememberScroll(key, element.scrollTop)
    element.addEventListener('scroll', onScroll)
    return () => {
      rememberScroll(key, element.scrollTop)
      element.removeEventListener('scroll', onScroll)
    }
  }, [key])

  return ref
}

/** Plain, testable view options kept next to the scroll position. */
export interface CatalogView {
  mode: 'grid' | 'table'
  status: string
  abnormalOnly: boolean
  doi: string
  year: string
  journal: string
  author: string
}

const views = new Map<string, CatalogView>()

export const EMPTY_VIEW: CatalogView = {
  mode: 'grid', status: '', abnormalOnly: false, doi: '', year: '', journal: '', author: '',
}

export function rememberView(key: string, view: CatalogView): void {
  views.set(key, view)
}

export function recallView(key: string): CatalogView {
  return views.get(key) ?? EMPTY_VIEW
}

export function resetViewMemory(): void {
  views.clear()
}
