import { useQuery } from '@tanstack/react-query'
import {
  Activity, Bot, Brain, Bug, CalendarDays, FlaskConical, Database, GitMerge, GraduationCap, LayoutDashboard,
  Newspaper, Power, Receipt, ReceiptText, ScanSearch, ScrollText, Settings, Sparkles, Target, Users, Wallet,
} from 'lucide-react'
import type { ComponentType } from 'react'
import { NavLink, Navigate, Route, Routes, useLocation } from 'react-router-dom'
import { ErrorBoundary } from './components/ErrorBoundary'
import { GUIDE_RAIL_ID } from './components/Guide'
import { StatusDot } from './components/ui'
import { api } from './lib/api'
import ApiFootballData from './pages/ApiFootballData'
import Autopilot from './pages/Autopilot'
import BetSlips from './pages/BetSlips'
import DataSources from './pages/DataSources'
import ForwardTest from './pages/ForwardTest'
import IdentityReview from './pages/IdentityReview'
import Ledger from './pages/Ledger'
import LiveAnalysis from './pages/LiveAnalysis'
import Logs from './pages/Logs'
import Matches from './pages/Matches'
import Models from './pages/Models'
import Scraper from './pages/Scraper'
import SettingsPage from './pages/Settings'
import Stake from './pages/Stake'
import TeamNews from './pages/TeamNews'
import Training from './pages/Training'
import Overview from './pages/Overview'
import Patterns from './pages/Patterns'
import Players from './pages/Players'
import Results from './pages/Results'
import Placeholder from './pages/Placeholder'
import ValueBets from './pages/ValueBets'
import { refresh } from './lib/settings'

type NavItem = {
  to: string
  label: string
  icon: ComponentType<{ className?: string }>
  phase?: number
  blurb?: string
}

const NAV: { section: string; items: NavItem[] }[] = [
  {
    section: 'Betting',
    items: [
      { to: '/', label: 'Overview', icon: LayoutDashboard },
      { to: '/live', label: 'Live analysis', icon: Activity },
      { to: '/slips', label: 'Bet slips', icon: ReceiptText },
      { to: '/autopilot', label: 'Autopilot', icon: Bot },
      { to: '/matches', label: 'Matches', icon: CalendarDays },
      { to: '/value', label: 'Value bets', icon: Sparkles },
      { to: '/ledger', label: 'Bet ledger', icon: Receipt },
      { to: '/results', label: 'Results', icon: Target },
      { to: '/stake', label: 'Stake', icon: Wallet },
    ],
  },
  {
    section: 'Analysis',
    items: [
      { to: '/models', label: 'Models', icon: Brain },
      { to: '/forward', label: 'Forward test', icon: FlaskConical },
      { to: '/patterns', label: 'Patterns', icon: ScanSearch },
      { to: '/training', label: 'Training', icon: GraduationCap },
      { to: '/players', label: 'Players', icon: Users },
      { to: '/news', label: 'Team news', icon: Newspaper },
    ],
  },
  {
    section: 'System',
    items: [
      { to: '/sources', label: 'Data sources', icon: Database },
      { to: '/scraper', label: 'Scraper', icon: Bug },
      { to: '/identity', label: 'Identity review', icon: GitMerge },
      { to: '/logs', label: 'Logs', icon: ScrollText },
      { to: '/settings', label: 'Settings', icon: Settings },
    ],
  },
]

