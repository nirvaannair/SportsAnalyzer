import type { ReactNode } from 'react'

/** Where a page's <Guide> puts its "What am I looking at?" toggle. */
export const GUIDE_SLOT_ID = 'guide-slot'

export function PageHeader({ title, description, actions }: {
  title: string
  description?: string
  actions?: ReactNode
}) {
  return (
    <div className="mb-6 flex items-start justify-between gap-6 border-b border-zinc-800 pb-5">
      <div className="min-w-0">
        <h1 className="text-[22px] font-semibold leading-tight tracking-[-0.015em] text-zinc-50">{title}</h1>
        {description && <p className="mt-1 max-w-[70ch] text-sm text-zinc-400">{description}</p>}
      </div>
      <div className="flex shrink-0 items-center gap-3 pt-0.5">
        {actions}
        <span id={GUIDE_SLOT_ID} className="contents" />
      </div>
    </div>
  )
}

export function Card({ children, className = '' }: { children: ReactNode; className?: string }) {
  return (
    <div className={`rounded-lg border border-zinc-800 bg-zinc-900 ${className}`}>
      {children}
    </div>
  )
}

export function CardHeader({ title, aside }: { title: string; aside?: ReactNode }) {
  return (
    <div className="flex min-h-12 items-center justify-between gap-4 border-b border-zinc-800 px-5 py-3">
      <h2 className="text-sm font-semibold text-zinc-100">{title}</h2>
      {aside && <div className="flex items-center gap-2 text-xs text-zinc-400">{aside}</div>}
    </div>
  )
}

/**
 * A row of headline figures drawn as one joined strip (hairlines between cells, any number of columns).
 * `bare` drops the outer frame for a strip that already sits inside a Card.
 */
export function Stats({ children, className = 'grid-cols-2 lg:grid-cols-4', bare = false }: {
  children: ReactNode
  className?: string
  bare?: boolean
}) {
  return (
    <div className={`grid gap-px overflow-hidden bg-zinc-800 ${bare ? 'border-b border-zinc-800' : 'rounded-lg border border-zinc-800'} ${className}`}>
      {children}
    </div>
  )
}

export function Stat({ label, value, hint }: { label: string; value: string; hint?: ReactNode }) {
  return (
    <div className="min-w-0 bg-zinc-900 px-5 py-4">
      <div className="text-[13px] text-zinc-400">{label}</div>
      <div className="tabular mt-1 text-[22px] font-semibold leading-tight tracking-[-0.02em] text-zinc-50">{value}</div>
      {hint && <div className="mt-1 text-xs leading-snug text-zinc-500">{hint}</div>}
    </div>
  )
}

/** Signed rupees the way a statement prints them: "+₹1.10", "−₹15.94" (true minus sign), green or red. */
export function SignedRupees({ value, digits = 2 }: { value: number; digits?: number }) {
  const text = `${value < 0 ? '−' : value > 0 ? '+' : ''}₹${Math.abs(value).toLocaleString('en-IN', { maximumFractionDigits: digits })}`
  return <span className={`tabular ${value < 0 ? 'text-rose-400' : value > 0 ? 'text-emerald-400' : ''}`}>{text}</span>
}

const DOT = { ok: 'bg-emerald-400', warn: 'bg-amber-400', off: 'bg-zinc-600', bad: 'bg-rose-500' }

export function StatusDot({ tone }: { tone: keyof typeof DOT }) {
  return <span className={`inline-block size-2 shrink-0 rounded-full ${DOT[tone]}`} />
}

export function Badge({ children, tone = 'neutral' }: { children: ReactNode; tone?: 'neutral' | 'accent' | 'warn' | 'bad' }) {
  const tones = {
    neutral: 'bg-zinc-800 text-zinc-300',
    accent: 'bg-emerald-400/10 text-emerald-300 ring-1 ring-inset ring-emerald-400/20',
    warn: 'bg-amber-400/10 text-amber-300 ring-1 ring-inset ring-amber-400/25',
    bad: 'bg-rose-500/10 text-rose-300 ring-1 ring-inset ring-rose-500/25',
  }
  return <span className={`inline-flex items-center whitespace-nowrap rounded-md px-2 py-0.5 text-xs font-medium ${tones[tone]}`}>{children}</span>
}

export function EmptyState({ icon, title, body }: { icon: ReactNode; title: string; body: string }) {
  return (
    <div className="flex flex-col items-center justify-center px-6 py-14 text-center">
      <div className="mb-3 text-zinc-500">{icon}</div>
      <div className="text-sm font-medium text-zinc-200">{title}</div>
      <p className="mt-1 max-w-sm text-sm text-zinc-400">{body}</p>
    </div>
  )
}
