import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Activity, Brain, ChevronLeft, ChevronRight, Database, Gavel, Layers, Maximize2, Pause, Play, Scale, ScanSearch, Star, Wallet } from 'lucide-react'
import { AnimatePresence, animate, motion } from 'motion/react'
import { Fragment, useEffect, useMemo, useState, type ComponentType, type ReactNode } from 'react'
import { Guide } from '../components/Guide'
import MatchAnalysisDialog from '../components/MatchAnalysis'
import { Badge, Card, EmptyState, PageHeader } from '../components/ui'
import { api, type LiveExplain, type LiveInput, type LiveMatch, type LiveSelection, type LiveView, type PatternProbs } from '../lib/api'
import { modelLabel } from '../lib/models'
import { setting } from '../lib/settings'

// The six steps of the walk-through, in the order the system works.
const STEPS: { title: string; icon: ComponentType<{ className?: string }>; blurb: string }[] = [
  { title: 'Data', icon: Database, blurb: 'What the inputs are made of' },
  { title: 'Reasons', icon: Layers, blurb: 'Strongest inputs for this match' },
  { title: 'Models', icon: Brain, blurb: 'Every model\'s chances' },
  { title: 'Patterns', icon: ScanSearch, blurb: 'What past mistakes say' },
  { title: 'Price', icon: Scale, blurb: 'Corrected chance vs Stake' },
  { title: 'Decision', icon: Gavel, blurb: 'Value, and what the strategies did' },
]

