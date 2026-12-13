/**
 * Light, dark, or follow the system, plus an accent color. Both are remembered
 * per browser and applied to <html>: the .dark class and data-accent (index.html
 * applies them before the first paint, so there's no flash of the wrong theme).
 */
import { useCallback, useEffect, useSyncExternalStore } from 'react'

export type Theme = 'light' | 'dark' | 'system'

export const THEMES: Theme[] = ['light', 'dark', 'system']
export const THEME_LABEL: Record<Theme, string> = { light: 'Light', dark: 'Dark', system: 'System' }

export type Accent = 'purple' | 'blue' | 'orange'

export const ACCENTS: Accent[] = ['purple', 'blue', 'orange']
export const ACCENT_LABEL: Record<Accent, string> = { purple: 'Purple', blue: 'Blue', orange: 'Orange' }

const KEY = 'theme'
const ACCENT_KEY = 'accent'
const EVENT = 'theme-changed'
const DARK = '(prefers-color-scheme: dark)'

function saved(): Theme {
  try {
    const v = localStorage.getItem(KEY)
    return v === 'light' || v === 'dark' ? v : 'system'
  } catch {
    return 'system'
  }
}

function savedAccent(): Accent {
  try {
    const v = localStorage.getItem(ACCENT_KEY)
    return v === 'blue' || v === 'orange' ? v : 'purple'
  } catch {
    return 'purple'
  }
}

/** Purple is the default, so it needs no attribute. */
function applyAccent(accent: Accent) {
  if (accent === 'purple') delete document.documentElement.dataset.accent
  else document.documentElement.dataset.accent = accent
}

function apply(theme: Theme) {
  const dark = theme === 'dark' || (theme === 'system' && window.matchMedia(DARK).matches)
  document.documentElement.classList.toggle('dark', dark)
}

function subscribe(onChange: () => void) {
  window.addEventListener(EVENT, onChange)
  window.addEventListener('storage', onChange)
  return () => {
    window.removeEventListener(EVENT, onChange)
    window.removeEventListener('storage', onChange)
  }
}

/** The current choice and a setter; every component using it stays in sync. */
export function useTheme(): [Theme, (theme: Theme) => void] {
  const theme = useSyncExternalStore(subscribe, saved)
  const setTheme = useCallback((next: Theme) => {
    try {
      if (next === 'system') localStorage.removeItem(KEY)
      else localStorage.setItem(KEY, next)
    } catch {
      // storage blocked: the choice lasts until the page reloads
    }
    apply(next)
    window.dispatchEvent(new Event(EVENT))
  }, [])
  return [theme, setTheme]
}

/** The current accent and a setter. */
export function useAccent(): [Accent, (accent: Accent) => void] {
  const accent = useSyncExternalStore(subscribe, savedAccent)
  const setAccent = useCallback((next: Accent) => {
    try {
      if (next === 'purple') localStorage.removeItem(ACCENT_KEY)
      else localStorage.setItem(ACCENT_KEY, next)
    } catch {
      // storage blocked: the choice lasts until the page reloads
    }
    applyAccent(next)
    window.dispatchEvent(new Event(EVENT))
  }, [])
  return [accent, setAccent]
}

/** Keeps <html> in step with the choice, and with the system while on System. Mount once. */
export function useApplyTheme() {
  const [theme] = useTheme()
  const [accent] = useAccent()
  // Another tab may change it (the storage event).
  useEffect(() => applyAccent(accent), [accent])
  useEffect(() => {
    apply(theme)
    if (theme !== 'system') return
    const media = window.matchMedia(DARK)
    const onChange = () => apply('system')
    media.addEventListener('change', onChange)
    return () => media.removeEventListener('change', onChange)
  }, [theme])
}
