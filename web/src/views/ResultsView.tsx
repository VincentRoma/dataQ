import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { CheckCard } from '../components/CheckDetails'
import { Badge, Banner, Tile, compact, num, timeAgo } from '../components/common'
import { useRunStream, type LogLine } from '../useRunStream'
import type { CheckStatus, PairResult, Run, RunSummary } from '../types'

export function ResultsView({
  runId,
  onSelectRun,
}: {
  runId: string | null
  onSelectRun: (id: string) => void
}) {
  const { run, log, connected } = useRunStream(runId)
  const [history, setHistory] = useState<RunSummary[]>([])
  const [filter, setFilter] = useState<CheckStatus | 'all'>('all')

  // Refresh history when a run ends so the list reflects the final status.
  useEffect(() => {
    api.listRuns().then(({ runs }) => setHistory(runs)).catch(() => setHistory([]))
  }, [runId, run?.status])

  if (!runId) {
    return (
      <div className="col">
        <RunHistory runs={history} activeId={null} onSelect={onSelectRun} />
        <div className="card">
          <div className="empty">
            No run selected. Start one from the Compare tab, or pick a past run above.
          </div>
        </div>
      </div>
    )
  }

  return (
    <div className="col">
      <RunHistory runs={history} activeId={runId} onSelect={onSelectRun} />
      {run ? (
        <>
          <RunHeader run={run} connected={connected} />
          <div className="grid-2">
            <ResultFilter run={run} filter={filter} onFilter={setFilter} />
            <ActivityLog log={log} run={run} />
          </div>
          {run.pairs.map((pair) => (
            <PairPanel key={pair.index} pair={pair} filter={filter} />
          ))}
        </>
      ) : (
        <div className="card">
          <div className="empty pulsing">Connecting to run {runId}…</div>
        </div>
      )}
    </div>
  )
}

function ExportButtons({ run }: { run: Run }) {
  const [error, setError] = useState('')
  const [busy, setBusy] = useState<'xlsx' | 'pdf' | null>(null)

  async function download(format: 'xlsx' | 'pdf') {
    setBusy(format)
    setError('')
    try {
      // Fetch rather than navigate, so a failure surfaces in the UI instead of
      // replacing the page with an error body.
      const response = await fetch(api.exportUrl(run.id, format))
      if (!response.ok) {
        const body = await response.json().catch(() => null)
        throw new Error(body?.detail ?? `Export failed (${response.status})`)
      }
      const blob = await response.blob()
      const name =
        response.headers.get('content-disposition')?.match(/filename="([^"]+)"/)?.[1] ??
        `qa-${run.id}.${format}`

      const url = URL.createObjectURL(blob)
      const link = document.createElement('a')
      link.href = url
      link.download = name
      document.body.appendChild(link)
      link.click()
      link.remove()
      URL.revokeObjectURL(url)
    } catch (e) {
      setError(String((e as Error).message))
    } finally {
      setBusy(null)
    }
  }

  return (
    <>
      <button className="sm" onClick={() => download('xlsx')} disabled={!!busy} title="Full results as a workbook">
        {busy === 'xlsx' ? 'Building…' : '↓ Excel'}
      </button>
      <button className="sm" onClick={() => download('pdf')} disabled={!!busy} title="Readable report">
        {busy === 'pdf' ? 'Building…' : '↓ PDF'}
      </button>
      {error && (
        <span style={{ color: 'var(--critical)', fontSize: 12 }}>
          <span aria-hidden="true">✕</span> {error}
        </span>
      )}
    </>
  )
}

function RunHeader({ run, connected }: { run: Run; connected: boolean }) {
  const [cancelling, setCancelling] = useState(false)
  const live = run.status === 'running' || run.status === 'queued'
  const percent = Math.round((run.progress ?? 0) * 100)

  async function cancel() {
    setCancelling(true)
    try {
      await api.cancelRun(run.id)
    } catch {
      /* the run likely finished between render and click */
    } finally {
      setCancelling(false)
    }
  }

  return (
    <div className="card">
      <div className="card-head">
        <h2 style={{ flex: 1 }}>{run.name}</h2>
        <Badge status={run.status} />
        {live && (
          <span className="pill" style={{ color: connected ? 'var(--good)' : 'var(--serious)' }}>
            {connected ? '● live' : '○ reconnecting'}
          </span>
        )}
        {live && (
          <button className="sm danger" onClick={cancel} disabled={cancelling}>
            {cancelling ? 'Cancelling…' : 'Cancel run'}
          </button>
        )}
        {!live && <ExportButtons run={run} />}
      </div>

      <div className="col">
        <div className={`progress ${run.status === 'completed' ? 'done' : ''} ${run.status === 'failed' ? 'failed' : ''}`}>
          <div style={{ width: `${percent}%` }} />
        </div>
        <div className="row" style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
          <span className={live ? 'pulsing' : ''}>
            {live ? run.current || 'Starting…' : `Finished ${timeAgo(run.finishedAt)}`}
          </span>
          <div className="spacer" />
          <span style={{ fontVariantNumeric: 'tabular-nums' }}>
            {run.completedSteps} / {run.totalSteps} steps · {percent}%
          </span>
        </div>
        {run.error && <Banner kind="error">{run.error}</Banner>}
      </div>
    </div>
  )
}

