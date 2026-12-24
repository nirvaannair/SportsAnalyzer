import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, BellRing, Check, Clock, X } from 'lucide-react'
import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { Guide } from '../components/Guide'
import { Badge, Card, CardHeader, EmptyState, PageHeader, Stats } from '../components/ui'
import { api, type ApprovalItem, type ApprovalsView } from '../lib/api'
import { refresh } from '../lib/settings'

const rupees = (v: number) => `₹${v.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
/** A limit, without paise when there are none: "₹3,000". */
const whole = (v: number) => `₹${v.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
const pct = (v: number) => `${(v * 100).toFixed(0)}%`
const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'
const sum = (values: string[]) => values.length > 1 ? `${values.slice(0, -1).join(', ')} and ${values[values.length - 1]}` : values[0]

/** The time now, renewed every half minute, for the "time left" texts. */
function useNow() {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 30_000)
    return () => window.clearInterval(timer)
  }, [])
  return now
}

function timeLeft(iso: string, now: number) {
  const minutes = Math.floor((new Date(iso).getTime() - now) / 60_000)
  if (minutes <= 0) return null
  if (minutes < 60) return `${minutes} min left`
  if (minutes < 48 * 60) return `${Math.floor(minutes / 60)} h ${minutes % 60} min left`
  return `${Math.floor(minutes / 1440)} days left`
}

/** Why this bet waits for a click instead of going out by itself. */
function reason(item: ApprovalItem, limit: number | null) {
  if (item.strategy == null) return 'a test bet you made on the Stake page'
  if (item.above_limit) return `the stake is above your ${limit == null ? '' : `${whole(limit)} `}approval limit, so it waits even in Auto mode`
  if (item.strategy_mode === 'approve') return `${item.strategy} is in Approve mode, so it asks before every real bet`
  return `${item.strategy} was in Approve mode when it made this slip`
}

function Figure({ label, value, hint, tone = 'text-zinc-50' }: { label: string; value: string; hint: string; tone?: string }) {
  return (
    <div className="min-w-0 bg-zinc-900 px-5 py-4">
      <div className="text-[13px] text-zinc-400">{label}</div>
      <div className={`tabular mt-1 text-[22px] font-semibold leading-tight tracking-[-0.02em] ${tone}`}>{value}</div>
      <div className="mt-1 text-xs leading-snug text-zinc-500">{hint}</div>
    </div>
  )
}