const pct = (v: number | null | undefined, digits = 1) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`)
const kickoff = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'

function pickLabel(s: { market: string; selection: string }, m: Pick<LiveMatch, 'home' | 'away'>) {
  const names: Record<string, string> = {
    '1x2:home': `${m.home} to win`, '1x2:draw': 'Draw', '1x2:away': `${m.away} to win`,
    'ou25:over': 'Over 2.5 goals', 'ou25:under': 'Under 2.5 goals', 'btts:yes': 'Both teams score', 'btts:no': 'Not both score',
  }
  return names[`${s.market}:${s.selection}`] ?? `${s.market} ${s.selection}`
}

/** A number that counts up to its value whenever the value (or `replay`) changes. */
function CountUp({ value, format, replay }: { value: number; format: (v: number) => string; replay?: unknown }) {
  const [shown, setShown] = useState(0)
  useEffect(() => {
    const controls = animate(0, value, { duration: 0.9, ease: 'easeOut', onUpdate: setShown })
    return () => controls.stop()
  }, [value, replay])
  return <span className="tabular">{format(shown)}</span>
}

/** Animated connector between pipeline steps: dashes flow while the step is reached, a dot travels on arrival. */
function Connector({ active, arriving }: { active: boolean; arriving: boolean }) {
  return (
    <svg viewBox="0 0 60 12" className="h-3 w-full min-w-6" preserveAspectRatio="none" aria-hidden>
      <line x1="0" y1="6" x2="60" y2="6" className="stroke-zinc-300 dark:stroke-zinc-700" strokeWidth="2" />
      {active && (
        <line x1="0" y1="6" x2="60" y2="6" className="stroke-emerald-500" strokeWidth="2" strokeDasharray="6 6" />
      )}
      {arriving && (
        <motion.circle r="4" cy="6" className="fill-emerald-400" initial={{ cx: 0, opacity: 1 }} animate={{ cx: 60, opacity: [1, 1, 0] }}
          transition={{ duration: 0.7, ease: 'easeInOut' }} />
      )}
    </svg>
  )
}

function Pipeline({ step }: { step: number }) {
  return (
    <div className="flex items-center gap-1">
      {STEPS.map((s, i) => {
        const Icon = s.icon
        const reached = i <= step
        return (
          <div key={s.title} className="flex min-w-0 flex-1 items-center gap-1">
            {i > 0 && <div className="w-3 shrink-0 sm:w-8 lg:w-12"><Connector active={reached} arriving={i === step} /></div>}
            <div
              className={`relative flex min-w-0 flex-1 items-center gap-2 rounded-lg border px-2 py-2 transition-colors sm:px-3 ${i === step
                ? 'border-accent/60 bg-accent-soft'
                : reached ? 'border-zinc-200 bg-white dark:border-zinc-700 dark:bg-zinc-900' : 'border-dashed border-zinc-200 opacity-50 dark:border-zinc-800'}`}>
              <Icon className={`hidden size-4 shrink-0 sm:block ${reached ? 'text-emerald-600 dark:text-emerald-400' : 'text-zinc-400'}`} />
              <div className="min-w-0">
                <div className="truncate text-xs font-semibold">{i + 1}. {s.title}</div>
                <div className="hidden text-[11px] leading-snug text-zinc-500 line-clamp-2 lg:block">{s.blurb}</div>
              </div>
            </div>
          </div>
        )
      })}
    </div>
  )
}

/** A panel of the walk-through: hidden until its step is reached, then slides in. */
function StepPanel({ index, step, title, aside, children }: { index: number; step: number; title: string; aside?: ReactNode; children: ReactNode }) {
  const shown = step >= index
  return (
    <Card className={`relative overflow-hidden transition-shadow ${step === index ? 'ring-1 ring-accent/50' : ''}`}>
      <div className="flex items-center justify-between border-b border-zinc-100 px-4 py-2.5 dark:border-zinc-800">
        <h3 className="text-sm font-medium"><span className="mr-1.5 text-zinc-400">{index + 1}</span>{title}</h3>
        {shown && aside}
      </div>
      <div className="min-h-40 px-4 py-3">
        {shown ? (
          <motion.div initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ duration: 0.35 }}>{children}</motion.div>
        ) : (
          <div className="flex h-36 items-center justify-center gap-2 text-xs text-zinc-400">
            <motion.span className="size-1.5 rounded-full bg-zinc-400" animate={{ opacity: [0.2, 1, 0.2] }} transition={{ repeat: Infinity, duration: 1.2 }} />
            waiting for step {index}
          </div>
        )}
      </div>
    </Card>
  )
}

// --------------------------------------------------------------------------- step 1: what the inputs are made of

function DataStep({ explain }: { explain: LiveExplain | undefined }) {
  if (!explain) return <div className="text-xs text-zinc-500">Reading the model inputs…</div>
  const kinds = explain.kinds.filter((k) => k.share > 0.001)
  return (
    <div className="space-y-1.5">
      {kinds.map((k, i) => (
        <div key={k.kind} className="grid grid-cols-[8.5rem_1fr_3rem] items-center gap-2 text-xs">
          <span className="truncate text-zinc-600 dark:text-zinc-300">{k.kind}</span>
          <div className="h-2.5 overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
            <motion.div className="h-full rounded-full bg-zinc-400"
              initial={{ width: 0 }} animate={{ width: `${k.share * 100}%` }} transition={{ delay: i * 0.08, duration: 0.7, ease: 'easeOut' }} />
          </div>
          <span className="tabular text-right text-zinc-500">{pct(k.share, 0)}</span>
        </div>
      ))}
      <p className="pt-1.5 text-[11px] text-zinc-500">
        Share of the XGBoost model's reasoning ({explain.variant === 'league' ? 'league-tuned' : 'global'} version) by kind of data.
        {' '}{explain.inputs_known} of {explain.inputs_total} inputs have a value for this match.
        {explain.groups_off.length > 0 && <> Switched off in the live models (didn't help in testing): {explain.groups_off.join(', ')}.</>}
      </p>
    </div>
  )
}

// --------------------------------------------------------------------------- step 2: strongest reasons

/**
 * One input's push towards a side, in the fixture's order: home on the left, away on the right (as in "home vs
 * away" and the model bars below). Colours match the model bars below: home blue, away light grey.
 */
function Reason({ input, scale, i, match }: { input: LiveInput; scale: number; i: number; match: LiveMatch }) {
  const lean = input.home - input.away // > 0 favours the home side
  const width = Math.min(50, (Math.abs(lean) / scale) * 50)
  const who = input.side === 'home' ? match.home : input.side === 'away' ? match.away : null
  const value = input.value == null ? 'no data' : Math.abs(input.value) >= 100 ? input.value.toFixed(0) : input.value.toFixed(2)
  return (
    <motion.div initial={{ opacity: 0, x: -10 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: i * 0.12 }} className="text-xs">
      <div className="flex items-baseline justify-between gap-2">
        <span className="truncate">{who && <span className="text-zinc-500">{who}: </span>}{input.label}</span>
        <span className="tabular shrink-0 text-zinc-500">{value}</span>
      </div>
      <div className="relative mt-0.5 h-2 rounded-full bg-zinc-100 dark:bg-zinc-800"
           title={`${lean >= 0 ? `favours ${match.home} (home)` : `favours ${match.away} (away)`} by ${Math.abs(lean).toFixed(3)}`}>
        <div className="absolute inset-y-0 left-1/2 w-px bg-zinc-300 dark:bg-zinc-600" />
        <motion.div className={`absolute inset-y-0 rounded-full ${lean >= 0 ? 'right-1/2 bg-sky-500' : 'left-1/2 bg-zinc-300'}`}
          initial={{ width: 0 }} animate={{ width: `${width}%` }} transition={{ delay: i * 0.12 + 0.1, duration: 0.6 }} />
      </div>
    </motion.div>
  )
}

function ReasonsStep({ explain, match }: { explain: LiveExplain | undefined; match: LiveMatch }) {
  if (!explain) return <div className="text-xs text-zinc-500">Working out the reasons…</div>
  const top = explain.top_1x2.slice(0, 7)
  const scale = Math.max(...top.map((t) => Math.abs(t.home - t.away)), 1e-6)
  const forHome = top.filter((t) => t.home - t.away > 0)
  const push = (list: LiveInput[]) => list.reduce((sum, t) => sum + Math.abs(t.home - t.away), 0)
  const [home, away] = [push(forHome), push(top.filter((t) => t.home - t.away <= 0))]
  const share = home + away > 0 ? Math.round((100 * home) / (home + away)) : 50
  return (
    <div className="space-y-2">
      <div className="flex justify-between text-[11px] font-medium">
        <span className="text-sky-600 dark:text-sky-400">← favours {match.home} <span className="font-normal text-zinc-500">(home)</span></span>
        <span className="text-zinc-700 dark:text-zinc-200"><span className="font-normal text-zinc-500">(away)</span> favours {match.away} →</span>
      </div>
      {top.map((t, i) => <Reason key={t.feature} input={t} scale={scale} i={i} match={match} />)}
      <p className="pt-1 text-[11px] leading-snug text-zinc-500">
        {forHome.length} of {top.length} reasons favour {match.home} and {top.length - forHome.length} favour {match.away}; by weight {share}% / {100 - share}%.
        {' '}These are the XGBoost model&apos;s reasons ({explain.variant === 'league' ? 'league-tuned' : 'global'}), shown against an average match, which already includes home advantage.
      </p>
    </div>
  )
}

// --------------------------------------------------------------------------- step 3: models

function ModelsStep({ match, defaultModel }: { match: LiveMatch; defaultModel: string }) {
  const rows = [...match.models].sort((a, b) => Number(b.default) - Number(a.default))
  if (!rows.length) return <div className="text-xs text-zinc-500">No live predictions for this match yet.</div>
  return (
    <div className="space-y-1.5">
      <div className="flex gap-3 text-[11px] text-zinc-500">
        <span><i className="mr-1 inline-block size-2 rounded-sm bg-sky-500" />{match.home}</span>
        <span><i className="mr-1 inline-block size-2 rounded-sm bg-zinc-400" />Draw</span>
        <span><i className="mr-1 inline-block size-2 rounded-sm bg-zinc-300" />{match.away}</span>
      </div>
      {rows.map((m, i) => (
        <div key={m.model} className={`grid grid-cols-[8.5rem_1fr] items-center gap-2 text-xs ${m.model === defaultModel ? 'font-semibold' : ''}`}>
          <span className="truncate">{modelLabel(m.model)}{m.model === defaultModel && <Star className="ml-1 inline size-3 -translate-y-px fill-current text-accent" aria-label="used by the strategies" />}</span>
          <div className={`flex h-3.5 overflow-hidden rounded ${m.model === defaultModel ? 'ring-1 ring-accent/60' : ''}`}>
            {([['p_home', 'bg-sky-500 text-zinc-950'], ['p_draw', 'bg-zinc-600 text-zinc-50'], ['p_away', 'bg-zinc-300 text-zinc-950']] as const).map(([key, color], j) => (
              <motion.div key={key} className={`${color} flex items-center justify-center overflow-hidden text-[10px] font-medium`}
                initial={{ width: 0 }} animate={{ width: `${(m[key] ?? 0) * 100}%` }} transition={{ delay: i * 0.06 + j * 0.05, duration: 0.6 }}>
                {(m[key] ?? 0) > 0.18 ? pct(m[key], 0) : ''}
              </motion.div>
            ))}
          </div>
        </div>
      ))}
      {rows[0]?.exp_home_goals != null && (
        <p className="pt-1 text-[11px] text-zinc-500" title="For information: the expected goals come from their own model, so they can differ a few points from the Over 2.5 chance, which is what bets use (model review ML 13)">
          Expected goals ({modelLabel(rows[0].model)}): {match.home} {rows[0].exp_home_goals?.toFixed(2)} – {rows[0].exp_away_goals?.toFixed(2)} {match.away}
          {' · '}Over 2.5: {pct(rows[0].p_over25, 0)} · Both score: {pct(rows[0].p_btts, 0)}
        </p>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------- step 4: patterns in past mistakes

const PATTERN_ROWS: { key: keyof PatternProbs; market: '1x2' | 'ou25' | 'btts'; label: (m: LiveMatch) => string }[] = [
  { key: 'p_home', market: '1x2', label: (m) => `${m.home} to win` }, { key: 'p_draw', market: '1x2', label: () => 'Draw' },
  { key: 'p_away', market: '1x2', label: (m) => `${m.away} to win` }, { key: 'p_over25', market: 'ou25', label: () => 'Over 2.5 goals' },
  { key: 'p_btts', market: 'btts', label: () => 'Both teams score' },
]

function PatternsStep({ match }: { match: LiveMatch }) {
  const info = match.patterns
  if (!info) return <div className="text-xs text-zinc-500">No pattern run covers this match yet (they run after each training run and daily; see the Patterns page).</div>
  const adopted = new Set(info.adopted)
  return (
    <div className="space-y-2.5">
      <div className="space-y-1">
        {PATTERN_ROWS.map((r, i) => {
          const before = info.raw[r.key]
          const after = info.corrected[r.key]
          const used = adopted.has(r.market)
          const moved = Math.abs(after - before) >= 0.0005
          return (
            <motion.div key={r.key} initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: i * 0.07 }}
              className="grid grid-cols-[1fr_auto] items-center gap-2 text-xs">
              <span className="truncate">{r.label(match)}</span>
              <span className={`tabular ${used ? '' : 'text-zinc-500'}`}>
                {pct(before)}{moved && <> → <b className={after > before ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'}>{pct(after)}</b></>}
                <span className="ml-1.5 text-[10px] text-zinc-500">{moved ? (used ? 'applied' : 'would be (not adopted)') : 'unchanged'}</span>
              </span>
            </motion.div>
          )
        })}
      </div>
      {info.items.length > 0 ? (
        <ul className="space-y-1.5 border-t border-zinc-100 pt-2 dark:border-zinc-800">
          {info.items.slice(0, 4).map((p, i) => (
            <motion.li key={p.key} initial={{ opacity: 0, x: -6 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: 0.4 + i * 0.1 }} className="text-[11px]">
              <span className={`tabular mr-1 font-semibold ${p.effect >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'}`}>
                {p.effect >= 0 ? '+' : '−'}{Math.abs(p.effect * 100).toFixed(1)} pts
              </span>
              <span className="text-zinc-600 dark:text-zinc-300">{p.text}</span>
              {!p.applied && <span className="text-zinc-400"> (not applied)</span>}
            </motion.li>
          ))}
        </ul>
      ) : (
        <p className="border-t border-zinc-100 pt-2 text-[11px] text-zinc-500 dark:border-zinc-800">
          No confirmed pattern applies to this match. Any change above is the corrector's overall calibration, learned on earlier seasons.
        </p>
      )}
    </div>
  )
}

