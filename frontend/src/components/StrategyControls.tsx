import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Archive, Eye, HelpCircle, Play, RotateCcw, TrendingUp } from 'lucide-react'
import { useEffect, useState } from 'react'
import { api, type SlipPreview, type StrategyRow } from '../lib/api'
import GrowthCalculator from './GrowthCalculator'
import MatchAnalysisDialog from './MatchAnalysis'
import { Badge, Card, CardHeader } from './ui'
import { modelLabel } from '../lib/models'
import { refresh, setting } from '../lib/settings'

const rupees = (v: number) => `₹${v.toLocaleString('en-IN', { maximumFractionDigits: 0 })}`
const MODES: { value: StrategyRow['mode']; label: string; hint: string }[] = [
  { value: 'paper', label: 'Paper', hint: 'Simulated bets only' },
  { value: 'approve', label: 'Approve', hint: 'Real bets, each waits for your click on the Stake page' },
  { value: 'auto', label: 'Auto', hint: 'Real bets sent straight to Stake (within the caps, while Execution is ON)' },
]

function Switch({ on, onChange }: { on: boolean; onChange: (v: boolean) => void }) {
  return (
    <button role="switch" aria-checked={on} onClick={() => onChange(!on)}
      className={`relative h-5 w-9 shrink-0 rounded-full transition-colors ${on ? 'bg-emerald-500' : 'bg-zinc-300 dark:bg-zinc-700'}`}>
      <span className={`absolute top-0.5 size-4 rounded-full bg-white shadow transition-all ${on ? 'left-[18px]' : 'left-0.5'}`} />
    </button>
  )
}

/** A slider that only saves when you let go. */
function ReinvestSlider({ value, onCommit }: { value: number; onCommit: (v: number) => void }) {
  const [local, setLocal] = useState(value)
  useEffect(() => setLocal(value), [value])
  return (
    <div className="flex items-center gap-3">
      <input type="range" min={0} max={100} step={5} value={local} className="w-full accent-emerald-500"
        onChange={(e) => setLocal(Number(e.target.value))}
        onMouseUp={() => onCommit(local)} onTouchEnd={() => onCommit(local)} onKeyUp={() => onCommit(local)} />
      <span className="tabular w-10 text-right text-sm font-medium">{local}%</span>
    </div>
  )
}

function Segmented<T extends string>({ value, options, onChange }: {
  value: T; options: { value: T; label: string; hint: string }[]; onChange: (v: T) => void
}) {
  return (
    <div className="flex rounded-lg border border-zinc-200 p-0.5 text-xs dark:border-zinc-800">
      {options.map((o) => (
        <button key={o.value} title={o.hint} onClick={() => o.value !== value && onChange(o.value)}
          className={`rounded-md px-2.5 py-1 ${value === o.value ? 'bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900' : 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800'}`}>
          {o.label}
        </button>
      ))}
    </div>
  )
}

const MARKET_SHORT: Record<string, string> = { '1x2': 'home/draw/away', ou25: 'over/under 2.5 goals', btts: 'both teams score' }

/** The whole strategy in plain words, from its current settings. */
function summary(s: StrategyRow, limit: number | undefined): string {
  const pct = (v: number) => `${Math.round(v * 100)}%`
  const tol = setting<number>('strategies.multi.target_tolerance')
  const what = s.bet_style === 'multi'
    ? s.target_odds
      ? `Bets one multi slip: matches whose odds multiply to about ${s.target_odds} (${(s.target_odds * (1 - tol)).toFixed(1)}–${(s.target_odds * (1 + tol)).toFixed(1)}); every match on it must win.`
      : `Bets one multi slip of ${s.multi_legs} matches; every match on it must win.`
    : 'Bets on single matches.'
  const legValue = s.bet_style === 'multi' ? (s.leg_min_edge ?? 0) : s.min_edge
  const each = `Markets: ${s.markets.map((m) => MARKET_SHORT[m] ?? m).join(', ')}. Each pick must be ${pct(s.min_prob)}–${pct(s.max_prob)} likely by ${modelLabel(s.model)}, priced ${s.min_price}–${s.max_price}, `
    + `and pay ${pct(legValue)}+ more than the model's fair price${s.bet_style === 'multi' ? `; the whole slip ${pct(s.min_edge)}+ more` : ''}.`
  const stake = s.kind === 'compound'
    ? `Stake: ₹${s.starting_bet ?? 1}; after a win the next bet is the last one plus ${s.reinvest_pct}% of its profit (the rest is banked); after a loss back to ₹${s.starting_bet ?? 1}. One bet at a time.`
    : s.kind === 'kelly'
    ? `Stake: sized by how much value the model sees (${s.kelly_fraction}× Kelly), at most ₹${s.max_stake}.`
    : `Stake: ${s.stake_pct}% of this strategy's pot per ${s.bet_style === 'multi' ? 'slip' : 'bet'}, at most ₹${s.max_stake}.`
  const money = s.mode === 'paper' ? 'Pretend money only.'
    : `Real money${s.mode === 'auto' ? ', sent automatically' : ', each bet waits for your click'}${limit !== undefined ? `; never more than ₹${limit} a bet (your .env limit)` : ''}.`
  return `${what} ${each} ${stake} ${money}`
}

