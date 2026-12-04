import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, Ban, Check, Maximize2, Play, ReceiptText, RotateCcw, ShieldCheck, X } from 'lucide-react'
import { AnimatePresence, animate, motion } from 'motion/react'
import { useEffect, useMemo, useState, type ReactNode } from 'react'
import { Guide } from '../components/Guide'
import MatchAnalysisDialog from '../components/MatchAnalysis'
import { Badge, Card, CardHeader, EmptyState, PageHeader } from '../components/ui'
import { api, type SlipBet, type SlipLegView, type SlipStrategy, type SlipsView } from '../lib/api'
import { modelLabel } from '../lib/models'
import { setting } from '../lib/settings'

const pct = (v: number | null | undefined, digits = 0) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`)
const signed = (v: number, digits = 1) => `${v >= 0 ? '+' : '−'}${Math.abs(v * 100).toFixed(digits)}%`
const rupees = (v: number) => `₹${v.toLocaleString('en-IN', { maximumFractionDigits: 2 })}`
const kickoff = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'
const age = (minutes: number | null) =>
  minutes == null ? '—' : minutes < 90 ? `${Math.round(minutes)} min` : minutes < 48 * 60 ? `${(minutes / 60).toFixed(1)} h` : `${Math.round(minutes / 1440)} days`

/** A number that counts up to its value whenever the value (or `replay`) changes. */
function CountUp({ value, format = (v) => Math.round(v).toLocaleString('en-IN'), replay }: { value: number; format?: (v: number) => string; replay?: unknown }) {
  const [shown, setShown] = useState(0)
  useEffect(() => {
    const controls = animate(0, value, { duration: 0.9, ease: 'easeOut', onUpdate: setShown })
    return () => controls.stop()
  }, [value, replay])
  return <span className="tabular">{format(shown)}</span>
}

const MODE_TONE = { paper: 'neutral', approve: 'warn', auto: 'bad' } as const
function ModeBadges({ s }: { s: SlipStrategy }) {
  return (
    <>
      <Badge tone={s.enabled ? 'accent' : 'neutral'}>{s.enabled ? 'on' : 'off'}</Badge>
      <Badge tone={MODE_TONE[s.mode]}>{s.mode === 'paper' ? 'paper (pretend)' : `${s.mode} (real money)`}</Badge>
    </>
  )
}

// --------------------------------------------------------------------------- data checks strip

function Checks({ view }: { view: SlipsView }) {
  const { stake } = view
  const group = (key: string) => stake.groups.find((g) => g.key === key)?.count ?? 0
  const p = stake.prices
  const cards: { label: string; value: number; unit: string; tone: 'ok' | 'warn' | 'bad' | 'plain'; title?: string }[] = [
    { label: 'Stake fixtures captured', value: stake.captured, unit: 'not kicked off yet', tone: 'plain', title: 'Fixtures the Stake helper has stored from the pages it reads (our leagues every few minutes, plus pages you open)' },
    { label: 'Simulated (SRL)', value: group('simulated'), unit: 'excluded: not real matches', tone: group('simulated') ? 'warn' : 'ok' },
    { label: "Leagues we don't model", value: group('untracked') + group('other_sport'), unit: `excluded (${group('other_sport')} other sports)`, tone: 'plain' },
    { label: 'Not linked to our match', value: group('unlinked'), unit: 'excluded: never bet', tone: group('unlinked') ? 'warn' : 'ok' },
    { label: 'Real matches, linked', value: stake.linked_matches, unit: 'in our 10 leagues', tone: 'ok' },
    { label: p.real_limit_minutes ? 'Fresh Stake prices' : 'Stake prices', value: p.fresh_real, unit: p.real_limit_minutes ? `of ${p.outcomes} under ${p.real_limit_minutes} min old` : `newest ${age(p.newest_minutes)} old (no age limit)`, tone: p.fresh_real ? 'ok' : 'bad', title: `Newest ${age(p.newest_minutes)}, median ${age(p.median_minutes)}, oldest ${age(p.oldest_minutes)}` },
  ]
  const tones = { ok: 'text-emerald-600 dark:text-emerald-400', warn: 'text-amber-600 dark:text-amber-400', bad: 'text-rose-500', plain: 'text-zinc-500' }
  return (
    <div className="grid grid-cols-2 gap-2 sm:grid-cols-3 xl:grid-cols-6">
      {cards.map((c, i) => (
        <motion.div key={c.label} title={c.title} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.08 }}
          className="rounded-lg border border-zinc-200 bg-white px-3 py-2 dark:border-zinc-800 dark:bg-zinc-900">
          <div className="truncate text-[11px] font-medium text-zinc-500">{c.label}</div>
          <div className="text-lg font-semibold"><CountUp value={c.value} /></div>
          <div className={`truncate text-[10px] ${tones[c.tone]}`}>{c.unit}</div>
        </motion.div>
      ))}
    </div>
  )
}

// --------------------------------------------------------------------------- the funnel

type Stage = { key: string; label: string; count: number; removed: { label: string; count: number; why?: string | null }[] }

function stages(view: SlipsView, s: SlipStrategy): Stage[] {
  const g = (key: string) => view.stake.groups.find((x) => x.key === key)!
  const out: Stage[] = [
    { key: 'captured', label: 'Stake fixtures captured by the helper', count: view.stake.captured, removed: [] },
    { key: 'ours', label: 'Real football in our 10 leagues', count: view.stake.real_in_our_leagues,
      removed: ['simulated', 'other_sport', 'untracked'].map((k) => ({ label: g(k).label, count: g(k).count, why: g(k).why })) },
    { key: 'linked', label: 'Linked to one of our matches', count: view.stake.linked_matches,
      removed: [{ label: g('unlinked').label, count: view.stake.real_in_our_leagues - view.stake.linked_matches, why: g('unlinked').why }] },
  ]
  for (const f of s.funnel) {
    const before = out[out.length - 1].count
    out.push({ key: f.key, label: f.label, count: f.count, removed: before > f.count ? [{ label: f.note ?? 'removed', count: before - f.count }] : [] })
  }
  return out
}

function Funnel({ view, s, step, replay }: { view: SlipsView; s: SlipStrategy; step: number; replay: unknown }) {
  const rows = stages(view, s)
  const top = Math.max(1, rows[0].count)
  return (
    <div className="space-y-1.5">
      {rows.map((r, i) => {
        const shown = i <= step
        const width = r.count === 0 ? 0 : Math.max(3, Math.sqrt(r.count / top) * 100) // sqrt: small stages stay visible
        const last = i === rows.length - 1
        return (
          <div key={r.key} className={`grid grid-cols-1 items-center gap-x-3 gap-y-0.5 text-xs md:grid-cols-[15rem_1fr_16rem] ${shown ? '' : 'opacity-30'}`}>
            <div className="truncate text-zinc-600 dark:text-zinc-300"><span className="mr-1 text-zinc-400">{i + 1}</span>{r.label}</div>
            <div className="relative flex h-6 justify-center rounded-md bg-zinc-50 dark:bg-zinc-800/40">
              <motion.div key={`${replay}`} className={`flex h-full items-center justify-center rounded-md text-[11px] font-semibold text-white ${last ? 'bg-gradient-to-r from-emerald-500 to-teal-400' : i < 3 ? 'bg-sky-500/80' : 'bg-emerald-600/80'}`}
                initial={{ width: '100%', opacity: 0.4 }} animate={shown ? { width: `${width}%`, opacity: 1 } : { width: '100%', opacity: 0.15 }}
                transition={{ duration: 0.7, ease: 'easeOut' }}>
                {shown && <CountUp value={r.count} replay={replay} />}
              </motion.div>
              {i === step && (
                <motion.span className="absolute inset-0 rounded-md ring-2 ring-emerald-400/50" animate={{ opacity: [0.2, 0.9, 0.2] }} transition={{ repeat: Infinity, duration: 1.4 }} />
              )}
            </div>
            <div className="min-h-4 text-[11px] text-zinc-500">
              {shown && r.removed.filter((x) => x.count > 0).map((x) => (
                <motion.div key={x.label} initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 0.35 }} title={x.why ?? undefined} className="truncate">
                  <span className="tabular font-medium text-rose-500">−{x.count}</span> {x.label}
                </motion.div>
              ))}
            </div>
          </div>
        )
      })}
      {s.market_avg.matches > 0 && (
        <p className="pt-1 text-[11px] text-amber-600 dark:text-amber-400">
          Paper only: {s.market_avg.matches} more matches were priced from the market average (not Stake); {s.market_avg.candidates} passed the rules, {s.market_avg.chosen} chosen. These can never be bet on Stake.
        </p>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------- the slip

function LegCard({ leg, i, active, onPick, sure }: { leg: SlipLegView; i: number; active: boolean; onPick: () => void; sure: boolean }) {
  return (
    <motion.button onClick={onPick} layout
      initial={{ opacity: 0, y: -60, rotate: -3, scale: 0.95 }} animate={{ opacity: 1, y: 0, rotate: 0, scale: 1 }}
      transition={{ delay: 0.25 + i * 0.35, type: 'spring', stiffness: 260, damping: 18 }}
      className={`w-full rounded-lg border px-3 py-2 text-left text-xs transition-colors ${active ? 'border-emerald-500/70 bg-emerald-50 dark:bg-emerald-950/30' : 'border-zinc-200 bg-white hover:border-emerald-400/60 dark:border-zinc-700 dark:bg-zinc-900'}`}>
      <div className="flex items-center justify-between gap-2 text-[11px] text-zinc-500">
        <span className="truncate">{leg.league_name} · {kickoff(leg.kickoff_at)}</span>
        <span className="shrink-0">{leg.price_source === 'stake' ? `Stake price ${age(leg.price_age_minutes)} old` : 'market average (paper)'}</span>
      </div>
      <div className="mt-0.5 flex items-baseline justify-between gap-2">
        <span className="truncate font-semibold">{leg.match}</span>
        <span className="tabular shrink-0 text-base font-semibold">{leg.price.toFixed(2)}</span>
      </div>
      <div className="flex items-baseline justify-between gap-2">
        <span className="truncate text-emerald-700 dark:text-emerald-400">{leg.pick}</span>
        <span className="tabular shrink-0 text-zinc-500">
          {pct(leg.p_raw)} → <b className="text-zinc-800 dark:text-zinc-100">{pct(leg.p)}</b> · value <b className="text-emerald-600 dark:text-emerald-400">{signed(leg.edge)}</b>
          {sure && <ShieldCheck className="ml-1 inline size-3.5 text-emerald-500" />}
        </span>
      </div>
    </motion.button>
  )
}

function Slip({ bet, s, picked, onPick }: { bet: SlipBet; s: SlipStrategy; picked: number | null; onPick: (id: number) => void }) {
  return (
    <div className="relative rounded-xl border-2 border-dashed border-zinc-300 bg-zinc-50/60 p-3 dark:border-zinc-700 dark:bg-zinc-950/40">
      <div className="mb-2 flex items-center justify-between text-[11px] uppercase tracking-wide text-zinc-500">
        <span className="flex items-center gap-1"><ReceiptText className="size-3.5" />{bet.type === 'multi' ? `Multi · ${bet.legs.length} legs` : 'Single'}</span>
        <span>{s.name}</span>
      </div>
      <div className="space-y-1.5">
        {bet.legs.map((leg, i) => (
          <LegCard key={`${leg.match_id}${leg.selection}`} leg={leg} i={i} active={picked === leg.match_id} onPick={() => onPick(leg.match_id)} sure={!!s.sure_mode} />
        ))}
      </div>
      <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 0.4 + bet.legs.length * 0.35 }}
        className="mt-3 grid grid-cols-2 gap-x-4 gap-y-1 border-t border-dashed border-zinc-300 pt-2 text-xs dark:border-zinc-700 sm:grid-cols-3">
        <Total label={bet.type === 'multi' ? 'Combined price' : 'Price'} value={bet.price.toFixed(2)} />
        <Total label={bet.type === 'multi' ? "Model's chance (legs independent)" : "Model's chance"} value={`${pct(bet.p_raw, 1)} → ${pct(bet.p, 1)}`} hint="the models' own → after the pick correction" />
        <Total label="Value" value={signed(bet.edge)} good={bet.edge >= 0} />
        <Total label="Stake" value={rupees(bet.stake)} hint={stakeHow(s)} />
        <Total label="Returns if it wins" value={rupees(bet.returns)} />
        <Total label="Expected profit" value={rupees(bet.expected_profit)} good={bet.expected_profit >= 0} hint="stake × value" />
      </motion.div>
    </div>
  )
}

function Total({ label, value, hint, good }: { label: string; value: string; hint?: string; good?: boolean }) {
  return (
    <div title={hint}>
      <div className="truncate text-[10px] uppercase tracking-wide text-zinc-500">{label}</div>
      <div className={`tabular font-semibold ${good === undefined ? '' : good ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'}`}>{value}</div>
    </div>
  )
}

