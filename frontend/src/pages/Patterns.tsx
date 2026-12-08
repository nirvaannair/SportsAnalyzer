import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { CheckCircle2, CircleDashed, Play, ScanSearch, XCircle } from 'lucide-react'
import { motion } from 'motion/react'
import { useState } from 'react'
import { Guide, type GuideItem } from '../components/Guide'
import LineChart from '../components/LineChart'
import { Badge, Card, CardHeader, EmptyState, PageHeader, Stat, Stats, StatusDot } from '../components/ui'
import { api, type PatternMarket, type PatternRow, type PatternRunRow, type PatternsView } from '../lib/api'
import { modelLabel } from '../lib/models'
import { refresh } from '../lib/settings'

export const MARKET_LABEL: Record<PatternMarket, string> = { '1x2': 'Home / draw / away', ou25: 'Over / Under 2.5', btts: 'Both teams score' }
const MARKETS: PatternMarket[] = ['1x2', 'ou25', 'btts']
const STATUS_TONE = { confirmed: 'accent', candidate: 'neutral', faded: 'warn', dropped: 'neutral' } as const
const STATUS_WORD = {
  confirmed: 'confirmed on later seasons',
  candidate: 'found, not confirmed',
  faded: 'stopped holding',
  dropped: 'no longer found',
} as const

const pct = (v: number | null | undefined, digits = 0) => (v == null ? '—' : `${(v * 100).toFixed(digits)}%`)
const day = (iso: string | null | undefined) => (iso ? new Date(iso).toLocaleDateString('en-IN', { day: 'numeric', month: 'short', year: 'numeric' }) : '—')
const seasonLabel = (s: number) => `${s}/${String((s + 1) % 100).padStart(2, '0')}`
const seasonsLabel = (list?: number[]) => (list && list.length ? `${seasonLabel(list[0])}–${seasonLabel(list[list.length - 1])}` : '—')

function Decision({ run }: { run: PatternRunRow }) {
  return (
    <div className="grid gap-3 md:grid-cols-3">
      {MARKETS.map((m, i) => {
        const e = run.evaluation.markets?.[m]
        const d = run.decision[m]
        const better = e ? e.gain > 0 : false
        return (
          <motion.div key={m} initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }} transition={{ delay: i * 0.1 }}
            className={`rounded-lg border px-4 py-3 ${d?.adopt ? 'border-emerald-500/50 bg-emerald-50 dark:bg-emerald-950/30' : 'border-zinc-200 dark:border-zinc-800'}`}>
            <div className="flex items-center justify-between gap-2">
              <span className="text-sm font-medium">{MARKET_LABEL[m]}</span>
              {d?.adopt ? <Badge tone="accent">used live</Badge> : <Badge>not used</Badge>}
            </div>
            {e ? (
              <>
                <div className="mt-2 text-xs text-zinc-500">Log loss on held-out seasons (lower is better)</div>
                <div className="tabular mt-0.5 flex items-baseline gap-2 text-sm">
                  <span>{e.logloss_raw.toFixed(5)}</span><span className="text-zinc-400">→</span>
                  <span className={`font-semibold ${better ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-500'}`}>{e.logloss_corrected.toFixed(5)}</span>
                  <span className="text-xs text-zinc-500">({e.gain >= 0 ? '−' : '+'}{Math.abs(e.gain).toFixed(5)})</span>
                </div>
                <div className="tabular mt-1 text-xs text-zinc-500">
                  Calibration error {pct(e.ece_raw, 1)} → {pct(e.ece_corrected, 1)} · better in {e.seasons_better} of {e.seasons} seasons · {e.n.toLocaleString('en-IN')} matches
                </div>
              </>
            ) : <div className="mt-2 text-xs text-zinc-500">Not tested yet.</div>}
            {d && <p className="mt-2 text-xs text-zinc-600 dark:text-zinc-300">{d.adopt ? 'Adopted: ' : 'Kept the raw model: '}{d.why}.</p>}
          </motion.div>
        )
      })}
    </div>
  )
}

