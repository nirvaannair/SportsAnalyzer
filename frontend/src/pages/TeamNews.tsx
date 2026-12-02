import { useQuery } from '@tanstack/react-query'
import { ExternalLink, Newspaper } from 'lucide-react'
import { useState } from 'react'
import { Guide, VerdictBadge } from '../components/Guide'
import { Card, CardHeader, EmptyState, PageHeader } from '../components/ui'
import { api } from '../lib/api'
import { defaultScope, leaguesInScope, refresh, setting, teamScopes } from '../lib/settings'

const control = 'rounded-lg border border-zinc-200 bg-white px-3 py-1.5 text-sm outline-none focus:border-zinc-400 dark:border-zinc-800 dark:bg-zinc-900'

function Mood({ value }: { value: number | null }) {
  if (value === null) return <span className="text-zinc-400">—</span>
  const up = setting<number>('news.mood_positive_above')
  const down = setting<number>('news.mood_negative_below')
  const verdict = value > up ? 'good' : value < down ? 'bad' : 'medium'
  const label = value > up ? 'Positive' : value < down ? 'Negative' : 'Mixed'
  return <span className="inline-flex items-center gap-2"><span className="tabular text-xs text-zinc-500">{value > 0 ? '+' : ''}{value.toFixed(2)}</span><VerdictBadge verdict={verdict} label={label} /></span>
}

function ago(iso: string) {
  const h = Math.round((Date.now() - new Date(iso).getTime()) / 3_600_000)
  return h < 1 ? 'just now' : h < 48 ? `${h} h ago` : `${Math.round(h / 24)} d ago`
}