// A preview made with any of these different from now is out of date and is hidden.
const STALE_KEYS: (keyof StrategyRow)[] = ['model', 'mode', 'bet_style', 'kind', 'target_odds', 'multi_legs', 'leg_min_edge',
  'min_edge', 'min_prob', 'max_prob', 'min_price', 'max_price', 'markets', 'leagues', 'starting_bet', 'stake_pct',
  'kelly_fraction', 'max_stake', 'reinvest_pct', 'max_bets_per_day']

const pctText = (v: number) => `${(v * 100).toFixed(1)}%`

/** What the strategy would bet right now: the multi slip or the singles, each match clickable. */
function Preview({ data, onOpen }: { data: SlipPreview; onOpen: (matchId: number) => void }) {
  return (
    <div className="mt-3 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800">
      <div className="mb-2 text-xs text-zinc-500 dark:text-zinc-400">
        Analysed {data.analysed} upcoming matches · {data.priced} with prices · {data.candidates} picks passed the filters
        {data.target_window && ` · looking for total odds ${data.target_window[0]}–${data.target_window[1]} (target ${data.target_odds}×)`}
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

function StrategyRowView({ s, limit, models }: { s: StrategyRow; limit: number | undefined; models: string[] }) {
  const queryClient = useQueryClient()
  const [openMatch, setOpenMatch] = useState<number | null>(null)
  const preview = useMutation({ mutationFn: () => api.previewStrategy(s.id) })
  const [showGrowth, setShowGrowth] = useState(false)
  const update = useMutation({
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
  const b = s.bankroll
  const placedCount = (s.bets.won ?? 0) + (s.bets.lost ?? 0)

  return (
    <li className="px-5 py-4">
      <div className="flex flex-wrap items-center gap-3">
        <Switch on={s.enabled} onChange={(v) => update.mutate({ enabled: v })} />
        <div className="min-w-0 flex-1">
          <div className="font-medium">{s.name}</div>
          <p className="max-w-3xl text-xs text-zinc-500 dark:text-zinc-400">
            {summary(s, s.mode === 'paper' ? undefined : limit)}
            {s.kind === 'compound' && ` Next bet: ₹${s.next_ladder_stake ?? s.starting_bet ?? 1}.`}
          </p>
        </div>
        <div className="flex rounded-lg border border-zinc-200 p-0.5 text-xs dark:border-zinc-800">
          {MODES.map((m) => (
            <button key={m.value} title={m.hint} onClick={() => setMode(m.value)}
              className={`rounded-md px-2.5 py-1 ${s.mode === m.value
                ? m.value === 'paper' ? 'bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900' : 'bg-amber-500 text-white'
                : 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800'}`}>
              {m.label}
            </button>
          ))}
        </div>
      </div>

      <div className="mt-3 flex flex-wrap items-end gap-4">
        <label className="block">
          <Label text="Model" hint="Whose chances this strategy bets with. The Models page compares them; ML ensemble scores best in the backtest." />
          <select value={s.model} onChange={(e) => update.mutate({ model: e.target.value })}
            className="mt-0.5 block rounded-md border border-zinc-200 bg-transparent px-2 py-1 text-sm dark:border-zinc-800">
            {(models.includes(s.model) ? models : [s.model, ...models]).map((m) => <option key={m} value={m}>{modelLabel(m)}</option>)}
          </select>
        </label>
        <div>
          <Label text="Bet type" hint="Single bets: one bet per match. Multi: one slip combining several matches, all must win." />
          <Segmented value={s.bet_style} onChange={(v) => update.mutate({ bet_style: v })} options={[
            { value: 'singles', label: 'Individual bets', hint: 'One bet per pick' },
            { value: 'multi', label: 'Multi bet', hint: 'One slip combining several matches' },
          ]} />
        </div>
        {s.bet_style === 'multi' && (
          <NumberField label="Target total odds" value={s.target_odds ?? 0} step={0.5} suffix="×"
            hint={`The odds of all matches multiplied together. The app accepts slips within ±${Math.round(setting<number>('strategies.multi.target_tolerance') * 100)}% of this. 0 = a fixed number of matches instead.`}
            onSave={(v) => update.mutate({ target_odds: v })} />
        )}
        {s.bet_style === 'multi' && !s.target_odds && (
          <NumberField label="Matches per slip" value={s.multi_legs} step={1} hint="How many matches go on each slip." onSave={(v) => update.mutate({ multi_legs: v })} />
        )}
        {s.bet_style === 'multi' && (
          <NumberField label="Each match: min value" value={Math.round((s.leg_min_edge ?? 0) * 1000) / 10} step={1} suffix="%"
            hint="Each match on the slip must pay at least this much more than the model's fair price (5% = the price is 5% better than fair)."
            onSave={(v) => update.mutate({ leg_min_edge: v / 100 })} />
        )}
        <div>
          <Label text="Stake size" hint="% of pot: a fixed share of this strategy's pot. Kelly: more when the model sees more value. Ladder: start small, roll part of each win into the next bet, back to the start after a loss." />
          <Segmented value={s.kind} onChange={(v) => update.mutate({ kind: v })} options={[
            { value: 'flat', label: '% of pot', hint: 'A fixed share of the pot: grows as the pot compounds' },
            { value: 'kelly', label: 'Kelly', hint: 'Sized by how much value the model sees' },
            { value: 'compound', label: 'Ladder', hint: 'Starting bet; each win rolls the reinvest % of its profit into the next bet; a loss goes back to the starting bet' },
          ]} />
        </div>
        {s.kind === 'compound' && (
          <NumberField label="Starting bet" value={s.starting_bet ?? 1} step={1} suffix="₹"
            hint="The ladder's first bet, and where it goes back to after a loss." onSave={(v) => update.mutate({ starting_bet: v })} />
        )}
        <button onClick={() => setShowGrowth(!showGrowth)}
          className="ml-auto flex items-center gap-1 rounded-md border border-zinc-200 px-2.5 py-1.5 text-xs hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-800">
          <TrendingUp className="size-3.5" /> {showGrowth ? 'Hide growth' : 'Growth'}
        </button>
        <button onClick={() => preview.mutate()} disabled={preview.isPending}
          className="flex items-center gap-1 rounded-md border border-zinc-200 px-2.5 py-1.5 text-xs hover:bg-zinc-50 disabled:opacity-40 dark:border-zinc-800 dark:hover:bg-zinc-800">
          <Eye className="size-3.5" /> {preview.isPending ? 'Analysing all matches…' : 'Preview bets'}
        </button>
      </div>
      {showGrowth && (
        <GrowthCalculator startingBet={s.starting_bet ?? 1} odds={s.target_odds ?? 5} reinvestPct={s.reinvest_pct}
          onApply={(v) => update.mutate({ ...v, kind: 'compound', bet_style: 'multi' })} />
      )}
      {preview.data && (STALE_KEYS.some((k) => JSON.stringify(preview.data.strategy[k]) !== JSON.stringify(s[k]))
        ? <p className="mt-3 text-xs text-amber-600">Settings changed since the last preview. Press Preview bets again.</p>
        : <Preview data={preview.data} onOpen={setOpenMatch} />)}
      {preview.error && <p className="mt-2 text-xs text-rose-600">{(preview.error as Error).message}</p>}
      {openMatch !== null && <MatchAnalysisDialog matchId={openMatch} onClose={() => setOpenMatch(null)} />}

      <div className="mt-3 grid gap-4 sm:grid-cols-2">
        <div>
          <Label text="Reinvest % of winnings (rest is banked)" hint={s.kind === 'compound' ? 'After a win, this share of the profit is added to the next bet; the rest is set aside (banked).' : 'After a win, this share of the profit goes back into the pot it bets from; the rest is set aside (banked).'} />
          <ReinvestSlider value={s.reinvest_pct} onCommit={(v) => v !== s.reinvest_pct && update.mutate({ reinvest_pct: v })} />
        </div>
        <dl className="grid grid-cols-4 gap-2 text-sm">
          {[
            ['Pot', rupees(b.pot), "This strategy's own bookkeeping money (starts at its Starting bankroll). Not your Stake wallet."],
            ['Banked', rupees(b.banked), 'Profit set aside, not bet again.'],
            ['P&L', `${b.profit >= 0 ? '+' : ''}${rupees(b.profit)}`, 'Total profit or loss of finished bets.'],
            ['Bets', `${placedCount} done${s.bets.open ? ` · ${s.bets.open} open` : ''}`, `Finished (won or lost) and still waiting.${s.bets.void ? ` ${s.bets.void} void (never placed) not counted.` : ''}`],
          ].map(([k, v, hint]) => (
            <div key={k} title={hint}>
              <dt className="text-xs text-zinc-500 dark:text-zinc-400">{k}</dt>
              <dd className="tabular font-medium">{v}</dd>
            </div>
          ))}
        </dl>
      </div>

      <details className="mt-3 text-sm">
        <summary className="cursor-pointer text-xs text-zinc-500 hover:text-zinc-800 dark:text-zinc-400 dark:hover:text-zinc-200">Settings</summary>
        <StrategySettings s={s} limit={limit} onSave={(body) => update.mutate(body)} />
      </details>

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

function NumberField({ label, value, step, onSave, suffix, hint }: {
  label: string; value: number; step: number; onSave: (v: number) => void; suffix?: string; hint?: string
}) {
  const [local, setLocal] = useState(String(value))
  useEffect(() => setLocal(String(value)), [value])
  return (
    <label className="block">
      <Label text={label} hint={hint} />
      <div className="flex items-center gap-1">
        <input type="number" step={step} value={local} onChange={(e) => setLocal(e.target.value)}
          onBlur={() => { const v = Number(local); if (!Number.isNaN(v) && v !== value) onSave(v) }}
          className="tabular w-20 rounded-md border border-zinc-200 bg-transparent px-2 py-1 text-sm dark:border-zinc-800" />
        {suffix && <span className="text-xs text-zinc-500">{suffix}</span>}
      </div>
    </label>
  )
}

const MARKET_LABEL: Record<string, string> = { '1x2': 'Home/Draw/Away', ou25: 'Over/Under 2.5', btts: 'Both teams score' }

function StrategySettings({ s, onSave, limit }: { s: StrategyRow; onSave: (body: Partial<StrategyRow>) => void; limit: number | undefined }) {
  const pct = (v: number) => Math.round(v * 1000) / 10
  const capped = s.mode !== 'paper' && limit !== undefined && s.max_stake > limit
  return (
    <div className="mt-2 grid grid-cols-2 gap-3 rounded-lg bg-zinc-50 p-3 sm:grid-cols-4 dark:bg-zinc-900/60">
      <NumberField label="Min chance" value={pct(s.min_prob)} step={5} suffix="%" onSave={(v) => onSave({ min_prob: v / 100 })}
        hint="Each pick must be at least this likely by the model (after the correction learned from past picks). Keeps long shots out." />
      <NumberField label="Max chance" value={pct(s.max_prob)} step={5} suffix="%" onSave={(v) => onSave({ max_prob: v / 100 })}
        hint="Each pick may be at most this likely by the model." />
      <NumberField label={s.bet_style === 'multi' ? 'Min value (whole slip)' : 'Min value'} value={pct(s.min_edge)} step={1} suffix="%" onSave={(v) => onSave({ min_edge: v / 100 })}
        hint={s.bet_style === 'multi' ? "The whole slip must pay at least this much more than the model's fair price (chance × odds − 1)." : "Each bet must pay at least this much more than the model's fair price (chance × odds − 1)."} />
      <NumberField label="Min odds per match" value={s.min_price} step={0.1} onSave={(v) => onSave({ min_price: v })}
        hint="Matches priced below this are skipped." />
      <NumberField label="Max odds per match" value={s.max_price} step={0.5} onSave={(v) => onSave({ max_price: v })}
        hint="Matches priced above this are skipped." />
      {s.kind === 'kelly'
        ? <NumberField label="Kelly fraction" value={s.kelly_fraction} step={0.05} onSave={(v) => onSave({ kelly_fraction: v })}
            hint="Share of the full Kelly stake to bet. 0.25 = a quarter: steadier." />
        : s.kind === 'compound' ? null
        : <NumberField label={s.bet_style === 'multi' ? 'Stake per slip' : 'Stake per bet'} value={s.stake_pct} step={0.5} suffix="% of pot" onSave={(v) => onSave({ stake_pct: v })}
            hint="Share of this strategy's pot put on each bet." />}
      <NumberField label="Max stake" value={s.max_stake} step={1} suffix="₹" onSave={(v) => onSave({ max_stake: v })}
        hint={`The most one bet may be.${capped ? ` For real money your .env limit (₹${limit}) is lower and wins.` : ''}`} />
      <NumberField label="Bets per day" value={s.max_bets_per_day} step={1} onSave={(v) => onSave({ max_bets_per_day: v })}
        hint={s.kind === 'compound' ? 'Most bets in one day. A ladder waits for each result anyway.' : 'Most bets in one day.'} />
      <NumberField label="Drawdown stop" value={s.drawdown_stop_pct} step={5} suffix="%" onSave={(v) => onSave({ drawdown_stop_pct: v })}
        hint="Pauses this strategy if its pot falls this far below its best. With ₹1 bets and a ₹500 pot that takes about 100 net losses." />
      <NumberField label="Starting bankroll" value={s.bankroll_start} step={50} suffix="₹" onSave={(v) => onSave({ bankroll_start: v })}
        hint="The pretend pot this strategy starts with, for its own bookkeeping. Real bets come from your Stake wallet." />
      {capped && <p className="col-span-2 self-end text-xs text-amber-600 sm:col-span-4">Real bets are capped at ₹{limit} each by your .env limit (STAKE_MAX_BET), whatever Max stake says.</p>}
      <div className="col-span-2 sm:col-span-4">
        <span className="text-xs text-zinc-500 dark:text-zinc-400">Markets</span>
        <div className="mt-1 flex flex-wrap gap-3">
          {Object.entries(MARKET_LABEL).map(([key, label]) => (
            <label key={key} className="flex items-center gap-1.5 text-xs">
              <input type="checkbox" checked={s.markets.includes(key)}
                onChange={(e) => {
                  const next = e.target.checked ? [...s.markets, key] : s.markets.filter((m) => m !== key)
                  if (next.length) onSave({ markets: next })
                }} />
              {label}
            </label>
          ))}
        </div>
      </div>
      <div className="col-span-2 sm:col-span-4">
        <button onClick={() => window.confirm(`Archive "${s.name}"? It is switched off and hidden; its bets stay in the ledger.`)
            && onSave({ archived: true, enabled: false })}
          className="flex items-center gap-1 text-xs text-zinc-500 hover:text-rose-600">
          <Archive className="size-3" /> Archive this strategy
        </button>
      </div>
    </div>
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
  const models = useQuery({ queryKey: ['models'], queryFn: api.models })
  const liveModels = (models.data ?? []).filter((m) => m.live_trained_until !== null).map((m) => m.model)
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
          ['Per-bet limit', st ? rupees(st.limits.max_bet) : '…', `${st?.bets_today ?? 0}/${st?.limits.max_bets_per_day ?? '…'} real bets today`],
          ['Test budget left', st ? rupees(st.budget_left) : '…', st ? `${rupees(st.spent_total)} of ${rupees(st.limits.budget)} used` : ''],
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
        {(strategies.data ?? []).map((s) => <StrategyRowView key={s.id} s={s} limit={st?.limits.max_bet} models={liveModels} />)}
      </ul>
      <p className="border-t border-zinc-100 px-5 py-3 text-xs text-zinc-500 dark:border-zinc-800 dark:text-zinc-400">
        Every 15 minutes the app settles finished bets and lets switched-on strategies pick new ones from the model's
        predictions. Paper bets are simulated. Approve and Auto use real money on Stake and stay within your .env caps and
        your Stake wallet balance. Every strategy can bet singles or one multi slip.
      </p>
    </Card>
  )
}
