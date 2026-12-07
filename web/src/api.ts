import type {
  AppConfig,
  CheckDefinition,
  ChromeProfile,
  ComparisonPair,
  DomoDataset,
  Run,
  RunSummary,
  SnowflakeTable,
  Transfer,
  MappingCsv,
  TransferPlan,
  TransferSummary,
  WriteMode,
} from './types'

const BASE = '/api'

export class ApiError extends Error {}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init,
  })
  if (!response.ok) {
    let detail = `${response.status} ${response.statusText}`
    try {
      const body = await response.json()
      if (body?.detail) detail = typeof body.detail === 'string' ? body.detail : JSON.stringify(body.detail)
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(detail)
  }
  return response.json() as Promise<T>
}

export const api = {
  getConfig: () => request<AppConfig>('/config'),
  saveConfig: (updates: Partial<Record<keyof AppConfig, string>>) =>
    request<AppConfig>('/config', { method: 'PUT', body: JSON.stringify(updates) }),

  chromeProfiles: () => request<{ profiles: ChromeProfile[] }>('/chrome/profiles'),
  importCookie: (browser: string, profile: string, instance: string) =>
    request<{ ok: boolean; cookieName: string; host: string; length: number; config: AppConfig }>(
      '/chrome/import-cookie',
      { method: 'POST', body: JSON.stringify({ browser, profile, instance }) },
    ),

  testDomo: () => request<{ ok: boolean; identity: Record<string, string> }>('/test/domo', { method: 'POST' }),
  testSnowflake: () =>
    request<{ ok: boolean; identity: Record<string, string> }>('/test/snowflake', { method: 'POST' }),

  searchDomo: (q: string, limit = 50) =>
    request<{ datasets: DomoDataset[] }>(`/domo/datasets?q=${encodeURIComponent(q)}&limit=${limit}`),
  getDomoDataset: (id: string) => request<DomoDataset>(`/domo/datasets/${encodeURIComponent(id)}`),

  snowflakeDatabases: () => request<{ databases: string[] }>('/snowflake/databases'),
  searchSnowflake: (q: string, database: string, limit = 100) =>
    request<{ tables: SnowflakeTable[] }>(
      `/snowflake/tables?q=${encodeURIComponent(q)}&database=${encodeURIComponent(database)}&limit=${limit}`,
    ),
  getSnowflakeTable: (db: string, schema: string, table: string) =>
    request<SnowflakeTable>(
      `/snowflake/tables/${encodeURIComponent(db)}/${encodeURIComponent(schema)}/${encodeURIComponent(table)}`,
    ),

  checks: () => request<{ checks: CheckDefinition[] }>('/checks'),

  startRun: (pairs: ComparisonPair[], name: string, settings: Record<string, number>) =>
    request<RunSummary>('/runs', { method: 'POST', body: JSON.stringify({ pairs, name, settings }) }),
  listRuns: () => request<{ runs: RunSummary[] }>('/runs'),
  getRun: (id: string) => request<Run>(`/runs/${id}`),
  cancelRun: (id: string) => request<{ ok: boolean }>(`/runs/${id}/cancel`, { method: 'POST' }),

  eventsUrl: (id: string) => `${BASE}/runs/${id}/events`,
  exportUrl: (id: string, format: 'xlsx' | 'pdf') => `${BASE}/runs/${id}/export.${format}`,

  // --- transfers ---
  snowflakeSchemas: (database: string) =>
    request<{ schemas: string[] }>(`/snowflake/schemas?database=${encodeURIComponent(database)}`),

  planTransfer: (
    datasetIds: string[],
    database: string,
    schema: string,
    options: { tableNames?: Record<string, string>; quoteSpaces?: boolean } = {},
  ) =>
    request<TransferPlan>('/transfer/plan', {
      method: 'POST',
      body: JSON.stringify({ datasetIds, database, schema, ...options }),
    }),

  parseTransferCsv: (csv: string) =>
    request<MappingCsv>('/transfer/parse-csv', { method: 'POST', body: JSON.stringify({ csv }) }),

  startTransfer: (body: {
    items: Array<{ datasetId: string; datasetName: string; tableName: string }>
    database: string
    schema: string
    mode: WriteMode
    name: string
    quoteSpaces?: boolean
  }) => request<TransferSummary>('/transfers', { method: 'POST', body: JSON.stringify(body) }),

  listTransfers: () => request<{ transfers: TransferSummary[] }>('/transfers'),
  getTransfer: (id: string) => request<Transfer>(`/transfers/${id}`),
  cancelTransfer: (id: string) => request<{ ok: boolean }>(`/transfers/${id}/cancel`, { method: 'POST' }),
  transferEventsUrl: (id: string) => `${BASE}/transfers/${id}/events`,
}
