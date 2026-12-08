import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Bot, Play } from 'lucide-react'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { Guide } from '../components/Guide'
import MatchAnalysisDialog from '../components/MatchAnalysis'
import { Badge, Card, CardHeader, EmptyState, PageHeader, Stats, StatusDot } from '../components/ui'
import { LegResult } from '../components/LegResult'
import { api, type AutopilotDecision, type AutopilotLeg, type AutopilotStrategy } from '../lib/api'
import { refresh } from '../lib/settings'

const rupees = (v: number) => `₹${v.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
const pct = (v: number) => `${(v * 100).toFixed(1)}%`
const time = (iso: string | null | undefined) =>
  iso ? new Date(iso).toLocaleString('en-IN', { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'
const until = (iso: string | null | undefined) => {
  if (!iso) return '—'
  const minutes = Math.round((new Date(iso).getTime() - Date.now()) / 60000)
  return minutes <= 0 ? 'any moment' : `in ${minutes} min`
}

// What each Stake order status means, in plain words.
const ORDER_STATUS: Record<string, { label: string; tone: 'neutral' | 'accent' | 'warn' }> = {
  pending_approval: { label: 'Waiting for your approval', tone: 'warn' },
  approved: { label: 'Queued for the helper', tone: 'warn' },
  sent: { label: 'Sent to Stake…', tone: 'warn' },
  placed: { label: 'Placed on Stake', tone: 'accent' },
  failed: { label: 'Failed', tone: 'neutral' },
  rejected: { label: 'Rejected', tone: 'neutral' },
  blocked: { label: 'Blocked by a limit', tone: 'neutral' },
}

function OrderBadge({ status }: { status: string | null | undefined }) {
  if (!status) return null
  const s = ORDER_STATUS[status] ?? { label: status, tone: 'neutral' as const }
  return <Badge tone={s.tone}>{s.label}</Badge>
}

function Legs({ legs, onOpen }: { legs: AutopilotLeg[]; onOpen: (id: number) => void }) {
  return (
    <ul className="mt-2 space-y-1">
      {legs.map((leg, i) => (
        <li key={i} className="flex flex-wrap items-baseline gap-x-3 text-sm">
          {leg.match_id
            ? <button onClick={() => onOpen(leg.match_id)} className="font-medium hover:underline">{leg.pick}</button>
            : <span className="font-medium">{leg.pick}</span>}
          {leg.match !== leg.pick && <span className="text-zinc-500 dark:text-zinc-400">{leg.match} · {time(leg.kickoff_at)}</span>}
          <span className="tabular text-xs text-zinc-500">
            {leg.price != null ? `price ${leg.price.toFixed(2)}` : ''}{leg.p != null ? ` · model ${pct(leg.p)}` : ''}
            {leg.score ? ` · result ${leg.score}` : ''}
          </span>
          <LegResult status={leg.status} our={leg.our_result} stake={leg.stake_result} mismatch={leg.mismatch} />
        </li>
      ))}
    </ul>
  )
}

function Decision({ d, onOpen }: { d: AutopilotDecision; onOpen: (id: number) => void }) {
  return (
    <div className="rounded-lg border border-zinc-100 px-4 py-3 dark:border-zinc-800">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{d.type === 'multi' ? `${d.legs.length}-leg multi` : 'Single'}</span>
        <span className="tabular text-zinc-500">
          odds {d.price.toFixed(2)} · chance {pct(d.p)} · value {d.edge >= 0 ? '+' : ''}{pct(d.edge)} · stake {rupees(d.stake)}
          {' '}→ returns {rupees(d.stake * d.price)}
        </span>
        {d.order_id ? <OrderBadge status={d.order_status} /> : <Badge>Paper</Badge>}
      </div>
      <Legs legs={d.legs} onOpen={onOpen} />
      <div className="mt-1 text-xs text-zinc-500">{d.order_id ? `Stake order #${d.order_id}: ` : ''}{d.result}</div>
    </div>
  )
}

