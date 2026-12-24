import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Cpu, GraduationCap, Play, ShieldCheck, Square } from 'lucide-react'
import { useEffect, useRef, useState } from 'react'
import { Guide, type GuideItem } from '../components/Guide'
import { Badge, Card, CardHeader, EmptyState, PageHeader, StatusDot } from '../components/ui'
import { api, type TrainingInfo, type TrainingRun, type TrainingScore, type TuningFamily, type TuningReport } from '../lib/api'
import { useFollowActive } from '../lib/hooks'
import { refresh, setting } from '../lib/settings'

const STATUS_TONE: Record<TrainingRun['status'], 'ok' | 'warn' | 'off' | 'bad'> = {
  queued: 'off', running: 'warn', finished: 'ok', failed: 'bad', stopped: 'off',
}
const FAMILY: Record<string, string> = {
  reg: 'Regression', xgb: 'XGBoost', nn: 'Neural net', ml_ensemble: 'Ensemble', data: 'Data',
  selection: 'Choosing inputs', tuning_search: 'Tuning',
}
const AFTER_THE_MODELS = ['ml_ensemble', 'patterns', 'statistical']  // a run's last steps
const VARIANT: Record<string, string> = {
  global: 'Global (all leagues)', league: 'Per-league fine-tuned', auto: 'Auto (best per league)',
}
const LEAGUE_NAME: Record<string, string> = {
  ENG1: 'Premier League', ENG2: 'Championship', ESP1: 'La Liga', ESP2: 'Segunda', ITA1: 'Serie A',
  ITA2: 'Serie B', GER1: 'Bundesliga', GER2: '2. Bundesliga', FRA1: 'Ligue 1', FRA2: 'Ligue 2',
}
// Markets the auto-selection scores (labels only; which ones decide comes from the run's results).
const MARKETS: [string, string][] = [['1x2', '1X2'], ['ou25', 'O/U 2.5'], ['btts', 'BTTS']]
// Model settings automatic tuning searches (tuning.space in settings), in words.
const SETTING_LABEL: Record<string, string> = {
  'params.eta': 'Learning rate', 'params.max_depth': 'Tree depth', 'params.min_child_weight': 'Min. weight per leaf',
  'params.subsample': 'Rows per tree', 'params.colsample_bytree': 'Inputs per tree', 'params.lambda': 'L2 penalty',
  learning_rate: 'Learning rate', width: 'Width', blocks: 'Blocks', dropout: 'Dropout', weight_decay: 'Weight decay',
  batch: 'Batch size', recency_half_life_days: 'Half-life of old matches, days (0 = all count the same)',
  'ridge.1x2': 'Restraint, 1X2', 'ridge.over25': 'Restraint, O/U 2.5', 'ridge.btts': 'Restraint, BTTS', 'ridge.goals': 'Restraint, goals',
}
const settingValue = (v: number | undefined) => (v === undefined ? '—' : String(Number(v.toPrecision(3))))
const signedGain = (gain: number) => `${gain > 0 ? '−' : '+'}${Math.abs(gain).toFixed(4)}`  // gain > 0: lower log loss
const isActive = (r?: TrainingRun) => Boolean(r && ['queued', 'running'].includes(r.status))
const num = (v: number | null | undefined, d = 4) => (v === null || v === undefined ? '—' : v.toFixed(d))

function duration(run: TrainingRun) {
  if (!run.started_at) return '—'
  const end = run.finished_at ? new Date(run.finished_at) : new Date()
  const s = Math.max(0, Math.round((end.getTime() - new Date(run.started_at).getTime()) / 1000))
  if (s < 60) return `${s}s`
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`
  return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`
}

