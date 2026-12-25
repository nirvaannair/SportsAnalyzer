import { useQuery } from '@tanstack/react-query'
import { Gauge } from 'lucide-react'
import { useState, type ReactNode } from 'react'
import { Guide, VerdictBadge, type Verdict } from '../components/Guide'
import LineChart from '../components/LineChart'
import { Badge, Card, CardHeader, EmptyState, PageHeader, Stat, Stats } from '../components/ui'
import { api, type PerfBets, type PerfCalibration, type PerfFamily, type PerfInterval, type PerfState, type PerformanceReport } from '../lib/api'
import { modelLabel } from '../lib/models'
import { leagueName, refresh } from '../lib/settings'

const MINUS = '−'
const signed = (v: number, digits: number, unit = '') => `${v < 0 ? MINUS : v > 0 ? '+' : ''}${Math.abs(v).toFixed(digits)}${unit}`
const pct = (v: number | null | undefined, digits = 1) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`)
const spct = (v: number | null | undefined, digits = 1) => (v == null ? '—' : signed(v * 100, digits, '%'))
const loss = (v: number | null | undefined) => (v == null ? '—' : v.toFixed(4))
const gap = (v: number | null | undefined) => (v == null ? '—' : signed(v, 4))
const count = (v: number | null | undefined) => (v == null ? '—' : v.toLocaleString('en-IN'))
const MARKET: Record<string, string> = { '1x2': '1X2', ou25: 'Over/Under 2.5', btts: 'Both teams score' }
const SHORT: Record<string, string> = { '1x2': '1X2', ou25: 'O/U 2.5', btts: 'BTTS' }

/** A difference's state in words. Above zero = the model did better (or the bets made money). */
function stateWord(state: PerfState, better = 'better', worse = 'worse'): { verdict: Verdict; label: string } {
  if (state === 'better') return { verdict: 'good', label: better }
  if (state === 'worse') return { verdict: 'bad', label: worse }
  return { verdict: 'medium', label: "can't tell yet" }
}

function stateOf(iv: PerfInterval | undefined | null): PerfState {
  if (!iv || iv.low == null) return null
  if (!iv.clear) return 'unclear'
  return (iv.mean ?? 0) > 0 ? 'better' : 'worse'
}

/**
 * An interval drawn against zero: the bar is the range, the dot the mean, the hairline zero. Green when the whole
 * range is above zero, red when below, grey when it crosses zero (can't be told from chance). The numbers sit beside it.
 */
function Range({ iv, scale, format }: { iv: PerfInterval | undefined; scale: number; format: (v: number) => string }) {
  if (!iv || iv.low == null || iv.high == null || iv.mean == null) return <span className="text-zinc-500">—</span>
  const w = 88
  const x = (v: number) => w / 2 + (Math.max(-scale, Math.min(scale, v)) / scale) * (w / 2 - 4)
  const state = stateOf(iv)
  const tone = state === 'better' ? 'fill-emerald-400 stroke-emerald-400' : state === 'worse' ? 'fill-rose-400 stroke-rose-400' : 'fill-zinc-400 stroke-zinc-500'
  return (
    <span className="inline-flex flex-col items-end gap-0.5" title={`${format(iv.mean)} (range ${format(iv.low)} to ${format(iv.high)}, ${iv.n} ${iv.n === 1 ? 'item' : 'items'})`}>
      <svg viewBox={`0 0 ${w} 14`} width={w} height={14} aria-hidden className="shrink-0">
        <line x1={w / 2} x2={w / 2} y1={1} y2={13} className="stroke-zinc-600" strokeWidth={1} />
        <line x1={x(iv.low)} x2={x(iv.high)} y1={7} y2={7} className={tone} strokeWidth={2} strokeLinecap="round" />
        <circle cx={x(iv.mean)} cy={7} r={4} className={`${tone} stroke-zinc-900`} strokeWidth={2} />
      </svg>
      <span className="tabular text-[11px] leading-none text-zinc-300">{format(iv.mean)} <span className="text-zinc-500">[{format(iv.low)}, {format(iv.high)}]</span></span>
    </span>
  )
}

/** Said vs happened, with each bin's interval. On the dashed line = honest chances. */
function CalibrationChart({ data }: { data: PerfCalibration }) {
  const [hover, setHover] = useState<number | null>(null)
  if (data.bins.length === 0) return <p className="py-6 text-center text-sm text-zinc-500">Appears once matches are settled.</p>
  const size = 280
  const pad = 42
  const s = (v: number) => pad + v * (size - pad - 10)
  const y = (v: number) => size - pad - v * (size - pad - 10)
  const maxN = Math.max(...data.bins.map((b) => b.n))
  const shown = hover == null ? null : data.bins[hover]
  return (
    <div className="relative">
      <svg viewBox={`0 0 ${size} ${size}`} className="w-full max-w-[320px]" role="img" aria-label="Chance the model gave against how often it happened">
        {[0, 0.25, 0.5, 0.75, 1].map((t) => (
          <g key={t}>
            <line x1={s(0)} x2={s(1)} y1={y(t)} y2={y(t)} className="stroke-zinc-800" strokeWidth={1} />
            <text x={pad - 6} y={y(t) + 3} textAnchor="end" className="fill-zinc-500 text-[9px]">{t * 100}%</text>
            <text x={s(t)} y={size - pad + 14} textAnchor="middle" className="fill-zinc-500 text-[9px]">{t * 100}%</text>
          </g>
        ))}
        <text x={s(0.5)} y={size - 4} textAnchor="middle" className="fill-zinc-500 text-[10px]">chance the model gave</text>
        <text x={8} y={y(0.5)} textAnchor="middle" transform={`rotate(-90 8 ${y(0.5)})`} className="fill-zinc-500 text-[10px]">how often it happened</text>
        <line x1={s(0)} y1={y(0)} x2={s(1)} y2={y(1)} strokeDasharray="3 3" className="stroke-zinc-500" />
        {data.bins.map((b, i) => (
          <g key={b.bucket} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
            {b.low != null && b.high != null && (
              <line x1={s(b.said)} x2={s(b.said)} y1={y(b.low)} y2={y(b.high)} strokeWidth={2} strokeLinecap="round"
                    className={b.clear ? 'stroke-rose-400/70' : 'stroke-emerald-400/50'} />
            )}
            <circle cx={s(b.said)} cy={y(b.happened)} r={4 + 4 * Math.sqrt(b.n / maxN)} strokeWidth={2}
                    className={`${b.clear ? 'fill-rose-400' : 'fill-emerald-400'} stroke-zinc-900`} />
            <circle cx={s(b.said)} cy={y(b.happened)} r={14} className="fill-transparent" />
          </g>
        ))}
      </svg>
      {shown && (
        <div className="pointer-events-none absolute right-2 top-2 rounded-md border border-zinc-700 bg-zinc-950/95 px-3 py-2 text-xs text-zinc-300 shadow-lg">
          <div className="font-medium text-zinc-100">Model said {shown.bucket.replace('–', ' to ').replace(/0\.(\d)/g, (_, d) => `${d}0%`).replace('1.0', '100%')}</div>
          <div className="tabular">said {pct(shown.said)} · happened {pct(shown.happened)}</div>
          <div className="tabular text-zinc-500">range {pct(shown.low)} to {pct(shown.high)} · {shown.n} outcomes</div>
        </div>
      )}
    </div>
  )
}

function Table({ head, children }: { head: ReactNode[]; children: ReactNode }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b border-zinc-800 text-left text-xs text-zinc-500">
            {head.map((h, i) => <th key={i} className={`whitespace-nowrap px-4 py-2 font-medium ${i ? 'text-right' : ''}`}>{h}</th>)}
          </tr>
        </thead>
        <tbody className="divide-y divide-zinc-800/70">{children}</tbody>
      </table>
    </div>
  )
}

const Td = ({ children, left = false, dim = false }: { children: ReactNode; left?: boolean; dim?: boolean }) => (
  <td className={`whitespace-nowrap px-4 py-2 tabular ${left ? 'text-left' : 'text-right'} ${dim ? 'text-zinc-500' : 'text-zinc-200'}`}>{children}</td>
)

/** One group of bets: how many, profit, the ROI range, what they were worth at the closing price, what the model claimed, hit rate against what it said. */
function BetRow({ label, b, roiScale, money = false }: { label: ReactNode; b: PerfBets; roiScale: number; money?: boolean }) {
  return (
    <tr className={b.enough === false ? 'opacity-60' : ''}>
      <Td left>{label}{b.enough === false && <span className="ml-2 text-[11px] text-zinc-500">too few</span>}</Td>
      <Td>{count(b.n)}</Td>
      <Td>{b.profit == null ? '—' : money ? `${b.profit < 0 ? MINUS : b.profit > 0 ? '+' : ''}₹${Math.abs(b.profit).toFixed(2)}` : signed(b.profit, 2, ' u')}</Td>
      <Td><Range iv={b.roi} scale={roiScale} format={(v) => spct(v, 0)} /></Td>
      <Td><Range iv={b.at_close} scale={WORTH_SCALE} format={(v) => spct(v)} /></Td>
      <Td>{spct(b.claimed_roi)}</Td>
      <Td>{pct(b.hit_rate)} <span className="text-zinc-500">vs {pct(b.said)}</span></Td>
    </tr>
  )
}

const VALUE_KINDS: Record<string, string> = {
  corrected: 'Value after the pick correction', own: "Only by the model's own chance", none: 'No value (before 19 December)',
}
const BET_HEAD = ['', 'Settled', 'Profit', 'Return per unit (range)', 'Worth at the close (range)', 'Model claimed', 'Won vs model said']
const WORTH_SCALE = 0.3

// One line under a table whose ranges were widened for the number of groups checked together (performance.family_z).
function LuckNote({ f }: { f?: PerfFamily }) {
  if (!f || f.groups < 2) return null
  return (
    <>
      {' '}These {f.groups} rows are checked together, so each range is widened (±{f.z.toFixed(2)} standard errors instead of ±{f.plain_z.toFixed(2)})
      {' '}to keep a row from looking clearly good or bad by luck alone.
    </>
  )
}

function Headline({ r }: { r: PerformanceReport }) {
  const v = r.verdict
  if (!v) return null
  const name = modelLabel(r.primary)
  const lines: ReactNode[] = []
  const g = v.vs_market_1x2
  if (g?.state === 'worse')
    lines.push(<>On the {count(g.n)} settled matches with bookmaker prices, <b>{name} predicted the 1X2 result worse than the bookmakers</b> ({Math.abs(g.gap ?? 0).toFixed(4)} log loss per match behind), and the range rules out luck.</>)
  else if (g?.state === 'better')
    lines.push(<>On {count(g.n)} settled matches, <b>{name} predicted the 1X2 result better than the bookmakers</b> ({gap(g.gap)} per match), clear of luck. That is the sign of a real edge.</>)
  else if (g)
    lines.push(<>On {count(g.n)} settled matches, {name} was {Math.abs(g.gap ?? 0).toFixed(4)} log loss per match {(g.gap ?? 0) < 0 ? 'behind' : 'ahead of'} the bookmakers on 1X2, which <b>can't yet be told from luck</b>{g.needed ? <>: a real gap of {r.detect?.logloss} would need about {count(g.needed)} matches to show</> : null}.</>)
  const back = Object.values(v.vs_backtest)
  if (back.includes('worse')) lines.push(<>Live predictions are <b>clearly worse than the back-test promised</b> in {Object.entries(v.vs_backtest).filter(([, s]) => s === 'worse').map(([m]) => MARKET[m]).join(', ')}: the back-test may flatter the model.</>)
  else if (back.some((s) => s === 'in_line')) lines.push(<>Live log loss is <b>in line with the back-test</b> (run #{r.backtest_run}): the model behaves live as it did on past seasons.</>)
  const roi = v.value_roi
  if (roi) {
    const word = roi.state === 'better' ? 'made money, clear of luck' : roi.state === 'worse' ? 'lost money, clear of luck' : "can't yet be told from break-even"
    lines.push(<>Its {count(roi.n)} pretend value bets returned <b>{spct(roi.roi)}</b> per unit (range {spct(roi.low, 0)} to {spct(roi.high, 0)}): {word}. The model claimed {spct(roi.claimed)}{roi.needed ? <>; telling a {pct(r.detect?.roi, 0)} return from zero takes about {count(roi.needed)} such bets</> : null}.</>)
  }
  const worth = v.at_close
  if (worth?.n) {
    const word = worth.state === 'better' ? 'good bets in the long run' : worth.state === 'worse' ? 'losing bets in the long run, whatever their results so far' : "can't yet be told from break-even"
    lines.push(<>Judged by the bookmakers&apos; last price before kick-off, those bets were <b>worth {spct(worth.mean)}</b> per unit (range {spct(worth.low)} to {spct(worth.high)}): {word}.{worth.needed ? <> This measure needs only about {count(worth.needed)} bets to show a {pct(r.detect?.roi, 0)} return.</> : null}</>)
  }
  return (
    <Card className="mb-6">
      <CardHeader title="Bottom line" aside={<span>{count(r.settled_matches)} settled matches · {r.first_match} to {r.last_match}</span>} />
      <ul className="space-y-2 px-5 py-4 text-sm leading-relaxed text-zinc-300 [&_b]:font-semibold [&_b]:text-zinc-100">
        {lines.map((l, i) => <li key={i} className="flex gap-2"><span className="mt-2 size-1 shrink-0 rounded-full bg-zinc-500" />{<span>{l}</span>}</li>)}
      </ul>
    </Card>
  )
}

export default function Performance() {
  const q = useQuery({ queryKey: ['performance', 'report'], queryFn: api.performanceReport, refetchInterval: refresh('minute') })
  const [market, setMarket] = useState<'1x2' | 'ou25' | 'btts'>('1x2')
  const [split, setSplit] = useState<'edge_band' | 'price_band' | 'market' | 'league'>('edge_band')
  const r = q.data
  const header = (
    <PageHeader title="Performance report"
                description="How the models and the bets did on matches played after they were predicted. Every figure carries a range: when it crosses zero, the result can't be told from luck yet." />
  )
  if (q.isLoading) return <>{header}<p className="text-sm text-zinc-500">Working it out…</p></>
  if (!r || r.settled_matches === 0)
    return <>{header}<Card><EmptyState icon={<Gauge className="size-6" />} title="Nothing settled yet" body="The report fills in once predicted matches have been played." /></Card></>

  const v = r.verdict
  const primary = r.models.find((m) => m.model === r.primary)
  const value = r.value_bets
  const weekly = r.weekly ?? []
  const lossScale = Math.max(0.02, ...r.models.flatMap((m) => [Math.abs(m.markets['1x2'].vs_market?.low ?? 0), Math.abs(m.markets['1x2'].vs_market?.high ?? 0)]))
  const roiScale = 1
  const s1 = stateWord(v?.vs_market_1x2?.state ?? null, 'ahead of bookmakers', 'behind bookmakers')
  const sRoi = stateWord(v?.value_roi?.state ?? null, 'profitable', 'losing')
  const sWorth = stateWord(v?.at_close?.state ?? null, 'good bets', 'losing bets')
  const backWorse = Object.values(v?.vs_backtest ?? {}).includes('worse')

  return (
    <>
      {header}
      <Guide items={[
        { title: 'Log loss', body: 'How surprised the model was by what happened: lower is better. It rewards giving the right result a high chance and punishes being confidently wrong. Gaps of a few thousandths matter.' },
        { title: 'Against the bookmakers', body: "Each match is scored twice: with the model's chances and with the bookmakers' closing prices, their margin removed. A positive gap means the model was closer to what happened. Beating the closing price over many matches is the clearest sign of an edge; the prices are only used here to score, never as model inputs." },
        { title: 'The ranges', body: 'Each bar is the likely range of the true figure (about 95%). Green: all of it above zero. Red: all below. Grey: it crosses zero, so the result could be luck. Small samples give wide ranges; they narrow as matches settle. Where a table checks many rows at once (leagues, bands, models), each range is widened for how many there are, so one lucky row out of many is not shown as a clear result.' },
        { title: 'Worth at the closing price', body: "What a bet should return in the long run, judged by the bookmakers' last price before kick-off with their margin removed: the bet's price × that chance − 1. That last price is the best estimate of the real chance there is, so this shows whether bets can make money after a few dozen of them; wins and losses need thousands. A slip multiplies its matches. Only bets whose matches had a closing price count." },
        { title: 'Model claimed vs got', body: 'For every bet the model claims a return (its chance × the price − 1). If bets it claims +15% on return about 0%, its chances are too bold where it disagrees with the market.' },
        { title: 'Pretend bets', body: 'The forward test places one-unit pretend bets on every upcoming match: "value" when the model sees an edge of at least the forward-test threshold, "favourite" on its most likely result. They need no money and cover every match, so they settle far faster than real slips.' },
      ]} />
      <Headline r={r} />

      <Stats className="mb-6 grid-cols-2 lg:grid-cols-4">
        <Stat label="1X2 vs bookmakers (per match)" value={gap(v?.vs_market_1x2?.gap)}
              hint={<span className="flex flex-wrap items-center gap-1.5"><VerdictBadge {...s1} />{v?.vs_market_1x2?.needed ? `~${count(v.vs_market_1x2.needed)} matches to tell ${r.detect?.logloss}` : null}</span>} />
        <Stat label="Live vs back-test" value={backWorse ? 'Worse' : 'In line'}
              hint={<span className="flex flex-wrap items-center gap-1.5"><VerdictBadge verdict={backWorse ? 'bad' : 'good'} label={backWorse ? 'below promise' : 'as promised'} />run #{r.backtest_run}</span>} />
        <Stat label="Value bets, return per unit" value={spct(v?.value_roi?.roi)}
              hint={<span className="flex flex-wrap items-center gap-1.5"><VerdictBadge {...sRoi} />{count(v?.value_roi?.n)} bets · model claimed {spct(v?.value_roi?.claimed)}</span>} />
        <Stat label="Value bets, worth at the closing price" value={spct(v?.at_close?.mean)}
              hint={<span className="flex flex-wrap items-center gap-1.5"><VerdictBadge {...sWorth} />{count(v?.at_close?.n)} bets · {pct(v?.at_close?.beat_close, 0)} had a better price than the close</span>} />
      </Stats>

      <Card className="mb-6">
        <CardHeader title="Every model, live" aside={<span>positive gap = closer to what happened than the bookmakers</span>} />
        <Table head={['Model', 'Matches', '1X2 log loss', '1X2 vs bookmakers', 'O/U 2.5 vs bookmakers', 'BTTS log loss', 'Pretend bets']}>
          {r.models.map((m) => {
            const x = m.markets
            const back = x['1x2'].vs_backtest
            return (
              <tr key={m.model} className={m.model === r.primary ? 'bg-emerald-400/[0.04]' : ''}>
                <Td left>{modelLabel(m.model)}{m.model === r.primary && <span className="ml-2"><Badge tone="accent">used by strategies</Badge></span>}</Td>
                <Td>{count(m.matches)}</Td>
                <Td>
                  {loss(x['1x2'].logloss)}{back === 'worse' && <span className="ml-1 text-rose-400">↑</span>}
                  <div className="text-[11px] leading-none text-zinc-500">back-test {loss(x['1x2'].backtest)}</div>
                </Td>
                <Td><Range iv={x['1x2'].vs_market} scale={lossScale} format={(n) => gap(n)} /></Td>
                <Td><Range iv={x.ou25.vs_market} scale={lossScale} format={(n) => gap(n)} /></Td>
                <Td>{loss(x.btts.logloss)}</Td>
                <Td>
                  <span title={`value bets: ${m.rules.value?.n ?? 0} settled · favourites: ${m.rules.favourite?.n ?? 0} settled`}>
                    {spct(m.rules.value?.roi?.mean, 0)} <span className="text-zinc-500">·</span> {spct(m.rules.favourite?.roi?.mean, 0)}
                  </span>
                </Td>
              </tr>
            )
          })}
        </Table>
        <p className="border-t border-zinc-800 px-5 py-3 text-xs text-zinc-500">
          The bookmakers&apos; closing prices scored {loss(primary?.markets['1x2'].market_logloss)} on 1X2 on the same matches. A ↑ marks a model whose live log loss is clearly worse than its back-test.
          Pretend bets: the return per unit of the forward test's one-unit value bets · favourite bets (hover for how many settled).
          <LuckNote f={r.models_family} /> The headline above asks only about {modelLabel(r.primary)}, chosen in advance, so it uses the plain range.
        </p>
      </Card>

      <div className="mb-6 grid gap-6 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)]">
        {r.calibration && (
          <Card>
            <CardHeader title="Are its chances honest?" aside={
              <div className="flex gap-1">
                {(['1x2', 'ou25', 'btts'] as const).map((m) => (
                  <button key={m} type="button" onClick={() => setMarket(m)}
                          className={`whitespace-nowrap rounded-md px-2 py-1 text-xs ${market === m ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200'}`}>{SHORT[m]}</button>
                ))}
              </div>
            } />
            <div className="flex flex-col items-center px-5 py-4">
              <CalibrationChart data={r.calibration[market]} />
              <p className="mt-3 text-xs leading-relaxed text-zinc-500">
                Each dot is a group of predictions: across, the chance the model gave; up, how often it happened. Honest chances sit on the dashed line.
                The line through a dot is its likely range; a red dot's range misses the line. Bigger dots hold more outcomes.
                Average gap: {pct(r.calibration[market].error)} over {count(r.calibration[market].n)} outcomes; {r.calibration[market].clear_bins} of {r.calibration[market].bins.length} groups clearly off.
                <LuckNote f={r.calibration[market].family} />
              </p>
            </div>
          </Card>
        )}
        <Card>
          <CardHeader title="Week by week" aside={<span>{modelLabel(r.primary)}</span>} />
          <div className="px-5 pt-4">
            <div className="mb-1 text-xs text-zinc-400">Value bets, running profit (units)</div>
            <LineChart series={[{ name: 'Running profit', className: 'stroke-emerald-400', points: weekly.map((w) => ({ x: w.week, y: w.value_cumulative })) }]}
                       height={150} zeroLine format={(n) => signed(n, 2, ' u')} />
          </div>
          <Table head={['Week from', 'Matches', 'Model', 'Bookmakers', 'Gap', 'Value bets', 'Profit']}>
            {weekly.map((w) => (
              <tr key={w.week}>
                <Td left>{w.week}</Td>
                <Td>{count(w.matches)}</Td>
                <Td>{loss(w.logloss)}</Td>
                <Td dim>{loss(w.market_logloss)}</Td>
                <Td><span className={(w.gap ?? 0) < 0 ? 'text-rose-300' : 'text-emerald-300'}>{gap(w.gap)}</span></Td>
                <Td>{count(w.value_bets ?? 0)}</Td>
                <Td>{w.value_profit == null ? '—' : signed(w.value_profit, 2, ' u')}</Td>
              </tr>
            ))}
          </Table>
        </Card>
      </div>

      {value && (
        <Card className="mb-6">
          <CardHeader title={`Where ${modelLabel(r.primary)}'s value bets win and lose`} aside={
            <div className="flex gap-1">
              {([['edge_band', 'Claimed edge'], ['price_band', 'Price'], ['market', 'Market'], ['league', 'League']] as const).map(([k, label]) => (
                <button key={k} type="button" onClick={() => setSplit(k)}
                        className={`rounded-md px-2 py-1 text-xs ${split === k ? 'bg-zinc-800 text-zinc-100' : 'text-zinc-400 hover:text-zinc-200'}`}>{label}</button>
              ))}
            </div>
          } />
          <Table head={BET_HEAD}>
            <BetRow label={<b className="font-medium">All value bets</b>} b={value.all} roiScale={roiScale} />
            {value[split].rows.map((b) => (
              <BetRow key={b.key} b={b} roiScale={roiScale}
                      label={split === 'league' ? leagueName(b.key ?? '') : split === 'market' ? MARKET[b.key ?? ''] ?? b.key : split === 'edge_band' ? `edge ${b.key}` : `price ${b.key}`} />
            ))}
          </Table>
          <p className="border-t border-zinc-800 px-5 py-3 text-xs text-zinc-500">
            One-unit pretend bets wherever the model saw an edge. If bigger claimed edges don&apos;t return more, the model&apos;s disagreements with the market are mostly its own mistakes.
            Rows with fewer than the minimum settled bets are dimmed: their range is too wide to read.
            <LuckNote f={value[split].family} />
          </p>
        </Card>
      )}

      <div className="mb-6 grid gap-6 *:min-w-0">
        <Card>
          <CardHeader title="Your strategies' slips" aside={<span>paper and real money</span>} />
          {(['real', 'paper'] as const).map((kind) => {
            const group = r.slips?.[kind]
            if (!group) return null
            return (
              <div key={kind} className="border-b border-zinc-800 last:border-b-0">
                <div className="px-5 pb-1 pt-3 text-xs font-medium text-zinc-300">{kind === 'real' ? 'Real money (₹)' : 'Paper (₹, pretend)'}</div>
                <Table head={BET_HEAD}>
                  <BetRow label={<b className="font-medium">All</b>} b={group.all} roiScale={roiScale} money />
                  {group.strategies.rows.map((b) => <BetRow key={b.key} label={b.key} b={b} roiScale={roiScale} money />)}
                </Table>
              </div>
            )
          })}
          <p className="px-5 py-3 text-xs text-zinc-500">
            &ldquo;Model claimed&rdquo; is the model&apos;s own chance for the whole slip × its total odds − 1. A negative figure means the slip was placed even though the model expected it to lose on average.
            &ldquo;Worth at the close&rdquo;: what a slip should return in the long run, judged by the last prices before kick-off. It counts slips whose every match had one ({count(r.slips?.real?.all.at_close?.n ?? 0)} real, {count(r.slips?.paper?.all.at_close?.n ?? 0)} different paper ones); each match costs the slip a bit more.
            <LuckNote f={r.slips?.real?.strategies.family ?? r.slips?.paper?.strategies.family} />
          </p>
        </Card>
        {r.agreement && (
          <Card>
            <CardHeader title="Must every model agree?" aside={<span>each pick once, one unit staked</span>} />
            <Table head={BET_HEAD}>
              {r.agreement.rows.map((b) => (
                <BetRow key={b.key} b={b} roiScale={roiScale}
                        label={b.key === 'agreed' ? 'Every model agreed' : 'One model disputed it'} />
              ))}
            </Table>
            <p className="px-5 py-3 text-xs text-zinc-500">
              Slips may also take a pick when another model is far less sure of it than the one that chose it. Real slips skipped those until 25 December, but in past seasons that cost money.
              If the disputed picks do clearly worse than the agreed ones here, the rule can be switched on again: real_max_disagreement on the Settings page.
              <LuckNote f={r.agreement.family} />
            </p>
          </Card>
        )}
        {r.value_kinds && (
          <Card>
            <CardHeader title="Which value did the picks have?" aside={<span>each pick once, one unit staked</span>} />
            <Table head={BET_HEAD}>
              {r.value_kinds.rows.map((b) => (
                <BetRow key={b.key} b={b} roiScale={roiScale} label={VALUE_KINDS[b.key ?? ''] ?? b.key} />
              ))}
            </Table>
            <p className="px-5 py-3 text-xs text-zinc-500">
              A slip first takes picks with value after the pick correction. Only when no slip fits from those, it takes picks with value by the model&apos;s own chance, so most match days have a bet.
              If that second kind is worth clearly less at the close here, it can be switched off: own_value_step on the Settings page.
              <LuckNote f={r.value_kinds.family} />
            </p>
          </Card>
        )}
        {r.leagues && (
          <Card>
            <CardHeader title="By league" aside={<span>1X2, against the bookmakers</span>} />
            <Table head={['League', 'Matches', 'Log loss', 'Gap to bookmakers (range)']}>
              {r.leagues.map((l) => (
                <tr key={l.league} className={l.enough ? '' : 'opacity-60'}>
                  <Td left>{leagueName(l.league)}{!l.enough && <span className="ml-2 text-[11px] text-zinc-500">too few</span>}</Td>
                  <Td>{count(l.matches)}</Td>
                  <Td>{loss(l.logloss)}</Td>
                  <Td><Range iv={l.vs_market} scale={Math.max(lossScale, 0.1)} format={(n) => gap(n)} /></Td>
                </tr>
              ))}
            </Table>
            {r.leagues_family && r.leagues_family.groups > 1 && (
              <p className="border-t border-zinc-800 px-5 py-3 text-xs text-zinc-500"><LuckNote f={r.leagues_family} /></p>
            )}
          </Card>
        )}
      </div>
    </>
  )
}
