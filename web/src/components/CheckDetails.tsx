import { useState } from 'react'
import { Badge, duration, fmtNumber, num } from './common'
import type { CheckResult } from '../types'

export function CheckCard({ result }: { result: CheckResult }) {
  const [open, setOpen] = useState(result.status !== 'pass')
  const hasDetails = !!result.details?.kind

  return (
    <div style={{ border: '1px solid var(--grid)', borderRadius: 8, overflow: 'hidden' }}>
      <button
        className="ghost"
        onClick={() => setOpen((v) => !v)}
        disabled={!hasDetails}
        style={{
          display: 'flex',
          alignItems: 'center',
          gap: 10,
          width: '100%',
          padding: '9px 12px',
          borderRadius: 0,
          textAlign: 'left',
          opacity: 1,
          cursor: hasDetails ? 'pointer' : 'default',
        }}
      >
        <span aria-hidden="true" style={{ width: 10, color: 'var(--text-muted)' }}>
          {hasDetails ? (open ? '▾' : '▸') : ''}
        </span>
        <Badge status={result.status} />
        <strong style={{ flex: 'none' }}>{result.label}</strong>
        <span style={{ color: 'var(--text-secondary)', flex: 1 }}>{result.summary}</span>
        <span style={{ color: 'var(--text-muted)', fontSize: 12 }}>{duration(result.durationMs)}</span>
      </button>

      {open && hasDetails && (
        <div style={{ padding: '0 12px 12px' }}>
          <DetailBody result={result} />
          {(result.queries?.domo || result.queries?.snowflake) && (
            <details className="query">
              <summary>SQL executed</summary>
              {result.queries.domo && (
                <pre>
                  <strong>Domo</strong>
                  {'\n'}
                  {result.queries.domo}
                </pre>
              )}
              {result.queries.snowflake && (
                <pre>
                  <strong>Snowflake</strong>
                  {'\n'}
                  {result.queries.snowflake}
                </pre>
              )}
            </details>
          )}
        </div>
      )}
    </div>
  )
}

function DetailBody({ result }: { result: CheckResult }) {
  const details = result.details
  switch (details.kind) {
    case 'scalar':
      return <ScalarTable rows={details.rows} />
    case 'columns':
      return <ColumnsTable rows={details.rows} />
    case 'perColumn':
      return <PerColumnTable rows={details.rows} />
    case 'aggregates':
      return <AggregatesTable rows={details.rows} tolerance={details.tolerance} />
    case 'idDiff':
      return <IdDiff details={details} />
    default:
      return null
  }
}

function MatchCell({ match }: { match: boolean }) {
  return (
    <td style={{ color: match ? 'var(--good)' : 'var(--critical)', fontWeight: 600 }}>
      {match ? '✓ match' : '✕ differs'}
    </td>
  )
}

