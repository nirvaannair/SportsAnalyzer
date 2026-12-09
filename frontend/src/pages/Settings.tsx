import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { RotateCcw, Save } from 'lucide-react'
import { useState } from 'react'
import { Guide } from '../components/Guide'
import { Badge, Card, CardHeader, PageHeader } from '../components/ui'
import { api } from '../lib/api'
import { replaceSettings } from '../lib/settings'

type Tree = Record<string, unknown>
const isTree = (v: unknown): v is Tree => v !== null && typeof v === 'object' && !Array.isArray(v)
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b)
const control = 'w-full rounded-md border bg-zinc-900 px-2 py-1 text-sm transition-colors focus:outline-none'
const tone = (bad: boolean) => (bad ? 'border-rose-500/70 focus:border-rose-400' : 'border-zinc-800 focus:border-zinc-600')

/**
 * Only what differs from `saved`, so a save never freezes the section's other defaults (code review, section 7):
 * groups are compared key by key; a list or a single value is sent whole when it changed.
 */
function changes(draft: unknown, saved: unknown): unknown {
  if (!isTree(draft) || !isTree(saved)) return same(draft, saved) ? undefined : draft
  const out: Tree = {}
  for (const [key, value] of Object.entries(draft)) {
    const diff = changes(value, saved[key])
    if (diff !== undefined) out[key] = diff
  }
  return Object.keys(out).length ? out : undefined
}

/**
 * One value: number, text, true/false, or a list/table shown as JSON. What is typed stays on screen; the setting
 * changes only when it reads as a valid value, and `onValid(false)` blocks Save until it does.
 */
function Field({ value, onChange, onValid }: {
  value: unknown; onChange: (v: unknown) => void; onValid: (ok: boolean) => void
}) {
  const shown = typeof value === 'number' ? String(value) : JSON.stringify(value, null, 1)
  // `typed` is kept only while `for` is still the value: a Reset, a save or a section switch shows the new value.
  const [typed, setTyped] = useState<{ text: string; for: unknown; problem: string | null } | null>(null)
  const mine = typed && same(typed.for, value) ? typed : null
  const text = mine?.text ?? shown
  const problem = mine?.problem ?? null

  const edit = (next: string, read: (t: string) => { ok: true; value: unknown } | { ok: false; problem: string }) => {
    const r = read(next)
    setTyped({ text: next, for: r.ok ? r.value : value, problem: r.ok ? null : r.problem })
    onValid(r.ok)
    if (r.ok) onChange(r.value)
  }

  if (typeof value === 'boolean') {
    return <input type="checkbox" checked={value} onChange={(e) => onChange(e.target.checked)} className="accent-accent" />
  }
  if (typeof value === 'string') {
    return <input value={value} onChange={(e) => onChange(e.target.value)} className={`${control} ${tone(false)}`} />
  }
  const message = problem && <p className="mt-1 text-xs text-rose-400">{problem}</p>
  if (typeof value === 'number') {
    return (
      <div>
        <input type="text" inputMode="decimal" value={text} aria-invalid={!!problem}
          className={`${control} ${tone(!!problem)} tabular max-w-40`}
          onChange={(e) => edit(e.target.value, (t) => {
            const n = Number(t.trim())
            return t.trim() === '' ? { ok: false, problem: 'Enter a number (an empty box is not 0).' }
              : Number.isFinite(n) ? { ok: true, value: n } : { ok: false, problem: `"${t.trim()}" is not a number.` }
          })} />
        {message}
      </div>
    )
  }
  return (
    <div>
      <textarea value={text} rows={Math.min(10, text.split('\n').length)} spellCheck={false} aria-invalid={!!problem}
        className={`${control} ${tone(!!problem)} font-mono text-xs`}
        onChange={(e) => edit(e.target.value, (t) => {
          try { return { ok: true, value: JSON.parse(t) } } catch { return { ok: false, problem: 'Not valid JSON yet: check the brackets, quotes and commas.' } }
        })} />
      {message}
    </div>
  )
}

