import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Eye, HelpCircle, Play, RotateCcw, TrendingUp } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { rupees } from '../lib/format'
import { api, type SlipPreview, type StrategyRow } from '../lib/api'
import { useResettable } from '../lib/hooks'
import GrowthCalculator from './GrowthCalculator'
import MatchAnalysisDialog from './MatchAnalysis'
import { Badge, Card, CardHeader, SignedRupees, StatusDot } from './ui'
import { refresh, setting } from '../lib/settings'
import { oddsRange } from '../lib/odds'

const MODES: { value: StrategyRow['mode']; label: string; hint: string }[] = [
  { value: 'paper', label: 'Paper', hint: 'Simulated bets only' },
  { value: 'approve', label: 'Approve', hint: 'Real bets, each waits for your click on the Approvals page' },
  { value: 'auto', label: 'Auto', hint: 'Real bets sent straight to Stake (within the caps, while Execution is ON)' },
]

function Switch({ on, onChange }: { on: boolean; onChange: (v: boolean) => void }) {
  return (
    <button role="switch" aria-checked={on} onClick={() => onChange(!on)}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${on ? 'bg-accent' : 'bg-zinc-700'}`}>
      <span className={`absolute top-0.5 size-4 rounded-full bg-white shadow transition-all ${on ? 'left-[18px]' : 'left-0.5'}`} />
    </button>
  )
}

/** The whole strategy in plain words. */
function summary(s: StrategyRow, limit: number | null | undefined): string {
  const steps = setting<{ min_legs: number; fewer_matches: boolean; own_value_step: boolean; min_leg_value: number }>('strategies.simple')
  const fewer = steps.fewer_matches && s.multi_legs > steps.min_legs ? ` (at least ${steps.min_legs} when ${s.multi_legs} don't fit)` : ''
  const matches = s.multi_legs ? `${s.multi_legs} matches${fewer}` : 'any number of matches'
  // A slip may also take a pick one of the models disputes (strategies.simple.real_ / paper_max_disagreement).
  const allowed = setting<number>(`strategies.simple.${s.mode === 'paper' ? 'paper' : 'real'}_max_disagreement`)
  const checked = allowed >= 1 ? 'by the chance of its own model (the other models may disagree)' : 'checked by every model'
  const slip = s.target_odds
    ? `Builds multi slips of ${matches} with total odds of at most ${s.target_odds}: the matches and bets (home/draw/away, over/under 2.5, both teams score) that give the slip the best chance of winning, ${checked}.`
    : `Builds multi slips of the ${s.multi_legs} likeliest picks (${fewer ? `at least ${steps.min_legs}, ` : ''}no limit on the total odds), ${checked}.`
  const value = steps.min_leg_value <= -1 ? ''
    : ` Every pick needs value after the pick correction${steps.own_value_step ? '; when no slip fits from those, value by the model\'s own chance is enough' : ''}.`
  const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`
  const stake = `Each flow starts with a ₹${s.starting_bet ?? 1} slip; when a slip wins, its stake${s.reinvest_pct >= 100 ? ' and all its winnings go' : ` plus ${s.reinvest_pct}% of its winnings goes`} on the next slip of the flow, up to ${plural(s.max_slips_per_flow, 'slip')}; then the flow stops and keeps the winnings. A loss ends the flow. Up to ${plural(s.max_flows_per_day, 'new flow')} a day.`
  const money = s.mode === 'paper' ? 'Pretend money only.'
    : `Real money${s.mode === 'auto' ? ', sent automatically' : ', each slip waits for your click'}${limit != null ? `; never more than ₹${limit} a slip (your .env limit)` : ''}.`
  return `${slip}${value} ${stake} ${money}`
}

// A preview made with any of these different from now is out of date and is hidden.
const STALE_KEYS: (keyof StrategyRow)[] = ['mode', 'target_odds', 'multi_legs', 'starting_bet', 'max_slips_per_flow', 'max_flows_per_day', 'pick_by', 'kind']

const pctText = (v: number) => `${(v * 100).toFixed(1)}%`

/** What the strategy would bet right now: the multi slip or the singles, each match clickable. */
function Preview({ data, onOpen }: { data: SlipPreview; onOpen: (matchId: number) => void }) {
  return (
    <div className="mt-3 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800">
      <div className="mb-2 text-xs text-zinc-500 dark:text-zinc-400">
        Analysed {data.analysed} upcoming matches · {data.priced} with prices · {data.candidates} picks passed the filters
        {data.target_window && ` · looking for total odds ${oddsRange(data.target_window)}${data.target_window[0] > 1 ? ` (target ${data.target_odds}×)` : ''}`}
        {` · preview made ${new Date(data.made_at).toLocaleTimeString()}`}
      </div>
      {data.bets.length === 0 && <p className="text-zinc-500">Nothing to bet right now{data.notes.length ? `: ${data.notes.join('; ')}` : ''}.</p>}
      {data.skipped && <p className="mt-1 text-xs text-zinc-400">Also: {data.skipped}.</p>}
      {data.bets.map((b, i) => (
        <div key={i} className="mb-3 last:mb-0">
          {b.type === 'multi' && (
            <div className="mb-1.5 flex flex-wrap gap-x-4 gap-y-1 text-xs">
              <span className="font-semibold">Multi · {b.legs.length} legs</span>
              <span>Total odds <b className="tabular">{b.price.toFixed(2)}</b></span>
              <span>Model chance <b className="tabular">{pctText(b.p)}</b></span>
              <span className={b.edge > 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600'}>Value {b.edge > 0 ? '+' : ''}{pctText(b.edge)}</span>
              <span>Stake ₹{b.stake} → returns ₹{b.returns.toLocaleString('en-IN')}</span>
            </div>
          )}
          <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {b.legs.map((l) => (
              <li key={`${l.match_id}-${l.market}`} className="flex items-start justify-between gap-3 py-2">
                <button onClick={() => onOpen(l.match_id)} className="min-w-0 text-left hover:underline" title="Open the match analysis">
                  <div className="font-medium">{l.pick}</div>
                  <div className="text-xs text-zinc-500">
                    {l.match} · {new Date(l.kickoff_at ?? l.date).toLocaleString('en-GB', { weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}
                  </div>
                  <div className="text-xs text-zinc-500">model chance {pctText(l.p)} · fair odds {l.fair_price}{b.type === 'single' ? ` · stake ₹${b.stake}` : ''}</div>
                </button>
                <div className="shrink-0 text-right">
                  <div className="tabular font-medium">{l.price.toFixed(2)}</div>
                  <div className={`tabular text-xs ${l.edge >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600'}`}>{l.edge >= 0 ? '+' : ''}{pctText(l.edge)}</div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  )
}

/** Everything you set: the number of matches and the total odds at most, stake per slip, slips per flow and flows per
 *  day. The system does the rest: every model checks every match, the likeliest slip of that many matches at or under
 *  the odds is bet, and each win rolls onto the next slip of its flow until the flow has made its slips. */
function SimpleSetup({ s, onSave }: { s: StrategyRow; onSave: (body: Partial<StrategyRow>) => Promise<unknown> }) {
  const maxLegs = setting<number>('strategies.simple.max_legs')
  const minLegs = setting<number>('strategies.simple.min_legs')
  const flows = setting<{ max_slips_per_flow: number; max_flows_per_day: number }>('strategies.flows')
  const perMatch = s.target_odds && s.multi_legs ? Math.pow(s.target_odds, 1 / s.multi_legs) : null
  return (
    <div className="mt-3 flex flex-wrap items-start gap-4 rounded-lg border border-emerald-500/40 bg-emerald-500/5 p-3">
      <NumberField label="Matches per slip" value={s.multi_legs ?? minLegs} step={1} min={minLegs} max={maxLegs}
        hint={`${minLegs} to ${maxLegs} matches on a slip, one bet per match (home/draw/away, over/under 2.5 or both teams score: whichever the models rate likeliest).${setting<boolean>('strategies.simple.fewer_matches') ? ` When that many don't fit, the slip has fewer, at least ${minLegs}.` : ''}`}
        onSave={(v) => onSave({ multi_legs: v })} />
      <NumberField label="Total odds at max" value={s.target_odds ?? 0} step={0.5} suffix="×"
        hint="All the matches' odds multiplied together. The slip with the best chance of winning whose total odds are at or under this is picked. 0 = no limit: just the likeliest picks."
        onSave={(v) => onSave({ target_odds: v })} />
      {perMatch !== null && (
        <div className="pt-7 text-xs text-zinc-500 dark:text-zinc-400">at most ≈ {perMatch.toFixed(2)} odds a match on average</div>
      )}
      <NumberField label="Stake per slip" value={s.starting_bet ?? 1} step={1} suffix="₹"
        hint="What the first slip of each flow bets. When a slip wins, its winnings go on the next slip of the flow. Real bets are also capped by your Stake wallet (and a per-bet limit, if you set one in .env)."
        onSave={(v) => onSave({ starting_bet: v })} />
      <NumberField label="Slips per flow" value={s.max_slips_per_flow} step={1} min={1} max={flows.max_slips_per_flow}
        hint="How many times a flow rolls its winnings on. Each win goes on the next slip; after this many slips the flow stops and keeps everything it won. A loss ends the flow early. 1 = no rolling on: every slip stands alone."
        onSave={(v) => onSave({ max_slips_per_flow: v })} />
      <NumberField label="Flows per day" value={s.max_flows_per_day} step={1} min={1} max={flows.max_flows_per_day}
        hint="How many separate flows may start a day, each with a new slip at the stake per slip and its own matches. A win rolling on never counts as a new flow. Fewer flows = less money out at once."
        onSave={(v) => onSave({ max_flows_per_day: v })} />
      <NumberField label="Pause after a drop of" value={s.drawdown_stop_pct} step={5} suffix="%" min={1} max={100}
        hint={`The strategy pauses when its ${s.mode === 'paper' ? 'paper' : 'real-money'} pot falls this far below its highest point (real money and paper keep separate pots). 100 = only when the whole pot is gone. Resume starts the count again from the pot at that moment.`}
        onSave={(v) => onSave({ drawdown_stop_pct: v })} />
    </div>
  )
}

const clock = (at: string) => new Date(at).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit' })
const dayAndTime = (at: string) => new Date(at).toLocaleString('en-GB', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

/** What the latest automatic check found and why it did or didn't bet, so a day without bets explains itself. */
function LastCheck({ s, nextAt }: { s: StrategyRow; nextAt?: string }) {
  const check = s.last_check
  if (!s.enabled || !check) return null
  const lastSlip = s.tracker?.last_slip_at
  return (
    <div className="mt-3 flex items-start gap-2.5 text-xs">
      <span className="pt-1"><StatusDot tone={check.created ? 'ok' : 'off'} /></span>
      <div className="min-w-0 max-w-3xl space-y-0.5">
        <p className="text-zinc-300">Checked at {clock(check.at)}. {check.reason}</p>
        <p className="text-zinc-500">
          {check.analysed != null && <>{check.analysed} upcoming matches · {check.priced ?? 0} with odds · {check.candidates ?? 0} {check.candidates === 1 ? 'pick' : 'picks'} passed every rule · </>}
          {lastSlip ? `last slip ${dayAndTime(lastSlip)}` : 'no slip yet'}
          {nextAt && ` · next check ${clock(nextAt)}`}
          {' · '}<Link to="/slips" className="underline underline-offset-2 hover:text-zinc-200">See what each rule removed</Link>
        </p>
      </div>
    </div>
  )
}

/** Testing tracker: money in and out, slips by result, and the flows (compounding chains). One kind of money at a
 *  time: the strategy's own (real in Approve or Auto, else pretend); the other kind gets a line of its own. */
function Tracker({ s }: { s: StrategyRow }) {
  const t = s.tracker
  if (!t) return null
  const other = t.other
  const tiles: [string, ReactNode, string][] = [
    ['Slips', `${t.slips}`, `${t.won} won · ${t.lost} lost · ${t.open} open`],
    ['Staked', rupees(t.staked), 'on finished slips'],
    ['Returned', rupees(t.returned), 'from winning slips'],
    ['Profit', <SignedRupees key="profit" value={t.profit} />, 'finished slips'],
    ['In play', rupees(t.in_play), `pays ${rupees(t.in_play_returns)} if all win`],
    ['Flows today', `${t.flows_today} of ${s.max_flows_per_day}`,
      t.flows_banked ? `${t.flows_banked} flow${t.flows_banked > 1 ? 's' : ''} won all ${s.max_slips_per_flow} slips and banked` : `each up to ${s.max_slips_per_flow} slip${s.max_slips_per_flow > 1 ? 's' : ''}`],
    ['Longest flow', t.longest_chain ? `${t.longest_chain} slip${t.longest_chain > 1 ? 's' : ''}` : '—',
      t.waiting_to_roll ? `${t.waiting_to_roll} ${t.waiting_to_roll === 1 ? 'win' : 'wins'} (${rupees(t.waiting_amount)}) waiting to roll on` : 'wins in a row, compounding'],
  ]
  const tone: Record<string, string> = { won: 'text-emerald-600 dark:text-emerald-400', lost: 'text-rose-600', open: 'text-amber-600' }
  return (
    <div className="mt-4">
      <h3 className="mb-2 text-xs font-medium text-zinc-300">{t.money === 'real' ? 'Real money on Stake' : 'Paper (pretend money)'}</h3>
      <dl className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
        {tiles.map(([k, v, hint]) => (
          <div key={k}>
            <dt className="text-xs text-zinc-500 dark:text-zinc-400">{k}</dt>
            <dd className="tabular font-medium">{v}</dd>
            <dd className="text-xs text-zinc-500 dark:text-zinc-400">{hint}</dd>
          </div>
        ))}
      </dl>
      {t.recent.length > 0 && (
        <div className="mt-2 flex flex-wrap gap-2 text-xs">
          {t.recent.map((r) => (
            <span key={r.id} title={new Date(r.at).toLocaleString()} className="rounded-md border border-zinc-200 px-2 py-0.5 dark:border-zinc-800">
              #{r.id} · ₹{r.stake} @ {r.price.toFixed(2)}{r.step > 1 ? ` · slip ${r.step} of its flow` : ''} · <span className={tone[r.status] ?? ''}>{r.status}</span>
            </span>
          ))}
        </div>
      )}
      {other && (
        <p className="mt-2 text-xs text-zinc-500">
          {t.money === 'real' ? 'Also on paper (pretend money)' : 'Also with real money on Stake'}: {other.slips} {other.slips === 1 ? 'slip' : 'slips'}, {other.won} won, {other.lost} lost{other.open ? `, ${other.open} open` : ''} · <SignedRupees value={other.profit} /> on {rupees(other.staked)} staked
        </p>
      )}
    </div>
  )
}

function StrategyRowView({ s, limit, nextAt }: { s: StrategyRow; limit: number | null | undefined; nextAt?: string }) {
  const queryClient = useQueryClient()
  const [openMatch, setOpenMatch] = useState<number | null>(null)
  const preview = useMutation({ mutationFn: () => api.previewStrategy(s.id) })
  const [showGrowth, setShowGrowth] = useState(false)
  const update = useMutation({
    mutationFn: (body: Parameters<typeof api.updateStrategy>[1]) => api.updateStrategy(s.id, body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['strategies'] }),
  })
  // The setup fields save through their own mutation and show a refusal under the field itself (NumberField).
  const save = useMutation({
    mutationFn: (body: Parameters<typeof api.updateStrategy>[1]) => api.updateStrategy(s.id, body),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['strategies'] }),
  })
  const setMode = (mode: StrategyRow['mode']) => {
    if (mode !== 'paper' && mode !== s.mode) {
      const ok = window.confirm(
        `Switch "${s.name}" to ${mode.toUpperCase()} mode?\n\nThis uses REAL money on Stake` +
          (mode === 'auto' ? ', with no approval click' : '') +
          '. Bets still respect the .env caps and only go out while Execution is ON on the Stake page.',
      )
      if (!ok) return
    }
    update.mutate({ mode, confirm_real_money: mode !== 'paper' })
  }

  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-center gap-3">
        <Switch on={s.enabled} onChange={(v) => update.mutate({ enabled: v })} />
        <div className="min-w-0 flex-1">
          <div className="font-medium">{s.name}</div>
          <p className="max-w-3xl text-xs text-zinc-500 dark:text-zinc-400">{summary(s, s.mode === 'paper' ? undefined : limit)}</p>
        </div>
        <div className="flex rounded-lg border border-zinc-200 p-0.5 text-xs dark:border-zinc-800">
          {MODES.map((m) => (
            <button key={m.value} title={m.hint} onClick={() => setMode(m.value)}
              className={`rounded-md px-2.5 py-1 ${s.mode === m.value
                ? m.value === 'paper' ? 'bg-zinc-700/80 text-zinc-50' : 'bg-amber-400 text-zinc-950'
                : 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800'}`}>
              {m.label}
            </button>
          ))}
        </div>
      </div>

      <LastCheck s={s} nextAt={nextAt} />
      <SimpleSetup s={s} onSave={(body) => save.mutateAsync(body)} />
      <div className="mt-3 flex flex-wrap items-center gap-2">
        <button onClick={() => preview.mutate()} disabled={preview.isPending}
          className="flex items-center gap-1 rounded-md border border-zinc-200 px-2.5 py-1.5 text-xs hover:bg-zinc-50 disabled:opacity-40 dark:border-zinc-800 dark:hover:bg-zinc-800">
          <Eye className="size-3.5" /> {preview.isPending ? 'Analysing every match with every model…' : 'Preview the next slip'}
        </button>
        <button onClick={() => setShowGrowth(!showGrowth)} aria-expanded={showGrowth}
          className={`flex items-center gap-1 rounded-md border px-2.5 py-1.5 text-xs ${showGrowth
            ? 'border-accent/60 bg-accent-soft text-zinc-50'
            : 'border-zinc-200 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-800'}`}>
          <TrendingUp className="size-3.5" /> {showGrowth ? 'Hide growth' : 'Growth'}
        </button>
      </div>
      {showGrowth && (
        <GrowthCalculator name={s.name} startingBet={s.starting_bet ?? 1} odds={s.target_odds || 5} reinvestPct={s.reinvest_pct}
          slipsPerFlow={s.max_slips_per_flow}
          onApply={(v) => update.mutate(v)} />
      )}
      {preview.data && (STALE_KEYS.some((k) => JSON.stringify(preview.data.strategy[k]) !== JSON.stringify(s[k]))
        ? <p className="mt-3 text-xs text-amber-600">Settings changed since the last preview. Press Preview again.</p>
        : <Preview data={preview.data} onOpen={setOpenMatch} />)}
      {preview.error && <p className="mt-2 text-xs text-rose-600">{(preview.error as Error).message}</p>}
      {openMatch !== null && <MatchAnalysisDialog matchId={openMatch} onClose={() => setOpenMatch(null)} />}

      <Tracker s={s} />

      {s.paused_reason && (
        <div className="mt-3 flex items-center gap-2 rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950 dark:text-amber-200">
          {s.paused_reason}
          <button onClick={() => update.mutate({ resume: true })} className="ml-auto flex items-center gap-1 font-medium underline-offset-2 hover:underline">
            <RotateCcw className="size-3" /> Resume
          </button>
        </div>
      )}
      {update.error && <p className="mt-2 text-xs text-rose-600">{(update.error as Error).message}</p>}
    </li>
  )
}

/** A field label with a hover explanation. */
function Label({ text, hint }: { text: string; hint?: string }) {
  return (
    <span className="mb-1 flex items-center gap-1 text-xs text-zinc-500 dark:text-zinc-400" title={hint}>
      {text}{hint && <HelpCircle className="size-3 shrink-0 opacity-60" aria-label={hint} />}
    </span>
  )
}

/** A number that saves when you press Enter or leave the field. Until then it is outlined (not saved yet); Escape
 *  puts the saved value back. A value outside min-max, or one the server refuses, snaps back to the saved value with
 *  the reason under the field, so what the field shows is always what the strategy uses. */
function NumberField({ label, value, step, onSave, suffix, hint, min, max }: {
  label: string; value: number; step: number; onSave: (v: number) => Promise<unknown>; suffix?: string; hint?: string
  min?: number; max?: number
}) {
  const [local, setLocal] = useResettable(String(value), value)
  const [error, setError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const unsaved = !saving && local !== String(value)

  const commit = async () => {
    const v = Number(local)
    if (local === String(value)) return
    const reason = local.trim() === '' || Number.isNaN(v) ? 'Enter a number'
      : min !== undefined && v < min ? `At least ${min}` : max !== undefined && v > max ? `At most ${max}` : null
    if (!reason && v === value) {  // "5.0" for 5: nothing to save
      setLocal(String(value))
      return
    }
    if (reason) {
      setLocal(String(value))
      setError(`${reason}; kept ${value}.`)
      return
    }
    setSaving(true)
    try {
      await onSave(v)
      setError(null)
    } catch (e) {
      setLocal(String(value))
      setError(`${(e as Error).message}; kept ${value}.`)
    } finally {
      setSaving(false)
    }
  }

  return (
    <label className="block">
      <Label text={label} hint={hint} />
      <div className="flex items-center gap-1">
        <input type="number" step={step} min={min} max={max} value={local} disabled={saving}
          aria-invalid={error ? true : undefined}
          title={unsaved ? 'Not saved yet: press Enter or click elsewhere to save, Escape to undo' : undefined}
          onChange={(e) => { setLocal(e.target.value); setError(null) }}
          onBlur={() => { void commit() }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur()
            if (e.key === 'Escape') { setLocal(String(value)); setError(null) }
          }}
          className={`tabular w-20 rounded-md border bg-transparent px-2 py-1 text-sm disabled:opacity-60 ${unsaved
            ? 'border-amber-400 ring-1 ring-amber-400/40' : error ? 'border-rose-500' : 'border-zinc-200 dark:border-zinc-800'}`} />
        {suffix && <span className="text-xs text-zinc-500">{suffix}</span>}
      </div>
      {/* w-0 min-w-full: the note wraps inside the field's width, so it never widens the field and moves the others */}
      {unsaved && <span className="mt-1 block w-0 min-w-full text-[11px] leading-snug text-amber-500">Not saved · Enter to save</span>}
      {error && <span role="alert" className="mt-1 block w-0 min-w-full text-[11px] leading-snug text-rose-500">{error}</span>}
    </label>
  )
}

export default function StrategyControls() {
  const queryClient = useQueryClient()
  const strategies = useQuery({ queryKey: ['strategies'], queryFn: api.strategies, refetchInterval: refresh('medium') })
  const automation = useQuery({ queryKey: ['automation'], queryFn: api.automation, refetchInterval: refresh('normal') })
  const run = useMutation({
    mutationFn: api.runStrategies,
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ['strategies'] })
      queryClient.invalidateQueries({ queryKey: ['ledger'] })
    },
  })
  const stake = useQuery({ queryKey: ['stake', 'status'], queryFn: api.stakeStatus, refetchInterval: refresh('fast') })
  const exposure = useQuery({ queryKey: ['exposure'], queryFn: api.exposure, refetchInterval: refresh('normal') })
  const a = automation.data
  const live = (strategies.data ?? []).filter((s) => s.enabled && s.mode !== 'paper')
  const st = stake.data
  const currency = st?.limits.currency ?? 'inr'
  const balance = st?.helper?.balances?.available?.[currency]
  const vault = st?.helper?.balances?.vault?.[currency]
  const sure = setting<{ enabled: boolean; above: number; min_chance: number; min_edge: number }>('strategies.sure_mode')
  const sureOn = sure.enabled && balance !== undefined && balance > sure.above

  return (
    <Card>
      <CardHeader
        title="Strategies"
        aside={
          <div className="flex items-center gap-3 text-xs text-zinc-500">
            {live.length > 0 && <Badge tone="warn">{live.length} on real money</Badge>}
            <span title={a?.last_error ? a.last_error.error : undefined}>
              {a?.last_cycle ? `Last run ${new Date(a.last_cycle.at).toLocaleTimeString()}` : 'Automation starting…'}
              {a?.last_error ? ' · error' : ''}
            </span>
            <button onClick={() => run.mutate()} disabled={run.isPending}
              className="flex items-center gap-1 rounded-md border border-zinc-200 px-2 py-1 hover:bg-zinc-50 disabled:opacity-40 dark:border-zinc-800 dark:hover:bg-zinc-800">
              <Play className="size-3" /> Run now
            </button>
          </div>
        }
      />
      <div className="grid grid-cols-2 gap-3 border-b border-zinc-100 px-5 py-3 text-sm sm:grid-cols-5 dark:border-zinc-800">
        {[
          ['Stake wallet', balance === undefined ? (st?.helper?.connected ? '—' : 'helper offline') : rupees(balance),
            st?.helper?.last_seen ? `read ${new Date(st.helper.last_seen).toLocaleTimeString()}` : 'from your Stake tab'],
          ['In open Stake bets', exposure.data ? rupees(exposure.data.real.stake) : '…',
            exposure.data ? `pays ${rupees(exposure.data.real.potential_payout)} if all win` : ''],
          ['Vault', vault === undefined ? '—' : rupees(vault), 'not used for bets'],
          ['Per-bet limit', st ? (st.limits.max_bet == null ? 'None' : rupees(st.limits.max_bet)) : '…',
            st ? `${st.bets_today}${st.limits.max_bets_per_day == null ? '' : `/${st.limits.max_bets_per_day}`} real bets today` : ''],
          st?.limits.budget == null
            ? ['Sent to Stake so far', st ? rupees(st.spent_total) : '…', st ? 'no total limit' : '']
            : ['Test budget left', rupees(st.budget_left ?? 0), `${rupees(st.spent_total)} of ${rupees(st.limits.budget)} used`],
        ].map(([k, v, hint]) => (
          <div key={k}>
            <div className="text-xs text-zinc-500 dark:text-zinc-400">{k}</div>
            <div className="tabular font-medium">{v}</div>
            <div className="text-xs text-zinc-500 dark:text-zinc-400">{hint}</div>
          </div>
        ))}
      </div>
      {sure.enabled && (
        <div className={`flex flex-wrap items-center gap-2 border-b border-zinc-100 px-5 py-2 text-xs dark:border-zinc-800 ${sureOn ? '' : 'text-zinc-500 dark:text-zinc-400'}`}>
          <Badge tone={sureOn ? 'warn' : undefined}>{sureOn ? 'Only very sure: on' : 'Only very sure: off'}</Badge>
          <span>
            {sureOn ? 'Your Stake wallet is above ' : 'Starts when your Stake wallet goes above '}{rupees(sure.above)}: every strategy then
            only bets a single or a whole multi slip with a {Math.round(sure.min_chance * 100)}%+ chance of winning (after the
            correction from past picks) and {Math.round(sure.min_edge * 100)}%+ value. Change it in Settings (strategies.sure_mode).
          </span>
        </div>
      )}
      <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
        {(strategies.data ?? []).map((s) => <StrategyRowView key={s.id} s={s} limit={st?.limits.max_bet} nextAt={a?.next_cycle_at} />)}
      </ul>
      <p className="border-t border-zinc-100 px-5 py-3 text-xs text-zinc-500 dark:border-zinc-800 dark:text-zinc-400">
        Every 15 minutes the app settles finished bets and lets switched-on strategies pick new ones from the model's
        predictions. Paper bets are simulated. Approve and Auto use real money on Stake and stay within your .env caps and
        your Stake wallet balance. Every strategy can bet singles or one multi slip.
      </p>
    </Card>
  )
}