function History({ runs }: { runs: PatternRunRow[] }) {
  const [market, setMarket] = useState<PatternMarket>('1x2')
  const done = runs.filter((r) => r.status === 'finished' && r.evaluation.markets?.[market]).reverse()
  const point = (r: PatternRunRow, key: 'logloss_raw' | 'logloss_corrected') => ({ x: `#${r.id} ${day(r.finished_at)}`, y: r.evaluation.markets![market]![key] })
  return (
    <Card>
      <CardHeader title="Before / after, run by run (held-out seasons)" aside={
        <div className="flex gap-1">
          {MARKETS.map((m) => (
            <button key={m} onClick={() => setMarket(m)}
              className={`rounded-md px-2 py-1 text-xs ${m === market ? 'bg-zinc-100 font-medium dark:bg-zinc-800' : 'text-zinc-500 hover:bg-zinc-50 dark:hover:bg-zinc-800/50'}`}>{MARKET_LABEL[m]}</button>
          ))}
        </div>
      } />
      <div className="px-5 py-4">
        {done.length < 2 ? (
          <p className="text-sm text-zinc-500">
            {done.length === 1
              ? `One run so far: raw ${done[0].evaluation.markets![market]!.logloss_raw.toFixed(5)}, corrected ${done[0].evaluation.markets![market]!.logloss_corrected.toFixed(5)}. The line appears once there are two runs (the system re-mines daily and after every training run).`
              : 'No finished run yet.'}
          </p>
        ) : (
          <LineChart format={(v) => v.toFixed(4)} series={[
            { name: 'Betting model as it is', className: 'stroke-zinc-400', points: done.map((r) => point(r, 'logloss_raw')) },
            { name: 'With the pattern corrector', className: 'stroke-emerald-500', points: done.map((r) => point(r, 'logloss_corrected')) },
          ]} />
        )}
      </div>
    </Card>
  )
}

function SaidVsHappened({ label, said, happened, delay }: { label: string; said: number; happened: number; delay: number }) {
  return (
    <div className="grid grid-cols-[6.5rem_1fr_6.5rem] items-center gap-2 text-[11px]">
      <span className="truncate text-zinc-500">{label}</span>
      <div className="relative h-2 rounded-full bg-zinc-100 dark:bg-zinc-800">
        <motion.div className="absolute inset-y-0 left-0 rounded-full bg-zinc-400/60" initial={{ width: 0 }}
          animate={{ width: `${said * 100}%` }} transition={{ delay, duration: 0.5 }} />
        <motion.div className={`absolute -inset-y-0.5 w-1 rounded ${happened > said ? 'bg-emerald-500' : 'bg-rose-500'}`}
          initial={{ left: `${said * 100}%`, opacity: 0 }} animate={{ left: `${happened * 100}%`, opacity: 1 }} transition={{ delay: delay + 0.4, duration: 0.6 }} />
      </div>
      <span className="tabular text-right text-zinc-500">said {pct(said)} · got {pct(happened)}</span>
    </div>
  )
}