function StrategyRow({ s, onOpen }: { s: AutopilotStrategy; onOpen: (id: number) => void }) {
  const real = s.mode === 'auto' || s.mode === 'approve'
  return (
    <div className="px-5 py-4">
      <div className="flex flex-wrap items-center gap-2">
        <StatusDot tone={!s.enabled ? 'off' : s.created ? 'ok' : 'warn'} />
        <span className="text-sm font-medium">{s.name}</span>
        <Badge tone={real ? 'warn' : 'neutral'}>{s.mode === 'auto' ? 'Auto · real money' : s.mode === 'approve' ? 'Approve · real money' : 'Paper'}</Badge>
        {!s.enabled && <Badge>Off</Badge>}
        {s.model && <span className="text-xs text-zinc-500">model {s.model}</span>}
      </div>
      {s.enabled && s.analysed != null && (
        <div className="tabular mt-1 text-xs text-zinc-500">
          Analysed {s.analysed} upcoming matches · {s.priced ?? 0} have prices · {s.candidates ?? 0} picks passed the filters
        </div>
      )}
      <div className="mt-1 text-sm text-zinc-600 dark:text-zinc-300">
        {s.reason}
        {!s.enabled && <> <Link to="/" className="underline">Switch it on</Link></>}
      </div>
      {s.decisions.length > 0 && <div className="mt-3 space-y-2">{s.decisions.map((d, i) => <Decision key={i} d={d} onOpen={onOpen} />)}</div>}
    </div>
  )
}

