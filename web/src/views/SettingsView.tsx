import { useEffect, useState } from 'react'
import { api } from '../api'
import { Banner, Field } from '../components/common'
import type { AppConfig, ChromeProfile } from '../types'

type Status = { kind: 'error' | 'ok' | 'info'; message: string } | null

const SNOWFLAKE_FIELDS: Array<[keyof AppConfig, string, string]> = [
  ['SNOWFLAKE_ACCOUNT', 'Account identifier', 'e.g. xy12345.ca-central-1.aws'],
  ['SNOWFLAKE_USER', 'User', 'The user the public key is attached to'],
  ['SNOWFLAKE_ROLE', 'Role', 'Optional — defaults to the user’s default role'],
  ['SNOWFLAKE_WAREHOUSE', 'Warehouse', 'Optional but recommended'],
  ['SNOWFLAKE_DATABASE', 'Default database', 'Used as the default for table search'],
  ['SNOWFLAKE_SCHEMA', 'Default schema', 'Optional'],
]

export function SettingsView({
  config,
  onConfigChange,
}: {
  config: AppConfig
  onConfigChange: (config: AppConfig) => void
}) {
  const [draft, setDraft] = useState<Record<string, string>>({})
  const [profiles, setProfiles] = useState<ChromeProfile[]>([])
  const [selectedProfile, setSelectedProfile] = useState('')
  const [domoStatus, setDomoStatus] = useState<Status>(null)
  const [sfStatus, setSfStatus] = useState<Status>(null)
  const [saveStatus, setSaveStatus] = useState<Status>(null)
  const [busy, setBusy] = useState<string | null>(null)

  useEffect(() => {
    api
      .chromeProfiles()
      .then(({ profiles }) => {
        setProfiles(profiles)
        const stored = profiles.find(
          (p) => p.profile === config.DOMO_CHROME_PROFILE && p.browser === 'Chrome',
        )
        setSelectedProfile(stored?.label ?? profiles[0]?.label ?? '')
      })
      .catch(() => setProfiles([]))
  }, [config.DOMO_CHROME_PROFILE])

  const value = (key: keyof AppConfig) => draft[key] ?? (config[key] as string) ?? ''
  const set = (key: keyof AppConfig, v: string) => {
    setDraft((d) => ({ ...d, [key]: v }))
    setSaveStatus(null)
  }

  async function save() {
    setBusy('save')
    try {
      const next = await api.saveConfig(draft)
      onConfigChange(next)
      setDraft({})
      setSaveStatus({ kind: 'ok', message: `Saved to ${next.__env_path}` })
    } catch (e) {
      setSaveStatus({ kind: 'error', message: String((e as Error).message) })
    } finally {
      setBusy(null)
    }
  }

  async function importCookie() {
    setBusy('cookie')
    setDomoStatus(null)
    const chosen = profiles.find((p) => p.label === selectedProfile)
    try {
      // Persist the instance first so the import targets the right host.
      const instance = value('DOMO_INSTANCE')
      const result = await api.importCookie(chosen?.browser ?? 'Chrome', chosen?.profile ?? 'Default', instance)
      onConfigChange(result.config)
      setDraft((d) => {
        const { DOMO_SESSION_TOKEN: _drop, ...rest } = d
        return rest
      })
      setDomoStatus({
        kind: 'ok',
        message: `Imported ${result.cookieName} from ${result.host} (${result.length} chars).`,
      })
    } catch (e) {
      setDomoStatus({ kind: 'error', message: String((e as Error).message) })
    } finally {
      setBusy(null)
    }
  }

  async function test(which: 'domo' | 'snowflake') {
    setBusy(which)
    const setStatus = which === 'domo' ? setDomoStatus : setSfStatus
    setStatus(null)
    try {
      if (Object.keys(draft).length) {
        const next = await api.saveConfig(draft)
        onConfigChange(next)
        setDraft({})
      }
      const result = which === 'domo' ? await api.testDomo() : await api.testSnowflake()
      const identity = Object.entries(result.identity)
        .filter(([, v]) => v)
        .map(([k, v]) => `${k}: ${v}`)
        .join(' · ')
      setStatus({ kind: 'ok', message: `Connected — ${identity}` })
    } catch (e) {
      setStatus({ kind: 'error', message: String((e as Error).message) })
    } finally {
      setBusy(null)
    }
  }

  const dirty = Object.keys(draft).length > 0

  return (
    <div className="col">
      <div className="row">
        <div className="spacer" />
        <button className="primary" onClick={save} disabled={!dirty || busy === 'save'}>
          {busy === 'save' ? 'Saving…' : dirty ? 'Save changes' : 'Saved'}
        </button>
      </div>
      {saveStatus && <Banner kind={saveStatus.kind}>{saveStatus.message}</Banner>}

      <div className="grid-2">
        {/* ------------------------------------------------------------ Domo */}
        <div className="card">
          <div className="card-head">
            <h2>Domo</h2>
            <span className="sub">Browser session token</span>
          </div>
          <div className="col">
            <Field label="Instance" hint="Just the subdomain — acme for acme.domo.com">
              <input
                type="text"
                value={value('DOMO_INSTANCE')}
                placeholder="acme"
                onChange={(e) => set('DOMO_INSTANCE', e.target.value)}
              />
            </Field>

            <Field label="Chrome profile" hint="Log in to Domo in this profile first">
              <select value={selectedProfile} onChange={(e) => setSelectedProfile(e.target.value)}>
                {profiles.length === 0 && <option value="">No browser profiles found</option>}
                {profiles.map((p) => (
                  <option key={p.label} value={p.label}>
                    {p.label}
                  </option>
                ))}
              </select>
            </Field>

            <div className="row">
              <button onClick={importCookie} disabled={!!busy || !value('DOMO_INSTANCE')}>
                {busy === 'cookie' ? 'Reading Keychain…' : 'Import session from browser'}
              </button>
              <span className="pill">
                {config.DOMO_SESSION_TOKEN__set ? `Token set · ${config.DOMO_SESSION_TOKEN__hint}` : 'No token'}
              </span>
            </div>

            <Field
              label="Or paste the session token manually"
              hint="DevTools → Application → Cookies → DA-SID. Leave blank to keep the stored token."
            >
              <input
                type="password"
                value={draft.DOMO_SESSION_TOKEN ?? ''}
                placeholder={config.DOMO_SESSION_TOKEN__set ? '•••••• (stored)' : 'DA-SID value'}
                onChange={(e) => set('DOMO_SESSION_TOKEN', e.target.value)}
              />
            </Field>

            <div className="row">
              <button onClick={() => test('domo')} disabled={!!busy}>
                {busy === 'domo' ? 'Testing…' : 'Test Domo connection'}
              </button>
            </div>
            {domoStatus && <Banner kind={domoStatus.kind}>{domoStatus.message}</Banner>}
          </div>
        </div>

        {/* ------------------------------------------------------- Snowflake */}
        <div className="card">
          <div className="card-head">
            <h2>Snowflake</h2>
            <span className="sub">Key-pair authentication</span>
          </div>
          <div className="col">
            {SNOWFLAKE_FIELDS.map(([key, label, hint]) => (
              <Field key={key} label={label} hint={hint}>
                <input type="text" value={value(key)} onChange={(e) => set(key, e.target.value)} />
              </Field>
            ))}

            <Field label="Private key path" hint="Path to your PKCS#8 .p8 file — the file stays on disk, only the path is stored">
              <input
                type="text"
                value={value('SNOWFLAKE_PRIVATE_KEY_PATH')}
                placeholder="~/.snowflake/rsa_key.p8"
                onChange={(e) => set('SNOWFLAKE_PRIVATE_KEY_PATH', e.target.value)}
              />
            </Field>

            <Field label="Private key passphrase" hint="Only if the key is encrypted. Blank keeps the stored value.">
              <input
                type="password"
                value={draft.SNOWFLAKE_PRIVATE_KEY_PASSPHRASE ?? ''}
                placeholder={config.SNOWFLAKE_PRIVATE_KEY_PASSPHRASE__set ? '•••••• (stored)' : 'unencrypted key'}
                onChange={(e) => set('SNOWFLAKE_PRIVATE_KEY_PASSPHRASE', e.target.value)}
              />
            </Field>

            <div className="row">
              <button onClick={() => test('snowflake')} disabled={!!busy}>
                {busy === 'snowflake' ? 'Testing…' : 'Test Snowflake connection'}
              </button>
            </div>
            {sfStatus && <Banner kind={sfStatus.kind}>{sfStatus.message}</Banner>}
          </div>
        </div>
      </div>

      {/* --------------------------------------------------------- defaults */}
      <div className="card">
        <div className="card-head">
          <h2>Run defaults</h2>
          <span className="sub">Applied to every comparison unless overridden</span>
        </div>
        <div className="grid-2">
          <Field label="ID sample limit" hint="Max distinct keys pulled per side for the ID set diff">
            <input
              type="number"
              value={value('QA_ID_SAMPLE_LIMIT')}
              onChange={(e) => set('QA_ID_SAMPLE_LIMIT', e.target.value)}
            />
          </Field>
          <Field label="Numeric tolerance" hint="Relative difference allowed on aggregates, e.g. 0.0001 = 0.01%">
            <input
              type="text"
              value={value('QA_NUMERIC_TOLERANCE')}
              onChange={(e) => set('QA_NUMERIC_TOLERANCE', e.target.value)}
            />
          </Field>
          <Field label="Query timeout (seconds)">
            <input
              type="number"
              value={value('QA_QUERY_TIMEOUT_SECONDS')}
              onChange={(e) => set('QA_QUERY_TIMEOUT_SECONDS', e.target.value)}
            />
          </Field>
        </div>
        <p style={{ color: 'var(--text-muted)', fontSize: 12, marginBottom: 0 }}>
          Everything on this page is written to <code className="mono">{config.__env_path}</code>, which is
          gitignored and chmod 600.
        </p>
      </div>
    </div>
  )
}
