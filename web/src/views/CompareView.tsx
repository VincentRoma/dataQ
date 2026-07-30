import { useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { DomoPicker, SnowflakePicker } from '../components/CatalogPicker'
import { Banner, Field } from '../components/common'
import type { AppConfig, CheckDefinition, ComparisonPair, DomoDataset, SnowflakeTable } from '../types'

/** A pair plus the column metadata we need to drive its selectors. */
interface DraftPair extends ComparisonPair {
  domoColumns: string[]
  snowflakeColumns: string[]
}

const normalize = (name: string) => name.toLowerCase().replace(/[^a-z0-9]/g, '')

function sharedColumns(pair: DraftPair): string[] {
  const right = new Set(pair.snowflakeColumns.map(normalize))
  return pair.domoColumns.filter((c) => right.has(normalize(c)))
}

export function CompareView({
  config,
  onRunStarted,
}: {
  config: AppConfig
  onRunStarted: (runId: string) => void
}) {
  const [definitions, setDefinitions] = useState<CheckDefinition[]>([])
  const [domoPick, setDomoPick] = useState<DomoDataset | null>(null)
  const [sfPick, setSfPick] = useState<SnowflakeTable | null>(null)
  const [pairs, setPairs] = useState<DraftPair[]>([])
  const [error, setError] = useState('')
  const [adding, setAdding] = useState(false)
  const [starting, setStarting] = useState(false)
  const [runName, setRunName] = useState('')

  useEffect(() => {
    api.checks().then(({ checks }) => setDefinitions(checks)).catch(() => setDefinitions([]))
  }, [])

  const defaultChecks = useMemo(
    () => definitions.filter((d) => !d.requires).map((d) => d.id),
    [definitions],
  )

  async function addPair() {
    if (!domoPick || !sfPick) return
    setAdding(true)
    setError('')
    try {
      // Search results carry no columns; fetch full metadata for the selectors.
      const [dataset, table] = await Promise.all([
        domoPick.columns?.length ? Promise.resolve(domoPick) : api.getDomoDataset(domoPick.id),
        sfPick.columns?.length
          ? Promise.resolve(sfPick)
          : api.getSnowflakeTable(sfPick.database, sfPick.schema, sfPick.name),
      ])

      const draft: DraftPair = {
        id: `${dataset.id}::${table.id}`,
        domoDatasetId: dataset.id,
        domoDatasetName: dataset.name,
        snowflakeDatabase: table.database,
        snowflakeSchema: table.schema,
        snowflakeTable: table.name,
        checks: defaultChecks,
        keyColumns: [],
        dateColumn: '',
        numericColumns: [],
        nullCheckColumns: [],
        domoFilter: '',
        snowflakeFilter: '',
        domoColumns: dataset.columns.map((c) => c.name),
        snowflakeColumns: table.columns.map((c) => c.name),
      }

      // Pre-select an obvious date column so the check isn't silently skipped.
      const shared = sharedColumns(draft)
      const dateGuess =
        shared.find((c) => /(^|_)date$/i.test(c)) ??
        shared.find((c) => /date|_at$|timestamp/i.test(c)) ??
        ''
      const idGuess = shared.find((c) => /^id$/i.test(c)) ?? shared.find((c) => /(^|_)id$/i.test(c))
      draft.dateColumn = dateGuess
      draft.keyColumns = idGuess ? [idGuess] : []

      setPairs((current) =>
        current.some((p) => p.id === draft.id) ? current : [...current, draft],
      )
      setDomoPick(null)
      setSfPick(null)
    } catch (e) {
      setError(String((e as Error).message))
    } finally {
      setAdding(false)
    }
  }

  function update(id: string, patch: Partial<DraftPair>) {
    setPairs((current) => current.map((p) => (p.id === id ? { ...p, ...patch } : p)))
  }

  async function start() {
    setStarting(true)
    setError('')
    try {
      const payload: ComparisonPair[] = pairs.map(({ domoColumns: _a, snowflakeColumns: _b, ...rest }) => rest)
      const run = await api.startRun(payload, runName, {
        idSampleLimit: Number(config.QA_ID_SAMPLE_LIMIT) || 100000,
        numericTolerance: Number(config.QA_NUMERIC_TOLERANCE) || 0.0001,
        queryTimeoutSeconds: Number(config.QA_QUERY_TIMEOUT_SECONDS) || 300,
      })
      onRunStarted(run.id)
    } catch (e) {
      setError(String((e as Error).message))
    } finally {
      setStarting(false)
    }
  }

  const runnable = pairs.length > 0 && pairs.every((p) => p.checks.length > 0)

  return (
    <div className="col">
      <div className="card">
        <div className="card-head">
          <h2>Pick what to compare</h2>
          <span className="sub">Select one dataset and one table, then add the pair</span>
        </div>
        <div className="picker">
          <DomoPicker selected={domoPick} onSelect={setDomoPick} />
          <SnowflakePicker
            selected={sfPick}
            onSelect={setSfPick}
            defaultDatabase={config.SNOWFLAKE_DATABASE}
          />
        </div>
        <div className="row" style={{ marginTop: 14 }}>
          <button className="primary" onClick={addPair} disabled={!domoPick || !sfPick || adding}>
            {adding ? 'Loading columns…' : 'Add comparison pair'}
          </button>
          <span style={{ color: 'var(--text-muted)', fontSize: 12 }}>
            {domoPick ? domoPick.name : 'no dataset selected'} ↔{' '}
            {sfPick ? `${sfPick.schema}.${sfPick.name}` : 'no table selected'}
          </span>
        </div>
        {error && (
          <div style={{ marginTop: 10 }}>
            <Banner kind="error">{error}</Banner>
          </div>
        )}
      </div>

      {pairs.map((pair) => (
        <PairEditor
          key={pair.id}
          pair={pair}
          definitions={definitions}
          onChange={(patch) => update(pair.id, patch)}
          onRemove={() => setPairs((current) => current.filter((p) => p.id !== pair.id))}
        />
      ))}

      {pairs.length > 0 && (
        <div className="card">
          <div className="row">
            <Field label="Run name (optional)">
              <input
                type="text"
                value={runName}
                placeholder="Nightly reconciliation"
                onChange={(e) => setRunName(e.target.value)}
                style={{ width: 280 }}
              />
            </Field>
            <div className="spacer" />
            <button className="primary" onClick={start} disabled={!runnable || starting}>
              {starting ? 'Starting…' : `Run ${pairs.reduce((n, p) => n + p.checks.length, 0)} checks`}
            </button>
          </div>
          {!runnable && (
            <div style={{ marginTop: 10 }}>
              <Banner kind="info">Every pair needs at least one check selected.</Banner>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

function PairEditor({
  pair,
  definitions,
  onChange,
  onRemove,
}: {
  pair: DraftPair
  definitions: CheckDefinition[]
  onChange: (patch: Partial<DraftPair>) => void
  onRemove: () => void
}) {
  const shared = useMemo(() => sharedColumns(pair), [pair])
  const onlyDomo = pair.domoColumns.length - shared.length
  const onlySnowflake = pair.snowflakeColumns.length - shared.length
  const [advanced, setAdvanced] = useState(false)

  function toggleCheck(id: string) {
    onChange({
      checks: pair.checks.includes(id) ? pair.checks.filter((c) => c !== id) : [...pair.checks, id],
    })
  }

  return (
    <div className="card">
      <div className="card-head">
        <h2 style={{ flex: 1 }}>
          {pair.domoDatasetName}{' '}
          <span style={{ color: 'var(--text-muted)', fontWeight: 400 }}>↔</span>{' '}
          {pair.snowflakeSchema}.{pair.snowflakeTable}
        </h2>
        <span className="pill">{shared.length} shared columns</span>
        {onlyDomo > 0 && <span className="pill">{onlyDomo} Domo-only</span>}
        {onlySnowflake > 0 && <span className="pill">{onlySnowflake} Snowflake-only</span>}
        <button className="ghost sm danger" onClick={onRemove}>
          Remove
        </button>
      </div>

      <div className="grid-2">
        <div>
          <h3 style={{ marginBottom: 6 }}>Checks</h3>
          {definitions.map((definition) => {
            const missing =
              (definition.requires === 'dateColumn' && !pair.dateColumn) ||
              (definition.requires === 'keyColumns' && pair.keyColumns.length === 0)
            return (
              <label className="checkbox" key={definition.id}>
                <input
                  type="checkbox"
                  checked={pair.checks.includes(definition.id)}
                  onChange={() => toggleCheck(definition.id)}
                />
                <span>
                  <span className="label">{definition.label}</span>
                  <div className="desc">
                    {definition.description}
                    {missing && pair.checks.includes(definition.id) && (
                      <strong style={{ color: 'var(--serious)' }}>
                        {' '}
                        — needs a {definition.requires === 'dateColumn' ? 'date column' : 'key column'} below.
                      </strong>
                    )}
                  </div>
                </span>
              </label>
            )
          })}
        </div>

        <div className="col">
          <Field label="Date column" hint="Used by the date range check">
            <select value={pair.dateColumn} onChange={(e) => onChange({ dateColumn: e.target.value })}>
              <option value="">— none —</option>
              {shared.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </Field>

          <Field label="Key column(s)" hint="Cmd-click for a composite key. Used by the ID set diff.">
            <select
              multiple
              size={Math.min(6, Math.max(3, shared.length))}
              value={pair.keyColumns}
              onChange={(e) =>
                onChange({ keyColumns: Array.from(e.target.selectedOptions, (o) => o.value) })
              }
            >
              {shared.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </Field>

          <button className="ghost sm" onClick={() => setAdvanced((v) => !v)} style={{ alignSelf: 'flex-start' }}>
            {advanced ? '▾ Hide' : '▸ Show'} column scoping and filters
          </button>

          {advanced && (
            <>
              <Field
                label="Numeric columns"
                hint="Leave empty to auto-detect every shared numeric column"
              >
                <select
                  multiple
                  size={Math.min(6, Math.max(3, shared.length))}
                  value={pair.numericColumns}
                  onChange={(e) =>
                    onChange({ numericColumns: Array.from(e.target.selectedOptions, (o) => o.value) })
                  }
                >
                  {shared.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </Field>

              <Field label="Null-check columns" hint="Leave empty to check every shared column">
                <select
                  multiple
                  size={Math.min(6, Math.max(3, shared.length))}
                  value={pair.nullCheckColumns}
                  onChange={(e) =>
                    onChange({ nullCheckColumns: Array.from(e.target.selectedOptions, (o) => o.value) })
                  }
                >
                  {shared.map((c) => (
                    <option key={c} value={c}>
                      {c}
                    </option>
                  ))}
                </select>
              </Field>

              <Field label="Domo filter" hint="WHERE clause fragment, without the WHERE keyword">
                <textarea
                  rows={2}
                  value={pair.domoFilter}
                  placeholder="`Order Date` >= '2024-01-01'"
                  onChange={(e) => onChange({ domoFilter: e.target.value })}
                />
              </Field>

              <Field label="Snowflake filter" hint="Applied to the Snowflake side only">
                <textarea
                  rows={2}
                  value={pair.snowflakeFilter}
                  placeholder="ORDER_DATE >= '2024-01-01'"
                  onChange={(e) => onChange({ snowflakeFilter: e.target.value })}
                />
              </Field>
            </>
          )}
        </div>
      </div>
    </div>
  )
}
