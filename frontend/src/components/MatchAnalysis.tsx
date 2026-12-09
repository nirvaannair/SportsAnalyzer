import { useQuery } from '@tanstack/react-query'
import { Star, X } from 'lucide-react'
import { useEffect } from 'react'
import {
  api, type AnalysisMetric, type FormRow, type MatchAnalysis as Analysis, type MatchNewsArticle, type MatchNewsSide,
  type ReportedPlayer, type TeamPlayers,
} from '../lib/api'

const pct = (v: number | null | undefined) => (v == null ? '—' : `${Math.round(v * 100)}%`)
const MARKET: Record<string, string> = { '1x2': 'Result', ou25: 'Goals 2.5', btts: 'Both score' }
const RESULT_TONE = {
  W: 'bg-emerald-500 text-white',
  D: 'bg-zinc-300 text-zinc-800 dark:bg-zinc-600 dark:text-zinc-100',
  L: 'bg-rose-500 text-white',
}
const MOOD_TONE = { good: 'bg-emerald-500', bad: 'bg-rose-500', neutral: 'bg-zinc-300 dark:bg-zinc-600' }

function Section({ title, children, aside }: { title: string; children: React.ReactNode; aside?: React.ReactNode }) {
  return (
    <section className="border-t border-zinc-100 px-6 py-5 dark:border-zinc-800">
      <div className="mb-3 flex items-baseline justify-between gap-3">
        <h3 className="text-xs font-semibold text-zinc-500 dark:text-zinc-400">{title}</h3>
        {aside}
      </div>
      {children}
    </section>
  )
}

function selectionLabel(a: Analysis, market: string, selection: string) {
  if (market === '1x2') return selection === 'home' ? a.home.name : selection === 'away' ? a.away.name : 'Draw'
  if (market === 'ou25') return selection === 'over' ? 'Over 2.5' : 'Under 2.5'
  return selection === 'yes' ? 'Yes' : 'No'
}

/** One bar split into home / draw / away chances. */
function ResultBar({ h, d, a, strong }: { h: number; d: number; a: number; strong: boolean }) {
  return (
    <div className={`flex h-6 overflow-hidden rounded-md text-[11px] font-medium ${strong ? '' : 'opacity-70'}`}>
      <div className="flex items-center justify-center bg-sky-600 text-white" style={{ width: `${h * 100}%` }}>{h >= 0.08 && pct(h)}</div>
      <div className="flex items-center justify-center bg-zinc-300 text-zinc-800 dark:bg-zinc-600 dark:text-zinc-100" style={{ width: `${d * 100}%` }}>{d >= 0.08 && pct(d)}</div>
      <div className="flex items-center justify-center bg-orange-500 text-white" style={{ width: `${a * 100}%` }}>{a >= 0.08 && pct(a)}</div>
    </div>
  )
}

function fmt(v: number | null, digits: number) {
  return v == null ? '—' : v.toLocaleString('en-IN', { minimumFractionDigits: digits, maximumFractionDigits: digits })
}

/** Home value | bars | away value. Bar length = standing among every team playing soon (longer = better). */
function MetricRow({ m }: { m: AnalysisMetric }) {
  const win = (side: 'home' | 'away') =>
    m.favours === side ? 'font-semibold text-emerald-700 dark:text-emerald-400' : 'text-zinc-600 dark:text-zinc-300'
  const bar = (side: 'home' | 'away') =>
    m.favours === side ? 'bg-emerald-500' : m.favours === 'level' ? 'bg-zinc-400' : 'bg-zinc-300 dark:bg-zinc-600'
  const tip = (side: 'home' | 'away') => {
    const v = side === 'home' ? m.home_standing : m.away_standing
    if (v == null) return m.about || undefined
    const text = m.better === 'none' ? `higher than ${Math.round(v * 100)}% of teams playing soon` : `better than ${Math.round(v * 100)}% of teams playing soon`
    return m.about ? `${m.about} ${text}.` : `${text[0].toUpperCase()}${text.slice(1)}.`
  }
  const width = (v: number | null) => `${Math.max(2, (v ?? 0) * 100)}%`
  return (
    <div className="grid grid-cols-[4.5rem_1fr_minmax(8rem,12rem)_1fr_4.5rem] items-center gap-2 py-1 text-sm">
      <span className={`tabular text-right ${win('home')}`} title={tip('home')}>{fmt(m.home, m.digits)}</span>
      <div className="flex h-2 justify-end rounded-l-full bg-zinc-100 dark:bg-zinc-800" title={tip('home')}>
        {m.home_standing != null && <div className={`h-2 rounded-l-full ${bar('home')}`} style={{ width: width(m.home_standing) }} />}
      </div>
      <span className="text-center text-xs text-zinc-500 dark:text-zinc-400" title={m.about || undefined}>{m.label}</span>
      <div className="h-2 rounded-r-full bg-zinc-100 dark:bg-zinc-800" title={tip('away')}>
        {m.away_standing != null && <div className={`h-2 rounded-r-full ${bar('away')}`} style={{ width: width(m.away_standing) }} />}
      </div>
      <span className={`tabular ${win('away')}`} title={tip('away')}>{fmt(m.away, m.digits)}</span>
    </div>
  )
}

