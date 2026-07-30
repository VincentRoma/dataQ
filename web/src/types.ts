export type CheckStatus = 'pass' | 'fail' | 'warn' | 'error' | 'skipped'
export type RunStatus = 'queued' | 'running' | 'completed' | 'failed' | 'cancelled'

export interface Column {
  name: string
  type: string
}

export interface DomoDataset {
  id: string
  name: string
  rowCount: number | null
  columnCount: number | null
  owner: string
  lastUpdated: string | null
  columns: Column[]
}

export interface SnowflakeTable {
  id: string
  database: string
  schema: string
  name: string
  kind: string
  rowCount: number | null
  bytes: number | null
  columns: Column[]
}

export interface CheckDefinition {
  id: string
  label: string
  description: string
  requires: string
}

export interface CheckResult {
  id: string
  label: string
  status: CheckStatus
  summary: string
  details: Record<string, any>
  durationMs: number
  queries: Record<string, string>
}

export interface PairResult {
  index: number
  id: string
  label: string
  domoDatasetId: string
  domoDatasetName: string
  snowflakeTable: string
  status: RunStatus
  error: string
  startedAt: string | null
  finishedAt: string | null
  checks: CheckResult[]
  domoMeta: Partial<DomoDataset>
  snowflakeMeta: Partial<SnowflakeTable>
}

export interface RunSummary {
  id: string
  name: string
  status: RunStatus
  error: string
  createdAt: string
  startedAt: string | null
  finishedAt: string | null
  totalSteps: number
  completedSteps: number
  progress: number
  current: string
  pairCount: number
  totals: Record<CheckStatus, number>
}

export interface Run extends RunSummary {
  pairs: PairResult[]
}

export interface ComparisonPair {
  id: string
  domoDatasetId: string
  domoDatasetName: string
  snowflakeDatabase: string
  snowflakeSchema: string
  snowflakeTable: string
  checks: string[]
  keyColumns: string[]
  dateColumn: string
  numericColumns: string[]
  nullCheckColumns: string[]
  domoFilter: string
  snowflakeFilter: string
}

export interface AppConfig {
  DOMO_INSTANCE: string
  DOMO_SESSION_TOKEN: string
  DOMO_SESSION_TOKEN__set?: boolean
  DOMO_SESSION_TOKEN__hint?: string
  DOMO_CHROME_PROFILE: string
  DOMO_AUTH_MODE: string
  SNOWFLAKE_ACCOUNT: string
  SNOWFLAKE_USER: string
  SNOWFLAKE_ROLE: string
  SNOWFLAKE_WAREHOUSE: string
  SNOWFLAKE_DATABASE: string
  SNOWFLAKE_SCHEMA: string
  SNOWFLAKE_PRIVATE_KEY_PATH: string
  SNOWFLAKE_PRIVATE_KEY_PASSPHRASE: string
  SNOWFLAKE_PRIVATE_KEY_PASSPHRASE__set?: boolean
  SNOWFLAKE_PRIVATE_KEY_PASSPHRASE__hint?: string
  QA_ID_SAMPLE_LIMIT: string
  QA_NUMERIC_TOLERANCE: string
  QA_QUERY_TIMEOUT_SECONDS: string
  __env_path: string
}

export interface ChromeProfile {
  browser: string
  profile: string
  label: string
  path: string
}

export interface RunEvent {
  type:
    | 'snapshot'
    | 'run_started'
    | 'pair_started'
    | 'check_started'
    | 'check_finished'
    | 'pair_finished'
    | 'run_finished'
    | 'progress'
    | 'log'
  ts: string
  run?: RunSummary
  result?: Run | CheckResult
  pair?: PairResult
  pairIndex?: number
  checkId?: string
  level?: string
  message?: string
}