function PatternItem({ p, i, confirmSeasons }: { p: PatternRow; i: number; confirmSeasons: string }) {
  const d = p.latest.discovery
  const c = p.latest.confirmation
  return (
    <motion.li initial={{ opacity: 0, x: -8 }} animate={{ opacity: 1, x: 0 }} transition={{ delay: Math.min(i, 12) * 0.04 }}
      className="border-b border-zinc-100 px-5 py-3 last:border-0 dark:border-zinc-800">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <p className="min-w-0 flex-1 text-sm">{p.text}</p>
        <div className="flex shrink-0 flex-wrap gap-1">
          <Badge tone={STATUS_TONE[p.status]}>{STATUS_WORD[p.status]}</Badge>
          {p.acted_on ? <Badge tone="accent">acted on</Badge> : p.in_corrector ? <Badge>in corrector (market not adopted)</Badge> : null}
        </div>
      </div>
      <div className="mt-2 space-y-1">
        {d && <SaidVsHappened label="earlier seasons" said={d.mean_p} happened={d.rate} delay={Math.min(i, 12) * 0.04} />}
        {c && c.n > 0 && <SaidVsHappened label={confirmSeasons} said={c.mean_p} happened={c.rate} delay={Math.min(i, 12) * 0.04 + 0.2} />}
      </div>
      <div className="mt-1.5 text-[11px] text-zinc-500">
        {MARKET_LABEL[p.market]} · {d?.n.toLocaleString('en-IN')} matches earlier{c?.n ? `, ${c.n.toLocaleString('en-IN')} later` : ''}
        {d?.q != null && <> · chance it's luck (after testing everything) {d.q < 0.001 ? '<0.1%' : pct(d.q, 1)}</>}
        {c?.ll_gain != null && <> · on later seasons the fix {c.ll_gain > 0 ? 'helped' : 'hurt'}</>}
        {' · '}first found {day(p.first_found_at)}, found in {p.times_found} run{p.times_found === 1 ? '' : 's'}
        {p.times_confirmed > 0 && `, confirmed in ${p.times_confirmed}`}
        {p.weight != null && <> · corrector weight {p.weight >= 0 ? '+' : ''}{p.weight.toFixed(3)}</>}
      </div>
    </motion.li>
  )
}

function Findings({ view }: { view: PatternsView }) {
  const [status, setStatus] = useState<PatternRow['status'] | 'all'>(view.counts.confirmed ? 'confirmed' : 'candidate')
  const [market, setMarket] = useState<PatternMarket | 'all'>('all')
  const rows = view.patterns.filter((p) => (status === 'all' || p.status === status) && (market === 'all' || p.market === market))
  const confirmSeasons = seasonsLabel(view.latest?.summary.confirm_seasons)
  const chip = (active: boolean) => `rounded-md px-2 py-1 text-xs ${active ? 'bg-zinc-100 font-medium dark:bg-zinc-800' : 'text-zinc-500 hover:bg-zinc-50 dark:hover:bg-zinc-800/50'}`
  return (
    <Card>
      <CardHeader title="What it found" aside={
        <div className="flex flex-wrap gap-1">
          {(['confirmed', 'candidate', 'faded', 'all'] as const).map((s) => (
            <button key={s} className={chip(status === s)} onClick={() => setStatus(s)}>
              {s === 'all' ? 'All' : s[0].toUpperCase() + s.slice(1)} {s !== 'all' && <span className="text-zinc-400">{view.counts[s] ?? 0}</span>}
            </button>
          ))}
          <span className="mx-1 w-px bg-zinc-200 dark:bg-zinc-700" />
          {(['all', ...MARKETS] as const).map((m) => (
            <button key={m} className={chip(market === m)} onClick={() => setMarket(m)}>{m === 'all' ? 'Every market' : MARKET_LABEL[m]}</button>
          ))}
        </div>
      } />
      {rows.length === 0 ? (
        <EmptyState icon={<ScanSearch className="size-6" />} title={status === 'confirmed' ? 'Nothing confirmed right now' : 'Nothing here'}
          body={status === 'confirmed'
            ? `No pattern found on the earlier seasons held up on ${confirmSeasons}. That is a real result: where the betting model looked wrong before, it no longer is (or never was beyond chance). Look at "Candidate" for what was found but not confirmed.`
            : 'No patterns with this status and market.'} />
      ) : (
        <ul className="max-h-[44rem] overflow-y-auto">{rows.map((p, i) => <PatternItem key={p.id} p={p} i={i} confirmSeasons={confirmSeasons} />)}</ul>
      )}
    </Card>
  )
}

function Proposals({ view }: { view: PatternsView }) {
  return (
    <Card>
      <CardHeader title="New inputs it proposed to the training" />
      <div className="px-5 py-4 text-sm">
        {view.proposals.length === 0 ? (
          <p className="text-zinc-500">None right now. When a confirmed pattern rests on an input group the live models don't use (e.g. promoted sides, European games), it is proposed here and the next weekly retrain tests that group with and without it (the same quick backtest as "Let the training decide").</p>
        ) : (
          <ul className="space-y-2">
            {view.proposals.map((p) => (
              <li key={p.group} className="flex flex-wrap items-center justify-between gap-2">
                <span><b>{p.group}</b> <span className="text-zinc-500">({p.columns.join(', ')}; from {p.patterns.length} pattern{p.patterns.length === 1 ? '' : 's'}, since {day(p.first_proposed_at)})</span></span>
                {p.result ? <Badge tone={p.result.kept ? 'accent' : 'neutral'}>run #{p.tested_in_run}: {p.result.kept ? 'kept' : 'not kept'}{p.result.gain != null ? ` (${p.result.gain >= 0 ? '−' : '+'}${Math.abs(p.result.gain).toFixed(5)})` : ''}</Badge>
                  : <Badge>waiting for the next retrain</Badge>}
              </li>
            ))}
          </ul>
        )}
      </div>
    </Card>
  )
}

const RUN_TONE: Record<string, 'ok' | 'warn' | 'off' | 'bad'> = { finished: 'ok', running: 'warn', queued: 'off', failed: 'bad' }

function Runs({ runs }: { runs: PatternRunRow[] }) {
  return (
    <Card>
      <CardHeader title="Runs" />
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="text-left text-xs text-zinc-500">
            <tr className="border-b border-zinc-100 dark:border-zinc-800">
              <th className="px-5 py-2 font-medium">Run</th><th className="px-3 py-2 font-medium">Started by</th>
              <th className="px-3 py-2 font-medium">Matches</th><th className="px-3 py-2 font-medium">Tests</th>
              <th className="px-3 py-2 font-medium">Found / confirmed</th><th className="px-3 py-2 font-medium">Used live</th>
            </tr>
          </thead>
          <tbody>
            {runs.map((r) => (
              <tr key={r.id} className="border-b border-zinc-50 align-top last:border-0 dark:border-zinc-800/60" title={r.message ?? ''}>
                <td className="px-5 py-2"><span className="flex items-center gap-2"><StatusDot tone={RUN_TONE[r.status] ?? 'off'} />#{r.id} <span className="text-xs text-zinc-500">{day(r.finished_at ?? r.created_at)}</span></span></td>
                <td className="px-3 py-2 text-zinc-500">{r.trigger === 'training' ? `training run #${r.training_run_id}` : r.trigger}</td>
                <td className="tabular px-3 py-2">{r.summary.matches?.toLocaleString('en-IN') ?? '—'}</td>
                <td className="tabular px-3 py-2">{r.summary.tests?.toLocaleString('en-IN') ?? '—'}</td>
                <td className="tabular px-3 py-2">{r.summary.found ?? '—'} / {r.summary.confirmed ?? '—'}</td>
                <td className="px-3 py-2">{r.status === 'failed' ? <span className="text-xs text-rose-500">{r.message}</span>
                  : (r.summary.adopted ?? []).length ? (r.summary.adopted ?? []).map((m) => <Badge key={m} tone="accent">{MARKET_LABEL[m]}</Badge>) : <span className="text-zinc-500">{r.status === 'finished' ? 'none' : r.status}</span>}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

export default function Patterns() {
  const client = useQueryClient()
  const view = useQuery({ queryKey: ['patterns'], queryFn: api.patterns, refetchInterval: (q) => (q.state.data?.active ? refresh('fast') : refresh('slow')) })
  const start = useMutation({ mutationFn: api.startPatternRun, onSuccess: () => client.invalidateQueries({ queryKey: ['patterns'] }) })
  const v = view.data
  const latest = v?.latest
  const adopted = latest?.summary.adopted ?? []
  const guide: GuideItem[] = [
    { title: 'What is this page?', body: 'The system going through every match the betting model has predicted out of sample (each season predicted by models trained only on earlier seasons, plus the forward test) and looking for kinds of match where it is systematically wrong: a league, the Elo gap, the favourite, the stage of the season, rest, European games, promoted sides, form, head to head, news mood, missing regulars, scoring levels, and pairs of these. Never bookmaker odds.' },
    {
      title: 'Found vs confirmed', body: `A pattern is found on the earlier seasons (with a correction for testing thousands of segments at once, so lucky streaks don't count) and only confirmed if it still holds on the latest ${v?.settings.confirm_seasons ?? 2} seasons. Most found patterns fade: the model already handles them, or they were chance.`,
      verdict: latest ? (latest.summary.confirmed ? 'good' : 'info') : 'info', verdictLabel: latest ? `${latest.summary.confirmed ?? 0} confirmed` : undefined,
    },
    {
      title: 'Is it used?', body: 'A small corrector learns from the confirmed patterns and from the model\'s overall calibration. It is tested honestly: for each recent season, patterns are mined and the corrector fitted on earlier seasons only, then scored on that season. It is used for live predictions only in a market where it beat the model as it is (lower log loss, calibration no worse, better in most seasons).',
      verdict: adopted.length ? 'good' : 'medium', verdictLabel: adopted.length ? `Used: ${adopted.map((m) => MARKET_LABEL[m]).join(', ')}` : 'Not used yet',
    },
    { title: 'Runs by itself', body: 'It re-mines after every training run and at least daily (sooner after new results). Every decision, adopted or not, is kept with its numbers below. The Live analysis page shows which patterns apply to each match and how they change its chances.' },
  ]

  return (
    <>
      <PageHeader title="Patterns" description={`Where ${modelLabel(v?.model ?? 'ml_ensemble')} is systematically wrong, and whether the system learned from it.`}
        actions={
          <button onClick={() => start.mutate()} disabled={!!v?.active || start.isPending}
            className="flex items-center gap-1.5 rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink hover:bg-accent-strong disabled:opacity-50 transition-colors">
            {v?.active ? <motion.span animate={{ rotate: 360 }} transition={{ repeat: Infinity, duration: 1.2, ease: 'linear' }}><CircleDashed className="size-4" /></motion.span> : <Play className="size-4" />}
            {v?.active ? `Run #${v.active.id} ${v.active.status}…` : 'Run now'}
          </button>
        } />
      <Guide items={guide} />
      {start.error && <p className="mb-3 text-sm text-rose-500">{(start.error as Error).message}</p>}
      {!v ? (
        <Card><EmptyState icon={<ScanSearch className="size-6" />} title={view.error ? 'Could not load' : 'Loading…'} body={view.error ? (view.error as Error).message : 'Reading the pattern runs.'} /></Card>
      ) : !latest ? (
        <Card><EmptyState icon={<ScanSearch className="size-6" />} title="No pattern run yet" body="It runs after the next training run, or press Run now (about 5 minutes: it rebuilds every match's inputs first)." /></Card>
      ) : (
        <div className="space-y-4">
          <Stats className="grid-cols-2 lg:grid-cols-5">
            <Stat label="Matches checked" value={(latest.summary.matches ?? 0).toLocaleString('en-IN')} hint={`${seasonsLabel(latest.summary.seasons)}${latest.summary.forward ? `, ${latest.summary.forward} from the forward test` : ''}`} />
            <Stat label="Segment tests" value={(latest.summary.tests ?? 0).toLocaleString('en-IN')} hint={`on ${seasonsLabel(latest.summary.discovery_seasons)}`} />
            <Stat label="Found" value={String(latest.summary.found ?? 0)} hint={`false discovery rate ${pct(v.settings.fdr)}`} />
            <Stat label="Confirmed" value={String(latest.summary.confirmed ?? 0)} hint={`held on ${seasonsLabel(latest.summary.confirm_seasons)}`} />
            <Stat label="Used live" value={adopted.length ? `${adopted.length} of 3` : 'none'} hint={adopted.length ? adopted.map((m) => MARKET_LABEL[m]).join(', ') : 'raw model kept everywhere'} />
          </Stats>
          <Card>
            <CardHeader title={`Does the corrector beat the model as it is? (run #${latest.id}, ${day(latest.finished_at)})`}
              aside={<span className="flex items-center gap-1 text-xs text-zinc-500">{adopted.length ? <CheckCircle2 className="size-3.5 text-emerald-500" /> : <XCircle className="size-3.5" />}tested on {v.settings.eval_seasons} held-out seasons</span>} />
            <div className="px-5 py-4"><Decision run={latest} /></div>
          </Card>
          <History runs={v.runs} />
          <Findings view={v} />
          <div className="grid gap-4 lg:grid-cols-2">
            <Proposals view={v} />
            <Card>
              <CardHeader title="Upcoming matches" />
              <div className="px-5 py-4 text-sm text-zinc-600 dark:text-zinc-300">
                {v.live.matches
                  ? <>{v.live.with_patterns} of {v.live.matches} upcoming matches have a pattern that applies (from run #{v.live.run_id}, {day(v.live.at)}). {v.live.adopted.length ? `Their ${v.live.adopted.map((m) => MARKET_LABEL[m]).join(', ')} chances are corrected live.` : 'No market is corrected live yet; the effect is shown on Live analysis as "would change".'}</>
                  : 'Shown after the next prediction refresh (every 6 hours, or right after a pattern run).'}
              </div>
            </Card>
          </div>
          <Runs runs={v.runs} />
        </div>
      )}
    </>
  )
}
