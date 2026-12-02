/**
 * Minimal i18n for the workbench: English source text is the key.
 *
 * Why source-text keys: the English UI is what the frozen tests assert on, byte
 * for byte. A missing translation simply falls back to the English text, so an
 * untranslated string can never break a build or a test, and a grep for a
 * literal string is enough to audit coverage.
 *
 * Language resolution: `localStorage['chemex.lang']` → browser language
 * (`zh*` → Chinese) → English. The test runners and Playwright use `en-US`, so
 * the English output stays exactly as the tests expect; a Chinese browser gets
 * Chinese without touching anything.
 */
import { useSyncExternalStore } from 'react'

import ZH from './zh'

export type Lang = 'zh' | 'en'

const STORAGE_KEY = 'chemex.lang'

let current: Lang | null = null
const listeners = new Set<() => void>()

function readStored(): Lang | null {
  try {
    const value = typeof localStorage === 'undefined' ? null : localStorage.getItem(STORAGE_KEY)
    return value === 'zh' || value === 'en' ? value : null
  } catch {
    return null
  }
}

export function detectLang(): Lang {
  const stored = readStored()
  if (stored) return stored
  const navigatorLanguage = typeof navigator === 'undefined' ? '' : (navigator.language ?? '')
  return navigatorLanguage.toLowerCase().startsWith('zh') ? 'zh' : 'en'
}

export function getLang(): Lang {
  if (current === null) current = detectLang()
  return current
}

export function setLang(lang: Lang): void {
  current = lang
  try {
    localStorage.setItem(STORAGE_KEY, lang)
  } catch {
    // storage unavailable (private mode): the choice lasts for this page only
  }
  for (const listener of [...listeners]) listener()
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Re-renders the component when the language changes. */
export function useLang(): Lang {
  return useSyncExternalStore(subscribe, getLang, getLang)
}

export const LANG_NAMES: Record<Lang, string> = { zh: '中文', en: 'English' }

export type Vars = Record<string, string | number | null | undefined>

/**
 * Translate `text` for the current language, replacing `{name}` placeholders
 * from `vars` (`null`/`undefined` render as an empty string). Untranslated text
 * is returned unchanged.
 */
export function t(text: string, vars?: Vars): string {
  const lang = getLang()
  const translated = lang === 'zh' ? (ZH as Record<string, string>)[text] : undefined
  const resolved = translated ?? text
  if (!vars) return resolved
  return resolved.replace(/\{(\w+)\}/g, (_match, name: string) => (
    name in vars ? String(vars[name] ?? '') : `{${name}}`
  ))
}