/** Training vs validation loss for the step currently being trained. */
function LossChart({ curve }: { curve: [number, number, number][] }) {
  const [hover, setHover] = useState<number | null>(null)
  const w = 560
  const h = 200
  const pad = { l: 44, r: 12, t: 10, b: 24 }
  if (curve.length < 2) {
    return <div className="flex h-[200px] items-center justify-center text-sm text-zinc-500">Waiting for the first steps…</div>
  }
  const xs = curve.map((p) => p[0])
  const ys = curve.flatMap((p) => [p[1], p[2]])
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)]
  const [lo, hi] = [Math.min(...ys), Math.max(...ys)]
  const span = hi - lo || 1
  const sx = (v: number) => pad.l + ((v - x0) / (x1 - x0 || 1)) * (w - pad.l - pad.r)
  const sy = (v: number) => pad.t + (1 - (v - lo + span * 0.05) / (span * 1.1)) * (h - pad.t - pad.b)
  const line = (i: 1 | 2) => curve.map((p) => `${sx(p[0])},${sy(p[i])}`).join(' ')
  const ticks = [lo, lo + span / 2, hi]
  const best = curve.reduce((b, p) => (p[2] < b[2] ? p : b), curve[0])
  const point = hover === null ? null : curve[hover]

  return (
    <div className="relative">
      <svg viewBox={`0 0 ${w} ${h}`} className="w-full" role="img" aria-label="Training and validation loss by step"
           onMouseLeave={() => setHover(null)}
           onMouseMove={(e) => {
             const box = e.currentTarget.getBoundingClientRect()
             const x = ((e.clientX - box.left) / box.width) * w
             let nearest = 0
             curve.forEach((p, i) => { if (Math.abs(sx(p[0]) - x) < Math.abs(sx(curve[nearest][0]) - x)) nearest = i })
             setHover(nearest)
           }}>
        {ticks.map((t) => (
          <g key={t}>
            <line x1={pad.l} x2={w - pad.r} y1={sy(t)} y2={sy(t)} className="stroke-zinc-100 dark:stroke-zinc-800" />
            <text x={pad.l - 6} y={sy(t) + 3} textAnchor="end" className="fill-zinc-400 text-[10px]">{t.toFixed(3)}</text>
          </g>
        ))}
        <text x={pad.l} y={h - 6} className="fill-zinc-400 text-[10px]">{x0}</text>
        <text x={w - pad.r} y={h - 6} textAnchor="end" className="fill-zinc-400 text-[10px]">step {x1}</text>
        <polyline fill="none" strokeWidth={1.5} className="stroke-zinc-400 dark:stroke-zinc-500" points={line(1)} />
        <polyline fill="none" strokeWidth={2} className="stroke-emerald-500" points={line(2)} />
        <circle cx={sx(best[0])} cy={sy(best[2])} r={3.5} className="fill-emerald-500 stroke-white dark:stroke-zinc-900" strokeWidth={1.5} />
        {point && <line x1={sx(point[0])} x2={sx(point[0])} y1={pad.t} y2={h - pad.b} className="stroke-zinc-300 dark:stroke-zinc-600" strokeDasharray="3 3" />}
      </svg>
      <div className="mt-1 flex items-center gap-4 text-xs text-zinc-500 dark:text-zinc-400">
        <span className="flex items-center gap-1.5"><span className="h-0.5 w-4 bg-zinc-400" /> Training loss</span>
        <span className="flex items-center gap-1.5"><span className="h-0.5 w-4 bg-emerald-500" /> Validation loss (unseen, later matches)</span>
      </div>
      {point && (
        <div className="pointer-events-none absolute right-2 top-0 rounded-lg border border-zinc-200 bg-white px-3 py-2 text-xs shadow-sm dark:border-zinc-700 dark:bg-zinc-900">
          <div className="font-medium">Step {point[0]}</div>
          <div className="text-zinc-500 dark:text-zinc-400">Training {point[1].toFixed(4)}</div>
          <div className="text-emerald-600 dark:text-emerald-400">Validation {point[2].toFixed(4)}</div>
        </div>
      )}
    </div>
  )
}

function NewRun({ disabled }: { disabled: boolean }) {
  const queryClient = useQueryClient()
  const info = useQuery({ queryKey: ['training', 'info'], queryFn: api.trainingInfo })
  const competitions = useQuery({ queryKey: ['competitions'], queryFn: api.competitions })
  const [models, setModels] = useState<string[] | null>(null)
  const [first, setFirst] = useState<number | null>(null)
  const [groups, setGroups] = useState<Record<string, boolean> | null>(null)
  const [auto, setAuto] = useState<boolean | null>(null)
  const [tune, setTune] = useState(false)
  const chosenAuto = auto ?? info.data?.auto_select ?? true
  // Defaults come from the API (settings + data); the owner's picks override them.
  const chosenModels = models ?? (info.data?.models.map((m) => m.name) ?? [])
  const chosenFirst = first ?? info.data?.default_first_test_season ?? null
  const chosenGroups = groups ?? info.data?.default_feature_groups ?? {}
  // Seasons with results, except the first (needed for training) and the current one (not finished).
  const seasons = [...new Set((competitions.data ?? []).flatMap((c) => c.seasons.map((s) => s.start_year)))].sort()
  const seasonOptions = seasons.slice(1, -1)
  const start = useMutation({
    mutationFn: () => api.startTraining({ models: chosenModels, first_test_season: chosenFirst, feature_groups: chosenGroups, auto_select: chosenAuto, tune }),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['training'] }),
  })
  const missing = info.data && (!info.data.libraries.xgboost || !info.data.libraries.torch)

  return (
    <Card>
      <CardHeader title="New training run" />
      <div className="space-y-4 px-5 py-4">
        <div className="flex items-center gap-1.5 text-xs text-zinc-500 dark:text-zinc-400">
          <Cpu className="size-3.5 shrink-0" />
          <span className="truncate">{info.data ? info.data.gpu ?? 'No CUDA GPU found: training will use the CPU' : '…'}</span>
        </div>
        <div className="space-y-2">
          {(info.data?.models ?? []).map((m) => (
            <label key={m.name} className="flex cursor-pointer items-start gap-3 rounded-lg border border-zinc-200 p-3 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-800/40">
              <input type="checkbox" className="mt-0.5" checked={chosenModels.includes(m.name)}
                     onChange={() => setModels(chosenModels.includes(m.name) ? chosenModels.filter((x) => x !== m.name) : [...chosenModels, m.name])} />
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2 text-sm font-medium">
                  {m.label} {m.saved && <Badge tone="accent">trained</Badge>}
                </div>
                <div className="text-xs text-zinc-500 dark:text-zinc-400">{m.description}</div>
              </div>
            </label>
          ))}
        </div>
        <div className="space-y-1.5 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800">
          <div className="text-xs font-medium text-zinc-500 dark:text-zinc-400">Extra inputs</div>
          <label className="flex cursor-pointer items-start gap-2">
            <input type="checkbox" className="mt-0.5" checked={chosenAuto} onChange={(e) => setAuto(e.target.checked)} />
            <span><span className="font-medium">Let the training decide</span> <span className="text-xs text-zinc-500 dark:text-zinc-400">Tests each group below on recent seasons and keeps the ones that make predictions better.</span></span>
          </label>
          {(info.data?.feature_groups ?? []).map(({ name: key, label, about }) => (
            <label key={key} className={`flex items-start gap-2 ${chosenAuto ? 'opacity-50' : 'cursor-pointer'}`}>
              <input type="checkbox" disabled={chosenAuto} className="mt-0.5" checked={Boolean(chosenGroups[key])}
                     onChange={(e) => setGroups({ ...chosenGroups, [key]: e.target.checked })} />
              <span><span className="font-medium">{label}</span> <span className="text-xs text-zinc-500 dark:text-zinc-400">{about}</span></span>
            </label>
          ))}
        </div>
        <label className="flex cursor-pointer items-start gap-2 rounded-lg border border-zinc-200 p-3 text-sm dark:border-zinc-800">
          <input type="checkbox" className="mt-0.5" checked={tune} onChange={(e) => setTune(e.target.checked)} />
          <span><span className="font-medium">Tune the model settings in this run</span> <span className="text-xs text-zinc-500 dark:text-zinc-400">
            {info.data?.tuning.enabled
              ? `Searches the models' settings on earlier seasons and keeps a change only if it clearly predicts better. It also runs by itself every ${info.data.tuning.every_days} days and when the chosen inputs change${info.data.tuning.last ? `; last tuned ${new Date(info.data.tuning.last).toLocaleDateString()}` : '; never tuned yet'}. Adds up to about an hour.`
              : 'Tuning is switched off in settings (tuning.enabled).'}
          </span></span>
        </label>
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-zinc-500 dark:text-zinc-400">Backtest from season</span>
          <select value={chosenFirst ?? ''} onChange={(e) => setFirst(Number(e.target.value))}
                  className="rounded-lg border border-zinc-200 bg-white px-2 py-1.5 text-sm dark:border-zinc-800 dark:bg-zinc-900">
            {seasonOptions.map((y) => <option key={y} value={y}>{y}/{String((y + 1) % 100).padStart(2, '0')}</option>)}
          </select>
          <button
            onClick={() => start.mutate()}
            disabled={disabled || chosenModels.length === 0 || chosenFirst === null || start.isPending || Boolean(missing)}
            className="ml-auto flex items-center gap-1.5 rounded-md bg-accent px-3 py-1.5 text-sm font-medium text-accent-ink hover:bg-accent-strong disabled:opacity-40 transition-colors"
          >
            <Play className="size-3.5" /> Train
          </button>
        </div>
        {missing && <p className="text-xs text-rose-600">XGBoost or PyTorch is not installed in the API's Python environment.</p>}
        {disabled && <p className="text-xs text-zinc-500">A training run is going. Stop it or wait for it to finish.</p>}
        {start.error && <p className="text-sm text-rose-600">{(start.error as Error).message}</p>}
        <p className="text-xs text-zinc-500 dark:text-zinc-400">
          For every season from the one chosen, each model is trained only on earlier seasons and then predicts that
          season, so the scores are what you would really have got. Each model is trained once globally (all leagues
          share one strength scale). XGBoost and the neural net are also fine-tuned per league; "auto" uses whichever was
          better in that league in earlier seasons. Finally every model is refit on all results and predicts the upcoming
          matches.
        </p>
      </div>
    </Card>
  )
}

