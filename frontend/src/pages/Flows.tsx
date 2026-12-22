import { useQuery } from '@tanstack/react-query'
import { AlertTriangle, ArrowRight, Check, Clock, Flag, Info, Link2, X } from 'lucide-react'
import { AnimatePresence, animate, motion, useInView, useReducedMotion } from 'motion/react'
import { useEffect, useRef, useState, type ReactNode } from 'react'
import { useSearchParams } from 'react-router-dom'
import { Guide } from '../components/Guide'
import { LegResult } from '../components/LegResult'
import { Badge, Card, EmptyState, PageHeader } from '../components/ui'
import { api, type Flow, type FlowCheck, type FlowMoney, type FlowSlip, type FlowState, type FlowStrategy } from '../lib/api'
import { refresh } from '../lib/settings'

// --------------------------------------------------------------------------- formatting

const rupees = (v: number) => `₹${v.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
/** A sum's figures without the ₹ sign (the roll sums sit between ₹ figures and must stay on one line). */
const plain = (v: number) => v.toLocaleString('en-IN', { minimumFractionDigits: 2, maximumFractionDigits: 2 })
/** Statement signs with paise always shown: "+₹2.60", "−₹8.05" (true minus), green or red. */
function Signed({ value }: { value: number }) {
  const text = `${value < 0 ? '−' : value > 0 ? '+' : ''}${rupees(Math.abs(value))}`
  return <span className={`tabular ${value < 0 ? 'text-rose-400' : value > 0 ? 'text-emerald-400' : ''}`}>{text}</span>
}
const odds = (v: number) => v.toLocaleString('en-IN', { maximumFractionDigits: 3 })
const day = (iso: string | null) => (iso ? new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short' }) : '—')
const when = (iso: string | null) =>
  iso ? new Date(iso).toLocaleString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' }) : '—'
const ordinal = (n: number) => `${n}${['th', 'st', 'nd', 'rd'][(n % 100 > 10 && n % 100 < 14) || n % 10 > 3 ? 0 : n % 10]}`

const EASE = [0.16, 1, 0.3, 1] as const
const STEP_DELAY = 0.16 // seconds between one slip of a chain and the next as the chain draws
const MAX_DELAY = 1.2 // the last slips of a long chain don't wait longer than this
const SHORT_FLOW = 1 // finished flows of this many slips or fewer take half a row

/** A rupee figure that counts from `from` to its value once `run` turns true (instantly with reduced motion). */
function CountRupees({ value, from, run, delay = 0 }: { value: number; from: number; run: boolean; delay?: number }) {
  const reduce = useReducedMotion()
  const [shown, setShown] = useState(reduce ? value : from)
  useEffect(() => {
    if (reduce || !run) {
      setShown(reduce ? value : from)
      return
    }
    const controls = animate(from, value, { duration: 0.9, delay, ease: EASE, onUpdate: setShown })
    return () => controls.stop()
  }, [value, from, run, delay, reduce])
  return <span className="tabular">{rupees(shown)}</span>
}

// --------------------------------------------------------------------------- checks

const CHECK_ICON = {
  ok: <Check className="size-3.5 text-emerald-400" aria-hidden />,
  wait: <Clock className="size-3.5 text-amber-400" aria-hidden />,
  note: <Info className="size-3.5 text-amber-400" aria-hidden />,
  bad: <AlertTriangle className="size-3.5 text-rose-400" aria-hidden />,
}
const CHECK_NAME: Record<FlowCheck['name'], string> = {
  stake: 'Stake amount', odds: 'Odds', payout: 'Payout', result: 'Result', roll: 'Roll to the next slip',
}
const STATUS_WORD = { ok: 'matches Stake', wait: 'waiting for Stake', note: 'note', bad: 'does not add up' }

function worst(checks: FlowCheck[]): FlowCheck['status'] {
  return (['bad', 'note', 'wait'] as const).find((s) => checks.some((c) => c.status === s)) ?? 'ok'
}

function CheckLine({ check }: { check: FlowCheck }) {
  return (
    <li className="flex items-start gap-2 text-[13px]">
      <span className="mt-0.5 shrink-0">{CHECK_ICON[check.status]}</span>
      <span className="min-w-0">
        <span className="font-medium text-zinc-200">{CHECK_NAME[check.name]}</span>
        <span className="text-zinc-500"> · {STATUS_WORD[check.status]}</span>
        <span className="block text-zinc-400">{check.detail}</span>
      </span>
    </li>
  )
}

// --------------------------------------------------------------------------- the chain

const NODE = 'w-42 shrink-0 snap-start rounded-lg border px-3.5 py-3 text-left'

function resultBadge(slip: FlowSlip, flow: Flow) {
  if (slip.status === 'open') return <Badge tone="warn">in play</Badge>
  if (slip.status === 'won') return <Badge tone="accent">{slip.stake_result === 'cashout' ? 'cashed out' : 'won'}</Badge>
  if (slip.status === 'lost') return <Badge tone="bad">lost</Badge>
  return <Badge>{flow.phase === 'refunded' ? 'refunded' : slip.status}</Badge>
}

function SlipNode({ slip, flow, selected, onSelect, run, index }: {
  slip: FlowSlip; flow: Flow; selected: boolean; onSelect: () => void; run: boolean; index: number
}) {
  const reduce = useReducedMotion()
  const checks = [...slip.checks, ...(slip.roll ? [slip.roll.check] : [])]
  const status = worst(checks)
  const shownOdds = slip.stake_odds ?? slip.price
  return (
    <motion.button
      type="button" onClick={onSelect} aria-pressed={selected} data-slip
      aria-label={`Slip ${slip.step}: ${rupees(slip.stake)} at ${odds(shownOdds)}, ${slip.status}`}
      initial={reduce ? false : { opacity: 0, x: -8 }}
      animate={run || reduce ? { opacity: 1, x: 0 } : undefined}
      transition={{ duration: 0.35, delay: Math.min(index * STEP_DELAY, MAX_DELAY), ease: EASE }}
      className={`${NODE} transition-colors duration-150 ${selected
        ? 'border-accent/50 bg-accent-soft'
        : 'border-zinc-800 bg-zinc-900 hover:border-zinc-700 hover:bg-zinc-800/40'}`}>
      <div className="flex items-center justify-between text-xs text-zinc-500">
        <span>Slip {slip.step}</span>
        <span className="tabular">{day(slip.created_at)}</span>
      </div>
      <div className="tabular mt-1.5 text-lg font-semibold leading-tight tracking-[-0.01em] text-zinc-50">{rupees(slip.stake)}</div>
      <div className="mt-0.5 text-xs text-zinc-400">
        at <span className="tabular text-zinc-300">{odds(shownOdds)}</span> · {slip.legs.length} {slip.legs.length === 1 ? 'leg' : 'legs'}
      </div>
      <div className="mt-2.5 flex flex-wrap items-center gap-x-2 gap-y-1">
        {resultBadge(slip, flow)}
        <span className="whitespace-nowrap text-xs text-zinc-400">
          {slip.status === 'open'
            ? <>pays <span className="tabular text-zinc-200">{rupees(slip.stake * shownOdds)}</span></>
            : slip.status !== 'lost' && slip.returned != null && <>paid <span className="tabular text-zinc-200">{rupees(slip.returned)}</span></>}
        </span>
      </div>
      <div className="mt-2.5 flex items-center gap-1.5 border-t border-zinc-800 pt-2 text-xs text-zinc-500">
        {CHECK_ICON[status]}
        <span>{status === 'ok' ? (flow.money === 'paper' ? 'Sums add up' : 'Matches Stake') : status === 'wait' ? 'Waiting for Stake' : status === 'note' ? 'Matches, with a note' : 'Check this slip'}</span>
      </div>
    </motion.button>
  )
}

/** The money moving from one slip to the next: what rolls on above the line, what is kept below it. */
function Link({ top, bottom, formula, check, from, run, index, dashed = false }: {
  top: { label: string; value: number }; bottom?: { label: string; value: number } | null; formula?: string
  check?: FlowCheck | null; from: number; run: boolean; index: number; dashed?: boolean
}) {
  const reduce = useReducedMotion()
  const delay = Math.min(index * STEP_DELAY + 0.08, MAX_DELAY)
  return (
    <div className="flex w-[8.5rem] shrink-0 flex-col justify-center px-1" title={check?.detail ?? formula}>
      <div className="text-center text-xs text-zinc-400">
        {top.label} <span className="font-medium text-zinc-100"><CountRupees value={top.value} from={from} run={run} delay={delay} /></span>
      </div>
      <div className="relative my-2 flex items-center">
        <motion.div
          className={`h-px flex-1 ${dashed ? 'border-t border-dashed border-zinc-600 bg-transparent' : 'bg-zinc-600'}`}
          initial={reduce ? false : { clipPath: 'inset(0 100% 0 0)' }}
          animate={run || reduce ? { clipPath: 'inset(0 0% 0 0)' } : undefined}
          transition={{ duration: 0.45, delay, ease: EASE }} />
        <motion.span
          initial={reduce ? false : { opacity: 0 }} animate={run || reduce ? { opacity: 1 } : undefined}
          transition={{ duration: 0.2, delay: delay + 0.35 }}>
          <ArrowRight className="-ml-1 size-3.5 text-zinc-500" aria-hidden />
        </motion.span>
      </div>
      {bottom && (
        <div className="text-center text-xs text-zinc-500">
          {bottom.label} <span className="tabular text-zinc-300">{rupees(bottom.value)}</span>
        </div>
      )}
      {formula && (
        <div className="mt-1 whitespace-nowrap text-center text-[11px] leading-snug tracking-[-0.01em] text-zinc-500">
          {check && <span className="mr-1 inline-block align-[-2px] [&_svg]:size-3">{CHECK_ICON[check.status]}</span>}
          <span className="tabular whitespace-nowrap">{formula}</span>
        </div>
      )}
    </div>
  )
}

/** Where the chain goes next: the next slip that waits, or what the open slip would bring. */
function Ghost({ title, value, lines }: { title: string; value: string; lines: ReactNode[] }) {
  return (
    <div className={`${NODE} border-dashed border-zinc-700 bg-transparent`}>
      <div className="text-xs text-zinc-500">{title}</div>
      <div className="tabular mt-1.5 text-lg font-semibold leading-tight text-zinc-300">{value}</div>
      {lines.map((l, i) => <div key={i} className="mt-0.5 text-xs text-zinc-500">{l}</div>)}
    </div>
  )
}

/** How a finished flow ended. */
function EndCap({ flow, run, index }: { flow: Flow; run: boolean; index: number }) {
  const reduce = useReducedMotion()
  const lost = flow.state === 'lost'
  const word = { lost: 'Lost', banked: 'Cashed in after its last slip', cashed_out: 'Cashed out on Stake', refunded: 'Refunded by Stake' }[
    flow.phase as 'lost' | 'banked' | 'cashed_out' | 'refunded'] ?? 'Ended'
  return (
    <div className="flex shrink-0 items-center">
      <motion.div className="h-px w-10 bg-zinc-600"
                  initial={reduce ? false : { clipPath: 'inset(0 100% 0 0)' }}
                  animate={run || reduce ? { clipPath: 'inset(0 0% 0 0)' } : undefined}
                  transition={{ duration: 0.3, delay: Math.min(index * STEP_DELAY + 0.08, MAX_DELAY), ease: EASE }} />
    <div className="flex w-36 flex-col justify-center gap-1.5 pl-2">
      <div className="flex items-center gap-1.5 text-[13px] font-medium text-zinc-200">
        {lost ? <X className="size-4 text-rose-400" aria-hidden /> : <Flag className="size-4 text-emerald-400" aria-hidden />}
        {word}
      </div>
      <div className="text-xs text-zinc-500">{day(flow.ended_at)}</div>
    </div>
    </div>
  )
}

function rollFormula(slip: FlowSlip) {
  const r = slip.roll
  if (!r) return undefined
  const pct = r.reinvest_pct != null ? `${r.reinvest_pct}%` : 'part'
  return `${plain(slip.stake)} + ${pct} of ${plain(r.profit)}`
}

function Chain({ flow, selected, onSelect }: { flow: Flow; selected: number | null; onSelect: (id: number) => void }) {
  const ref = useRef<HTMLDivElement>(null)
  const run = useInView(ref, { once: true, amount: 0.4 })
  const reduce = useReducedMotion()
  const [scrolled, setScrolled] = useState(false)
  useEffect(() => {  // a chain wider than its card follows the money to its latest slip once it has drawn
    const el = ref.current
    if (!run || !el || el.scrollWidth <= el.clientWidth) return
    const wait = reduce ? 0 : Math.min(flow.slips.length * STEP_DELAY, MAX_DELAY) * 1000 + 450
    const timer = window.setTimeout(() => {
      // the left edge of the last slip box (not the ghost), so that slip and what follows it are whole
      const boxes = el.querySelectorAll<HTMLElement>('[data-slip]')
      const lastBox = boxes[boxes.length - 1]
      const left = lastBox ? Math.min(lastBox.offsetLeft - 20, el.scrollWidth - el.clientWidth) : el.scrollWidth
      el.scrollTo({ left, behavior: reduce ? 'auto' : 'smooth' })
    }, wait)
    return () => window.clearTimeout(timer)
  }, [run, reduce, flow.slips.length])
  const items: ReactNode[] = []
  flow.slips.forEach((slip, i) => {
    items.push(<SlipNode key={`s${slip.id}`} slip={slip} flow={flow} index={i} run={run}
                         selected={selected === slip.id} onSelect={() => onSelect(slip.id)} />)
    const next = flow.slips[i + 1]
    if (next && slip.roll) {
      items.push(<Link key={`l${slip.id}`} index={i} run={run} from={slip.stake}
                       top={{ label: 'rolls on', value: slip.roll.rolled }}
                       bottom={{ label: 'kept', value: slip.roll.kept }}
                       formula={rollFormula(slip)} check={slip.roll.check} />)
    }
  })
  const last = flow.slips[flow.slips.length - 1]
  const i = flow.slips.length - 1
  if (flow.phase === 'open' && flow.if_wins != null) {
    items.push(<Link key="ifwins" index={i} run={run} from={last.stake} dashed
                     top={{ label: 'if it wins', value: flow.if_wins }} />)
    items.push(flow.final_slip
      ? <Ghost key="ghost" title="Last slip of the flow" value={rupees(flow.if_wins)} lines={['all cashed in if it wins']} />
      : <Ghost key="ghost" title={`Slip ${flow.steps + 1}, if it wins`} value={rupees(flow.if_wins_rolls ?? 0)}
               lines={[<>rolls on, <span className="tabular">{rupees(flow.if_wins_keeps ?? 0)}</span> kept</>]} />)
  } else if (flow.phase === 'waiting_slip' || flow.phase === 'waiting_payout') {
    if (flow.phase === 'waiting_slip' && flow.will_roll != null) {
      items.push(<Link key="ready" index={i} run={run} from={last.stake} dashed
                       top={{ label: 'will roll', value: flow.will_roll }}
                       bottom={flow.will_keep != null ? { label: 'kept', value: flow.will_keep } : null}
                       formula={`${plain(last.stake)} + ${flow.reinvest_pct}% of ${plain((flow.ready ?? 0) - last.stake)}`} />)
      const pos = flow.waiting?.position
      items.push(<Ghost key="ghost" title={`Slip ${flow.steps + 1}`} value={rupees(flow.will_roll)}
                        lines={[pos ? `${ordinal(pos)} in line to roll on` : 'waiting for a slip']} />)
    } else {
      items.push(<Link key="ready" index={i} run={run} from={last.stake} dashed
                       top={{ label: 'won', value: flow.ready ?? 0 }} />)
      items.push(<Ghost key="ghost" title={`Slip ${flow.steps + 1}`} value="—"
                        lines={["rolls on once Stake reports its payout"]} />)
    }
  } else {
    items.push(<EndCap key="end" flow={flow} run={run} index={flow.slips.length - 1} />)
  }
  return (
    <div ref={ref} onScroll={(e) => setScrolled(e.currentTarget.scrollLeft > 4)}
         className="snap-x snap-proximity scroll-px-5 overflow-x-auto px-5 pb-5 pt-4"
         style={scrolled ? { maskImage: 'linear-gradient(to right, transparent, black 40px)' } : undefined}>
      <div className="flex w-max items-stretch">{items}</div>
    </div>
  )
}

// --------------------------------------------------------------------------- one flow

const STATE_BADGE: Record<Flow['phase'], { tone: 'neutral' | 'accent' | 'warn' | 'bad'; text: string }> = {
  open: { tone: 'warn', text: 'in play' },
  waiting_slip: { tone: 'warn', text: 'waiting for its next slip' },
  waiting_payout: { tone: 'warn', text: "waiting for Stake's payout" },
  lost: { tone: 'bad', text: 'lost' },
  banked: { tone: 'accent', text: 'cashed in' },
  cashed_out: { tone: 'accent', text: 'cashed out' },
  refunded: { tone: 'neutral', text: 'refunded' },
}

/** The running sum of the flow, in words a statement would use. */
function Sum({ flow }: { flow: Flow }) {
  const parts: ReactNode[] = [<>Started with <b className="tabular font-medium text-zinc-200">{rupees(flow.start_stake)}</b></>]
  if (flow.kept > 0) parts.push(<>kept <b className="tabular font-medium text-zinc-200">{rupees(flow.kept)}</b> along the way</>)
  if (flow.phase === 'open') {
    parts.push(<><b className="tabular font-medium text-zinc-200">{rupees(flow.at_stake)}</b> in play, paying <b className="tabular font-medium text-zinc-200">{rupees(flow.if_wins ?? 0)}</b> if it wins</>)
  }
  if (flow.phase === 'waiting_slip' || flow.phase === 'waiting_payout') {
    parts.push(<><b className="tabular font-medium text-zinc-200">{rupees(flow.ready ?? 0)}</b> won and waiting</>)
  }
  parts.push(<>{flow.money === 'paper' ? 'Paid back (pretend)' : 'Stake paid back'} <b className="tabular font-medium text-zinc-200">{rupees(flow.paid)}</b> on <b className="tabular font-medium text-zinc-200">{rupees(flow.staked)}</b> staked</>)
  return (
    <p className="border-t border-zinc-800 px-5 py-3 text-[13px] text-zinc-400">
      {parts.map((p, i) => <span key={i}>{i > 0 && ' · '}{p}</span>)}
    </p>
  )
}

/** Why won slips haven't rolled on yet, said once at the head of the waiting flows: the strategy rolls one win at a
 * time, oldest result first (paper wins from its Paper days included), and what its latest cycle said. */
function WaitingNote({ flows }: { flows: Flow[] }) {
  const byStrategy = new Map<string, Flow[]>()
  for (const f of flows) if (f.waiting && f.strategy) byStrategy.set(f.strategy, [...(byStrategy.get(f.strategy) ?? []), f])
  if (!byStrategy.size) return null
  return (
    <div className="flex items-start gap-2.5 rounded-lg border border-amber-400/25 bg-amber-400/[0.06] px-4 py-3 text-[13px] text-zinc-300">
      <Clock className="mt-0.5 size-4 shrink-0 text-amber-400" aria-hidden />
      <div className="min-w-0 space-y-2">
        {[...byStrategy].map(([name, waiting]) => {
          const longest = waiting.reduce((a, b) => ((b.waiting?.ahead.length ?? 0) > (a.waiting?.ahead.length ?? 0) ? b : a))
          const head = longest.waiting?.ahead[0]
          const reason = waiting.find((f) => f.waiting?.reason)?.waiting?.reason?.replace(/^No bet:\s*/, '').replace(/rolls on slip #\d+'s winnings in that slip's own mode[^;]*;\s*/, '')
          const won = waiting.reduce((sum, f) => sum + (f.ready ?? 0), 0)
          const real = waiting[0].money === 'real'
          return (
            <div key={name}>
              <p>
                <span className="font-medium text-zinc-100">{name}: {waiting.length} {real ? 'real' : 'paper'} {waiting.length === 1 ? 'win' : 'wins'} ({rupees(won)}) waiting to roll on.</span>{' '}
                It rolls one win at a time, oldest result first, paper and real in the same line
                {head && real && !head.real && <>; first in line is slip #{head.id}, a paper win from its Paper days, so the real ones wait behind it</>}
                {head && !real && head.real && <>; first in line is slip #{head.id}, a real win</>}
                {head && head.real === real && <>; first in line is slip #{head.id}</>}.
              </p>
              {reason && <p className="mt-0.5 text-zinc-400">Its latest cycle built no slip: {reason}</p>}
            </div>
          )
        })}
      </div>
    </div>
  )
}

function SlipDetail({ slip, money }: { slip: FlowSlip; money: FlowMoney }) {
  const checks = [...slip.checks, ...(slip.roll ? [slip.roll.check] : [])]
  return (
    <motion.div
      initial={{ opacity: 0, height: 0 }} animate={{ opacity: 1, height: 'auto' }} exit={{ opacity: 0, height: 0 }}
      transition={{ duration: 0.2, ease: EASE }} className="overflow-hidden border-t border-zinc-800">
      <div className="grid gap-6 px-5 py-4 lg:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
        <div className="min-w-0">
          <div className="mb-2 flex items-baseline justify-between gap-3">
            <h3 className="text-sm font-semibold text-zinc-100">Slip {slip.step}: its legs</h3>
            <span className="text-xs text-zinc-500">placed {when(slip.created_at)}</span>
          </div>
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-zinc-800 text-left text-xs font-medium text-zinc-500">
                <th className="py-2 pr-3 font-medium">Match and pick</th>
                <th className="py-2 pr-3 text-right font-medium">Odds</th>
                <th className="py-2 pr-3 text-right font-medium">Score</th>
                <th className="py-2 font-medium">Result</th>
              </tr>
            </thead>
            <tbody>
              {slip.legs.map((leg, i) => (
                <tr key={i} className="border-b border-zinc-800/70 last:border-0">
                  <td className="py-2 pr-3 text-zinc-200">
                    {leg.label}
                    <div className="text-xs text-zinc-500">{when(leg.kickoff_at)}</div>
                  </td>
                  <td className="py-2 pr-3 text-right text-zinc-300">{leg.price != null ? odds(leg.price) : '—'}</td>
                  <td className="py-2 pr-3 text-right text-zinc-300">{leg.score ?? '—'}</td>
                  <td className="py-2"><LegResult status={leg.status} our={leg.our_result} stake={leg.stake_result} mismatch={leg.mismatch} /></td>
                </tr>
              ))}
              {!slip.legs.length && <tr><td colSpan={4} className="py-3 text-zinc-500">No legs recorded for this slip.</td></tr>}
            </tbody>
          </table>
        </div>
        <div className="min-w-0">
          <h3 className="mb-2 text-sm font-semibold text-zinc-100">{money === 'paper' ? 'Checks (paper: no Stake record)' : 'Checked against Stake'}</h3>
          <ul className="space-y-2.5">{checks.map((c) => <CheckLine key={c.name} check={c} />)}</ul>
          {slip.stake_bet_id && <div className="mt-3 text-xs text-zinc-500">Stake bet <span className="font-mono">{slip.stake_bet_id}</span></div>}
        </div>
      </div>
    </motion.div>
  )
}

function FlowCard({ flow, className = '' }: { flow: Flow; className?: string }) {
  const [selected, setSelected] = useState<number | null>(null)
  const slip = flow.slips.find((s) => s.id === selected) ?? null
  const badge = STATE_BADGE[flow.phase]
  return (
    <section id={`flow-${flow.id}`} aria-label={`Flow ${flow.id}`} className={`scroll-mt-6 ${className}`}>
    <Card>
      <div className="flex min-h-12 flex-wrap items-center justify-between gap-x-6 gap-y-2 border-b border-zinc-800 px-5 py-3">
        <div className="flex min-w-0 flex-wrap items-center gap-x-3 gap-y-1">
          <h3 className="text-sm font-semibold text-zinc-100">Flow #{flow.id}</h3>
          <span className="text-[13px] text-zinc-400">{flow.strategy}</span>
          <span className="text-xs text-zinc-500">
            started {day(flow.started_at)} · {flow.steps} of {flow.max_slips} {flow.max_slips === 1 ? 'slip' : 'slips'} · reinvests {flow.reinvest_pct}%
          </span>
          <Badge tone={badge.tone}>{badge.text}</Badge>
          {flow.checks.bad > 0 && <Badge tone="bad">{flow.checks.bad} {flow.checks.bad === 1 ? 'figure does' : 'figures do'} not add up</Badge>}
        </div>
        <div className="ml-auto text-right">
          <div className="text-xs text-zinc-500">{flow.state === 'ongoing' ? (flow.money === 'paper' ? 'Pretend result so far' : 'Wallet so far') : 'Flow result'}</div>
          <div className="text-[15px] font-semibold"><Signed value={flow.wallet_change} /></div>
        </div>
      </div>
      <Chain flow={flow} selected={selected} onSelect={(id) => setSelected(selected === id ? null : id)} />
      <AnimatePresence initial={false}>{slip && <SlipDetail key={slip.id} slip={slip} money={flow.money} />}</AnimatePresence>
      {(flow.state === 'ongoing' || flow.steps > 1) && <Sum flow={flow} />}
    </Card>
    </section>
  )
}

// --------------------------------------------------------------------------- the page

function Cell({ label, value, hint }: { label: string; value: ReactNode; hint?: ReactNode }) {
  return (
    <div className="min-w-0 bg-zinc-900 px-5 py-4">
      <div className="text-[13px] text-zinc-400">{label}</div>
      <div className="tabular mt-1 text-[22px] font-semibold leading-tight tracking-[-0.02em] text-zinc-50">{value}</div>
      {hint && <div className="mt-1 text-xs leading-snug text-zinc-500">{hint}</div>}
    </div>
  )
}

const cents = (v: number) => Math.round(v * 100) / 100

/** The headline figures of a set of flows (all of them, or one strategy's). */
function summarize(flows: Flow[]) {
  const sum = (pick: (f: Flow) => number) => cents(flows.reduce((total, f) => total + pick(f), 0))
  const checks = { ok: 0, wait: 0, note: 0, bad: 0 }
  for (const f of flows) for (const k of Object.keys(checks) as (keyof typeof checks)[]) checks[k] += f.checks[k]
  return {
    flows: flows.length, wallet_change: sum((f) => f.wallet_change), paid: sum((f) => f.paid), staked: sum((f) => f.staked),
    in_play: sum((f) => f.at_stake), if_all_win: sum((f) => f.if_wins ?? 0), ready: sum((f) => f.ready ?? 0),
    waiting: flows.filter((f) => f.phase === 'waiting_slip' || f.phase === 'waiting_payout').length,
    ongoing: flows.filter((f) => f.state === 'ongoing').length, lost: flows.filter((f) => f.state === 'lost').length,
    cashed: flows.filter((f) => f.state === 'cashed').length, checks,
  }
}

function Summary({ flows, money }: { flows: Flow[]; money: FlowMoney }) {
  const s = summarize(flows)
  const checked = s.checks.ok + s.checks.note + s.checks.bad + s.checks.wait
  const paper = money === 'paper'
  return (
    <div className="grid grid-cols-2 gap-px overflow-hidden rounded-lg border border-zinc-800 bg-zinc-800 lg:grid-cols-4">
      <Cell label={paper ? 'Pretend result of these flows' : 'Wallet change from these flows'} value={<Signed value={s.wallet_change} />}
            hint={`${paper ? 'paid back' : 'Stake paid back'} ${rupees(s.paid)} on ${rupees(s.staked)} staked`} />
      <Cell label="In play" value={rupees(s.in_play)}
            hint={s.in_play > 0 ? `pays ${rupees(s.if_all_win)} if it all wins` : 'no slip waiting on a result'} />
      <Cell label="Won, waiting to roll on" value={rupees(s.ready)}
            hint={s.waiting ? `${s.waiting} ${s.waiting === 1 ? 'flow waits' : 'flows wait'} for their next slip` : 'nothing waiting'} />
      <Cell label={paper ? 'Sums checked' : 'Checked against Stake'} value={<>{s.checks.ok + s.checks.note}<span className="text-zinc-500"> / {checked}</span></>}
            hint={<span className="inline-flex flex-wrap items-center gap-x-2">
              <span>{s.checks.note} {s.checks.note === 1 ? 'note' : 'notes'}</span>
              <span className={s.checks.bad ? 'text-rose-400' : ''}>{s.checks.bad} {s.checks.bad === 1 ? 'problem' : 'problems'}</span>
              {s.checks.wait > 0 && <span className="text-amber-300">{s.checks.wait} waiting</span>}
            </span>} />
    </div>
  )
}

// --------------------------------------------------------------------------- the switches

const MONEY_ON: Record<FlowMoney, string> = {
  real: 'bg-amber-400 text-zinc-950', // amber with ground-coloured text: the app's sign for real money
  paper: 'bg-zinc-700/80 text-zinc-50',
}

/** Real money and paper never mix: real money selected is amber (the app's sign for real money), paper is grey. */
function MoneySwitch({ money, setMoney, counts }: { money: FlowMoney; setMoney: (m: FlowMoney) => void; counts: Record<FlowMoney, number | undefined> }) {
  const options: { key: FlowMoney; label: string; hint: string }[] = [
    { key: 'real', label: 'Real money', hint: 'on Stake' }, { key: 'paper', label: 'Paper', hint: 'pretend money' },
  ]
  return (
    <div role="radiogroup" aria-label="Real money or paper" className="inline-flex rounded-md border border-zinc-800 p-0.5">
      {options.map((o) => {
        const on = money === o.key
        return (
          <button key={o.key} role="radio" aria-checked={on} onClick={() => setMoney(o.key)}
                  className={`rounded-[5px] px-3 py-1.5 text-[13px] font-medium transition-colors duration-150 ${on ? MONEY_ON[o.key] : 'text-zinc-400 hover:text-zinc-200'}`}>
            {o.label} <span className={on ? 'opacity-70' : 'text-zinc-500'}>· {o.hint}</span>
            {counts[o.key] != null && <span className={`tabular ml-1.5 ${on ? 'opacity-70' : 'text-zinc-500'}`}>{counts[o.key]}</span>}
          </button>
        )
      })}
    </div>
  )
}

type StrategyOption = { id: number; name: string; count: number; info?: FlowStrategy }

function StrategyFilter({ options, selected, setSelected, total }: {
  options: StrategyOption[]; selected: number | null; setSelected: (id: number | null) => void; total: number
}) {
  const chip = (on: boolean) => `rounded-md border px-2.5 py-1 text-[13px] transition-colors duration-150 ${on
    ? 'border-accent/50 bg-accent-soft text-zinc-50' : 'border-zinc-800 text-zinc-400 hover:border-zinc-700 hover:text-zinc-200'}`
  return (
    <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Strategy">
      <button className={chip(selected == null)} aria-pressed={selected == null} onClick={() => setSelected(null)}>
        All strategies <span className="tabular text-zinc-500">{total}</span>
      </button>
      {options.map((o) => (
        <button key={o.id} className={chip(selected === o.id)} aria-pressed={selected === o.id} onClick={() => setSelected(o.id)}>
          {o.name}{o.info?.archived && <span className="text-zinc-500"> (archived)</span>} <span className="tabular text-zinc-500">{o.count}</span>
        </button>
      ))}
    </div>
  )
}

const TABS: { key: FlowState; label: string }[] = [
  { key: 'ongoing', label: 'Ongoing' }, { key: 'lost', label: 'Lost' }, { key: 'cashed', label: 'Cashed in' },
]

function Tabs({ tab, setTab, counts }: { tab: FlowState; setTab: (t: FlowState) => void; counts: Record<FlowState, number> }) {
  const keys = TABS.map((t) => t.key)
  const onKeyDown = (e: React.KeyboardEvent) => {
    const i = keys.indexOf(tab)
    const next = { ArrowRight: keys[(i + 1) % keys.length], ArrowLeft: keys[(i - 1 + keys.length) % keys.length],
                   Home: keys[0], End: keys[keys.length - 1] }[e.key]
    if (!next) return
    e.preventDefault()
    setTab(next)
    document.getElementById(`flows-tab-${next}`)?.focus()
  }
  return (
    <div role="tablist" aria-label="Which flows" onKeyDown={onKeyDown} className="inline-flex rounded-md border border-zinc-800 p-0.5">
      {TABS.map((t) => {
        const on = tab === t.key
        return (
          <button key={t.key} id={`flows-tab-${t.key}`} role="tab" aria-selected={on} aria-controls="flows-panel" tabIndex={on ? 0 : -1} onClick={() => setTab(t.key)}
                  className={`relative rounded-[5px] px-3 py-1.5 text-[13px] font-medium transition-colors duration-150 ${on ? 'text-zinc-50' : 'text-zinc-400 hover:text-zinc-200'}`}>
            {on && <motion.span layoutId="flows-tab" transition={{ duration: 0.2, ease: EASE }}
                                className="absolute inset-0 rounded-[5px] bg-accent-soft ring-1 ring-inset ring-accent/40" />}
            <span className="relative">{t.label} <span className="tabular text-zinc-500">{counts[t.key]}</span></span>
          </button>
        )
      })}
    </div>
  )
}

// --------------------------------------------------------------------------- one strategy's flows

const GROUP_SHOWN = 6 // flows a strategy shows before "Show all"

const MODE_WORD: Record<string, { text: string; tone: 'neutral' | 'warn' }> = {
  paper: { text: 'now on Paper', tone: 'neutral' }, approve: { text: 'now on Approve (real money)', tone: 'warn' },
  auto: { text: 'now on Auto (real money)', tone: 'warn' },
}

/** The flows of one strategy in one tab: in play first, then waiting wins in the order they roll on; finished flows
 * two to a row. With `header`, under the strategy's own name and totals. */
function StrategyGroup({ name, info, flows, tab, header }: {
  name: string; info?: FlowStrategy; flows: Flow[]; tab: FlowState; header: boolean
}) {
  const [all, setAll] = useState(false)
  const inPlay = flows.filter((f) => f.phase === 'open')
  const waiting = flows.filter((f) => f.phase === 'waiting_slip' || f.phase === 'waiting_payout')
    .sort((a, b) => (a.waiting?.position ?? Infinity) - (b.waiting?.position ?? Infinity))
  const ordered = tab === 'ongoing' ? [...inPlay, ...waiting] : flows
  const shown = all ? ordered : ordered.slice(0, GROUP_SHOWN)
  const s = summarize(flows)
  const mode = info?.archived ? { text: 'archived', tone: 'neutral' as const } : MODE_WORD[info?.mode ?? '']
  const money = flows[0]?.money
  return (
    <section aria-label={name} className="space-y-3">
      {header && (
        <div className="flex flex-wrap items-baseline justify-between gap-x-6 gap-y-1 border-b border-zinc-800 pb-2 pt-2">
          <div className="flex items-baseline gap-2.5">
            <h2 className="text-[15px] font-semibold text-zinc-50">{name}</h2>
            {mode && <Badge tone={mode.tone}>{mode.text}</Badge>}
          </div>
          <div className="text-[13px] text-zinc-400">
            <span className="tabular">{flows.length}</span> {flows.length === 1 ? 'flow' : 'flows'}
            {' · '}<span className="font-medium"><Signed value={s.wallet_change} /></span> {money === 'paper' ? 'pretend' : 'to the wallet'}
            {s.in_play > 0 && <> · <span className="tabular text-zinc-200">{rupees(s.in_play)}</span> in play</>}
            {s.ready > 0 && <> · <span className="tabular text-zinc-200">{rupees(s.ready)}</span> waiting to roll on</>}
          </div>
        </div>
      )}
      <div className={tab === 'ongoing' ? 'space-y-4' : 'grid items-start gap-4 xl:grid-cols-2'}>
        {shown.map((f, i) => (
          <div key={f.id} className={`${tab !== 'ongoing' && f.steps > SHORT_FLOW ? 'xl:col-span-2' : ''} space-y-4`}>
            {tab === 'ongoing' && f.phase !== 'open' && (i === 0 || shown[i - 1].phase === 'open') && <WaitingNote flows={waiting} />}
            <FlowCard flow={f} />
          </div>
        ))}
      </div>
      {ordered.length > GROUP_SHOWN && (
        <button onClick={() => setAll(!all)}
                className="rounded-md border border-zinc-800 px-3 py-1.5 text-[13px] text-zinc-300 transition-colors duration-150 hover:border-zinc-700 hover:bg-zinc-800/60 hover:text-zinc-100">
          {all ? `Show the first ${GROUP_SHOWN}` : `Show all ${ordered.length} ${name} flows`}
        </button>
      )}
    </section>
  )
}

// --------------------------------------------------------------------------- the page

const EMPTY: Record<FlowState, { title: string; body: string }> = {
  ongoing: { title: 'No flow is going right now', body: 'A flow is ongoing while its latest slip is in play, or after a win until that money goes onto its next slip.' },
  lost: { title: 'No lost flows', body: 'A flow ends here when one of its slips loses.' },
  cashed: { title: 'No flow has been cashed in yet', body: 'A flow is cashed in when it wins its last slip, you cash it out on Stake, or Stake refunds it. Its money stays in the wallet.' },
}

export default function Flows() {
  const [params, setParams] = useSearchParams()
  const money: FlowMoney = params.get('money') === 'paper' ? 'paper' : 'real'
  const tab = (['ongoing', 'lost', 'cashed'].includes(params.get('tab') ?? '') ? params.get('tab') : 'ongoing') as FlowState
  const wanted = params.get('strategy') ? Number(params.get('strategy')) : null
  const set = (key: string, value: string | null) => setParams((p) => {
    const next = new URLSearchParams(p)
    if (value == null) next.delete(key)
    else next.set(key, value)
    return next
  }, { replace: true })

  const real = useQuery({ queryKey: ['flows', 'real'], queryFn: () => api.flows('real'), refetchInterval: refresh('minute') })
  const paperQuery = useQuery({ queryKey: ['flows', 'paper'], queryFn: () => api.flows('paper'), refetchInterval: refresh('minute') })
  const query = money === 'real' ? real : paperQuery
  const view = query.data
  const paper = money === 'paper'

  const options: StrategyOption[] = []
  for (const f of view?.flows ?? []) {
    const found = options.find((o) => o.id === f.strategy_id)
    if (found) found.count += 1
    else options.push({ id: f.strategy_id, name: f.strategy ?? `Strategy ${f.strategy_id}`, count: 1, info: view?.strategies[String(f.strategy_id)] })
  }
  options.sort((a, b) => Number(!!a.info?.archived) - Number(!!b.info?.archived) || b.count - a.count)
  const strategy = options.some((o) => o.id === wanted) ? wanted : null
  const mine = (view?.flows ?? []).filter((f) => strategy == null || f.strategy_id === strategy)
  const counts = summarize(mine)
  const shown = mine.filter((f) => f.state === tab)
  const groups = options.filter((o) => strategy == null || o.id === strategy)
    .map((o) => ({ ...o, flows: shown.filter((f) => f.strategy_id === o.id) })).filter((g) => g.flows.length)
  const tabResult = cents(shown.reduce((sum, f) => sum + f.wallet_change, 0))
  const all = view ? summarize(view.flows) : null

  return (
    <div>
      <PageHeader title="Flows"
                  description={paper
                    ? 'Every paper flow, slip by slip: pretend money, no Stake bet behind it. A win’s stake and part of its profit roll onto the next slip of its flow and the rest is kept; a loss ends the flow.'
                    : 'Every real-money flow on Stake, slip by slip. A win’s stake and part of its profit roll onto the next slip of its flow and the rest is kept; a loss ends the flow. Every figure is Stake’s own.'} />
      <Guide items={[
        { title: 'Real money and paper', verdict: 'info', body: <>The switch at the top keeps them apart: <b>Real money</b> shows only slips placed on Stake (amber, as real money is everywhere in the app) and checks every figure against Stake; <b>Paper</b> shows pretend-money slips, which have no Stake record, so their own sums are checked instead. A strategy's flows stay in the money they started in: a strategy now on Auto still shows its old paper flows under Paper.</> },
        { title: 'Each strategy apart', verdict: 'info', body: <>Pick a strategy to see only its flows and its own totals. Under All strategies, each strategy gets its own heading with its number of flows, its result, what it has in play and what waits to roll on.</> },
        { title: 'What a flow is', verdict: 'info', body: <>A flow starts with one slip at the strategy's stake per slip. When a slip wins, its stake plus the strategy's reinvest % of the profit goes onto the flow's next slip; the rest is kept. A loss ends the flow. After its last slip (the strategy's slips per flow) a win is cashed in whole.</> },
        { title: 'Reading a chain', verdict: 'info', body: <>Left to right, each box is one slip: its stake, its odds (Stake's own for real money) and what it paid. The line between two slips is the money that moved: what rolled on above it, what was kept below it, and the sum that worked it out. Click a slip to see its legs and every check.</> },
        { title: paper ? 'Sums checked' : 'Checked against Stake', verdict: counts.checks.bad ? 'bad' : counts.checks.note ? 'medium' : 'good', verdictLabel: counts.checks.bad ? 'Problem' : counts.checks.note ? 'Notes' : 'All match',
          body: paper
            ? <>Each paper slip's payout is checked against its stake and odds (a win pays stake × odds, a loss nothing), and each roll against the sum it should have been. A note means a roll differs for a known reason (an early roll used a reinvest % that wasn't saved then).</>
            : <>Each slip's amount, odds, payout and result are compared with what Stake itself confirmed and paid, and each roll with the sum it should have been. A note means the figures differ for a known reason (the odds moved before the bet went in; an early roll used a reinvest % that wasn't saved then) and Stake's figure is the one used. Since 22 Dec every roll records the reinvest % it used.</> },
        { title: 'Waiting to roll on', verdict: counts.waiting ? 'medium' : 'info', body: <>A won slip's money goes onto a next slip only when the strategy can build one that passes all its rules (value on every leg, odds limits, prices). Each strategy rolls one win at a time, oldest result first, paper and real wins in the same line. Each waiting flow shows its place in that line.</> },
      ]} />

      <div className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-3">
        <MoneySwitch money={money} setMoney={(m) => setParams((p) => { const n = new URLSearchParams(p); n.set('money', m); n.delete('strategy'); return n }, { replace: true })}
                     counts={{ real: real.data?.flows.length, paper: paperQuery.data?.flows.length }} />
        {view && options.length > 1 && <StrategyFilter options={options} selected={strategy} total={view.flows.length}
                                                       setSelected={(id) => set('strategy', id == null ? null : String(id))} />}
      </div>

      {query.isLoading && (
        <div className="space-y-4" aria-busy="true">
          <div className="h-[104px] rounded-lg border border-zinc-800 bg-zinc-900" />
          <div className="h-52 rounded-lg border border-zinc-800 bg-zinc-900" />
        </div>
      )}
      {query.isError && (
        <Card><EmptyState icon={<AlertTriangle className="size-6" />} title="The flows could not be loaded"
                          body={`${(query.error as Error).message}. The page tries again every minute.`} /></Card>
      )}
      {view && all && (
        <>
          <Summary flows={mine} money={money} />
          <div className="mb-4 mt-6 flex flex-wrap items-center justify-between gap-3">
            <Tabs tab={tab} setTab={(t) => set('tab', t === 'ongoing' ? null : t)} counts={{ ongoing: counts.ongoing, lost: counts.lost, cashed: counts.cashed }} />
            <span className="text-xs text-zinc-500">
              {shown.length} {TABS.find((t) => t.key === tab)?.label.toLowerCase()} {shown.length === 1 ? 'flow' : 'flows'}: <span className="font-medium"><Signed value={tabResult} /></span> {paper ? 'pretend' : 'to the wallet'}
              {' · '}{view.flows.length} {paper ? 'paper flows' : 'real flows on Stake'} · updated {new Date(view.generated_at).toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit' })}
            </span>
          </div>
          <AnimatePresence mode="wait" initial={false}>
            <motion.div key={`${money}-${strategy}-${tab}`} id="flows-panel" role="tabpanel" aria-labelledby={`flows-tab-${tab}`} className="space-y-8"
                        initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0 }}
                        transition={{ duration: 0.15, ease: EASE }}>
              {groups.map((g) => <StrategyGroup key={g.id} name={g.name} info={g.info} flows={g.flows} tab={tab} header={strategy == null} />)}
              {!groups.length && <Card><EmptyState icon={<Link2 className="size-6" />} title={EMPTY[tab].title} body={EMPTY[tab].body} /></Card>}
            </motion.div>
          </AnimatePresence>
          {view.not_on_stake > 0 && (
            <p className="mt-4 text-xs text-zinc-500">
              {view.not_on_stake} real {view.not_on_stake === 1 ? 'slip' : 'slips'} never reached Stake (the order failed) and {view.not_on_stake === 1 ? 'is' : 'are'} not part of any flow.
            </p>
          )}
        </>
      )}
    </div>
  )
}