/** File paths, web addresses, log masking and the pinned Stake bet request can't be changed here (the API refuses
 *  them): they are shown, not edited. */
const isLocked = (locked: string[], where: string) => locked.some((k) => where === k || where.startsWith(`${k}.`))

function Group({ path, value, defaults, onChange, onValid, locked }: {
  path: string; value: Tree; defaults: Tree
  onChange: (key: string, v: unknown) => void; onValid: (path: string, ok: boolean) => void; locked: string[]
}) {
  return (
    <dl className="divide-y divide-zinc-800">
      {Object.entries(value).map(([key, v]) => (
        isTree(v) && !Object.keys(v).every((k) => /^\d+$/.test(k)) && !isLocked(locked, `${path}.${key}`) ? (
          <div key={key} className="py-3">
            <div className="mb-1 text-xs font-medium text-zinc-500">{key.replaceAll('_', ' ')}</div>
            <div className="border-l border-zinc-800 pl-3">
              <Group path={`${path}.${key}`} value={v} defaults={(defaults[key] as Tree) ?? {}} onValid={onValid} locked={locked}
                     onChange={(k, nv) => onChange(key, { ...v, [k]: nv })} />
            </div>
          </div>
        ) : (
          <div key={key} className="grid grid-cols-1 items-start gap-2 py-2.5 sm:grid-cols-[minmax(0,14rem)_1fr]">
            <dt className="text-sm">
              <div className="flex items-center gap-1.5">
                {key.replaceAll('_', ' ')}
                {!same(v, defaults[key]) && <Badge tone="warn">changed</Badge>}
                {isLocked(locked, `${path}.${key}`) && <Badge>edit in settings.toml</Badge>}
              </div>
              <div className="font-mono text-[10px] text-zinc-500">{path}.{key}</div>
            </dt>
            <dd>{isLocked(locked, `${path}.${key}`)
              ? <pre className="overflow-x-auto whitespace-pre-wrap break-all font-mono text-xs text-zinc-400">{typeof v === 'string' ? v : JSON.stringify(v, null, 1)}</pre>
              : <Field value={v} onChange={(nv) => onChange(key, nv)} onValid={(ok) => onValid(`${path}.${key}`, ok)} />}</dd>
          </div>
        )
      ))}
    </dl>
  )
}

type Draft = { section: string; saved: unknown; value: unknown; invalid: string[] }

