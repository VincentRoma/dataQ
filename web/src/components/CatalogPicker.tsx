import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { Banner, compact } from './common'
import type { DomoDataset, SnowflakeTable } from '../types'

function useDebounced<T>(value: T, delay = 350): T {
  const [debounced, setDebounced] = useState(value)
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay)
    return () => clearTimeout(timer)
  }, [value, delay])
  return debounced
}

/** Ignores every response but the latest, so fast typing can't show stale hits. */
function useSearch<T>(loader: (signal: AbortSignal) => Promise<T[]>, deps: unknown[]) {
  const [items, setItems] = useState<T[]>([])
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState('')
  const seq = useRef(0)

  useEffect(() => {
    const controller = new AbortController()
    const ticket = ++seq.current
    setLoading(true)
    setError('')
    loader(controller.signal)
      .then((result) => {
        if (ticket === seq.current) setItems(result)
      })
      .catch((e) => {
        if (ticket === seq.current && e.name !== 'AbortError') setError(String(e.message))
      })
      .finally(() => {
        if (ticket === seq.current) setLoading(false)
      })
    return () => controller.abort()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps)

  return { items, loading, error }
}

export function DomoPicker({
  selected,
  onSelect,
}: {
  selected: DomoDataset | null
  onSelect: (dataset: DomoDataset) => void
}) {
  const [query, setQuery] = useState('')
  const debounced = useDebounced(query)
  const { items, loading, error } = useSearch<DomoDataset>(
    async () => (await api.searchDomo(debounced, 60)).datasets,
    [debounced],
  )

  return (
    <div className="col">
      <div className="row">
        <h3 style={{ flex: 'none' }}>Domo datasets</h3>
        <span className="pill">{loading ? 'searching…' : `${items.length} shown`}</span>
      </div>
      <input
        type="text"
        placeholder="Search datasets by name…"
        value={query}
        onChange={(e) => setQuery(e.target.value)}
      />
      {error && <Banner kind="error">{error}</Banner>}
      <div className="result-list">
        {items.length === 0 && !loading && !error && (
          <div className="empty">{debounced ? 'No datasets match.' : 'Type to search, or browse the latest.'}</div>
        )}
        {items.map((dataset) => (
          <button
            key={dataset.id}
            className="result-item"
            aria-selected={selected?.id === dataset.id}
            onClick={() => onSelect(dataset)}
          >
            <span className="name" style={{ flex: 1 }}>
              {dataset.name}
              <div className="meta mono">{dataset.id}</div>
            </span>
            <span className="meta">{compact(dataset.rowCount)} rows</span>
          </button>
        ))}
      </div>
    </div>
  )
}

export function SnowflakePicker({
  selected,
  onSelect,
  defaultDatabase,
}: {
  selected: SnowflakeTable | null
  onSelect: (table: SnowflakeTable) => void
  defaultDatabase: string
}) {
  const [query, setQuery] = useState('')
  const [database, setDatabase] = useState(defaultDatabase)
  const [databases, setDatabases] = useState<string[]>([])
  const debounced = useDebounced(query)

  useEffect(() => setDatabase(defaultDatabase), [defaultDatabase])
  useEffect(() => {
    api
      .snowflakeDatabases()
      .then(({ databases }) => setDatabases(databases))
      .catch(() => setDatabases([]))
  }, [])

  const { items, loading, error } = useSearch<SnowflakeTable>(
    async () => (await api.searchSnowflake(debounced, database, 200)).tables,
    [debounced, database],
  )

  return (
    <div className="col">
      <div className="row">
        <h3 style={{ flex: 'none' }}>Snowflake tables</h3>
        <span className="pill">{loading ? 'searching…' : `${items.length} shown`}</span>
      </div>
      <div className="row" style={{ flexWrap: 'nowrap' }}>
        <select
          value={database}
          onChange={(e) => setDatabase(e.target.value)}
          style={{ width: 190, flex: 'none' }}
        >
          {!databases.includes(database) && <option value={database}>{database || 'Select database'}</option>}
          {databases.map((db) => (
            <option key={db} value={db}>
              {db}
            </option>
          ))}
        </select>
        <input
          type="text"
          placeholder="Search tables and views…"
          value={query}
          onChange={(e) => setQuery(e.target.value)}
        />
      </div>
      {error && <Banner kind="error">{error}</Banner>}
      <div className="result-list">
        {items.length === 0 && !loading && !error && (
          <div className="empty">{database ? 'No tables match.' : 'Pick a database to browse.'}</div>
        )}
        {items.map((table) => (
          <button
            key={table.id}
            className="result-item"
            aria-selected={selected?.id === table.id}
            onClick={() => onSelect(table)}
          >
            <span className="name" style={{ flex: 1 }}>
              {table.schema}.{table.name}
              <div className="meta">
                {table.kind === 'VIEW' ? 'View' : 'Table'} · {table.database}
              </div>
            </span>
            <span className="meta">{compact(table.rowCount)} rows</span>
          </button>
        ))}
      </div>
    </div>
  )
}
