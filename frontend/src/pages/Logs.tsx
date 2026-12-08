import { useMutation, useQuery } from '@tanstack/react-query'
import { AlertTriangle, CheckCircle2, ChevronDown, ChevronRight, ScrollText, TerminalSquare } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Guide, type GuideItem } from '../components/Guide'
import { Badge, Card, CardHeader, EmptyState, PageHeader, StatusDot } from '../components/ui'
import { api, type LogEvent, type LogFilter, type LogProblem } from '../lib/api'
import { useNow, useResettable } from '../lib/hooks'
import { refresh, setting } from '../lib/settings'

const LEVEL_TONE = { debug: 'neutral', info: 'accent', warning: 'warn', error: 'bad', critical: 'bad' } as const
const PROBLEM_TONE = { error: 'bad', warning: 'warn', info: 'off' } as const
const SINCE = [
  { value: '1h', label: 'Last hour' },
  { value: '6h', label: 'Last 6 hours' },
  { value: '24h', label: 'Last 24 hours' },
  { value: '7d', label: 'Last 7 days' },
  { value: '', label: 'Everything kept' },
]

function ago(iso: string | null, now = Date.now()) {
  if (!iso) return 'never'
  const minutes = (now - new Date(iso).getTime()) / 60000
  if (minutes < 1) return 'just now'
  if (minutes < 120) return `${Math.round(minutes)} min ago`
  if (minutes < 48 * 60) return `${Math.round(minutes / 60)} h ago`
  return `${Math.round(minutes / 1440)} d ago`
}