export default function Settings() {
  const queryClient = useQueryClient()
  const data = useQuery({ queryKey: ['settings'], queryFn: api.settings, refetchInterval: false })
  const [section, setSection] = useState<string | null>(null)
  const effective = data.data?.effective ?? {}
  const sections = Object.keys(effective)
  const current = section ?? sections[0] ?? null
  const saved = current ? effective[current] : undefined
  // Edits belong to one section as loaded: switching sections, saving or resetting starts again from the API's values.
  const [stored, setStored] = useState<Draft | null>(null)
  const live = (d: Draft | null): Draft | null => current === null ? null
    : d && d.section === current && d.saved === saved ? d
    : { section: current, saved, value: saved, invalid: [] }
  const draft = live(stored)
  // Functional updates: one keystroke can change both a value and its validity.
  const update = (change: (d: Draft) => Partial<Draft>) => setStored((prev) => {
    const d = live(prev)
    return d && { ...d, ...change(d) }
  })
  const setValid = (path: string, ok: boolean) => update((d) => ({
    invalid: ok ? d.invalid.filter((p) => p !== path) : d.invalid.includes(path) ? d.invalid : [...d.invalid, path],
  }))

  const onSaved = (fresh: Awaited<ReturnType<typeof api.settings>>) => {
    replaceSettings(fresh.effective)
    queryClient.setQueryData(['settings'], fresh)
    void queryClient.invalidateQueries()
  }
  const patch = draft ? changes(draft.value, saved) : undefined
  const save = useMutation({ mutationFn: () => api.saveSettings({ [current!]: patch }), onSuccess: onSaved })
  const reset = useMutation({ mutationFn: () => api.resetSettings(current!), onSuccess: onSaved })
  const invalid = draft?.invalid.length ?? 0
  const overridden = current && data.data?.overrides && current in data.data.overrides
  const needsRestart = current && data.data?.restart_sections.includes(current)
  const restartKeys = current ? (data.data?.restart_keys ?? []).filter((k) => k.startsWith(`${current}.`)) : []

  return (
    <>
      <PageHeader title="Settings" description="Every adjustable number, date, list and threshold the app uses. Nothing is fixed in the code." />
      <Guide items={[
        { title: 'Where these live', body: 'Defaults are in config/settings.toml. What you change here is saved to config/settings.local.json and overrides the defaults; "Reset" puts a section back. Only the values you change are saved, so the other defaults in the section keep following settings.toml.', verdict: 'info' },
        { title: 'When changes apply', body: 'Most settings apply straight away. Leagues and the API collector are read at start-up, so Stop and Start the app after changing them.', verdict: 'info' },
        { title: 'Not here on purpose', body: 'API keys and money limits stay in the .env file (personal and secret). Names (database columns, market names) are part of the program, not settings.', verdict: 'info' },
      ]} />
      <div className="grid gap-6 lg:grid-cols-4">
        <Card className="h-fit lg:col-span-1">
          <ul className="py-2">
            {sections.map((s) => (
              <li key={s}>
                <button onClick={() => setSection(s)}
                  className={`flex w-full items-center justify-between px-5 py-1.5 text-left text-sm transition-colors ${s === current ? 'bg-zinc-700/80 font-medium text-zinc-50' : 'text-zinc-300 hover:bg-zinc-800/60'}`}>
                  {s.replaceAll('_', ' ')}
                  {data.data?.overrides && s in data.data.overrides && <span className="size-1.5 rounded-full bg-amber-400" title="Changed from the default" />}
                </button>
              </li>
            ))}
          </ul>
        </Card>
        <Card className="lg:col-span-3">
          <CardHeader title={current ? current.replaceAll('_', ' ') : 'Loading…'} aside={
            <div className="flex items-center gap-2">
              {needsRestart && <Badge tone="warn">applies after restart</Badge>}
              {!needsRestart && restartKeys.length > 0 && <Badge tone="warn">{restartKeys.map((k) => k.slice(current!.length + 1)).join(', ')} applies after restart</Badge>}
              {invalid > 0 && <span className="text-xs text-rose-400">Fix {invalid === 1 ? 'the highlighted value' : `${invalid} highlighted values`} to save</span>}
              {overridden && (
                <button onClick={() => reset.mutate()} className="flex items-center gap-1 rounded-md border border-zinc-700 px-2 py-1 text-xs text-zinc-300 transition-colors hover:bg-zinc-800">
                  <RotateCcw className="size-3" /> Reset
                </button>
              )}
              <button onClick={() => save.mutate()} disabled={patch === undefined || invalid > 0 || save.isPending}
                className="flex items-center gap-1 rounded-md bg-accent px-2.5 py-1 text-xs font-medium text-accent-ink transition-colors hover:bg-accent-strong disabled:opacity-40">
                <Save className="size-3" /> Save
              </button>
            </div>
          } />
          {(save.error || reset.error) && <p className="px-5 pt-3 text-sm text-rose-400">{((save.error || reset.error) as Error).message}</p>}
          <div className="px-5 py-2">
            {current && draft && (isTree(draft.value) ? (
              <Group key={`${current}-${data.dataUpdatedAt}`} path={current} value={draft.value} defaults={(data.data?.defaults[current] as Tree) ?? {}} locked={data.data?.read_only ?? []}
                     onValid={setValid} onChange={(k, v) => update((d) => ({ value: { ...(d.value as Tree), [k]: v } }))} />
            ) : (
              <div className="py-3">
                <Field key={`${current}-${data.dataUpdatedAt}`} value={draft.value} onChange={(v) => update(() => ({ value: v }))} onValid={(ok) => setValid(current, ok)} />
              </div>
            ))}
          </div>
        </Card>
      </div>
    </>
  )
}