function Progress({ run }: { run: TrainingRun }) {
  const p = run.progress
  const foldShare = p.fold && p.folds ? (p.fold - 1) / p.folds : 0
  const stepShare = p.step && p.steps ? Math.min(1, p.step / p.steps) : 0
  const familyIdx = Math.max(0, run.models.indexOf(p.model ?? ''))
  const perFamily = 1 / run.models.length
  let overall = familyIdx * perFamily
  const folds = p.folds || 1
  const backtestShare = folds / (folds + 1)  // the final fit is about one more fold of work
  if (p.stage === 'backtest') overall += perFamily * backtestShare * (foldShare + stepShare / folds)
  if (p.stage === 'final') overall += perFamily * (backtestShare + (1 - backtestShare) * stepShare)
  if (p.stage === 'done') overall += perFamily
  if (AFTER_THE_MODELS.includes(p.model ?? '')) overall = 0.99
  if (run.status === 'finished') overall = 1

  return (
    <Card>
      <CardHeader title={`Run #${run.id} · ${run.models.map((m) => FAMILY[m] ?? m).join(' + ')}${
        Object.entries(run.args.feature_groups ?? {}).filter(([, on]) => on).map(([g]) => ` + ${g}`).join('')}`}
                  aside={<span className="text-xs text-zinc-500">{run.device ?? ''} · {duration(run)}</span>} />
      <div className="space-y-4 px-5 py-4">
        <div>
          <div className="mb-1.5 flex justify-between text-xs text-zinc-500 dark:text-zinc-400">
            <span>{isActive(run) ? p.message ?? 'Starting…' : run.message}</span>
            <span className="tabular">{Math.round(overall * 100)}%</span>
          </div>
          <div className="h-1.5 overflow-hidden rounded-full bg-zinc-100 dark:bg-zinc-800">
            <div className={`h-full rounded-full transition-all ${run.status === 'failed' ? 'bg-rose-500' : 'bg-emerald-500'}`}
                 style={{ width: `${overall * 100}%` }} />
          </div>
        </div>
        {isActive(run) && p.task && (
          <div className="grid grid-cols-2 gap-3 text-sm sm:grid-cols-4">
            <div><div className="text-xs text-zinc-500">Model</div><div className="font-medium">{FAMILY[p.model ?? ''] ?? p.model}</div></div>
            <div><div className="text-xs text-zinc-500">{p.stage === 'final' ? 'Stage' : 'Season fold'}</div>
              <div className="tabular font-medium">{p.stage === 'final' ? 'Final fit' : p.season ? `${p.season}/${String((p.season + 1) % 100).padStart(2, '0')} (${p.fold}/${p.folds})` : '—'}</div></div>
            <div><div className="text-xs text-zinc-500">Training</div><div className="font-medium">{p.task}</div></div>
            <div><div className="text-xs text-zinc-500">{p.model === 'nn' ? 'Epoch' : p.model === 'reg' ? 'Fit' : 'Round'}</div><div className="tabular font-medium">{p.step} / {p.steps}</div></div>
          </div>
        )}
        {/* Only while a model learns step by step: the regression is solved in one. */}
        {isActive(run) && p.task && p.steps !== 1 && <LossChart curve={p.curve ?? []} />}
      </div>
    </Card>
  )
}

