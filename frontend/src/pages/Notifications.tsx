import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { AlertTriangle, Bell, ChevronRight } from 'lucide-react'
import { useEffect, useRef } from 'react'
import { Link } from 'react-router-dom'
import { Card, EmptyState, PageHeader } from '../components/ui'
import { api, type AppNotification } from '../lib/api'
import { refresh } from '../lib/settings'

const when = (iso: string) =>
  new Date(iso).toLocaleString('en-IN', { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

function Line({ note }: { note: AppNotification }) {
  const open = !note.done_at
  return (
    <li>
      <Link to={note.page} className="flex items-start gap-3 px-5 py-4 transition-colors hover:bg-zinc-800/40">
        <span aria-hidden className={`mt-1.5 size-2 shrink-0 rounded-full ${open ? 'bg-amber-400' : 'bg-zinc-700'}`} />
        <span className="min-w-0 flex-1">
          <span className={`block text-sm font-medium ${open ? 'text-zinc-50' : 'text-zinc-400'}`}>{note.title}</span>
          <span className={`mt-0.5 block max-w-[75ch] text-[13px] ${open ? 'text-zinc-300' : 'text-zinc-500'}`}>{note.body}</span>
          <span className="tabular mt-1 block text-xs text-zinc-500">
            {when(note.at)}{note.done_at && ` · No longer waiting since ${when(note.done_at)}`}
          </span>
        </span>
        <ChevronRight className="mt-0.5 size-4 shrink-0 text-zinc-600" aria-hidden />
      </Link>
    </li>
  )
}

export default function Notifications() {
  const client = useQueryClient()
  const query = useQuery({ queryKey: ['notifications'], queryFn: api.notifications, refetchInterval: refresh('medium') })
  const { mutate } = useMutation({
    mutationFn: api.notificationsRead,
    onSuccess: (view) => client.setQueryData(['notifications'], view),
  })
  const items = query.data?.items
  const newestUnread = Math.max(0, ...(items ?? []).filter((n) => !n.read_at).map((n) => n.id))
  const sent = useRef(0)
  // Seen = shown on a visible page. Each one is reported once, so a failing request isn't repeated all the time.
  useEffect(() => {
    if (newestUnread > sent.current && document.visibilityState === 'visible') {
      sent.current = newestUnread
      mutate(newestUnread)
    }
  }, [newestUnread, query.dataUpdatedAt, mutate])

  return (
    <div>
      <PageHeader title="Notifications"
                  description="Everything the app wants to tell you, only here. New ones show as a number in the sidebar: no pop-ups and no sound." />
      {query.isLoading && <div aria-busy="true" className="h-48 rounded-lg border border-zinc-800 bg-zinc-900" />}
      {query.isError && !items && (
        <Card><EmptyState icon={<AlertTriangle className="size-6" />} title="The notifications could not be loaded"
                          body={`${(query.error as Error).message}. The page tries again by itself.`} /></Card>
      )}
      {items && (
        <Card>
          {items.length
            ? <ul className="divide-y divide-zinc-800">{items.map((n) => <Line key={n.id} note={n} />)}</ul>
            : <EmptyState icon={<Bell className="size-6" />} title="No notifications"
                          body="You'll find a line here when a real bet needs your approval, or when bets can't go out because no Stake tab is open." />}
        </Card>
      )}
    </div>
  )
}
