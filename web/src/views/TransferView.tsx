import { useEffect, useMemo, useRef, useState } from 'react'
import { api } from '../api'
import { Badge, Banner, Field, Tile, bytes, compact, num, timeAgo } from '../components/common'
import { useTransferStream } from '../useTransferStream'
import type { AppConfig, PlanEntry, Transfer, TransferItemResult, WriteMode } from '../types'

type Stage = 'input' | 'plan' | 'running'

/** Mirrors api/naming.py so the UI can validate an edited name before submitting. */
const IDENTIFIER = /^[A-Z_][A-Z0-9_]*$/
/** How a quoted column reads in Snowflake SQL. */
function displayName(name: string) {
  return IDENTIFIER.test(name) ? name : `"${name.replace(/"/g, '""')}"`
}

const STEP_LABELS: Record<string, string> = {
  schema: 'Reading schema',
  export: 'Downloading CSV',
  create: 'Creating table',
  load: 'Uploading to Snowflake',
  cleanup: 'Deleting local CSV',
}

export function TransferView({ config }: { config: AppConfig }) {
  const [stage, setStage] = useState<Stage>('input')
  const [raw, setRaw] = useState('')
  const [database, setDatabase] = useState(config.SNOWFLAKE_DATABASE)
  const [schema, setSchema] = useState(config.SNOWFLAKE_SCHEMA)
  const [databases, setDatabases] = useState<string[]>([])
  const [schemas, setSchemas] = useState<string[]>([])
  const [mode, setMode] = useState<WriteMode>('replace')
  const [name, setName] = useState('')
  const [entries, setEntries] = useState<PlanEntry[]>([])
  const [names, setNames] = useState<Record<string, string>>({})
  const [selected, setSelected] = useState<Record<string, boolean>>({})
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [transferId, setTransferId] = useState<string | null>(null)
  // CSV bulk mode: dataset ID -> requested table name, spaced names are quoted.
  const [csvNames, setCsvNames] = useState<Record<string, string> | null>(null)
  const [csvFile, setCsvFile] = useState('')
  const [csvErrors, setCsvErrors] = useState<string[]>([])
  const fileInput = useRef<HTMLInputElement>(null)
  const quoteSpaces = csvNames !== null

  useEffect(() => {
    api.snowflakeDatabases().then(({ databases }) => setDatabases(databases)).catch(() => setDatabases([]))
  }, [])

  useEffect(() => {
    if (!database) return setSchemas([])
    api.snowflakeSchemas(database).then(({ schemas }) => setSchemas(schemas)).catch(() => setSchemas([]))
  }, [database])

  const datasetIds = useMemo(
    () =>
      Array.from(
        new Set(
          raw
            .split(/[\s,;]+/)
            .map((s) => s.trim())
            .filter(Boolean),
        ),
      ),
    [raw],
  )

  async function plan() {
    setBusy(true)
    setError('')
    try {
      const result = await api.planTransfer(
        datasetIds,
        database,
        schema,
        csvNames ? { tableNames: csvNames, quoteSpaces: true } : {},
      )
      setEntries(result.items)
      setDatabase(result.database)
      setSchema(result.schema)
      setNames(Object.fromEntries(result.items.map((i) => [i.datasetId, i.suggestedName])))
      setSelected(Object.fromEntries(result.items.map((i) => [i.datasetId, i.ok])))
      setStage('plan')
    } catch (e) {
      setError(String((e as Error).message))
    } finally {
      setBusy(false)
    }
  }

  async function loadCsv(file: File) {
    setBusy(true)
    setError('')
    try {
      const parsed = await api.parseTransferCsv(await file.text())
      setCsvNames(Object.fromEntries(parsed.rows.map((r) => [r.datasetId, r.tableName])))
      setCsvErrors(parsed.errors)
      setCsvFile(file.name)
      setRaw(parsed.rows.map((r) => r.datasetId).join('\n'))
    } catch (e) {
      setError(String((e as Error).message))
    } finally {
      setBusy(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  function clearCsv() {
    setCsvNames(null)
    setCsvFile('')
    setCsvErrors([])
    setRaw('')
  }

  const chosen = entries.filter((e) => e.ok && selected[e.datasetId])
  const nameList = chosen.map((e) => names[e.datasetId] ?? '')
  const duplicates = new Set(nameList.filter((n, i) => nameList.indexOf(n) !== i))
  const invalid = chosen.filter((e) => !IDENTIFIER.test(names[e.datasetId] ?? ''))
  const canStart = chosen.length > 0 && duplicates.size === 0 && invalid.length === 0 && !!database && !!schema

  async function start() {
    setBusy(true)
    setError('')
    try {
      const started = await api.startTransfer({
        items: chosen.map((e) => ({
          datasetId: e.datasetId,
          datasetName: e.domoName,
          tableName: names[e.datasetId],
        })),
        database,
        schema,
        mode,
        name,
        quoteSpaces,
      })
      setTransferId(started.id)
      setStage('running')
    } catch (e) {
      setError(String((e as Error).message))
    } finally {
      setBusy(false)
    }
  }

  function reset() {
    setStage('input')
    setTransferId(null)
    setEntries([])
    setError('')
  }

  if (stage === 'running' && transferId) {
    return <TransferProgress transferId={transferId} onDone={reset} />
  }

  return (
    <div className="col">
      <div className="card">
        <div className="card-head">
          <h2 style={{ flex: 1 }}>Transfer Domo datasets to Snowflake</h2>
          <span className="sub">Paste dataset IDs or upload a CSV, review the names, then move them</span>
        </div>

        <div className="col">
          <Field
            label="Domo dataset IDs"
            hint={
              csvFile
                ? 'Loaded from CSV. Columns with spaces are kept as written and double-quoted.'
                : 'One per line, or separated by commas or spaces. Duplicates are ignored. Or upload a CSV with "name" and "id" columns.'
            }
          >
            <textarea
              rows={6}
              value={raw}
              placeholder={'2967e691-e253-432a-a59d-d6e574af7dd4\n8f1c02aa-...'}
              onChange={(e) => setRaw(e.target.value)}
              disabled={stage === 'plan'}
              readOnly={!!csvFile}
            />
          </Field>

          <div className="row">
            <input
              ref={fileInput}
              type="file"
              accept=".csv,text/csv"
              style={{ display: 'none' }}
              onChange={(e) => e.target.files?.[0] && loadCsv(e.target.files[0])}
            />
            <button onClick={() => fileInput.current?.click()} disabled={busy || stage === 'plan'}>
              Upload CSV…
            </button>
            {csvFile && (
              <>
                <span className="pill">
                  {csvFile} · {datasetIds.length} row(s) · spaced columns quoted
                </span>
                <button className="ghost sm" onClick={clearCsv} disabled={stage === 'plan'}>
                  Clear CSV
                </button>
              </>
            )}
          </div>
          {csvErrors.length > 0 && (
            <Banner kind="error">
              {csvErrors.length} CSV row(s) skipped: {csvErrors.join(' ')}
            </Banner>
          )}

          <div className="row">
            <Field label="Target database">
              <select value={database} onChange={(e) => setDatabase(e.target.value)} style={{ width: 220 }}>
                <option value="">— select —</option>
                {!databases.includes(database) && database && <option value={database}>{database}</option>}
                {databases.map((db) => (
                  <option key={db} value={db}>
                    {db}
                  </option>
                ))}
              </select>
            </Field>
            <Field label="Target schema">
              <select value={schema} onChange={(e) => setSchema(e.target.value)} style={{ width: 220 }}>
                <option value="">— select —</option>
                {!schemas.includes(schema) && schema && <option value={schema}>{schema}</option>}
                {schemas.map((s) => (
                  <option key={s} value={s}>
                    {s}
                  </option>
                ))}
              </select>
            </Field>
            <div className="spacer" />
            <span className="pill">{datasetIds.length} dataset ID(s)</span>
            {stage === 'plan' ? (
              <button onClick={() => setStage('input')}>Edit IDs</button>
            ) : (
              <button className="primary" onClick={plan} disabled={busy || datasetIds.length === 0}>
                {busy ? 'Inspecting…' : 'Analyze datasets'}
              </button>
            )}
          </div>

          {error && <Banner kind="error">{error}</Banner>}
        </div>
      </div>

      {stage === 'plan' && (
        <PlanEditor
          entries={entries}
          names={names}
          selected={selected}
          duplicates={duplicates}
          database={database}
          schema={schema}
          onRename={(id, value) => setNames((n) => ({ ...n, [id]: value }))}
          onToggle={(id, on) => setSelected((s) => ({ ...s, [id]: on }))}
        />
      )}

      {stage === 'plan' && (
        <div className="card">
          <div className="row">
            <Field label="Write mode" hint={MODE_HINTS[mode]}>
              <select
                value={mode}
                onChange={(e) => setMode(e.target.value as WriteMode)}
                style={{ width: 260 }}
              >
                <option value="replace">Replace — drop and recreate</option>
                <option value="append">Append — keep existing rows</option>
                <option value="fail">Fail if the table exists</option>
              </select>
            </Field>
            <Field label="Transfer name (optional)">
              <input
                type="text"
                value={name}
                placeholder="Weekly Domo export"
                onChange={(e) => setName(e.target.value)}
                style={{ width: 240 }}
              />
            </Field>
            <div className="spacer" />
            <button className="primary" onClick={start} disabled={!canStart || busy}>
              {busy ? 'Starting…' : `Transfer ${chosen.length} dataset${chosen.length === 1 ? '' : 's'}`}
            </button>
          </div>

          <div className="col" style={{ marginTop: 10 }}>
            {duplicates.size > 0 && (
              <Banner kind="error">
                Two datasets target the same table: {Array.from(duplicates).join(', ')}. Rename one.
              </Banner>
            )}
            {invalid.length > 0 && (
              <Banner kind="error">
                Not a valid unquoted Snowflake name:{' '}
                {invalid.map((e) => names[e.datasetId] || '(empty)').join(', ')}. Use A–Z, 0–9 and
                underscore, not starting with a digit.
              </Banner>
            )}
            {mode === 'replace' && chosen.some((e) => e.targetExists) && (
              <Banner kind="error">
                {chosen.filter((e) => e.targetExists).length} target table(s) already exist and will be
                dropped and recreated. Switch to Append or Fail to keep them.
              </Banner>
            )}
          </div>
        </div>
      )}
    </div>
  )
}

const MODE_HINTS: Record<WriteMode, string> = {
  replace: 'Existing tables are dropped first — their current rows are lost',
  append: 'Table is created only if missing; rows are added to what is there',
  fail: 'Stops that dataset if the table already exists',
}

function PlanEditor({
  entries,
  names,
  selected,
  duplicates,
  database,
  schema,
  onRename,
  onToggle,
}: {
  entries: PlanEntry[]
  names: Record<string, string>
  selected: Record<string, boolean>
  duplicates: Set<string>
  database: string
  schema: string
  onRename: (id: string, value: string) => void
  onToggle: (id: string, on: boolean) => void
}) {
  const [expanded, setExpanded] = useState<string | null>(null)
  const failed = entries.filter((e) => !e.ok)

  return (
    <div className="card">
      <div className="card-head">
        <h2 style={{ flex: 1 }}>Review target names</h2>
        <span className="sub">
          Landing in {database}.{schema}
        </span>
      </div>

      {failed.length > 0 && (
        <div style={{ marginBottom: 10 }}>
          <Banner kind="error">
            {failed.length} dataset ID could not be read and will be skipped:{' '}
            {failed.map((e) => e.datasetId).join(', ')}
          </Banner>
        </div>
      )}

      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th style={{ width: 32 }} />
              <th>Domo dataset</th>
              <th className="num">Rows</th>
              <th className="num">Cols</th>
              <th>Snowflake table name</th>
              <th>Notes</th>
            </tr>
          </thead>
          <tbody>
            {entries.map((entry) => {
              const value = names[entry.datasetId] ?? ''
              const duplicate = duplicates.has(value) && selected[entry.datasetId]
              const badFormat = !IDENTIFIER.test(value)
              return (
                <tr key={entry.datasetId}>
                  <td>
                    <input
                      type="checkbox"
                      checked={!!selected[entry.datasetId]}
                      disabled={!entry.ok}
                      onChange={(e) => onToggle(entry.datasetId, e.target.checked)}
                      aria-label={`Include ${entry.domoName || entry.datasetId}`}
                    />
                  </td>
                  <td>
                    <div style={{ fontWeight: 500 }}>{entry.domoName || <em>unreadable</em>}</div>
                    <div className="mono" style={{ color: 'var(--text-muted)' }}>
                      {entry.datasetId}
                    </div>
                    {!entry.ok && <div style={{ color: 'var(--critical)' }}>{entry.error}</div>}
                  </td>
                  <td className="num">{compact(entry.rowCount)}</td>
                  <td className="num">{entry.columnCount ?? '—'}</td>
                  <td>
                    {entry.ok && (
                      <input
                        type="text"
                        className="mono"
                        value={value}
                        onChange={(e) => onRename(entry.datasetId, e.target.value.toUpperCase())}
                        style={{
                          width: 260,
                          borderColor: duplicate || badFormat ? 'var(--critical)' : undefined,
                        }}
                      />
                    )}
                  </td>
                  <td>
                    <div className="row" style={{ gap: 6 }}>
                      {entry.nameChanged && <span className="pill">normalized</span>}
                      {duplicate && <span style={{ color: 'var(--critical)' }}>✕ duplicate</span>}
                      {badFormat && entry.ok && <span style={{ color: 'var(--critical)' }}>✕ illegal name</span>}
                      {entry.targetExists && (
                        <span style={{ color: 'var(--serious)' }}>△ table exists</span>
                      )}
                      {(!!entry.renamedColumns || !!entry.quotedColumns) && (
                        <button
                          className="ghost sm"
                          onClick={() =>
                            setExpanded(expanded === entry.datasetId ? null : entry.datasetId)
                          }
                        >
                          {[
                            entry.renamedColumns ? `${entry.renamedColumns} column(s) renamed` : '',
                            entry.quotedColumns ? `${entry.quotedColumns} quoted` : '',
                          ]
                            .filter(Boolean)
                            .join(' · ')}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>

      {expanded && (
        <div style={{ marginTop: 12 }}>
          <h3 style={{ marginBottom: 6 }}>Column mapping</h3>
          <div className="table-wrap" style={{ maxHeight: 260, overflowY: 'auto' }}>
            <table>
              <thead>
                <tr>
                  <th>Domo column</th>
                  <th>Snowflake column</th>
                  <th>Type</th>
                </tr>
              </thead>
              <tbody>
                {entries
                  .find((e) => e.datasetId === expanded)
                  ?.columns.map((column) => (
                    <tr key={column.source}>
                      <td className="mono">{column.source}</td>
                      <td className="mono" style={{ color: column.renamed ? 'var(--serious)' : undefined }}>
                        {column.quoted ? displayName(column.target) : column.target}
                      </td>
                      <td style={{ color: 'var(--text-muted)' }}>{column.type}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

function TransferProgress({ transferId, onDone }: { transferId: string; onDone: () => void }) {
  const { transfer, log, connected } = useTransferStream(transferId)
  const [cancelling, setCancelling] = useState(false)

  if (!transfer) {
    return (
      <div className="card">
        <div className="empty pulsing">Starting transfer…</div>
      </div>
    )
  }

  const live = transfer.status === 'running' || transfer.status === 'queued'
  const percent = Math.round((transfer.progress ?? 0) * 100)
  const done = !live

  return (
    <div className="col">
      <div className="card">
        <div className="card-head">
          <h2 style={{ flex: 1 }}>{transfer.name}</h2>
          <Badge status={transfer.status === 'skipped' ? 'cancelled' : transfer.status} />
          {live && (
            <span className="pill" style={{ color: connected ? 'var(--good)' : 'var(--serious)' }}>
              {connected ? '● live' : '○ reconnecting'}
            </span>
          )}
          {live && (
            <button
              className="sm danger"
              onClick={() => {
                setCancelling(true)
                api.cancelTransfer(transfer.id).catch(() => undefined)
              }}
              disabled={cancelling}
            >
              {cancelling ? 'Cancelling…' : 'Cancel'}
            </button>
          )}
          {done && <button onClick={onDone}>New transfer</button>}
        </div>

        <div className="col">
          <div
            className={`progress ${transfer.status === 'completed' ? 'done' : ''} ${
              transfer.status === 'failed' ? 'failed' : ''
            }`}
          >
            <div style={{ width: `${percent}%` }} />
          </div>
          <div className="row" style={{ fontSize: 12, color: 'var(--text-secondary)' }}>
            <span className={live ? 'pulsing' : ''}>
              {live ? transfer.current || 'Starting…' : `Finished ${timeAgo(transfer.finishedAt)}`}
            </span>
            <div className="spacer" />
            <span style={{ fontVariantNumeric: 'tabular-nums' }}>
              {transfer.completedSteps} / {transfer.totalSteps} steps · {percent}%
            </span>
          </div>
          {transfer.error && <Banner kind="error">{transfer.error}</Banner>}
        </div>
      </div>

      {done && <Recap transfer={transfer} />}

      <div className="grid-2">
        <div className="card">
          <div className="card-head">
            <h2>Datasets</h2>
            <span className="sub">
              {transfer.database}.{transfer.schema} · {transfer.mode}
            </span>
          </div>
          <div className="col" style={{ gap: 8 }}>
            {transfer.items.map((item) => (
              <ItemRow key={item.index} item={item} />
            ))}
          </div>
        </div>

        <div className="card">
          <div className="card-head">
            <h2>Activity</h2>
            <span className="sub">{live ? 'streaming live' : 'transfer complete'}</span>
          </div>
          <div className="log" ref={(el) => el && (el.scrollTop = el.scrollHeight)}>
            {log.length === 0 && <div>Waiting for the first step…</div>}
            {log.map((line, i) => (
              <div
                key={i}
                style={{
                  color:
                    line.level === 'error' ? 'var(--critical)' : line.level === 'warn' ? 'var(--serious)' : undefined,
                }}
              >
                <span className="t">{new Date(line.ts).toLocaleTimeString()}</span>
                {line.message}
              </div>
            ))}
          </div>
        </div>
      </div>
    </div>
  )
}

function Recap({ transfer }: { transfer: Transfer }) {
  const moved = transfer.items.filter((i) => i.status === 'completed')
  const failed = transfer.items.filter((i) => i.status === 'failed' || i.status === 'cancelled')
  const skipped = transfer.items.filter((i) => i.status === 'skipped')
  const allDeleted = transfer.items.every((i) => i.csvDeleted || i.exportedRows === null)

  return (
    <div className="card">
      <div className="card-head">
        <h2 style={{ flex: 1 }}>Recap</h2>
        <span className="sub">
          {transfer.database}.{transfer.schema}
        </span>
      </div>

      <div className="tiles">
        <Tile value={moved.length} label="Moved" status={moved.length ? 'pass' : 'skipped'} />
        <Tile value={failed.length} label="Failed" status={failed.length ? 'fail' : 'skipped'} />
        {skipped.length > 0 && <Tile value={skipped.length} label="Skipped" status="skipped" />}
        <Tile value={num(transfer.rowsLoaded)} label="Rows loaded" />
        <Tile
          value={allDeleted ? 'Yes' : 'No'}
          label="Local CSVs deleted"
          status={allDeleted ? 'pass' : 'fail'}
        />
      </div>

      <div className="table-wrap" style={{ marginTop: 12 }}>
        <table>
          <thead>
            <tr>
              <th>Domo dataset</th>
              <th>Snowflake table</th>
              <th className="num">Rows</th>
              <th className="num">CSV size</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {transfer.items.map((item) => (
              <tr key={item.index}>
                <td>
                  <div>{item.domoName || item.datasetId}</div>
                  <div className="mono" style={{ color: 'var(--text-muted)' }}>
                    {item.datasetId}
                  </div>
                </td>
                <td className="mono">{item.target}</td>
                <td className="num">{num(item.loadedRows)}</td>
                <td className="num">{bytes(item.exportBytes)}</td>
                <td>
                  {item.status === 'completed' ? (
                    <span style={{ color: 'var(--good)', fontWeight: 600 }}>✓ moved</span>
                  ) : (
                    <span style={{ color: 'var(--critical)', fontWeight: 600 }}>✕ {item.error || item.status}</span>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {transfer.items.some((i) => i.warnings.length > 0) && (
        <div className="col" style={{ marginTop: 10 }}>
          {transfer.items.flatMap((item) =>
            item.warnings.map((warning, i) => (
              <div className="banner" key={`${item.index}-${i}`} style={{ color: 'var(--serious)' }}>
                <span aria-hidden="true">△</span>
                <span>
                  <strong>{item.targetTable}</strong> — {warning}
                </span>
              </div>
            )),
          )}
        </div>
      )}
    </div>
  )
}

function ItemRow({ item }: { item: TransferItemResult }) {
  const running = item.status === 'running'
  return (
    <div style={{ border: '1px solid var(--grid)', borderRadius: 8, padding: '9px 12px' }}>
      <div className="row">
        <Badge status={item.status === 'skipped' ? 'cancelled' : item.status} />
        <strong style={{ flex: 'none' }}>{item.domoName || item.datasetId}</strong>
        <span className="mono" style={{ color: 'var(--text-muted)', flex: 1 }}>
          → {item.target}
        </span>
        {item.loadedRows != null && <span className="pill">{num(item.loadedRows)} rows</span>}
      </div>
      {running && item.step && (
        <div className="pulsing" style={{ fontSize: 12, color: 'var(--text-secondary)', marginTop: 4 }}>
          {STEP_LABELS[item.step] ?? item.step}
          {item.exportedRows ? ` — ${num(item.exportedRows)} rows` : ''}
        </div>
      )}
      {item.error && (
        <div style={{ fontSize: 12, color: 'var(--critical)', marginTop: 4 }}>{item.error}</div>
      )}
    </div>
  )
}
