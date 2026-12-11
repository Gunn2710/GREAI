import { useEffect, useLayoutEffect, useRef } from 'react'

/** Keys typed into a text box, or pressed with a modifier (Cmd+C), aren't shortcuts. */
function ignored(e: KeyboardEvent) {
  const t = e.target
  const typing =
    t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement || (t instanceof HTMLElement && t.isContentEditable)
  return typing || e.metaKey || e.ctrlKey || e.altKey || e.repeat
}

/** The choice a key picks: A–Z or 1–9, matching the letter shown on each option. */
function choiceIndex(key: string): number | null {
  if (/^[a-z]$/i.test(key)) return key.toLowerCase().charCodeAt(0) - 97
  if (/^[1-9]$/.test(key)) return Number(key) - 1
  return null
}

/** Press a choice's letter (or its number) to pick it. */
export function useChoiceKeys(count: number, onPick: (index: number) => void, enabled = true) {
  // The latest handler, without re-adding the listener on every render.
  const pick = useRef(onPick)
  useLayoutEffect(() => {
    pick.current = onPick
  })

  useEffect(() => {
    if (!enabled) return
    const onKey = (e: KeyboardEvent) => {
      if (ignored(e)) return
      const i = choiceIndex(e.key)
      if (i === null || i >= count) return
      e.preventDefault()
      pick.current(i)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [count, enabled])
}

/** Press Enter to submit. Enter on another button (Hint) still presses that button. */
export function useEnterKey(onEnter: () => void, enabled = true) {
  const enter = useRef(onEnter)
  useLayoutEffect(() => {
    enter.current = onEnter
  })

  useEffect(() => {
    if (!enabled) return
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Enter' || ignored(e)) return
      // An answer choice keeps focus after a click; Enter there submits instead of toggling it again.
      const t = e.target instanceof HTMLElement ? e.target : null
      if (t?.closest('button') && !t.closest('[data-choice]')) return
      e.preventDefault()
      enter.current()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [enabled])
}