const FILTERS: Array<[CheckStatus | 'all', string]> = [
  ['all', 'All'],
  ['fail', 'Failed'],
  ['warn', 'Warnings'],
  ['error', 'Errors'],
  ['pass', 'Passed'],
  ['skipped', 'Skipped'],
]

function ResultFilter({
  run,
  filter,
  onFilter,
}: {
  run: Run
  filter: CheckStatus | 'all'
  onFilter: (f: CheckStatus | 'all') => void
}) {
  const totals = run.totals ?? { pass: 0, fail: 0, warn: 0, error: 0, skipped: 0 }
  return (
    <div className="card">
      <div className="card-head">
        <h2>Summary</h2>
        <span className="sub">
          {run.pairCount} pair{run.pairCount === 1 ? '' : 's'}
        </span>
      </div>
      <div className="tiles">
        <Tile value={totals.pass} label="Passed" status="pass" />
        <Tile value={totals.fail} label="Failed" status="fail" />
        <Tile value={totals.warn} label="Warnings" status="warn" />
        <Tile value={totals.error} label="Errors" status="error" />
        <Tile value={totals.skipped} label="Skipped" status="skipped" />
      </div>
      <div className="tabs" style={{ marginTop: 12, flexWrap: 'wrap' }}>
        {FILTERS.map(([key, label]) => (
          <button key={key} className="tab" aria-selected={filter === key} onClick={() => onFilter(key)}>
            {label}
            {key !== 'all' && ` (${totals[key as CheckStatus] ?? 0})`}
          </button>
        ))}
      </div>
    </div>
  )
}

function ActivityLog({ log, run }: { log: LogLine[]; run: Run }) {
  return (
    <div className="card">
      <div className="card-head">
        <h2>Activity</h2>
        <span className="sub">{run.status === 'running' ? 'streaming live' : 'run complete'}</span>
      </div>
      <div className="log" ref={(el) => el && (el.scrollTop = el.scrollHeight)}>
        {log.length === 0 && <div>Waiting for the first check to finish…</div>}
        {log.map((line, i) => (
          <div
            key={i}
            style={{
              color:
                line.level === 'fail' || line.level === 'error'
                  ? 'var(--critical)'
                  : line.level === 'warn'
                    ? 'var(--serious)'
                    : undefined,
            }}
          >
            <span className="t">{new Date(line.ts).toLocaleTimeString()}</span>
            {line.message}
          </div>
        ))}
      </div>
    </div>
  )
}

function PairPanel({ pair, filter }: { pair: PairResult; filter: CheckStatus | 'all' }) {
  const checks = useMemo(
    () => (filter === 'all' ? pair.checks : pair.checks.filter((c) => c.status === filter)),
    [pair.checks, filter],
  )
  const domoRows = pair.domoMeta?.rowCount
  const sfRows = pair.snowflakeMeta?.rowCount

  return (
    <div className="card">
      <div className="card-head">
        <h2 style={{ flex: 1 }}>{pair.label}</h2>
        {domoRows != null && sfRows != null && (
          <span className="pill">
            {compact(domoRows)} ↔ {compact(sfRows)} rows (catalog)
          </span>
        )}
        <Badge status={pair.status} />
      </div>

      {pair.error && <Banner kind="error">{pair.error}</Banner>}

      <div className="col" style={{ gap: 8 }}>
        {checks.map((check) => (
          <CheckCard key={check.id} result={check} />
        ))}
        {checks.length === 0 && !pair.error && (
          <div className="empty">
            {pair.status === 'running' ? 'Running checks…' : `No ${filter} results for this pair.`}
          </div>
        )}
      </div>
    </div>
  )
}

function RunHistory({
  runs,
  activeId,
  onSelect,
}: {
  runs: RunSummary[]
  activeId: string | null
  onSelect: (id: string) => void
}) {
  const [query, setQuery] = useState('')
  const term = query.trim().toLowerCase()
  const visible = term ? runs.filter((r) => r.name.toLowerCase().includes(term) || r.id.includes(term)) : runs

  return (
    <div className="card">
      <div className="card-head">
        <h2 style={{ flex: 1 }}>Runs</h2>
        <input
          type="text"
          placeholder="Filter runs…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          style={{ width: 200 }}
        />
      </div>
      <div className="table-wrap" style={{ maxHeight: 220, overflowY: 'auto' }}>
        <table>
          <thead>
            <tr>
              <th>Run</th>
              <th>Status</th>
              <th className="num">Pairs</th>
              <th className="num">Passed</th>
              <th className="num">Failed</th>
              <th className="num">Warn</th>
              <th>Started</th>
            </tr>
          </thead>
          <tbody>
            {visible.slice(0, 60).map((run) => (
              <tr
                key={run.id}
                onClick={() => onSelect(run.id)}
                style={{
                  cursor: 'pointer',
                  background: run.id === activeId ? 'color-mix(in srgb, var(--series-1) 12%, transparent)' : undefined,
                }}
              >
                <td>{run.name}</td>
                <td>
                  <Badge status={run.status} />
                </td>
                <td className="num">{run.pairCount}</td>
                <td className="num">{num(run.totals?.pass)}</td>
                <td className={`num ${run.totals?.fail ? 'mismatch' : ''}`}>{num(run.totals?.fail)}</td>
                <td className="num">{num(run.totals?.warn)}</td>
                <td>{timeAgo(run.startedAt ?? run.createdAt)}</td>
              </tr>
            ))}
            {visible.length === 0 && (
              <tr>
                <td colSpan={7} className="empty">
                  No runs yet.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  )
}
