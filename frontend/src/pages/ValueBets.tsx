import { useQuery } from '@tanstack/react-query'
import { Sparkles } from 'lucide-react'
import { useState } from 'react'
import MatchAnalysisDialog from '../components/MatchAnalysis'
import { Badge, Card, CardHeader, EmptyState, PageHeader, Stat, Stats } from '../components/ui'
import { api } from '../lib/api'
import { rupees } from '../lib/format'
import { leagues, refresh, setting } from '../lib/settings'

const MARKETS: Record<string, string> = { '': 'All markets', '1x2': 'Result', ou25: 'Goals 2.5', btts: 'Both score' }
const pct = (v: number) => `${(v * 100).toFixed(1)}%`
/** A value that can be negative, printed like a statement: "+4.2%", "−3.0%" (true minus sign), never "+-3%". */
const signedPct = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${pct(Math.abs(v))}`
const signTone = (v: number) => (v > 0 ? 'text-emerald-400' : v < 0 ? 'text-rose-400' : 'text-zinc-400')

function pickLabel(r: { market: string; selection: string; home: string; away: string }) {
  if (r.market === '1x2') return r.selection === 'home' ? `${r.home} to win` : r.selection === 'away' ? `${r.away} to win` : 'Draw'
  if (r.market === 'ou25') return r.selection === 'over' ? 'Over 2.5 goals' : 'Under 2.5 goals'
  return r.selection === 'yes' ? 'Both teams score' : 'Not both teams score'
}

function Select({ value, onChange, children }: { value: string; onChange: (v: string) => void; children: React.ReactNode }) {
  return (
    <select value={value} onChange={(e) => onChange(e.target.value)}
      className="rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-sm dark:border-zinc-800 dark:bg-zinc-900">
      {children}
    </select>
  )
}

/** The slip the Value multi strategy would bet right now (nothing is placed). */
function MultiSlip({ onOpen }: { onOpen: (id: number) => void }) {
  const name = setting<string>('strategies.multi.value_page_strategy')
  const simple = setting<{ min_leg_value: number; min_legs: number; fewer_matches: boolean; own_value_step: boolean }>('strategies.simple')
  const legValue = simple.min_leg_value
  const strategies = useQuery({ queryKey: ['strategies'], queryFn: api.strategies })
  const strategy = strategies.data?.find((s) => s.name === name)
  const preview = useQuery({
    queryKey: ['strategy-preview', strategy?.id], queryFn: () => api.previewStrategy(strategy!.id),
    enabled: !!strategy, refetchInterval: refresh('slow'),
  })
  if (!strategy) return null
  const slip = preview.data?.bets[0]
  const mode = strategy.mode === 'paper' ? 'paper bets only' : strategy.mode === 'approve' ? 'real bets after your approval' : 'real bets automatically'
  return (
    <Card className="mb-6">
      <CardHeader title={`As one multi · ${name}`} aside={
        <span className="text-xs text-zinc-500">
          {strategy.enabled ? `on · ${mode}` : 'off'} · {strategy.multi_legs ? `${strategy.multi_legs} matches${simple.fewer_matches && strategy.multi_legs > simple.min_legs ? ` (or fewer, at least ${simple.min_legs})` : ''}` : 'any number of matches'}
          {strategy.target_odds ? `, total odds up to ${strategy.target_odds}` : ''} · {legValue > -1 ? `the likeliest picks with ${Math.round(legValue * 100)}%+ value on every leg${simple.own_value_step ? ", else by the model's own chance" : ''}` : 'the likeliest picks, no value rule'}
        </span>
      } />
      {!preview.data ? <p className="px-5 pb-4 text-sm text-zinc-500">Building the slip…</p> : !slip ? (
        <p className="px-5 pb-4 text-sm text-zinc-500">No slip right now: {preview.data.notes.join('; ') || 'not enough value picks'}.</p>
      ) : (
        <div className="px-5 pb-4">
          <ul className="divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
            {slip.legs.map((l) => (
              <li key={`${l.match_id}-${l.market}`} className="flex cursor-pointer items-center gap-3 py-1.5 hover:bg-zinc-50 dark:hover:bg-zinc-800/40" onClick={() => onOpen(l.match_id)}>
                <span className="min-w-0 flex-1 truncate"><span className="font-medium">{l.pick}</span> <span className="text-xs text-zinc-500">{l.match}</span></span>
                <span className="tabular w-16 text-right text-xs text-zinc-500">{pct(l.p)}</span>
                <span className="tabular w-14 text-right">{l.price.toFixed(2)}{l.price_source === 'stake' && <span className="ml-0.5 text-[10px] text-emerald-600">S</span>}</span>
                <span className={`tabular w-16 text-right ${signTone(l.edge)}`} title="Value at this price: model chance × price − 1">{signedPct(l.edge)}</span>
              </li>
            ))}
          </ul>
          <Stats className="mt-3 grid-cols-2 sm:grid-cols-5">
            <Stat label="Total odds" value={`${slip.price.toFixed(2)}×`} />
            <Stat label="Model chance all win" value={pct(slip.p)} />
            <Stat label="Value on the slip" value={signedPct(slip.edge)}
              hint={slip.edge < 0 ? 'Below the price after the pick correction. No slip had value after it, so these picks have value by the model\'s own chance.' : undefined} />
            <Stat label="Stake" value={rupees(slip.stake)} />
            <Stat label="Returns if all win" value={rupees(slip.returns)} />
          </Stats>
          <p className="mt-2 text-xs text-zinc-500">
            Preview only. The strategy builds the slip with the best chance by the model within its total odds, and
            places it automatically when it is on ({mode} now; change it on the Overview page). Real bets use Stake prices
            only (marked S), so legs priced at the market average can't go to Stake until the helper captures Stake's price.
          </p>
        </div>
      )}
    </Card>
  )
}

export default function ValueBets() {
  const [model, setModel] = useState('')
  const [market, setMarket] = useState('')
  const [league, setLeague] = useState('')
  const [source, setSource] = useState('')
  const [minEdge, setMinEdge] = useState('0.05')
  const [open, setOpen] = useState<number | null>(null)
  const models = useQuery({ queryKey: ['models'], queryFn: api.models })
  const q = useQuery({
    queryKey: ['value', model, market, league, source, minEdge],
    queryFn: () => api.valueBets({ model, market, league, source, min_edge: minEdge }),
    refetchInterval: refresh('slow'),
  })
  const d = q.data
  const rows = d?.rows ?? []

  return (
    <>
      <PageHeader
        title="Value bets"
        description="Every upcoming match and market where a price pays more than the model's fair odds, best first. Chances are corrected for how our past picks actually did (see Results). Click one for the full analysis."
        actions={
          <div className="flex flex-wrap gap-2">
            <Select value={model} onChange={setModel}>
              <option value="">Default model</option>
              {(models.data ?? []).map((m) => <option key={m.model} value={m.model}>{m.model}</option>)}
            </Select>
            <Select value={league} onChange={setLeague}>
              <option value="">All leagues</option>
              {leagues().map((l) => <option key={l.code} value={l.code}>{l.name}</option>)}
            </Select>
            <Select value={market} onChange={setMarket}>
              {Object.entries(MARKETS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
            </Select>
            <Select value={source} onChange={setSource}>
              <option value="">Any price</option>
              <option value="stake">Stake prices only</option>
              <option value="market_avg">Market average only</option>
            </Select>
            <Select value={minEdge} onChange={setMinEdge}>
              {['0', '0.02', '0.05', '0.1', '0.2'].map((v) => <option key={v} value={v}>Edge ≥ {Number(v) * 100}%</option>)}
            </Select>
          </div>
        }
      />
      <MultiSlip onOpen={setOpen} />
      <Card>
        <CardHeader
          title={d ? `${rows.length} picks · ${d.analysed} matches analysed in the next ${d.lookahead_days} days · ${d.priced} with prices` : 'Analysing…'}
          aside={<span className="text-xs text-zinc-500">model: {d?.model ?? '…'}</span>}
        />
        {rows.length === 0 && !q.isLoading ? (
          <EmptyState icon={<Sparkles className="size-6" />} title="No picks with this filter"
            body="Lower the minimum edge or widen the filters. Matches need a price (Stake or market average) to appear." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[820px] text-sm">
              <thead>
                <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                  <th className="px-5 py-2.5 font-medium">Pick</th>
                  <th className="px-3 py-2.5 font-medium">Kick-off</th>
                  <th className="px-3 py-2.5 text-right font-medium">Model chance</th>
                  <th className="px-3 py-2.5 text-right font-medium" title="1 ÷ price (includes the bookmaker's margin)">Price implies</th>
                  <th className="px-3 py-2.5 text-right font-medium">Fair odds</th>
                  <th className="px-3 py-2.5 text-right font-medium">Price</th>
                  <th className="px-5 py-2.5 text-right font-medium">Edge</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                {rows.map((r) => (
                  <tr key={`${r.match_id}-${r.market}-${r.selection}`} onClick={() => setOpen(r.match_id)}
                    className="cursor-pointer hover:bg-zinc-50 dark:hover:bg-zinc-800/40" title="Open the match analysis">
                    <td className="px-5 py-2.5">
                      <div className="font-medium">{pickLabel(r)}</div>
                      <div className="text-xs text-zinc-500">{r.home} v {r.away} · {r.league_name}</div>
                    </td>
                    <td className="tabular whitespace-nowrap px-3 py-2.5 text-zinc-500">
                      {new Date(r.kickoff_at ?? r.date).toLocaleString('en-GB', { weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}
                    </td>
                    <td className="tabular px-3 py-2.5 text-right font-medium"
                      title={r.p_raw != null && r.p_raw !== r.p ? `Model said ${pct(r.p_raw)}; corrected for how our past picks actually did` : undefined}>
                      {pct(r.p)}{r.p_raw != null && Math.abs(r.p_raw - r.p) > 0.005 && <div className="text-xs font-normal text-zinc-400">model {pct(r.p_raw)}</div>}
                    </td>
                    <td className="tabular px-3 py-2.5 text-right text-zinc-500">{pct(1 / r.price)}</td>
                    <td className="tabular px-3 py-2.5 text-right text-zinc-500">{r.fair_price?.toFixed(2)}</td>
                    <td className="tabular px-3 py-2.5 text-right">
                      {r.price.toFixed(2)} {r.price_source === 'stake' ? <Badge tone="accent">Stake</Badge> : <span className="text-xs text-zinc-400">avg</span>}
                    </td>
                    <td className={`tabular px-5 py-2.5 text-right font-semibold ${signTone(r.edge)}`}>{signedPct(r.edge)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <p className="border-t border-zinc-100 px-5 py-3 text-xs text-zinc-500 dark:border-zinc-800 dark:text-zinc-400">
          Edge = model chance × price − 1. Our models are still less accurate than the bookmakers overall (see Models), so a
          very large edge is more often the model being wrong than a real bargain. The Forward test page shows whether these
          picks actually win once matches are played. Only Stake prices can be bet for real.
        </p>
      </Card>
      {open !== null && <MatchAnalysisDialog matchId={open} onClose={() => setOpen(null)} />}
    </>
  )
}