function Form({ rows }: { rows: FormRow[] }) {
  if (!rows.length) return <p className="text-sm text-zinc-500">No results yet.</p>
  return (
    <div>
      <div className="mb-2 flex gap-1">
        {[...rows].reverse().map((r, i) => (
          <span key={i} title={`${r.venue} v ${r.opponent} ${r.score}`}
            className={`flex size-6 items-center justify-center rounded text-xs font-semibold ${RESULT_TONE[r.result]}`}>{r.result}</span>
        ))}
      </div>
      <ul className="space-y-0.5 text-xs text-zinc-600 dark:text-zinc-400">
        {rows.map((r, i) => (
          <li key={i} className="flex gap-2">
            <span className="tabular w-20 text-zinc-400">{new Date(r.date).toLocaleDateString('en-GB', { day: '2-digit', month: 'short', year: '2-digit' })}</span>
            <span className="w-4">{r.venue}</span>
            <span className="flex-1 truncate">{r.opponent}</span>
            <span className="tabular">{r.score}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

const STATUS_TONE = {
  out: 'bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-300',
  doubt: 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300',
  back: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300',
}
const STATUS_WORD = { out: 'out', doubt: 'doubtful', back: 'back' }
const KIND_WORD: Record<string, string> = { news: 'news', local: 'local', fan: 'fan site', blog: 'blog', fantasy: 'team news' }
const MOOD_WORD = { good: 'Positive', bad: 'Negative', neutral: 'Mixed' }

function ago(iso: string) {
  const h = Math.round((Date.now() - new Date(iso).getTime()) / 3_600_000)
  return h < 1 ? 'just now' : h < 48 ? `${h} h ago` : `${Math.round(h / 24)} d ago`
}

function Headline({ n }: { n: MatchNewsArticle }) {
  return (
    <li className="flex gap-2">
      <span className={`mt-1.5 size-2 shrink-0 rounded-full ${MOOD_TONE[n.mood ?? 'neutral']}`} title={`${n.mood ?? 'neutral'} news (${n.sentiment.toFixed(2)})`} />
      <span className="min-w-0">
        {n.url ? <a href={n.url} target="_blank" rel="noreferrer" className="hover:underline">{n.headline}</a> : n.headline}
        <span className="ml-1 whitespace-nowrap text-xs text-zinc-400">
          {n.source_label}{n.kind !== 'news' && ` (${KIND_WORD[n.kind] ?? n.kind})`} · {ago(n.published_at)}
        </span>
        {n.players.filter((p) => p.status).map((p) => (
          <span key={p.id} className={`ml-1 rounded px-1 text-[10px] font-medium ${STATUS_TONE[p.status!]}`}>{p.name} {STATUS_WORD[p.status!]}</span>
        ))}
      </span>
    </li>
  )
}

function Reported({ p }: { p: ReportedPlayer }) {
  const proof = p.evidence[0]
  return (
    <li className="py-1.5">
      <div className="flex items-center gap-2 text-sm">
        <span className={`w-16 shrink-0 rounded px-1.5 py-0.5 text-center text-[11px] font-medium ${STATUS_TONE[p.status]}`}>{p.status_label}</span>
        <span className="min-w-0 flex-1 truncate">
          {p.name}
          <span className="ml-1 text-xs text-zinc-400">{p.position ?? ''}{p.regular ? ' · regular' : ''}{p.minutes != null ? ` · ${p.minutes.toLocaleString('en-IN')} min ${p.season ?? ''}` : ''}</span>
        </span>
        <span className="tabular w-12 text-right text-xs font-medium" title="With/without impact: team goal difference per 90 with him on the pitch minus off it">
          {p.impact == null ? '—' : `${p.impact >= 0 ? '+' : ''}${p.impact.toFixed(2)}`}
        </span>
      </div>
      {proof && (
        <div className="ml-[4.5rem] truncate text-[11px] text-zinc-500 dark:text-zinc-400" title={p.evidence.map((e) => `${e.source_label}: ${e.headline}`).join('\n')}>
          {proof.url ? <a href={proof.url} target="_blank" rel="noreferrer" className="hover:underline">{proof.headline}</a> : proof.headline}
          {' '}· {proof.source_label} · {ago(proof.published_at)}{p.evidence.length > 1 && ` · +${p.evidence.length - 1} more`}
        </div>
      )}
    </li>
  )
}

function NewsSide({ side }: { side: MatchNewsSide }) {
  const kinds = Object.entries(side.kinds).sort((a, b) => b[1] - a[1])
  return (
    <div className="min-w-0">
      <div className="mb-1 text-sm font-medium">{side.team}</div>
      <p className="mb-2 text-xs text-zinc-500 dark:text-zinc-400">{side.summary}</p>
      <div className="mb-3 flex flex-wrap items-center gap-1.5 text-xs">
        {side.mood_label && (
          <span className={`rounded px-1.5 py-0.5 font-medium ${side.mood_label === 'good' ? STATUS_TONE.back : side.mood_label === 'bad' ? STATUS_TONE.out : 'bg-zinc-100 text-zinc-700 dark:bg-zinc-800 dark:text-zinc-300'}`}
            title="Mood balanced across sources: no source counts more than a few articles, fan sites and blogs count less">
            {MOOD_WORD[side.mood_label]} {side.mood != null && `${side.mood > 0 ? '+' : ''}${side.mood.toFixed(2)}`}
          </span>
        )}
        <span className="text-zinc-500">{side.articles} articles · {side.sources} sources</span>
        {kinds.length > 0 && <span className="text-zinc-400">({kinds.map(([k, n]) => `${n} ${KIND_WORD[k] ?? k}`).join(', ')})</span>}
      </div>
      <div className="mb-1 flex items-baseline justify-between text-xs font-medium text-zinc-500 dark:text-zinc-400">
        <span>Availability</span>
        <span title="Players reported out (doubtful count half) and the with/without impact the team loses (players rated below zero don't count): what the models get as news inputs">
          missing {side.out_n.toLocaleString('en-IN')} · impact lost {side.out_impact.toFixed(2)}
        </span>
      </div>
      {side.reported.length ? (
        <ul className="mb-3 divide-y divide-zinc-100 dark:divide-zinc-800">{side.reported.map((p) => <Reported key={p.id} p={p} />)}</ul>
      ) : <p className="mb-3 text-sm text-zinc-500">No injuries, suspensions or returns reported.</p>}
      {side.reported_total > side.reported.length && <p className="mb-3 text-xs text-zinc-400">+{side.reported_total - side.reported.length} more reported</p>}
      <div className="mb-1 text-xs font-medium text-zinc-500 dark:text-zinc-400">Latest headlines</div>
      {side.latest.length ? <ul className="space-y-1.5 text-sm">{side.latest.map((n) => <Headline key={n.id} n={n} />)}</ul>
        : <p className="text-sm text-zinc-500">No recent articles.</p>}
    </div>
  )
}

function NewsSection({ a }: { a: Analysis }) {
  const q = useQuery({ queryKey: ['analysis-news', a.match.id], queryFn: () => api.matchNews(a.match.id) })
  const n = q.data
  const finished = a.match.status === 'finished'
  const favoured = n?.verdict.favours === 'home' ? a.home.name : n?.verdict.favours === 'away' ? a.away.name : null
  return (
    <Section title={finished ? 'News before kickoff' : 'What the news says'} aside={n && (
      <span className="text-xs text-zinc-400">
        {n.home.sources + n.away.sources > 0 ? `availability from the last ${n.window.availability_days} days` : ''}
      </span>
    )}>
      {!n ? <p className="text-sm text-zinc-500">{q.error ? (q.error as Error).message : 'Reading the news for both teams…'}</p> : (
        <>
          <div className={`mb-4 rounded-lg px-3 py-2 text-sm ${favoured ? 'bg-emerald-50 dark:bg-emerald-950/40' : 'bg-zinc-50 dark:bg-zinc-800/60'}`}>
            {favoured ? <><span className="font-semibold">News favours {favoured}</span>: {n.verdict.reasons.join('; ')}.</>
              : n.verdict.favours === 'level' ? <><span className="font-semibold">News is mixed</span>: {n.verdict.reasons.join('; ')}.</>
                : <span className="text-zinc-500">No clear difference in the news between the two teams.</span>}
            <span className="block text-xs text-zinc-500 dark:text-zinc-400">
              The same reported absences and news mood are model inputs (news features), and players reported out are left out of the expected XI.
            </span>
          </div>
          <div className="grid gap-6 sm:grid-cols-2">
            <NewsSide side={n.home} />
            <NewsSide side={n.away} />
          </div>
          {n.shared.length > 0 && (
            <div className="mt-5">
              <div className="mb-1 text-xs font-medium text-zinc-500 dark:text-zinc-400">About both teams ({n.shared_total})</div>
              <ul className="space-y-1.5 text-sm">{n.shared.map((x) => <Headline key={x.id} n={x} />)}</ul>
            </div>
          )}
          {!n.players_ready && <p className="mt-3 text-xs text-zinc-400">Player ratings are still being calculated; impacts appear shortly.</p>}
        </>
      )}
    </Section>
  )
}

function Players({ data }: { data: TeamPlayers }) {
  if (!data) return <p className="text-sm text-zinc-500">No lineup data for this team yet.</p>
  return (
    <div>
      <div className="mb-1 text-xs text-zinc-500 dark:text-zinc-400">Best XI impact {data.best_xi_impact.toFixed(2)}</div>
      <ul className="space-y-0.5 text-sm">
        {data.top.map((p) => (
          <li key={p.id} className="flex gap-2">
            <span className="w-9 text-xs text-zinc-400">{p.position ?? ''}</span>
            <span className="flex-1 truncate">{p.name}</span>
            <span className="tabular text-xs text-zinc-500">{p.goals}g {p.assists}a</span>
            <span className="tabular w-12 text-right font-medium">{p.impact >= 0 ? '+' : ''}{p.impact.toFixed(2)}</span>
          </li>
        ))}
      </ul>
    </div>
  )
}

function PlayersSection({ a }: { a: Analysis }) {
  const q = useQuery({ queryKey: ['analysis-players', a.match.id], queryFn: () => api.matchPlayers(a.match.id) })
  return (
    <Section title="Most influential players (with/without impact)">
      {q.data ? (
        <div className="grid gap-6 sm:grid-cols-2">
          <div><div className="mb-2 text-sm font-medium">{a.home.name}</div><Players data={q.data.home} /></div>
          <div><div className="mb-2 text-sm font-medium">{a.away.name}</div><Players data={q.data.away} /></div>
        </div>
      ) : <p className="text-sm text-zinc-500">{q.error ? (q.error as Error).message : 'Loading player ratings…'}</p>}
    </Section>
  )
}

function Body({ a }: { a: Analysis }) {
  const main = a.models.find((m) => m.default) ?? a.models[0]
  const groups = [...new Set(a.metrics.map((m) => m.group))]
  const kickoff = a.match.kickoff_at ? new Date(a.match.kickoff_at) : new Date(a.match.date)
  const finished = a.match.status === 'finished'
  const best = a.markets.filter((m) => m.edge != null).sort((x, y) => (y.edge ?? 0) - (x.edge ?? 0))[0]

  return (
    <>
      <header className="px-6 pb-5 pt-6">
        <div className="text-xs text-zinc-500 dark:text-zinc-400">
          {a.match.league_name} · {kickoff.toLocaleString('en-GB', { weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })}
        </div>
        <div className="mt-2 grid grid-cols-[1fr_auto_1fr] items-center gap-4">
          <div className="text-right text-xl font-semibold tracking-tight">{a.home.name}</div>
          <div className="tabular rounded-lg bg-zinc-100 px-3 py-1 text-lg font-semibold dark:bg-zinc-800">
            {finished ? `${a.match.home_goals} – ${a.match.away_goals}` : 'vs'}
          </div>
          <div className="text-xl font-semibold tracking-tight">{a.away.name}</div>
        </div>
        {main && (
          <div className="mt-4">
            <ResultBar h={main.p_home} d={main.p_draw} a={main.p_away} strong />
            <div className="mt-2 flex flex-wrap justify-between gap-2 text-xs text-zinc-500 dark:text-zinc-400">
              <span title="For information: the expected goals come from their own model, so they can differ a few points from the Over 2.5 chance, which is what bets use (model review ML 13)">Expected goals {main.exp_home_goals?.toFixed(2) ?? '—'} – {main.exp_away_goals?.toFixed(2) ?? '—'}</span>
              <span>Over 2.5 {pct(main.p_over25)} · Both score {pct(main.p_btts)}</span>
              <span>Model: {main.model}</span>
            </div>
          </div>
        )}
        {a.metrics.length > 0 && (
          <div className="mt-4 grid grid-cols-3 gap-2 text-center text-sm">
            <div className="rounded-lg bg-emerald-50 py-2 dark:bg-emerald-950/50"><div className="text-lg font-semibold">{a.tally.home}</div><div className="text-xs text-zinc-500">measures favour {a.home.name}</div></div>
            <div className="rounded-lg bg-zinc-50 py-2 dark:bg-zinc-800/60"><div className="text-lg font-semibold">{a.tally.level}</div><div className="text-xs text-zinc-500">about level</div></div>
            <div className="rounded-lg bg-emerald-50 py-2 dark:bg-emerald-950/50"><div className="text-lg font-semibold">{a.tally.away}</div><div className="text-xs text-zinc-500">measures favour {a.away.name}</div></div>
          </div>
        )}
      </header>

      <NewsSection a={a} />

      <Section title="Every model's view" aside={<span className="text-xs text-zinc-400">home · draw · away</span>}>
        <div className="space-y-2">
          {a.models.map((m) => (
            <div key={m.model} className="grid grid-cols-[8rem_1fr_7rem] items-center gap-3 text-sm">
              <span className={m.default ? 'font-semibold' : 'text-zinc-500 dark:text-zinc-400'}>{m.model}{m.default && <Star className="ml-1 inline size-3 -translate-y-px fill-current text-accent" aria-label="used by the strategies" />}</span>
              <ResultBar h={m.p_home} d={m.p_draw} a={m.p_away} strong={m.default} />
              <span className="tabular text-right text-xs text-zinc-500">xG {m.exp_home_goals?.toFixed(1) ?? '—'}–{m.exp_away_goals?.toFixed(1) ?? '—'}</span>
            </div>
          ))}
          {!a.models.length && <p className="text-sm text-zinc-500">No predictions for this match yet.</p>}
        </div>
      </Section>

      <Section title="Prices and value" aside={best && (best.edge ?? 0) > 0 ? <span className="text-xs text-emerald-600 dark:text-emerald-400">Best value: {MARKET[best.market]} {selectionLabel(a, best.market, best.selection)} (+{((best.edge ?? 0) * 100).toFixed(1)}%)</span> : undefined}>
        <div className="overflow-x-auto">
          <table className="w-full min-w-[520px] text-sm">
            <thead><tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
              <th className="py-1 font-medium">Market</th><th className="font-medium">Pick</th>
              <th className="text-right font-medium">Model chance</th><th className="text-right font-medium">Fair odds</th>
              <th className="text-right font-medium">Price</th><th className="text-right font-medium">Edge</th>
            </tr></thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {a.markets.map((m) => (
                <tr key={`${m.market}-${m.selection}`}>
                  <td className="py-1.5 text-zinc-500">{MARKET[m.market]}</td>
                  <td>{selectionLabel(a, m.market, m.selection)}</td>
                  <td className="tabular text-right">{pct(m.p)}</td>
                  <td className="tabular text-right">{m.fair_price?.toFixed(2) ?? '—'}</td>
                  <td className="tabular text-right" title={m.price_source === 'stake' ? 'Stake price' : 'Market average'}>{m.price?.toFixed(2) ?? '—'}{m.price_source === 'stake' && <span className="ml-1 text-[10px] text-emerald-600">S</span>}</td>
                  <td className={`tabular text-right font-medium ${m.edge == null ? 'text-zinc-400' : m.edge > 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}`}>
                    {m.edge == null ? '—' : `${m.edge > 0 ? '+' : ''}${(m.edge * 100).toFixed(1)}%`}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        <p className="mt-2 text-xs text-zinc-400">Edge = model chance × price − 1. Positive means the price pays more than the model thinks is fair. Prices are never model inputs.</p>
      </Section>

      <Section title="Team comparison" aside={<span className="text-xs text-zinc-400">bar = how good vs every team playing soon · green = ahead in this match</span>}>
        {a.metrics_note && <p className="text-sm text-zinc-500">{a.metrics_note}</p>}
        {groups.map((g) => (
          <div key={g} className="mb-3">
            <div className="mb-1 text-center text-[11px] font-semibold text-zinc-400">{g}</div>
            {a.metrics.filter((m) => m.group === g).map((m) => <MetricRow key={m.feature} m={m} />)}
          </div>
        ))}
      </Section>

      <Section title="Recent form">
        <div className="grid gap-6 sm:grid-cols-2">
          <div><div className="mb-2 text-sm font-medium">{a.home.name}</div><Form rows={a.form.home} /></div>
          <div><div className="mb-2 text-sm font-medium">{a.away.name}</div><Form rows={a.form.away} /></div>
        </div>
      </Section>

      <Section title="Previous meetings">
        {a.h2h.length ? (
          <ul className="space-y-1 text-sm">
            {a.h2h.map((m, i) => (
              <li key={i} className="grid grid-cols-[5rem_1fr_auto_1fr] items-center gap-2">
                <span className="tabular text-xs text-zinc-400">{new Date(m.date).toLocaleDateString('en-GB', { month: 'short', year: 'numeric' })}</span>
                <span className="truncate text-right">{m.home}</span>
                <span className="tabular rounded bg-zinc-100 px-2 font-medium dark:bg-zinc-800">{m.score}</span>
                <span className="truncate">{m.away}</span>
              </li>
            ))}
          </ul>
        ) : <p className="text-sm text-zinc-500">They haven't met in the data we hold.</p>}
      </Section>

      <PlayersSection a={a} />
    </>
  )
}

/** Full-screen window comparing the two teams of one match. */
export default function MatchAnalysisDialog({ matchId, onClose }: { matchId: number; onClose: () => void }) {
  const q = useQuery({ queryKey: ['analysis', matchId], queryFn: () => api.matchAnalysis(matchId) })
  useEffect(() => {
    const key = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [onClose])
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-zinc-950/50 p-4 sm:p-8" onClick={onClose}>
      <div role="dialog" aria-modal="true" aria-label="Match analysis"
        className="relative w-full max-w-4xl rounded-2xl border border-zinc-200 bg-white shadow-2xl dark:border-zinc-800 dark:bg-zinc-900"
        onClick={(e) => e.stopPropagation()}>
        <button onClick={onClose} aria-label="Close" className="absolute right-4 top-4 rounded-md p-1.5 text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800">
          <X className="size-4" />
        </button>
        {q.data ? <Body a={q.data} /> : (
          <div className="px-6 py-16 text-center text-sm text-zinc-500">{q.error ? (q.error as Error).message : 'Analysing the match…'}</div>
        )}
      </div>
    </div>
  )
}