// --------------------------------------------------------------------------- step 5: chance vs price

function PriceRow({ s, match, i }: { s: LiveSelection; match: LiveMatch; i: number }) {
  return (
    <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: i * 0.1 }} className="text-xs">
      <div className="flex items-baseline justify-between gap-2">
        <span className="truncate">{pickLabel(s, match)}</span>
        <span className="tabular shrink-0 text-zinc-500">
          {s.p_raw != null && s.p != null && Math.abs(s.p_raw - s.p) > 0.0005 ? <>{pct(s.p_raw, 0)} → </> : null}
          <span className="font-medium text-zinc-800 dark:text-zinc-100">{pct(s.p, 0)}</span>
          {s.price && s.price_source !== 'market_avg' ? <> · Stake {s.price.toFixed(2)} ({pct(s.implied, 0)})</>
            : s.price ? <> · <span title="No Stake price: the market average from The Odds API, used for paper bets only">market {s.price.toFixed(2)} (paper only)</span></>
            : <> · no price</>}
        </span>
      </div>
      {(s.sharp != null || s.best != null) && (
        <div className="tabular flex flex-wrap justify-end gap-x-2 text-[10px] text-zinc-500">
          {s.sharp != null && <span className="text-sky-600 dark:text-sky-400" title="Pinnacle, the sharp bookmaker (The Odds API); fair = its chance with the margin taken out">sharp {s.sharp.toFixed(2)}{s.fair != null ? ` (fair ${pct(s.fair, 0)})` : ''}</span>}
          {s.best != null && <span title="Best price across the bookmakers The Odds API lists">best {s.best.toFixed(2)}</span>}
          {s.market_avg != null && s.price_source !== 'market_avg' && <span title="Market average">avg {s.market_avg.toFixed(2)}</span>}
        </div>
      )}
      <div className="relative mt-0.5 h-2.5 rounded-full bg-zinc-100 dark:bg-zinc-800">
        {s.p_raw != null && (
          <motion.div className="absolute inset-y-0 left-0 rounded-full bg-emerald-500/25"
            initial={{ width: 0 }} animate={{ width: `${s.p_raw * 100}%` }} transition={{ delay: i * 0.1, duration: 0.5 }} />
        )}
        {s.p != null && (
          <motion.div className="absolute inset-y-0 left-0 rounded-full bg-emerald-500"
            initial={{ width: `${(s.p_raw ?? s.p) * 100}%` }} animate={{ width: `${s.p * 100}%` }} transition={{ delay: i * 0.1 + 0.6, duration: 0.6 }} />
        )}
        {s.implied != null && (
          <motion.div className="absolute -inset-y-0.5 w-0.5 rounded bg-amber-500" initial={{ left: 0, opacity: 0 }}
            animate={{ left: `${s.implied * 100}%`, opacity: 1 }} transition={{ delay: i * 0.1 + 0.3, duration: 0.6 }} title={s.price_source === 'market_avg' ? 'Market average price as a chance' : "Stake's implied chance"} />
        )}
        {s.fair != null && (
          <motion.div className="absolute -inset-y-0.5 w-0.5 rounded bg-sky-500" initial={{ left: 0, opacity: 0 }}
            animate={{ left: `${s.fair * 100}%`, opacity: 1 }} transition={{ delay: i * 0.1 + 0.45, duration: 0.6 }} title="Sharp fair chance (Pinnacle, margin removed)" />
        )}
      </div>
      {s.history && s.raw_edge != null && s.history.hit != null && s.history.mean_p != null && s.history.roi != null && (
        <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ delay: i * 0.1 + 0.9 }}
          className={`mt-0.5 text-[10px] ${s.history.roi >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}`}>
          Backtest: {s.history.n.toLocaleString()} bets where the model saw {s.raw_edge >= 0 ? '+' : ''}{pct(s.raw_edge, 0)} like here
          ({pct(s.history.lo, 0)} to {pct(s.history.hi, 0)}) said {pct(s.history.mean_p, 0)}, won {pct(s.history.hit, 0)},
          returned {s.history.roi >= 0 ? '+' : ''}{pct(s.history.roi, 1)}
        </motion.div>
      )}
    </motion.div>
  )
}

