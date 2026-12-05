import { useQuery } from '@tanstack/react-query'
import { useEffect, useState } from 'react'
import { api } from '../lib/api'

const rupees = (v: number) => `₹${v.toLocaleString('en-IN', { maximumFractionDigits: v < 100 ? 2 : 0 })}`
const pct = (v: number, digits = 1) => `${(v * 100).toFixed(digits)}%`

/** Compounding ladder: enter starting bet, odds and reinvest %, see how the money grows step by step,
 * the chance of getting that far, and what many simulated runs of the ladder end with. */
export default function GrowthCalculator({ startingBet, odds, reinvestPct, onApply }: {
  startingBet: number; odds: number; reinvestPct: number
  onApply?: (v: { starting_bet: number; target_odds: number; reinvest_pct: number }) => void
}) {
  const [bet, setBet] = useState(startingBet)
  const [target, setTarget] = useState(odds)
  const [reinvest, setReinvest] = useState(reinvestPct)
  const [chance, setChance] = useState<number | null>(null) // null = the app's default for these odds
  const [wallet, setWallet] = useState<number | null>(null) // null = the Stake wallet
  useEffect(() => { setBet(startingBet); setTarget(odds); setReinvest(reinvestPct) }, [startingBet, odds, reinvestPct])

  const valid = bet > 0 && target > 1 && reinvest >= 0 && reinvest <= 100
  const growth = useQuery({
    queryKey: ['growth', bet, target, reinvest, chance, wallet],
    queryFn: () => api.growth({ starting_bet: bet, odds: target, reinvest_pct: reinvest,
      chance: chance ?? undefined, wallet: wallet ?? undefined }),
    enabled: valid,
  })
  const g = growth.data
  const sim = g?.simulation
  const changed = bet !== startingBet || target !== odds || reinvest !== reinvestPct
  const maxStake = g ? Math.max(...g.steps.map((r) => r.stake)) : 0

  const field = (label: string, value: number | string, onChange: (v: string) => void, suffix?: string, step = 1) => (
    <label className="block">
      <span className="text-xs text-zinc-500 dark:text-zinc-400">{label}</span>
      <div className="mt-0.5 flex items-center gap-1">
        <input type="number" step={step} value={value} onChange={(e) => onChange(e.target.value)}
          className="tabular w-24 rounded-md border border-zinc-200 bg-transparent px-2 py-1 text-sm dark:border-zinc-800" />
        {suffix && <span className="text-xs text-zinc-500">{suffix}</span>}
      </div>
    </label>
  )

  return (
    <div className="mt-3 rounded-lg border border-zinc-200 p-4 text-sm dark:border-zinc-800">
      <div className="flex flex-wrap items-end gap-4">
        {field('Starting bet', bet, (v) => setBet(Number(v)), '₹')}
        {field('Odds per bet', target, (v) => setTarget(Number(v)), '×', 0.5)}
        {field('Reinvest of each win', reinvest, (v) => setReinvest(Number(v)), '%', 5)}
        {field('Chance each bet wins', chance === null ? (g ? +(g.chance * 100).toFixed(1) : '') : +(chance * 100).toFixed(1),
          (v) => setChance(v === '' ? null : Number(v) / 100), '%', 0.5)}
        {field('Starting money', wallet ?? (sim ? sim.wallet : ''), (v) => setWallet(v === '' ? null : Number(v)), '₹', 50)}
        {onApply && changed && valid && (
          <button onClick={() => onApply({ starting_bet: bet, target_odds: target, reinvest_pct: reinvest })}
            className="rounded-md bg-zinc-900 px-3 py-1.5 text-xs font-medium text-white dark:bg-zinc-100 dark:text-zinc-900">
            Use these for the Compounder
          </button>
        )}
      </div>
      {g && (
        <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
          At {target}× odds a bet must win {pct(g.break_even_chance)} of the time to break even. The chance used here,
          {' '}{pct(g.chance)}, {g.chance > g.break_even_chance ? `is ${pct(g.chance * target - 1)} better than that (the model's value)` : 'is not better than that, so the ladder loses money on average'}.
          {' '}Starting money defaults to your Stake wallet; the chance defaults to the price plus the strategy's minimum value.
        </p>
      )}

      {g && (
        <div className="mt-4 grid gap-6 2xl:grid-cols-2">
          <div>
            <div className="mb-2 text-xs font-medium uppercase tracking-wide text-zinc-500">If every bet wins</div>
            <div className="overflow-x-auto">
            <table className="w-full min-w-[480px] whitespace-nowrap text-sm">
              <thead>
                <tr className="text-left text-xs text-zinc-500">
                  <th className="py-1 font-medium">Step</th>
                  <th className="py-1 text-right font-medium">Stake</th>
                  <th className="py-1 text-right font-medium">Returns</th>
                  <th className="py-1 text-right font-medium">Banked</th>
                  <th className="py-1 text-right font-medium">Stop here with</th>
                  <th className="py-1 text-right font-medium">Chance</th>
                </tr>
              </thead>
              <tbody className="tabular">
                {g.steps.map((r) => (
                  <tr key={r.step} className="border-t border-zinc-100 dark:border-zinc-800">
                    <td className="py-1">{r.step}</td>
                    <td className={`py-1 text-right ${g.max_bet != null && r.stake > g.max_bet ? 'text-amber-600 dark:text-amber-400' : ''}`}>{rupees(r.stake)}</td>
                    <td className="py-1 text-right">{rupees(r.returns)}</td>
                    <td className="py-1 text-right">{rupees(r.banked)}</td>
                    <td className="py-1 text-right font-medium">{rupees(r.walk_away)}</td>
                    <td className="py-1 text-right text-zinc-500">{r.chance_to_win_all < 0.0001 ? '<0.01%' : pct(r.chance_to_win_all, 2)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
            <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
              Each win: the stake returns × odds; {reinvest}% of the profit rides on the next bet, the rest is banked.
              A loss costs that stake and the ladder starts again from {rupees(bet)}. "Chance" = winning every step up to there.
            </p>
            {g.max_bet != null && maxStake > g.max_bet && (
              <p className="mt-2 rounded-md bg-amber-50 px-3 py-2 text-xs text-amber-800 dark:bg-amber-950 dark:text-amber-200">
                Your real-money limit is {rupees(g.max_bet)} per bet (STAKE_MAX_BET in .env), so in Auto/Approve mode stakes in
                amber are cut to {rupees(g.max_bet)}. Raise that limit in .env to let the ladder grow with real money.
              </p>
            )}
          </div>
          {sim && (
            <div>
              <div className="mb-2 text-xs font-medium uppercase tracking-wide text-zinc-500">
                {sim.runs.toLocaleString('en-IN')} simulated runs of {sim.bets} bets, from {rupees(sim.wallet)}
              </div>
              <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
                {[
                  ['Typical result (median)', rupees(sim.median)],
                  ['Average result', rupees(sim.mean)],
                  ['Bad run (1 in 10 do worse)', rupees(sim.p10)],
                  ['Good run (1 in 10 do better)', rupees(sim.p90)],
                  ['Chance to end up', pct(sim.chance_up)],
                  ['Chance to run out of money', pct(sim.chance_bust)],
                  ['Value per bet', `${sim.expected_value_per_bet >= 0 ? '+' : ''}${pct(sim.expected_value_per_bet)}`],
                  ['Longest winning streak (typical)', String(sim.median_longest_streak)],
                ].map(([k, v]) => (
                  <div key={k} className="rounded-md bg-zinc-50 px-3 py-2 dark:bg-zinc-900/60">
                    <dt className="text-xs text-zinc-500 dark:text-zinc-400">{k}</dt>
                    <dd className="tabular mt-0.5 font-medium">{v}</dd>
                  </div>
                ))}
              </dl>
              <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
                These assume the chance above is right. Our models are still behind the bookmakers on average, so treat
                the real chance as lower until the Forward test page shows the edge holding up.
              </p>
            </div>
          )}
        </div>
      )}
      {growth.error && <p className="mt-2 text-xs text-rose-600">{(growth.error as Error).message}</p>}
    </div>
  )
}
