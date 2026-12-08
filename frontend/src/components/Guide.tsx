import { BookOpen, X } from 'lucide-react'
import { useEffect, useState, useSyncExternalStore, type ReactNode } from 'react'
import { createPortal } from 'react-dom'
import { setting } from '../lib/settings'
import { GUIDE_SLOT_ID } from './ui'

export type Verdict = 'good' | 'medium' | 'bad' | 'info'
export type GuideItem = { title: string; body: ReactNode; verdict?: Verdict; verdictLabel?: string }

const TONE: Record<Verdict, string> = {
  good: 'bg-emerald-400/10 text-emerald-300 ring-emerald-400/20',
  medium: 'bg-amber-400/10 text-amber-300 ring-amber-400/25',
  bad: 'bg-rose-500/10 text-rose-300 ring-rose-500/25',
  info: 'bg-zinc-800 text-zinc-300 ring-zinc-700',
}
const DEFAULT_LABEL: Record<Verdict, string> = { good: 'Good', medium: 'Medium', bad: 'Needs work', info: 'Info' }

export function VerdictBadge({ verdict, label }: { verdict: Verdict; label?: string }) {
  return (
    <span className={`inline-flex shrink-0 items-center rounded-md px-1.5 py-0.5 text-[11px] font-medium ring-1 ring-inset ${TONE[verdict]}`}>
      {label ?? DEFAULT_LABEL[verdict]}
    </span>
  )
}

/** The rail exists in App; it only shows on very wide screens, and only while the guide is open. */
export const GUIDE_RAIL_ID = 'guide-rail'

/* One open/closed state for every page: once opened it stays open while moving between pages. */
const STORE_KEY = 'sportsanalyzer.guide.open'
const EVENT = 'sportsanalyzer:guide'

function useGuideOpen(): [boolean, (open: boolean) => void] {
  const [open, setOpenState] = useState(() => typeof window !== 'undefined' && window.localStorage.getItem(STORE_KEY) === '1')
  useEffect(() => {
    const sync = () => setOpenState(window.localStorage.getItem(STORE_KEY) === '1')
    window.addEventListener(EVENT, sync)
    return () => window.removeEventListener(EVENT, sync)
  }, [])
  const setOpen = (next: boolean) => {
    window.localStorage.setItem(STORE_KEY, next ? '1' : '0')
    window.dispatchEvent(new Event(EVENT))
  }
  return [open, setOpen]
}

function useWide() {
  const query = `(min-width: ${setting<number>('ui.wide_screen_px')}px)`
  const [wide, setWide] = useState(() => typeof window !== 'undefined' && window.matchMedia(query).matches)
  useEffect(() => {
    const media = window.matchMedia(query)
    const update = () => setWide(media.matches)
    media.addEventListener('change', update)
    return () => media.removeEventListener('change', update)
  }, [query])
  return wide
}

function Items({ items }: { items: GuideItem[] }) {
  return (
    <ul className="space-y-5">
      {items.map((item) => (
        <li key={item.title}>
          <div className="flex items-start justify-between gap-3">
            <div className="text-[13px] font-medium leading-snug text-zinc-100">{item.title}</div>
            {item.verdict && <VerdictBadge verdict={item.verdict} label={item.verdictLabel} />}
          </div>
          <div className="mt-1 text-[13px] leading-relaxed text-zinc-400">{item.body}</div>
        </li>
      ))}
    </ul>
  )
}

function Panel({ items, title, onClose, className }: { items: GuideItem[]; title: string; onClose: () => void; className: string }) {
  return (
    <section aria-label={title} className={className}>
      <div className="mb-4 flex items-center justify-between gap-2">
        <h2 className="text-sm font-semibold text-zinc-100">{title}</h2>
        <button onClick={onClose} aria-label="Close the guide"
                className="rounded-md p-1 text-zinc-500 transition-colors hover:bg-zinc-800 hover:text-zinc-200">
          <X className="size-4" />
        </button>
      </div>
      <Items items={items} />
    </section>
  )
}

const noSubscribe = () => () => {}

/**
 * Plain-English explanations for a page, kept out of the way: a toggle in the page header opens them,
 * as a right-hand panel on wide screens and as a panel under the header otherwise.
 */
export function Guide({ items, title = 'What am I looking at?' }: { items: GuideItem[]; title?: string }) {
  const wide = useWide()
  const [open, setOpen] = useGuideOpen()
  // The header slot and the side column are rendered by PageHeader and App in the same pass, so they exist only
  // once React has committed; useSyncExternalStore re-reads them straight after and renders the portals then.
  const slot = useSyncExternalStore(noSubscribe, () => document.getElementById(GUIDE_SLOT_ID))
  const rail = useSyncExternalStore(noSubscribe, () => document.getElementById(GUIDE_RAIL_ID))

  const worst = items.some((i) => i.verdict === 'bad') ? 'bad' : items.some((i) => i.verdict === 'medium') ? 'medium' : null
  const toggle = (
    <button onClick={() => setOpen(!open)} aria-expanded={open}
            title={worst === 'bad' ? 'Something on this page needs work' : worst === 'medium' ? 'Something on this page is worth a look' : undefined}
            className={`inline-flex items-center gap-2 rounded-md border px-2.5 py-1.5 text-[13px] font-medium transition-colors ${
              open ? 'border-accent/40 bg-accent-soft text-zinc-50' : 'border-zinc-800 text-zinc-300 hover:border-zinc-700 hover:bg-zinc-800/60 hover:text-zinc-100'
            }`}>
      <BookOpen className="size-3.5" />
      {title}
      {worst && <span className={`size-1.5 rounded-full ${worst === 'bad' ? 'bg-rose-500' : 'bg-amber-400'}`} />}
    </button>
  )

  const close = () => setOpen(false)
  const panel = open && (wide && rail
    ? createPortal(<Panel items={items} title={title} onClose={close} className="border-l border-zinc-800 pl-6" />, rail)
    : <Panel items={items} title={title} onClose={close} className="mb-6 rounded-lg border border-zinc-800 bg-zinc-900 px-5 py-4" />)

  return (
    <>
      {slot ? createPortal(toggle, slot) : <div className="mb-4">{toggle}</div>}
      {panel}
    </>
  )
}
