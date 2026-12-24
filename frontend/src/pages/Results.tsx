import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Target } from 'lucide-react'
import { useState } from 'react'
import { LegResult } from '../components/LegResult'
import { Badge, Card, CardHeader, EmptyState, PageHeader, SignedRupees, Stat, Stats } from '../components/ui'
import { rupees } from '../lib/format'
import { api, type ClvTotals, type PickScores, type ResultGroup } from '../lib/api'
import { refresh } from '../lib/settings'

const SOURCES = [
  { value: 'bets', label: 'All bets (paper + real)' },
  { value: 'real', label: 'Real Stake bets' },
  { value: 'paper', label: 'Paper bets' },
  { value: 'forward', label: 'Forward-test value picks' },
  { value: 'picks', label: 'Everything the correction learns from' },
]
const GROUPS = [
  { value: 'model', label: 'Model' }, { value: 'strategy', label: 'Strategy' }, { value: 'market', label: 'Market' },
  { value: 'league', label: 'League' }, { value: 'price_band', label: 'Price range' },
  { value: 'prob_band', label: 'Model chance range' }, { value: 'mode', label: 'Mode' },
] as const
const pct = (v: number | null | undefined, digits = 1) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`)
const signed = (v: number | null | undefined, digits = 2) => (v == null ? '—' : `${v >= 0 ? '+' : ''}${v.toFixed(digits)}`)
const tone = (v: number | null | undefined) =>
  v == null ? 'text-zinc-400' : v >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'
const select = 'rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-sm dark:border-zinc-800 dark:bg-zinc-900'

function GroupTable({ rows }: { rows: ResultGroup[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full min-w-[820px] text-sm">
        <thead>
          <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
            <th className="px-5 py-2.5 font-medium">Group</th>
            <th className="px-3 py-2.5 text-right font-medium">Legs</th>
            <th className="px-3 py-2.5 text-right font-medium">Won</th>
            <th className="px-3 py-2.5 text-right font-medium">Hit rate</th>
            <th className="px-3 py-2.5 text-right font-medium" title="The model's own average chance for these legs">Model said</th>
            <th className="px-3 py-2.5 text-right font-medium" title="After the selected-pick correction">Corrected</th>
            <th className="px-3 py-2.5 text-right font-medium" title="Hit rate minus model chance">Gap</th>
            <th className="px-3 py-2.5 text-right font-medium" title="How surprising the gap is: beyond ±2 is unlikely to be luck">z</th>
            <th className="px-3 py-2.5 text-right font-medium" title="Profit if every leg had been a 1-unit single at its price">Units</th>
            <th className="px-3 py-2.5 text-right font-medium">ROI</th>
            <th className="px-5 py-2.5 text-right font-medium" title="Closing-line value: average of price taken ÷ the market's last price before kickoff − 1 (legs with a closing price)">CLV</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {rows.map((r) => (
            <tr key={r.key}>
              <td className="px-5 py-2 font-medium">{r.key}</td>
              <td className="tabular px-3 py-2 text-right">{r.n}</td>
              <td className="tabular px-3 py-2 text-right">{r.won}</td>
              <td className="tabular px-3 py-2 text-right">{pct(r.hit_rate)}</td>
              <td className="tabular px-3 py-2 text-right">{pct(r.mean_p)}</td>
              <td className="tabular px-3 py-2 text-right">{pct(r.mean_p_corrected)}</td>
              <td className={`tabular px-3 py-2 text-right ${tone(r.gap)}`}>{signed(r.gap * 100, 1)}</td>
              <td className={`tabular px-3 py-2 text-right ${r.z != null && Math.abs(r.z) >= 2 ? 'font-semibold' : ''}`}>{signed(r.z, 1)}</td>
              <td className={`tabular px-3 py-2 text-right ${tone(r.unit_profit)}`}>{signed(r.unit_profit, 1)}</td>
              <td className={`tabular px-3 py-2 text-right ${tone(r.roi)}`}>{r.roi == null ? '—' : pct(r.roi, 0)}</td>
              <td className={`tabular px-5 py-2 text-right ${tone(r.mean_clv)}`}
                title={r.clv_n ? `${r.clv_n} legs with a closing price; ${pct(r.beat_close, 0)} beat it` : 'No closing price yet'}>
                {r.mean_clv == null ? '—' : `${r.mean_clv >= 0 ? '+' : ''}${pct(r.mean_clv)}`}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function ClosingLine({ clv }: { clv: ClvTotals }) {
  return (
    <Card className="mb-6">
      <CardHeader title="Closing-line value (CLV)" aside={<span className="text-xs text-zinc-500">closing line: {clv.reference.join(', then ')} (The Odds API)</span>} />
      <Stats bare className="grid-cols-2 lg:grid-cols-4">
        <Stat label="Legs with a closing price" value={`${clv.n}`} hint="decided legs whose match had a price from The Odds API just before kickoff" />
        <Stat label="Average CLV" value={clv.mean == null ? '—' : `${clv.mean >= 0 ? '+' : ''}${pct(clv.mean)}`}
          hint="price taken ÷ closing price − 1: above 0 = we beat the market's final price" />
        <Stat label="Beat the close" value={pct(clv.beat_close, 0)} hint="share of legs priced better than the close" />
        <Stat label="Worth at the closing price" value={clv.mean_fair == null ? '—' : `${clv.mean_fair >= 0 ? '+' : ''}${pct(clv.mean_fair)}`}
          hint="price × the closing chance with the bookmaker's margin removed − 1: the expected return if the closing line is right" />
      </Stats>
      <p className="px-5 py-3 text-xs text-zinc-500">
        Win/loss records need thousands of bets to tell skill from luck; the closing price shows it much sooner.
        The Performance report gives what the bets were worth there with its range, per strategy, price, market and league.
        Consistently negative CLV means the picks are taking worse prices than the market settles on: no edge yet.
      </p>
    </Card>
  )
}

function ScoreRow({ name, s }: { name: string; s: PickScores }) {
  return (
    <tr>
      <td className="px-5 py-2 font-medium">{name}</td>
      <td className="tabular px-3 py-2 text-right">{s.n}</td>
      <td className="tabular px-3 py-2 text-right">{pct(s.hit_rate)}</td>
      <td className="tabular px-3 py-2 text-right">{pct(s.mean_p)} → {pct(s.mean_p_corrected)}</td>
      <td className={`tabular px-3 py-2 text-right ${s.logloss_corrected <= s.logloss_raw ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}`}>
        {s.logloss_raw.toFixed(4)} → {s.logloss_corrected.toFixed(4)}
      </td>
      <td className="tabular px-3 py-2 text-right">{s.brier_raw.toFixed(4)} → {s.brier_corrected.toFixed(4)}</td>
      <td className="tabular px-5 py-2 text-right">
        <span className={tone(s.profit_raw)}>{signed(s.profit_raw, 1)}</span>
        {' → '}<span className={tone(s.profit_kept)}>{signed(s.profit_kept, 1)}</span>
        <span className="text-zinc-500"> ({s.kept} kept)</span>
      </td>
    </tr>
  )
}

function Correction() {
  const cal = useQuery({ queryKey: ['bet-results', 'calibration'], queryFn: api.pickCalibration, refetchInterval: refresh('slow') })
  const c = cal.data
  if (!c) return null
  const cv = c.cv
  const maps = Object.entries(c.models ?? {}).flatMap(([model, markets]) =>
    Object.entries(markets).map(([market, m]) => ({ model, market, ...m })))
  const leagues = Object.entries(c.leagues ?? {}).sort((a, b) => b[1].n - a[1].n)
  return (
    <Card className="mb-6">
      <CardHeader
        title="Selected-pick correction"
        aside={
          <span className="flex items-center gap-2 text-xs text-zinc-500">
            {c.active ? <Badge tone="accent">active</Badge> : <Badge tone="warn">not active</Badge>}
            {c.settings.apply_to_strategies ? 'strategies bet with the corrected chance' : 'strategies use the raw chance (picks.apply_to_strategies off)'}
          </span>
        }
      />
      <div className="space-y-4 px-5 py-4 text-sm">
        <p className="text-zinc-600 dark:text-zinc-300">
          The picks we choose are the ones where a model is most above the price, so they include the model's biggest
          over-estimates. This layer is fitted on the back-test's value picks and our own settled picks ({c.n_picks ?? 0}
          results{c.sources ? ` — ${Object.entries(c.sources).map(([k, n]) => `${n.toLocaleString('en-IN')} ${k}`).join(', ')}` : ''})
          and pulls each chance back to what such picks actually win: logit(chance) → a + b·logit(chance) + league
          offset, per model and market, shrunk towards the pooled fit when a group has few results. It uses only the
          model's own chance (before the pattern corrector and the temperature) and the result, never the bookmaker
          price. It is used only while the map fitted on the back-test lowers the log loss of the later live picks
          (needs {c.settings.min_picks} distinct live picks). In a market without back-test picks only bet legs that were
          value picks count.
          {c.fitted_at && <> Last fitted {new Date(c.fitted_at).toLocaleString('en-IN')}.</>}
        </p>
        {c.check && (
          <div className="tabular text-xs text-zinc-500">
            Live confirmation: {c.check.why}
            {c.check.logloss_raw != null && c.check.logloss_corrected != null && (
              <> (log loss {c.check.logloss_raw.toFixed(4)} → {c.check.logloss_corrected.toFixed(4)} on {c.check.n_live} live picks; {c.check.method})</>
            )}
          </div>
        )}
        {c.pooled && (
          <div className="tabular text-xs text-zinc-500">
            Pooled: a = {c.pooled.a.toFixed(2)}, b = {c.pooled.b.toFixed(2)} (identity is a = 0, b = 1).
            {' '}A strategy bets only when corrected chance × price − 1 ≥ {pct(c.value_min_edge, 0)}.
          </div>
        )}
        {cv && (
          <div className="overflow-x-auto">
            <div className="mb-1 text-xs font-medium text-zinc-500">
              Live picks only, time-ordered: each block scored by a map fitted on the earlier live picks
            </div>
            <table className="w-full min-w-[760px] text-sm">
              <thead>
                <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                  <th className="px-5 py-2 font-medium">Picks</th>
                  <th className="px-3 py-2 text-right font-medium">Results</th>
                  <th className="px-3 py-2 text-right font-medium">Hit rate</th>
                  <th className="px-3 py-2 text-right font-medium">Chance raw → corrected</th>
                  <th className="px-3 py-2 text-right font-medium">Log loss</th>
                  <th className="px-3 py-2 text-right font-medium">Brier</th>
                  <th className="px-5 py-2 text-right font-medium" title="1-unit singles: all picks → picks the corrected chance still calls value">Units: all → kept</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                <ScoreRow name="All" s={cv.overall} />
                {Object.entries(cv.markets).map(([k, s]) => <ScoreRow key={`m-${k}`} name={`market ${k}`} s={s} />)}
                {Object.entries(cv.models).map(([k, s]) => <ScoreRow key={`d-${k}`} name={k} s={s} />)}
              </tbody>
            </table>
          </div>
        )}
        {maps.length > 0 && (
          <details>
            <summary className="cursor-pointer text-xs font-medium text-zinc-500">Fitted maps per model and market, and league offsets</summary>
            <div className="mt-2 flex flex-wrap gap-6">
              <table className="text-xs">
                <thead><tr className="text-left text-zinc-500"><th className="pr-4">Model</th><th className="pr-4">Market</th><th className="pr-4 text-right">a</th><th className="pr-4 text-right">b</th><th className="text-right">results</th></tr></thead>
                <tbody>
                  {maps.map((m) => (
                    <tr key={`${m.model}-${m.market}`} className="tabular">
                      <td className="pr-4">{m.model}</td><td className="pr-4">{m.market}</td>
                      <td className="pr-4 text-right">{m.a.toFixed(2)}</td><td className="pr-4 text-right">{m.b.toFixed(2)}</td>
                      <td className="text-right">{m.n}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <table className="text-xs">
                <thead><tr className="text-left text-zinc-500"><th className="pr-4">League</th><th className="pr-4 text-right">offset</th><th className="text-right">results</th></tr></thead>
                <tbody>
                  {leagues.map(([code, l]) => (
                    <tr key={code} className="tabular"><td className="pr-4">{code}</td><td className="pr-4 text-right">{signed(l.u)}</td><td className="text-right">{l.n}</td></tr>
                  ))}
                </tbody>
              </table>
            </div>
          </details>
        )}
      </div>
    </Card>
  )
}

export default function Results() {
  const queryClient = useQueryClient()
  const [source, setSource] = useState('bets')
  const [group, setGroup] = useState<(typeof GROUPS)[number]['value']>('model')
  const [legStatus, setLegStatus] = useState('')
  const [money, setMoney] = useState('')
  const summary = useQuery({ queryKey: ['bet-results', 'summary', source], queryFn: () => api.resultsSummary(source), refetchInterval: refresh('normal') })
  const legs = useQuery({ queryKey: ['bet-results', 'legs', legStatus, money], queryFn: () => api.resultLegs({ status: legStatus, money }), refetchInterval: refresh('normal') })
  const recheck = useMutation({
    mutationFn: api.refreshResults,
    onSettled: () => queryClient.invalidateQueries({ queryKey: ['bet-results'] }),
  })
  const s = summary.data
  const t = s?.totals
  const rows = s?.groups[group] ?? []

  return (
    <>
      <PageHeader
        title="Results"
        description="Every match we bet on, won or lost, and where the models are right and wrong. These results correct the chances the strategies bet with and feed the weekly retrain."
        actions={
          <div className="flex items-center gap-2">
            <select value={source} onChange={(e) => setSource(e.target.value)} className={select}>
              {SOURCES.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <button onClick={() => recheck.mutate()} disabled={recheck.isPending}
              className="rounded-lg border border-zinc-200 px-3 py-1.5 text-sm hover:bg-zinc-50 disabled:opacity-50 dark:border-zinc-800 dark:hover:bg-zinc-800">
              {recheck.isPending ? 'Checking…' : 'Re-check results'}
            </button>
          </div>
        }
      />
      {t && (
        <Stats className="mb-6 grid-cols-2 lg:grid-cols-4">
          <Stat label="Legs decided" value={`${t.decided}`} hint={`${t.won} won · ${t.lost} lost${t.open ? ` · ${t.open} still open` : ''}`} />
          <Stat label="Hit rate" value={pct(t.hit_rate)} hint={`model said ${pct(t.mean_p)} on ${t.with_model_chance} legs with a model chance`} />
          <Stat label="Corrected chance" value={pct(t.mean_p_corrected)} hint="what the correction now expects of the same legs" />
          <Stat label="Differs from Stake" value={`${t.mismatches}`} hint="legs where our result and Stake's disagree (Stake's counts)" />
        </Stats>
      )}
      {s?.clv && <ClosingLine clv={s.clv} />}
      <Correction />
      <Card className="mb-6">
        <CardHeader
          title="Where the models are right and wrong"
          aside={
            <div className="flex flex-wrap gap-1">
              {GROUPS.map((g) => (
                <button key={g.value} onClick={() => setGroup(g.value)}
                  className={`rounded-md px-2 py-1 text-xs ${group === g.value ? 'bg-zinc-700/80 text-zinc-50' : 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800'}`}>
                  {g.label}
                </button>
              ))}
            </div>
          }
        />
        {rows.length === 0 ? (
          <EmptyState icon={<Target className="size-6" />} title="No decided legs here yet"
            body="Results appear once a match we bet on has a final score (or Stake has settled it)." />
        ) : <GroupTable rows={rows} />}
      </Card>
      {s && s.slips.length > 0 && (
        <Card className="mb-6">
          <CardHeader title="Slips per strategy" />
          <div className="overflow-x-auto">
            <table className="w-full min-w-[700px] text-sm">
              <thead>
                <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                  <th className="px-5 py-2.5 font-medium">Strategy</th>
                  <th className="px-3 py-2.5 font-medium">Money</th>
                  <th className="px-3 py-2.5 text-right font-medium">Slips</th>
                  <th className="px-3 py-2.5 text-right font-medium">Won · lost · void · open</th>
                  <th className="px-3 py-2.5 text-right font-medium">Staked</th>
                  <th className="px-3 py-2.5 text-right font-medium">Profit</th>
                  <th className="px-5 py-2.5 text-right font-medium">ROI</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                {s.slips.map((r) => (
                  <tr key={`${r.strategy}-${r.money}`}>
                    <td className="px-5 py-2 font-medium">{r.strategy}{r.mismatch > 0 && <span className="ml-2"><Badge tone="warn">{r.mismatch} differ from Stake</Badge></span>}</td>
                    <td className="px-3 py-2">{r.money === 'real' ? <Badge tone="accent">real</Badge> : <Badge>paper</Badge>}</td>
                    <td className="tabular px-3 py-2 text-right">{r.slips}</td>
                    <td className="tabular px-3 py-2 text-right">{r.won} · {r.lost} · {r.void} · {r.open}</td>
                    <td className="tabular px-3 py-2 text-right">{rupees(r.staked)}</td>
                    <td className="tabular px-3 py-2 text-right"><SignedRupees value={r.profit} /></td>
                    <td className={`tabular px-5 py-2 text-right ${tone(r.roi)}`}>{r.roi == null ? '—' : pct(r.roi, 0)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </Card>
      )}
      <Card>
        <CardHeader
          title="Every leg"
          aside={
            <div className="flex gap-2">
              <select value={money} onChange={(e) => setMoney(e.target.value)} className={select}>
                <option value="">Real and paper</option><option value="real">Real</option><option value="paper">Paper</option>
              </select>
              <select value={legStatus} onChange={(e) => setLegStatus(e.target.value)} className={select}>
                <option value="">Any result</option><option value="won">Won</option><option value="lost">Lost</option>
                <option value="open">Open</option><option value="void">Void</option>
              </select>
            </div>
          }
        />
        <div className="overflow-x-auto">
          <table className="w-full min-w-[900px] text-sm">
            <thead>
              <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                <th className="px-5 py-2.5 font-medium">Leg</th>
                <th className="px-3 py-2.5 font-medium">Bet</th>
                <th className="px-3 py-2.5 font-medium">Model</th>
                <th className="px-3 py-2.5 text-right font-medium" title="Model's own chance → chance the bet used">Chance</th>
                <th className="px-3 py-2.5 text-right font-medium">Price</th>
                <th className="px-3 py-2.5 text-right font-medium" title="The market's last price before kickoff (The Odds API) and our price against it">Close · CLV</th>
                <th className="px-5 py-2.5 font-medium">Result</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {(legs.data ?? []).map((l) => (
                <tr key={l.id}>
                  <td className="px-5 py-2">
                    <div className="font-medium">{l.label}{l.score && <span className="ml-2 text-zinc-500">{l.score}</span>}</div>
                    <div className="text-xs text-zinc-500">
                      {l.kickoff_at ? new Date(l.kickoff_at).toLocaleString('en-IN', { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }) : ''}
                      {l.league ? ` · ${l.league}` : ''}
                    </div>
                  </td>
                  <td className="px-3 py-2 text-xs">
                    <div>{l.strategy ?? (l.mode === 'manual' ? 'Manual Stake bet' : '—')}</div>
                    <div className="text-zinc-500">
                      {l.mode}{l.legs_total > 1 ? ` · leg ${l.leg_index + 1} of ${l.legs_total}` : ' · single'}
                      {l.strategy_bet_id ? ` · bet #${l.strategy_bet_id}` : ''}{l.stake_order_id ? ` · order #${l.stake_order_id}` : ''}
                    </div>
                  </td>
                  <td className="px-3 py-2 text-xs">{l.model ?? '—'}</td>
                  <td className="tabular px-3 py-2 text-right">
                    {pct(l.p_model, 0)}{l.p_used != null && l.p_model != null && Math.abs(l.p_used - l.p_model) > 0.005 ? ` → ${pct(l.p_used, 0)}` : ''}
                  </td>
                  <td className="tabular px-3 py-2 text-right">{l.price?.toFixed(2) ?? '—'}</td>
                  <td className="tabular px-3 py-2 text-right">
                    {l.close_price == null ? <span className="text-zinc-400">—</span> : (
                      <>{l.close_price.toFixed(2)} <span className={tone(l.clv)}>{l.clv == null ? '' : `${l.clv >= 0 ? '+' : ''}${pct(l.clv)}`}</span></>
                    )}
                  </td>
                  <td className="px-5 py-2">
                    <LegResult status={l.status} our={l.our_result} stake={l.mode === 'paper' ? undefined : l.stake_result} mismatch={l.mismatch} />
                    {l.slip_status && l.legs_total > 1 && <span className="ml-2 text-xs text-zinc-500">slip {l.slip_status}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>
    </>
  )
}
