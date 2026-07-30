import type { ReactNode } from 'react'
import type { CheckStatus, RunStatus } from '../types'

/** Status is never carried by colour alone — every badge ships an icon + label. */
const ICONS: Record<string, string> = {
  pass: '✓',
  completed: '✓',
  fail: '✕',
  failed: '✕',
  error: '!',
  warn: '△',
  skipped: '–',
  cancelled: '–',
  running: '●',
  queued: '○',
}

export function Badge({ status, children }: { status: CheckStatus | RunStatus; children?: ReactNode }) {
  return (
    <span className={`badge ${status}`}>
      <span aria-hidden="true">{ICONS[status] ?? '•'}</span>
      {children ?? status}
    </span>
  )
}

export function Tile({
  value,
  label,
  status,
}: {
  value: ReactNode
  label: string
  status?: CheckStatus | 'neutral'
}) {
  return (
    <div className={`tile ${status ?? ''}`}>
      <div className="value">{value}</div>
      <div className="label">
        {status && status !== 'neutral' && <span aria-hidden="true">{ICONS[status]}</span>}
        {label}
      </div>
    </div>
  )
}

export function Banner({ kind, children }: { kind: 'error' | 'ok' | 'info'; children: ReactNode }) {
  return (
    <div className={`banner ${kind}`}>
      <span aria-hidden="true">{kind === 'error' ? '✕' : kind === 'ok' ? '✓' : 'i'}</span>
      <span>{children}</span>
    </div>
  )
}

export function Field({
  label,
  hint,
  children,
}: {
  label: string
  hint?: string
  children: ReactNode
}) {
  return (
    <label className="field">
      <span>{label}</span>
      {children}
      {hint && <span className="hint">{hint}</span>}
    </label>
  )
}

export function num(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  return value.toLocaleString()
}

export function compact(value: number | null | undefined): string {
  if (value === null || value === undefined) return '—'
  if (Math.abs(value) < 1000) return String(value)
  return Intl.NumberFormat(undefined, { notation: 'compact', maximumFractionDigits: 1 }).format(value)
}

export function bytes(value: number | null | undefined): string {
  if (!value) return '—'
  const units = ['B', 'KB', 'MB', 'GB', 'TB']
  let n = value
  let i = 0
  while (n >= 1024 && i < units.length - 1) {
    n /= 1024
    i++
  }
  return `${n.toFixed(n < 10 && i > 0 ? 1 : 0)} ${units[i]}`
}

export function duration(ms: number | null | undefined): string {
  if (!ms) return '—'
  if (ms < 1000) return `${ms} ms`
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`
  return `${Math.floor(ms / 60_000)}m ${Math.round((ms % 60_000) / 1000)}s`
}

export function timeAgo(iso: string | null | undefined): string {
  if (!iso) return '—'
  const then = new Date(iso).getTime()
  if (Number.isNaN(then)) return '—'
  const seconds = Math.round((Date.now() - then) / 1000)
  if (seconds < 60) return `${Math.max(0, seconds)}s ago`
  if (seconds < 3600) return `${Math.floor(seconds / 60)}m ago`
  if (seconds < 86_400) return `${Math.floor(seconds / 3600)}h ago`
  return new Date(iso).toLocaleDateString()
}

export function fmtNumber(value: number | null | undefined, digits = 4): string {
  if (value === null || value === undefined) return '—'
  if (Number.isInteger(value) && Math.abs(value) < 1e15) return value.toLocaleString()
  return value.toLocaleString(undefined, { maximumFractionDigits: digits })
}