function stakeHow(s: SlipStrategy) {
  if (s.kind === 'compound') return `compounding ladder: next step ₹${s.ladder_stake ?? s.rules.starting_bet}, ${s.rules.reinvest_pct}% of each win reinvested`
  if (s.kind === 'kelly') return `${s.rules.kelly_fraction} Kelly of the ₹${s.available.toFixed(0)} pot`
  if (s.kind === 'fixed') return `₹${s.rules.starting_bet ?? 1} on every slip`
  if (s.kind === 'chain') return `compounding: new slips ₹${s.rules.starting_bet ?? 1}; a won slip's stake + ${s.rules.reinvest_pct}% of its profit goes on the next slip`
  return `${s.rules.stake_pct}% of the ₹${s.available.toFixed(0)} pot (compounds as the pot grows)`
}

// --------------------------------------------------------------------------- why this match / why not

function WhyLeg({ leg, onOpen }: { leg: SlipLegView; onOpen: () => void }) {
  const reasons = leg.reasons
  const all = [...(reasons?.for ?? []), ...(reasons?.against ?? [])]
  const scale = Math.max(1e-6, ...all.map((r) => Math.abs(r.push)))
  const who = (side: string | null) => (side === 'home' ? leg.home : side === 'away' ? leg.away : null)
  const value = (v: number | null) => (v == null ? 'no data' : Math.abs(v) >= 100 ? v.toFixed(0) : v.toFixed(2))
  return (
    <motion.div key={`${leg.match_id}${leg.selection}`} initial={{ opacity: 0, x: 12 }} animate={{ opacity: 1, x: 0 }} className="space-y-3">
      <div className="flex items-start justify-between gap-2">
        <div>
          <div className="text-[11px] uppercase tracking-wide text-zinc-500">Why this match</div>
          <div className="font-semibold">{leg.pick} <span className="text-zinc-400">in</span> {leg.match}</div>
        </div>
        <button onClick={onOpen} className="flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs hover:bg-zinc-100 dark:hover:bg-zinc-800">
          <Maximize2 className="size-3.5" />Full analysis
        </button>
      </div>
      <ul className="space-y-1">
        {leg.checks.map((c, i) => (
          <motion.li key={c} initial={{ opacity: 0, x: -8 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 0.1 + i * 0.12 }} className="flex gap-2 text-xs">
            <Check className="mt-0.5 size-3.5 shrink-0 text-emerald-500" /><span>{c}</span>
          </motion.li>
        ))}
      </ul>
      <div>
        <div className="mb-1 text-[11px] font-medium text-zinc-500">What pushed the model {reasons?.variant ? `(XGBoost, ${reasons.variant === 'league' ? 'league-tuned' : 'global'})` : ''}</div>
        {!reasons || reasons.error ? (
          <p className="text-xs text-zinc-500">{reasons?.error ?? 'No explanation available.'}</p>
        ) : (
          <div className="space-y-1.5">
            {all.map((r, i) => (
              <motion.div key={`${r.label}${r.side}${i}`} initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: 0.5 + i * 0.08 }} className="text-xs">
                <div className="flex items-baseline justify-between gap-2">
                  <span className="truncate">{who(r.side) && <span className="text-zinc-500">{who(r.side)}: </span>}{r.label}</span>
                  <span className="tabular shrink-0 text-zinc-500">{value(r.value)}</span>
                </div>
                <div className="relative mt-0.5 h-1.5 rounded-full bg-zinc-100 dark:bg-zinc-800">
                  <div className="absolute inset-y-0 left-1/2 w-px bg-zinc-300 dark:bg-zinc-600" />
                  <motion.div className={`absolute inset-y-0 rounded-full ${r.push >= 0 ? 'left-1/2 bg-emerald-500' : 'right-1/2 bg-rose-500'}`}
                    initial={{ width: 0 }} animate={{ width: `${(Math.abs(r.push) / scale) * 50}%` }} transition={{ delay: 0.6 + i * 0.08, duration: 0.5 }} />
                </div>
              </motion.div>
            ))}
            <div className="flex justify-between pt-0.5 text-[10px] text-zinc-500"><span>← against this pick</span><span>for this pick →</span></div>
          </div>
        )}
      </div>
    </motion.div>
  )
}