function EdgeReality({ reality }: { reality: NonNullable<LiveView['edge_reality']> }) {
  const shown = reality.bands.filter((b) => b.lo >= 0 && b.roi != null && b.n > 0)
  return (
    <div className="rounded-md border border-zinc-200 p-2 text-[11px] dark:border-zinc-800">
      <div className="mb-1 font-medium">
        Reality check: what bets at each claimed edge did in the backtest ({reality.n_matches.toLocaleString()} matches, closing prices)
      </div>
      <div className="grid grid-cols-[5.5rem_1fr_3.5rem] items-center gap-x-2 gap-y-0.5">
        {shown.map((b, i) => (
          <Fragment key={b.lo}>
            <span className="tabular text-zinc-500">edge {pct(b.lo, 0)}–{b.hi >= 1 ? '+' : pct(b.hi, 0)}</span>
            <div className="relative h-2 rounded-full bg-zinc-100 dark:bg-zinc-800">
              <motion.div className={`absolute inset-y-0 rounded-full ${(b.roi ?? 0) >= 0 ? 'left-1/2 bg-emerald-500' : 'right-1/2 bg-rose-500'}`}
                initial={{ width: 0 }} animate={{ width: `${Math.min(50, Math.abs(b.roi ?? 0) * 250)}%` }}
                transition={{ delay: 0.2 + i * 0.08, duration: 0.5 }} />
              <div className="absolute inset-y-0 left-1/2 w-px bg-zinc-400" />
            </div>
            <span className={`tabular text-right ${(b.roi ?? 0) >= 0 ? 'text-emerald-600' : 'text-rose-600'}`}>
              {(b.roi ?? 0) >= 0 ? '+' : ''}{pct(b.roi, 1)}
            </span>
          </Fragment>
        ))}
      </div>
      <p className="mt-1 text-zinc-500">
        {reality.any_profitable
          ? 'At least one edge level made money in the backtest.'
          : 'No edge level made money in the backtest: a bigger "edge" mostly meant the model was wrong, not the price. Treat "value" verdicts with care.'}
      </p>
    </div>
  )
}