function Sidebar() {
  const health = useQuery({ queryKey: ['health'], queryFn: api.health })
  const summary = useQuery({ queryKey: ['summary'], queryFn: api.summary })
  const reviewCount = summary.data?.identity_review ?? 0
  const stake = useQuery({ queryKey: ['stake', 'status'], queryFn: api.stakeStatus, refetchInterval: refresh('medium') })
  const dbTone = health.isError ? 'bad' : health.data?.database.ok ? 'ok' : health.isLoading ? 'off' : 'bad'
  const dbLabel = health.isError
    ? 'API offline'
    : health.data?.database.ok
      ? 'API and database OK'
      : health.isLoading
        ? 'Connecting…'
        : 'Database offline'

  return (
    <aside className="sticky top-0 flex h-screen w-58 shrink-0 flex-col border-r border-zinc-800 bg-zinc-950 px-3 py-5">
      <div className="mb-7 flex items-center gap-2.5 px-2">
        <img src="/favicon.svg" alt="" className="size-6" />
        <span className="text-[15px] font-semibold tracking-[-0.01em] text-zinc-50">SportsAnalyzer</span>
      </div>

      <nav className="-mx-1 flex-1 space-y-5 overflow-y-auto px-1">
        {NAV.map(({ section, items }) => (
          <div key={section}>
            <div className="mb-1 px-2 text-xs font-medium text-zinc-500">
              {section}
            </div>
            <ul className="space-y-0.5">
              {items.map(({ to, label, icon: Icon, phase }) => (
                <li key={to}>
                  <NavLink
                    to={to}
                    end={to === '/'}
                    className={({ isActive }) =>
                      `flex items-center gap-2.5 rounded-md px-2 py-[5px] text-[13.5px] transition-colors [&.active>svg]:text-accent ${
                        isActive
                          ? 'bg-zinc-800/80 font-medium text-zinc-50'
                          : 'text-zinc-400 hover:bg-zinc-900 hover:text-zinc-100'
                      }`
                    }
                  >
                    <Icon className="size-4 shrink-0" />
                    <span className="flex-1">{label}</span>
                    {phase && <span className="text-[11px] text-zinc-600">P{phase}</span>}
                    {to === '/identity' && reviewCount > 0 && (
                      <span className="tabular rounded-md bg-amber-400/10 px-1.5 text-[11px] font-medium text-amber-300">{reviewCount}</span>
                    )}
                  </NavLink>
                </li>
              ))}
            </ul>
          </div>
        ))}
      </nav>

      <div className="mt-4 space-y-2.5 border-t border-zinc-800 px-2 pt-4">
        <div className="flex items-center gap-2 text-xs text-zinc-400">
          <StatusDot tone={dbTone} /> {dbLabel}
        </div>
        <div className="flex items-center gap-2 text-xs text-zinc-400">
          <StatusDot tone={stake.data?.helper.connected ? 'ok' : 'bad'} />
          {stake.data?.helper.connected ? 'Stake helper connected' : 'Stake helper offline'}
        </div>
        <NavLink
          to="/stake"
          className={`!mt-4 flex w-full items-center justify-center gap-2 rounded-md border px-3 py-1.5 text-xs font-medium transition-colors ${
            stake.data?.execution_enabled
              ? 'border-amber-400/30 bg-amber-400/10 text-amber-300 hover:bg-amber-400/15'
              : 'border-zinc-800 text-zinc-400 hover:bg-zinc-900 hover:text-zinc-200'
          }`}
        >
          <Power className="size-3.5" /> {stake.data?.execution_enabled ? 'Stake execution ON' : 'Stake execution off'}
        </NavLink>
      </div>
    </aside>
  )
}

export default function App() {
  const placeholders = NAV.flatMap((s) => s.items).filter((i) => i.phase)
  const { pathname } = useLocation()
  return (
    <div className="flex min-h-screen">
      <Sidebar />
      <main className="flex min-w-0 flex-1 justify-center gap-8 px-10 pb-12 pt-7">
        <div className="w-full min-w-0 max-w-7xl">
          {/* One boundary per page: a page that throws shows its error here, the sidebar and other pages keep working */}
          <ErrorBoundary key={pathname} page={pathname}>
          <Routes>
            <Route path="/" element={<Overview />} />
            <Route path="/live" element={<LiveAnalysis />} />
            <Route path="/slips" element={<BetSlips />} />
            <Route path="/autopilot" element={<Autopilot />} />
            <Route path="/sources" element={<DataSources />} />
            <Route path="/sources/api-football" element={<ApiFootballData />} />
            <Route path="/matches" element={<Matches />} />
            <Route path="/value" element={<ValueBets />} />
            <Route path="/models" element={<Models />} />
            <Route path="/forward" element={<ForwardTest />} />
            <Route path="/patterns" element={<Patterns />} />
            <Route path="/training" element={<Training />} />
            <Route path="/players" element={<Players />} />
            <Route path="/news" element={<TeamNews />} />
            <Route path="/settings" element={<SettingsPage />} />
            <Route path="/scraper" element={<Scraper />} />
            <Route path="/stake" element={<Stake />} />
            <Route path="/ledger" element={<Ledger />} />
            <Route path="/results" element={<Results />} />
            <Route path="/strategies" element={<Navigate to="/" replace />} />
            <Route path="/identity" element={<IdentityReview />} />
            <Route path="/logs" element={<Logs />} />
            {placeholders.map((item) => (
              <Route
                key={item.to}
                path={item.to}
                element={
                  <Placeholder
                    title={item.label}
                    icon={<item.icon className="size-6" />}
                    phase={item.phase!}
                    blurb={item.blurb!}
                  />
                }
              />
            ))}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
          </ErrorBoundary>
        </div>
        {/* Plain-English guide column (filled by <Guide> on each page), only on very wide screens */}
        <aside id={GUIDE_RAIL_ID} className="sticky top-7 hidden h-fit max-h-[calc(100vh-3.5rem)] w-80 shrink-0 overflow-y-auto 2xl:block 2xl:empty:hidden" />
      </main>
    </div>
  )
}
