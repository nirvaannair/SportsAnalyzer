import { useQuery } from '@tanstack/react-query'
import { Guide } from '../components/Guide'
import InPlay from '../components/InPlay'
import StrategyControls from '../components/StrategyControls'
import { Badge, Card, CardHeader, PageHeader, SignedRupees, Stat, Stats, StatusDot } from '../components/ui'
import { api, type Learning } from '../lib/api'
import { rupees } from '../lib/format'
import { refresh, setting } from '../lib/settings'

const ROADMAP = [
  { phase: 0, title: 'Foundations', detail: 'Project setup, Docker Postgres, tests, API and dashboard', done: true },
  { phase: 1, title: 'Data', detail: 'Results, stats and fixtures for 10 leagues; team identity matching; ESPN scraper', done: true },
  { phase: 2, title: 'Players & news', detail: 'Player pages, impact with/without, best XI, injuries' },
  { phase: 3, title: 'Models', detail: 'Elo, Dixon-Coles, GPU-trained XGBoost + neural net (global and per league); player features next' },
  { phase: 4, title: 'Strategies', detail: 'Staking, compounding, value bands, multis, ledger', done: true },
  { phase: 5, title: 'Dashboard', detail: 'Every page filled with live data' },
  { phase: 6, title: 'Stake', detail: 'Helper connected; ₹1 bets, own-bets tracking, approval above limit', done: true },
]

function ago(iso?: string | null) {
  if (!iso) return 'never'
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000)
  if (s < 60) return `${Math.round(s)} s ago`
  if (s < 3600) return `${Math.round(s / 60)} min ago`
  if (s < 86400) return `${Math.round(s / 3600)} h ago`
  return `${Math.round(s / 86400)} d ago`
}

/** "All learned: single bet, multi, My Bets" or "Not learned yet: multi" (no glyphs). */
function learnedText(items: [string, boolean][]) {
  const missing = items.filter(([, ok]) => !ok).map(([name]) => name)
  if (!missing.length) return `All learned: ${items.map(([name]) => name).join(', ')}`
  return `Not learned yet: ${missing.join(', ')}`
}

function until(iso?: string | null) {
  if (!iso) return '—'
  const m = Math.round((new Date(iso).getTime() - Date.now()) / 60000)
  return m <= 0 ? 'now' : `in ${m} min`
}

type Tone = 'ok' | 'warn' | 'off' | 'bad'

const wonLost = (c: Partial<Record<string, number>>) => {
  const won = c.won ?? 0
  const lost = c.lost ?? 0
  return `${won} won · ${lost} lost${won + lost ? ` (${Math.round((100 * won) / (won + lost))}%)` : ''}`
}

/** Where every final score and settled bet goes: predictions, the pick correction and training. */
function LearningCard({ data }: { data?: Learning }) {
  if (!data) return null
  const { predictions: p, correction: c, training: t, bets: b } = data
  const rows: [string, string, string][] = [
    ['Bet legs (each match on a slip)', `Real ${wonLost(b.legs.real)}`, `Paper ${wonLost(b.legs.paper)}`],
    ['Slips (every leg must win)', `Real ${wonLost(b.slips.real)}`, `Paper ${wonLost(b.slips.paper)}`],
    ['1 · Predictions', `Re-predicted ${ago(p.last_refresh)}${p.new_results ? ` after ${p.new_results} new results` : ''}`,
      `Form, ratings, tables and stakes rebuilt from every score: every ${p.every_hours} h, or within ${p.gap_minutes} min of new results`],
    ['2 · Chance correction', c.active ? `Refitted ${ago(c.fitted_at)} · on` : 'Not used yet (not better than raw chances)',
      `Learns from ${c.bet_legs.toLocaleString('en-IN')} bet legs and ${c.forward_picks.toLocaleString('en-IN')} forward-test picks, each worth ${c.live_weight} back-test picks where there is a back-test${c.gain ? `; makes live chances more accurate (log loss −${c.gain.toFixed(4)})` : ''}`],
    ...Object.values(c.by_source).filter((s) => s.gain != null).map((s): [string, string, string] => [
      `   Check on ${s.name}`,
      s.gain! > 0 ? `More accurate (log loss −${s.gain!.toFixed(4)})` : `Less accurate (log loss +${(-s.gain!).toFixed(4)})`,
      `${s.n.toLocaleString('en-IN')} settled; fitted on the back-test, scored on these`]),
    ['3 · Model training', t.last_run ? `Run #${t.last_run} ${ago(t.finished_at)} · ${t.results_since ?? 0} new results since` : 'Not trained yet',
      t.waits_for ? `A new run is due and starts by itself once the computer is free: ${t.waits_for}`
        : `Retrains every ${t.every_days} days${t.next_by ? ` (next by ${t.next_by.slice(0, 10)})` : ''}, or after ${t.after_new_results} new results`],
  ]
  return (
    <Card>
      <CardHeader title="Learning from results" />
      <ul className="divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
        {rows.map(([label, value, detail]) => (
          <li key={label} className="px-5 py-2.5">
            <div className="text-xs text-zinc-500 dark:text-zinc-400">{label}</div>
            <div className="font-medium">{value}</div>
            <div className="text-xs text-zinc-500 dark:text-zinc-400">{detail}</div>
          </li>
        ))}
      </ul>
      <p className="px-5 pb-4 text-xs text-zinc-500 dark:text-zinc-400">
        A bet teaches the models only through its match's score; bookmaker odds are never a model input.
      </p>
    </Card>
  )
}

