import { AlertTriangle, RotateCcw } from 'lucide-react'
import { Component, useEffect, type ErrorInfo, type ReactNode } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { refresh } from '../lib/settings'

const LAST_RELOAD = 'sa-crash-reloaded-at'
const REPORTED = 'sa-crash-reported'

type Props = { children: ReactNode; page: string; whole?: boolean }
type State = { error: Error | null }

/**
 * Loads the page again while the crash message is on screen: at once, and if that doesn't help once a minute. Just after
 * the app updated itself, an open page has the new code but still the old settings, or the old API's answers (the API
 * may be restarting, or waiting for a training run to end first).
 */
function ReloadByItself() {
  useEffect(() => {
    const next = Number(sessionStorage.getItem(LAST_RELOAD) ?? 0) + refresh('minute')
    const timer = window.setTimeout(() => {
      sessionStorage.setItem(LAST_RELOAD, String(Date.now()))
      window.location.reload()
    }, Math.max(next - Date.now(), 0))
    return () => window.clearTimeout(timer)  // moved to another page, or "Try again"
  }, [])
  return null
}

/**
 * Catches a page that throws while drawing (for example a setting key missing from settings.toml), so one broken
 * page no longer blanks the whole dashboard (code review, section 7). The error goes to the app's log (Logs page,
 * part "dashboard"); App gives each page its own boundary, keyed by the address, so moving to another page starts fresh.
 */
export class ErrorBoundary extends Component<Props, State> {
  state: State = { error: null }

  static getDerivedStateFromError(error: Error): State {
    return { error }
  }

  componentDidCatch(error: Error, info: ErrorInfo) {
    const message = error.message || String(error)
    if (sessionStorage.getItem(REPORTED) !== message) {  // once, not again after every reload
      sessionStorage.setItem(REPORTED, message)
      api.reportDashboardError({
        message,
        page: this.props.page,
        stack: [error.stack, info.componentStack].filter(Boolean).join('\n'),
      }).catch(() => {})  // the API may be what is down; the page still shows the error
    }
  }

  render() {
    const { error } = this.state
    if (!error) return this.props.children
    const missingSetting = /^Setting ".+" is missing/.test(error.message)
    // The page-level boundary is replaced when the address changes; the whole-app one isn't, so it reloads instead.
    const go = (to: string, label: string) => {
      const style = 'rounded-md border border-zinc-700 px-3 py-1.5 text-xs text-zinc-300 transition-colors hover:bg-zinc-800'
      return this.props.whole ? <a href={to} className={style}>{label}</a> : <Link to={to} className={style}>{label}</Link>
    }
    const box = (
      <div role="alert" className="rounded-lg border border-zinc-800 bg-zinc-900">
        <ReloadByItself />
        <div className="flex items-start gap-3 px-5 py-4">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-rose-400" aria-hidden />
          <div className="min-w-0">
            <h2 className="text-sm font-semibold text-zinc-100">
              {this.props.whole ? "The dashboard couldn't be drawn" : "This page couldn't be drawn"}
            </h2>
            <p className="mt-1 break-words font-mono text-xs text-rose-300">{error.message || String(error)}</p>
            <p className="mt-2 max-w-[70ch] text-sm text-zinc-400">
              {missingSetting
                ? 'A setting this page needs is missing. This usually happens just after the app updated itself, until the page has loaded the new settings.'
                : 'Something on this page went wrong while drawing it.'}
              {' It tries again by itself every minute.'}
              {!this.props.whole && ' Every other page still works.'} The error is saved on the Logs page (part “dashboard”).
            </p>
          </div>
        </div>
        <div className="flex flex-wrap items-center gap-2 border-t border-zinc-800 px-5 py-3">
          <button type="button" onClick={() => (missingSetting ? window.location.reload() : this.setState({ error: null }))}
            className="flex items-center gap-1.5 rounded-md bg-accent px-3 py-1.5 text-xs font-medium text-accent-ink transition-colors hover:bg-accent-strong">
            <RotateCcw className="size-3.5" /> {missingSetting ? 'Reload page' : 'Try again'}
          </button>
          {missingSetting && go('/settings', 'Open Settings')}
          {go('/logs', 'Open Logs')}
        </div>
      </div>
    )
    return this.props.whole
      ? <div className="flex min-h-screen items-center justify-center bg-zinc-950 px-6"><div className="w-full max-w-2xl">{box}</div></div>
      : box
  }
}