function NearMisses({ s, onOpen }: { s: SlipStrategy; onOpen: (id: number) => void }) {
  if (!s.near_misses.length) return <p className="text-xs text-zinc-500">No other priced selection to show.</p>
  return (
    <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
      {s.near_misses.map((n, i) => (
        <motion.li key={`${n.match_id}${n.market}${n.selection}`} initial={{ opacity: 0, y: 6 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.06 }}>
          <button onClick={() => onOpen(n.match_id)} className="w-full py-1.5 text-left text-xs hover:bg-zinc-50 dark:hover:bg-zinc-800/40">
            <div className="flex items-baseline justify-between gap-2">
              <span className="truncate"><span className="font-medium">{n.pick}</span> <span className="text-zinc-500">· {n.match} · {n.league}</span></span>
              <span className="tabular shrink-0 text-zinc-500">@ {n.price.toFixed(2)} · {pct(n.p_raw)} → {pct(n.p)} · <span className={n.edge >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'}>{signed(n.edge)}</span></span>
            </div>
            <div className="flex items-center gap-1 text-[11px] text-rose-600 dark:text-rose-400"><X className="size-3 shrink-0" /><span className="truncate">{n.reason}</span></div>
          </button>
        </motion.li>
      ))}
    </ul>
  )
}

function Selections({ s }: { s: SlipStrategy }) {
  return (
    <ul className="space-y-0.5 text-xs">
      {s.selections.filter((x) => x.count !== 0 || ['total', 'candidates', 'chosen'].includes(x.key)).map((x) => {
        const total = ['total', 'candidates', 'chosen'].includes(x.key)
        return (
          <li key={x.key} className={`flex justify-between gap-2 ${total ? 'border-t border-zinc-100 pt-0.5 font-semibold dark:border-zinc-800' : 'text-zinc-500'}`}>
            <span className="truncate">{x.label}</span>
            <span className={`tabular ${x.count < 0 ? 'text-rose-500' : ''}`}>{x.count < 0 ? `−${-x.count}` : x.count}</span>
          </li>
        )
      })}
    </ul>
  )
}

// --------------------------------------------------------------------------- excluded Stake fixtures, history

function Excluded({ view }: { view: SlipsView }) {
  return (
    <div className="grid gap-3 text-xs md:grid-cols-2">
      {view.stake.groups.map((g) => (
        <div key={g.key}>
          <div className="flex items-center gap-1.5 font-medium"><Ban className="size-3.5 text-rose-500" />{g.label} <span className="tabular text-zinc-500">({g.count})</span></div>
          <p className="text-[11px] text-zinc-500">{g.why}</p>
          <ul className="mt-1 space-y-0.5 text-[11px]">
            {g.examples.map((e) => (
              <li key={`${e.name}${e.tournament}`} className="truncate">{e.name} <span className="text-zinc-500">· {e.country} / {e.tournament}{e.detail ? ` · ${e.detail}` : ''}</span></li>
            ))}
            {g.count === 0 && <li className="text-zinc-400">none right now</li>}
          </ul>
        </div>
      ))}
      {view.stake.untracked_tournaments.length > 0 && (
        <div className="md:col-span-2">
          <div className="font-medium">Tournaments on Stake we don't model</div>
          <div className="mt-1 flex flex-wrap gap-1">
            {view.stake.untracked_tournaments.map((t) => <Badge key={`${t.country}${t.tournament}`}>{t.country} · {t.tournament} ({t.count})</Badge>)}
          </div>
        </div>
      )}
    </div>
  )
}

const STATUS_TONE: Record<string, 'accent' | 'bad' | 'neutral' | 'warn'> = { won: 'accent', lost: 'bad', void: 'neutral', open: 'warn' }

function History({ view, strategy }: { view: SlipsView; strategy: string | null }) {
  const rows = strategy ? view.history.filter((h) => h.strategy === strategy) : view.history
  if (!rows.length) return <p className="px-4 py-3 text-xs text-zinc-500">No slips made yet{strategy ? ' by this strategy' : ''}.</p>
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-xs">
        <thead className="text-left text-[11px] text-zinc-500">
          <tr><th className="px-4 py-1.5 font-medium">Made</th><th className="font-medium">Strategy</th><th className="font-medium">Legs (each leg's result)</th>
            <th className="text-right font-medium">Price</th><th className="text-right font-medium">Stake</th><th className="px-4 text-right font-medium">Result</th></tr>
        </thead>
        <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {rows.map((h) => (
            <tr key={h.id} className="align-top">
              <td className="whitespace-nowrap px-4 py-1.5 text-zinc-500">#{h.id} · {kickoff(h.created_at)}</td>
              <td className="py-1.5 pr-2">{h.strategy} <span className="text-zinc-500">({h.mode})</span></td>
              <td className="py-1.5 pr-2">
                {h.legs.map((l, i) => (
                  <div key={i} className="flex items-center gap-1.5">
                    <Badge tone={STATUS_TONE[l.status] ?? 'neutral'}>{l.status}</Badge>
                    <span className="truncate">{l.pick} <span className="text-zinc-500">· {l.match}{l.score ? ` · ${l.score}` : ''} @ {l.price?.toFixed(2)}</span></span>
                    {l.mismatch && <AlertTriangle className="size-3.5 text-amber-500" />}
                  </div>
                ))}
              </td>
              <td className="tabular py-1.5 text-right">{h.price.toFixed(2)}</td>
              <td className="tabular py-1.5 text-right">{rupees(h.stake)}</td>
              <td className="px-4 py-1.5 text-right">
                <Badge tone={STATUS_TONE[h.status] ?? 'neutral'}>{h.status}</Badge>
                {h.profit != null && <div className={`tabular ${h.profit >= 0 ? 'text-emerald-600' : 'text-rose-500'}`}>{h.profit >= 0 ? '+' : ''}{rupees(h.profit)}</div>}
                {h.order_status && <div className="text-[10px] text-zinc-500">Stake: {h.order_status}</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

/** The slip this strategy made most recently (shown when it has nothing to bet right now). */
function LatestSlip({ view, strategy }: { view: SlipsView; strategy: string }) {
  const h = view.history.find((x) => x.strategy === strategy)
  if (!h) return null
  return (
    <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: 0.3 }}
      className="mx-auto mt-4 max-w-xl rounded-lg border border-zinc-200 bg-white px-3 py-2 text-left text-xs dark:border-zinc-700 dark:bg-zinc-900">
      <div className="mb-1 flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-500">
        <span>Most recent slip it made: #{h.id} · {kickoff(h.created_at)} · {h.mode}</span>
        <span className="flex items-center gap-1.5">
          <span className="tabular">@ {h.price.toFixed(2)} · {rupees(h.stake)}</span>
          <Badge tone={STATUS_TONE[h.status] ?? 'neutral'}>{h.status}</Badge>
        </span>
      </div>
      {h.legs.map((l, i) => (
        <div key={i} className="flex items-center gap-1.5">
          <Badge tone={STATUS_TONE[l.status] ?? 'neutral'}>{l.status}</Badge>
          <span className="truncate">{l.pick} <span className="text-zinc-500">· {l.match}{l.score ? ` · ${l.score}` : ''} @ {l.price?.toFixed(2)}{l.p != null ? ` · chance ${pct(l.p)}` : ''}</span></span>
        </div>
      ))}
    </motion.div>
  )
}

// --------------------------------------------------------------------------- page

function Section({ title, aside, children, className = '' }: { title: string; aside?: ReactNode; children: ReactNode; className?: string }) {
  return (
    <Card className={className}>
      <CardHeader title={title} aside={aside} />
      <div className="px-4 py-3">{children}</div>
    </Card>
  )
}

export default function BetSlips() {
  const slips = useQuery({ queryKey: ['slips'], queryFn: api.slips, refetchInterval: setting<number>('slips.refresh_seconds') * 1000 })
  const stageMs = setting<number>('slips.stage_seconds') * 1000
  const view = slips.data
  const [chosenId, setChosenId] = useState<number | null>(null)
  const [step, setStep] = useState(0)
  const [replay, setReplay] = useState(0)
  const [picked, setPicked] = useState<number | null>(null)
  const [open, setOpen] = useState<number | null>(null)

  const strategies = useMemo(() => view?.strategies ?? [], [view])
  const s = strategies.find((x) => x.id === chosenId) ?? strategies.find((x) => x.bets.length) ?? strategies.find((x) => x.enabled) ?? strategies[0]
  const nStages = s ? 3 + s.funnel.length : 0
  const legs = s?.bets.flatMap((b) => b.legs) ?? []
  const leg = legs.find((l) => l.match_id === picked) ?? legs[0]

  const choose = (id: number) => {
    if (id === s?.id) return
    setChosenId(id)
    setStep(0)
    setReplay((r) => r + 1)
    setPicked(null)
  }
  useEffect(() => {
    if (!nStages || step >= nStages - 1) return
    const timer = setTimeout(() => setStep(step + 1), stageMs)
    return () => clearTimeout(timer)
  }, [step, nStages, stageMs])
  const done = step >= nStages - 1

  const guide = [
    { title: 'What is this page?', body: 'How each strategy builds its bet slip right now, step by step, from every match the Stake helper has seen down to the few legs it picks, with the reason for every leg and for the best ones it turned down. It runs the autopilot\'s own selection code (nothing is placed from here).' },
    { title: 'Why so few matches?', body: 'Stake lists hundreds of football matches, but only real matches in our 10 leagues that are linked to a match in our database can be analysed. Simulated "SRL" games, other sports and leagues we don\'t model are removed first. Then a match needs a fresh, open Stake price, value after the pick correction, and must pass the strategy\'s own rules.' },
    { title: 'Pick correction', body: 'The models\' chances on the picks we bet were too high in past results (winner\'s curse), so a correction learned from settled picks pulls them down before value is judged. A pick shows "raw → corrected".' },
    { title: 'Value', body: 'Value = corrected chance × Stake price − 1. A multi multiplies the legs\' chances (they are on different matches, treated as independent) and the legs\' prices.' },
    { title: 'Why not these', body: 'The best selections that did not make it, with the first rule each one failed: no value, value removed by the correction, chance outside the strategy\'s band, odds outside its range, not very sure, or simply not the best combination.' },
    { title: 'Paper, approve, auto', body: 'Paper bets are pretend. Approve waits for your click on the Stake page. Auto is sent by the helper while Stake execution is on, within the .env limits. Strategies that are off show what they would build.' },
  ]

  return (
    <>
      <PageHeader title="Bet slips" description="How each strategy builds its slip from the matches on Stake, and why each match was picked."
        actions={view && (
          <div className="flex items-center gap-2 text-xs text-zinc-500">
            <motion.span className="size-2 rounded-full bg-emerald-500" animate={{ opacity: [1, 0.3, 1] }} transition={{ repeat: Infinity, duration: 1.5 }} />
            updated {new Date(view.at).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
          </div>
        )} />
      <Guide items={guide} />
      {!view || !s ? (
        <Card><EmptyState icon={<ReceiptText className="size-6" />} title={slips.error ? 'Could not load' : 'Building the slips…'}
          body={slips.error ? (slips.error as Error).message : 'Running every strategy\'s selection on the matches seen on Stake.'} /></Card>
      ) : (
        <div className="space-y-4">
          <Checks view={view} />

          <div className="flex flex-wrap items-center gap-1.5">
            {strategies.map((x) => (
              <button key={x.id} onClick={() => choose(x.id)}
                className={`flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs transition-colors ${x.id === s.id ? 'border-emerald-500/60 bg-emerald-50 font-medium dark:bg-emerald-950/40' : 'border-zinc-200 bg-white hover:bg-zinc-50 dark:border-zinc-800 dark:bg-zinc-900 dark:hover:bg-zinc-800'}`}>
                <span className={`size-1.5 rounded-full ${x.enabled ? 'bg-emerald-500' : 'bg-zinc-400'}`} />
                {x.name}
                <span className="text-zinc-500">{x.mode}</span>
                {x.bets.length > 0 && <span className="rounded bg-emerald-600 px-1 text-[10px] text-white">{x.bets.reduce((n, b) => n + b.legs.length, 0)}</span>}
              </button>
            ))}
          </div>

          <Section title={`How “${s.name}” narrows Stake down to its ${s.bet_style === 'multi' ? 'slip' : 'bets'}`}
            aside={<div className="flex items-center gap-1.5">
              <ModeBadges s={s} />
              <button onClick={() => { setStep(0); setReplay((r) => r + 1) }} className="rounded-md p-1 hover:bg-zinc-100 dark:hover:bg-zinc-800" aria-label="Replay">
                {done ? <RotateCcw className="size-3.5" /> : <Play className="size-3.5" />}
              </button>
            </div>}>
            <Funnel view={view} s={s} step={step} replay={replay} />
            <p className="mt-2 text-[11px] text-zinc-500">
              {s.rules.pick_by === 'chance'
                ? <>{modelLabel(s.model)} · the {s.rules.multi_legs ? `${s.rules.multi_legs}-match ` : ''}slip with the best chance of winning{s.rules.target_window ? ` with total odds ${s.rules.target_window[0]}–${s.rules.target_window[1]}` : ' from the likeliest picks'} · no value rule</>
                : <>{modelLabel(s.model)} · each {s.bet_style === 'multi' ? 'leg' : 'bet'} needs {pct(s.rules.leg_edge)}+ value
              {s.bet_style === 'multi' && <> · whole slip {pct(s.rules.min_edge)}+ value{s.rules.target_window ? ` · total odds ${s.rules.target_window[0]}–${s.rules.target_window[1]} (target ${s.rules.target_odds})` : ` · ${s.rules.multi_legs} legs`}</>}</>}
              {(s.rules.min_prob > 0 || s.rules.max_prob < 1) && <> · chance {pct(s.rules.min_prob)}–{pct(s.rules.max_prob)}</>}
              {' '}· odds {s.rules.min_price}–{s.rules.max_price} · markets {s.rules.markets.join(', ')}
              {' '}· pick correction {view.correction.active ? `on (${view.correction.picks} settled picks)` : 'not active'}
            </p>
          </Section>

          <div className="grid gap-4 xl:grid-cols-[1fr_24rem]">
            <div className="min-w-0 space-y-4">
              <Section title={s.bet_style === 'multi' ? 'The slip' : 'The bets'} aside={<span className="text-[11px] text-zinc-500">{s.what_happens}</span>}>
                <AnimatePresence mode="wait">
                  {!done ? (
                    <motion.div key="wait" exit={{ opacity: 0 }} className="flex h-28 items-center justify-center gap-2 text-xs text-zinc-400">
                      <motion.span className="size-1.5 rounded-full bg-emerald-500" animate={{ opacity: [0.2, 1, 0.2] }} transition={{ repeat: Infinity, duration: 1.1 }} />
                      narrowing down the matches…
                    </motion.div>
                  ) : s.bets.length ? (
                    <motion.div key={`bets-${replay}`} className="space-y-3">
                      {s.bets.map((b, i) => <Slip key={i} bet={b} s={s} picked={leg?.match_id ?? null} onPick={setPicked} />)}
                    </motion.div>
                  ) : (
                    <motion.div key={`none-${replay}`} initial={{ opacity: 0, scale: 0.97 }} animate={{ opacity: 1, scale: 1 }}
                      className="rounded-xl border-2 border-dashed border-zinc-300 px-4 py-5 text-center text-sm dark:border-zinc-700">
                      <div className="font-medium">No slip right now</div>
                      <ul className="mt-1 space-y-0.5 text-xs text-zinc-500">{s.notes.map((n) => <li key={n}>{n}</li>)}</ul>
                      {s.skipped && <p className="mt-1 text-[11px] text-zinc-400">Also: {s.skipped}</p>}
                      <LatestSlip view={view} strategy={s.name} />
                    </motion.div>
                  )}
                </AnimatePresence>
                {done && s.bets.length > 0 && (s.notes.length > 0 || s.skipped) && (
                  <ul className="mt-2 space-y-0.5 text-[11px] text-zinc-500">{s.notes.map((n) => <li key={n}>{n}</li>)}{s.skipped && <li>Also: {s.skipped}</li>}</ul>
                )}
              </Section>
              <Section title="Every selection, counted">
                <Selections s={s} />
                <p className="mt-2 text-[11px] text-zinc-500">
                  One row per home/draw/away, over/under 2.5 and both-teams-score selection the model has a chance for. Each removed selection is counted once, at the first rule it fails; the rows add up to what is left. Stake prices are only fetched for home / draw / away, so most goal-market selections have no price.
                </p>
              </Section>
            </div>
            <div className="space-y-4">
              <Section title="Why this match">
                {done && leg ? <WhyLeg leg={leg} onOpen={() => setOpen(leg.match_id)} /> : <p className="text-xs text-zinc-500">{done ? 'Nothing was picked, so there is nothing to explain. See why not below.' : 'Waiting for the slip…'}</p>}
              </Section>
              <Section title="Why not these">
                <NearMisses s={s} onOpen={setOpen} />
              </Section>
            </div>
          </div>

          <Section title="Stake fixtures left out, and why"><Excluded view={view} /></Section>
          <Card>
            <CardHeader title="Slips actually made" aside={<span className="text-[11px] text-zinc-500">latest, all strategies · Stake execution {view.execution_on ? 'ON' : 'off'}</span>} />
            <History view={view} strategy={null} />
          </Card>
        </div>
      )}
      {open !== null && <MatchAnalysisDialog matchId={open} onClose={() => setOpen(null)} />}
    </>
  )
}