export default function Overview() {
  const providers = useQuery({ queryKey: ['providers'], queryFn: api.providers })
  const summary = useQuery({ queryKey: ['summary'], queryFn: api.summary })
  const strategies = useQuery({ queryKey: ['strategies'], queryFn: api.strategies, refetchInterval: refresh('medium') })
  const stake = useQuery({ queryKey: ['stake', 'status'], queryFn: api.stakeStatus, refetchInterval: refresh('fast') })
  const exposure = useQuery({ queryKey: ['exposure'], queryFn: api.exposure, refetchInterval: refresh('normal') })
  const automation = useQuery({ queryKey: ['automation'], queryFn: api.automation, refetchInterval: refresh('slow') })
  const scrapes = useQuery({ queryKey: ['scraper', 'runs'], queryFn: api.scraperRuns, refetchInterval: refresh('slow') })
  const results = useQuery({ queryKey: ['results'], queryFn: api.resultsStatus, refetchInterval: refresh('slow') })
  const learning = useQuery({ queryKey: ['learning'], queryFn: api.learning, refetchInterval: refresh('slow') })

  const all = strategies.data ?? []
  const live = all.filter((x) => x.enabled)
  const realModes = live.filter((x) => x.mode !== 'paper')
  // Real and pretend money are never added together: each strategy's pot says which one it is.
  const pnl = (pot: 'real' | 'paper') => all.filter((x) => x.bankroll.pot_mode === pot).reduce((t, x) => t + x.bankroll.profit, 0)
  const n = (v: number | undefined) => (v === undefined ? '…' : v.toLocaleString('en-IN'))
  const configured = providers.data?.filter((p) => p.configured).length ?? 0
  const observations = providers.data?.reduce((sum, p) => sum + p.observations, 0) ?? 0

  const st = stake.data
  const helper = st?.helper
  const currency = st?.limits.currency ?? 'inr'
  const balance = helper?.balances?.available?.[currency]
  const real = exposure.data?.real
  const auto = automation.data
  const lastRun = scrapes.data?.[0]
  const running = scrapes.data?.find((r) => r.status === 'running' || r.status === 'loading')

  const badge = !st ? null
    : st.execution_enabled && realModes.length ? <Badge tone="warn">Real betting on · {realModes.length} strategies</Badge>
    : st.execution_enabled ? <Badge tone="warn">Execution on · no real strategy</Badge>
    : <Badge>Real betting off</Badge>

  const system: [string, Tone, string][] = [
    ['Stake helper', helper?.connected ? 'ok' : 'bad',
      helper?.connected ? `Connected · v${helper.version ?? '?'}` : `Offline · last seen ${ago(helper?.last_seen)}`],
    ['Real-money execution', st?.execution_enabled ? 'warn' : 'off',
      st ? (st.execution_enabled ? 'On' : 'Off · nothing is sent') : '…'],
    ['Requests learned', st?.bet_request_learned && st?.multi_request_learned && st?.bet_list_learned ? 'ok' : 'warn',
      st ? learnedText([['single bet', st.bet_request_learned], ['multi', st.multi_request_learned], ['My Bets', st.bet_list_learned]]) : '…'],
    ['Automation', auto?.last_error ? 'bad' : auto?.last_cycle ? 'ok' : 'off',
      auto?.last_cycle ? `Ran ${ago(auto.last_cycle.at)} · next ${until(auto.next_cycle_at)}` : 'Not run yet'],
    ['Predictions', auto?.last_refresh ? 'ok' : 'off',
      auto?.last_refresh ? `${auto.last_refresh.predicted.blend ?? 0} matches · ${ago(auto.last_refresh.at)}` : 'Not run yet'],
    ['Scraper', running ? 'ok' : lastRun?.status === 'failed' ? 'bad' : 'off',
      running ? `Run #${running.id} · ${(running.stats.items ?? 0).toLocaleString('en-IN')} items`
        : lastRun ? `Run #${lastRun.id} ${lastRun.status}` : 'No runs yet'],
    ['Results', !results.data ? 'off' : results.data.waiting_for_result ? 'warn' : 'ok',
      results.data
        ? `${Object.entries(results.data.recent_by_source).map(([k, v]) => `${k} ${v}`).join(' · ') || 'none yet'}`
          + (results.data.waiting_for_result ? ` · ${results.data.waiting_for_result} waiting` : '')
        : '…'],
  ]

  return (
    <>
      <PageHeader title="Overview" description="Your money on Stake, your strategies and the system at a glance." actions={badge} />
      <Guide items={[
        {
          title: 'Stake helper',
          body: 'The Chrome extension in your logged-in Stake tab. It reads your balance and bets and places approved bets. Offline means Chrome or the Stake tab is closed; nothing can be bet then.',
          verdict: helper?.connected ? 'good' : 'bad', verdictLabel: helper?.connected ? 'Connected' : 'Offline',
        },
        {
          title: 'Real-money execution',
          body: 'The master switch on the Stake page. Off = nothing is ever sent to Stake, whatever the strategies say. Keep it off until a model beats the market in paper trading.',
          verdict: st?.execution_enabled ? 'medium' : 'good', verdictLabel: st?.execution_enabled ? 'On: real bets possible' : 'Off: safe',
        },
        {
          title: 'Automation',
          body: `Runs inside the API server every ${setting<number>('automation.cycle_minutes')} minutes: settles finished bets, lets switched-on strategies pick bets, keeps the scraper going, and re-predicts upcoming matches every ${setting<number>('automation.refresh_hours')} hours, or within ${setting<number>('automation.refresh_after_results_gap_minutes')} minutes of new final scores.`,
          verdict: auto?.last_error ? 'bad' : auto?.last_cycle ? 'good' : 'medium',
          verdictLabel: auto?.last_error ? 'Error' : auto?.last_cycle ? 'Running' : 'Not run yet',
        },
        {
          title: 'Scraper',
          body: 'Collects lineups, substitutions and player stats from ESPN for the player features. It runs on its own and waits when ESPN asks it to slow down.',
          verdict: running ? 'good' : lastRun?.status === 'failed' ? 'bad' : 'medium',
          verdictLabel: running ? 'Collecting' : lastRun?.status === 'failed' ? 'Last run failed' : 'Idle',
        },
        {
          title: 'Results',
          body: 'Final scores of the last two weeks and where they came from: ESPN (minutes after the match), Stake (through the helper) or football-data.co.uk (a day or two later, with shots and corners; it replaces the quick score). Bets, mock bets and the models’ self-correction settle as soon as a score arrives. "Waiting" = matches that should be over but have no score yet.',
          verdict: !results.data ? 'medium' : results.data.waiting_for_result ? 'medium' : 'good',
          verdictLabel: results.data?.waiting_for_result ? `${results.data.waiting_for_result} waiting` : 'Up to date',
        },
        {
          title: 'Top cards',
          body: 'Balance and "on Stake now" come from your Stake account through the helper. "Sent today" counts real bets the system sent against the daily cap and budget in .env. Strategies: how many are switched on, and how many use real money.',
          verdict: 'info',
        },
        {
          title: 'Data',
          body: 'Matches and teams in the database. Odds quotes are prices only, used to size bets, never as model inputs. Raw observations are untouched API responses stored by the collector.',
          verdict: (summary.data?.matches ?? 0) > setting<number>('verdicts.matches_plenty') ? 'good' : 'medium',
          verdictLabel: (summary.data?.matches ?? 0) > setting<number>('verdicts.matches_plenty') ? 'Plenty of match data' : undefined,
        },
      ]} />

      <Stats>
        <Stat label="Stake balance" value={balance === undefined ? '—' : rupees(balance)}
          hint={helper?.connected ? `Live from your Stake tab · ${ago(helper.last_seen)}` : `Last known · helper offline since ${ago(helper?.last_seen)}`} />
        <Stat label="On Stake now" value={real ? rupees(real.stake) : '…'}
          hint={real ? `${real.bets} open bet${real.bets === 1 ? '' : 's'} · pays ${rupees(real.potential_payout)} if all win` : undefined} />
        <Stat label="Sent by the system today" value={st ? `${st.bets_today}${st.limits.max_bets_per_day == null ? '' : ` / ${st.limits.max_bets_per_day}`}` : '…'}
          hint={st ? [st.limits.budget == null ? 'no total limit' : `${rupees(st.budget_left ?? 0)} of ${rupees(st.limits.budget)} test budget left`,
            st.limits.max_bet == null ? 'no per-bet limit' : `max ${rupees(st.limits.max_bet)} a bet`,
            st.limits.max_bets_per_day == null ? 'no daily limit' : null].filter(Boolean).join(' · ') : undefined} />
        <Stat label="Strategies on" value={strategies.data ? `${live.length} / ${all.length}` : '…'}
          hint={live.length ? <>{realModes.length} real <SignedRupees value={pnl('real')} /> · {live.length - realModes.length} paper <SignedRupees value={pnl('paper')} /></> : 'None switched on yet'} />
      </Stats>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <div className="space-y-6 lg:col-span-2">
          <InPlay />
          <StrategyControls />
        </div>

        <div className="space-y-6">
          <Card>
            <CardHeader title="System" />
            <ul className="divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
              {system.map(([label, tone, value]) => (
                <li key={label} className="flex items-start gap-3 px-5 py-2.5">
                  <span className="pt-1.5"><StatusDot tone={tone} /></span>
                  <div className="min-w-0">
                    <div className="text-xs text-zinc-500 dark:text-zinc-400">{label}</div>
                    <div className="font-medium">{value}</div>
                  </div>
                </li>
              ))}
            </ul>
          </Card>

          <LearningCard data={learning.data} />

          <Card>
            <CardHeader title="Data" />
            <dl className="divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
              {[
                ['Matches', n(summary.data?.matches)],
                ['Odds quotes (price only)', n(summary.data?.odds_quotes)],
                ['Teams', n(summary.data?.teams)],
                ['Seasons covered', summary.data?.first_match ? `${summary.data.first_match.slice(0, 4)} – ${summary.data.last_match?.slice(0, 4)}` : '…'],
                ['Providers with keys', providers.isLoading ? '…' : `${configured} / ${providers.data?.length ?? 0}`],
                ['Raw observations', providers.isLoading ? '…' : observations.toLocaleString('en-IN')],
              ].map(([label, value]) => (
                <div key={label} className="flex justify-between px-5 py-3">
                  <dt className="text-zinc-500 dark:text-zinc-400">{label}</dt>
                  <dd className="tabular font-medium">{value}</dd>
                </div>
              ))}
            </dl>
          </Card>
        </div>
      </div>

      <Card className="mt-6">
        <CardHeader title="Build progress" />
        <ol className="divide-y divide-zinc-100 dark:divide-zinc-800">
          {ROADMAP.map((step) => (
            <li key={step.phase} className="flex items-center gap-4 px-5 py-3 text-sm">
              <StatusDot tone={step.done ? 'ok' : 'off'} />
              <span className="tabular w-6 text-zinc-400">P{step.phase}</span>
              <span className="w-48 font-medium">{step.title}</span>
              <span className="text-zinc-500 dark:text-zinc-400">{step.detail}</span>
            </li>
          ))}
        </ol>
      </Card>
    </>
  )
}
