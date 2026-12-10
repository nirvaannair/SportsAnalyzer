import { useQuery } from '@tanstack/react-query'
import { HelpCircle } from 'lucide-react'
import { useState } from 'react'
import { api } from '../lib/api'
import { useResettable } from '../lib/hooks'
import { Stat, Stats } from './ui'

const rupees = (v: number) => `₹${v.toLocaleString('en-IN', { maximumFractionDigits: v < 100 ? 2 : 0 })}`
const pct = (v: number, digits = 1) => `${(v * 100).toFixed(digits)}%`
/** A signed percentage the way a statement prints it: "+2.4%", "−3.1%" (true minus sign). */
const signedPct = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : ''}${(Math.abs(v) * 100).toFixed(1)}%`

/** One input of the calculator: label with a hover explanation, the number, its unit. */
function Field({ label, hint, value, onChange, suffix, step = 1, placeholder }: {
  label: string; hint: string; value: number | string; onChange: (v: string) => void
  suffix: string; step?: number; placeholder?: string
}) {
  return (
    <label className="block">
      <span className="mb-1 flex items-center gap-1 text-xs text-zinc-400" title={hint}>
        {label}<HelpCircle className="size-3 shrink-0 opacity-60" aria-label={hint} />
      </span>
      <span className="flex items-center gap-1.5">
        <input type="number" step={step} value={value} placeholder={placeholder} onChange={(e) => onChange(e.target.value)}
          className="tabular w-20 rounded-md border border-zinc-800 bg-transparent px-2 py-1 text-sm text-zinc-100 placeholder:text-zinc-400 focus:border-accent focus:outline-none" />
        <span className="text-xs text-zinc-500">{suffix}</span>
      </span>
    </label>
  )
}

/** Compounding flows on one strategy: stake per slip, odds per slip and reinvest %, then how the money grows slip by
 *  slip while every slip of one flow wins (one row per slip of a flow), the chance of getting that far, and what
 *  many simulated runs end with (each flow banked after its last slip). */
export default function GrowthCalculator({ name, startingBet, odds, reinvestPct, slipsPerFlow, onApply }: {
  name: string; startingBet: number; odds: number; reinvestPct: number; slipsPerFlow?: number | null
  onApply?: (v: { starting_bet: number; target_odds: number; reinvest_pct: number }) => void
}) {
  const [bet, setBet] = useResettable(startingBet)
  const [target, setTarget] = useResettable(odds)
  const [reinvest, setReinvest] = useResettable(reinvestPct)
  const [chance, setChance] = useState<number | null>(null) // null = the app's default for these odds
  const [wallet, setWallet] = useState<number | null>(null) // null = the Stake wallet

  const valid = bet > 0 && target > 1 && reinvest >= 0 && reinvest <= 100
  const growth = useQuery({
    queryKey: ['growth', bet, target, reinvest, chance, wallet, slipsPerFlow],
    queryFn: () => api.growth({ starting_bet: bet, odds: target, reinvest_pct: reinvest,
      chance: chance ?? undefined, wallet: wallet ?? undefined, steps: slipsPerFlow ?? undefined }),
    enabled: valid,
  })
  const g = growth.data
  const sim = g?.simulation
  const changed = bet !== startingBet || target !== odds || reinvest !== reinvestPct
  const maxStake = g ? Math.max(...g.steps.map((r) => r.stake)) : 0

  return (
    <section aria-label={`Growth calculator for ${name}`} className="mt-3 rounded-lg border border-zinc-800 p-4 text-sm">
      <div className="flex flex-wrap items-end gap-x-4 gap-y-3">
        <Field label="Stake per slip" suffix="₹" value={bet} onChange={(v) => setBet(Number(v))}
          hint="What each new flow starts with." />
        <Field label="Odds per slip" suffix="×" step={0.5} value={target} onChange={(v) => setTarget(Number(v))}
          hint="Total odds of each slip. The strategy's total odds are a maximum, so real slips can pay less than this." />
        <Field label="Reinvest of each win" suffix="%" step={5} value={reinvest} onChange={(v) => setReinvest(Number(v))}
          hint="Share of a winning slip's profit that rides on the next slip of its flow; the rest is banked." />
        <Field label="Chance each slip wins" suffix="%" step={0.5}
          value={chance === null ? '' : +(chance * 100).toFixed(1)} placeholder={g ? (g.chance * 100).toFixed(1) : ''}
          onChange={(v) => setChance(v === '' ? null : Number(v) / 100)}
          hint="Leave empty for the default: what the odds pay for, plus the strategies' minimum value." />
        <Field label="Starting money" suffix="₹" step={50}
          value={wallet ?? ''} placeholder={sim ? String(sim.wallet) : ''}
          onChange={(v) => setWallet(v === '' ? null : Number(v))}
          hint="Leave empty to start from your Stake wallet." />
        {onApply && changed && valid && (
          <button onClick={() => onApply({ starting_bet: bet, target_odds: target, reinvest_pct: reinvest })}
            className="rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-ink transition-colors hover:bg-accent-strong">
            Use these for {name}
          </button>
        )}
      </div>

      {!valid && <p className="mt-3 text-xs text-rose-400">Stake above ₹0, odds above 1 and reinvest between 0 and 100% please.</p>}
      {growth.isLoading && valid && <p className="mt-3 text-xs text-zinc-500">Working it out…</p>}
      {growth.error && <p className="mt-3 text-xs text-rose-400">{(growth.error as Error).message}</p>}

      {g && (
        <p className="mt-3 max-w-3xl text-xs leading-relaxed text-zinc-400">
          At {target}× a slip must win {pct(g.break_even_chance)} of the time to break even. The chance used here,{' '}
          <span className="tabular text-zinc-200">{pct(g.chance)}</span>,{' '}
          {g.chance > g.break_even_chance
            ? <>is <span className="text-emerald-400">{pct(g.chance * target - 1)} better</span> than that.</>
            : <>is <span className="text-rose-400">not better</span> than that, so the flows lose money on average.</>}
        </p>
      )}

      {g && (
        <div className="mt-4 grid gap-6 2xl:grid-cols-2">
          <div className="min-w-0">
            <h4 className="mb-2 text-[13px] font-medium text-zinc-300">
              If every slip of a flow wins{slipsPerFlow ? <span className="font-normal text-zinc-500"> · {g.steps.length} {g.steps.length === 1 ? 'slip' : 'slips'}, then the flow stops and keeps the last row's money</span> : null}
            </h4>
            {/* One row per slip of a flow; about eight show, the rest scroll under a fixed header. */}
            <div className="max-h-80 overflow-auto rounded-lg border border-zinc-800">
              <table className="w-full min-w-[480px] whitespace-nowrap text-sm">
                <thead className="sticky top-0 z-10 bg-zinc-900">
                  <tr className="text-left text-xs text-zinc-500">
                    <th className="px-3 py-2 font-medium">Slip</th>
                    <th className="px-3 py-2 text-right font-medium">Stake</th>
                    <th className="px-3 py-2 text-right font-medium">Returns</th>
                    <th className="px-3 py-2 text-right font-medium">Banked</th>
                    <th className="px-3 py-2 text-right font-medium">Stop here with</th>
                    <th className="px-3 py-2 text-right font-medium">Chance</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-zinc-800 border-t border-zinc-800">
                  {g.steps.map((r) => (
                    <tr key={r.step}>
                      <td className="tabular px-3 py-1.5 text-zinc-400">{r.step}</td>
                      <td className={`px-3 py-1.5 text-right ${g.max_bet != null && r.stake > g.max_bet ? 'text-amber-400' : ''}`}>{rupees(r.stake)}</td>
                      <td className="px-3 py-1.5 text-right">{rupees(r.returns)}</td>
                      <td className="px-3 py-1.5 text-right">{rupees(r.banked)}</td>
                      <td className="px-3 py-1.5 text-right font-medium text-zinc-50">{rupees(r.walk_away)}</td>
                      <td className="px-3 py-1.5 text-right text-zinc-400">{r.chance_to_win_all < 0.0001 ? '<0.01%' : pct(r.chance_to_win_all, 2)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="mt-2 text-xs leading-relaxed text-zinc-500">
              Each win returns stake × odds; {reinvest}% of the profit rides on the next slip and the rest is banked. A loss
              costs that stake and ends the flow; the next flow starts again at {rupees(bet)}. Chance = every slip up to there wins.
            </p>
            {g.max_bet != null && maxStake > g.max_bet && (
              <p className="mt-2 rounded-md bg-amber-400/10 px-3 py-2 text-xs text-amber-200 ring-1 ring-inset ring-amber-400/25">
                Your real-money limit is {rupees(g.max_bet)} a slip (STAKE_MAX_BET in .env): in Approve or Auto mode the stakes
                in amber are cut to {rupees(g.max_bet)}. Raise that limit in .env to let a flow grow with real money.
              </p>
            )}
          </div>

          {sim && (
            <div className="min-w-0">
              <h4 className="mb-2 text-[13px] font-medium text-zinc-300">
                {sim.runs.toLocaleString('en-IN')} simulated runs of {sim.bets} slips, from {rupees(sim.wallet)}
                {slipsPerFlow ? <span className="font-normal text-zinc-500"> · each flow banked after {slipsPerFlow} {slipsPerFlow === 1 ? 'win' : 'wins'}</span> : null}
              </h4>
              <Stats className="grid-cols-2 xl:grid-cols-4">
                <Stat label="Typical result" value={rupees(sim.median)} hint="half end above, half below" />
                <Stat label="Average result" value={rupees(sim.mean)} />
                <Stat label="Bad run" value={rupees(sim.p10)} hint="1 in 10 do worse" />
                <Stat label="Good run" value={rupees(sim.p90)} hint="1 in 10 do better" />
                <Stat label="Chance to end up" value={pct(sim.chance_up)} />
                <Stat label="Chance to run out" value={pct(sim.chance_bust)} hint="of money" />
                <Stat label="Value per slip" value={signedPct(sim.expected_value_per_bet)} />
                <Stat label="Longest winning run" value={String(sim.median_longest_streak)} hint="slips in a row, typical" />
              </Stats>
              <p className="mt-2 text-xs leading-relaxed text-zinc-500">
                These assume the chance above is right. The models are still behind the bookmakers on average, so treat the
                real chance as lower until the Forward test page shows the edge holding up.
              </p>
            </div>
          )}
        </div>
      )}
    </section>
  )
}