function Legs({ item }: { item: ApprovalItem }) {
  return (
    <div className="overflow-x-auto px-5 py-2">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-zinc-800 text-left text-xs text-zinc-500">
            <th className="py-2 pr-4 font-medium">Match</th>
            <th className="py-2 pr-4 font-medium">Pick</th>
            <th className="py-2 pr-4 font-medium">Kick-off</th>
            <th className="py-2 pr-4 text-right font-medium">Our chance</th>
            <th className="py-2 pr-4 text-right font-medium">Odds when made</th>
            <th className="py-2 text-right font-medium">Odds now</th>
          </tr>
        </thead>
        <tbody>
          {item.legs.map((leg, i) => (
            <tr key={i} className="border-b border-zinc-800/70 last:border-0">
              <td className="py-2.5 pr-4 font-medium text-zinc-100">{leg.match}</td>
              <td className="py-2.5 pr-4 text-zinc-300">{leg.pick}</td>
              <td className="whitespace-nowrap py-2.5 pr-4 text-zinc-400">{when(leg.kickoff_at)}</td>
              <td className="py-2.5 pr-4 text-right text-zinc-300">{leg.p == null ? '—' : pct(leg.p)}</td>
              <td className="py-2.5 pr-4 text-right text-zinc-400">{leg.price == null ? '—' : leg.price.toFixed(2)}</td>
              <td className="py-2.5 text-right text-zinc-100">{leg.price_now == null ? 'closed' : leg.price_now.toFixed(2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function Decision({ item, view, now }: { item: ApprovalItem; view: ApprovalsView; now: number }) {
  const queryClient = useQueryClient()
  const done = () => queryClient.invalidateQueries({ queryKey: ['stake'] })
  const approve = useMutation({ mutationFn: () => api.stakeApprove(item.id), onSettled: done })
  const reject = useMutation({ mutationFn: () => api.stakeReject(item.id), onSettled: done })
  const left = item.decide_by ? timeLeft(item.decide_by, now) : null
  const late = item.decide_by != null && left == null
  const problems = item.problems ?? []
  const dead = late || (problems.length > 0 && !item.can_go_later)
  const short = view.wallet.available != null && item.amount > view.wallet.available
  const busy = approve.isPending || reject.isPending || approve.isSuccess || reject.isSuccess
  const failed = (approve.error ?? reject.error) as Error | null
  const notes = [
    late && 'Too late: the first match is about to start, so this bet can no longer go out. It is cancelled by itself at kick-off.',
    !late && problems.length > 0 && (item.can_go_later
      ? `Can't go out right now: ${problems.join('; ')}. If you approve it, it waits and goes out if this clears before the deadline.`
      : `Can't go out any more: ${problems.join('; ')}. It is cancelled by itself at kick-off, or you can reject it now.`),
    short && `Your Stake wallet shows ${rupees(view.wallet.available!)}, less than this stake. Top up before you approve: Stake would refuse the bet, and a refused bet isn't tried again.`,
    !view.execution_enabled && 'Stake execution is off. An approved bet waits until you switch it on.',
  ].filter(Boolean) as string[]

  return (
    <section id={`approval-${item.id}`} aria-label={`Bet ${item.id}: ${rupees(item.amount)}`}>
      <Card>
        <div className="flex flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-zinc-800 px-5 py-3">
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-zinc-100">
              {item.strategy ?? 'Test bet'}
              {item.flow != null && item.flow_step != null && (
                <Link to="/flows" className="ml-2 font-normal text-zinc-400 underline decoration-zinc-700 underline-offset-2 hover:text-zinc-100">
                  Flow #{item.flow}, slip {item.flow_step}{item.max_slips ? ` of ${item.max_slips}` : ''}
                </Link>
              )}
            </h2>
            <p className="mt-0.5 text-[13px] text-zinc-400">Waiting for you because {reason(item, view.approval_above)}.</p>
          </div>
          <div className="flex items-center gap-2 text-[13px]">
            <Clock className={`size-4 ${late ? 'text-rose-400' : 'text-amber-400'}`} aria-hidden />
            <span className="text-zinc-300">
              {item.decide_by == null ? 'No kick-off time yet' : late ? 'Too late' : <>Decide by <b className="font-medium text-zinc-50">{when(item.decide_by)}</b> <span className="text-zinc-400">({left})</span></>}
            </span>
          </div>
        </div>
        <Stats bare className="grid-cols-2 lg:grid-cols-4">
          <Figure label="Stake" value={rupees(item.amount)} hint={view.wallet.available == null ? 'Stake wallet not read yet' : `wallet ${rupees(view.wallet.available)}`} />
          <Figure label="Pays if it wins" value={item.pays == null ? '—' : rupees(item.pays)}
                  hint={item.pays == null ? 'no price on Stake right now' : `${rupees(item.pays - item.amount)} profit`} />
          <Figure label="Total odds now" value={item.price_now == null ? '—' : item.price_now.toFixed(2)}
                  hint={item.price == null ? '' : `${item.price.toFixed(2)} when the slip was made`} />
          <Figure label="Our chance it wins" value={item.chance == null ? '—' : pct(item.chance)}
                  hint={item.value == null ? '' : `${item.value >= 0 ? '+' : '−'}${Math.abs(item.value * 100).toFixed(1)}% value at the odds now`} />
        </Stats>
        <Legs item={item} />
        {notes.length > 0 && (
          <ul className="mx-5 mb-4 space-y-1.5 rounded-lg border border-amber-400/25 bg-amber-400/[0.06] px-4 py-3 text-[13px] text-zinc-300">
            {notes.map((n) => <li key={n} className="flex items-start gap-2"><AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-amber-400" aria-hidden /> {n}</li>)}
          </ul>
        )}
        <div className="flex flex-wrap items-center gap-3 border-t border-zinc-800 px-5 py-4">
          <button onClick={() => approve.mutate()} disabled={busy || dead}
                  className="inline-flex items-center gap-1.5 rounded-md bg-accent px-4 py-2 text-sm font-medium text-accent-ink transition-colors hover:bg-accent-strong disabled:opacity-40">
            <Check className="size-4" aria-hidden /> Approve: bet {rupees(item.amount)}
          </button>
          <button onClick={() => reject.mutate()} disabled={busy}
                  className="inline-flex items-center gap-1.5 rounded-md border border-zinc-800 px-4 py-2 text-sm font-medium text-zinc-300 transition-colors hover:border-zinc-700 hover:bg-zinc-800/60 disabled:opacity-40">
            <X className="size-4" aria-hidden /> Reject
          </button>
          <span className="text-xs text-zinc-500">Real money. If you do nothing, the bet is never placed.</span>
          {failed && <p role="alert" className="w-full text-[13px] text-rose-400">That didn't go through: {failed.message}. The bet's current state is shown above.</p>}
        </div>
      </Card>
    </section>
  )
}

const WAY: Record<string, string> = { approved: 'Approved, waiting for the Stake helper', sent: 'Sent, waiting for Stake’s answer', unknown: 'Sent, no clear answer yet: checking your Stake bets' }

function OnTheWay({ items }: { items: ApprovalItem[] }) {
  return (
    <Card>
      <CardHeader title="On their way to Stake" aside={`${items.length} ${items.length === 1 ? 'bet' : 'bets'}`} />
      <ul className="divide-y divide-zinc-800">
        {items.map((o) => (
          <li key={o.id} className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 px-5 py-3 text-sm">
            <span className="min-w-0 text-zinc-200">{o.strategy ?? 'Test bet'}: {o.legs.map((l) => `${l.match} (${l.pick})`).join(' + ') || o.description}</span>
            <span className="tabular font-medium text-zinc-50">{rupees(o.amount)}</span>
            <span className="w-full text-[13px] text-zinc-400">{o.status_detail?.startsWith('Waiting') ? o.status_detail : WAY[o.status] ?? o.status}</span>
          </li>
        ))}
      </ul>
    </Card>
  )
}

function NotificationLine({ on, windowsOff }: { on: boolean; windowsOff: boolean }) {
  const test = useMutation({ mutationFn: api.testNotification })
  if (on && windowsOff) {
    return (
      <p className="flex items-start gap-2 rounded-lg border border-amber-400/25 bg-amber-400/[0.06] px-4 py-3 text-[13px] text-zinc-300">
        <AlertTriangle className="mt-0.5 size-3.5 shrink-0 text-amber-400" aria-hidden />
        <span>
          Notifications are switched off in Windows, so you are only told by the number in the sidebar.{' '}
          <a href="ms-settings:notifications" className="text-zinc-100 underline decoration-zinc-600 underline-offset-2 hover:decoration-zinc-300">Open the Windows notification settings</a>
          {' '}and turn Notifications on to be told when a bet starts waiting, even with this dashboard closed.
        </span>
      </p>
    )
  }
  const problem = test.error ? (test.error as Error).message : test.data && !test.data.shown ? test.data.why : null
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-[13px] text-zinc-400">
      <span>{on ? 'Windows also shows a notification when a bet starts waiting, even with this dashboard closed.'
        : 'Windows notifications are switched off in the settings ([approvals] notify).'}</span>
      <button onClick={() => test.mutate()} disabled={test.isPending}
              className="rounded-md border border-zinc-800 px-2.5 py-1 text-[13px] font-medium text-zinc-300 transition-colors hover:border-zinc-700 hover:bg-zinc-800/60 disabled:opacity-40">
        {test.isPending ? 'Sending…' : 'Send a test'}
      </button>
      <span role="status">
        {test.data?.shown && 'Sent. If you see nothing, check that Do not disturb is off in Windows.'}
        {problem && <span className="text-rose-400">Not shown: {problem}</span>}
      </span>
    </div>
  )
}

export default function Approvals() {
  const query = useQuery({ queryKey: ['stake', 'approvals'], queryFn: api.approvals, refetchInterval: refresh('fast') })
  const now = useNow()
  const view = query.data
  const limit = view?.approval_above
  const asking = view?.approve_mode_strategies ?? []
  const rule = [
    limit != null && `bets above ${whole(limit)}, even in Auto mode`,
    asking.length ? `every real bet of ${sum(asking)} (Approve mode)` : 'every real bet of a strategy you put in Approve mode',
  ].filter(Boolean).join(', and ')

  return (
    <div>
      <PageHeader title="Approvals"
                  description="Real-money bets that need your yes before they go to Stake. The number beside Approvals in the sidebar is how many are waiting."
                  actions={view && view.waiting.length > 0 ? <Badge tone="warn">{view.waiting.length} waiting</Badge> : undefined} />
      <Guide items={[
        { title: 'When a bet comes here', verdict: 'info', body: <>Two kinds of real bet wait for you: {rule}. Everything else in Auto mode goes out by itself; paper bets never come here. Windows shows a notification as soon as one starts waiting, as long as the app is running; clicking it opens this page. The limit is STAKE_APPROVAL_ABOVE in the .env file.</> },
        { title: 'If you approve', verdict: 'info', body: <>The Stake helper places it within seconds, after checking once more that every market is open and the odds haven't fallen too far. If something is in the way, the bet waits and goes out when it clears, until the deadline.</> },
        { title: 'If you reject or do nothing', verdict: 'info', body: <>The bet is never placed and no money moves. A bet you never answer is cancelled when its first match starts. A win waiting to roll on stays available for a later slip.</> },
        { title: 'The deadline', verdict: 'info', body: <>Bets can't go out in the last {view?.minutes_before_kickoff ?? 10} minutes before the first kick-off, so that is the time to decide by. Bets with the least time left are at the top.</> },
      ]} />

      {query.isLoading && <div aria-busy="true" className="h-72 rounded-lg border border-zinc-800 bg-zinc-900" />}
      {query.isError && !view && (
        <Card><EmptyState icon={<AlertTriangle className="size-6" />} title="The waiting bets could not be loaded"
                          body={`${(query.error as Error).message}. The page tries again by itself.`} /></Card>
      )}
      {view && (
        <div className="space-y-6">
          {view.waiting.map((item) => <Decision key={item.id} item={item} view={view} now={now} />)}
          {!view.waiting.length && (
            <Card><EmptyState icon={<BellRing className="size-6" />} title="Nothing is waiting for you" body={`These come here: ${rule}.`} /></Card>
          )}
          {view.on_the_way.length > 0 && <OnTheWay items={view.on_the_way} />}
          <NotificationLine on={view.notify} windowsOff={view.windows_off} />
        </div>
      )}
    </div>
  )
}