export default function TeamNews() {
  const [league, setLeague] = useState('')
  const [team, setTeam] = useState<{ id: number; name: string } | null>(null)
  const [injuryOnly, setInjuryOnly] = useState(false)
  const [source, setSource] = useState('')
  const [scope, setScope] = useState(defaultScope())
  const [showSources, setShowSources] = useState(false)
  const sources = useQuery({ queryKey: ['news', 'sources'], queryFn: api.newsSources, refetchInterval: refresh('minute') })
  const mood = useQuery({ queryKey: ['news', 'teams', league, scope], queryFn: () => api.newsTeams(league, scope), refetchInterval: refresh('minute') })
  const articles = useQuery({
    queryKey: ['news', 'articles', league, team?.id, injuryOnly, source, scope],
    queryFn: () => api.newsArticles({ league, team_id: team?.id, injury: injuryOnly || undefined, source, scope }),
    refetchInterval: refresh('minute'),
  })
  const total = mood.data?.total_articles ?? 0
  const since = mood.data?.collecting_since
  const sourceList = sources.data?.sources ?? []
  const active = sourceList.filter((s) => s.recent > 0).length
  const espnShare = (() => {
    const recent = sourceList.reduce((n, s) => n + s.recent, 0)
    const espn = sourceList.find((s) => s.source === 'espn')?.recent ?? 0
    return recent ? espn / recent : 0
  })()

  return (
    <>
      <PageHeader title="Team news" description="Football news for the tracked leagues, read automatically: good or bad news for each team, and injuries." />
      <Guide items={[
        {
          title: `News mood (last ${setting<number>('news.feature_days')} days)`,
          body: 'Every headline and summary is scored from −1 (bad news: defeats, crisis, injuries, sackings) to +1 (good news: wins, players returning, winning runs). A team\'s mood is the average over its articles this week; stories about two clubs count half for each.',
          verdict: 'info',
        },
        {
          title: 'Injury stories',
          body: 'Articles that mention injuries, players ruled out or fitness doubts for that team this week. A key player ruled out matters more than the mood score.',
          verdict: 'info',
        },
        {
          title: 'Does this feed the predictions?',
          body: `Yes, as "news features" you can switch on per training run (Training page). The models can only learn from news once there is history to compare against results: ${total.toLocaleString('en-IN')} articles so far${since ? `, the oldest from ${new Date(since).toLocaleDateString('en-IN', { dateStyle: 'medium' })}` : ''}. Give it a few weeks of hourly collection, then compare a run with and without news.`,
          verdict: total > setting<number>('verdicts.news_enough') ? 'good' : 'medium',
          verdictLabel: total > setting<number>('verdicts.news_enough') ? 'Enough history' : 'Building history',
        },
        {
          title: 'Where the news comes from',
          body: `${sourceList.length} sources of five kinds: news outlets (BBC, Guardian, Sky, El Mundo, Gazzetta, kicker, L'Équipe...), local papers, club fan sites and blogs (SB Nation, Arseblog, This Is Anfield, MilanNews...), general football blogs and fantasy/team-news sites, in English, Spanish, Italian, German and French. ${active} gave articles in the last ${sources.data?.days ?? setting<number>('news.feature_days')} days; ESPN is ${Math.round(espnShare * 100)}% of them. To avoid bias, a team's mood is balanced: no source counts more than ${setting<number>('news.balance.max_articles_per_source')} articles' worth, and fan sites and blogs count less (they lean towards their club). For injuries and returns every kind counts the same.`,
          verdict: active >= 2 && espnShare < 0.5 ? 'good' : 'medium',
          verdictLabel: espnShare < 0.5 ? 'Many sources' : 'Mostly ESPN',
        },
        {
          title: 'How the scoring works',
          body: `A transparent football word list (no black box, editable in Settings → news.words): "thrash", "unbeaten", "returns" count as good; "slump", "sacked", "ruled out" as bad; the headline counts ${setting<number>('news.headline_weight')}×. Betting talk is ignored. Hover a headline to see the words it found.`,
          verdict: 'info',
        },
      ]} />

      <Card className="mb-6">
        <CardHeader title={`Sources · last ${sources.data?.days ?? setting<number>('news.feature_days')} days`} aside={
          <button onClick={() => setShowSources(!showSources)} className="text-xs text-zinc-500 hover:underline">
            {showSources ? 'Hide' : `Show all ${sourceList.length}`}
          </button>
        } />
        <div className="flex flex-wrap gap-2 px-5 pb-4">
          {[...sourceList].sort((a, b) => b.recent - a.recent).filter((s) => showSources || s.recent > 0).map((s) => (
            <button key={s.source} onClick={() => setSource(source === s.source ? '' : s.source)}
              title={`${s.kind ? `${sources.data?.kinds[s.kind] ?? s.kind}${s.team ? ` (${s.team})` : ''} · ` : ''}${s.articles.toLocaleString('en-IN')} articles in total · ${s.linked_recent} recent ones linked to a team${s.latest ? ` · newest ${ago(s.latest)}` : ''}${s.configured ? '' : ' · no longer in settings'}`}
              className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1 text-xs ${source === s.source ? 'border-zinc-900 bg-zinc-900 text-white dark:border-zinc-100 dark:bg-zinc-100 dark:text-zinc-900' : 'border-zinc-200 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-800/40'}`}>
              <span>{s.label}</span>
              {s.kind && s.kind !== 'news' && <span className="text-[10px] opacity-60">{sources.data?.kinds[s.kind] ?? s.kind}</span>}
              {s.language && s.language !== 'en' && <span className="uppercase text-[10px] opacity-60">{s.language}</span>}
              <span className="tabular font-medium">{s.recent.toLocaleString('en-IN')}</span>
            </button>
          ))}
          {sourceList.length === 0 && <span className="text-xs text-zinc-500">Loading…</span>}
        </div>
      </Card>

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select value={scope} onChange={(e) => { setScope(e.target.value); setLeague(''); setTeam(null) }} className={control} aria-label="Teams">
          {teamScopes().map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
        </select>
        <select value={league} onChange={(e) => { setLeague(e.target.value); setTeam(null) }} className={control} aria-label="League">
          <option value="">All leagues</option>
          {leaguesInScope(scope).map((l) => <option key={l.code} value={l.code}>{l.name}</option>)}
        </select>
        <span className="text-xs text-zinc-500">Clubs by the division they play in this season; team mood and news follow this filter.</span>
      </div>

      <div className="grid gap-6 lg:grid-cols-5">
        <Card className="lg:col-span-2">
          <CardHeader title={`Team mood · last ${setting<number>('news.feature_days')} days`} />
          {mood.data && mood.data.teams.length === 0 ? (
            <EmptyState icon={<Newspaper className="size-6" />} title="No news yet" body="The news scraper runs every hour; check back soon." />
          ) : (
            <ul className="max-h-[640px] divide-y divide-zinc-100 overflow-y-auto dark:divide-zinc-800">
              {(mood.data?.teams ?? []).map((t) => (
                <li key={t.team_id}>
                  <button onClick={() => setTeam(team?.id === t.team_id ? null : { id: t.team_id, name: t.team })}
                    className={`flex w-full items-center gap-3 px-5 py-2.5 text-left text-sm hover:bg-zinc-50 dark:hover:bg-zinc-800/40 ${team?.id === t.team_id ? 'bg-zinc-50 dark:bg-zinc-800/40' : ''}`}>
                    <div className="min-w-0 flex-1">
                      <div className="truncate font-medium">{t.team}</div>
                      <div className="text-xs text-zinc-500 dark:text-zinc-400">
                        {t.articles} articles · {t.sources} {t.sources === 1 ? 'source' : 'sources'}{t.injury_stories > 0 ? ` · ${t.injury_stories.toFixed(1)} injury stories` : ''}
                      </div>
                    </div>
                    <Mood value={t.sentiment} />
                  </button>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card className="lg:col-span-3">
          <CardHeader title={`${team ? `News · ${team.name}` : 'Latest news'}${source ? ` · ${sourceList.find((s) => s.source === source)?.label ?? source}` : ''}`} aside={
            <label className="flex items-center gap-1.5 text-xs text-zinc-500">
              <input type="checkbox" checked={injuryOnly} onChange={(e) => setInjuryOnly(e.target.checked)} className="accent-zinc-900 dark:accent-zinc-100" />
              Injuries only
            </label>
          } />
          <ul className="max-h-[640px] divide-y divide-zinc-100 overflow-y-auto dark:divide-zinc-800">
            {(articles.data ?? []).map((a) => (
              <li key={a.id} className="px-5 py-3">
                <div className="flex items-start gap-3">
                  <div className="min-w-0 flex-1">
                    <div className="text-sm font-medium" title={[...a.signals.positive.map((w) => `+ ${w}`), ...a.signals.negative.map((w) => `− ${w}`)].join(', ') || 'No scoring words'}>
                      {a.headline}
                    </div>
                    {a.summary && <p className="mt-0.5 line-clamp-2 text-xs text-zinc-500 dark:text-zinc-400">{a.summary}</p>}
                    <div className="mt-1 flex flex-wrap items-center gap-1.5 text-[11px] text-zinc-500">
                      <span>{ago(a.published_at)}{a.league ? ` · ${a.league}` : ''}</span>
                      <span className="rounded border border-zinc-200 px-1.5 py-0.5 dark:border-zinc-700">{a.source_label}</span>
                      {a.teams.map((t) => <span key={t.name} className="rounded bg-zinc-100 px-1.5 py-0.5 dark:bg-zinc-800">{t.name}</span>)}
                      {a.players.filter((p) => p.status).map((p) => (
                        <span key={p.id} className={`rounded px-1.5 py-0.5 ${p.status === 'out' ? 'bg-rose-100 text-rose-800 dark:bg-rose-950 dark:text-rose-300' : p.status === 'doubt' ? 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-300' : 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300'}`}>
                          {p.name} {p.status === 'doubt' ? 'doubtful' : p.status}
                        </span>
                      ))}
                      {a.injury && <VerdictBadge verdict="bad" label="Injury" />}
                      {a.url && <a href={a.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 hover:underline">Read <ExternalLink className="size-3" /></a>}
                    </div>
                  </div>
                  <Mood value={a.sentiment} />
                </div>
              </li>
            ))}
            {articles.data?.length === 0 && <li className="px-5 py-8 text-center text-sm text-zinc-500">No articles match.</li>}
          </ul>
        </Card>
      </div>
    </>
  )
}