function PriceStep({ match, view }: { match: LiveMatch; view: LiveView }) {
  return (
    <div className="space-y-2">
      <div className="flex flex-wrap gap-3 text-[11px] text-zinc-500">
        <span><i className="mr-1 inline-block size-2 rounded-sm bg-emerald-500/30" />model's own chance</span>
        <span><i className="mr-1 inline-block size-2 rounded-sm bg-emerald-500" />after the pick correction</span>
        <span><i className="mr-1 inline-block h-2 w-0.5 bg-amber-500" />Stake's price as a chance (market average where Stake has none)</span>
        <span><i className="mr-1 inline-block h-2 w-0.5 bg-sky-500" />sharp fair chance (Pinnacle)</span>
      </div>
      {match.selections.map((s, i) => <PriceRow key={`${s.market}${s.selection}`} s={s} match={match} i={i} />)}
      {view.edge_reality && view.edge_reality.bands.length > 0 && <EdgeReality reality={view.edge_reality} />}
      <p className="text-[11px] text-zinc-500">
        {view.correction.active
          ? `The correction learned from ${view.correction.picks} settled picks that the models' picks win less often than they say, so chances are pulled down before comparing with Stake. It is applied to each selection on its own, exactly as the strategies use it, so home / draw / away no longer add up to 100%.`
          : 'The pick correction is not active yet, so the models\' own chances are used.'}
      </p>
    </div>
  )
}

// --------------------------------------------------------------------------- step 6: decision

