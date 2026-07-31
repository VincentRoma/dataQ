import { useEffect, useState } from 'react'
import { api } from './api'
import { Banner } from './components/common'
import { CompareView } from './views/CompareView'
import { ResultsView } from './views/ResultsView'
import { SettingsView } from './views/SettingsView'
import { TransferView } from './views/TransferView'
import type { AppConfig } from './types'

type Tab = 'compare' | 'results' | 'transfer' | 'settings'

export default function App() {
  const [config, setConfig] = useState<AppConfig | null>(null)
  const [tab, setTab] = useState<Tab>('compare')
  const [runId, setRunId] = useState<string | null>(null)
  const [error, setError] = useState('')
  const [theme, setTheme] = useState<'auto' | 'light' | 'dark'>(
    () => (localStorage.getItem('theme') as 'auto' | 'light' | 'dark') ?? 'auto',
  )

  useEffect(() => {
    api
      .getConfig()
      .then((cfg) => {
        setConfig(cfg)
        // Land on Settings when there is nothing configured yet.
        if (!cfg.DOMO_INSTANCE || !cfg.SNOWFLAKE_ACCOUNT) setTab('settings')
      })
      .catch((e) => setError(String(e.message)))
  }, [])

  useEffect(() => {
    localStorage.setItem('theme', theme)
    if (theme === 'auto') document.documentElement.removeAttribute('data-theme')
    else document.documentElement.setAttribute('data-theme', theme)
  }, [theme])

  function startRun(id: string) {
    setRunId(id)
    setTab('results')
  }

  return (
    <div className="app">
      <header className="topbar">
        <div className="brand">
          <span aria-hidden="true">◫</span> Domo ↔ Snowflake QA
        </div>
        <nav className="tabs" role="tablist">
          {(
            [
              ['compare', 'Compare'],
              ['results', 'Results'],
              ['transfer', 'Transfer'],
              ['settings', 'Settings'],
            ] as Array<[Tab, string]>
          ).map(([key, label]) => (
            <button
              key={key}
              role="tab"
              className="tab"
              aria-selected={tab === key}
              onClick={() => setTab(key)}
            >
              {label}
            </button>
          ))}
        </nav>
        <div className="spacer" />
        {config?.DOMO_INSTANCE && <span className="pill">{config.DOMO_INSTANCE}.domo.com</span>}
        {config?.SNOWFLAKE_ACCOUNT && <span className="pill">{config.SNOWFLAKE_ACCOUNT}</span>}
        <select
          value={theme}
          onChange={(e) => setTheme(e.target.value as 'auto' | 'light' | 'dark')}
          aria-label="Theme"
          style={{ width: 'auto' }}
        >
          <option value="auto">Auto</option>
          <option value="light">Light</option>
          <option value="dark">Dark</option>
        </select>
      </header>

      <main className="main">
        {error && <Banner kind="error">{error}</Banner>}
        {!config && !error && <div className="empty pulsing">Loading configuration…</div>}
        {config && tab === 'settings' && <SettingsView config={config} onConfigChange={setConfig} />}
        {config && tab === 'compare' && <CompareView config={config} onRunStarted={startRun} />}
        {config && tab === 'results' && <ResultsView runId={runId} onSelectRun={setRunId} />}
        {config && tab === 'transfer' && <TransferView config={config} />}
      </main>
    </div>
  )
}
