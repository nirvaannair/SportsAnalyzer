import { useMutation } from '@tanstack/react-query'
import { OctagonX } from 'lucide-react'
import { useEffect, useState } from 'react'
import { createPortal } from 'react-dom'
import { api } from '../lib/api'

const START_AGAIN = 'double-click the SportsAnalyzer shortcut on your desktop. It starts Docker Desktop, the database, the API and this dashboard again, and opens this page.'

/** "Stop everything" (owner, 2026-12-11): the app, its automation, training, the Stake helper's work, the log window,
 *  the database and Docker Desktop. A confirmation says what stops and how to start again; afterwards the page says
 *  it is stopped (the dashboard server itself is gone, the page stays in the browser). Both are drawn on the page's
 *  body: inside the sticky sidebar they would sit under the page's own layers. */
export default function StopButton() {
  const [asking, setAsking] = useState(false)
  const stop = useMutation({ mutationFn: api.stopEverything })

  useEffect(() => {
    if (!asking || stop.isPending) return
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setAsking(false) }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [asking, stop.isPending])

  if (stop.isSuccess) {
    return createPortal(
      <div role="alertdialog" aria-modal="true" aria-label="SportsAnalyzer is stopping"
        className="fixed inset-0 z-50 flex items-center justify-center bg-zinc-950/95 p-6">
        <div className="max-w-md space-y-3 text-sm text-zinc-300">
          <h2 className="text-lg font-semibold text-zinc-50">SportsAnalyzer is stopping</h2>
          <p>The app windows close in a few seconds; Docker Desktop can take a minute. Nothing starts again by itself
            (until your next Windows log-on, if start-up at log-on is installed).</p>
          {stop.data.unfinished_orders > 0 && (
            <p className="text-amber-300">{stop.data.unfinished_orders} Stake bet(s) were still being placed. They are matched
              against your Stake bets when the app starts again, and never sent twice.</p>
          )}
          <p><span className="font-medium text-zinc-50">To start again:</span> {START_AGAIN}</p>
          <p className="text-xs text-zinc-500">You can close this tab.</p>
        </div>
      </div>,
      document.body,
    )
  }

  return (
    <>
      <button onClick={() => { stop.reset(); setAsking(true) }}
        className="flex w-full items-center justify-center gap-2 rounded-md border border-zinc-800 px-3 py-1.5 text-xs font-medium text-zinc-400 transition-colors hover:border-rose-500/40 hover:bg-rose-500/10 hover:text-rose-300">
        <OctagonX className="size-3.5" /> Stop everything
      </button>
      {asking && createPortal(
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-6"
          onClick={() => { if (!stop.isPending) setAsking(false) }}>
          <div role="dialog" aria-modal="true" aria-labelledby="stop-title" onClick={(e) => e.stopPropagation()}
            className="w-full max-w-lg space-y-3 rounded-xl border border-zinc-800 bg-zinc-900 p-5 text-sm text-zinc-300 shadow-2xl">
            <h2 id="stop-title" className="text-base font-semibold text-zinc-50">Stop everything?</h2>
            <p>This stops all of SportsAnalyzer on this laptop:</p>
            <ul className="list-disc space-y-1 pl-5">
              <li>this dashboard and the API (the page stops working)</li>
              <li>the automation: no new slips, no settling, no data collection or scraping</li>
              <li>any model training run (it starts again by itself after the next start)</li>
              <li>the Stake helper's work: it gets no new bets; a bet it is placing right now may finish first</li>
              <li>the log window, the database and Docker Desktop</li>
            </ul>
            <p>Nothing starts again by itself. Bets already on Stake stay there and are settled when the app runs again.</p>
            <p><span className="font-medium text-zinc-50">To start again:</span> {START_AGAIN}</p>
            {stop.isError && <p className="text-rose-400">{(stop.error as Error).message}</p>}
            <div className="flex justify-end gap-2 pt-2">
              <button autoFocus onClick={() => setAsking(false)} disabled={stop.isPending}
                className="rounded-md border border-zinc-700 px-3 py-1.5 text-xs font-medium text-zinc-200 hover:bg-zinc-800 disabled:opacity-40">
                Cancel, keep running
              </button>
              <button onClick={() => stop.mutate()} disabled={stop.isPending}
                className="rounded-md bg-rose-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-rose-500 disabled:opacity-60">
                {stop.isPending ? 'Stopping… (waiting for the Stake helper)' : 'Yes, stop everything'}
              </button>
            </div>
          </div>
        </div>,
        document.body,
      )}
    </>
  )
}