function DecisionStep({ match, view, replay }: { match: LiveMatch; view: LiveView; replay: unknown }) {
  const priced = match.selections.filter((s) => s.edge != null).sort((a, b) => (b.edge ?? 0) - (a.edge ?? 0))
  const best = priced[0]
  if (!best) {
    return <div className="text-sm text-zinc-500">No price for this match right now: no Stake price passed the checks (closed market, old price or not yet captured) and The Odds API has no fresh market price, so nothing can be judged.</div>
  }
  const value = (best.edge ?? 0) >= view.value_edge
  return (
    <div className="space-y-3">
      <div className={`rounded-lg border px-3 py-2.5 ${value ? 'border-emerald-500/50 bg-emerald-50 dark:bg-emerald-950/30' : 'border-zinc-200 bg-zinc-50 dark:border-zinc-700 dark:bg-zinc-800/50'}`}>
        <div className="text-[11px] text-zinc-500">Best value on this match</div>
        <div className="mt-0.5 flex flex-wrap items-baseline justify-between gap-2">
          <span className="font-semibold">{pickLabel(best, match)} @ {best.price?.toFixed(2)}{best.price_source === 'market_avg' ? ' (market price, paper only)' : ''}</span>
          <span className={`text-xl font-semibold ${value ? 'text-emerald-600 dark:text-emerald-400' : (best.edge ?? 0) < 0 ? 'text-rose-500' : 'text-zinc-500'}`}>
            <CountUp value={(best.edge ?? 0) * 100} replay={replay} format={(v) => `${v >= 0 ? '+' : ''}${v.toFixed(1)}%`} />
          </span>
        </div>
        <div className="mt-1 text-xs text-zinc-500">
          value = chance {pct(best.p)} × price {best.price?.toFixed(2)} − 1.{' '}
          {value ? `Above the ${pct(view.value_edge, 0)} value bar.` : `Below the ${pct(view.value_edge, 0)} value bar: no value here.`}
        </div>
      </div>
      <div className="flex flex-wrap gap-1.5">
        {priced.slice(1, 4).map((s) => (
          <Badge key={`${s.market}${s.selection}`} tone={(s.edge ?? 0) >= view.value_edge ? 'accent' : 'neutral'}>
            {pickLabel(s, match)} {(s.edge ?? 0) >= 0 ? '+' : ''}{((s.edge ?? 0) * 100).toFixed(1)}%
          </Badge>
        ))}
      </div>
      <div className="text-xs">
        {match.decisions.length > 0 ? (
          <ul className="space-y-1">
            {match.decisions.map((d, i) => (
              <motion.li key={i} initial={{ scale: 0.9, opacity: 0 }} animate={{ scale: 1, opacity: 1 }} transition={{ delay: 0.3 + i * 0.1 }}
                className="flex items-center gap-2">
                <Wallet className="size-3.5 text-emerald-500" />
                <span><b>{d.strategy}</b> ({d.mode}) bet {pickLabel(d, match)} in the latest cycle.</span>
              </motion.li>
            ))}
          </ul>
        ) : (
          <span className="text-zinc-500">No strategy bet on this match in the latest cycle{value ? ' (its own filters, limits or open bets decide; see Autopilot).' : '.'}</span>
        )}
        {view.sure_mode && (
          <div className="mt-1.5 text-zinc-500">
            Only-very-sure mode is on (wallet ₹{view.sure_mode.wallet.toFixed(0)}): a bet needs {pct(view.sure_mode.min_chance, 0)}+ chance.
            {best.very_sure ? ' This pick qualifies.' : ' This pick does not.'}
          </div>
        )}
      </div>
    </div>
  )
}

// --------------------------------------------------------------------------- page

function SourcesStrip({ view, step }: { view: LiveView; step: number }) {
  return (
    <div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-zinc-800 bg-zinc-800 sm:grid-cols-4 lg:grid-cols-6 lg:[&>*:last-child:nth-child(6n+5)]:col-span-2">
      {view.sources.map((s, i) => (
        <motion.div key={s.key} title={`${s.source}\nFeeds: ${s.feeds}`}
          animate={step === 0 ? { backgroundColor: ['rgb(18 18 21)', 'rgb(20 40 31)', 'rgb(18 18 21)'] } : {}}
          transition={{ delay: i * 0.15, duration: 1.2 }}
          className="min-w-0 bg-zinc-900 px-3 py-2.5">
          <div className="text-[11px] font-medium leading-snug text-zinc-400 line-clamp-2">{s.label}</div>
          <div className="tabular text-base font-semibold text-zinc-50"><CountUp value={s.count} format={(v) => Math.round(v).toLocaleString('en-IN')} /></div>
          <div className="text-[10px] leading-snug text-zinc-500 line-clamp-2">{s.unit}</div>
          <div className={`mt-0.5 text-[10px] leading-snug line-clamp-2 ${s.key === 'stake' || s.feeds.startsWith('price only') ? 'text-amber-600 dark:text-amber-400' : 'text-emerald-700 dark:text-emerald-400'}`}>→ {s.feeds}</div>
        </motion.div>
      ))}
    </div>
  )
}

function Queue({ matches, index, onPick, progressKey, duration, playing }: {
  matches: LiveMatch[]; index: number; onPick: (i: number) => void; progressKey: string; duration: number; playing: boolean
}) {
  return (
    <Card className="overflow-hidden">
      <div className="border-b border-zinc-100 px-4 py-2.5 text-sm font-medium dark:border-zinc-800">Matches seen on Stake <span className="text-zinc-400">({matches.length})</span></div>
      <ul className="max-h-[38rem] overflow-y-auto">
        {matches.map((m, i) => {
          const edge = m.best?.edge
          return (
            <li key={m.id}>
              <button onClick={() => onPick(i)}
                className={`relative w-full px-4 py-2 text-left text-xs transition-colors ${i === index ? 'bg-accent-soft' : 'hover:bg-zinc-50 dark:hover:bg-zinc-800/50'}`}>
                <div className="flex items-center justify-between gap-2">
                  <span className="truncate font-medium">{m.home} – {m.away}</span>
                  {edge != null && (
                    <span className={`tabular shrink-0 ${edge >= 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-zinc-400'}`}>{edge >= 0 ? '+' : ''}{(edge * 100).toFixed(1)}%</span>
                  )}
                </div>
                <div className="flex justify-between text-[11px] text-zinc-500">
                  <span>{m.league} · {kickoff(m.kickoff)}</span>
                  {m.decisions.length > 0 && <span className="text-emerald-600 dark:text-emerald-400">bet</span>}
                </div>
                {i === index && (
                  <motion.div key={progressKey} className="absolute bottom-0 left-0 h-0.5 bg-emerald-500"
                    initial={{ width: 0 }} animate={{ width: playing ? '100%' : '0%' }} transition={{ duration: playing ? duration : 0, ease: 'linear' }} />
                )}
              </button>
            </li>
          )
        })}
      </ul>
    </Card>
  )
}

