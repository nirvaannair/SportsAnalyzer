import { useQuery } from '@tanstack/react-query'
import { FlaskConical } from 'lucide-react'
import { useState } from 'react'
import { Guide, VerdictBadge } from '../components/Guide'
import LineChart from '../components/LineChart'
import { Badge, Card, CardHeader, EmptyState, PageHeader } from '../components/ui'
import { api, type ForwardModel, type ForwardRule } from '../lib/api'
import { modelLabel } from '../lib/models'
import { leagueName, refresh, setting } from '../lib/settings'

const pct = (v: number | null | undefined) => (v === null || v === undefined ? '—' : `${(v * 100).toFixed(1)}%`)
const num = (v: number | null | undefined, d = 4) => (v === null || v === undefined ? '—' : v.toFixed(d))

/** The learned confidence correction in plain words. */
function correctionText(c: NonNullable<ForwardModel['correction']>, minMatches: number): string {
  const change = Math.round(Math.abs(1 - c.temperature) * 100)
  const what = c.temperature < 1
    ? `too timid: its favourites won more often than it said, so its chances will be made ${change}% bolder`
    : c.temperature > 1 ? `over-confident, so its chances will be softened by ${change}%` : 'about right'
  if (c.active) return `Was ${what.replace('will be', 'are')} (in use).`
  if (c.n >= minMatches && c.interval && c.interval[0] <= 1 && c.interval[1] >= 1)
    return `Too few matches to tell: the dial could be anywhere from ${c.interval[0].toFixed(2)} to ${c.interval[1].toFixed(2)}, which includes 1 (no change), so it is off.`
  if (c.n >= minMatches) return `The correction didn't lower the log loss on the newest matches, so it is off.`
  return `Looks ${what} once ${minMatches} matches are settled (${c.n} so far).`
}

function Calibration({ data }: { data: ForwardModel['calibration'] }) {
  if (data.length === 0) return <p className="py-6 text-center text-sm text-zinc-500">Appears once matches are settled.</p>
  const size = 220
  const pad = 28
  const s = (v: number) => pad + v * (size - pad * 1.5)
  const y = (v: number) => size - s(v) + pad / 2
  return (
    <svg viewBox={`0 0 ${size} ${size}`} className="w-full max-w-[260px]" role="img" aria-label="Predicted vs observed">
      <line x1={s(0)} y1={y(0)} x2={s(1)} y2={y(1)} strokeDasharray="3 3" className="stroke-zinc-300 dark:stroke-zinc-600" />
      {[0, 0.5, 1].map((t) => <text key={t} x={pad - 4} y={y(t) + 3} textAnchor="end" className="fill-zinc-400 text-[9px]">{t * 100}%</text>)}
      <polyline fill="none" strokeWidth={2} className="stroke-emerald-500" points={data.map((d) => `${s(d.predicted)},${y(d.observed)}`).join(' ')} />
      {data.map((d) => <circle key={d.bucket} cx={s(d.predicted)} cy={y(d.observed)} r={3} className="fill-emerald-500" />)}
    </svg>
  )
}

