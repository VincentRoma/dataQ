import { useEffect, useRef, useState } from 'react'
import { api } from './api'
import type { CheckResult, Run, RunEvent } from './types'

export interface LogLine {
  ts: string
  level: string
  message: string
}

/**
 * Subscribes to a run's SSE feed and folds events into live state.
 *
 * The server replays a snapshot on connect, so a tab opened mid-run — or
 * reconnecting after a drop — renders correctly without a separate fetch.
 */
export function useRunStream(runId: string | null) {
  const [run, setRun] = useState<Run | null>(null)
  const [log, setLog] = useState<LogLine[]>([])
  const [connected, setConnected] = useState(false)
  const sourceRef = useRef<EventSource | null>(null)

  useEffect(() => {
    setRun(null)
    setLog([])
    if (!runId) return

    let closed = false
    const source = new EventSource(api.eventsUrl(runId))
    sourceRef.current = source

    source.onopen = () => setConnected(true)
    source.onerror = () => {
      setConnected(false)
      // A finished run closes the stream server-side; make sure we hold final state.
      if (!closed) api.getRun(runId).then(setRun).catch(() => undefined)
    }

    source.onmessage = (message) => {
      let event: RunEvent
      try {
        event = JSON.parse(message.data)
      } catch {
        return
      }
      setRun((current) => reduce(current, event))

      if (event.type === 'log') {
        setLog((lines) => [...lines.slice(-300), {
          ts: event.ts,
          level: event.level ?? 'info',
          message: event.message ?? '',
        }])
      } else if (event.type === 'check_finished' && event.result) {
        const result = event.result as CheckResult
        setLog((lines) => [...lines.slice(-300), {
          ts: event.ts,
          level: result.status === 'pass' ? 'info' : result.status,
          message: `${result.label}: ${result.summary}`,
        }])
      } else if (event.type === 'pair_started' && event.pair) {
        setLog((lines) => [...lines.slice(-300), {
          ts: event.ts,
          level: 'info',
          message: `▶ ${event.pair!.label}`,
        }])
      }

      if (event.type === 'run_finished') {
        closed = true
        source.close()
        setConnected(false)
      }
    }

    return () => {
      closed = true
      source.close()
      sourceRef.current = null
      setConnected(false)
    }
  }, [runId])

  return { run, log, connected }
}

function reduce(current: Run | null, event: RunEvent): Run | null {
  if (event.type === 'snapshot' || event.type === 'run_finished') {
    return (event.result as Run) ?? current
  }
  if (!current) {
    // Progress arrived before the snapshot — hold the summary until it lands.
    return event.run ? ({ ...(event.run as Run), pairs: [] } as Run) : null
  }

  const next: Run = { ...current, ...(event.run ?? {}) }

  if (event.type === 'pair_started' || event.type === 'pair_finished') {
    if (event.pair) {
      next.pairs = current.pairs.map((p) => (p.index === event.pair!.index ? event.pair! : p))
    }
  }

  if (event.type === 'check_started' && event.pairIndex !== undefined) {
    next.pairs = current.pairs.map((p) =>
      p.index === event.pairIndex ? { ...p, status: 'running' } : p,
    )
  }

  if (event.type === 'check_finished' && event.pairIndex !== undefined && event.result) {
    const result = event.result as CheckResult
    next.pairs = current.pairs.map((p) => {
      if (p.index !== event.pairIndex) return p
      const checks = p.checks.some((c) => c.id === result.id)
        ? p.checks.map((c) => (c.id === result.id ? result : c))
        : [...p.checks, result]
      return { ...p, checks }
    })
  }

  return next
}
