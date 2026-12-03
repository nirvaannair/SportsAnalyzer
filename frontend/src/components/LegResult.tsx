import { Badge } from './ui'

const TONE = { won: 'accent', lost: 'bad', void: 'neutral', open: 'warn' } as const

/** One leg's own result: ours (from the final score) and, for real bets, Stake's; Stake's wins when both exist. */
export function LegResult({ status, our, stake, mismatch }: {
  status?: string | null; our?: string | null; stake?: string | null; mismatch?: boolean
}) {
  if (!status) return null
  const title = [`Our result: ${our ?? 'not yet'}`, stake !== undefined ? `Stake: ${stake ?? 'not settled'}` : null]
    .filter(Boolean).join(' · ')
  return (
    <span className="inline-flex items-center gap-1" title={title}>
      <Badge tone={TONE[status as keyof typeof TONE] ?? 'neutral'}>{status}</Badge>
      {mismatch && <Badge tone="warn">differs from Stake</Badge>}
    </span>
  )
}