function ScoreRow({ label, sub, s, best }: { label: string; sub?: string; s: TrainingScore; best: boolean }) {
  return (
    <tr>
      <td className="px-5 py-2.5">
        <div className="font-medium">{label}</div>
        {sub && <div className="text-xs text-zinc-500 dark:text-zinc-400">{sub}</div>}
      </td>
      <td className="tabular px-3 py-2.5 text-right">{s.n.toLocaleString('en-IN')}</td>
      <td className={`tabular px-3 py-2.5 text-right ${best ? 'font-semibold text-emerald-600 dark:text-emerald-400' : ''}`}>{num(s.logloss_1x2)}</td>
      <td className="tabular px-3 py-2.5 text-right">{(s.accuracy_1x2 * 100).toFixed(1)}%</td>
      <td className="tabular px-3 py-2.5 text-right">{num(s.ou25_logloss)}</td>
      <td className="tabular px-5 py-2.5 text-right">{num(s.btts_logloss)}</td>
    </tr>
  )
}

/** Which families the ensemble averages (model review ML 6: one is left out when it lifts it by too little). */
function ensembleLabel(run: TrainingRun): string {
  const e = run.results.ml_ensemble
  if (!e?.members) return 'Ensemble'
  const variant = e.variant ? ` ${VARIANT[e.variant] ?? e.variant}` : ''
  return `Ensemble (${e.members.map((m) => FAMILY[m] ?? m).join(' + ')}${variant})`
}

function ensembleNote(run: TrainingRun): string | undefined {
  const out = Object.entries(run.results.ml_ensemble?.membership ?? {}).filter(([, v]) => !v.kept)
  if (!out.length) return undefined
  return out.map(([m, v]) => {
    const g = v.gain
    const lift = g?.mean != null ? g.mean.toFixed(4) : '—'
    const range = g?.low != null && g?.high != null ? ` [${g.low.toFixed(4)}, ${g.high.toFixed(4)}]` : ''
    return `${FAMILY[m] ?? m} left out: it didn't clearly lower the log loss (${lift}${range})`
  }).join('; ')
}