function ScalarTable({ rows }: { rows: any[] }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Metric</th>
            <th className="num">Domo</th>
            <th className="num">Snowflake</th>
            <th className="num">Delta</th>
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={i}>
              <td className="mono">{row.metric}</td>
              <td className="num">{typeof row.domo === 'number' ? num(row.domo) : (row.domo ?? '—')}</td>
              <td className="num">
                {typeof row.snowflake === 'number' ? num(row.snowflake) : (row.snowflake ?? '—')}
              </td>
              <td className={`num ${row.match ? '' : 'mismatch'}`}>
                {row.delta === undefined || row.delta === null
                  ? '—'
                  : `${row.delta > 0 ? '+' : ''}${num(row.delta)}`}
                {row.deltaPct ? ` (${row.deltaPct}%)` : ''}
              </td>
              <MatchCell match={row.match} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

function ColumnsTable({ rows }: { rows: any[] }) {
  const [onlyIssues, setOnlyIssues] = useState(rows.some((r) => !r.match))
  const visible = onlyIssues ? rows.filter((r) => !r.match || !r.exactName) : rows

  return (
    <>
      <label className="checkbox">
        <input type="checkbox" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} />
        <span className="label">Show differences only</span>
      </label>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Column</th>
              <th>Domo name</th>
              <th>Domo type</th>
              <th>Snowflake name</th>
              <th>Snowflake type</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row, i) => (
              <tr key={i}>
                <td className="mono">{row.column}</td>
                <td className={row.domo ? '' : 'mismatch'}>{row.domo ?? '— missing —'}</td>
                <td style={{ color: 'var(--text-muted)' }}>{row.domoType ?? '—'}</td>
                <td className={row.snowflake ? '' : 'mismatch'}>{row.snowflake ?? '— missing —'}</td>
                <td style={{ color: 'var(--text-muted)' }}>{row.snowflakeType ?? '—'}</td>
                <td
                  style={{
                    color: !row.match ? 'var(--critical)' : row.exactName ? 'var(--good)' : 'var(--serious)',
                    fontWeight: 600,
                  }}
                >
                  {!row.match ? '✕ one side only' : row.exactName ? '✓ match' : '△ name style differs'}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

function PerColumnTable({ rows }: { rows: any[] }) {
  const [onlyIssues, setOnlyIssues] = useState(rows.some((r) => !r.match))
  const visible = onlyIssues ? rows.filter((r) => !r.match) : rows

  return (
    <>
      <label className="checkbox">
        <input type="checkbox" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} />
        <span className="label">Show mismatches only ({rows.filter((r) => !r.match).length})</span>
      </label>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Column</th>
              <th className="num">Domo nulls</th>
              <th className="num">Snowflake nulls</th>
              <th className="num">Delta</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row, i) => (
              <tr key={i}>
                <td className="mono">{row.column}</td>
                <td className="num">{num(row.domo)}</td>
                <td className="num">{num(row.snowflake)}</td>
                <td className={`num ${row.match ? '' : 'mismatch'}`}>
                  {row.delta > 0 ? '+' : ''}
                  {num(row.delta)}
                </td>
                <MatchCell match={row.match} />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

function AggregatesTable({ rows, tolerance }: { rows: any[]; tolerance: number }) {
  const [onlyIssues, setOnlyIssues] = useState(rows.some((r) => !r.match))
  const visible = onlyIssues ? rows.filter((r) => !r.match) : rows

  return (
    <>
      <div className="row">
        <label className="checkbox">
          <input type="checkbox" checked={onlyIssues} onChange={(e) => setOnlyIssues(e.target.checked)} />
          <span className="label">Show mismatches only ({rows.filter((r) => !r.match).length})</span>
        </label>
        <span className="pill">relative tolerance {tolerance}</span>
      </div>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Column</th>
              <th>Aggregate</th>
              <th className="num">Domo</th>
              <th className="num">Snowflake</th>
              <th className="num">Delta</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {visible.map((row, i) => (
              <tr key={i}>
                <td className="mono">{row.column}</td>
                <td>{row.aggregate}</td>
                <td className="num">{fmtNumber(row.domo)}</td>
                <td className="num">{fmtNumber(row.snowflake)}</td>
                <td className={`num ${row.match ? '' : 'mismatch'}`}>{fmtNumber(row.delta)}</td>
                <MatchCell match={row.match} />
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </>
  )
}

function IdDiff({ details }: { details: any }) {
  const [side, setSide] = useState<'domo' | 'snowflake'>(
    details.onlyDomoCount >= details.onlySnowflakeCount ? 'domo' : 'snowflake',
  )
  const [filter, setFilter] = useState('')

  const list: string[][] = side === 'domo' ? details.onlyDomo : details.onlySnowflake
  const total = side === 'domo' ? details.onlyDomoCount : details.onlySnowflakeCount
  const term = filter.trim().toLowerCase()
  const visible = term ? list.filter((k) => k.join(' ').toLowerCase().includes(term)) : list

  return (
    <div className="col">
      <div className="tiles">
        <TileMini value={num(details.domoDistinct)} label="Distinct in Domo" />
        <TileMini value={num(details.snowflakeDistinct)} label="Distinct in Snowflake" />
        <TileMini value={num(details.inBoth)} label="In both" tone="good" />
        <TileMini value={num(details.onlyDomoCount)} label="Only in Domo" tone={details.onlyDomoCount ? 'bad' : undefined} />
        <TileMini
          value={num(details.onlySnowflakeCount)}
          label="Only in Snowflake"
          tone={details.onlySnowflakeCount ? 'bad' : undefined}
        />
      </div>

      {details.truncated && (
        <div className="banner warn" style={{ color: 'var(--serious)' }}>
          <span aria-hidden="true">△</span>
          <span>
            Only the first {num(details.scanLimit)} distinct keys per side were scanned — this diff is
            partial. Raise the ID sample limit in Settings for an exhaustive comparison.
          </span>
        </div>
      )}

      {(details.onlyDomoCount > 0 || details.onlySnowflakeCount > 0) && (
        <>
          <div className="row">
            <div className="tabs">
              <button
                className="tab"
                aria-selected={side === 'domo'}
                onClick={() => setSide('domo')}
              >
                Only in Domo ({num(details.onlyDomoCount)})
              </button>
              <button
                className="tab"
                aria-selected={side === 'snowflake'}
                onClick={() => setSide('snowflake')}
              >
                Only in Snowflake ({num(details.onlySnowflakeCount)})
              </button>
            </div>
            <div className="spacer" />
            <input
              type="text"
              placeholder="Filter keys…"
              value={filter}
              onChange={(e) => setFilter(e.target.value)}
              style={{ width: 200 }}
            />
          </div>
          <div className="table-wrap" style={{ maxHeight: 300, overflowY: 'auto' }}>
            <table>
              <thead>
                <tr>
                  {details.keyColumns.map((c: string) => (
                    <th key={c}>{c}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {visible.map((key, i) => (
                  <tr key={i}>
                    {key.map((part, j) => (
                      <td key={j} className="mono">
                        {part === ' NULL' ? <em style={{ color: 'var(--text-muted)' }}>NULL</em> : part}
                      </td>
                    ))}
                  </tr>
                ))}
                {visible.length === 0 && (
                  <tr>
                    <td colSpan={details.keyColumns.length} className="empty">
                      No keys match “{filter}”.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
          {total > list.length && (
            <span style={{ color: 'var(--text-muted)', fontSize: 12 }}>
              Showing the first {num(list.length)} of {num(total)} differing keys.
            </span>
          )}
        </>
      )}
    </div>
  )
}

function TileMini({ value, label, tone }: { value: string; label: string; tone?: 'good' | 'bad' }) {
  return (
    <div className="tile">
      <div
        className="value"
        style={{
          fontSize: 20,
          color: tone === 'good' ? 'var(--good)' : tone === 'bad' ? 'var(--critical)' : undefined,
        }}
      >
        {value}
      </div>
      <div className="label">{label}</div>
    </div>
  )
}