export default function Autopilot() {
  const queryClient = useQueryClient()
  const [openMatch, setOpenMatch] = useState<number | null>(null)
  const [onlyActive, setOnlyActive] = useState(true)
  const data = useQuery({ queryKey: ['autopilot'], queryFn: api.autopilot, refetchInterval: refresh('fast') })
  const stake = useQuery({ queryKey: ['stake', 'status'], queryFn: api.stakeStatus, refetchInterval: refresh('fast') })
  const run = useMutation({
    mutationFn: api.runStrategies,
    onSettled: () => {
      queryClient.invalidateQueries({ queryKey: ['autopilot'] })
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
    },
  })

  const log = data.data?.log ?? []
  const orders = data.data?.orders ?? []
  const latest = log[0]
  const st = stake.data
  const show = (list: AutopilotStrategy[]) => (onlyActive ? list.filter((s) => s.enabled) : list)
  const realOn = latest?.strategies.filter((s) => s.enabled && s.mode !== 'paper') ?? []

  return (
    <>
      <PageHeader
        title="Autopilot"
        description="What the automatic betting does every cycle: matches analysed, picks made, why it bet or didn't, and each real bet's way to Stake."
        actions={
          <button onClick={() => run.mutate()} disabled={run.isPending}
            className="inline-flex items-center gap-1.5 rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink transition-colors hover:bg-accent-strong disabled:opacity-50">
            <Play className="size-3.5" />{run.isPending ? 'Running…' : 'Run cycle now'}
          </button>
        }
      />
      <Guide items={[
        {
          title: 'How a cycle works',
          body: 'Every 15 minutes (or when you click Run cycle now) each switched-on strategy takes its model\'s chances for every upcoming match, compares them with Stake\'s prices, keeps the picks with enough value, and builds its bet (a single, or a multi near its target odds). Paper strategies only record the bet. Auto strategies create a real Stake order straight away; the helper in your Stake tab places it within seconds, while Execution is on and within the limits in .env.',
          verdict: 'info',
        },
        {
          title: 'Real betting right now',
          body: 'Needs all three: Execution on (Stake page), the helper connected (a logged-in Stake tab open in Chrome), and at least one strategy switched on in Auto or Approve mode.',
          verdict: st?.execution_enabled && st?.helper?.connected && realOn.length ? 'good' : 'medium',
          verdictLabel: st?.execution_enabled && st?.helper?.connected && realOn.length ? 'Ready' : 'Not ready',
        },
      ]} />

      <Stats className="mb-6 grid-cols-1 sm:grid-cols-4">
        {[
          ['Execution', st?.execution_enabled ? 'ok' : 'off', st ? (st.execution_enabled ? 'On' : 'Off') : '…'],
          ['Stake helper', st?.helper?.connected ? 'ok' : 'bad', st?.helper?.connected ? `Connected · v${st.helper.version}` : 'Offline: open a Stake tab'],
          ['Real strategies on', realOn.length ? 'ok' : 'warn', realOn.length ? realOn.map((s) => s.name).join(', ') : 'None switched on'],
          ['Next cycle', 'ok', `${until(data.data?.next_cycle_at)} · last ${time(latest?.at)}`],
        ].map(([label, tone, text]) => (
          <div key={label} className="min-w-0 bg-zinc-900 px-5 py-3.5">
            <div className="flex items-center gap-2 text-[13px] text-zinc-400"><StatusDot tone={tone as 'ok'} />{label}</div>
            <div className="mt-1 text-sm font-medium text-zinc-100">{text}</div>
          </div>
        ))}
      </Stats>
      {run.isError && <p className="mb-4 text-sm text-rose-600">Cycle failed: {String(run.error)}</p>}

      <Card className="mb-6">
        <CardHeader
          title={latest ? `Latest cycle · ${time(latest.at)}${latest.trigger === 'button' ? ' (your click)' : ''}` : 'Latest cycle'}
          aside={
            <label className="flex items-center gap-2 text-xs text-zinc-500">
              <input type="checkbox" checked={onlyActive} onChange={(e) => setOnlyActive(e.target.checked)} />
              Only switched-on strategies
            </label>
          }
        />
        {!latest ? (
          <EmptyState icon={<Bot className="size-6" />} title="No cycle recorded yet"
            body="The next automatic cycle will appear here, or click Run cycle now." />
        ) : (
          <div className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {show(latest.strategies).map((s) => <StrategyRow key={s.name} s={s} onOpen={setOpenMatch} />)}
            {show(latest.strategies).length === 0 && <p className="px-5 py-4 text-sm text-zinc-500">No strategy is switched on.</p>}
          </div>
        )}
      </Card>

      <Card className="mb-6">
        <CardHeader title="Real Stake orders" aside={<Link to="/stake" className="text-xs underline">Stake page</Link>} />
        {orders.length === 0 ? (
          <p className="px-5 py-4 text-sm text-zinc-500">No real orders yet.</p>
        ) : (
          <div className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {orders.map((o) => (
              <div key={o.id} className="px-5 py-3">
                <div className="flex flex-wrap items-center gap-2 text-sm">
                  <span className="tabular text-zinc-500">#{o.id} · {time(o.created_at)}</span>
                  <span className="font-medium">{o.strategy ?? o.source}</span>
                  <span className="tabular">{rupees(o.amount)}{o.price ? ` @ ${o.price.toFixed(2)}` : ''}</span>
                  <OrderBadge status={o.status} />
                  {o.bet_status && o.bet_status !== 'open' && (
                    <Badge tone={o.bet_status === 'won' ? 'accent' : o.bet_status === 'lost' ? 'bad' : 'neutral'}>
                      {o.bet_status}{o.profit != null ? ` ${o.profit >= 0 ? '+' : ''}${rupees(o.profit)}` : ''}
                    </Badge>
                  )}
                  {o.stake_result && <span className="text-xs text-zinc-500">Stake says {o.stake_result}{o.stake_payout != null ? `, paid ${rupees(o.stake_payout)}` : ''}</span>}
                  {o.mismatch && <Badge tone="warn">our result differs from Stake</Badge>}
                </div>
                {o.legs ? <Legs legs={o.legs} onOpen={setOpenMatch} /> : <div className="mt-1 text-sm">{o.description}</div>}
                {o.status_detail && <div className="mt-1 text-xs text-zinc-500">{o.status_detail}</div>}
              </div>
            ))}
          </div>
        )}
      </Card>

      <Card>
        <CardHeader title={`Cycle history (${log.length})`} />
        <div className="divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
          {log.map((e) => {
            const active = e.strategies.filter((s) => s.enabled)
            const made = active.reduce((n, s) => n + s.created, 0)
            return (
              <details key={e.at} className="px-5 py-2.5">
                <summary className="cursor-pointer">
                  <span className="tabular">{time(e.at)}</span>
                  <span className="text-zinc-500"> · {e.trigger === 'button' ? 'your click' : 'automatic'} · {active.length} strategies on · {made} bets made · {e.settled} settled</span>
                </summary>
                <div className="mt-2 divide-y divide-zinc-100 rounded-lg border border-zinc-100 dark:divide-zinc-800 dark:border-zinc-800">
                  {active.map((s) => <StrategyRow key={s.name} s={s} onOpen={setOpenMatch} />)}
                </div>
              </details>
            )
          })}
        </div>
      </Card>

      {openMatch !== null && <MatchAnalysisDialog matchId={openMatch} onClose={() => setOpenMatch(null)} />}
    </>
  )
}
