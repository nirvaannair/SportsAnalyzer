// Small state hooks that replace "copy a prop into state, then reset it in an effect" (oxlint's
// set-state-in-effect warning): the reset happens while rendering, without an extra render pass.
import { useEffect, useState } from 'react'

/**
 * State that goes back to `initial` whenever `key` changes, e.g. a text box showing a saved number
 * (key = the saved number) or a page number that restarts when the filter changes (key = the filter).
 */
export function useResettable<T>(initial: T, key: unknown = initial): [T, (next: T | ((prev: T) => T)) => void] {
  const [state, setState] = useState({ key, value: initial })
  const value = Object.is(state.key, key) ? state.value : initial
  const set = (next: T | ((prev: T) => T)) =>
    setState({ key, value: typeof next === 'function' ? (next as (prev: T) => T)(value) : next })
  return [value, set]
}

/**
 * Which run a page shows: the one clicked, until a different run starts; then the new run is followed
 * (Scraper and Training pages).
 */
export function useFollowActive(activeId: number | undefined): [number | null, (id: number | null) => void] {
  const [pick, setPick] = useState<{ id: number | null; activeAt: number | undefined } | null>(null)
  const selected = pick && (activeId === undefined || activeId === pick.activeAt) ? pick.id : null
  return [selected, (id) => setPick({ id, activeAt: activeId })]
}

/** The current time, ticking every `everyMs` (so "how long ago" text never reads the clock while rendering). */
export function useNow(everyMs: number): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setNow(Date.now()), everyMs)
    return () => clearInterval(t)
  }, [everyMs])
  return now
}