export default function LiveAnalysis() {
  const client = useQueryClient()
  const live = useQuery({ queryKey: ['live'], queryFn: api.live, refetchInterval: setting<number>('live.refresh_seconds') * 1000 })
  const stageMs = setting<number>('live.stage_seconds') * 1000
  const [index, setIndex] = useState(0)
  const [step, setStep] = useState(0)
  const [playing, setPlaying] = useState(true)
  const [cycle, setCycle] = useState(0) // bumps on every match change, to replay the animations
  const [open, setOpen] = useState<number | null>(null)
  const matches = useMemo(() => live.data?.matches ?? [], [live.data])
  const match = matches[Math.min(index, Math.max(0, matches.length - 1))]
  const explain = useQuery({
    queryKey: ['live-explain', match?.id], queryFn: () => api.liveExplain(match!.id), enabled: !!match, retry: false, staleTime: 5 * 60_000,
  })

  // Look one match ahead so the next walk-through starts with its reasons ready.
  useEffect(() => {
    const next = matches[(index + 1) % Math.max(1, matches.length)]
    if (next) void client.prefetchQuery({ queryKey: ['live-explain', next.id], queryFn: () => api.liveExplain(next.id), staleTime: 5 * 60_000 })
  }, [index, matches, client])

  const go = (i: number) => {
    if (!matches.length) return
    setIndex(((i % matches.length) + matches.length) % matches.length)
    setStep(0)
    setCycle((c) => c + 1)
  }

  useEffect(() => {
    if (!playing || !matches.length || open !== null) return
    const timer = setTimeout(() => {
      if (step < STEPS.length - 1) setStep(step + 1)
      else go(index + 1)
    }, stageMs)
    return () => clearTimeout(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [playing, step, index, matches.length, stageMs, open])

  const view = live.data
  const guide = [
    { title: 'What is this page?', body: 'A live walk-through of the analysis the system runs on every upcoming match the Stake helper has seen and linked to our database. It steps through each match: the data behind the inputs, the strongest reasons, every model\'s chances, the correction and Stake\'s price, and the decision.' },
    { title: '1. Data', body: 'How much of the XGBoost model\'s reasoning for this match comes from each kind of data (form, strength ratings, news, European games...). Computed with XGBoost\'s own feature contributions (SHAP values), not guessed.' },
    { title: '2. Reasons', body: 'The single inputs that moved this prediction most. A blue bar pushes towards a home win, a light grey bar towards an away win. The number on the right is the input\'s value.' },
    { title: '3. Models', body: 'Every model\'s home / draw / away chances. ★ is the model the strategies bet with (ML ensemble = average of XGBoost auto and neural net auto). None of them ever sees bookmaker odds.' },
    { title: '4. Patterns', body: 'Kinds of match where the betting model has been systematically wrong in past seasons and still was in the latest ones (Patterns page). Each line says how much a pattern moves this match\'s chance. A small corrector learned from them is only applied in a market where it beat the model on held-out seasons; elsewhere the change is shown but not used.' },
    { title: '5. Price', body: 'The light bar is the model\'s own chance; the solid bar is the chance after the selected-pick correction (learned from settled picks); the amber line is Stake\'s price turned into a chance (the market average from The Odds API where Stake has none: paper bets only); the blue line is the sharp bookmaker\'s (Pinnacle) fair chance, its price with the margin taken out. Value only exists where the solid bar ends right of the amber line; ending right of the blue line too means the model disagrees with the sharpest price in the market, which is where most claimed edges turn out wrong.' },
    { title: '6. Decision', body: 'Value = chance × price − 1. A pick needs at least the value bar to count; each strategy then applies its own limits (markets, odds range, stake, open bets, only-very-sure mode above ₹5,000).' },
  ]

  return (
    <>
      <PageHeader title="Live analysis" description="What the ML system predicts for the matches seen on Stake, and how it gets there."
        actions={view && (
          <div className="flex items-center gap-2 text-xs text-zinc-500">
            <span className="size-2 rounded-full bg-emerald-500" />
            updated {new Date(view.at).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', second: '2-digit' })}
          </div>
        )} />
      <Guide items={guide} />
      {!view ? (
        <Card><EmptyState icon={<Activity className="size-6" />} title={live.error ? 'Could not load' : 'Loading the live analysis…'} body={live.error ? (live.error as Error).message : 'Reading predictions, prices and model inputs.'} /></Card>
      ) : !match ? (
        <Card><EmptyState icon={<Activity className="size-6" />} title="No upcoming matches linked to Stake" body="Keep a logged-in Stake tab open with the helper running; matches it sees in our leagues appear here once linked." /></Card>
      ) : (
        <div className="space-y-4">
          <SourcesStrip view={view} step={step} />
          <Card className="px-4 py-3"><Pipeline step={step} /></Card>
          <div className="grid gap-4 xl:grid-cols-[1fr_20rem]">
            <div className="min-w-0 space-y-3">
              <AnimatePresence mode="wait">
                <motion.div key={`${match.id}-${cycle}`} initial={{ opacity: 0, y: 12 }} animate={{ opacity: 1, y: 0 }} exit={{ opacity: 0, y: -12 }} transition={{ duration: 0.3 }}
                  className="space-y-3">
                  <Card className="flex flex-wrap items-center justify-between gap-3 px-4 py-3">
                    <div className="min-w-0">
                      <div className="text-[11px] text-zinc-500">{match.league_name} · {kickoff(match.kickoff)}</div>
                      <div className="truncate text-lg font-semibold">
                        <span className="text-sky-600 dark:text-sky-400">{match.home}</span>
                        <span className="mx-2 text-zinc-400">vs</span>
                        <span className="text-zinc-200">{match.away}</span>
                      </div>
                      <div className="text-[11px] text-zinc-500">On Stake as “{match.stake_name}” · match {index + 1} of {matches.length}</div>
                    </div>
                    <div className="flex items-center gap-1">
                      <button onClick={() => go(index - 1)} aria-label="Previous match" className="rounded-md p-1.5 hover:bg-zinc-100 dark:hover:bg-zinc-800"><ChevronLeft className="size-4" /></button>
                      <button onClick={() => setPlaying(!playing)} aria-label={playing ? 'Pause' : 'Play'}
                        className="rounded-md bg-accent p-1.5 text-accent-ink hover:bg-accent-strong transition-colors">{playing ? <Pause className="size-4" /> : <Play className="size-4" />}</button>
                      <button onClick={() => go(index + 1)} aria-label="Next match" className="rounded-md p-1.5 hover:bg-zinc-100 dark:hover:bg-zinc-800"><ChevronRight className="size-4" /></button>
                      <button onClick={() => { setStep(STEPS.length - 1) }} className="ml-1 rounded-md px-2 py-1 text-xs hover:bg-zinc-100 dark:hover:bg-zinc-800">Show all</button>
                      <button onClick={() => setOpen(match.id)} className="flex items-center gap-1 rounded-md px-2 py-1 text-xs hover:bg-zinc-100 dark:hover:bg-zinc-800">
                        <Maximize2 className="size-3.5" />Full analysis
                      </button>
                    </div>
                  </Card>
                  <div className="grid gap-3 lg:grid-cols-2">
                    <StepPanel index={0} step={step} title="What the prediction is based on"><DataStep explain={explain.data} /></StepPanel>
                    <StepPanel index={1} step={step} title="Strongest reasons (home vs away)"><ReasonsStep explain={explain.data} match={match} /></StepPanel>
                    <StepPanel index={2} step={step} title="Every model's chances"><ModelsStep match={match} defaultModel={view.default_model} /></StepPanel>
                    <StepPanel index={3} step={step} title="Patterns in past mistakes"
                      aside={match.patterns?.adopted.length ? <Badge tone="accent">corrector on</Badge> : <Badge>shown only</Badge>}>
                      <PatternsStep match={match} />
                    </StepPanel>
                    <StepPanel index={4} step={step} title="Chance vs Stake's price"><PriceStep match={match} view={view} /></StepPanel>
                    <StepPanel index={5} step={step} title="Decision"
                      aside={match.best && <Badge tone={(match.best.edge ?? 0) >= view.value_edge ? 'accent' : 'neutral'}>{(match.best.edge ?? 0) >= view.value_edge ? 'value found' : 'no value'}</Badge>}>
                      <DecisionStep match={match} view={view} replay={cycle} />
                    </StepPanel>
                  </div>
                  {explain.error && <p className="text-xs text-amber-600">Reasons unavailable: {(explain.error as Error).message}</p>}
                </motion.div>
              </AnimatePresence>
            </div>
            <div className="space-y-3">
              <Queue matches={matches} index={index} onPick={go} progressKey={`${match.id}-${cycle}-${step}`}
                duration={stageMs / 1000} playing={playing && open === null} />
              <Card className="px-4 py-3 text-xs">
                <div className="mb-1.5 font-medium">Models (1X2 log loss, lower is better)</div>
                <ul className="space-y-0.5">
                  {view.models.scores.slice(0, 6).map((s) => (
                    <li key={s.model} className="flex justify-between"><span className={s.model === view.default_model ? 'font-semibold' : ''}>{modelLabel(s.model)}</span><span className="tabular text-zinc-500">{s.logloss.toFixed(4)}</span></li>
                  ))}
                  {view.models.market_logloss != null && (
                    <li className="flex justify-between text-amber-600 dark:text-amber-400"><span>Bookmakers (comparison)</span><span className="tabular">{view.models.market_logloss.toFixed(4)}</span></li>
                  )}
                </ul>
                <div className="mt-2 flex flex-wrap gap-1">
                  {view.models.groups.map((g) => <Badge key={g.name} tone={g.on ? 'accent' : 'neutral'}>{g.label}: {g.on ? 'used' : 'off'}</Badge>)}
                </div>
              </Card>
            </div>
          </div>
        </div>
      )}
      {open !== null && <MatchAnalysisDialog matchId={open} onClose={() => setOpen(null)} />}
    </>
  )
}