export default function ForwardTest() {
  const summary = useQuery({ queryKey: ['forward', 'summary'], queryFn: api.forwardSummary, refetchInterval: refresh('minute') })
  const models = summary.data?.models ?? []
  const [chosen, setChosen] = useState<string | null>(null)
  const current = models.find((m) => m.model === (chosen ?? setting<string>('strategies.default_model'))) ?? models[0]
  const [tab, setTab] = useState<'open' | 'settled'>('open')
  const list = useQuery({
    queryKey: ['forward', 'list', current?.model, tab],
    queryFn: () => api.forwardPredictions(current!.model, tab),
    enabled: Boolean(current),
    refetchInterval: refresh('minute'),
  })
  const settledTotal = models.reduce((t, m) => Math.max(t, m.settled), 0)
  const minMatches = summary.data?.calibration_min_matches ?? 0
  const minBets = summary.data?.min_bets_for_roi ?? 0
  const market = summary.data?.market ?? null
  const roi = (r: ForwardRule | undefined) => {
    if (!r || r.roi === null) return <span className="text-zinc-400">—</span>
    const early = r.priced < minBets
    return (
      <span className={early ? 'text-zinc-400' : ''} title={early ? `Only ${r.priced} priced bets: too few to tell skill from luck (needs ${minBets}).` : `${r.priced} priced bets`}>
        {r.roi > 0 ? '+' : ''}{pct(r.roi)} <span className="text-xs">· {r.priced}</span>
      </span>
    )
  }

  return (
    <>
      <PageHeader title="Forward test" description="Mock bets on every upcoming match, inside the app only (never sent to Stake). After each match we see who was right and the models learn from their misses." />
      <Guide items={[
        { title: 'What a mock bet is', body: 'Before every match, each model\'s prediction is frozen and a pretend 1-unit bet is recorded: the outcome it thinks most likely ("favourite"), plus "value" picks where its probability beats the pre-match price. No money, no Stake: just a record to learn from.', verdict: 'info' },
        { title: 'Why this matters', body: 'Backtests replay the past; this tests the models on matches that had not happened yet when they predicted them. It is the most honest score we have.', verdict: settledTotal > minMatches ? 'good' : 'medium', verdictLabel: settledTotal > minMatches ? 'Enough results' : `${settledTotal} settled so far` },
        { title: 'Log loss and hit rate', body: 'Log loss is how surprised the model was by the real results: lower is better, and guessing 33/33/33 scores 1.099. Hit rate is how often its most likely result happened. Some weeks are easier than others, so compare with the bookmakers row, which is scored on the same matches.', verdict: 'info' },
        { title: 'Compared with the bookmakers', body: market ? `The bookmakers' own prices (margin removed, for comparison only, never a model input) scored ${market.logloss.toFixed(4)} on ${market.n} of these matches. "Same matches" shows each model on exactly those matches: lower than the bookmakers would be a real edge.` : 'Appears once settled matches have bookmaker prices.', verdict: 'info' },
        { title: 'ROI columns', body: `Profit per 1 unit staked on the pretend bets, followed by how many bets it rests on. Grey = fewer than ${minBets} bets: a couple of long shots can swing it either way, so it says little yet.`, verdict: 'info' },
        { title: 'How the models learn from this', body: `After every settled match, each model gets a confidence correction for home/draw/away. If its favourites win more often than it said, it was too timid and its chances are made bolder; if less often, it was over-confident and they are softened. It switches on after ${minMatches} settled matches so a few results can't swing it. Value picks also teach the pick correction the strategies use (Results page).`, verdict: 'info' },
        { title: 'Mock profit', body: 'Profit in units at the pre-match price (Stake\'s price when the helper captured it). It needs a price, so it can lag behind the accuracy numbers.', verdict: 'info' },
      ]} />

      {models.length === 0 ? (
        <Card><EmptyState icon={<FlaskConical className="size-6" />} title="No forward predictions yet" body="They start with the next automation cycle (every few minutes)." /></Card>
      ) : (
        <>
          <Card>
            <CardHeader title="Models on matches that hadn't happened yet" aside={<span className="text-xs text-zinc-500">since {summary.data?.first_prediction}</span>} />
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                    <th className="px-5 py-2 font-medium">Model</th>
                    <th className="px-3 py-2 text-right font-medium">Upcoming</th>
                    <th className="px-3 py-2 text-right font-medium">Settled</th>
                    <th className="px-3 py-2 text-right font-medium">Log loss</th>
                    <th className="px-3 py-2 text-right font-medium" title="Log loss on the matches the bookmakers row is scored on">Same matches</th>
                    <th className="px-3 py-2 text-right font-medium">Hit rate</th>
                    <th className="px-3 py-2 text-right font-medium">Favourite ROI</th>
                    <th className="px-3 py-2 text-right font-medium">Value ROI</th>
                    <th className="px-5 py-2 text-right font-medium">Correction</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                  {models.map((m) => (
                    <tr key={m.model} onClick={() => setChosen(m.model)}
                        className={`cursor-pointer hover:bg-zinc-50 dark:hover:bg-zinc-800/40 ${m.model === current?.model ? 'bg-zinc-50 dark:bg-zinc-800/40' : ''}`}>
                      <td className="px-5 py-2 font-medium">{modelLabel(m.model)}</td>
                      <td className="tabular px-3 py-2 text-right">{m.open}</td>
                      <td className="tabular px-3 py-2 text-right">{m.settled}</td>
                      <td className="tabular px-3 py-2 text-right">{num(m.logloss)}</td>
                      <td className={`tabular px-3 py-2 text-right ${market && m.logloss_market_matches !== null && m.logloss_market_matches < market.logloss ? 'text-emerald-600 dark:text-emerald-400' : ''}`}>{num(m.logloss_market_matches)}</td>
                      <td className="tabular px-3 py-2 text-right">{pct(m.accuracy)}</td>
                      <td className="tabular px-3 py-2 text-right">{roi(m.rules.favourite)}</td>
                      <td className="tabular px-3 py-2 text-right">{roi(m.rules.value)}</td>
                      <td className="px-5 py-2 text-right" title={m.correction ? correctionText(m.correction, minMatches) : undefined}>
                        {m.correction
                          ? <VerdictBadge verdict={m.correction.active ? 'good' : 'info'}
                              label={`${m.correction.temperature < 1 ? 'too timid' : m.correction.temperature > 1 ? 'too confident' : 'ok'} · ${m.correction.active ? 'fixed' : `${m.correction.n}/${minMatches}`}`} />
                          : <Badge>learning</Badge>}
                      </td>
                    </tr>
                  ))}
                  {market && (
                    <tr className="text-zinc-500 dark:text-zinc-400">
                      <td className="px-5 py-2">
                        <div>Bookmakers' prices</div>
                        <div className="text-xs">For comparison only. Never used by the models.</div>
                      </td>
                      <td /><td className="tabular px-3 py-2 text-right">{market.n}</td><td />
                      <td className="tabular px-3 py-2 text-right">{num(market.logloss)}</td>
                      <td /><td /><td /><td />
                    </tr>
                  )}
                </tbody>
              </table>
            </div>
          </Card>

          {current && (
            <div className="mt-6 grid gap-6 lg:grid-cols-2">
              <Card>
                <CardHeader title={`Mock profit · ${modelLabel(current.model)}`} aside={<span className="text-xs text-zinc-500">units, 1 per bet</span>} />
                <div className="px-5 py-4">
                  <LineChart zeroLine format={(v) => v.toFixed(1)} series={Object.entries(current.rules).map(([rule, r], i) => ({
                    name: `${rule} (${r.priced} priced bets)`, className: i === 0 ? 'stroke-emerald-500' : 'stroke-sky-500',
                    points: r.cumulative.map((p) => ({ x: p.t, y: p.profit })),
                  }))} />
                </div>
              </Card>
              <Card>
                <CardHeader title={`Rolling scores · last ${setting<number>('forward.rolling_window')} matches`} />
                <div className="px-5 py-4">
                  <LineChart series={[
                    { name: 'Log loss (lower = better)', className: 'stroke-rose-500', points: current.rolling.map((p) => ({ x: p.t, y: p.logloss })) },
                    { name: 'Hit rate', className: 'stroke-emerald-500', points: current.rolling.map((p) => ({ x: p.t, y: p.accuracy })) },
                  ]} />
                </div>
              </Card>
              <Card>
                <CardHeader title="Calibration on real future matches" aside={<span className="text-xs text-zinc-500">dashed = honest</span>} />
                <div className="flex flex-wrap items-center gap-6 px-5 py-4">
                  <Calibration data={current.calibration} />
                  <div className="text-xs text-zinc-500 dark:text-zinc-400">
                    {current.correction ? (
                      <>{correctionText(current.correction, minMatches)} Fitted on the older settled matches; on the newest{' '}
                        {current.correction.n_test ?? 0}, which it never saw, its log loss goes from {num(current.correction.logloss_before)} to{' '}
                        {num(current.correction.logloss_after)} (dial value {current.correction.temperature.toFixed(2)}; 1 = no change
                        {current.correction.interval && <>; fitted {current.correction.fitted?.toFixed(2)}, 95% range {current.correction.interval[0].toFixed(2)}–{current.correction.interval[1].toFixed(2)}, pulled towards 1 while matches are few</>}).
                        {current.correction.markets && Object.keys(current.correction.markets).length > 0 && <>{' '}That is home/draw/away; the goal markets have their own dial, by the same rules:{' '}
                          {(['ou25', 'btts'] as const).flatMap((m) => {
                            const g = current.correction?.markets?.[m]
                            return g ? [`${m === 'ou25' ? 'Over/under 2.5' : 'Both teams score'} ${g.temperature.toFixed(2)} (${g.active ? 'in use' : 'off'}${g.interval ? `, 95% range ${g.interval[0].toFixed(2)}–${g.interval[1].toFixed(2)}` : ''})`] : []
                          }).join('; ')}.</>}</>
                    ) : 'The correction is fitted once matches are settled.'}
                  </div>
                </div>
              </Card>
              <Card>
                <CardHeader title="By league (settled)" />
                <table className="w-full text-sm">
                  <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                    {current.by_league.map((l) => (
                      <tr key={l.league}>
                        <td className="px-5 py-2">{leagueName(l.league)}</td>
                        <td className="tabular px-3 py-2 text-right">{l.n}</td>
                        <td className="tabular px-3 py-2 text-right">{num(l.logloss)}</td>
                        <td className="tabular px-5 py-2 text-right">{pct(l.accuracy)}</td>
                      </tr>
                    ))}
                    {current.by_league.length === 0 && <tr><td className="px-5 py-6 text-center text-zinc-500">Appears once matches are settled.</td></tr>}
                  </tbody>
                </table>
              </Card>
            </div>
          )}

          {current && (
            <Card className="mt-6">
              <CardHeader title={`${current.model}: predictions`} aside={
                <div className="flex gap-1">
                  {(['open', 'settled'] as const).map((t) => (
                    <button key={t} onClick={() => setTab(t)} className={`rounded-md px-2 py-1 text-xs ${tab === t ? 'bg-zinc-700/80 text-zinc-50' : 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800'}`}>
                      {t === 'open' ? 'Upcoming' : 'Settled'}
                    </button>
                  ))}
                </div>
              } />
              <div className="max-h-[520px] overflow-auto">
                <table className="w-full text-sm">
                  <thead className="sticky top-0 bg-white dark:bg-zinc-900">
                    <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                      <th className="px-5 py-2 font-medium">Match</th>
                      <th className="px-3 py-2 text-right font-medium">Home</th>
                      <th className="px-3 py-2 text-right font-medium">Draw</th>
                      <th className="px-3 py-2 text-right font-medium">Away</th>
                      <th className="px-3 py-2 font-medium">Mock bets</th>
                      <th className="px-5 py-2 text-right font-medium">{tab === 'open' ? 'Kick-off' : 'Result'}</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                    {(list.data ?? []).map((p) => (
                      <tr key={p.id}>
                        <td className="px-5 py-2"><div className="font-medium">{p.home} – {p.away}</div><div className="text-xs text-zinc-500">{leagueName(p.league)}</div></td>
                        {(['home', 'draw', 'away'] as const).map((o) => (
                          <td key={o} className={`tabular px-3 py-2 text-right ${p.outcome === o ? 'font-semibold text-emerald-600 dark:text-emerald-400' : ''}`}>{pct(p[`p_${o}`])}</td>
                        ))}
                        <td className="px-3 py-2 text-xs">
                          {p.bets.map((b) => (
                            <span key={`${b.rule}${b.market}${b.selection}`} className="mr-1 inline-flex items-center gap-1">
                              <Badge tone={b.status === 'won' ? 'accent' : b.status === 'lost' ? 'warn' : 'neutral'}>{b.rule}: {b.selection}{b.price ? ` @ ${b.price.toFixed(2)}` : ''}</Badge>
                            </span>
                          ))}
                        </td>
                        <td className="tabular px-5 py-2 text-right text-xs">{tab === 'open' ? new Date(p.kickoff_at).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' }) : p.score}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </Card>
          )}
        </>
      )}
    </>
  )
}