function Results({ run }: { run: TrainingRun }) {
  const rows: { key: string; label: string; sub?: string; s: TrainingScore }[] = []
  for (const family of [...run.models, 'ml_ensemble']) {
    const variants = run.results[family]?.variants
    if (!variants) continue
    for (const [variant, s] of Object.entries(variants)) {
      rows.push({ key: `${family}-${variant}`, label: family === 'ml_ensemble' ? ensembleLabel(run) : Object.keys(variants).length === 1 ? FAMILY[family] : `${FAMILY[family]} · ${VARIANT[variant]}`,
                  sub: family === 'ml_ensemble' ? ensembleNote(run) : undefined, s })
    }
  }
  const selection = run.results.feature_selection
  const selectionCard = selection && (
    <Card className="mt-6">
      <CardHeader title="Which data helped (tested before training)" aside={<span className="text-xs text-zinc-500">{(selection.families ?? ['xgb']).map((f) => FAMILY[f] ?? f).join(' + ')}, seasons from {selection.first_season}{selection.holdout_from ? ` to ${selection.holdout_from - 1} (later seasons kept out of the choice)` : ''}</span>} />
      <table className="w-full text-sm">
        <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
          <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
            <th className="px-5 py-2 font-medium">Inputs</th>
            <th className="px-3 py-2 text-right font-medium" title="Share of the tested matches that had this data at all">Matches with this data</th>
            <th className="px-3 py-2 text-right font-medium" title={selection.markets ? `Average over ${selection.markets.join(', ')}` : '1X2'}>Log loss</th>
            <th className="px-3 py-2 text-right font-medium">Change</th>
            {selection.baseline_markets && MARKETS.map(([m, label]) => (
              <th key={m} className="px-2 py-2 text-right font-medium" title={`Held-out log loss change, ${label}`}>{label}</th>
            ))}
            <th className="px-5 py-2" />
          </tr>
          <tr><td className="px-5 py-2 text-zinc-500">Without any extra group</td><td /><td className="tabular px-3 py-2 text-right">{num(selection.baseline)}</td><td />
            {selection.baseline_markets && MARKETS.map(([m]) => (
              <td key={m} className="tabular px-2 py-2 text-right text-xs text-zinc-500">{num(selection.baseline_markets![m])}</td>
            ))}<td /></tr>
          {Object.entries(selection.groups).map(([g, r]) => (
            <tr key={g}>
              <td className="px-5 py-2">With {g.replaceAll('_', ' ')}</td>
              <td className={`tabular px-3 py-2 text-right ${r.coverage !== undefined && selection.min_coverage !== undefined && r.coverage < selection.min_coverage ? 'text-amber-600' : ''}`}>
                {r.coverage === undefined ? '—' : `${(r.coverage * 100).toFixed(1)}%`}</td>
              <td className="tabular px-3 py-2 text-right">{r.logloss === null ? 'not tested' : num(r.logloss)}</td>
              <td className={`tabular whitespace-nowrap px-3 py-2 text-right ${r.gain === null ? '' : r.gain_interval && !r.gain_interval.clear ? 'text-zinc-400 dark:text-zinc-500' : r.gain > 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}`}
                  title={r.gain_interval ? (r.gain_interval.clear ? 'Clear of chance' : "The interval includes zero: can't be told from chance") : undefined}>
                {r.gain === null ? '' : `${r.gain > 0 ? '−' : '+'}${Math.abs(r.gain).toFixed(4)}`}
                {r.gain_interval?.low != null && r.gain_interval.high != null && (
                  <span className="ml-1 text-xs">[{(-r.gain_interval.high).toFixed(4)}, {(-r.gain_interval.low).toFixed(4)}]</span>
                )}</td>
              {selection.baseline_markets && MARKETS.map(([m]) => {
                const g = r.markets?.[m]?.gain
                return (
                  <td key={m} className={`tabular px-2 py-2 text-right text-xs ${g === undefined ? '' : g > 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}`}>
                    {g === undefined ? '' : `${g > 0 ? '−' : '+'}${Math.abs(g).toFixed(4)}`}</td>
                )
              })}
              <td className="px-5 py-2 text-right" title={r.why}><Badge tone={r.kept ? 'accent' : 'neutral'}>{r.kept ? (r.added_with ? 'kept together' : 'kept') : r.why === 'too little data' ? 'too little data' : r.why?.startsWith('its data no longer arrives') ? 'data stopped' : r.report_only ? 'tested only' : 'left out'}</Badge></td>
            </tr>
          ))}
        </tbody>
      </table>
      {selection.stepwise && selection.stepwise.length > 0 && (
        <div className="border-t border-zinc-100 px-5 py-3 text-xs dark:border-zinc-800">
          <div className="mb-1 font-medium text-zinc-600 dark:text-zinc-300">Tested together (added one at a time, best first)</div>
          <ol className="space-y-0.5 text-zinc-500 dark:text-zinc-400">
            {selection.stepwise.map((step, i) => (
              <li key={i} className="tabular">
                {i + 1}. + {step.added.replaceAll('_', ' ')}: {signedGain(step.gain)} on its own step, together {signedGain(step.together_gain)}
                {step.together_interval.low != null && step.together_interval.high != null && ` [${(-step.together_interval.high).toFixed(4)}, ${(-step.together_interval.low).toFixed(4)}]`}
                {' '}{step.clears ? '· clears the bar' : "· can't be told from chance"}
              </li>
            ))}
          </ol>
          <div className="mt-1 text-zinc-500 dark:text-zinc-400">
            {selection.stepwise_kept?.length ? `Kept together: ${selection.stepwise_kept.map((g) => g.replaceAll('_', ' ')).join(', ')}.` : 'No run of additions cleared the bar, so none were added.'}
          </div>
        </div>
      )}
      <p className="px-5 py-3 text-xs text-zinc-500 dark:text-zinc-400">
        Lower log loss = better predictions. Changes smaller than about 0.001 are within chance.
        {selection.min_coverage !== undefined
          ? ` A group is only tested when at least ${Math.round(selection.min_coverage * 100)}% of the tested matches have its data.`
          : ' This run was made before the data check existed: news had data for under 1% of the tested matches, so its "kept" was chance.'}
      </p>
    </Card>
  )
  const tuningCard = run.results.tuning?.ran ? <TuningCard report={run.results.tuning} /> : null
  if (rows.length === 0) return <>{selectionCard}{tuningCard}</>
  const best = Math.min(...rows.map((r) => r.s.logloss_1x2))
  const leagueFamilies = run.models.filter((m) => Object.keys(run.results[m]?.leagues ?? {}).length > 0)

  return (
    <>
      {selectionCard}
      {tuningCard}
      <Card className="mt-6">
        <CardHeader title="Backtest scores" aside={<span className="text-xs text-zinc-500">Real results · lower log loss = better · compare with Models page</span>} />
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                <th className="px-5 py-2 font-medium">Model</th>
                <th className="px-3 py-2 text-right font-medium">Matches</th>
                <th className="px-3 py-2 text-right font-medium">1X2 log loss</th>
                <th className="px-3 py-2 text-right font-medium">Favourite won</th>
                <th className="px-3 py-2 text-right font-medium">O/U 2.5</th>
                <th className="px-5 py-2 text-right font-medium">BTTS</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
              {rows.map((r) => <ScoreRow key={r.key} label={r.label} sub={r.sub} s={r.s} best={r.s.logloss_1x2 === best} />)}
            </tbody>
          </table>
        </div>
      </Card>

      {leagueFamilies.length > 0 && (
        <Card className="mt-6">
          <CardHeader title="Global or per-league, by league" aside={<span className="text-xs text-zinc-500">1X2 log loss in the backtest</span>} />
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
                  <th className="px-5 py-2 font-medium">League</th>
                  {leagueFamilies.map((f) => (
                    <th key={f} colSpan={3} className="px-3 py-2 text-center font-medium">{FAMILY[f]}: global · league · using</th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
                {Object.keys(LEAGUE_NAME).filter((lg) => leagueFamilies.some((f) => run.results[f]?.leagues?.[lg])).map((lg) => (
                  <tr key={lg}>
                    <td className="px-5 py-2">{LEAGUE_NAME[lg]}</td>
                    {leagueFamilies.map((f) => {
                      const r = run.results[f]?.leagues?.[lg]
                      return [
                        <td key={`${f}g`} className={`tabular px-3 py-2 text-right ${r?.choice === 'global' ? 'font-medium' : 'text-zinc-500'}`}>{num(r?.global)}</td>,
                        <td key={`${f}l`} className={`tabular px-3 py-2 text-right ${r?.choice === 'league' ? 'font-medium' : 'text-zinc-500'}`}>{num(r?.league)}</td>,
                        <td key={`${f}c`} className="px-3 py-2 text-center"
                            title={r?.difference?.low != null && r.difference.high != null ? `League model better by ${r.difference.mean?.toFixed(4)} [${r.difference.low.toFixed(4)}, ${r.difference.high.toFixed(4)}]: ${r.difference.clear ? 'clear of chance' : "can't be told from chance"}` : undefined}>
                          {r ? <Badge tone={r.choice === 'league' ? 'accent' : 'neutral'}>{r.choice}</Badge> : '—'}</td>,
                      ]
                    })}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <p className="px-5 py-3 text-xs text-zinc-500 dark:text-zinc-400">
            "Using" is what live predictions use for that league: the per-league model only takes over where it beat the
            global one over the whole backtest.
          </p>
        </Card>
      )}
    </>
  )
}

function ModelSettings() {
  const info = useQuery({ queryKey: ['training', 'info'], queryFn: api.trainingInfo })
  const families = Object.entries(info.data?.tuning.families ?? {}) as [string, TrainingInfo['tuning']['families'][string]][]
  if (families.length === 0) return null
  return (
    <Card>
      <CardHeader title="Model settings in use" aside={<span className="text-xs text-zinc-500">
        {info.data?.tuning.last ? `Tuned ${new Date(info.data.tuning.last).toLocaleDateString()}` : 'Not tuned yet'}</span>} />
      <div className="divide-y divide-zinc-100 dark:divide-zinc-800">
        {families.map(([family, f]) => (
          <div key={family} className="px-5 py-3">
            <div className="mb-1.5 flex items-center gap-2 text-sm font-medium">
              {FAMILY[family] ?? family}
              {f.result && <Badge tone={f.result.adopted ? 'accent' : 'neutral'}>{f.result.adopted ? 'tuned' : 'defaults kept'}</Badge>}
            </div>
            <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
              {f.settings.map((x) => (
                <div key={x.key} className="flex items-baseline justify-between gap-2">
                  <dt className="text-zinc-500 dark:text-zinc-400">{SETTING_LABEL[x.key] ?? x.key}</dt>
                  <dd className="tabular" title={x.source === 'default' ? 'From settings.toml' : x.source === 'tuned'
                    ? `Chosen by tuning (settings.toml: ${settingValue(x.default)})` : 'Set by you on the Settings page: never tuned'}>
                    {settingValue(x.value)}{x.source !== 'default' && <span className="ml-1 text-zinc-400">{x.source}</span>}
                  </dd>
                </div>
              ))}
            </dl>
          </div>
        ))}
      </div>
    </Card>
  )
}

function TuningCard({ report }: { report: TuningReport }) {
  return (
    <Card className="mt-6">
      <CardHeader title="Model settings tuning" aside={<span className="text-xs text-zinc-500">Why it ran: {report.why}</span>} />
      <div className="divide-y divide-zinc-100 dark:divide-zinc-800">
        {Object.entries(report.families ?? {}).map(([family, f]) => <TuningFamilyView key={family} family={family} f={f} />)}
      </div>
      <p className="px-5 py-3 text-xs text-zinc-500 dark:text-zinc-400">
        Each try is a back-test on the search seasons, every season predicted by a model trained only on earlier ones.
        The best tries are then checked on the next season, which the search never saw, against the settings in use.
        A change is kept only if it beats them there by at least 0.0003 log loss, with its interval above zero. The
        latest seasons, which the scores on this page are judged on, are never used.
      </p>
    </Card>
  )
}

function TuningFamilyView({ family, f }: { family: string; f: TuningFamily }) {
  const name = FAMILY[family] ?? family
  if (f.skipped) return <div className="px-5 py-3 text-sm"><span className="font-medium">{name}</span> <span className="text-zinc-500">· {f.skipped}</span></div>
  const span = (s?: number[]) => (s && s.length ? (s.length > 1 ? `${s[0]}–${s[s.length - 1]}` : `${s[0]}`) : '—')
  const changed = f.adopted && f.winner ? Object.entries(f.winner.values).filter(([k, v]) => f.current?.[k] !== v) : []
  return (
    <div className="px-5 py-4">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{name}</span>
        <Badge tone={f.adopted ? 'accent' : 'neutral'}>{f.adopted ? 'new settings adopted' : 'settings in use kept'}</Badge>
        <span className="text-xs text-zinc-500 dark:text-zinc-400">
          {f.tries?.length ?? 0} tries on {span(f.search_seasons)}, best {f.checked?.length ?? 0} checked on {span(f.confirm_seasons)} over {f.seeds} seeds
          {f.seconds !== undefined && ` · ${Math.round(f.seconds / 60)} min`}
        </span>
      </div>
      <table className="mt-2 w-full text-sm">
        <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
          <tr className="text-left text-xs text-zinc-500 dark:text-zinc-400">
            <th className="py-1.5 font-medium">Settings</th>
            <th className="px-3 py-1.5 text-right font-medium" title="Log loss on the search seasons">Search</th>
            <th className="px-3 py-1.5 text-right font-medium" title="Log loss on the check season">Check</th>
            <th className="py-1.5 text-right font-medium" title="Against the settings in use, on the check season">Change</th>
          </tr>
          <tr>
            <td className="py-1.5 text-zinc-500">In use</td>
            <td className="tabular px-3 py-1.5 text-right">{num(f.tries?.find((t) => t.current)?.search_loss)}</td>
            <td className="tabular px-3 py-1.5 text-right">{num(f.current_confirm_loss)}</td>
            <td />
          </tr>
          {(f.checked ?? []).map((c, i) => (
            <tr key={i}>
              <td className="py-1.5">Candidate {i + 1}{f.adopted && c.confirm_loss === f.winner?.confirm_loss && <span className="ml-2"><Badge tone="accent">adopted</Badge></span>}</td>
              <td className="tabular px-3 py-1.5 text-right">{num(c.search_loss)}</td>
              <td className="tabular px-3 py-1.5 text-right">{num(c.confirm_loss)}</td>
              <td className={`tabular whitespace-nowrap py-1.5 text-right ${c.gain === undefined ? '' : c.gain_interval && !c.gain_interval.clear ? 'text-zinc-400 dark:text-zinc-500' : c.gain > 0 ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}`}
                  title={c.gain_interval?.clear ? 'Clear of chance' : "The interval includes zero: can't be told from chance"}>
                {c.gain === undefined ? '' : signedGain(c.gain)}
                {c.gain_interval?.low != null && c.gain_interval.high != null && (
                  <span className="ml-1 text-xs">[{(-c.gain_interval.high).toFixed(4)}, {(-c.gain_interval.low).toFixed(4)}]</span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      {changed.length > 0 && (
        <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
          Changed: {changed.map(([k, v]) => `${SETTING_LABEL[k] ?? k} ${settingValue(f.current?.[k])} → ${settingValue(v)}`).join(' · ')}
        </p>
      )}
    </div>
  )
}

function TrainingGuide({ run }: { run?: TrainingRun }) {
  const models = useQuery({ queryKey: ['models'], queryFn: api.models })
  const scraped = useQuery({ queryKey: ['scraper', 'totals'], queryFn: api.scraperTotals })
  const market = models.data?.[0]?.metrics.market_reference_1x2?.logloss
  const baseline = models.data?.[0]?.metrics.baseline_1x2.logloss
  const blend = models.data?.find((m) => m.model === setting<string>('strategies.default_model'))?.metrics['1x2'].logloss
  const scores: TrainingScore[] = Object.entries(run?.results ?? {})
    .filter(([key]) => key !== 'data')
    .flatMap(([, r]) => Object.values((r as { variants?: Record<string, TrainingScore> } | undefined)?.variants ?? {}))
  const best = scores.length ? Math.min(...scores.map((s) => s.logloss_1x2)) : undefined
  const gap = best !== undefined && market !== undefined ? best - market : undefined
  const data = run?.results.data
  const lineups = scraped.data?.matches_with_lineups

  const items: GuideItem[] = [
    {
      title: 'Log loss: the main score',
      body: <>How surprised the model is by real results, on average. Lower is better. Guessing the league average scores
        {baseline ? ` ${baseline.toFixed(3)}` : ' about 1.08'}; the bookmakers score{market ? ` ${market.toFixed(3)}` : ' about 1.006'}.
        Small differences matter: 0.01 is a lot.</>,
      verdict: 'info',
    },
    {
      title: 'Are we better than the bookmakers?',
      body: gap === undefined ? 'Train a model to see.' : gap < 0
        ? `Yes, by ${(-gap).toFixed(4)}. This is the condition for betting to pay off long term.`
        : `Not yet: our best model is ${gap.toFixed(4)} worse. Bets would lose money on average, so keep strategies in paper mode. Player and injury data is the plan to close the gap.`,
      verdict: gap === undefined ? 'info' : gap < 0 ? 'good' : gap < setting<number>('verdicts.market_gap_medium') ? 'medium' : 'bad',
      verdictLabel: gap === undefined ? 'No run yet' : gap < 0 ? 'Beating market' : 'Behind market',
    },
    {
      title: 'Are the ML models better than before?',
      body: best === undefined || blend === undefined ? 'Train a model (and run the classic backtest) to compare.'
        : `Best ML model ${best.toFixed(4)} vs the classic model ${blend.toFixed(4)}. Lower is better${best < blend ? ', so the new models are an improvement' : ''}.`,
      verdict: best === undefined || blend === undefined ? 'info' : best < blend ? 'good' : 'medium',
      verdictLabel: best !== undefined && blend !== undefined && best < blend ? 'Improved' : undefined,
    },
    {
      title: 'Favourite won',
      body: 'How often the outcome the model rated most likely actually happened. Around 48–50% is normal in football because draws and upsets are common; it is not the number to judge a betting model on.',
      verdict: 'info',
    },
    {
      title: 'O/U 2.5 and BTTS',
      body: `The same score for Over/Under 2.5 goals and both teams to score. A coin flip scores ${setting<number>('verdicts.small_edge_logloss')}; anything below that is a real edge in knowing which games will be open.`,
      verdict: 'medium', verdictLabel: 'Small edge',
    },
    {
      title: 'Global, per-league and auto',
      body: 'Global = one model learned from all 10 leagues. Per-league = that model fine-tuned on one league. Auto = in each league, whichever of the two predicted better in earlier seasons. In the league table, the bold number is the better one and "using" is what live predictions use.',
      verdict: 'info',
    },
    {
      title: 'Is there enough data?',
      body: <>Team-level: {data ? data.training_rows.toLocaleString('en-IN') : '~40,000'} finished matches from 2015/16 to now
        (football-data.co.uk results and match stats for all 10 leagues), plenty for team models. Player-level: only
        {lineups !== undefined ? ` ${lineups.toLocaleString('en-IN')}` : ' a few hundred'} matches have lineups so far; the ESPN backfill and
        API-Football collector are filling this in.</>,
      verdict: lineups !== undefined && lineups > setting<number>('verdicts.lineups_enough') ? 'good' : 'medium',
      verdictLabel: lineups !== undefined && lineups > setting<number>('verdicts.lineups_enough') ? 'Enough' : 'Team data yes, player data growing',
    },
    {
      title: 'What the models learn from',
      body: <>The final score of every finished match (and its shots and corners), from the football-data.co.uk results
        files, with scores for the latest matches from ESPN and Stake. From that it builds, for each match, only what was
        known before kickoff: team strength, recent form, home and away form, rest days, previous meetings, league and time
        of season. Never bookmaker odds. The extra groups (players from ESPN lineups, news from 80+ feeds, injuries from
        API-Football, team match stats) are added only when the test above shows they help.</>,
      verdict: 'info',
    },
    {
      title: 'Are our bets used for training?',
      body: <>No. The models learn from every match's result, not from our bets: bets are a small, one-sided sample (picked
        where the model disagreed with the price), and learning from them would bring prices into the models. Bet and
        pick results are stored per match (Results page) and teach a separate correction: how far to trust the model's
        chance on the picks we bet on. That correction is what the strategies use.</>,
      verdict: 'info',
    },
  ]
  return <Guide items={items} />
}

export default function Training() {
  const queryClient = useQueryClient()
  const runs = useQuery({ queryKey: ['training', 'runs'], queryFn: api.trainingRuns, refetchInterval: refresh('live') })
  const list = runs.data ?? []
  const active = list.find(isActive)
  const [selected, setSelected] = useFollowActive(active?.id)  // follows a newly started run
  const runId = selected ?? active?.id ?? list[0]?.id ?? null

  const detail = useQuery({
    queryKey: ['training', 'run', runId],
    queryFn: () => api.trainingRun(runId!),
    enabled: runId !== null,
    refetchInterval: (q) => (isActive(q.state.data) ? refresh('training_live') : false),
  })
  const run = detail.data
  const log = useQuery({
    queryKey: ['training', 'log', runId],
    queryFn: () => api.trainingLog(runId!),
    enabled: runId !== null,
    refetchInterval: isActive(run) ? refresh('live') : false,
  })
  const logRef = useRef<HTMLPreElement>(null)
  useEffect(() => { if (logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight }, [log.data])
  const stop = useMutation({
    mutationFn: (id: number) => api.stopTraining(id),
    onSuccess: () => queryClient.invalidateQueries({ queryKey: ['training'] }),
  })

  return (
    <>
      <PageHeader
        title="Training"
        description="Train the machine-learning models and watch them learn. Scores are walk-forward backtests on real results."
        actions={
          <div className="flex items-center gap-2">
            <Badge tone="accent"><ShieldCheck className="mr-1 size-3.5" /> No odds as inputs</Badge>
            {active ? <Badge tone="warn">Run #{active.id} {active.status}</Badge> : <Badge>Idle</Badge>}
          </div>
        }
      />

      <TrainingGuide run={run ?? undefined} />

      <div className="grid gap-6 lg:grid-cols-5">
        <div className="space-y-6 lg:col-span-2">
          <NewRun disabled={Boolean(active)} />
          <ModelSettings />
          <Card>
            <CardHeader title="Runs" />
            {list.length === 0 ? (
              <EmptyState icon={<GraduationCap className="size-6" />} title="No training runs yet" body="Pick the models above, then Train." />
            ) : (
              <ul className="divide-y divide-zinc-100 dark:divide-zinc-800">
                {list.map((r) => (
                  <li key={r.id}>
                    <button onClick={() => setSelected(r.id)}
                      className={`flex w-full items-center gap-3 px-5 py-3 text-left text-sm hover:bg-zinc-50 dark:hover:bg-zinc-800/40 ${r.id === runId ? 'bg-zinc-50 dark:bg-zinc-800/40' : ''}`}>
                      <StatusDot tone={STATUS_TONE[r.status]} />
                      <div className="min-w-0 flex-1">
                        <div className="font-medium">#{r.id} · {r.models.map((m) => FAMILY[m] ?? m).join(' + ')}</div>
                        <div className="truncate text-xs text-zinc-500 dark:text-zinc-400">{r.status} · {duration(r)}{r.device ? ` · ${r.device}` : ''}</div>
                      </div>
                      {isActive(r) && (
                        <span role="button" onClick={(e) => { e.stopPropagation(); stop.mutate(r.id) }}
                              className="flex items-center gap-1 rounded-md border border-zinc-200 px-2 py-1 text-xs hover:bg-zinc-100 dark:border-zinc-700 dark:hover:bg-zinc-800">
                          <Square className="size-3" /> Stop
                        </span>
                      )}
                    </button>
                  </li>
                ))}
              </ul>
            )}
          </Card>
        </div>

        <div className="space-y-6 lg:col-span-3">
          {run ? <Progress run={run} /> : (
            <Card><EmptyState icon={<GraduationCap className="size-6" />} title="Nothing selected" body="Start a run or pick one from the list." /></Card>
          )}
          {run && (
            <Card>
              <CardHeader title="Log" />
              <pre ref={logRef} className="max-h-64 overflow-auto whitespace-pre-wrap break-words px-5 py-3 text-xs leading-relaxed text-zinc-600 dark:text-zinc-400">
                {(log.data?.lines ?? []).join('\n') || 'No output yet.'}
              </pre>
            </Card>
          )}
        </div>
      </div>

      {run && <Results run={run} />}
    </>
  )
}
