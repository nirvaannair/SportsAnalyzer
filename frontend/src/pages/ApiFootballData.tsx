import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, RefreshCw } from 'lucide-react'
import { useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { Guide } from '../components/Guide'
import { Badge, Card, CardHeader, PageHeader, Stat } from '../components/ui'
import { api, type AfCoverage, type AfCoverageSeason } from '../lib/api'
import { refresh, setting } from '../lib/settings'

// What each column counts, and what it is a share of.
type Metric = { key: string; label: string; about: string; flag?: 'team_stats' | 'player_stats' | 'lineups' | 'injuries'
  value: (s: AfCoverageSeason) => number | undefined; of: (s: AfCoverageSeason) => number | undefined }
const METRICS: Metric[] = [
  { key: 'mapped', label: 'Linked to our matches', about: 'Finished API-Football fixtures matched to one of our matches (same teams, same day). Unlinked ones are play-offs we don\'t hold, or a team we couldn\'t match.',
    value: (s) => s.mapped, of: (s) => s.finished },
  { key: 'team_stats', label: 'Team stats', flag: 'team_stats', about: 'Shots, shots inside the box, possession, passes, corners... for both teams.',
    value: (s) => s.team_stats, of: (s) => s.finished },
  { key: 'xg', label: 'xG', flag: 'team_stats', about: 'Expected goals for both teams. API-Football has xG from 2022/23 (second divisions later).',
    value: (s) => s.xg, of: (s) => s.finished },
  { key: 'ratings', label: 'Player ratings', flag: 'player_stats', about: 'Every player\'s rating, minutes, goals, shots, passes, duels... in the match.',
    value: (s) => s.ratings, of: (s) => s.finished },
  { key: 'lineups', label: 'Full lineups', flag: 'lineups', about: 'Both starting XIs known (22 starters).',
    value: (s) => s.lineups, of: (s) => s.finished },
  { key: 'injuries', label: 'Injury lists', flag: 'injuries', about: 'Fixtures with at least one player listed out or doubtful beforehand (all fixtures, including upcoming ones).',
    value: (s) => s.injury_fixtures, of: (s) => s.fixtures },
]

const pct = (n: number | undefined, of: number | undefined) => (n === undefined || !of ? null : n / of)
// Rounded down, so a season one match short never reads "100%".
const pctText = (share: number) => `${share >= 1 ? 100 : Math.floor(share * 100)}%`

function tone(share: number | null) {
  if (share === null) return 'bg-zinc-50 text-zinc-400 dark:bg-zinc-800/40 dark:text-zinc-600'
  if (share >= setting<number>('ui.coverage.full_share')) return 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300'
  if (share > 0) return 'bg-amber-50 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300'
  return 'bg-zinc-100 text-zinc-500 dark:bg-zinc-800 dark:text-zinc-500'
}

function Cell({ s, m, compact }: { s: AfCoverageSeason | undefined; m: Metric; compact?: boolean }) {
  if (!s) return <td className="px-1 py-1"><div className={`rounded px-1.5 py-1 text-center text-[11px] ${tone(null)}`}>—</div></td>
  const n = m.value(s), of = m.of(s), share = pct(n, of)
  const offered = m.flag && s.provider ? s.provider[m.flag] : true
  const text = share === null ? '—' : compact ? pctText(share) : `${(n ?? 0).toLocaleString('en-IN')}`
  const title = `${s.label} · ${m.label}: ${(n ?? 0).toLocaleString('en-IN')} of ${(of ?? 0).toLocaleString('en-IN')}` +
    (offered ? '' : ' · API-Football says it has none for this season')
  return (
    <td className="px-1 py-1">
      <div title={title} className={`tabular rounded px-1.5 py-1 text-center text-[11px] ${tone(share)}`}>
        {text}{!compact && share !== null && share < 1 && <span className="opacity-70"> · {pctText(share)}</span>}
      </div>
    </td>
  )
}

function Matrix({ data, metric, setMetric, league, setLeague }: {
  data: AfCoverage; metric: Metric; setMetric: (k: string) => void; league: string; setLeague: (c: string) => void
}) {
  const seasons = [...new Set(data.seasons.map((s) => s.season))].sort((a, b) => a - b)
  const at = (code: string, season: number) => data.seasons.find((s) => s.league === code && s.season === season)
  return (
    <Card className="mb-6">
      <CardHeader title="Every league and season at a glance" aside={
        <div className="flex flex-wrap gap-1">
          {METRICS.map((m) => (
            <button key={m.key} onClick={() => setMetric(m.key)} title={m.about}
              className={`rounded-md px-2 py-0.5 text-xs ${m.key === metric.key ? 'bg-zinc-900 text-white dark:bg-zinc-100 dark:text-zinc-900' : 'text-zinc-500 hover:bg-zinc-100 dark:hover:bg-zinc-800'}`}>
              {m.label}
            </button>
          ))}
        </div>} />
      <div className="overflow-x-auto px-4 py-3">
        <table className="w-full text-xs">
          <thead>
            <tr className="text-zinc-500 dark:text-zinc-400">
              <th className="px-1 py-1 text-left font-medium">League</th>
              {seasons.map((y) => <th key={y} className="tabular px-1 py-1 font-medium">{`${String(y).slice(2)}/${String(y + 1).slice(2)}`}</th>)}
            </tr>
          </thead>
          <tbody>
            {data.leagues.map((lg) => (
              <tr key={lg.code} onClick={() => setLeague(lg.code)}
                  className={`cursor-pointer ${lg.code === league ? 'outline outline-1 outline-zinc-300 dark:outline-zinc-600' : ''}`}>
                <td className="whitespace-nowrap px-1 py-1 font-medium">{lg.name}</td>
                {seasons.map((y) => <Cell key={y} s={at(lg.code, y)} m={metric} compact />)}
              </tr>
            ))}
          </tbody>
        </table>
        <p className="mt-2 text-xs text-zinc-500 dark:text-zinc-400">
          {metric.about} Green = complete, amber = part of the season, grey = none, "—" = API-Football has no such season.
          Click a league for its details below.
        </p>
      </div>
    </Card>
  )
}

function LeagueTable({ data, league }: { data: AfCoverage; league: string }) {
  const rows = data.seasons.filter((s) => s.league === league)
  const name = data.leagues.find((l) => l.code === league)?.name ?? league
  return (
    <Card className="mb-6">
      <CardHeader title={`${name}: season by season`} aside={<span className="text-xs text-zinc-500">counts of finished matches; hover a cell for details</span>} />
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="text-left text-xs uppercase tracking-wide text-zinc-500 dark:text-zinc-400">
              <th className="px-4 py-2 font-medium">Season</th>
              <th className="px-1 py-2 text-center font-medium" title="Our finished matches that have an API-Football fixture">Our matches covered</th>
              <th className="px-1 py-2 text-center font-medium">Finished</th>
              {METRICS.map((m) => <th key={m.key} title={m.about} className="px-1 py-2 text-center font-medium">{m.label}</th>)}
              <th className="px-3 py-2 text-center font-medium" title="Clubs of this season with coach history / squad / transfers collected">Coach · squad · transfers</th>
            </tr>
          </thead>
          <tbody className="divide-y divide-zinc-100 dark:divide-zinc-800">
            {rows.map((s) => {
              const ours = pct(s.ours_with_fixture, s.ours_finished)
              return (
                <tr key={s.season}>
                  <td className="tabular whitespace-nowrap px-4 py-1.5">{s.label}</td>
                  <td className="px-1 py-1"><div className={`tabular rounded px-1.5 py-1 text-center text-[11px] ${tone(ours)}`}
                    title={`${s.ours_with_fixture ?? 0} of our ${s.ours_finished ?? 0} finished matches`}>
                    {s.ours_finished ? `${s.ours_with_fixture ?? 0} / ${s.ours_finished}` : '—'}</div></td>
                  <td className="tabular px-1 py-1 text-center text-xs text-zinc-500">{s.finished?.toLocaleString('en-IN') ?? '—'}</td>
                  {METRICS.map((m) => <Cell key={m.key} s={s} m={m} />)}
                  <td className="tabular px-3 py-1 text-center text-xs text-zinc-500">
                    {s.clubs ? `${s.clubs.coaches} · ${s.clubs.squads} · ${s.clubs.transfers} of ${s.clubs.clubs}` : '—'}
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
    </Card>
  )
}

function Issues({ data }: { data: AfCoverage }) {
  const i = data.issues
  return (
    <Card className="mb-6">
      <CardHeader title="Is it landing on the right teams?" />
      <ul className="divide-y divide-zinc-100 text-sm dark:divide-zinc-800">
        <li className="flex items-start gap-3 px-5 py-2.5">
          <Badge tone={i.matches_mapped_twice || i.teams_mapped_twice ? 'bad' : 'accent'}>{i.matches_mapped_twice || i.teams_mapped_twice ? 'Problem' : 'OK'}</Badge>
          <span>Duplicates: {i.matches_mapped_twice} of our matches linked to two API-Football fixtures, {i.teams_mapped_twice} of our teams linked to two API-Football clubs.</span>
        </li>
        <li className="flex items-start gap-3 px-5 py-2.5">
          <Badge tone={i.split_teams.length ? 'warn' : 'accent'}>{i.split_teams.length ? 'Being fixed' : 'OK'}</Badge>
          <span>
            {i.split_teams.length
              ? <>One club stored as two teams of ours (football-data.co.uk renamed it between seasons): {i.split_teams.map((p) => `"${p.drop_name}" is "${p.keep_name}" (${p.votes} matches agree)`).join('; ')}. The collector merges them by itself at its next fixture-list refresh.</>
              : 'No club is split into two teams of ours.'}
          </span>
        </li>
        <li className="flex items-start gap-3 px-5 py-2.5">
          <Badge tone={i.unmapped_teams.length ? 'warn' : 'accent'}>{i.unmapped_teams.length ? `${i.unmapped_teams.length} teams` : 'OK'}</Badge>
          <span>
            Our teams with no API-Football club{i.unmapped_teams.length ? ': ' : '.'}
            {i.unmapped_teams.map((t) => `${t.name} (${t.leagues}, ${t.matches} matches, ${t.first.slice(0, 4)}–${t.last.slice(0, 4)})`).join(', ')}
            {i.unmapped_teams.length > 0 && <span className="text-zinc-500"> · usually clubs that only played in a season API-Football doesn't have (2015/16 second divisions).</span>}
          </span>
        </li>
        <li className="flex items-start gap-3 px-5 py-2.5">
          <Badge tone="neutral">{i.provider_teams_not_mapped.length}</Badge>
          <span>
            API-Football clubs not linked to ours{i.provider_teams_not_mapped.length ? ': ' : '.'}
            {i.provider_teams_not_mapped.map((t) => `${t.provider_label} (${t.seen_in ?? '?'})`).join(', ')}
            {i.provider_teams_not_mapped.length > 0 && <span className="text-zinc-500"> · third-division sides from promotion/relegation play-offs, which we don't track.</span>}
          </span>
        </li>
      </ul>
    </Card>
  )
}

export default function ApiFootballData() {
  const queryClient = useQueryClient()
  const coverage = useQuery({ queryKey: ['af-coverage'], queryFn: () => api.afCoverage(), refetchInterval: refresh('minute') })
  const [metricKey, setMetric] = useState('xg')
  const [league, setLeague] = useState<string | null>(null)
  const data = coverage.data
  const metric = METRICS.find((m) => m.key === metricKey) ?? METRICS[0]
  const sums = useMemo(() => {
    const s = data?.seasons ?? []
    const add = (f: (x: AfCoverageSeason) => number | undefined) => s.reduce((t, x) => t + (f(x) ?? 0), 0)
    return { finished: add((x) => x.finished), ratings: add((x) => x.ratings), xg: add((x) => x.xg),
             lineups: add((x) => x.lineups), injuries: add((x) => x.injury_entries), seasons: s.length }
  }, [data])
  const current = league ?? data?.leagues[0]?.code ?? ''

  return (
    <>
      <PageHeader title="What API-Football has collected"
        description="Per league and season: fixtures, team stats, xG, player ratings, lineups, injuries and clubs, and whether they are linked to our matches."
        actions={
          <div className="flex items-center gap-3 text-xs">
            <Link to="/sources" className="inline-flex items-center gap-1 text-zinc-500 hover:underline"><ArrowLeft className="size-3" /> Data sources</Link>
            <button onClick={async () => { queryClient.setQueryData(['af-coverage'], await api.afCoverage(true)) }}
              className="inline-flex items-center gap-1 rounded-md border border-zinc-200 px-2 py-1 hover:bg-zinc-50 dark:border-zinc-800 dark:hover:bg-zinc-800">
              <RefreshCw className="size-3" /> Count again
            </button>
          </div>} />
      <Guide items={[
        { title: 'What this page counts', body: 'The Data sources card counts requests. This page counts the data those requests brought: for every league and season, how many finished matches have each kind of detail. It is counted straight from the database, so it shows what the models can actually use.', verdict: 'info' },
        { title: 'Green, amber, grey', body: 'Green: (almost) every finished match of that season has it. Amber: part of the season. Grey: none. Hover any cell for the exact numbers and whether API-Football says it holds that data at all. Some gaps are API-Football\'s own: xG only exists from 2022/23, and some second divisions have no injury lists or no player stats in early seasons.', verdict: 'info' },
        { title: 'Is the data right?', body: 'Checked on 2026-12-05 against real matches (e.g. Man City 3-1 West Ham on 19 May 2024: score, both starting XIs, Foden 2 goals and the xG all match). The card "Is it landing on the right teams?" lists anything that could put data on the wrong team.', verdict: !data ? 'info' : data.issues.matches_mapped_twice || data.issues.teams_mapped_twice ? 'bad' : 'good',
          verdictLabel: !data ? 'Counting' : data.issues.matches_mapped_twice || data.issues.teams_mapped_twice ? 'Duplicates found' : 'No duplicates' },
        { title: 'How the models use it', body: 'Training tests each kind of input on held-out seasons and keeps it only if predictions get better: match stats form, xG form, player ratings, missing key players, coach, injuries. See the Training page, "Which data helped".', verdict: 'info' },
      ]} />
      {coverage.isError && <p className="mb-6 text-sm text-rose-600">Could not reach the API. Is the backend running on port 8000?</p>}
      {!data ? <p className="text-sm text-zinc-500">Counting…</p> : (
        <>
          <div className="mb-6 grid grid-cols-2 gap-4 lg:grid-cols-6">
            <Stat label="League seasons" value={sums.seasons.toLocaleString('en-IN')} />
            <Stat label="Finished matches" value={sums.finished.toLocaleString('en-IN')} />
            <Stat label="With player ratings" value={sums.ratings.toLocaleString('en-IN')} />
            <Stat label="With xG" value={sums.xg.toLocaleString('en-IN')} />
            <Stat label="Player-match rows" value={data.totals.player_rows.toLocaleString('en-IN')} hint={`${data.totals.players.toLocaleString('en-IN')} players`} />
            <Stat label="Injury entries" value={sums.injuries.toLocaleString('en-IN')} hint={`+ ${data.totals.sidelined.toLocaleString('en-IN')} injury-history entries of ${data.totals.squad_players.toLocaleString('en-IN')} squad players`} />
          </div>
          <Matrix data={data} metric={metric} setMetric={setMetric} league={current} setLeague={setLeague} />
          <LeagueTable data={data} league={current} />
          <Issues data={data} />
          <p className="text-xs text-zinc-500 dark:text-zinc-400">
            Counted {new Date(data.checked_at).toLocaleString('en-IN')} from {data.totals.answers.toLocaleString('en-IN')} stored API-Football answers.
          </p>
        </>
      )}
    </>
  )
}