const time = (iso: string) =>
  new Date(iso).toLocaleString(undefined, { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' })

function Ids({ e }: { e: LogEvent }) {
  const ids = ([['run', e.run_id], ['order', e.order_id], ['match', e.match_id], ['bet', e.bet_id]] as const).filter(([, v]) => v != null)
  return (
    <>
      {ids.map(([name, v]) => (
        <span key={name} className="tabular whitespace-nowrap text-[11px] text-zinc-400 dark:text-zinc-500">
          {name} #{v}
        </span>
      ))}
    </>
  )
}

function EventRow({ e }: { e: LogEvent }) {
  const [open, setOpen] = useState(false)
  const more = e.exception || e.context
  return (
    <li className="border-b border-zinc-100 last:border-0 dark:border-zinc-800">
      <button
        type="button"
        onClick={() => more && setOpen(!open)}
        className={`flex w-full items-start gap-3 px-5 py-2 text-left text-sm ${more ? 'hover:bg-zinc-50 dark:hover:bg-zinc-800/50' : 'cursor-default'}`}
      >
        <span className="mt-0.5 w-3 shrink-0 text-zinc-400">{more && (open ? <ChevronDown className="size-3" /> : <ChevronRight className="size-3" />)}</span>
        <span className="tabular w-32 shrink-0 text-xs leading-5 text-zinc-400 dark:text-zinc-500">{time(e.at)}</span>
        <span className="w-16 shrink-0"><Badge tone={LEVEL_TONE[e.level]}>{e.level}</Badge></span>
        <span className="w-24 shrink-0 truncate font-mono text-xs leading-5 text-zinc-500 dark:text-zinc-400">{e.component}</span>
        <span className={`min-w-0 flex-1 break-words ${e.level_no >= 40 ? 'font-medium text-rose-700 dark:text-rose-300' : ''}`}>{e.message}</span>
        <span className="flex shrink-0 flex-col items-end gap-0.5"><Ids e={e} /></span>
      </button>
      {open && (
        <div className="space-y-2 px-5 pb-3 pl-12">
          <div className="text-[11px] text-zinc-400 dark:text-zinc-500">
            #{e.id} · {e.process ?? '?'}{e.pid ? ` (pid ${e.pid})` : ''} · {e.logger}
          </div>
          {e.context && (
            <pre className="max-h-64 overflow-auto rounded-lg bg-zinc-50 p-3 text-xs text-zinc-600 dark:bg-zinc-950 dark:text-zinc-300">
              {JSON.stringify(e.context, null, 2)}
            </pre>
          )}
          {e.exception && (
            <pre className="max-h-96 overflow-auto rounded-lg bg-rose-50 p-3 text-xs text-rose-800 dark:bg-rose-950/50 dark:text-rose-200">
              {e.exception}
            </pre>
          )}
        </div>
      )}
    </li>
  )
}

function HealthStrip({ onComponent }: { onComponent: (c: string) => void }) {
  const summary = useQuery({ queryKey: ['logs', 'summary'], queryFn: api.logSummary, refetchInterval: refresh('normal') })
  const now = useNow(refresh('normal'))
  const s = summary.data
  if (summary.isError) return <Card className="mb-6 px-5 py-4 text-sm text-rose-600">Can't read the log: {String(summary.error)}</Card>
  if (!s) return null
  const cycleOk = s.last_cycle_at && now - new Date(s.last_cycle_at).getTime() < s.stall_minutes * 60000
  const problems: LogProblem[] = s.problems
  return (
    <div className="mb-6 space-y-4">
      <Card className="px-5 py-4">
        <div className="flex flex-wrap items-center gap-x-6 gap-y-2 text-sm">
          <span className="flex items-center gap-2">
            <StatusDot tone={cycleOk ? 'ok' : 'bad'} /> Automation cycle {ago(s.last_cycle_at)}
          </span>
          {problems.length === 0 ? (
            <span className="flex items-center gap-1.5 text-emerald-700 dark:text-emerald-300">
              <CheckCircle2 className="size-4" /> No problems found
            </span>
          ) : (
            <span className="flex items-center gap-1.5 text-amber-700 dark:text-amber-300">
              <AlertTriangle className="size-4" /> {problems.length} thing{problems.length > 1 ? 's' : ''} to look at
            </span>
          )}
        </div>
        {problems.length > 0 && (
          <ul className="mt-3 space-y-1.5">
            {problems.map((p, i) => (
              <li key={i} className="flex items-start gap-2 text-sm">
                <span className="mt-1.5"><StatusDot tone={PROBLEM_TONE[p.level]} /></span>
                <span className="w-24 shrink-0 font-mono text-xs leading-5 text-zinc-500">{p.what}</span>
                <span className="min-w-0 flex-1">{p.detail}</span>
              </li>
            ))}
          </ul>
        )}
      </Card>
      <div className="grid gap-4 lg:grid-cols-2">
        <Card>
          <CardHeader title={`Errors per part, last ${s.hours} h`} aside={<span className="text-xs text-zinc-400">click to filter</span>} />
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {s.components.length === 0 && <li className="px-5 py-3 text-sm text-zinc-400">No events yet</li>}
            {s.components.map((c) => (
              <li key={c.component}>
                <button type="button" onClick={() => onComponent(c.component)} className="flex w-full items-center gap-3 px-5 py-2 text-left text-sm hover:bg-zinc-50 dark:hover:bg-zinc-800/50">
                  <span className="w-24 shrink-0 font-mono text-xs">{c.component}</span>
                  <span className="tabular w-20 shrink-0">{c.errors ? <Badge tone="bad">{c.errors} error{c.errors > 1 ? 's' : ''}</Badge> : <span className="text-xs text-zinc-400">0 errors</span>}</span>
                  <span className="tabular w-24 shrink-0">{c.warnings ? <Badge tone="warn">{c.warnings} warning{c.warnings > 1 ? 's' : ''}</Badge> : null}</span>
                  <span className="min-w-0 flex-1 truncate text-xs text-zinc-500" title={c.last_error ?? ''}>
                    {c.last_error ? `${ago(c.last_error_at)}: ${c.last_error}` : `${c.events} events`}
                  </span>
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <Card>
          <CardHeader title="Automation steps" aside={<span className="text-xs text-zinc-400">last success · last failure</span>} />
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {s.steps.length === 0 && <li className="px-5 py-3 text-sm text-zinc-400">No automation cycle recorded yet</li>}
            {s.steps.map((st) => {
              const bad = st.last_failed && (!st.last_ok || st.last_failed > st.last_ok)
              return (
                <li key={st.step} className="flex items-center gap-3 px-5 py-2 text-sm" title={st.last_error ?? ''}>
                  <StatusDot tone={bad ? 'bad' : st.last_ok ? 'ok' : 'off'} />
                  <span className="w-28 shrink-0 font-mono text-xs">{st.step}</span>
                  <span className="w-28 shrink-0 text-emerald-700 dark:text-emerald-300">{ago(st.last_ok)}</span>
                  <span className={`min-w-0 flex-1 truncate text-xs ${bad ? 'text-rose-600 dark:text-rose-300' : 'text-zinc-400'}`}>
                    {st.last_failed ? `failed ${ago(st.last_failed)}` : ''}
                  </span>
                </li>
              )
            })}
          </ul>
        </Card>
      </div>
    </div>
  )
}

const select = 'rounded-lg border border-zinc-200 bg-white px-2.5 py-1.5 text-sm dark:border-zinc-700 dark:bg-zinc-900'

export default function Logs() {
  const [filter, setFilter] = useState<LogFilter>({ level: '', component: '', since: '24h', q: '', regex: false, errors: false })
  const [typed, setTyped] = useState('')
  useEffect(() => {
    const t = setTimeout(() => setFilter((f) => ({ ...f, q: typed })), 400)
    return () => clearTimeout(t)
  }, [typed])
  // Older pages, kept until the filter changes. While any are shown the newest page is frozen (a snapshot taken at
  // the first "Load older"): if it kept refreshing, events that slid off its end would fall between the pages.
  const [paged, setPaged] = useResettable<{ head: LogEvent[]; older: LogEvent[]; lastFull: boolean } | null>(null, filter)
  const components = useQuery({ queryKey: ['logs', 'components'], queryFn: api.logComponents, refetchInterval: refresh('minute') })
  const events = useQuery({
    queryKey: ['logs', filter], queryFn: () => api.logs(filter),
    refetchInterval: paged ? false : refresh('fast'), refetchOnWindowFocus: !paged,
  })
  const limit = events.data?.limit ?? Infinity
  const head = paged?.head ?? events.data?.events ?? []
  const more = useMutation({
    mutationFn: () => api.logs(filter, (paged?.older.at(-1) ?? head.at(-1))?.id),
    onSuccess: (data) => setPaged((p) => ({
      head: p?.head ?? head, older: [...(p?.older ?? []), ...data.events], lastFull: data.events.length >= limit,
    })),
  })
  const logWindow = useMutation({ mutationFn: api.openLogWindow })
  const seen = new Set<number>()
  const rows = [...head, ...(paged?.older ?? [])].filter((e) => !seen.has(e.id) && seen.add(e.id))
  const pageFull = paged ? paged.lastFull : head.length >= limit
  const set = (patch: Partial<LogFilter>) => setFilter((f) => ({ ...f, ...patch }))

  const guide: GuideItem[] = [
    {
      title: 'What this page is',
      body: 'Every part of the app writes what it does and every error to one log: the automation loop (one line per step, every cycle), results, strategies, each Stake order, the Stake helper, training, patterns, the scraper, the collector and start-up. Secrets (API keys, the Stake token, the database password) are masked before anything is saved.',
      verdict: 'info',
    },
    {
      title: 'The health strip',
      body: `Red means something stopped: no automation cycle for ${setting<number>('logs.stall_cycles')} cycles, a step whose last run failed, a training/pattern/scrape run marked running whose process is gone, a Stake order approved but not sent. Click a part in "Errors per part" to see only its events.`,
      verdict: 'info',
    },
    {
      title: 'The log window',
      body: `"Open log window" starts salog in a normal terminal window on this PC, following new events live. From PowerShell in the project folder: .\\salog.ps1 follow, .\\salog.ps1 errors --since 1d, .\\salog.ps1 summary. Events are kept ${setting<number>('logs.keep_days')} days (errors ${setting<number>('logs.keep_error_days')} days).`,
      verdict: 'info',
    },
  ]

  return (
    <>
      <PageHeader
        title="Logs"
        description="Everything the app did and every error, from every part, in one place."
        actions={
          <div className="flex items-center gap-3">
            {logWindow.isSuccess && <span className="text-xs text-zinc-500">Opened "{logWindow.data.title}"</span>}
            {logWindow.isError && <span className="text-xs text-rose-600">{String(logWindow.error.message)}</span>}
            <button
              type="button"
              onClick={() => logWindow.mutate()}
              disabled={logWindow.isPending}
              className="flex items-center gap-2 rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink hover:bg-accent-strong disabled:opacity-50 transition-colors"
            >
              <TerminalSquare className="size-4" /> Open log window
            </button>
          </div>
        }
      />
      <HealthStrip onComponent={(component) => set({ component, level: '', errors: false })} />
      <Card>
        <div className="flex flex-wrap items-center gap-2 border-b border-zinc-100 px-5 py-3 dark:border-zinc-800">
          <select className={select} value={filter.level} onChange={(e) => set({ level: e.target.value })} aria-label="Level">
            <option value="">All levels</option>
            <option value="info">Info and up</option>
            <option value="warning">Warnings and errors</option>
            <option value="error">Errors only</option>
          </select>
          <select className={select} value={filter.component} onChange={(e) => set({ component: e.target.value })} aria-label="Part">
            <option value="">Every part</option>
            {(components.data ?? []).map((c) => <option key={c} value={c}>{c}</option>)}
          </select>
          <select className={select} value={filter.since} onChange={(e) => set({ since: e.target.value })} aria-label="Time">
            {SINCE.map((s) => <option key={s.value} value={s.value}>{s.label}</option>)}
          </select>
          <input
            className={`${select} min-w-48 flex-1`}
            placeholder={filter.regex ? 'Regular expression…' : 'Search messages and tracebacks…'}
            value={typed}
            onChange={(e) => setTyped(e.target.value)}
          />
          <label className="flex items-center gap-1.5 text-xs text-zinc-500">
            <input type="checkbox" checked={filter.regex} onChange={(e) => set({ regex: e.target.checked })} /> regex
          </label>
          <label className="flex items-center gap-1.5 text-xs text-zinc-500">
            <input type="checkbox" checked={filter.errors} onChange={(e) => set({ errors: e.target.checked })} /> errors with tracebacks
          </label>
        </div>
        {events.isError && <div className="px-5 py-3 text-sm text-rose-600">{String(events.error.message)}</div>}
        {rows.length === 0 && !events.isLoading ? (
          <EmptyState icon={<ScrollText className="size-6" />} title="No events" body="Nothing matches these filters yet." />
        ) : (
          <ul>{rows.map((e) => <EventRow key={e.id} e={e} />)}</ul>
        )}
        {(pageFull || paged) && (
          <div className="flex items-center justify-center gap-4 border-t border-zinc-800 px-5 py-3 text-sm">
            {pageFull && (
              <button type="button" onClick={() => more.mutate()} disabled={more.isPending} className="text-zinc-400 transition-colors hover:text-zinc-100 disabled:opacity-50">
                {more.isPending ? 'Loading…' : 'Load older events'}
              </button>
            )}
            {paged && (
              <span className="text-xs text-zinc-500">
                New events are paused while older ones are shown.{' '}
                <button type="button" onClick={() => setPaged(null)} className="text-zinc-300 underline underline-offset-2 transition-colors hover:text-zinc-50">
                  Back to the newest
                </button>
              </span>
            )}
          </div>
        )}
        {more.isError && <div className="border-t border-zinc-800 px-5 py-3 text-sm text-rose-400">{more.error.message}</div>}
      </Card>
      <Guide items={guide} />
    </>
  )
}
